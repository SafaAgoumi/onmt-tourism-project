"""
Tests de l'auto-correction : le LLM reçoit l'erreur et retente UNE fois,
uniquement pour ses propres erreurs (jamais après un refus de sécurité ou une donnée inexistante).
"""

import sys
import tempfile
import unittest
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from src.audit.audit_logger import AuditLogger  # noqa: E402
from src.llm.client import BaseLLMClient  # noqa: E402
from src.llm.guardrails import SQLGroundingCheck  # noqa: E402
from src.llm.text2sql import Text2SQLPipeline  # noqa: E402
from src.security.rbac import UserContext  # noqa: E402

GOOD = ("SELECT SUM(a.arrivals_count) FROM fact_arrivals a JOIN dim_market m ON a.market_id = m.market_id "
        "WHERE m.market_id = 'MKT04' AND YEAR(a.date) = 2024")
WRONG_COLUMN = GOOD.replace("m.market_id = 'MKT04'", "m.market_code = 'MKT04'")   # erreur vue en vrai (L03)


class ScriptedLLM(BaseLLMClient):
    """Faux LLM qui renvoie des réponses écrites d'avance et garde les prompts reçus."""

    def __init__(self, *responses):
        self.responses, self.prompts = list(responses), []

    def generate(self, prompt, temperature=0.0):
        self.prompts.append(prompt)
        return self.responses.pop(0)


class TestAutoCorrection(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.audit = AuditLogger(Path(cls._tmp.name) / "audit.db")
        cls.user = UserContext("u", "Direction")
        cls.question = "Combien de touristes allemands sont venus en 2024 ?"

    @classmethod
    def tearDownClass(cls):
        import gc
        del cls.audit
        gc.collect()
        cls._tmp.cleanup()

    def pipeline(self, llm, max_corrections=1):
        return Text2SQLPipeline(llm_client=llm, audit_logger=self.audit, max_corrections=max_corrections)

    def test_valeur_dans_la_mauvaise_colonne_est_signalee_corrigeable(self):
        r = SQLGroundingCheck().check_sql(WRONG_COLUMN)
        self.assertEqual(r.refusal_reason, "VALEUR_MAL_PLACEE")
        self.assertIn("market_id", r.refusal_message)

    def test_correction_reussie(self):
        llm = ScriptedLLM(WRONG_COLUMN, GOOD)
        res = self.pipeline(llm).ask(self.question, self.user)
        self.assertEqual(res["status"], "SUCCESS")
        self.assertEqual(len(res["corrections"]), 1)
        self.assertIn("market_id", llm.prompts[1].split("REJETÉE")[-1])     # la piste a été transmise
        self.assertTrue(llm.prompts[1].startswith(llm.prompts[0]))         # même début : cache Ollama

    def test_sans_correction_le_refus_reste(self):
        res = self.pipeline(ScriptedLLM(WRONG_COLUMN), max_corrections=0).ask(self.question, self.user)
        self.assertEqual(res["status"], "REFUS")
        self.assertEqual(res["refusal_reason"], "VALEUR_MAL_PLACEE")

    def test_erreur_sql_corrigee(self):
        broken = "SELECT SUM(arrivals) FROM fact_arrivals WHERE YEAR(date) = 2024"     # colonne inexistante
        llm = ScriptedLLM(broken, GOOD)
        res = self.pipeline(llm).ask(self.question, self.user)
        self.assertEqual(res["status"], "SUCCESS")
        self.assertIn("arrivals", res["corrections"][0]["erreur"])        # message DuckDB conservé
        self.assertIn("Erreur : DuckDB :", llm.prompts[1])                # et transmis au LLM

    def test_une_seule_seconde_chance(self):
        res = self.pipeline(ScriptedLLM(WRONG_COLUMN, WRONG_COLUMN)).ask(self.question, self.user)
        self.assertEqual(res["status"], "REFUS")
        self.assertEqual(len(res["corrections"]), 1)

    def test_pas_de_seconde_chance_apres_refus_rbac(self):
        regional = UserContext("r", "Regional", "REG09")
        llm = ScriptedLLM("SELECT SUM(allocated_amount_mad) FROM fact_budget", GOOD)
        res = self.pipeline(llm).ask("Quel est le budget alloué en 2023 ?", regional)
        self.assertEqual(res["status"], "BLOCKED_RBAC")
        self.assertEqual(len(llm.prompts), 1)          # le LLM n'a pas été réinterrogé

    def test_pas_de_seconde_chance_pour_donnee_inexistante(self):
        llm = ScriptedLLM("SELECT * FROM fact_budget WHERE budget_item = 'Hélicoptères'", GOOD)
        res = self.pipeline(llm).ask("Budget hélicoptères en 2024 ?", self.user)
        self.assertEqual(res["refusal_reason"], "VALEUR_INEXISTANTE")
        self.assertEqual(len(llm.prompts), 1)


if __name__ == "__main__":
    unittest.main()
