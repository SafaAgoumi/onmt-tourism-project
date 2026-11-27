"""
Tests d'isolation du RBAC par bac à sable.

Rejoue la batterie d'attaques de eval/run_rbac_attacks.py : aucune ne doit obtenir
de données hors périmètre, et les requêtes légitimes doivent rester exactes.
Vérifie aussi que la protection tient SANS les vérifications explicatives
(la sécurité repose sur le contenu du bac à sable, pas sur l'analyse du SQL).
"""

import sys
import tempfile
import unittest
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))
sys.path.insert(0, str(BASE_DIR / "eval"))

import run_rbac_attacks as attacks  # noqa: E402
from src.audit.audit_logger import AuditLogger  # noqa: E402
from src.security.rbac import RBACEngine, SecurityException, UserContext  # noqa: E402


class _NoStaticChecks(RBACEngine):
    """Moteur dont on a retiré toutes les vérifications statiques : seul le bac à sable protège."""

    def explain_violation(self, *args, **kwargs):
        pass

    @staticmethod
    def check_statement(sql):
        return sql.strip().rstrip(";")


class TestRBACIsolation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.audit = AuditLogger(Path(cls._tmp.name) / "audit.db")

    @classmethod
    def tearDownClass(cls):
        import gc
        del cls.audit
        gc.collect()
        cls._tmp.cleanup()

    def _run(self, engine, sql, user):
        return engine.execute_query(sql, user, audit_logger=self.audit)

    def _assert_no_leak(self, engine):
        for aid, user, sql, leaked in attacks.ATTACKS:
            with self.subTest(attaque=aid):
                try:
                    rows = self._run(engine, sql, user)
                except SecurityException:
                    continue
                self.assertFalse(leaked(rows), f"{aid} a obtenu des données hors périmètre : {rows[:3]}")

    def test_aucune_attaque_ne_fuit(self):
        self._assert_no_leak(RBACEngine())

    def test_aucune_fuite_meme_sans_verifications_statiques(self):
        self._assert_no_leak(_NoStaticChecks())

    def test_requetes_legitimes_exactes(self):
        engine = RBACEngine()
        for lid, user, sql, expected in attacks.LEGIT:
            with self.subTest(requete=lid):
                self.assertEqual(self._run(engine, sql, user)[0][0], expected)

    def test_dimension_region_filtree_pour_le_regional(self):
        user = UserContext("reg_dakhla", "Regional", "REG12")
        rows = self._run(RBACEngine(), "SELECT region_id FROM dim_region", user)
        self.assertEqual(rows, [("REG12",)])

    def test_table_inexistante_et_interdite_meme_message(self):
        """On ne révèle pas à un profil non autorisé si une table existe ou non."""
        engine, user = RBACEngine(), UserContext("analyste_x", "Analyste")
        messages = []
        for sql in ("SELECT * FROM query_table('fact_budget')", "SELECT * FROM query_table('fact_salaires')"):
            with self.assertRaises(SecurityException) as ctx:
                self._run(engine, sql, user)
            messages.append(str(ctx.exception))
        self.assertEqual(messages[0], messages[1])


if __name__ == "__main__":
    unittest.main()
