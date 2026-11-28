"""
Tests du monitoring proactif (CPS §7.3, critère n°3) : détection, niveau explicatif,
reproductibilité des chiffres, diffusion par profil et traçabilité.
"""

import gc
import json
import random
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

import duckdb

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from eval.run_alert_eval import score  # noqa: E402
from src.audit.audit_logger import AuditLogger  # noqa: E402
from src.monitoring.alerts import (DEFAULT_DB, Detector, anomalous_cells, deliver,  # noqa: E402
                                   detect_alerts, most_explanatory)
from src.security.rbac import RBACEngine, UserContext  # noqa: E402

ANOMALIES = json.loads((BASE_DIR / "eval" / "anomalies.json").read_text(encoding="utf-8"))


def toy_warehouse(anomaly=None):
    """5 régions × 3 ans × 12 mois, parts stables + bruit ±3 %, croissance annuelle +20 %."""
    rng = random.Random(0)
    con = duckdb.connect(":memory:")
    con.execute("CREATE TABLE t (date DATE, region_id VARCHAR, v DOUBLE)")
    rows = []
    for y in (2022, 2023, 2024):
        for m in range(1, 13):
            for i, w in enumerate([0.4, 0.25, 0.15, 0.12, 0.08]):
                v = 1000 * w * (1.2 ** (y - 2022)) * (1 + 0.3 * (m in (7, 8))) * rng.uniform(0.97, 1.03)
                if anomaly == (y, m, f"R{i}"):
                    v *= 0.75
                rows.append((f"{y}-{m:02d}-01", f"R{i}", v))
    con.executemany("INSERT INTO t VALUES (?, ?, ?)", rows)
    return con


TOY = Detector("toy", "Volume", "t", "SUM(v)", None, ("region_id",))


class TestDetectionGenerique(unittest.TestCase):
    def test_aucune_alerte_sans_anomalie(self):
        self.assertEqual(anomalous_cells(toy_warehouse(), [TOY]), [])

    def test_anomalie_isolee_detectee_malgre_croissance_et_saison(self):
        cells = anomalous_cells(toy_warehouse(anomaly=(2023, 8, "R2")), [TOY])
        self.assertEqual([(c.year, c.month, c.keys["region_id"]) for c in cells], [(2023, 8, "R2")])
        self.assertAlmostEqual(cells[0].deviation, -0.25, delta=0.05)


class TestEntrepot(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.alerts = detect_alerts()

    def test_toutes_les_anomalies_injectees_sans_fausse_alerte(self):
        summary, detected, false_alerts = score(self.alerts, ANOMALIES)
        self.assertEqual(summary["detectees"], len(ANOMALIES), detected)
        self.assertEqual(false_alerts, [])

    def test_baisse_generale_signalee_au_niveau_national(self):
        allemagne = [a for a in self.alerts if a.perimetre.get("market_id") == "MKT04"]
        self.assertEqual(len(allemagne), 1)                         # pas 12 alertes régionales
        self.assertEqual(allemagne[0].perimetre, {"market_id": "MKT04"})
        self.assertEqual(allemagne[0].mois, ["2024-01", "2024-02", "2024-03"])   # un seul épisode

    def test_hausse_locale_signalee_au_niveau_detaille(self):
        uk = [a for a in self.alerts if a.perimetre.get("market_id") == "MKT03"]
        self.assertEqual([a.perimetre for a in uk], [{"market_id": "MKT03", "region_id": "REG07"}])

    def test_chiffres_reproductibles_par_le_sql_fourni(self):
        con = duckdb.connect(str(DEFAULT_DB), read_only=True)
        try:
            for a in self.alerts:
                with self.subTest(alerte=a.alert_id):
                    values = [r[2] for r in con.execute(a.sql).fetchall()]
                    self.assertAlmostEqual(sum(values) / len(values), a.observe, delta=0.01)
                    self.assertTrue(a.sources["tables"][0]["fichier"].endswith(f"{a.table}.parquet"))
        finally:
            con.close()


class TestDiffusion(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.audit = AuditLogger(Path(cls._tmp.name) / "audit.db")
        cls.rbac = RBACEngine()
        cls.alerts = detect_alerts()

    @classmethod
    def tearDownClass(cls):
        del cls.audit
        gc.collect()
        cls._tmp.cleanup()

    def test_delegue_regional_ne_voit_que_sa_region(self):
        visible = deliver(self.alerts, UserContext("agadir", "Regional", "REG09"), self.rbac)
        self.assertTrue(visible)
        self.assertTrue(all(a.perimetre.get("region_id") == "REG09" for a in visible))

    def test_analyste_ne_recoit_pas_les_alertes_budgetaires(self):
        visible = deliver(self.alerts, UserContext("analyste", "Analyste"), self.rbac)
        self.assertNotIn("fact_budget", {a.table for a in visible})
        self.assertLess(len(visible), len(self.alerts))

    def test_diffusion_tracee_dans_l_audit(self):
        deliver(self.alerts, UserContext("dg", "Direction"), self.rbac, self.audit)
        con = sqlite3.connect(str(Path(self._tmp.name) / "audit.db"))
        try:
            details = con.execute("SELECT details FROM audit_log WHERE action_type = 'ALERTES_DIFFUSEES'").fetchall()
        finally:
            con.close()
        self.assertEqual(json.loads(details[-1][0])["nombre"], len(self.alerts))
        self.assertTrue(self.audit.verify_integrity()["valid"])


class TestNiveauExplicatif(unittest.TestCase):
    def test_detail_qui_repete_l_agregat_est_supprime(self):
        parent = Detector("p", "V", "t", "SUM(v)", None, ("market_id",))
        child = Detector("c", "V", "t", "SUM(v)", None, ("market_id", "region_id"))
        from src.monitoring.alerts import Cell
        p = Cell(parent, {"market_id": "M"}, 2024, 1, 85, 100, -0.15)
        c1 = Cell(child, {"market_id": "M", "region_id": "R1"}, 2024, 1, 8.4, 10, -0.16)
        local = Cell(child, {"market_id": "N", "region_id": "R1"}, 2024, 1, 13, 10, 0.30)
        self.assertEqual(most_explanatory([p, c1, local]), [p, local])


if __name__ == "__main__":
    unittest.main()
