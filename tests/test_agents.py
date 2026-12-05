"""Tests de l'analyse multi-agents (src/agents) : plan, experts, synthèse vérifiée, profils.

Aucun LLM réel : une doublure renvoie un plan et une synthèse choisis par le test
(fidèle, inventée, trop lente). Les experts, eux, calculent sur le vrai entrepôt.
"""

import gc
import re
import tempfile
import unittest
from pathlib import Path

from src.agents.orchestrator import Orchestrateur, nombres, verifier_chiffres
from src.audit.audit_logger import AuditLogger
from src.llm.deadline import QuestionTimeout
from src.reports.note import fmt_nombre
from src.security.rbac import RBACEngine, UserContext
from src.semantic.metrics import MetricCompiler, MetricQuery

DG = UserContext("dg", "Direction")
ANALYSTE = UserContext("an", "Analyste")
SOUSS = UserContext("souss", "Regional", "REG09")
Q_ALLEMAGNE = "Comment se porte le marché allemand en 2023 et nos campagnes y sont-elles rentables ?"


class FauxModele:
    """Plan : `experts` ; synthèse : `synthese(faits)` (faits = lignes « - … » du prompt)."""

    def __init__(self, experts=None, synthese=None, erreur=None):
        self.experts, self.synthese, self.erreur = experts, synthese, erreur
        self.prompts = []

    def generate_json(self, prompt, schema):
        self.prompts.append(prompt)
        if self.erreur:
            raise self.erreur
        return {"experts": self.experts or [], "raison": "choix du faux modèle"}

    def generate(self, prompt, temperature=0.0):
        self.prompts.append(prompt)
        if self.erreur:
            raise self.erreur
        faits = [line[2:] for line in prompt.splitlines() if line.startswith("- ")]
        return self.synthese(faits) if self.synthese else ""


def fidele(faits):
    return "En résumé : " + " ".join(faits[:2])


class AgentsTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.audit = AuditLogger(Path(cls.tmp.name) / "audit.db")
        cls.rbac = RBACEngine()

    @classmethod
    def tearDownClass(cls):
        gc.collect()
        cls.tmp.cleanup()

    def orch(self, llm=None):
        return Orchestrateur(llm=llm, rbac=self.rbac, audit=self.audit)


class TestVerification(unittest.TestCase):
    FAITS = ("Campagnes : 401 600 000 MAD investis (ROI de 9,00)",
             "Arrivées : 1 174 112 (+33,0 %)")

    def test_chiffres_recopies_ou_arrondis_acceptes(self):
        texte = "401,6 millions de MAD, ROI de 9, 1 174 112 arrivées (environ 1,2 million), +33 %."
        self.assertEqual(verifier_chiffres(texte, list(self.FAITS)), [])

    def test_chiffre_invente_ou_tronque_rejete(self):
        self.assertEqual(verifier_chiffres("ROI de 9,5 et 45 % de hausse", self.FAITS), ["9,5", "45"])
        self.assertEqual(verifier_chiffres("1 174 000 arrivées", self.FAITS), ["1 174 000"])

    def test_petits_entiers_toleres(self):
        self.assertEqual(verifier_chiffres("les 3 premiers marchés, 1er trimestre", self.FAITS), [])

    def test_lecture_des_nombres(self):
        self.assertEqual([v for _, v, _ in nombres("11,7 millions et 8 MAD")], [11_700_000, 8])


class TestPlan(AgentsTestCase):
    def test_perimetre_deduit_de_la_question(self):
        p = self.orch().perimetre(Q_ALLEMAGNE, DG)
        self.assertEqual((p.annee, p.marche, p.region), (2023, "MKT04", None))

    def test_annee_par_defaut_et_region_du_delegue(self):
        p = self.orch().perimetre("Quelle saisonnalité ?", SOUSS)
        self.assertEqual((p.annee, p.region), (max(self.orch().years), "REG09"))

    def test_annee_sans_donnees(self):
        res = self.orch().analyser("Bilan 2019", DG)
        self.assertEqual(res["status"], "HORS_CHAMP")
        self.assertIn("2019", res["answer"])

    def test_le_modele_propose_les_regles_completent(self):
        experts, source, raison = self.orch(FauxModele(["marches"])).choisir_experts(Q_ALLEMAGNE)
        self.assertEqual((experts, source), (["marches", "budget"], "modele"))
        self.assertIn("ajouté par les règles : budget", raison)

    def test_modele_indisponible_repli_sur_les_regles(self):
        experts, source, raison = self.orch(FauxModele(erreur=ConnectionError("arrêté"))).choisir_experts(Q_ALLEMAGNE)
        self.assertEqual((experts, source), (["marches", "budget"], "regles"))
        self.assertIn("ConnectionError", raison)

    def test_question_vague_tous_les_experts(self):
        experts, _, _ = self.orch().choisir_experts("Fais-moi un bilan")
        self.assertEqual(experts, ["marches", "saisonnalite", "budget"])


