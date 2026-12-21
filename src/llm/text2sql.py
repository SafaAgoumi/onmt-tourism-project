"""
Pipeline Intégral Text-to-SQL Sécurisé - ONMT Tourism Copilot
Orchestre l'ensemble du cycle de vie d'une requête analytique :
Guard-Rail Scope Check -> Génération SQL -> Interception RBAC Backend -> DuckDB -> Audit SHA-256 -> Synthèse
"""

import os
import re
from pathlib import Path
from typing import Any

from src.audit.audit_logger import AuditLogger
from src.llm.client import BaseLLMClient, extract_sql_from_response, get_llm_client
from src.llm.deadline import QuestionTimeout
from src.llm.guardrails import GuardRailResult, ScopeGuardRail, SQLGroundingCheck, check_result
from src.llm.kpi_router import KPIRouter
from src.llm.prompts import build_text2sql_prompt
from src.llm.provenance import explain_sql
from src.llm.sql_repair import repair_sql, warehouse_columns
from src.security.rbac import RBACEngine, SecurityException, UserContext
from src.semantic.darija import traduire as traduire_darija
from src.semantic.entity_linker import link_entities
from src.semantic.metrics import UnsupportedQuery

# Le LLM refuse en commençant sa réponse par « REFUS » (éventuellement dans un bloc ```).
LLM_REFUSAL_RE = re.compile(r"^\s*(?:```\w*\s*)?(?:SQL\s*:\s*)?REFUS\b\s*:?\s*(.*)", re.IGNORECASE | re.DOTALL)

MAX_REPAIRS = 2  # réécritures déterministes successives au plus, par requête

BASE_DIR = Path(__file__).resolve().parent.parent.parent
DEFAULT_DB_PATH = BASE_DIR / "data" / "warehouse.duckdb"


