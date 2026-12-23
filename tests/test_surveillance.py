"""Cohérence de la surveillance (monitoring/) avec l'application.

Une mesure renommée dans le code laisserait un graphique vide et une alerte muette, sans
aucun message d'erreur. Le déclenchement des alertes, lui, est testé par promtool
(monitoring/tests_alertes.yml), dans le pipeline.
"""

import json
import re
import unittest
from pathlib import Path

import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api.metriques import Metriques

DOSSIER = Path(__file__).resolve().parent.parent / "monitoring"


def lire(nom):
    return yaml.safe_load((DOSSIER / nom).read_text(encoding="utf-8"))


class TestSurveillance(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.collecte = lire("prometheus.yml")["scrape_configs"][0]
        cls.alertes = {r["alert"]: r for r in lire("alertes.yml")["groups"][0]["rules"]}
        tableau = json.loads((DOSSIER / "grafana/dashboards/copilote.json").read_text(encoding="utf-8"))
        cls.panneaux = {p["title"]: p for p in tableau["panels"]}
        cls.requetes = [r["expr"] for r in cls.alertes.values()]
        cls.requetes += [c["expr"] for p in cls.panneaux.values() for c in p["targets"]]

    def test_mesures_publiees_par_l_application(self):
        app = FastAPI()
        app.get("/question")(lambda: "ok")
        Metriques(app).compter("question", {"status": "REFUS"})
        client = TestClient(app)
        client.get("/question")
        page = client.get("/metrics").text
        utilisees = set(re.findall(r"\b(?:http|copilote)_[a-z_]+", " ".join(self.requetes)))
        self.assertGreaterEqual(len(utilisees), 5)
        for mesure in utilisees:
            self.assertRegex(page, rf"(?m)^{mesure}[ {{]", mesure)

    def test_meme_nom_de_tache_partout(self):
        noms = set(re.findall(r'job="([^"]+)"', " ".join(self.requetes)))
        self.assertEqual(noms, {self.collecte["job_name"]})

    def test_adresse_surveillee_est_celle_du_deploiement(self):
        pipeline = (DOSSIER.parent / ".github/workflows/ci-cd.yml").read_text(encoding="utf-8")
        self.assertIn(f"URL: https://{self.collecte['static_configs'][0]['targets'][0]}", pipeline)
        self.assertEqual(self.collecte["scheme"], "https")

    def test_seuils_et_durees_des_alertes(self):
        attendu = {
            "CibleIndisponible": ("== 0", "1m"),
            "LatenceElevee": ("> 0.5", "2m"),
            "ErreursServeur": ("> 5", "2m"),
        }
        self.assertEqual(set(self.alertes), set(attendu))
        for nom, (seuil, duree) in attendu.items():
            self.assertTrue(self.alertes[nom]["expr"].endswith(seuil), nom)
            self.assertEqual(self.alertes[nom]["for"], duree)

    def test_source_de_donnees_du_tableau(self):
        uid = lire("grafana/datasources/prometheus.yml")["datasources"][0]["uid"]
        self.assertEqual({p["datasource"]["uid"] for p in self.panneaux.values()}, {uid})

    def test_ports_ouverts_sur_cette_machine_seulement(self):
        ports = [p for s in lire("docker-compose.yml")["services"].values() for p in s["ports"]]
        self.assertEqual(len(ports), 2)
        self.assertTrue(all(p.startswith("127.0.0.1:") for p in ports), ports)


if __name__ == "__main__":
    unittest.main()
