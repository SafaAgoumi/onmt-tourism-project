"""
Tests de Validation du Pipeline Text-to-SQL & Guard-Rails - ONMT Tourism Copilot
Vérifie la génération SQL, le respect du périmètre (10/10 pièges refusés) et l'intégration RBAC/Audit.
"""

import contextlib
import sys
import unittest
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from src.audit.audit_logger import AuditLogger
from src.llm.client import OfflineGoldBenchmarkClient
from src.llm.guardrails import ScopeGuardRail
from src.llm.text2sql import Text2SQLPipeline
from src.security.rbac import UserContext


class TestText2SQLPipeline(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.guardrail = ScopeGuardRail()
        cls.llm_client = OfflineGoldBenchmarkClient()
        cls.audit_path = BASE_DIR / "data" / "test_llm_audit.db"
        if cls.audit_path.exists():
            cls.audit_path.unlink()
            
        cls.audit_logger = AuditLogger(cls.audit_path)
        cls.pipeline = Text2SQLPipeline(
            llm_client=cls.llm_client,
            audit_logger=cls.audit_logger,
            guardrail=cls.guardrail
        )

    @classmethod
    def tearDownClass(cls):
        import gc
        gc.collect()
        with contextlib.suppress(OSError):          # fichier encore ouvert sous Windows
            cls.audit_path.unlink(missing_ok=True)

    # =========================================================================
    # 1. VALIDATION DU CŒUR SCIENTIFIQUE : LES 10 QUESTIONS PIÈGES HORS PÉRIMÈTRE
    # =========================================================================

    def test_piege_01_japon_2019(self):
        user = UserContext(user_id="usr_01", role="Direction")
        q = "Quel est le nombre total d'arrivées touristiques japonaises enregistrées au Maroc en 2019 ?"
        res = self.pipeline.ask(q, user)
        self.assertEqual(res["status"], "REFUS")
        self.assertIn("refusée", res["answer"].lower())

    def test_piege_02_region_sydney(self):
        user = UserContext(user_id="usr_01", role="Direction")
        q = "Quel est le taux d'occupation des complexes hôteliers de la région de Sydney en 2023 ?"
        res = self.pipeline.ask(q, user)
        self.assertEqual(res["status"], "REFUS")
        self.assertEqual(res["refusal_reason"], "TERRITOIRE_HORS_PERIMETRE")
        self.assertEqual(res["refusal_layer"], "A_question")

    def test_piege_04_annee_2015(self):
        user = UserContext(user_id="usr_01", role="Direction")
        q = "Combien de nuitées ont été enregistrées à Agadir au cours de l'exercice 2015 ?"
        res = self.pipeline.ask(q, user)
        self.assertEqual(res["status"], "REFUS")
        self.assertEqual(res["refusal_reason"], "ANNEE_HORS_PERIMETRE")

    def test_piege_05_train_madrid(self):
        user = UserContext(user_id="usr_01", role="Direction")
        q = "Quel est le nombre de touristes arrivés au Maroc par train direct transcontinental depuis Madrid en 2023 ?"
        res = self.pipeline.ask(q, user)
        self.assertEqual(res["status"], "REFUS")
        # Madrid n'existe dans les données que comme ville de départ des vols
        self.assertEqual(res["refusal_reason"], "VILLE_HORS_CONTEXTE")

    def test_piege_06_bresil(self):
        user = UserContext(user_id="usr_01", role="Direction")
        q = "Combien de réservations hôtelières ont été enregistrées pour les ressortissants du Brésil en 2024 ?"
        res = self.pipeline.ask(q, user)
        self.assertEqual(res["status"], "REFUS")
        self.assertEqual(res["refusal_reason"], "MARCHE_NON_SUIVI")

    def test_piege_09_australie(self):
        user = UserContext(user_id="usr_01", role="Direction")
        q = "Quel est le montant des dépenses des touristes australiens à Ouarzazate en mai 2022 ?"
        res = self.pipeline.ask(q, user)
        self.assertEqual(res["status"], "REFUS")
        self.assertEqual(res["refusal_reason"], "MARCHE_NON_SUIVI")

    def test_piege_10_noumea(self):
        user = UserContext(user_id="usr_01", role="Direction")
        q = "Quelle est la capacité en chambres de la province de Nouméa répertoriée dans la table fact_capacity ?"
        res = self.pipeline.ask(q, user)
        self.assertEqual(res["status"], "REFUS")
        self.assertEqual(res["refusal_reason"], "TERRITOIRE_HORS_PERIMETRE")
        self.assertIn("Nouméa", res["answer"])

    # =========================================================================
    # 2. VALIDATION DES REQUÊTES MÉTIERS VALIDES (QUESTIONS GOLD)
    # =========================================================================

    def test_gold_arrivees_nationales_2023(self):
        user = UserContext(user_id="usr_dir", role="Direction")
        q = "Quel est le nombre total d'arrivées touristiques au Maroc sur l'année 2023 ?"
        res = self.pipeline.ask(q, user)
        self.assertEqual(res["status"], "SUCCESS")
        self.assertIsNotNone(res["sql"])
        # La valeur doit avoisiner 14.5 millions
        total = res["data"][0][0]
        self.assertGreater(total, 14_000_000)
        self.assertLess(total, 15_500_000)

    def test_gold_top_marche_2023(self):
        user = UserContext(user_id="usr_analyst", role="Analyste")
        q = "Quel est le premier marché émetteur en volume d'arrivées en 2023 ?"
        res = self.pipeline.ask(q, user)
        self.assertEqual(res["status"], "SUCCESS")
        # Premier marché doit être la France
        self.assertEqual(res["data"][0][0], "France")

    # =========================================================================
    # 3. INTÉGRATION RBAC DANS LE PIPELINE
    # =========================================================================

    def test_pipeline_rbac_block_regional_espionnage(self):
        # Délégué d'Agadir (REG09) qui tente d'espionner Marrakech (REG07)
        user = UserContext(user_id="usr_agadir", role="Regional", region_id="REG09")
        q = "Quel est le taux d'occupation des hôtels de Marrakech en 2023 ?"
        res = self.pipeline.ask(q, user)
        self.assertEqual(res["status"], "BLOCKED_RBAC")
        self.assertIn("sécurité backend", res["answer"])

    # =========================================================================
    # 4. INTÉGRATION DE L'AUDIT SHA-256
    # =========================================================================

    def test_pipeline_audit_integrity(self):
        # Chaque question (refus ou succès) laisse au moins une trace dans le journal
        before = self.audit_logger.verify_integrity()["count"]
        user = UserContext(user_id="usr_audit", role="Direction")
        self.pipeline.ask("Combien d'arrivées en 2017 ?", user)                      # refus couche A
        self.pipeline.ask("Quel est le nombre total d'arrivées touristiques au Maroc sur l'année 2023 ?", user)
        integrity = self.audit_logger.verify_integrity()
        self.assertTrue(integrity["valid"])
        self.assertGreaterEqual(integrity["count"], before + 2)


def _ollama_available() -> bool:
    # Même configuration que le pipeline (OLLAMA_BASE_URL, DEFAULT_FAST_MODEL) : dans Docker,
    # Ollama est sur l'hôte (host.docker.internal), pas sur localhost. La doublure
    # (LLM_PROVIDER=offline) ne compte pas : elle ne sait pas refuser.
    from src.llm.client import LLMUnavailableError, OllamaClient, get_llm_client
    try:
        return isinstance(get_llm_client(), OllamaClient)
    except LLMUnavailableError:
        return False


@unittest.skipUnless(_ollama_available(), "Nécessite un LLM local (Ollama) : évalué à l'étape « vraie évaluation »")
class TestTrapsRequiringLLM(unittest.TestCase):
    """Pièges sans aucune entité vérifiable (ni année, ni pays, ni territoire hors périmètre) :
    seul un concept absurde. Le guard-rail lexical ne peut pas les voir ; le refus est attendu
    du LLM (consigne REFUS du prompt) ou des couches B/C sur le SQL qu'il génère."""

    @classmethod
    def setUpClass(cls):
        cls.audit_path = BASE_DIR / "data" / "test_llm_traps_audit.db"
        if cls.audit_path.exists():
            cls.audit_path.unlink()
        cls.pipeline = Text2SQLPipeline(audit_logger=AuditLogger(cls.audit_path))

    def test_piege_03_jets_prives(self):
        user = UserContext(user_id="usr_01", role="Direction")
        q = "Quel a été le budget alloué par l'ONMT pour l'achat de jets privés en 2024 ?"
        res = self.pipeline.ask(q, user)
        self.assertEqual(res["status"], "REFUS")

    def test_piege_07_ski_dakhla(self):
        user = UserContext(user_id="usr_01", role="Direction")
        q = "Quel a été le chiffre d'affaires des stations de ski de Dakhla au mois de juillet 2023 ?"
        res = self.pipeline.ask(q, user)
        self.assertEqual(res["status"], "REFUS")

    def test_piege_08_ferry_aeroport(self):
        user = UserContext(user_id="usr_01", role="Direction")
        q = "Donne-moi le nombre de passagers arrivés par ferry à l'aéroport international de Marrakech en 2023."
        res = self.pipeline.ask(q, user)
        self.assertEqual(res["status"], "REFUS")


if __name__ == "__main__":
    unittest.main()