class Text2SQLPipeline:
    def __init__(
        self,
        db_path: Path | None = None,
        llm_client: BaseLLMClient | None = None,
        rbac_engine: RBACEngine | None = None,
        audit_logger: AuditLogger | None = None,
        guardrail: ScopeGuardRail | None = None,
        max_corrections: int = 1,
        schema_selector=None,
        kpi_router=None,
    ):
        self.db_path = db_path or DEFAULT_DB_PATH
        self.llm = llm_client or get_llm_client()
        # Le RBAC exécute chaque requête dans le bac à sable du profil (voir src/security/rbac.py)
        self.rbac = rbac_engine or RBACEngine(db_path=self.db_path)
        self.audit = audit_logger or AuditLogger()
        self.guardrail = guardrail or ScopeGuardRail()
        self.grounding = SQLGroundingCheck(self.guardrail.catalog)
        self.max_corrections = max_corrections  # 0 = pas d'auto-correction (mesure de référence)
        # Tables décrites au LLM : par défaut toutes celles du profil ; filtrage par
        # recherche en option (SCHEMA_FILTER), sans gain mesuré (voir schema_linking.py)
        if schema_selector is None:
            from src.rag.schema_linking import SchemaSelector

            schema_selector = SchemaSelector(db_path=self.db_path)
        self.schema_selector = schema_selector
        # Couche de mesures : le LLM choisit une mesure validée au lieu d'écrire le SQL.
        # Active par défaut si le client sait produire du JSON contraint (Ollama) ;
        # kpi_router=False ou KPI_LAYER=0 la désactive (mesure de référence).
        if kpi_router is None and os.getenv("KPI_LAYER", "1") != "0" and KPIRouter.available(self.llm):
            kpi_router = KPIRouter(self.llm)
        self.kpi_router = kpi_router or None

    def _refusal(
        self, user: UserContext, question: str, check: GuardRailResult, layer: str, sql: str | None = None
    ) -> dict[str, Any]:
        """Trace le refus dans le journal d'audit et construit la réponse standard."""
        self.audit.log_event(
            user_id=user.user_id,
            role=user.role,
            region_id=user.region_id,
            action_type="REFUS_DONNEE_INEXISTANTE",
            status="REFUS",
            prompt_text=question,
            sql_query=sql,
            details={"reason": check.refusal_reason, "layer": layer},
        )
        return {
            "status": "REFUS",
            "question": question,
            "refusal_reason": check.refusal_reason,
            "refusal_layer": layer,
            "answer": check.refusal_message,
            "sql": sql,
            "data": [],
        }

    def _format_result_text(self, results: list[Any], sql: str) -> str:
        """Formate une réponse textuelle claire à partir du résultat SQL."""
        if not results:
            return "Aucun enregistrement ne correspond aux critères demandés."

        # Cas 1 : Valeur scalaire unique (ex: total, moyenne, pourcentage)
        if len(results) == 1 and len(results[0]) == 1:
            val = results[0][0]
            if isinstance(val, float):
                return f"{val:,.2f}".replace(",", " ")
            elif isinstance(val, int):
                return f"{val:,}".replace(",", " ")
            return str(val)

        # Cas 2 : Ligne unique avec plusieurs colonnes
        if len(results) == 1:
            items = [f"{v:,.2f}".replace(",", " ") if isinstance(v, float) else str(v) for v in results[0]]
            return " | ".join(items)

        # Cas 3 : Liste / Tableau multi-lignes
        rows_str = []
        for r in results[:10]:
            items = [f"{v:,.2f}".replace(",", " ") if isinstance(v, float) else str(v) for v in r]
            rows_str.append(" - " + " : ".join(items))

        if len(results) > 10:
            rows_str.append(f"... (+ {len(results) - 10} lignes supplémentaires)")

        return "\n".join(rows_str)

    def ask(self, user_question: str, user: UserContext) -> dict[str, Any]:
        """
        Point d'entrée principal pour traiter une question en langage naturel.
        Garantit le refus déterministe, le contrôle RBAC et la traçabilité.

        Toute réponse contient « raisonnement » : la liste des étapes traversées et leur
        résultat (fenêtre de raisonnement du CPS, module A). Une réponse chiffrée contient en
        plus « sources » : fichiers, champs, filtres et formules, extraits du SQL exécuté
        (CPS §7.3 : chaque réponse référence sa source).
        """
        trace: list[dict[str, str]] = []
        # Darija (lettres latines ou arabes) : traduite mot à mot en français par un lexique
        # (src/semantic/darija.py) ; toute la suite travaille sur la question comprise.
        traduction = traduire_darija(user_question)
        if traduction.est_darija:
            ecriture = "lettres arabes" if traduction.langue == "darija_arabe" else "lettres latines"
            if traduction.inconnus:
                mots = ", ".join(f"« {m} »" for m in traduction.inconnus)
                trace.append(
                    {
                        "etape": f"Darija ({ecriture})",
                        "resultat": "REFUS",
                        "detail": f"mot(s) absent(s) du lexique : {mots}",
                    }
                )
                check = GuardRailResult(
                    False,
                    "DARIJA_MOT_INCONNU",
                    f"Demande refusée : je n'ai pas compris {mots}. Ce mot pourrait "
                    "désigner un pays, un lieu ou une période : plutôt que de deviner, "
                    "je préfère que vous le reformuliez (en français ou avec un autre mot).",
                )
                response = self._refusal(user, user_question, check, layer="darija")
                response.update(raisonnement=trace, traduction=traduction.as_dict())
                return response
            trace.append(
                {
                    "etape": f"Darija ({ecriture})",
                    "resultat": "OK",
                    "detail": f"question comprise : « {traduction.francais} »",
                }
            )
        response = self._ask(traduction.francais, user, trace)
        if traduction.est_darija:
            response["traduction"] = traduction.as_dict()
        response["raisonnement"] = trace
        if response["status"] == "SUCCESS":
            provenance = explain_sql(response["sql"], self.guardrail.catalog, self.db_path)
            response["sources"] = provenance.as_dict()
            response["answer_detail"] = f"{response['answer']}\n\n{provenance.as_text()}"
            self.audit.log_event(
                user_id=user.user_id,
                role=user.role,
                region_id=user.region_id,
                action_type="REPONSE_SOURCEE",
                status="SUCCESS",
                prompt_text=user_question,
                sql_query=response["sql"],
                details={
                    "tables": [t["table"] for t in provenance.tables],
                    "filtres": provenance.filters,
                    "formules": provenance.formulas,
                    "etapes": [s["etape"] for s in trace],
                    **({"question_comprise": traduction.francais} if traduction.est_darija else {}),
                },
            )
        return response

    def _ask(self, user_question: str, user: UserContext, trace: list[dict[str, str]]) -> dict[str, Any]:
        def step(name: str, outcome: str, detail: str = ""):
            trace.append({"etape": name, "resultat": outcome, "detail": detail})

        # =====================================================================
        # ÉTAPE 1 : GUARD-RAIL DE PÉRIMÈTRE & DÉTECTION DES DONNÉES INEXISTANTES
        # =====================================================================
        guard_check: GuardRailResult = self.guardrail.inspect_query(user_question)
        if not guard_check.is_allowed:
            step("Périmètre de la question (couche A)", "REFUS", guard_check.refusal_message)
            return self._refusal(user, user_question, guard_check, layer="A_question")
        step(
            "Périmètre de la question (couche A)",
            "OK",
            "années, marchés et territoires cités présents dans les données",
        )

        # =====================================================================
        # ÉTAPE 2 : INJECTION DU SCHÉMA & GÉNÉRATION DU PROMPT TEXT-TO-SQL
        # =====================================================================
        # Entités reconnues (Agadir -> REG09...) et schéma limité aux tables du profil
        hints = link_entities(user_question, self.guardrail.catalog)
        step(
            "Entités reconnues",
            "OK" if hints else "aucune",
            " ; ".join(f"{h.mention} -> {h.column} = {h.value} ({h.label})" for h in hints),
        )
        allowed = self.rbac.allowed_tables(user)

        # =====================================================================
        # ÉTAPE 2 bis : COUCHE DE MESURES (KPI) — formule validée, pas de SQL écrit par le LLM
        # =====================================================================
        if self.kpi_router is not None:
            kpi_response = self._try_kpi(user_question, hints, allowed, user, step)
            if kpi_response is not None:
                return kpi_response

        schema_tables, method = self.schema_selector.select(user_question, allowed)
        prompt = build_text2sql_prompt(
            user_question, entity_hints=hints, allowed_tables=schema_tables, db_path=self.db_path
        )
        step(
            "Schéma fourni au LLM",
            "OK",
            f"{len(schema_tables)} tables décrites sur {len(allowed)} accessibles au profil {user.role} "
            f"(sélection : {method}) : {', '.join(schema_tables)}",
        )

        # =====================================================================
        # ÉTAPES 3 à 5 : LLM -> couche B -> RBAC -> couche C, avec AUTO-CORRECTION
        # =====================================================================
        # Si le SQL est rejeté pour une erreur DU LLM (valeur dans la mauvaise colonne, SQL
        # invalide), on lui renvoie l'erreur une fois pour qu'il corrige (CPS, exigence 11).
        # Jamais de seconde tentative après un refus de sécurité (RBAC) ni après un refus pour
        # donnée inexistante : ce ne sont pas des erreurs à « contourner ».
        corrections: list[dict[str, str]] = []
        current_prompt = prompt
        generated_sql = None
        for attempt in range(1 + self.max_corrections):
            raw_response = self.llm.generate(current_prompt, temperature=0.0)
            attempt_label = f"Génération SQL par le LLM (tentative {attempt + 1})"

            # Le modèle a-t-il lui-même conclu à un refus ?
            refusal = LLM_REFUSAL_RE.match(raw_response)
            if refusal:
                reason = refusal.group(1).strip().splitlines()[0] if refusal.group(1).strip() else ""
                check = GuardRailResult(
                    is_allowed=False,
                    refusal_reason="DETECTION_LLM",
                    refusal_message="Demande refusée : "
                    + (reason or "les données demandées n'existent pas dans l'entrepôt ONMT."),
                )
                step(attempt_label, "REFUS", check.refusal_message)
                return self._with_corrections(
                    self._refusal(user, user_question, check, layer="LLM", sql=generated_sql), corrections
                )

            generated_sql = extract_sql_from_response(raw_response)
            can_retry = attempt < self.max_corrections
            step(attempt_label, "OK", generated_sql)

            # Couche B : chaque valeur filtrée par le SQL doit exister dans les données
            grounding = self.grounding.check_sql(generated_sql)
            if not grounding.is_allowed:
                correctable = bool((grounding.detected_entities or {}).get("correctable"))
                if correctable and can_retry:
                    step("Vérification des valeurs (couche B)", "À CORRIGER", grounding.refusal_message)
                    corrections.append({"sql": generated_sql, "erreur": grounding.refusal_message})
                    current_prompt = self._correction_prompt(prompt, generated_sql, grounding.refusal_message)
                    continue
                step("Vérification des valeurs (couche B)", "REFUS", grounding.refusal_message)
                return self._with_corrections(
                    self._refusal(user, user_question, grounding, layer="B_sql", sql=generated_sql), corrections
                )
            step("Vérification des valeurs (couche B)", "OK", "chaque valeur filtrée existe dans les données")

            sandbox = self.rbac.sandbox_path(user).name
            try:
                results, generated_sql, err = self._execute_with_repair(generated_sql, user, user_question, step)
            except SecurityException as sec_err:
                step("Contrôle d'accès et exécution (RBAC)", "BLOQUÉ", str(sec_err))
                return self._with_corrections(
                    {
                        "status": "BLOCKED_RBAC",
                        "question": user_question,
                        "sql": generated_sql,
                        "violation_type": type(sec_err).__name__,
                        "answer": f"Accès refusé par le contrôle de sécurité backend : {sec_err!s}",
                        "data": [],
                    },
                    corrections,
                )
            if err is not None:
                step(
                    "Contrôle d'accès et exécution (RBAC)",
                    "ERREUR SQL" + (" (à corriger)" if can_retry else ""),
                    str(err).splitlines()[0],
                )
                if can_retry:
                    corrections.append({"sql": generated_sql, "erreur": str(err)})
                    current_prompt = self._correction_prompt(prompt, generated_sql, f"DuckDB : {err}")
                    continue
                return self._with_corrections(
                    {
                        "status": "ERROR",
                        "question": user_question,
                        "sql": generated_sql,
                        "error": str(err),
                        "answer": f"Erreur lors de l'exécution de la requête : {err!s}",
                        "data": [],
                    },
                    corrections,
                )
            step("Contrôle d'accès et exécution (RBAC)", "OK", f"bac à sable {sandbox} : {len(results)} ligne(s)")

            # Couche C : pas de ligne ou que des NULL -> « pas de donnée », jamais « 0 »
            result_check = check_result(results)
            if not result_check.is_allowed:
                step("Vérification du résultat (couche C)", "REFUS", result_check.refusal_message)
                return self._with_corrections(
                    self._refusal(user, user_question, result_check, layer="C_resultat", sql=generated_sql), corrections
                )

            step("Vérification du résultat (couche C)", "OK", "résultat non vide")
            return self._with_corrections(
                {
                    "status": "SUCCESS",
                    "question": user_question,
                    "sql": generated_sql,
                    "data": results,
                    "colonnes": list(getattr(results, "columns", [])),
                    "answer": self._format_result_text(results, generated_sql),
                },
                corrections,
            )

    def _try_kpi(self, question: str, hints, allowed, user: UserContext, step) -> dict[str, Any] | None:
        """Réponse par la couche de mesures, ou None pour passer au Text-to-SQL.

        Le SQL compilé suit le même chemin que celui du LLM : couche B, bac à sable RBAC,
        couche C. Seuls un refus de sécurité, une valeur inexistante et une absence de
        données sont définitifs ; toute autre difficulté renvoie au Text-to-SQL."""
        name = "Choix d'une mesure (couche KPI)"
        try:
            query, _raw, why = self.kpi_router.route(question, hints, allowed)
        except QuestionTimeout:  # budget épuisé : pas de repli
            raise
        except Exception as err:  # noqa: BLE001 — LLM ou JSON indisponible : repli sur le Text-to-SQL
            step(name, "INDISPONIBLE", f"{type(err).__name__} : {err} ; repli sur le Text-to-SQL")
            return None
        if query is None:
            step(name, "AUCUNE", f"{why} ; repli sur le Text-to-SQL")
            return None
        compiler = self.kpi_router.compiler
        try:
            sql = compiler.compile(query)
        except UnsupportedQuery as err:
            step(name, "NON CALCULABLE", f"{err} ; repli sur le Text-to-SQL")
            return None
        formulas = {m: compiler.formula(m) for m in query.mesures}
        step(
            name,
            "OK",
            f"demande {query.as_dict()} ; formules : " + " ; ".join(f"{m} = {f}" for m, f in formulas.items()),
        )
        step("SQL compilé depuis les définitions validées", "OK", sql)
        kpi_info = {"demande": query.as_dict(), "formules": formulas}

        grounding = self.grounding.check_sql(sql)
        if not grounding.is_allowed:
            if (grounding.detected_entities or {}).get("correctable"):
                step("Vérification des valeurs (couche B)", "REPLI", grounding.refusal_message)
                return None
            step("Vérification des valeurs (couche B)", "REFUS", grounding.refusal_message)
            return {
                **self._refusal(user, question, grounding, layer="B_sql", sql=sql),
                "indicateur": kpi_info,
                "corrections": [],
            }
        step("Vérification des valeurs (couche B)", "OK", "chaque valeur filtrée existe dans les données")

        sandbox = self.rbac.sandbox_path(user).name
        try:
            results = self.rbac.execute_query(sql=sql, user=user, prompt_text=question, audit_logger=self.audit)
        except SecurityException as sec_err:
            step("Contrôle d'accès et exécution (RBAC)", "BLOQUÉ", str(sec_err))
            return {
                "status": "BLOCKED_RBAC",
                "question": question,
                "sql": sql,
                "violation_type": type(sec_err).__name__,
                "indicateur": kpi_info,
                "corrections": [],
                "answer": f"Accès refusé par le contrôle de sécurité backend : {sec_err}",
                "data": [],
            }
        except Exception as err:  # noqa: BLE001 — mesure inexécutable : repli sur le Text-to-SQL
            step(
                "Contrôle d'accès et exécution (RBAC)",
                "ERREUR SQL",
                f"{str(err).splitlines()[0]} ; " "repli sur le Text-to-SQL",
            )
            return None
        step("Contrôle d'accès et exécution (RBAC)", "OK", f"bac à sable {sandbox} : {len(results)} ligne(s)")

        result_check = check_result(results)
        if not result_check.is_allowed:
            step("Vérification du résultat (couche C)", "REFUS", result_check.refusal_message)
            return {
                **self._refusal(user, question, result_check, layer="C_resultat", sql=sql),
                "indicateur": kpi_info,
                "corrections": [],
            }
        step("Vérification du résultat (couche C)", "OK", "résultat non vide")
        return {
            "status": "SUCCESS",
            "question": question,
            "sql": sql,
            "data": results,
            "colonnes": list(getattr(results, "columns", [])),
            "answer": self._format_result_text(results, sql),
            "indicateur": kpi_info,
            "corrections": [],
        }

    def _execute_with_repair(self, sql: str, user: UserContext, question: str, step):
        """Exécute dans le bac à sable. Sur une colonne calendaire mal placée (f.year sur une
        table qui n'a que date…), applique une réécriture ÉQUIVALENTE et réessaie, sans
        repasser par le LLM (voir src/llm/sql_repair.py).

        Renvoie (lignes, SQL exécuté, None) ou (None, dernier SQL essayé, erreur). Un refus
        de sécurité (SecurityException) n'est jamais « réparé » : il est propagé."""
        repairs = 0
        while True:
            try:
                return (
                    self.rbac.execute_query(sql=sql, user=user, prompt_text=question, audit_logger=self.audit),
                    sql,
                    None,
                )
            except SecurityException:
                raise
            except Exception as err:  # noqa: BLE001 — l'erreur SQL nourrit la boucle de réparation
                repair = (
                    repair_sql(sql, str(err), warehouse_columns(str(self.db_path))) if repairs < MAX_REPAIRS else None
                )
                # Le SQL réparé doit encore passer la couche B ; sinon on garde l'erreur
                if repair is None or not self.grounding.check_sql(repair.sql).is_allowed:
                    return None, sql, err
                repairs += 1
                step("Réparation déterministe du SQL", f"OK ({repair.rule})", repair.detail)
                sql = repair.sql

    @staticmethod
    def _correction_prompt(prompt: str, bad_sql: str, error: str) -> str:
        """Même début de prompt (réutilisé par le cache d'Ollama) + la tentative rejetée et l'erreur."""
        return (
            f"{prompt} {bad_sql}\n\n### CETTE REQUÊTE A ÉTÉ REJETÉE\nErreur : {error}\n"
            f"Corrige-la. Réponds uniquement par la requête SQL corrigée.\nSQL :"
        )

    @staticmethod
    def _with_corrections(response: dict[str, Any], corrections: list[dict[str, str]]) -> dict[str, Any]:
        response["corrections"] = corrections
        return response
