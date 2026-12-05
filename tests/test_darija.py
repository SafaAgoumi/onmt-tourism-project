"""Tests de la darija (src/semantic/darija.py) : détection, traduction, prudence, pipeline."""

import json
import tempfile
import unittest
from pathlib import Path
from typing import ClassVar

import yaml

from src.semantic.darija import LEXIQUE_PATH, cle, detecter, traduire

ROOT = Path(__file__).resolve().parent.parent


class TestDetection(unittest.TestCase):
    def test_francais_inchange(self):
        for q in ["Quel est le 3e marché émetteur en 2023 ?",
                  "Combien de touristes à la fin de 2023 ?",                     # « fin » = « où » en darija
                  "Arrivées du T1 2024 pour MKT04 et REG09 ?",
                  "Taux d'occupation à Agadir en février 2023 ?"]:
            t = traduire(q)
            self.assertEqual((t.langue, t.francais), ("francais", q))

    def test_lettres_latines_et_arabes(self):
        self.assertEqual(detecter("Ch7al mn touriste ja f 2023 ?"), "darija_latine")     # chiffre-lettre
        self.assertEqual(detecter("chno homa les marchés dyal 2024"), "darija_latine")  # deux marqueurs
        self.assertEqual(detecter("شحال من سائح جا ف 2023؟"), "darija_arabe")


class TestTraduction(unittest.TestCase):
    CAS: ClassVar[dict[str, str]] = {
        "Ch7al mn touriste ja l lmaghrib f 3am 2023 ?": "Combien de touriste sont arrivés au Maroc en 2023 ?",
        "شحال من سائح جا للمغرب فعام 2023؟": "Combien de touristes sont arrivés au Maroc en 2023 ?",
        "أشمن جهة فيها أقل نسبة ديال الملء ف 2023؟":
            "Quelle région a le taux d'occupation le plus faible en 2023 ?",
        "Achmen jiha fiha ktar RevPAR f 2023 ?": "Quelle région a le RevPAR le plus élevé en 2023 ?",
        "شحال من سبليوني زارو جهة طنجة تطوان الحسيمة ف 2023؟":
            "Combien d'Espagnols ont visité la région Tanger Tétouan Al Hoceïma en 2023 ?",
    }

    def test_questions_types(self):
        for darija, francais in self.CAS.items():
            self.assertEqual(traduire(darija).francais.replace("?", " ?").replace("  ", " "), francais, darija)

    def test_variantes_d_orthographe(self):
        """ch7al = chhal = sh7al ; hamza, ta marbouta et voyelles brèves ignorées."""
        self.assertEqual(len({cle(m) for m in ("ch7al", "chhal", "sh7al")}), 1)
        self.assertEqual(cle("أَكادير"), cle("اكادير"))
        self.assertEqual(cle("جهة"), cle("جهه"))
        self.assertNotEqual(cle("3la"), cle("a3la"))              # « sur » / « le plus élevé »

    def test_chiffres_arabes_orientaux(self):
        self.assertIn("2023", traduire("شحال من سائح جا ف ٢٠٢٣؟").francais)

    def test_correspondances_affichables(self):
        t = traduire("Ch7al mn touriste ja l Mrrakch f 2023 ?")
        self.assertIn(("Mrrakch", "Marrakech"), t.correspondances)
        self.assertIn("à Marrakech", t.francais)


