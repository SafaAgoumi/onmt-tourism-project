"""
Pipeline Intégral Text-to-SQL Sécurisé - ONMT Tourism Copilot
Orchestre l'ensemble du cycle de vie d'une requête analytique :
Guard-Rail Scope Check -> Génération SQL -> Interception RBAC Backend -> DuckDB -> Audit SHA-256 -> Synthèse
"""

from pathlib import Path
from typing import Optional, Dict, Any, List
import duckdb

from src.security.rbac import RBACEngine, UserContext, SecurityException
from src.audit.audit_logger import AuditLogger
from src.llm.guardrails import ScopeGuardRail, GuardRailResult, SQLGroundingCheck, check_result
from src.llm.prompts import build_text2sql_prompt, build_synthesis_prompt
from src.llm.client import BaseLLMClient, get_llm_client, extract_sql_from_response

BASE_DIR = Path(__file__).resolve().parent.parent.parent
DEFAULT_DB_PATH = BASE_DIR / "data" / "warehouse.duckdb"

class Text2SQLPipeline:
    def __init__(self, 
                 db_path: Optional[Path] = None,
                 llm_client: Optional[BaseLLMClient] = None,
                 rbac_engine: Optional[RBACEngine] = None,
                 audit_logger: Optional[AuditLogger] = None,
                 guardrail: Optional[ScopeGuardRail] = None):
        self.db_path = db_path or DEFAULT_DB_PATH
        self.llm = llm_client or get_llm_client()
        self.rbac = rbac_engine or RBACEngine()
        self.audit = audit_logger or AuditLogger()
        self.guardrail = guardrail or ScopeGuardRail()
        self.grounding = SQLGroundingCheck(self.guardrail.catalog)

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

    def _get_connection(self):
        return duckdb.connect(str(self.db_path), read_only=True)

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
        prompt = build_text2sql_prompt(user_question)

        # =====================================================================
        # ÉTAPE 3 : INFERENCE DU MODÈLE DE LANGAGE
        # =====================================================================
        raw_response = self.llm.generate(prompt, temperature=0.0)

        # Vérification si le modèle a lui-même conclu à un refus
        if "REFUS" in raw_response.upper():
            return {
                "status": "REFUS",
                "question": user_question,
                "refusal_reason": "DETECTION_LLM",
                "answer": "Demande refusée : Les données demandées ne sont pas répertoriées dans le Data Warehouse ONMT.",
                "sql": None,
                "data": []
            }

        generated_sql = extract_sql_from_response(raw_response)

        # Couche B : chaque valeur filtrée par le SQL doit exister dans les données
        grounding = self.grounding.check_sql(generated_sql)
        if not grounding.is_allowed:
            return self._refusal(user, user_question, grounding, layer="B_sql", sql=generated_sql)

        # =====================================================================
        # ÉTAPE 4 & 5 : INTERCEPTION RBAC BACKEND & EXÉCUTION DUCKDB SÉCURISÉE
        # =====================================================================
        con = self._get_connection()
        try:
            results = self.rbac.execute_query(
                con=con,
                sql=generated_sql,
                user=user,
                prompt_text=user_question,
                audit_logger=self.audit
            )

            # Couche C : pas de ligne ou que des NULL -> « pas de donnée », jamais « 0 »
            result_check = check_result(results)
            if not result_check.is_allowed:
                return self._refusal(user, user_question, result_check, layer="C_resultat", sql=generated_sql)

            formatted_answer = self._format_result_text(results, generated_sql)

            return {
                "status": "SUCCESS",
                "question": user_question,
                "sql": generated_sql,
                "data": results,
                "answer": formatted_answer
            }

        except SecurityException as sec_err:
            return {
                "status": "BLOCKED_RBAC",
                "question": user_question,
                "sql": generated_sql,
                "violation_type": type(sec_err).__name__,
                "answer": f"Accès refusé par le contrôle de sécurité backend : {str(sec_err)}",
                "data": []
            }

        except Exception as err:
            return {
                "status": "ERROR",
                "question": user_question,
                "sql": generated_sql,
                "error": str(err),
                "answer": f"Erreur lors de l'exécution de la requête : {str(err)}",
                "data": []
            }

        finally:
            con.close()
