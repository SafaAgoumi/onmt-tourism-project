"""Tests de l'API HTTP (src/api) : jetons, profils, file d'attente, alertes.

Aucun LLM réel : le pipeline utilise la doublure OfflineGoldBenchmarkClient (elle recopie
le SQL de la question gold la plus proche) ; on teste la plomberie, pas la qualité.
"""

import gc
import tempfile
import threading
import time
import unittest
from dataclasses import asdict, dataclass, field
from pathlib import Path

from fastapi.testclient import TestClient

from src.api.auth import TokenStore, add_user
from src.api.main import create_app
from src.audit.audit_logger import AuditLogger

QUESTION_G01 = "Quel est le nombre total d'arrivées touristiques au Maroc sur l'année 2023 ?"


@dataclass
class FakeAlert:
    alert_id: str
    table: str
    perimetre: dict = field(default_factory=dict)
    severite: str = "élevée"
    mois: list = field(default_factory=lambda: ["2023-02"])
    periode: str = "février 2023"
    message: str = "Baisse anormale"

    def as_dict(self):
        return asdict(self)


ALERTS = [
    FakeAlert("A1", "fact_arrivals", {"region_id": "REG09"}, "critique"),
    FakeAlert("A2", "fact_arrivals", {"region_id": "REG01"}),
    FakeAlert("A3", "fact_budget", {}),
]


class ApiTestCase(unittest.TestCase):
    pipeline = None  # None : vrai pipeline avec la doublure de LLM
    question_timeout_s = 90

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        tmp = Path(cls.tmp.name)
        users = tmp / "api_users.yaml"
        cls.tokens = {
            "dg": add_user("dg_01", "Direction", path=users),
            "souss": add_user("reg_souss", "Regional", "REG09", path=users),
        }
        cls.audit = AuditLogger(tmp / "audit.db")
        pipeline = cls.pipeline
        if pipeline is None:
            from src.llm.client import OfflineGoldBenchmarkClient
            from src.llm.text2sql import Text2SQLPipeline
            from src.rag.schema_linking import SchemaSelector

            pipeline = Text2SQLPipeline(
                llm_client=OfflineGoldBenchmarkClient(),
                audit_logger=cls.audit,
                schema_selector=SchemaSelector(mode="complet"),
                kpi_router=False,
            )
        cls.app = create_app(
            pipeline=pipeline,
            llm_client=object(),
            tokens=TokenStore.load(users),
            audit=cls.audit,
            alerts_provider=lambda: ALERTS,
            queue_timeout_s=0.2,
            question_timeout_s=cls.question_timeout_s,
        )
        cls.client = TestClient(cls.app)

    @classmethod
    def tearDownClass(cls):
        cls.client.close()
        del cls.app, cls.client
        gc.collect()
        cls.tmp.cleanup()

    def get(self, path, who=None, **kw):
        headers = {"Authorization": f"Bearer {self.tokens[who]}"} if who else {}
        return self.client.get(path, headers=headers, **kw)

    def ask(self, question, who="dg", **extra):
        return self.client.post(
            "/question", json={"question": question, **extra}, headers={"Authorization": f"Bearer {self.tokens[who]}"}
        )


class TestAuthentification(ApiTestCase):
    def test_sante_sans_jeton(self):
        r = self.get("/sante")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["utilisateurs_configures"], 2)

    def test_sans_jeton_refuse_et_trace(self):
        r = self.client.get("/moi")
        self.assertEqual(r.status_code, 401)
        self.assertEqual(r.headers["WWW-Authenticate"], "Bearer")
        last = self.audit.get_recent_logs(1)[0]
        self.assertEqual((last["action_type"], last["status"]), ("AUTH_REFUSEE", "REFUS"))

    def test_jeton_inconnu_refuse(self):
        r = self.client.get("/moi", headers={"Authorization": "Bearer faux-jeton"})
        self.assertEqual(r.status_code, 401)

    def test_profil_lu_dans_le_jeton(self):
        moi = self.get("/moi", "souss").json()
        self.assertEqual((moi["role"], moi["region_id"]), ("Regional", "REG09"))
        self.assertNotIn("fact_budget", moi["tables"])

    def test_jeton_stocke_sous_forme_d_empreinte(self):
        stored = (Path(self.tmp.name) / "api_users.yaml").read_text(encoding="utf-8")
        self.assertNotIn(self.tokens["dg"], stored)


