"""Tests de la version en ligne : client de démonstration, jetons par variable, tests de fumée."""

import contextlib
import gc
import io
import json
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from deploiement import tests_fumee as fumee
from src.api.auth import TokenStore, add_user
from src.api.auth import main as auth_main
from src.api.main import create_app
from src.audit.audit_logger import AuditLogger
from src.llm.client import get_llm_client
from src.llm.demo import EVAL_DIR, DemoClient, lire_jsonl
from src.llm.text2sql import Text2SQLPipeline
from src.security.rbac import UserContext

ROOT = Path(__file__).resolve().parent.parent
GOLD = {q["id"]: q["question"] for q in lire_jsonl(EVAL_DIR / "questions_gold.jsonl")}


def pistes() -> list[tuple[str, bool]]:
    """(question, approfondie) des questions prêtes de l'interface."""
    js = (ROOT / "app" / "app.js").read_text(encoding="utf-8")
    bloc = js[js.index("const PISTES") : js.index("const LIGNES_AFFICHEES")]
    return [(q, "approfondie: true" in suite) for q, suite in re.findall(r'\{ q: "([^"]+)"([^}]*)\}', bloc)]


class TestClientDemo(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.pipe = Text2SQLPipeline(
            llm_client=DemoClient(), audit_logger=AuditLogger(Path(cls.tmp.name) / "audit.db"), kpi_router=None
        )

    @classmethod
    def tearDownClass(cls):
        del cls.pipe
        gc.collect()
        cls.tmp.cleanup()

    def ask(self, question, role="Direction", region=None):
        return self.pipe.ask(question, UserContext("t", role, region))

    def test_choisi_explicitement(self):
        with mock.patch.dict(os.environ, {"LLM_PROVIDER": "demo"}):
            self.assertIsInstance(get_llm_client(), DemoClient)

    def test_questions_preparees(self):
        for question in GOLD.values():
            with self.subTest(question):
                self.assertEqual(self.ask(question)["status"], "SUCCESS")

    def test_formule_validee_et_pas_seulement_du_sql(self):
        self.assertEqual(self.ask(GOLD[1])["indicateur"]["demande"]["mesures"], ["arrivees"])

    def test_pistes_de_l_interface(self):
        simples = [q for q, approfondie in pistes() if not approfondie]
        self.assertGreaterEqual(len(simples), 12)
        for question in simples:
            with self.subTest(question):
                self.assertEqual(self.ask(question)["status"], "SUCCESS")

    def test_accents_majuscules_et_ponctuation_ignores(self):
        self.assertEqual(self.ask(GOLD[1].upper().replace("É", "E").rstrip(" ?"))["status"], "SUCCESS")

    def test_question_voisine_refusee(self):
        """Le défaut de la doublure de test : répondre 2023 quand on demande 2022."""
        for question in (GOLD[1].replace("2023", "2022"), "Combien de touristes français sont arrivés en 2023 ?"):
            r = self.ask(question)
            self.assertEqual((r["status"], r["data"]), ("REFUS", []), question)
            self.assertIn("démonstration", r["answer"])

    def test_controle_d_acces_inchange(self):
        r = self.ask(
            "Quel est le nombre total de sièges aériens programmés vers Marrakech en 2023 ?", "Regional", "REG09"
        )
        self.assertNotEqual(r["status"], "SUCCESS")

    def test_autre_prompt_sans_reponse(self):
        """Synthèse et choix des experts : rien d'inventé, les règles prennent le relais."""
        client = DemoClient()
        self.assertEqual(client.generate("Rédige une synthèse des faits."), "")
        self.assertEqual(client.generate_json("Choisis les experts.", {}), {})


class TestJetonsEnLigne(unittest.TestCase):
    def test_exporter_puis_charger(self):
        with tempfile.TemporaryDirectory() as tmp:
            fichier = Path(tmp) / "users.yaml"
            jeton = add_user("demo", "Regional", "REG09", path=fichier)
            add_user("autre", "Direction", path=fichier)
            sortie = io.StringIO()
            with mock.patch("src.api.auth.DEFAULT_USERS_PATH", fichier), contextlib.redirect_stdout(sortie):
                auth_main(["exporter", "demo"])
                with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                    auth_main(["exporter", "absent"])
        self.assertNotIn(jeton, sortie.getvalue())
        with mock.patch.dict(os.environ, {"API_USERS": sortie.getvalue()}):
            store = TokenStore.load()
        self.assertEqual([u.user_id for u in store.users], ["demo"])
        self.assertEqual(store.authenticate(jeton).region_id, "REG09")
        self.assertIsNone(store.authenticate("faux"))


class TestFumee(unittest.TestCase):
    """Le script de test de fumée, contre la vraie application en mode démonstration."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        tmp = Path(cls.tmp.name)
        cls.jeton = add_user("fumee", "Direction", path=tmp / "users.yaml")
        cls.app = create_app(
            llm_client=DemoClient(), tokens=TokenStore.load(tmp / "users.yaml"), audit=AuditLogger(tmp / "audit.db")
        )
        cls.client = TestClient(cls.app)

    @classmethod
    def tearDownClass(cls):
        cls.client.close()
        del cls.app, cls.client
        gc.collect()
        cls.tmp.cleanup()

    def appeler(self, chemin, jeton=None, corps=None):
        entetes = {"Authorization": f"Bearer {jeton}"} if jeton else {}
        r = self.client.request("POST" if corps else "GET", chemin, headers=entetes, json=corps)
        return r.status_code, r.text

    def test_application_saine(self):
        sante = fumee.attendre_version(self.appeler, "locale", 0, 0)
        for nom, reussi in fumee.verifier(self.appeler, sante, self.jeton):
            self.assertTrue(reussi, nom)

    def test_mauvais_jeton_detecte(self):
        sante = json.loads(self.appeler("/sante")[1])
        echecs = [nom for nom, reussi in fumee.verifier(self.appeler, sante, "faux") if not reussi]
        self.assertIn("avec le jeton de test : accès accordé", echecs)

    def test_ancienne_version_ou_panne_non_acceptee(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertIsNone(fumee.attendre_version(self.appeler, "autre-commit", 0, 0))
            self.assertIsNone(fumee.attendre_version(lambda _: (0, "connexion refusée"), "locale", 0, 0))

    def lancer(self, **env):
        sortie = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
        with (
            mock.patch.dict(os.environ, env),
            mock.patch.object(fumee, "appelant", lambda _url: self.appeler),
            contextlib.redirect_stdout(sortie),
        ):
            return fumee.main()

    def test_code_de_sortie(self):
        self.assertEqual(self.lancer(URL="https://exemple.test", VERSION="locale", JETON=self.jeton), 0)
        self.assertEqual(self.lancer(URL="https://exemple.test", VERSION="locale", JETON="faux"), 1)

    def test_jeton_jamais_envoye_en_http(self):
        self.assertEqual(self.lancer(URL="http://exemple.test", VERSION="locale", JETON=self.jeton), 1)

    def test_adresse_injoignable(self):
        self.assertEqual(fumee.appelant("http://127.0.0.1:9")("/sante")[0], 0)


if __name__ == "__main__":
    unittest.main()
