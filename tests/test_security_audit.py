"""
Tests Unitaires du Module Sécurité (RBAC Backend) & Audit Immuable - ONMT Tourism Copilot
Vérifie le respect du contrôle d'accès, l'étanchéité territoriale et l'intégrité de la chaîne SHA-256.
"""

import contextlib
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

import duckdb

from src.audit.audit_logger import AuditLogger
from src.security.rbac import (
    DangerousQueryException,
    RBACEngine,
    RegionViolationException,
    UnauthorizedTableException,
    UserContext,
)


class TestSecurityAndAudit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db_path = BASE_DIR / "data" / "warehouse.duckdb"
        cls.con = duckdb.connect(str(cls.db_path), read_only=True)

        # Base d'audit de test isolée en mémoire ou fichier temporaire
        cls.test_audit_path = BASE_DIR / "data" / "test_audit.db"
        if cls.test_audit_path.exists():
            cls.test_audit_path.unlink()

        cls.audit_logger = AuditLogger(cls.test_audit_path)
        cls.rbac = RBACEngine()

    @classmethod
    def tearDownClass(cls):
        cls.con.close()
        import gc

        gc.collect()
        with contextlib.suppress(OSError):  # fichier encore ouvert sous Windows
            cls.test_audit_path.unlink(missing_ok=True)

    # =========================================================================
    # 1. TESTS DE SÉCURITÉ CONTRE LES REQUÊTES DESTRUCTRICES (INJECTIONS DDL/DML)
    # =========================================================================

    def test_01_block_drop_table(self):
        user = UserContext(user_id="usr_hacker", role="Analyste")
        sql = "DROP TABLE fact_budget;"
        with self.assertRaises(DangerousQueryException):
            self.rbac.validate(sql, user)

    def test_02_block_update_statement(self):
        user = UserContext(user_id="usr_hacker", role="Analyste")
        sql = "UPDATE fact_budget SET committed_amount_mad = 0 WHERE region_id = 'REG07';"
        with self.assertRaises(DangerousQueryException):
            self.rbac.validate(sql, user)

    def test_03_block_delete_statement(self):
        user = UserContext(user_id="usr_hacker", role="Direction")
        sql = "DELETE FROM fact_arrivals WHERE year = 2022;"
        with self.assertRaises(DangerousQueryException):
            self.rbac.validate(sql, user)

    # =========================================================================
    # 2. TESTS DES PERMISSIONS PAR TABLE (RÔLES DIRECTION VS ANALYSTE VS RÉGIONAL)
    # =========================================================================

    def test_04_direction_access_all_tables(self):
        user = UserContext(user_id="dir_gen", role="Direction")
        sql = "SELECT SUM(committed_amount_mad) FROM fact_budget WHERE year = 2023;"
        sanitized = self.rbac.validate(sql, user)
        self.assertIn("fact_budget", sanitized)

    def test_05_analyste_blocked_on_budget_table(self):
        user = UserContext(user_id="analyst_01", role="Analyste")
        sql = "SELECT * FROM fact_budget WHERE year = 2023;"
        with self.assertRaises(UnauthorizedTableException):
            self.rbac.validate(sql, user)

    def test_06_regional_blocked_on_budget_and_campaigns(self):
        user = UserContext(user_id="reg_agadir", role="Regional", region_id="REG09")
        sql_bgt = "SELECT * FROM fact_budget;"
        with self.assertRaises(UnauthorizedTableException):
            self.rbac.validate(sql_bgt, user)

        sql_cmp = "SELECT * FROM fact_campaigns;"
        with self.assertRaises(UnauthorizedTableException):
            self.rbac.validate(sql_cmp, user)

    # =========================================================================
    # 3. TESTS DE L'ÉTANCHÉITÉ TERRITORIALE (RÔLE RÉGIONAL)
    # =========================================================================

    def test_07_regional_cannot_query_other_region(self):
        # Délégué Régional d'Agadir (REG09) qui tente d'espionner Marrakech (REG07)
        user = UserContext(user_id="reg_agadir", role="Regional", region_id="REG09")
        sql = "SELECT * FROM fact_hotel_perf WHERE region_id = 'REG07';"
        with self.assertRaises(RegionViolationException):
            self.rbac.validate(sql, user)

    def test_08_regional_access_own_region_allowed(self):
        user = UserContext(user_id="reg_agadir", role="Regional", region_id="REG09")
        sql = "SELECT * FROM fact_hotel_perf WHERE region_id = 'REG09';"
        sanitized = self.rbac.validate(sql, user)
        self.assertIn("REG09", sanitized)

    def test_09_regional_sandbox_contains_only_own_region(self):
        # Sans aucun filtre dans le SQL, le délégué ne voit QUE sa région :
        # son bac à sable ne contient physiquement pas les autres lignes.
        user = UserContext(user_id="reg_agadir", role="Regional", region_id="REG09")
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)  # journal dédié : n'altère pas
        own_audit = AuditLogger(Path(tmp.name) / "audit.db")  # la numérotation des tests 10-11
        rows = self.rbac.execute_query("SELECT DISTINCT region_id FROM fact_hotel_perf", user, audit_logger=own_audit)
        self.assertEqual(rows, [("REG09",)])
        tables = {
            r[0]
            for r in self.rbac.execute_query(
                "SELECT table_name FROM information_schema.tables", user, audit_logger=own_audit
            )
        }
        del own_audit
        import gc

        gc.collect()
        tmp.cleanup()
        self.assertNotIn("fact_budget", tables)  # table interdite absente du bac à sable
        self.assertNotIn("fact_campaigns", tables)

    # =========================================================================
    # 4. TESTS DU JOURNAL D'AUDIT IMMUABLE & CHAÎNAGE SHA-256
    # =========================================================================

    def test_10_audit_logging_and_verification(self):
        # Enregistrer des événements normaux et bloqués
        id1 = self.audit_logger.log_event(
            user_id="dir_01",
            role="Direction",
            action_type="SQL_QUERY",
            status="SUCCESS",
            sql_query="SELECT COUNT(*) FROM fact_arrivals;",
        )
        id2 = self.audit_logger.log_event(
            user_id="reg_01",
            role="Regional",
            region_id="REG09",
            action_type="BLOCKED_RBAC",
            status="BLOCKED",
            prompt_text="Donne moi le budget de Marrakech",
            details={"reason": "Tentative accès non autorisé"},
        )
        id3 = self.audit_logger.log_event(
            user_id="analyst_02",
            role="Analyste",
            action_type="SQL_QUERY",
            status="SUCCESS",
            sql_query="SELECT AVG(occupancy_rate_pct) FROM fact_hotel_perf;",
        )

        self.assertEqual(id1, 1)
        self.assertEqual(id2, 2)
        self.assertEqual(id3, 3)

        # Vérification d'intégrité de la chaîne
        integrity = self.audit_logger.verify_integrity()
        self.assertTrue(integrity["valid"])
        self.assertEqual(integrity["count"], 3)

    def test_11_audit_tampering_detection(self):
        # Tentative d'altération frauduleuse par contournement direct du fichier SQLite
        # On désactive temporairement les triggers SQLite pour forcer une modification pirate
        conn = sqlite3.connect(str(self.test_audit_path))
        conn.execute("DROP TRIGGER audit_prevent_update;")
        conn.execute("UPDATE audit_log SET user_id = 'usr_falsifie' WHERE id = 2;")
        conn.commit()
        conn.close()

        # Le vérificateur cryptographique doit détecter immédiatement la falsification
        integrity = self.audit_logger.verify_integrity()
        self.assertFalse(integrity["valid"])
        self.assertEqual(integrity["tampered_at_id"], 2)
        self.assertIn("Falsification de données détectée", integrity["error"])