class TestQuestion(ApiTestCase):
    def test_reponse_sourcee(self):
        r = self.ask(QUESTION_G01)
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(body["status"], "SUCCESS")
        self.assertEqual(body["lignes_total"], 1)
        self.assertIn("fact_arrivals", [t["table"] for t in body["sources"]["tables"]])
        self.assertTrue(body["raisonnement"])
        self.assertGreaterEqual(body["attente_s"], 0)
        self.assertGreater(body["duree_s"], 0)

    def test_role_declare_dans_la_requete_ignore(self):
        """Un délégué qui se déclare « Direction » reste limité à sa région."""
        national = self.ask(QUESTION_G01).json()["data"][0][0]
        regional = self.ask(QUESTION_G01, who="souss", role="Direction").json()["data"][0][0]
        self.assertLess(float(regional), float(national))

    def test_noms_de_colonnes_renvoyes(self):
        self.assertEqual(self.ask(QUESTION_G01).json()["colonnes"], ["total_arrivals"])

    def test_darija_question_comprise_renvoyee(self):
        body = self.ask("شحال من سائح جا من البرازيل ف 2023؟").json()
        self.assertEqual(body["status"], "REFUS")
        self.assertIn("Brésil", body["traduction"]["question_comprise"])
        self.assertIsNone(self.ask(QUESTION_G01).json()["traduction"])

    def test_question_trop_courte(self):
        self.assertEqual(self.ask("?").status_code, 422)


class TestInterface(ApiTestCase):
    def test_accueil_redirige_vers_l_interface(self):
        r = self.client.get("/", follow_redirects=False)
        self.assertEqual((r.status_code, r.headers["location"]), (307, "/app/"))

    def test_page_servie_avec_en_tetes_de_securite(self):
        r = self.client.get("/app/")
        self.assertEqual(r.status_code, 200)
        self.assertIn("Copilote ONMT", r.text)
        self.assertIn("default-src 'self'", r.headers["content-security-policy"])
        self.assertEqual(r.headers["x-content-type-options"], "nosniff")
        self.assertEqual(self.client.get("/app/app.js").status_code, 200)

    def test_page_sans_ressource_externe_ni_html_injecte(self):
        """Rien n'est chargé depuis Internet, et le texte des réponses n'est jamais
        interprété comme du HTML (textContent, pas innerHTML)."""
        app_dir = Path(__file__).resolve().parent.parent / "app"
        fichiers = sorted(p for p in app_dir.iterdir() if p.suffix in {".html", ".js", ".css", ".svg"})
        self.assertGreaterEqual(
            {p.name for p in fichiers},
            {"index.html", "login.html", "app.js", "login.js", "clavier.js", "theme.js", "app.css", "icones.svg"},
        )
        for p in fichiers:
            text = p.read_text(encoding="utf-8")
            self.assertNotRegex(text, r"(src|href)=[\"']https?://", p.name)
            self.assertNotRegex(text, r"url\([\"']?https?://", p.name)
            self.assertNotIn("@import", text, p.name)
            if p.suffix == ".html":  # CSP : ni script ni style en ligne (ils seraient bloqués)
                self.assertNotRegex(text, r"<script(?![^>]*\bsrc=)", p.name)
                self.assertNotRegex(text, r"\sstyle=", p.name)
                self.assertNotRegex(text, r"\son[a-z]+=", p.name)
            if p.suffix == ".js":
                for dangerous in (
                    "innerHTML",
                    "outerHTML",
                    "insertAdjacentHTML",
                    "document.write",
                    "eval(",
                    "new Function",
                ):
                    self.assertNotIn(dangerous, text, p.name)

    def test_page_de_connexion(self):
        r = self.client.get("/app/login.html")
        self.assertEqual(r.status_code, 200)
        self.assertIn("Jeton d'accès", r.text)
        self.assertIn("default-src 'self'", r.headers["content-security-policy"])

    def test_documentation_sans_politique_stricte(self):
        """/docs charge Swagger depuis un CDN : la politique stricte ne vise que /app."""
        self.assertNotIn("content-security-policy", self.client.get("/docs").headers)


