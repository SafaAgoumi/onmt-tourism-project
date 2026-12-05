"""
Tests du prompt Text-to-SQL, de la reconnaissance d'entités et du comparateur d'évaluation.
"""

import json
import re
import sys
import unittest
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))
sys.path.insert(0, str(BASE_DIR / "eval"))

import duckdb  # noqa: E402
from run_e2e_eval import result_matches  # noqa: E402
from src.llm.prompts import FEW_SHOT_EXAMPLES, build_schema, build_text2sql_prompt  # noqa: E402
from src.llm.text2sql import LLM_REFUSAL_RE  # noqa: E402
from src.semantic.catalog import normalize  # noqa: E402
from src.semantic.entity_linker import link_entities  # noqa: E402

WAREHOUSE = BASE_DIR / "data" / "warehouse.duckdb"
GOLD = BASE_DIR / "eval" / "questions_gold.jsonl"


class TestPrompt(unittest.TestCase):
    def test_exemples_differents_des_questions_gold(self):
        """Sinon l'évaluation mesurerait la mémoire du modèle, pas sa compréhension."""
        examples = [normalize(q) for q in re.findall(r"^Question : (.*)$", FEW_SHOT_EXAMPLES, re.M)]
        gold = [normalize(json.loads(l)["question"]) for l in GOLD.read_text(encoding="utf-8").splitlines()]

        def jaccard(a, b):
            a, b = set(a.split()), set(b.split())
            return len(a & b) / len(a | b)
        worst = max(jaccard(e, g) for e in examples for g in gold)
        self.assertLess(worst, 0.5, "un exemple du prompt ressemble trop à une question gold")

    def test_exemples_sql_executables(self):
        con = duckdb.connect(str(WAREHOUSE), read_only=True)
        try:
            for sql in re.findall(r"^SQL : ((?:SELECT|WITH).*)$", FEW_SHOT_EXAMPLES, re.M):
                self.assertTrue(con.execute(sql).fetchall())
        finally:
            con.close()

    def test_schema_genere_depuis_l_entrepot(self):
        schema = build_schema()
        self.assertIn("origin_city", schema)            # colonne oubliée par l'ancien schéma manuscrit
        self.assertIn("'Souss-Massa'", schema)          # valeurs catégorielles listées
        self.assertIn("REG09 = Souss-Massa", schema)    # correspondances identifiant -> nom

    def test_schema_limite_au_profil(self):
        schema = build_schema(allowed_tables={"dim_region", "fact_arrivals"})
        self.assertNotIn("fact_budget", schema)

    def test_prompt_contient_entites(self):
        q = "Combien de touristes allemands à Agadir en 2023 ?"
        prompt = build_text2sql_prompt(q, link_entities(q))
        self.assertIn("region_id = 'REG09'", prompt.split("Question utilisateur")[-1])
        self.assertIn("market_id = 'MKT04'", prompt.split("Question utilisateur")[-1])

    def test_detection_refus_llm(self):
        self.assertTrue(LLM_REFUSAL_RE.match("REFUS : aucune donnée"))
        self.assertTrue(LLM_REFUSAL_RE.match("```sql\nREFUS : donnée inexistante\n```"))
        self.assertFalse(LLM_REFUSAL_RE.match("SELECT 'REFUS' AS statut"))


class TestEntites(unittest.TestCase):
    def hints(self, q):
        return {(h.column, h.value) for h in link_entities(q)}

    def test_region_et_marche(self):
        self.assertEqual(self.hints("Touristes italiens à Essaouira en 2022"),
                         {("region_id", "REG07"), ("market_id", "MKT05")})

    def test_entite_nommee_partielle(self):
        self.assertIn(("event_name", "Festival Gnaoua Essaouira 2022"),
                      self.hints("Impact du Festival Gnaoua"))

    def test_code_pays_de_trois_lettres_ignore(self):
        """« CAN 2025 » est une compétition, pas le Canada."""
        self.assertNotIn(("market_id", "MKT12"), self.hints("Tournée Préparatoire CAN 2025"))

    def test_alias_budgetaire_seulement_en_contexte_budget(self):
        self.assertNotIn("budget_item", {c for c, _ in self.hints("Nombre de vols depuis Paris en 2023")})
        self.assertIn("budget_item", {c for c, _ in self.hints("Budget engagé pour les salons en 2023")})

    def test_entite_incluse_dans_une_autre_ignoree(self):
        """« Madrid » fait partie du nom de l'événement, « France » du nom de la campagne."""
        self.assertEqual(self.hints("Budget consacré au salon FITUR Madrid 2022"),
                         {("event_name", "FITUR Madrid 2022")})
        self.assertEqual(
            self.hints("Coût par conversion de la campagne 'Terre de Lumière - France Printemps'"),
            {("campaign_name", "Terre de Lumière - France Printemps")})

    def test_entite_seule_gardee(self):
        self.assertIn(("origin_city", "Madrid"), self.hints("Vols au départ de Madrid en 2023"))


class TestComparateur(unittest.TestCase):
    def test_valeur_unique(self):
        self.assertEqual(result_matches(14463001, [(14463001,)]), "exact")
        self.assertEqual(result_matches(32.57, [(32.5712,)]), "exact")          # arrondi différent
        self.assertIsNone(result_matches(32.57, [(41.2,)]))

    def test_echelle_pourcentage(self):
        self.assertEqual(result_matches(80.62, [(0.8062,)]), "echelle")

    def test_une_ligne_colonnes_en_plus(self):
        self.assertEqual(result_matches(["France", 4710787], [("MKT01", "France", 4710787)]), "exact")
        self.assertIsNone(result_matches(["France", 4710787], [("Espagne", 4710787)]))

    def test_plusieurs_lignes(self):
        exp = [["Marrakech-Safi", 5077875], ["Souss-Massa", 2221997]]
        self.assertEqual(result_matches(exp, [("Souss-Massa", 2221997), ("Marrakech-Safi", 5077875)]), "exact")
        self.assertIsNone(result_matches(exp, [("Marrakech-Safi", 5077875)]))   # ligne manquante

    def test_vide(self):
        self.assertIsNone(result_matches(5, []))


class TestQuestionsGold(unittest.TestCase):
    def test_tableau_de_bord_sans_duplication(self):
        """Q50 : la somme des arrivées régionales doit égaler le total national 2023 (Q1)."""
        gold = {q["id"]: q for q in map(json.loads, GOLD.read_text(encoding="utf-8").splitlines())}
        regional_sum = sum(row[1] for row in gold[50]["expected_answer"])
        self.assertEqual(regional_sum, gold[1]["expected_answer"])


if __name__ == "__main__":
    unittest.main()
