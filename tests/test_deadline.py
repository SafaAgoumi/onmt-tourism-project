"""Tests de la limite de temps par question (src/llm/deadline.py) et de son passage
à travers le pipeline : un délai dépassé ne doit pas être pris pour une panne du LLM
(qui renverrait vers le Text-to-SQL) mais arrêter la question."""

import gc
import tempfile
import time
import unittest
from pathlib import Path

from src.llm.deadline import DeadlineLLM, QuestionTimeout

AUCUNE = {
    "mesures": ["aucune"],
    "annees": [],
    "mois": [],
    "filtres": {},
    "par": [],
    "ordre": "aucun",
    "limite": 0,
    "comparer": "aucune",
}


class SlowLLM:
    """Doublure : chaque appel dure `delay` secondes ; note le délai réseau reçu."""

    model = "lent"

    def __init__(self, delay=0.0, json_answer=None, fail=False):
        self.delay, self.json_answer, self.fail = delay, json_answer, fail
        self.timeout_s = 300
        self.seen_timeouts, self.calls = [], []

    def _work(self, kind):
        self.calls.append(kind)
        self.seen_timeouts.append(self.timeout_s)
        time.sleep(self.delay)
        if self.fail:
            raise OSError("timed out")

    def generate(self, prompt, temperature=0.0):
        self._work("sql")
        return "SELECT 1;"

    def generate_json(self, prompt, schema):
        self._work("json")
        return self.json_answer or AUCUNE


class TestDeadlineLLM(unittest.TestCase):
    def test_sans_budget_rien_ne_change(self):
        inner = SlowLLM()
        llm = DeadlineLLM(inner)
        self.assertEqual(llm.generate("p"), "SELECT 1;")
        self.assertEqual(inner.seen_timeouts, [300])
        self.assertEqual(llm.model, "lent")

    def test_delai_reseau_ramene_au_temps_restant_puis_restaure(self):
        inner = SlowLLM()
        llm = DeadlineLLM(inner)
        with llm.budget(10):
            llm.generate("p")
        self.assertLessEqual(inner.seen_timeouts[0], 10)
        self.assertEqual(inner.timeout_s, 300)

    def test_budget_epuise_avant_un_appel(self):
        inner = SlowLLM(delay=0.3)
        llm = DeadlineLLM(inner)
        with llm.budget(0.2), self.assertRaises(QuestionTimeout):
            llm.generate("p")  # dure 0,3 s : le budget est épuisé à la fin
            llm.generate("p")  # n'est jamais lancé
        self.assertEqual(inner.calls, ["sql"])

    def test_erreur_reseau_apres_le_delai_devient_question_timeout(self):
        llm = DeadlineLLM(SlowLLM(delay=0.3, fail=True))
        with llm.budget(0.2), self.assertRaises(QuestionTimeout):
            llm.generate("p")

    def test_erreur_reseau_dans_le_delai_reste_une_erreur(self):
        llm = DeadlineLLM(SlowLLM(fail=True))
        with llm.budget(10), self.assertRaises(OSError):
            llm.generate("p")

    def test_json_expose_seulement_si_le_client_le_sait(self):
        class SqlOnly:
            def generate(self, prompt, temperature=0.0):
                return ""

        from src.llm.kpi_router import KPIRouter

        self.assertTrue(KPIRouter.available(DeadlineLLM(SlowLLM())))
        self.assertFalse(KPIRouter.available(DeadlineLLM(SqlOnly())))


class TestPipelineDelai(unittest.TestCase):
    def ask(self, inner, budget):
        from src.audit.audit_logger import AuditLogger
        from src.llm.kpi_router import KPIRouter
        from src.llm.text2sql import Text2SQLPipeline
        from src.rag.schema_linking import SchemaSelector
        from src.security.rbac import UserContext

        llm = DeadlineLLM(inner)
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            p = Text2SQLPipeline(
                llm_client=llm,
                audit_logger=AuditLogger(Path(tmp) / "audit.db"),
                schema_selector=SchemaSelector(mode="complet"),
                kpi_router=KPIRouter(llm),
            )
            try:
                with llm.budget(budget):
                    return p.ask(
                        "Combien de sièges sont garantis par les partenariats actifs ?", UserContext("u", "Direction")
                    )
            finally:
                del p
                gc.collect()

    def test_delai_dans_la_couche_kpi_arrete_la_question(self):
        """Le délai expire pendant le choix de la mesure : pas de repli sur le Text-to-SQL."""
        inner = SlowLLM(delay=0.3, fail=True)
        with self.assertRaises(QuestionTimeout):
            self.ask(inner, 0.2)
        self.assertEqual(inner.calls, ["json"])

    def test_delai_epuise_avant_le_text_to_sql(self):
        inner = SlowLLM(delay=0.3)  # « aucune » mesure, mais trop tard
        with self.assertRaises(QuestionTimeout):
            self.ask(inner, 0.2)
        self.assertEqual(inner.calls, ["json"])

    def test_dans_le_budget_la_question_aboutit(self):
        res = self.ask(SlowLLM(), 30)
        self.assertNotEqual(res["status"], "DELAI_DEPASSE")


if __name__ == "__main__":
    unittest.main()