class TestMetriques(ApiTestCase):
    """GET /metrics, lu par Prometheus : des totaux, jamais de données."""

    def valeur(self, nom, **etiquettes):
        registre = self.app.state.metriques.registre
        return registre.get_sample_value(nom, etiquettes) or 0

    def test_questions_et_refus_comptes(self):
        self.ask(QUESTION_G01)
        self.ask("شحال من سائح جا من البرازيل ف 2023؟")
        self.assertEqual(self.valeur("copilote_questions_total", type="question", statut="SUCCESS", voie="sql"), 1)
        self.assertEqual(self.valeur("copilote_questions_total", type="question", statut="REFUS", voie="aucune"), 1)
        self.assertEqual(self.valeur("copilote_refus_total", couche="A_question"), 1)
        self.assertEqual(self.valeur("copilote_traitement_seconds_count", type="question"), 2)

    def test_jeton_refuse_compte(self):
        avant = self.valeur("copilote_auth_refusees_total")
        self.client.get("/moi")
        self.assertEqual(self.valeur("copilote_auth_refusees_total"), avant + 1)

    def test_mesures_http_par_point_d_entree(self):
        self.get("/moi", "dg")
        page = self.client.get("/metrics")
        self.assertEqual(page.status_code, 200)
        self.assertRegex(page.text, r'http_requests_total\{handler="/moi",method="GET",status="2xx"\}')
        self.assertRegex(page.text, r'http_request_duration_seconds_bucket\{handler="/moi",le="90.0"')

    def test_rien_de_confidentiel(self):
        """La page se lit sans jeton : ni question, ni utilisateur, ni chiffre de l'entrepôt."""
        total = self.ask(QUESTION_G01).json()["data"][0][0]
        page = self.client.get("/metrics").text
        for secret in ("dg_01", "reg_souss", "touristiques", str(total), *self.tokens.values()):
            self.assertNotIn(secret, page)


class TestRapport(ApiTestCase):
    def test_annees_disponibles(self):
        self.assertEqual(self.get("/rapport/annees", "dg").json()["annees"], [2023, 2024])

    def test_pdf_du_perimetre(self):
        r = self.get("/rapport", "souss", params={"annee": 2023})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers["content-type"], "application/pdf")
        self.assertIn("REG09", r.headers["content-disposition"])
        self.assertTrue(r.content.startswith(b"%PDF"))

    def test_annee_impossible(self):
        self.assertEqual(self.get("/rapport", "dg", params={"annee": 2022}).status_code, 422)

    def test_jeton_obligatoire(self):
        self.assertEqual(self.client.get("/rapport", params={"annee": 2023}).status_code, 401)


