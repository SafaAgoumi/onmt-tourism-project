"""
Tests de la couche de mesures : formules, compilation, choix par le LLM, chemin du pipeline.
"""

import gc
import sys
import tempfile
import unittest
from pathlib import Path

import duckdb

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))
sys.path.insert(0, str(BASE_DIR / "eval"))

from src.semantic import calculator
from src.semantic.entity_linker import link_entities
from src.semantic.metrics import MetricCompiler, MetricQuery, UnsupportedQuery

DB = BASE_DIR / "data" / "warehouse.duckdb"


class TestCompiler(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.con = duckdb.connect(str(DB), read_only=True)
        cls.c = MetricCompiler()

    @classmethod
    def tearDownClass(cls):
        cls.con.close()

    def value(self, **kw):
        rows = self.con.execute(self.c.compile(MetricQuery(**kw))).fetchall()
        return rows

    def test_memes_chiffres_que_le_registre_officiel(self):
        # La couche de mesures et le calculateur historique doivent donner le même résultat
        for mesure, code, kw in [
            ("taux_occupation", "TO", {"region_id": "REG07"}),
            ("part_tourisme_interne", "PTI", {}),
            ("taux_execution", "TEB", {}),
            ("revpar", "REVPAR", {"region_id": "REG09"}),
            ("nuitees_par_arrivee", "ALOS", {"region_id": "REG07"}),
            ("cout_par_touriste", "CAT", {"region_id": "REG09"}),
            ("taux_remplissage", "ATI", {}),
        ]:
            with self.subTest(mesure=mesure):
                filtres = {"region": [kw["region_id"]]} if kw else {}
                got = self.value(mesures=[mesure], annees=[2023], filtres=filtres)[0][-1]
                ref = calculator.compute_kpi(code, con=self.con, year=2023, **kw)
                self.assertAlmostEqual(float(got), float(ref), places=1)

    def test_part_de_marche_par_marche_fait_100(self):
        rows = self.value(mesures=["part_de_marche"], annees=[2023], par=["marche"])
        self.assertAlmostEqual(sum(float(r[-1]) for r in rows), 100.0, delta=0.1)

    def test_comparaison(self):
        (row,) = self.value(mesures=["arrivees"], annees=[2022, 2023], comparer="variation_pct")
        self.assertAlmostEqual(row[2], round((row[1] - row[0]) * 100 / row[0], 2), places=2)

    def test_mois_sur_table_annuelle_refuse(self):
        with self.assertRaises(UnsupportedQuery):
            self.c.compile(MetricQuery(mesures=["lits"], annees=[2023], mois=[2]))

    def test_dimension_absente_de_la_table_refusee(self):
        with self.assertRaises(UnsupportedQuery):
            self.c.compile(MetricQuery(mesures=["nuitees"], filtres={"marche": ["MKT01"]}))

    def test_valeur_echappee(self):
        sql = self.c.compile(
            MetricQuery(mesures=["budget_alloue"], filtres={"poste_budgetaire": ["x'); DROP TABLE fact_budget; --"]})
        )
        self.assertIn("'x''); DROP TABLE fact_budget; --'", sql)
        self.assertEqual(self.con.execute(sql).fetchall(), [(None,)])

    def test_evaluation_hors_llm(self):
        from run_kpi_eval import evaluate

        rows = evaluate()
        covered = [r for r in rows if r["couvert"]]
        self.assertGreaterEqual(len(covered), 45)
        self.assertGreaterEqual(sum(bool(r["match"]) for r in covered), 42)


class FakeJSONLLM:
    """Doublure : renvoie la demande JSON prévue (et du SQL si on repasse au Text-to-SQL)."""

    model = "fake"

    def __init__(self, demande, sql="SELECT 1;"):
        self.demande, self.sql, self.json_calls, self.sql_calls = demande, sql, 0, 0

    def generate_json(self, prompt, schema):
        self.json_calls += 1
        self.prompt, self.schema = prompt, schema
        return self.demande

    def generate(self, prompt, temperature=0.0):
        self.sql_calls += 1
        return self.sql


def demande(**kw):
    base = {
        "mesures": [],
        "annees": [],
        "mois": [],
        "filtres": {},
        "par": [],
        "ordre": "aucun",
        "limite": 0,
        "comparer": "aucune",
    }
    return {**base, **kw}


class TestRouter(unittest.TestCase):
    ALL = frozenset({"fact_arrivals", "fact_hotel_perf", "fact_budget", "dim_region", "dim_market", "dim_date"})

    def route(self, raw, question):
        from src.llm.kpi_router import KPIRouter

        llm = FakeJSONLLM(raw)
        return KPIRouter(llm).route(question, link_entities(question), self.ALL), llm

    def test_entites_reconnues_ajoutees_aux_filtres(self):
        (q, _, _), _ = self.route(
            demande(mesures=["arrivees"], annees=[2023]), "Combien de touristes allemands à Agadir en 2023 ?"
        )
        self.assertEqual(q.filtres, {"marche": ["MKT04"], "region": ["REG09"]})

    def test_aucune_mesure(self):
        (q, _, _), _ = self.route(demande(mesures=["aucune"]), "Quels partenariats sont actifs ?")
        self.assertIsNone(q)

    def test_catalogue_limite_aux_tables_du_profil(self):
        (_, _, _), llm = self.route(demande(mesures=["aucune"]), "Budget engagé en 2023 ?")
        enum = llm.schema["properties"]["mesures"]["items"]["enum"]
        self.assertIn("budget_engage", enum)
        self.assertNotIn("sieges", enum)  # fact_air_connectivity n'est pas dans ALL

    def test_mesure_voisine_bloquee_par_la_couverture(self):
        # Le modèle prend le revenu hôtelier pour « les stations de ski » : refusé, on repasse au SQL
        (q, _, why), _ = self.route(
            demande(mesures=["revenu_hebergement"], annees=[2023], mois=[7]),
            "Quel a été le chiffre d'affaires des stations de ski de Dakhla en juillet 2023 ?",
        )
        self.assertIsNone(q)
        self.assertIn("ski", why)

    def test_vocabulaire_de_dimension_seulement_si_utilisee(self):
        q_text = "Quel est le premier marché émetteur en volume d'arrivées en 2023 ?"
        (q, _, _), _ = self.route(
            demande(mesures=["arrivees"], annees=[2023], par=["marche"], ordre="desc", limite=1), q_text
        )
        self.assertIsNotNone(q)
        (q, _, why), _ = self.route(demande(mesures=["arrivees"], annees=[2023]), q_text)
        self.assertIsNone(q)  # « émetteur » sans regroupement par marché
        self.assertIn("emetteur", why)

    def test_entite_non_filtrable_repasse_au_sql(self):
        (q, _, why), _ = self.route(
            demande(mesures=["arrivees"], annees=[2023]), "Arrivées britanniques et accord Ryanair en 2023 ?"
        )
        self.assertIsNone(q)
        self.assertIn("partner_name", why)


class TestRefine(unittest.TestCase):
    """Corrections déterministes de la forme de la demande."""

    def refine(self, question, **kw):
        from src.llm.kpi_router import KPIRouter

        return KPIRouter(None).refine(question, MetricQuery(**kw))

    def test_quel_mois_ajoute_le_regroupement(self):
        q, _notes = self.refine(
            "Quel mois a enregistré le record d'arrivées en 2023 ?",
            mesures=["arrivees"],
            annees=[2023],
            ordre="desc",
            limite=1,
        )
        self.assertEqual(q.par, ["mois"])

    def test_quel_evenement_et_non_type_d_evenement(self):
        q, _ = self.refine(
            "Quel événement a généré l'impact le plus important ?",
            mesures=["impact_economique"],
            ordre="desc",
            limite=1,
        )
        self.assertEqual(q.par, ["evenement"])

    def test_valeur_nationale_sans_regroupement(self):
        q, _ = self.refine(
            "Quel a été le taux d'occupation moyen national en 2023 ?",
            mesures=["taux_occupation"],
            annees=[2023],
            par=["region"],
        )
        self.assertEqual(q.par, [])

    def test_filtre_maroc_retire_mais_valeur_inconnue_gardee(self):
        q, _ = self.refine(
            "Revenu hôtelier au Maroc en 2023 ?",
            mesures=["revenu_hebergement"],
            annees=[2023],
            filtres={"region": ["au Maroc"]},
        )
        self.assertEqual(q.filtres, {})
        q, _ = self.refine(
            "Budget consacré aux hélicoptères en 2024 ?",
            mesures=["budget_alloue"],
            annees=[2024],
            filtres={"poste_budgetaire": ["Hélicoptères"]},
        )
        self.assertEqual(q.filtres, {"poste_budgetaire": ["Hélicoptères"]})

    def test_part_sans_mot_de_part_devient_volume(self):
        q, _ = self.refine(
            "Quel est le premier marché émetteur en volume d'arrivées en 2023 ?",
            mesures=["part_de_marche"],
            annees=[2023],
            par=["marche"],
            ordre="desc",
            limite=1,
        )
        self.assertEqual(q.mesures, ["arrivees"])
        q, _ = self.refine(
            "Quelle est la part de marché de la France en 2023 ?",
            mesures=["part_de_marche"],
            annees=[2023],
            filtres={"marche": ["MKT01"]},
        )
        self.assertEqual(q.mesures, ["part_de_marche"])

    def test_de_combien_de_dirhams(self):
        q, _ = self.refine(
            "De combien de dirhams l'ADR a-t-il augmenté entre 2022 et 2024 ?",
            mesures=["adr"],
            annees=[2022, 2024],
            comparer="variation_pct",
        )
        self.assertEqual(q.comparer, "variation_abs")
        q, _ = self.refine(
            "De combien de pourcents le budget a-t-il évolué entre 2022 et 2024 ?",
            mesures=["budget_engage"],
            annees=[2022, 2024],
            comparer="variation_pct",
        )
        self.assertEqual(q.comparer, "variation_pct")


class TestPipelineKPI(unittest.TestCase):
    def ask(self, llm, question, role="Direction", region=None):
        from src.audit.audit_logger import AuditLogger
        from src.llm.kpi_router import KPIRouter
        from src.llm.text2sql import Text2SQLPipeline
        from src.rag.schema_linking import SchemaSelector
        from src.security.rbac import UserContext

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            p = Text2SQLPipeline(
                llm_client=llm,
                audit_logger=AuditLogger(Path(tmp) / "audit.db"),
                schema_selector=SchemaSelector(mode="complet"),
                kpi_router=KPIRouter(llm),
            )
            res = p.ask(question, UserContext("u", role, region))
            del p
            gc.collect()
        return res

    def test_reponse_par_la_couche_kpi_sans_sql_du_llm(self):
        llm = FakeJSONLLM(demande(mesures=["taux_occupation"], annees=[2023], par=["region"], ordre="asc", limite=1))
        res = self.ask(llm, "Quelle région a eu le taux d'occupation le plus faible en 2023 ?")
        self.assertEqual(res["status"], "SUCCESS")
        self.assertEqual((llm.json_calls, llm.sql_calls), (1, 0))
        self.assertEqual(res["data"][0][0], "Rabat-Salé-Kénitra")
        self.assertIn("taux_occupation", res["indicateur"]["formules"])
        self.assertIn("fact_hotel_perf", [t["table"] for t in res["sources"]["tables"]])

    def test_valeur_inexistante_refusee_par_la_couche_b(self):
        llm = FakeJSONLLM(
            demande(mesures=["budget_alloue"], annees=[2024], filtres={"poste_budgetaire": ["Hélicoptères"]})
        )
        res = self.ask(llm, "Quel budget l'ONMT a-t-il consacré aux hélicoptères en 2024 ?")
        self.assertEqual(res["status"], "REFUS")
        self.assertEqual(res["refusal_layer"], "B_sql")
        self.assertEqual(llm.sql_calls, 0)

    def test_aucune_mesure_repasse_au_text_to_sql(self):
        llm = FakeJSONLLM(
            demande(mesures=["aucune"]),
            sql="SELECT SUM(committed_seats) FROM fact_partnerships WHERE status = 'Actif';",
        )
        res = self.ask(llm, "Combien de sièges sont garantis par les partenariats actifs ?")
        self.assertEqual(res["status"], "SUCCESS")
        self.assertEqual((llm.json_calls, llm.sql_calls), (1, 1))
        self.assertIsNone(res.get("indicateur"))

    def test_profil_regional_reste_dans_son_bac_a_sable(self):
        llm = FakeJSONLLM(demande(mesures=["arrivees"], annees=[2023], par=["region"]))
        res = self.ask(llm, "Arrivées par région en 2023 ?", role="Regional", region="REG09")
        self.assertEqual(res["status"], "SUCCESS")
        self.assertEqual([r[0] for r in res["data"]], ["Souss-Massa"])


if __name__ == "__main__":
    unittest.main()
