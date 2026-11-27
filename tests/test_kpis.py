"""
Tests Unitaires de la Couche Sémantique - ONMT Tourism Copilot
Vérifie la validité des 15 calculs de KPIs sur data/warehouse.duckdb
"""

import sys
import unittest
from pathlib import Path

# Add project root to sys.path
BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

import duckdb
from src.semantic.calculator import (
    get_connection,
    compute_kpi,
    calculate_revpar,
    calculate_adr,
    calculate_occupancy_rate,
    calculate_alos,
    calculate_domestic_share,
    calculate_bed_occupancy,
    calculate_market_share,
    calculate_tcam,
    calculate_ism,
    calculate_hhi,
    calculate_gini,
    calculate_load_factor,
    calculate_budget_execution,
    calculate_cost_per_tourist,
    calculate_campaign_roi
)

class TestSemanticKPIs(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db_path = BASE_DIR / "data" / "warehouse.duckdb"
        cls.con = get_connection(cls.db_path)

    @classmethod
    def tearDownClass(cls):
        cls.con.close()

    def test_01_revpar(self):
        revpar = calculate_revpar(self.con, year=2023)
        self.assertGreater(revpar, 300.0)
        self.assertLess(revpar, 1500.0)

    def test_02_adr(self):
        adr = calculate_adr(self.con, year=2023)
        self.assertGreater(adr, 600.0)
        self.assertLess(adr, 2000.0)

    def test_03_occupancy_rate(self):
        to = calculate_occupancy_rate(self.con, year=2023)
        self.assertGreaterEqual(to, 40.0)
        self.assertLessEqual(to, 85.0)

    def test_04_alos(self):
        alos = calculate_alos(self.con, year=2023, region_id="REG07")
        self.assertGreater(alos, 3.0)
        self.assertLess(alos, 12.0)

    def test_05_domestic_share(self):
        pti = calculate_domestic_share(self.con, year=2023)
        self.assertGreater(pti, 20.0)
        self.assertLess(pti, 60.0)

    def test_06_bed_occupancy(self):
        ptr = calculate_bed_occupancy(self.con, year=2023, region_id="REG07")
        self.assertGreater(ptr, 30.0)
        self.assertLess(ptr, 100.0)

    def test_07_market_share(self):
        pdm_fra = calculate_market_share(self.con, year=2023, market_id="MKT01")
        self.assertGreater(pdm_fra, 25.0)
        self.assertLess(pdm_fra, 40.0)

    def test_08_tcam(self):
        tcam = calculate_tcam(self.con, year_start=2022, year_end=2024)
        self.assertGreater(tcam, 15.0) # strong post-covid recovery

    def test_09_ism(self):
        ism_list = calculate_ism(self.con, year=2023)
        self.assertEqual(len(ism_list), 12)
        # August should have high seasonality (> 110)
        aug_ism = next(item["ism"] for item in ism_list if item["month"] == 8)
        self.assertGreater(aug_ism, 110.0)

    def test_10_hhi(self):
        hhi = calculate_hhi(self.con, year=2023)
        self.assertGreater(hhi, 1000.0)
        self.assertLess(hhi, 3000.0)

    def test_11_gini(self):
        gini = calculate_gini(self.con, year=2023)
        self.assertGreater(gini, 0.20)
        self.assertLess(gini, 0.80)

    def test_12_load_factor(self):
        lf = calculate_load_factor(self.con, year=2023)
        self.assertGreater(lf, 65.0)
        self.assertLess(lf, 95.0)

    def test_13_budget_execution(self):
        teb = calculate_budget_execution(self.con, year=2023)
        self.assertGreater(teb, 80.0)
        self.assertLess(teb, 105.0)

    def test_14_cost_per_tourist(self):
        cat = calculate_cost_per_tourist(self.con, year=2023)
        self.assertGreater(cat, 5.0)
        self.assertLess(cat, 50.0)

    def test_15_campaign_roi(self):
        roi = calculate_campaign_roi(self.con, campaign_id="CMP_2022_01")
        self.assertGreater(roi, 5.0)

    def test_dispatcher(self):
        val = compute_kpi("REVPAR", con=self.con, year=2023)
        self.assertIsInstance(val, float)
        self.assertGreater(val, 0)

if __name__ == "__main__":
    unittest.main()
