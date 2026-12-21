"""
Tests de la réparation déterministe : seules les réécritures équivalentes sont appliquées.

Les messages d'erreur viennent du vrai DuckDB (pas de messages recopiés à la main), pour
que le test casse si leur format change avec une nouvelle version.
"""

import gc
import sys
import tempfile
import unittest
from pathlib import Path

import duckdb

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from src.llm.sql_repair import repair_sql, warehouse_columns

DB = BASE_DIR / "data" / "warehouse.duckdb"


class TestRepairRules(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.con = duckdb.connect(str(DB), read_only=True)
        cls.cols = warehouse_columns(str(DB))

    @classmethod
    def tearDownClass(cls):
        cls.con.close()

    def error_of(self, sql):
        try:
            self.con.execute(sql)
        except duckdb.Error as err:
            return str(err)
        self.fail(f"le SQL devait échouer : {sql}")

    def repaired(self, sql):
        return repair_sql(sql, self.error_of(sql), self.cols)

    def run_sql(self, sql):
        return self.con.execute(sql).fetchall()

    # --- réécritures équivalentes ---------------------------------------------------
    def test_r1_annee_qualifiee(self):
        sql = "SELECT SUM(f.capacity_seats) FROM fact_air_connectivity f WHERE f.year = 2023"
        rep = self.repaired(sql)
        self.assertEqual(rep.rule, "R1")
        self.assertIn("YEAR(f.date) = 2023", rep.sql)
        self.assertEqual(
            self.run_sql(rep.sql),
            self.run_sql("SELECT SUM(capacity_seats) FROM fact_air_connectivity WHERE YEAR(date) = 2023"),
        )

    def test_r1_mois_non_qualifie_sans_toucher_alias_de_sortie(self):
        sql = "SELECT month AS month, SUM(arrivals_count) FROM fact_arrivals WHERE month = 8 GROUP BY month"
        rep = self.repaired(sql)
        self.assertEqual(rep.rule, "R1")
        self.assertIn("AS month", rep.sql)  # l'alias de sortie est conservé
        self.assertNotIn("WHERE month", rep.sql)
        self.run_sql(rep.sql)

    def test_r2_date_sur_table_annuelle(self):
        sql = "SELECT SUM(total_rooms) FROM fact_capacity WHERE YEAR(date) = 2023"
        rep = self.repaired(sql)
        self.assertEqual(rep.rule, "R2")
        self.assertEqual(
            self.run_sql(rep.sql), self.run_sql("SELECT SUM(total_rooms) FROM fact_capacity WHERE year = 2023")
        )

    # --- réécritures refusées ----------------------------------------------------------
    def test_ne_deplace_pas_une_colonne_de_jointure(self):
        # Piège « jets privés » : b.market_id -> m.market_id rendrait la jointure toujours vraie
        sql = (
            "SELECT SUM(b.allocated_amount_mad) FROM fact_budget b "
            "JOIN dim_market m ON b.market_id = m.market_id WHERE YEAR(b.date) = 2024"
        )
        self.assertIsNone(self.repaired(sql))

    def test_ne_devine_pas_un_nom_approchant(self):
        self.assertIsNone(self.repaired("SELECT SUM(overnights) FROM fact_hotel_perf"))

    def test_ignore_les_alias_de_cte(self):
        sql = "WITH t AS (SELECT region_id FROM fact_capacity) SELECT t.year FROM t"
        self.assertIsNone(self.repaired(sql))

    def test_colonne_nue_avec_plusieurs_tables(self):
        sql = (
            "SELECT SUM(a.arrivals_count) FROM fact_arrivals a JOIN dim_market m "
            "ON a.market_id = m.market_id WHERE year = 2023"
        )
        # year existe dans dim_date seulement ; deux tables candidates à la colonne nue : on ne devine pas
        err = self.error_of(sql)
        self.assertIsNone(repair_sql(sql, err, self.cols))


class ScriptedLLM:
    model = "script"

    def __init__(self, answers):
        self.answers = list(answers)
        self.calls = 0

    def generate(self, prompt, temperature=0.0):
        self.calls += 1
        return self.answers.pop(0)


class TestPipelineRepair(unittest.TestCase):
    def ask(self, answers, question):
        from src.audit.audit_logger import AuditLogger
        from src.llm.text2sql import Text2SQLPipeline
        from src.rag.schema_linking import SchemaSelector
        from src.security.rbac import UserContext

        llm = ScriptedLLM(answers)
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            pipeline = Text2SQLPipeline(
                llm_client=llm,
                audit_logger=AuditLogger(Path(tmp) / "audit.db"),
                schema_selector=SchemaSelector(mode="complet"),
            )
            res = pipeline.ask(question, UserContext("dg", "Direction"))
            del pipeline
            gc.collect()
        return res, llm

    def test_reparee_sans_second_appel_au_llm(self):
        res, llm = self.ask(
            ["SELECT SUM(f.capacity_seats) AS sieges FROM fact_air_connectivity f WHERE f.year = 2023;"],
            "Combien de sièges d'avion ont été offerts vers le Maroc en 2023 ?",
        )
        self.assertEqual(res["status"], "SUCCESS")
        self.assertEqual(llm.calls, 1)
        self.assertEqual(res["corrections"], [])
        self.assertIn("YEAR(f.date)", res["sql"])  # c'est le SQL réparé qui est sourcé
        step = next(s for s in res["raisonnement"] if s["etape"] == "Réparation déterministe du SQL")
        self.assertEqual(step["resultat"], "OK (R1)")

    def test_erreur_non_reparable_part_en_auto_correction(self):
        res, llm = self.ask(
            [
                "SELECT SUM(overnights) FROM fact_hotel_perf WHERE YEAR(date) = 2023;",
                "SELECT SUM(overnight_stays) FROM fact_hotel_perf WHERE YEAR(date) = 2023;",
            ],
            "Combien de nuitées hôtelières en 2023 ?",
        )
        self.assertEqual(res["status"], "SUCCESS")
        self.assertEqual(llm.calls, 2)
        self.assertEqual(len(res["corrections"]), 1)
        self.assertIn("overnights", res["corrections"][0]["sql"])


if __name__ == "__main__":
    unittest.main()