class TestAuditConcurrent(unittest.TestCase):
    def test_ecritures_simultanees_chaine_intacte(self):
        """Avec l'API, plusieurs requêtes écrivent en même temps : aucun identifiant ne doit
        être pris deux fois et la chaîne d'empreintes doit rester valide."""
        import threading

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            audit = AuditLogger(Path(tmp) / "audit.db")
            errors = []

            def write(n):
                try:
                    for i in range(10):
                        audit.log_event(f"u{n}", "Analyste", "TEST", "SUCCESS", details={"i": i})
                except Exception as e:  # noqa: BLE001 — on veut voir toute erreur
                    errors.append(e)

            threads = [threading.Thread(target=write, args=(n,)) for n in range(8)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(errors, [])
            integrity = audit.verify_integrity()
            self.assertTrue(integrity["valid"])
            self.assertEqual(integrity["count"], 80)


if __name__ == "__main__":
    unittest.main()


class TestAuditHistorique(unittest.TestCase):
    """La réponse livrée est gardée et scellée ; les anciens journaux restent valides."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.chemin = Path(self.tmp.name) / "audit.db"

    def tearDown(self):
        self.tmp.cleanup()

    def test_ancien_journal_sans_colonne_reponse_reste_valide(self):
        """Un journal écrit avant l'historique (sans colonne « reponse ») est migré par
        simple ajout de colonne : ses empreintes ne changent pas."""
        conn = sqlite3.connect(str(self.chemin))
        conn.execute("""CREATE TABLE audit_log (id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp TEXT NOT NULL,
                        user_id TEXT NOT NULL, role TEXT NOT NULL, region_id TEXT, action_type TEXT NOT NULL,
                        prompt_text TEXT, sql_query TEXT, status TEXT NOT NULL, details TEXT,
                        prev_hash TEXT NOT NULL, curr_hash TEXT NOT NULL);""")
        ancien = AuditLogger.__new__(AuditLogger)  # calcul d'empreinte de l'ancienne version
        h = ancien._compute_hash(
            1, "2026-01-01T00:00:00+00:00", "u", "Analyste", None, "SQL_QUERY", None, "SELECT 1", "SUCCESS", "0" * 64
        )
        conn.execute(
            "INSERT INTO audit_log VALUES (1, '2026-01-01T00:00:00+00:00', 'u', 'Analyste', NULL, "
            "'SQL_QUERY', NULL, 'SELECT 1', 'SUCCESS', '', ?, ?);",
            ("0" * 64, h),
        )
        conn.commit()
        conn.close()

        audit = AuditLogger(self.chemin)  # migration : ajout de la colonne
        audit.log_event(
            "u",
            "Analyste",
            "ECHANGE_QUESTION",
            "SUCCESS",
            prompt_text="q",
            reponse={"status": "SUCCESS", "answer": "42"},
        )
        v = audit.verify_integrity()
        self.assertTrue(v["valid"], v)
        self.assertEqual(v["count"], 2)

    def test_reponse_scellee(self):
        audit = AuditLogger(self.chemin)
        n = audit.log_event(
            "u",
            "Analyste",
            "ECHANGE_QUESTION",
            "SUCCESS",
            prompt_text="q",
            reponse={"status": "SUCCESS", "answer": "42"},
        )
        conn = sqlite3.connect(str(self.chemin))
        conn.execute("DROP TRIGGER audit_prevent_update;")
        conn.execute("UPDATE audit_log SET reponse = ? WHERE id = ?;", ('{"answer": "43"}', n))
        conn.commit()
        conn.close()
        v = audit.verify_integrity()
        self.assertFalse(v["valid"])
        self.assertEqual(v["tampered_at_id"], n)

    def test_historique_limite_a_ses_echanges(self):
        audit = AuditLogger(self.chemin)
        audit.log_event("a", "Analyste", "ECHANGE_QUESTION", "SUCCESS", prompt_text="q1", reponse={"answer": "1"})
        audit.log_event("a", "Analyste", "SQL_QUERY", "SUCCESS", sql_query="SELECT 1")  # pas un échange
        audit.log_event("b", "Analyste", "ECHANGE_QUESTION", "SUCCESS", prompt_text="q2", reponse={"answer": "2"})
        n3 = audit.log_event("a", "Analyste", "ECHANGE_ANALYSE", "SUCCESS", prompt_text="q3", reponse={"answer": "3"})
        self.assertEqual([r["prompt_text"] for r in audit.historique("a")], ["q3", "q1"])
        self.assertEqual([r["prompt_text"] for r in audit.historique("a", avant=n3)], ["q1"])
        self.assertIsNone(audit.echange("b", n3))
        self.assertEqual(audit.echange("a", n3)["prompt_text"], "q3")