class TestExperts(AgentsTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.res = Orchestrateur(llm=FauxModele(["marches", "budget"], fidele), rbac=cls.rbac,
                                audit=cls.audit).analyser(Q_ALLEMAGNE, DG)

    def test_experts_du_plan_en_parallele_puis_synthese(self):
        self.assertEqual(self.res["status"], "SUCCESS")
        self.assertEqual([r["expert"] for r in self.res["experts"]], ["marches", "budget"])
        etapes = [e["etape"] for e in self.res["raisonnement"]]
        self.assertEqual(etapes[:2], ["Périmètre", "Plan"])
        self.assertEqual(etapes[-2:], ["Synthèse COMEX", "Vérification"])

    def test_memes_chiffres_que_la_couche_kpi(self):
        sql = MetricCompiler().compile(MetricQuery(["arrivees"], annees=[2023], filtres={"marche": ["MKT04"]}))
        (attendu,), = self.rbac.execute_query(sql, DG, audit_logger=self.audit)
        premier = self.res["experts"][0]["faits"][0]
        self.assertIn(fmt_nombre(float(attendu)), premier["texte"])
        self.assertTrue(premier["sql"] and premier["formules"])

    def test_synthese_fidele_gardee(self):
        s = self.res["synthese"]
        self.assertEqual((s["redigee_par"], s["rejet"]), ("modele", None))
        self.assertTrue(self.res["answer"].startswith("En résumé"))

    def test_trace_dans_l_audit(self):
        logs = self.audit.get_recent_logs(100)
        analyse = [e for e in logs if e["action_type"] == "ANALYSE_MULTI_AGENTS"]
        self.assertTrue(analyse)
        self.assertTrue(any((e["prompt_text"] or "").startswith("Analyse [budget]")
                            for e in logs if e["action_type"] == "SQL_QUERY"))


class TestSynthese(AgentsTestCase):
    def test_chiffre_invente_texte_ecarte(self):
        res = self.orch(FauxModele(["marches"], lambda f: "Les arrivées ont atteint 99 999 999.")).analyser(
            "Marché allemand en 2023 ?", DG)
        s = res["synthese"]
        self.assertEqual(s["redigee_par"], "regles")
        self.assertIn("99 999 999", s["rejet"])
        self.assertNotIn("99 999 999", res["answer"])
        self.assertEqual(res["raisonnement"][-2]["resultat"], "ÉCHEC")

    def test_modele_trop_lent_les_chiffres_restent_livres(self):
        res = self.orch(FauxModele(erreur=QuestionTimeout(1))).analyser("Marché allemand en 2023 ?", DG)
        self.assertEqual(res["status"], "SUCCESS")
        self.assertEqual(res["synthese"]["redigee_par"], "regles")
        self.assertIn("1 174 112", res["answer"].replace(" ", " "))

    def test_sans_modele(self):
        res = self.orch().analyser("Saisonnalité 2023", DG)
        self.assertEqual(res["plan"]["source"], "regles")
        self.assertRegex(res["answer"], r"Pic des arrivées en \w+")


class TestDarija(AgentsTestCase):
    def test_question_en_darija_traduite_avant_le_plan(self):
        res = self.orch().analyser("Kifach dayr marché lalman f 2023 w les campagnes dyalhom ?", DG)
        self.assertEqual(res["raisonnement"][0]["etape"], "Darija (lettres latines)")
        self.assertEqual((res["plan"]["marche"], res["plan"]["annee"]), ("MKT04", 2023))
        self.assertIn("budget", res["plan"]["experts"])

    def test_mot_inconnu_refuse(self):
        res = self.orch().analyser("شحال من سائح جا من الأرجنتين ف 2023؟", DG)
        self.assertEqual(res["status"], "HORS_CHAMP")
        self.assertIn("الأرجنتين", res["answer"])


class TestProfils(AgentsTestCase):
    def test_budget_ecarte_pour_le_delegue(self):
        res = self.orch().analyser("Campagnes et marchés 2023", SOUSS)
        self.assertEqual(res["plan"]["ecartes"], ["budget"])
        self.assertEqual([r["expert"] for r in res["experts"]], ["marches"])
        self.assertIn("Souss-Massa", res["plan"]["perimetre"])

    def test_seulement_le_budget_demande_et_interdit(self):
        res = self.orch().analyser("Bilan des campagnes 2024", SOUSS)
        self.assertEqual(res["status"], "AUCUN_RESULTAT")
        self.assertIn("pas accès", res["answer"])

    def test_autre_region_refusee_par_le_rbac(self):
        res = self.orch().analyser("Saisonnalité à Marrakech en 2023", SOUSS)
        self.assertEqual(res["status"], "AUCUN_RESULTAT")
        self.assertTrue(all(r["refus"] for r in res["experts"]))
        self.assertTrue(any(e["action_type"] == "BLOCKED_RBAC" and e["user_id"] == "souss"
                            for e in self.audit.get_recent_logs(20)))

    def test_analyste_sans_budget_mais_avec_campagnes(self):
        res = self.orch().analyser("Rentabilité des campagnes 2023", ANALYSTE)
        budget = res["experts"][0]
        self.assertFalse(budget["refus"])
        textes = " ".join(f["texte"] for f in budget["faits"])
        self.assertIn("ROI", textes)
        self.assertNotIn("alloués", textes)          # fact_budget interdit à l'analyste
        self.assertFalse(re.search(r"par touriste", textes))


if __name__ == "__main__":
    unittest.main()
