"""
Tests du filtrage du schéma : respect du RBAC, dimensions toujours présentes, replis sûrs.
"""

import sys
import unittest
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from src.rag.corpus import Chunk
from src.rag.retrievers import Hit
from src.rag.schema_linking import DIMENSIONS, SchemaSelector

ALL = set(DIMENSIONS) | {
    "fact_arrivals",
    "fact_hotel_perf",
    "fact_budget",
    "fact_events",
    "fact_capacity",
    "fact_campaigns",
    "fact_partnerships",
}


class FixedRetriever:
    name = "fixe"

    def __init__(self, order, fail=False):
        self.order, self.fail = order, fail

    def search(self, query, k, kinds=None):
        if self.fail:
            raise RuntimeError("panne")
        return [
            Hit(Chunk(f"table:{t}", "table", t, t, t, {"table": t}), 1.0, r) for r, t in enumerate(self.order[:k], 1)
        ]


class TestSchemaSelector(unittest.TestCase):
    ORDER = (
        "fact_budget",
        "dim_region",
        "fact_arrivals",
        "fact_events",
        "fact_hotel_perf",
        "fact_capacity",
        "fact_campaigns",
    )

    def test_garde_k_tables_de_faits_plus_les_dimensions(self):
        tables, method = SchemaSelector(k=2, retriever=FixedRetriever(self.ORDER)).select("q", ALL)
        self.assertEqual(tables, list(DIMENSIONS) + ["fact_budget", "fact_arrivals"])
        self.assertEqual(method, "fixe")

    def test_ne_sort_jamais_des_tables_du_profil(self):
        allowed = ALL - {"fact_budget"}  # profil Analyste
        tables, _ = SchemaSelector(k=3, retriever=FixedRetriever(self.ORDER)).select("q", allowed)
        self.assertNotIn("fact_budget", tables)
        self.assertTrue(set(tables) <= allowed)
        self.assertEqual(tables[-3:], ["fact_arrivals", "fact_events", "fact_hotel_perf"])

    def test_panne_de_recherche_donne_le_schema_complet(self):
        tables, method = SchemaSelector(retriever=FixedRetriever([], fail=True)).select("q", ALL)
        self.assertEqual(set(tables), ALL)
        self.assertIn("indisponible", method)

    def test_aucune_table_reconnue_donne_le_schema_complet(self):
        tables, method = SchemaSelector(retriever=FixedRetriever(["dim_region"])).select("q", ALL)
        self.assertEqual(set(tables), ALL)
        self.assertIn("aucune table", method)

    def test_mode_complet(self):
        tables, method = SchemaSelector(mode="complet").select("q", ALL)
        self.assertEqual((set(tables), method), (ALL, "complet"))

    def test_bm25_reel_sur_une_question_gold(self):
        tables, _ = SchemaSelector(mode="bm25").select(
            "Quel est le taux d'occupation hôtelière moyen à Marrakech en 2023 ?", ALL
        )
        self.assertIn("fact_hotel_perf", tables)


class TestTraceDuPipeline(unittest.TestCase):
    def test_raisonnement_indique_les_tables_retenues(self):
        import gc
        import tempfile

        from src.audit.audit_logger import AuditLogger
        from src.llm.client import OfflineGoldBenchmarkClient
        from src.llm.text2sql import Text2SQLPipeline
        from src.security.rbac import UserContext

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            pipeline = Text2SQLPipeline(
                llm_client=OfflineGoldBenchmarkClient(),
                audit_logger=AuditLogger(Path(tmp) / "audit.db"),
                schema_selector=SchemaSelector(mode="bm25"),
            )
            res = pipeline.ask(
                "Quel est le nombre total d'arrivées touristiques au Maroc sur l'année 2023 ?",
                UserContext("dg", "Direction"),
            )
            step = next(s for s in res["raisonnement"] if s["etape"] == "Schéma fourni au LLM")
            self.assertIn("fact_arrivals", step["detail"])
            self.assertIn("sélection : bm25", step["detail"])
            self.assertEqual(res["status"], "SUCCESS")
            del pipeline
            gc.collect()


if __name__ == "__main__":
    unittest.main()
