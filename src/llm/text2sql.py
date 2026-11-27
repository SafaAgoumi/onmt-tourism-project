"""
Pipeline Intégral Text-to-SQL Sécurisé - ONMT Tourism Copilot
Orchestre l'ensemble du cycle de vie d'une requête analytique :
Guard-Rail Scope Check -> Génération SQL -> Interception RBAC Backend -> DuckDB -> Audit SHA-256 -> Synthèse
"""

from pathlib import Path
from typing import Optional, Dict, Any, List

from src.security.rbac import RBACEngine, UserContext, SecurityException
from src.audit.audit_logger import AuditLogger
from src.llm.guardrails import ScopeGuardRail, GuardRailResult, SQLGroundingCheck, check_result
from src.llm.prompts import build_text2sql_prompt, build_synthesis_prompt
from src.llm.client import BaseLLMClient, get_llm_client, extract_sql_from_response
from src.semantic.entity_linker import link_entities
import re

# Le LLM refuse en commençant sa réponse par « REFUS » (éventuellement dans un bloc ```).
LLM_REFUSAL_RE = re.compile(r"^\s*(?:```\w*\s*)?(?:SQL\s*:\s*)?REFUS\b\s*:?\s*(.*)", re.IGNORECASE | re.DOTALL)

BASE_DIR = Path(__file__).resolve().parent.parent.parent
DEFAULT_DB_PATH = BASE_DIR / "data" / "warehouse.duckdb"