class TestAnalyse(ApiTestCase):
    """La doublure de LLM n'a ni plan ni synthèse : l'analyse se fait par règles."""

    def analyse(self, question, who="dg"):
        return self.client.post(
            "/analyse", json={"question": question}, headers={"Authorization": f"Bearer {self.tokens[who]}"}
        )

    def test_experts_et_synthese(self):
        r = self.analyse("Comment se porte le marché allemand en 2023 et nos campagnes y sont-elles rentables ?")
        self.assertEqual(r.status_code, 200)
        d = r.json()
        self.assertEqual(d["status"], "SUCCESS")
        self.assertEqual(d["plan"]["experts"], ["marches", "budget"])
        self.assertEqual(d["synthese"]["redigee_par"], "regles")
        self.assertTrue(d["experts"][0]["faits"][0]["sql"])
        self.assertGreaterEqual(d["attente_s"], 0)

    def test_profil_lu_dans_le_jeton(self):
        d = self.analyse("Bilan des campagnes 2024", "souss").json()
        self.assertEqual((d["status"], d["plan"]["ecartes"]), ("AUCUN_RESULTAT", ["budget"]))

    def test_hors_champ_et_jeton_obligatoire(self):
        self.assertEqual(self.analyse("Bilan 2019").json()["status"], "HORS_CHAMP")
        self.assertEqual(self.client.post("/analyse", json={"question": "Bilan 2023"}).status_code, 401)


class TestHistorique(ApiTestCase):
    """Chaque échange est relu depuis le journal d'audit, chacun ne voit que les siens."""

    def test_echange_trace_et_relu_tel_quel(self):
        r = self.ask(QUESTION_G01).json()
        self.assertIsInstance(r["echange_id"], int)
        h = self.get("/historique", "dg").json()
        self.assertEqual(h["echanges"][0]["id"], r["echange_id"])
        self.assertEqual((h["echanges"][0]["question"], h["echanges"][0]["type"]), (QUESTION_G01, "question"))
        e = self.get(f"/historique/{r['echange_id']}", "dg").json()
        self.assertEqual(e["reponse"]["data"], r["data"])
        self.assertEqual(e["reponse"]["sql"], r["sql"])
        self.assertEqual(len(e["empreinte"]), 64)

    def test_chacun_ses_echanges(self):
        r = self.ask(QUESTION_G01, who="dg").json()
        self.assertNotIn(r["echange_id"], [x["id"] for x in self.get("/historique", "souss").json()["echanges"]])
        self.assertEqual(self.get(f"/historique/{r['echange_id']}", "souss").status_code, 404)

    def test_refus_aussi_dans_l_historique(self):
        r = self.ask("شحال من سائح جا من البرازيل ف 2023؟", who="souss").json()  # refusé : Brésil inconnu
        e = self.get(f"/historique/{r['echange_id']}", "souss").json()
        self.assertEqual(e["statut"], r["status"])
        self.assertNotEqual(e["statut"], "SUCCESS")

    def test_pages_et_verification(self):
        for _ in range(3):
            self.ask(QUESTION_G01, who="souss")
        p1 = self.get("/historique", "souss", params={"limite": 2}).json()
        self.assertEqual(len(p1["echanges"]), 2)
        p2 = self.get("/historique", "souss", params={"limite": 2, "avant": p1["suite"]}).json()
        self.assertTrue(p2["echanges"])
        self.assertLess(p2["echanges"][0]["id"], p1["echanges"][-1]["id"])
        self.assertTrue(self.get("/historique/verification", "souss").json()["valide"])

    def test_jeton_obligatoire(self):
        self.assertEqual(self.client.get("/historique").status_code, 401)
        self.assertEqual(self.client.get("/historique/1").status_code, 401)


class SlowPipeline:
    """Pipeline factice qui reste occupé tant qu'on ne le libère pas."""

    def __init__(self):
        self.release = threading.Event()
        self.started = threading.Event()

    def ask(self, question, user):
        self.started.set()
        self.release.wait(5)
        return {"status": "SUCCESS", "answer": "ok", "sql": "SELECT 1", "data": [(1,)]}


class TestFileAttente(ApiTestCase):
    pipeline = SlowPipeline()

    def test_une_question_a_la_fois(self):
        first = {}
        t = threading.Thread(target=lambda: first.setdefault("r", self.ask("première question")))
        t.start()
        self.assertTrue(self.pipeline.started.wait(5))
        busy = self.ask("deuxième question")
        self.pipeline.release.set()
        t.join(5)
        self.assertEqual(busy.status_code, 503)
        self.assertIn("Retry-After", busy.headers)
        self.assertEqual(first["r"].status_code, 200)


