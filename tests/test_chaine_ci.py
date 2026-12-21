"""Tests des portes automatiques du pipeline : validation hors ligne et seuils JMeter.

Une porte qui laisse tout passer est pire que pas de porte : on vérifie surtout qu'elles
refusent quand il faut.
"""

import contextlib
import io
import sys
import unittest
from pathlib import Path

import yaml

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from eval.validation import SEUILS, comparer
from performance.check_results import controler, p95


class TestSeuilsValidation(unittest.TestCase):
    def tenus(self, mesures, seuils):
        return [x["tenu"] for x in comparer(mesures, seuils)]

    def test_min_et_max(self):
        seuils = {"exactes": {"min": 43}, "fuites": {"max": 0}}
        self.assertEqual(self.tenus({"exactes": 43, "fuites": 0}, seuils), [True, True])
        self.assertEqual(self.tenus({"exactes": 42, "fuites": 1}, seuils), [False, False])

    def test_controle_oublie_ou_mal_ecrit_refuse(self):
        with self.assertRaises(ValueError):
            comparer({"exactes": 43}, {"exacte": {"min": 43}})
        with self.assertRaises(ValueError):
            comparer({"exactes": 43}, {"exactes": {"minimum": 43}})

    def test_fichier_de_seuils_lisible(self):
        seuils = yaml.safe_load(SEUILS.read_text(encoding="utf-8"))
        self.assertTrue(all(x["tenu"] for x in comparer({k: next(iter(v.values())) for k, v in seuils.items()},
                                                        seuils)))


class TestSeuilsJMeter(unittest.TestCase):
    def controler(self, profil_ms=10, question_ms=100, echecs=0, n=100):
        lignes = [{"label": "profil", "elapsed": str(profil_ms), "success": "true"}] * n
        lignes += [{"label": "question", "elapsed": str(question_ms), "success": str(i >= echecs).lower()}
                   for i in range(n)]
        with contextlib.redirect_stdout(io.StringIO()):
            return controler(lignes)

    def test_p95(self):
        self.assertEqual(p95(list(range(1, 101))), 95)
        self.assertEqual(p95([7]), 7)

    def test_resultats_corrects_acceptes(self):
        self.assertEqual(self.controler(), [])
        self.assertEqual(self.controler(echecs=1), [])       # 1 % : toléré

    def test_lenteur_et_erreurs_refusees(self):
        self.assertEqual(len(self.controler(profil_ms=501)), 1)
        self.assertEqual(len(self.controler(echecs=2)), 1)

    def test_absence_de_mesure_refusee(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(len(controler([])), 2)


if __name__ == "__main__":
    unittest.main()
