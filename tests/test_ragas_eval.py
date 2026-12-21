"""
Tests du harnais RAGAS hors appel au juge : sélection des réponses et accord juge / humain.
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from eval.run_ragas_eval import LABELS, agreement, load_samples


class TestHarnaisRagas(unittest.TestCase):
    def test_seules_les_reponses_donnees_sont_jugees(self):
        report = {
            "generation": {
                "detail": [
                    {"id": "D01", "status": "SUCCESS", "contexts": ["c"], "question": "q", "reponse": "r [1]"},
                    {"id": "D02", "status": "NON_TROUVE", "contexts": ["c"], "question": "q", "reponse": "non"},
                    {"id": "D03", "status": "SUCCESS", "contexts": [], "question": "q", "reponse": "r"},
                ]
            }
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "g.json"
            path.write_text(json.dumps(report), encoding="utf-8")
            answered, abstentions = load_samples(path)
        self.assertEqual([s["id"] for s in answered], ["D01"])
        self.assertEqual([s["id"] for s in abstentions], ["D02"])

    def test_accord_et_fautes_detectees(self):
        labels = {"A": {"fidele": True}, "B": {"fidele": False}, "C": {"fidele": False}}
        scores = [
            {"id": "A", "fidelite": 1.0},
            {"id": "B", "fidelite": 0.2},
            {"id": "C", "fidelite": 0.9},
            {"id": "Z", "fidelite": 0.0},
        ]  # Z non étiqueté
        acc = agreement(scores, labels, "fidelite", "fidele")
        self.assertEqual(acc["cas"], 3)
        self.assertAlmostEqual(acc["accord_pct"], 200 / 3)
        self.assertEqual((acc["fautes_detectees"], acc["fautes_totales"]), (1, 2))
        self.assertEqual(acc["desaccords"], ["C"])

    def test_echec_du_juge_exclu_de_l_accord(self):
        acc = agreement([{"id": "A", "fidelite": None}], {"A": {"fidele": True}}, "fidelite", "fidele")
        self.assertEqual(acc["cas"], 0)

    def test_etiquettes_bien_formees(self):
        ids = set()
        for line in LABELS.read_text(encoding="utf-8").splitlines():
            r = json.loads(line)
            self.assertIsInstance(r["fidele"], bool)
            self.assertIsInstance(r["pertinente"], bool)
            self.assertTrue(r["note"])
            ids.add(r["id"])
        questions = {
            json.loads(q)["id"]
            for q in (BASE_DIR / "eval/questions_docs.jsonl").read_text(encoding="utf-8").splitlines()
        }
        self.assertTrue(ids <= questions)


if __name__ == "__main__":
    unittest.main()