class TestAlertes(ApiTestCase):
    pipeline = SlowPipeline()  # seul le RBAC du pipeline sert ici

    @classmethod
    def setUpClass(cls):
        from src.security.rbac import RBACEngine

        cls.pipeline.rbac = RBACEngine()
        super().setUpClass()

    def test_perimetre_du_profil(self):
        self.assertEqual({a["alert_id"] for a in self.get("/alertes", "dg").json()["alertes"]}, {"A1", "A2", "A3"})
        self.assertEqual([a["alert_id"] for a in self.get("/alertes", "souss").json()["alertes"]], ["A1"])

    def test_filtre_par_severite(self):
        r = self.get("/alertes", "dg", params={"severite": "critique"}).json()
        self.assertEqual(r["nombre"], 1)

    def test_diffusion_tracee(self):
        self.get("/alertes", "souss")
        last = self.audit.get_recent_logs(1)[0]
        self.assertEqual(last["action_type"], "ALERTES_DIFFUSEES")


class DeadlinePipeline:
    """Pipeline factice dont le modèle dépasse le budget de temps."""

    class Slow:
        timeout_s = 300

        def generate(self, prompt, temperature=0.0):
            time.sleep(0.4)
            return ""

    def __init__(self):
        from src.llm.deadline import DeadlineLLM

        self.llm = DeadlineLLM(self.Slow())

    def ask(self, question, user):
        self.llm.generate("p")  # 0,4 s : épuise le budget de 0,2 s
        self.llm.generate("p")  # QuestionTimeout
        return {"status": "SUCCESS", "data": []}


class TestDelai(ApiTestCase):
    pipeline = DeadlinePipeline()
    question_timeout_s = 0.2

    def test_question_trop_longue_arretee_proprement(self):
        r = self.ask("une question bien trop longue à calculer")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["status"], "DELAI_DEPASSE")
        echange, delai = self.audit.get_recent_logs(2)  # du plus récent au plus ancien
        self.assertEqual((delai["action_type"], delai["status"]), ("DELAI_DEPASSE", "DELAI"))
        self.assertEqual((echange["action_type"], echange["status"]), ("ECHANGE_QUESTION", "DELAI_DEPASSE"))
        # la file est libérée : la question suivante n'attend pas
        self.assertEqual(self.ask("encore une question").json()["attente_s"], 0)


class PreloadLLM:
    model = "fake"

    def preload(self):
        return 1.5


class RecordingPipeline:
    def __init__(self):
        self.asked = []

    def ask(self, question, user):
        self.asked.append((question, user.user_id))
        return {"status": "SUCCESS", "data": []}


class TestPrechargement(unittest.TestCase):
    def test_modele_precharge_puis_question_de_prechauffage(self):
        pipeline = RecordingPipeline()
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            app = create_app(
                pipeline=pipeline,
                llm_client=PreloadLLM(),
                tokens=TokenStore([]),
                audit=AuditLogger(Path(tmp) / "audit.db"),
                preload=True,
            )
            with TestClient(app) as client:  # « with » : démarrage de l'application
                for _ in range(50):
                    etat = client.get("/sante").json()["prechargement"]
                    if etat["etat"] != "en cours":
                        break
                    time.sleep(0.05)
        self.assertEqual((etat["etat"], etat["chargement_s"]), ("fait", 1.5))
        self.assertIn("prechauffage_s", etat)
        self.assertEqual([u for _, u in pipeline.asked], ["prechauffage"])

    def test_sans_prechargement_quand_on_injecte_un_pipeline(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            app = create_app(
                pipeline=SlowPipeline(),
                llm_client=PreloadLLM(),
                tokens=TokenStore([]),
                audit=AuditLogger(Path(tmp) / "audit.db"),
            )
            with TestClient(app) as client:
                self.assertEqual(client.get("/sante").json()["prechargement"]["etat"], "desactive")


if __name__ == "__main__":
    unittest.main()