class Text2SQLPipeline:
    def __init__(self, 
                 db_path: Optional[Path] = None,
                 llm_client: Optional[BaseLLMClient] = None,
                 rbac_engine: Optional[RBACEngine] = None,
                 audit_logger: Optional[AuditLogger] = None,
                 guardrail: Optional[ScopeGuardRail] = None,
                 max_corrections: int = 1):
        self.db_path = db_path or DEFAULT_DB_PATH
        self.llm = llm_client or get_llm_client()
        # Le RBAC exécute chaque requête dans le bac à sable du profil (voir src/security/rbac.py)
        self.rbac = rbac_engine or RBACEngine(db_path=self.db_path)
        self.audit = audit_logger or AuditLogger()
        self.guardrail = guardrail or ScopeGuardRail()
        self.grounding = SQLGroundingCheck(self.guardrail.catalog)
        self.max_corrections = max_corrections   # 0 = pas d'auto-correction (mesure de référence)

    def _refusal(self, user: UserContext, question: str, check: GuardRailResult,
                 layer: str, sql: Optional[str] = None) -> Dict[str, Any]:
        """Trace le refus dans le journal d'audit et construit la réponse standard."""
        self.audit.log_event(
            user_id=user.user_id,
            role=user.role,
            region_id=user.region_id,
            action_type="REFUS_DONNEE_INEXISTANTE",
            status="REFUS",
            prompt_text=question,
            sql_query=sql,
            details={"reason": check.refusal_reason, "layer": layer}
        )
        return {
            "status": "REFUS",
            "question": question,
            "refusal_reason": check.refusal_reason,
            "refusal_layer": layer,
            "answer": check.refusal_message,
            "sql": sql,
            "data": []
        }

    def _format_result_text(self, results: List[Any], sql: str) -> str:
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

    def ask(self, user_question: str, user: UserContext) -> Dict[str, Any]:
        """
        Point d'entrée principal pour traiter une question en langage naturel.
        Garantit le refus déterministe, le contrôle RBAC et la traçabilité.
        """
        # =====================================================================
        # ÉTAPE 1 : GUARD-RAIL DE PÉRIMÈTRE & DÉTECTION DES DONNÉES INEXISTANTES
        # =====================================================================
        guard_check: GuardRailResult = self.guardrail.inspect_query(user_question)
        if not guard_check.is_allowed:
            return self._refusal(user, user_question, guard_check, layer="A_question")

        # =====================================================================
        # ÉTAPE 2 : INJECTION DU SCHÉMA & GÉNÉRATION DU PROMPT TEXT-TO-SQL
        # =====================================================================
        # Entités reconnues (Agadir -> REG09...) et schéma limité aux tables du profil
        hints = link_entities(user_question, self.guardrail.catalog)
        prompt = build_text2sql_prompt(user_question, entity_hints=hints,
                                       allowed_tables=self.rbac.allowed_tables(user),
                                       db_path=self.db_path)

        # =====================================================================
        # ÉTAPES 3 à 5 : LLM -> couche B -> RBAC -> couche C, avec AUTO-CORRECTION
        # =====================================================================
        # Si le SQL est rejeté pour une erreur DU LLM (valeur dans la mauvaise colonne, SQL
        # invalide), on lui renvoie l'erreur une fois pour qu'il corrige (CPS, exigence 11).
        # Jamais de seconde tentative après un refus de sécurité (RBAC) ni après un refus pour
        # donnée inexistante : ce ne sont pas des erreurs à « contourner ».
        corrections: List[Dict[str, str]] = []
        current_prompt = prompt
        generated_sql = None
        for attempt in range(1 + self.max_corrections):
            raw_response = self.llm.generate(current_prompt, temperature=0.0)

            # Le modèle a-t-il lui-même conclu à un refus ?
            refusal = LLM_REFUSAL_RE.match(raw_response)
            if refusal:
                reason = refusal.group(1).strip().splitlines()[0] if refusal.group(1).strip() else ""
                check = GuardRailResult(
                    is_allowed=False, refusal_reason="DETECTION_LLM",
                    refusal_message="Demande refusée : " + (
                        reason or "les données demandées n'existent pas dans l'entrepôt ONMT."))
                return self._with_corrections(
                    self._refusal(user, user_question, check, layer="LLM", sql=generated_sql), corrections)

            generated_sql = extract_sql_from_response(raw_response)
            can_retry = attempt < self.max_corrections

            # Couche B : chaque valeur filtrée par le SQL doit exister dans les données
            grounding = self.grounding.check_sql(generated_sql)
            if not grounding.is_allowed:
                correctable = bool((grounding.detected_entities or {}).get("correctable"))
                if correctable and can_retry:
                    corrections.append({"sql": generated_sql, "erreur": grounding.refusal_message})
                    current_prompt = self._correction_prompt(prompt, generated_sql, grounding.refusal_message)
                    continue
                return self._with_corrections(
                    self._refusal(user, user_question, grounding, layer="B_sql", sql=generated_sql), corrections)

            try:
                results = self.rbac.execute_query(
                    sql=generated_sql, user=user, prompt_text=user_question, audit_logger=self.audit)
            except SecurityException as sec_err:
                return self._with_corrections({
                    "status": "BLOCKED_RBAC",
                    "question": user_question,
                    "sql": generated_sql,
                    "violation_type": type(sec_err).__name__,
                    "answer": f"Accès refusé par le contrôle de sécurité backend : {str(sec_err)}",
                    "data": []
                }, corrections)
            except Exception as err:
                if can_retry:
                    corrections.append({"sql": generated_sql, "erreur": str(err)})
                    current_prompt = self._correction_prompt(prompt, generated_sql, f"DuckDB : {err}")
                    continue
                return self._with_corrections({
                    "status": "ERROR",
                    "question": user_question,
                    "sql": generated_sql,
                    "error": str(err),
                    "answer": f"Erreur lors de l'exécution de la requête : {str(err)}",
                    "data": []
                }, corrections)

            # Couche C : pas de ligne ou que des NULL -> « pas de donnée », jamais « 0 »
            result_check = check_result(results)
            if not result_check.is_allowed:
                return self._with_corrections(
                    self._refusal(user, user_question, result_check, layer="C_resultat", sql=generated_sql),
                    corrections)

            return self._with_corrections({
                "status": "SUCCESS",
                "question": user_question,
                "sql": generated_sql,
                "data": results,
                "answer": self._format_result_text(results, generated_sql)
            }, corrections)

    @staticmethod
    def _correction_prompt(prompt: str, bad_sql: str, error: str) -> str:
        """Même début de prompt (réutilisé par le cache d'Ollama) + la tentative rejetée et l'erreur."""
        return (f"{prompt} {bad_sql}\n\n### CETTE REQUÊTE A ÉTÉ REJETÉE\nErreur : {error}\n"
                f"Corrige-la. Réponds uniquement par la requête SQL corrigée.\nSQL :")

    @staticmethod
    def _with_corrections(response: Dict[str, Any], corrections: List[Dict[str, str]]) -> Dict[str, Any]:
        response["corrections"] = corrections
        return response
