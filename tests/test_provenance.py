"""
Tests de la provenance des réponses (sources, filtres, formules) et du raisonnement affiché.
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from src.audit.audit_logger import AuditLogger
from src.llm.client import OfflineGoldBenchmarkClient
from src.llm.provenance import explain_sql, same_sources
from src.llm.text2sql import Text2SQLPipeline
from src.security.rbac import UserContext

GOLD = BASE_DIR / "eval" / "questions_gold.jsonl"
OCCUPATION = (
    "SELECT ROUND(SUM(occupied_room_nights) * 100.0 / NULLIF(SUM(available_room_nights), 0), 2) "
    "AS taux_occupation FROM fact_hotel_perf WHERE region_id = 'REG09' AND YEAR(date) = 2023 "
    "AND MONTH(date) = 2"
)


class TestExtraction(unittest.TestCase):
    def test_fichier_module_filtres_formule(self):
        p = explain_sql(OCCUPATION)
        self.assertEqual(
            p.tables,
            [
                {
                    "table": "fact_hotel_perf",
                    "module": "Performance",
                    "fichier": "data/synthetic/fact_hotel_perf.parquet",
                }
            ],
        )
        self.assertEqual(p.filters, ["région = Souss-Massa (REG09)", "année = 2023", "mois = février"])
        self.assertEqual(p.formulas[0]["nom"], "taux_occupation")
        self.assertIn("× 100", p.formulas[0]["expression"])  # « 100.0 » ne devient pas « 0 »
        self.assertNotIn("ROUND", p.formulas[0]["expression"])

    def test_definitions_intermediaires_remplacees(self):
        sql = (
            "WITH arr AS (SELECT SUM(arrivals_count) AS a FROM fact_arrivals WHERE YEAR(date) = 2023), "
            "nit AS (SELECT SUM(overnight_stays) AS n FROM fact_hotel_perf WHERE YEAR(date) = 2023) "
            "SELECT ROUND(nit.n * 1.0 / arr.a, 2) AS nuitees_par_touriste FROM arr, nit"
        )
        p = explain_sql(sql)
        self.assertEqual([f["nom"] for f in p.formulas], ["nuitees_par_touriste"])
        self.assertIn("somme(nuitées)", p.formulas[0]["expression"])
        self.assertEqual({t["module"] for t in p.tables}, {"Commercial", "Performance"})

    def test_chaines_conservees_dans_les_formules(self):
        sql = (
            "SELECT SUM(CASE WHEN market_code = 'FRA' THEN arrivals_count ELSE 0 END) * 100.0 / "
            "SUM(arrivals_count) AS part FROM fact_arrivals a JOIN dim_market m ON a.market_id = m.market_id"
        )
        self.assertIn("'FRA'", explain_sql(sql).formulas[0]["expression"])

    def test_toutes_les_requetes_gold_sont_analysees(self):
        for line in GOLD.read_text(encoding="utf-8").splitlines():
            q = json.loads(line)
            with self.subTest(question=q["id"]):
                self.assertTrue(explain_sql(q["sql"]).tables)

    def test_comparaison_de_sources(self):
        autre_region = OCCUPATION.replace("REG09", "REG07")
        formule_differente = OCCUPATION.replace("occupied_room_nights", "overnight_stays")
        self.assertFalse(same_sources(autre_region, OCCUPATION))
        self.assertTrue(same_sources(formule_differente, OCCUPATION))  # mêmes sources, calcul différent


class TestReponseSourcee(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.audit = AuditLogger(Path(cls._tmp.name) / "audit.db")
        cls.pipeline = Text2SQLPipeline(llm_client=OfflineGoldBenchmarkClient(), audit_logger=cls.audit)
        cls.user = UserContext("dg", "Direction")

    @classmethod
    def tearDownClass(cls):
        import gc

        del cls.pipeline, cls.audit
        gc.collect()
        cls._tmp.cleanup()

    def test_reponse_avec_sources_et_raisonnement(self):
        res = self.pipeline.ask(
            "Combien de touristes espagnols ont visité la région " "Tanger-Tétouan-Al Hoceïma en 2023 ?", self.user
        )
        self.assertEqual(res["status"], "SUCCESS")
        self.assertIn("marché = Espagne (MKT02)", res["sources"]["filters"])
        self.assertIn("Fichier : data/synthetic/fact_arrivals.parquet", res["answer_detail"])
        etapes = [s["etape"] for s in res["raisonnement"]]
        self.assertEqual(etapes[0], "Périmètre de la question (couche A)")
        self.assertEqual(etapes[-1], "Vérification du résultat (couche C)")
        self.assertTrue(all(s["resultat"] == "OK" for s in res["raisonnement"]))

    def test_refus_avec_raisonnement_et_sans_sources(self):
        res = self.pipeline.ask("Combien d'arrivées de touristes turcs en 2023 ?", self.user)
        self.assertEqual(res["status"], "REFUS")
        self.assertNotIn("sources", res)
        self.assertEqual(res["raisonnement"][-1]["resultat"], "REFUS")

    def test_sources_tracees_dans_l_audit(self):
        self.pipeline.ask("Quel est le nombre total d'arrivées touristiques au Maroc sur l'année 2023 ?", self.user)
        import sqlite3

        con = sqlite3.connect(str(Path(self._tmp.name) / "audit.db"))
        try:
            rows = con.execute("SELECT details FROM audit_log WHERE action_type = 'REPONSE_SOURCEE'").fetchall()
        finally:
            con.close()
        self.assertTrue(rows)
        self.assertIn("fact_arrivals", rows[-1][0])
        self.assertTrue(self.audit.verify_integrity()["valid"])


if __name__ == "__main__":
    unittest.main()
