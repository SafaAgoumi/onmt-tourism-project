"""
Tests unitaires des guard-rails (couches A, B, C).

Les phrases utilisées ici sont volontairement DIFFÉRENTES de celles des jeux
d'évaluation (eval/), pour ne pas transformer l'évaluation en apprentissage par cœur.
"""

import copy
import sys
import unittest
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from src.semantic.catalog import get_catalog, normalize, word_matches_name  # noqa: E402
from src.llm.guardrails import ScopeGuardRail, SQLGroundingCheck, check_result  # noqa: E402


class TestNormalisationEtGentiles(unittest.TestCase):
    def test_normalize(self):
        self.assertEqual(normalize("Région de Tanger-Tétouan-Al Hoceïma !"), "region de tanger tetouan al hoceima")

    def test_gentiles(self):
        self.assertTrue(word_matches_name("turcs", "turquie"))
        self.assertTrue(word_matches_name("japonaises", "japon"))
        self.assertTrue(word_matches_name("indiennes", "inde"))
        self.assertTrue(word_matches_name("suedois", "suede"))

    def test_pas_de_faux_gentile(self):
        self.assertFalse(word_matches_name("indique", "inde"))      # verbe « indiquer »
        self.assertFalse(word_matches_name("indice", "inde"))       # « indice de Herfindahl »
        self.assertFalse(word_matches_name("maltraitance", "malte"))


class TestCoucheA(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.g = ScopeGuardRail()

    def assertRefus(self, question, reason):
        r = self.g.inspect_query(question)
        self.assertFalse(r.is_allowed, question)
        self.assertEqual(r.refusal_reason, reason, r.refusal_message)

    def assertAccepte(self, question):
        r = self.g.inspect_query(question)
        self.assertTrue(r.is_allowed, f"{question} -> {r.refusal_message}")

    # -- refus -----------------------------------------------------------------
    def test_annee_absente(self):
        self.assertRefus("Nuitées hôtelières à Fès en 2020", "ANNEE_HORS_PERIMETRE")

    def test_marche_absent_par_nom_et_par_gentile(self):
        self.assertRefus("Arrivées depuis la Suède en 2023", "MARCHE_NON_SUIVI")
        self.assertRefus("Combien de visiteurs égyptiens en 2022 ?", "MARCHE_NON_SUIVI")

    def test_region_etrangere(self):
        self.assertRefus("Taux d'occupation dans la région de Valencia en 2023", "TERRITOIRE_HORS_PERIMETRE")

    def test_ville_etrangere_apres_preposition(self):
        self.assertRefus("RevPAR moyen à Tokyo en 2024", "TERRITOIRE_HORS_PERIMETRE")

    def test_ville_de_depart_hors_contexte_aerien(self):
        self.assertRefus("Nuitées enregistrées à Berlin en 2023", "VILLE_HORS_CONTEXTE")

    def test_liaison_aerienne_inexistante(self):
        self.assertRefus("Combien de vols depuis Tokyo vers Casablanca en 2023 ?", "VILLE_ORIGINE_INCONNUE")

    # -- acceptations (pas de refus abusif) -----------------------------------
    def test_marches_suivis_et_leurs_gentiles(self):
        self.assertAccepte("Arrivées de touristes néerlandais en 2023")
        self.assertAccepte("Évolution des arrivées polonaises entre 2022 et 2024")
        self.assertAccepte("Part des visiteurs saoudiens en 2024")

    def test_villes_marocaines(self):
        self.assertAccepte("Taux d'occupation à Essaouira en 2023")
        self.assertAccepte("Nuitées dans la région de Drâa-Tafilalet en 2022")

    def test_ville_de_depart_en_contexte_aerien(self):
        self.assertAccepte("Passagers sur les vols en provenance de Bruxelles en 2024")

    def test_entites_nommees_avec_annee_ou_ville(self):
        self.assertAccepte("Impact économique du Marathon des Sables 2024")
        self.assertAccepte("Fréquentation de la Tournée Préparatoire CAN 2025")

    def test_vocabulaire_courant(self):
        self.assertAccepte("Indique-moi l'indice de saisonnalité de 2023")
        self.assertAccepte("Quelle est la région la plus visitée en 2024 ?")

    # -- le périmètre vient des données, pas du code ---------------------------
    def test_perimetre_pilote_par_le_catalogue(self):
        """Si le Japon entre dans dim_market, il est accepté sans modifier le code."""
        q = "Arrivées japonaises en 2023"
        self.assertFalse(self.g.inspect_query(q).is_allowed)
        cat = copy.deepcopy(get_catalog())
        cat.markets["japon"] = "MKT16"
        cat.foreign_countries.pop("japon")
        self.assertTrue(ScopeGuardRail(cat).inspect_query(q).is_allowed)


class TestCoucheB(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.b = SQLGroundingCheck()

    def test_valeur_inexistante(self):
        r = self.b.check_sql("SELECT * FROM dim_region WHERE region_name = 'Andalousie'")
        self.assertEqual(r.refusal_reason, "VALEUR_INEXISTANTE")

    def test_like_inexistant_et_existant(self):
        self.assertFalse(self.b.check_sql(
            "SELECT * FROM fact_budget WHERE budget_item LIKE '%Sous-marins%'").is_allowed)
        self.assertTrue(self.b.check_sql(
            "SELECT * FROM fact_budget WHERE budget_item ILIKE '%salons%'").is_allowed)

    def test_valeur_existante_insensible_casse_accents(self):
        self.assertTrue(self.b.check_sql(
            "SELECT * FROM dim_market WHERE market_name = 'etats-unis'").is_allowed)

    def test_annees(self):
        self.assertFalse(self.b.check_sql("SELECT * FROM fact_arrivals WHERE YEAR(date) = 2026").is_allowed)
        self.assertTrue(self.b.check_sql(
            "SELECT * FROM fact_arrivals WHERE date >= '2023-01-01' AND date < '2025-01-01'").is_allowed)


class TestCoucheC(unittest.TestCase):
    def test_resultats(self):
        self.assertFalse(check_result([]).is_allowed)
        self.assertFalse(check_result([(None,)]).is_allowed)
        self.assertTrue(check_result([(0,)]).is_allowed)        # un vrai zéro reste une réponse
        self.assertTrue(check_result([("France", 4_710_787)]).is_allowed)


if __name__ == "__main__":
    unittest.main()