class TestPrudence(unittest.TestCase):
    def test_mot_arabe_inconnu_signale(self):
        t = traduire("شحال من سائح جا من الأرجنتين ف 2023؟")
        self.assertEqual(t.inconnus, ["الأرجنتين"])

    def test_arabizi_inconnu_signale_mais_francais_garde(self):
        t = traduire("Ch7al mn touriste ja mn l7wawi f 2023 ?")
        self.assertEqual(t.inconnus, ["l7wawi"])
        self.assertEqual(traduire("Ch7al dyal les nuitées internationales f 2023 ?").inconnus, [])

    def test_pays_non_suivis_traduits_pour_etre_refuses(self):
        self.assertIn("Brésil", traduire("شحال من سائح جا من البرازيل ف 2023؟").francais)
        self.assertIn("Indiens", traduire("شحال من سائح هندي جا ف 2024؟").francais)

    def test_lexique_sans_conflit(self):
        """Une même forme darija ne doit pas donner deux traductions (la 2e serait ignorée)."""
        data = yaml.safe_load(LEXIQUE_PATH.read_text(encoding="utf-8"))
        vus = {}
        for section in ("mots", "expressions"):
            for fr, formes in data[section].items():
                for f in formes:
                    k = " ".join(cle(m) for m in str(f).split())
                    self.assertEqual(vus.setdefault(k, fr), fr, f"« {f} » : {vus[k]} ou {fr} ?")

    def test_jeu_d_evaluation_couvert(self):
        for line in (ROOT / "eval" / "questions_darija.jsonl").read_text(encoding="utf-8").splitlines():
            q = json.loads(line)
            t = traduire(q["question"])
            self.assertTrue(t.est_darija, q["id"])
            self.assertEqual(t.inconnus, [], q["id"])


class TestPipeline(unittest.TestCase):
    """Doublure de LLM : on vérifie le refus et la sécurité, pas la qualité des chiffres."""

    @classmethod
    def setUpClass(cls):
        from src.audit.audit_logger import AuditLogger
        from src.llm.client import OfflineGoldBenchmarkClient
        from src.llm.text2sql import Text2SQLPipeline
        from src.rag.schema_linking import SchemaSelector
        cls.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.audit = AuditLogger(Path(cls.tmp.name) / "audit.db")
        cls.pipe = Text2SQLPipeline(llm_client=OfflineGoldBenchmarkClient(), audit_logger=cls.audit,
                                    schema_selector=SchemaSelector(mode="complet"), kpi_router=False)

    @classmethod
    def tearDownClass(cls):
        import gc
        del cls.pipe
        gc.collect()
        cls.tmp.cleanup()

    def ask(self, q, role="Direction", region=None):
        from src.security.rbac import UserContext
        return self.pipe.ask(q, UserContext("t", role, region))

    def test_marche_absent_refuse_dans_les_deux_ecritures(self):
        for q in ("شحال من سائح جا من البرازيل ف 2023؟", "Ch7al mn touriste brazili ja l lmaghrib f 2023 ?"):
            r = self.ask(q)
            self.assertEqual((r["status"], r["refusal_layer"]), ("REFUS", "A_question"), q)
            self.assertIn("Brésil", r["answer"])
            self.assertTrue(r["traduction"]["question_comprise"])

    def test_mot_inconnu_refuse_et_trace(self):
        r = self.ask("شحال من سائح جا من الأرجنتين ف 2023؟")
        self.assertEqual((r["status"], r["refusal_layer"]), ("REFUS", "darija"))
        self.assertIn("الأرجنتين", r["answer"])
        self.assertEqual(self.audit.get_recent_logs(1)[0]["action_type"], "REFUS_DONNEE_INEXISTANTE")

    def test_etancheite_regionale_en_lettres_arabes(self):
        """« مراكش » est traduit en « Marrakech » : le délégué de Souss-Massa est bloqué."""
        r = self.ask("شحال من سائح جا لمراكش ف 2023؟", "Regional", "REG09")
        self.assertEqual(r["status"], "BLOCKED_RBAC")

    def test_raisonnement_montre_la_question_comprise(self):
        r = self.ask("Ch7al mn touriste ja l lmaghrib f 2023 ?")
        self.assertEqual(r["raisonnement"][0]["etape"], "Darija (lettres latines)")
        self.assertIn("Combien de touriste", r["raisonnement"][0]["detail"])

    def test_francais_sans_etape_darija(self):
        r = self.ask("Combien de touristes sont arrivés au Maroc en 2023 ?")
        self.assertNotIn("traduction", r)
        self.assertFalse(r["raisonnement"][0]["etape"].startswith("Darija"))


if __name__ == "__main__":
    unittest.main()
