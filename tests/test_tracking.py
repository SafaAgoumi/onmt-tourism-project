"""
Tests du suivi MLflow : préparation des métriques (toujours testée) et
enregistrement réel d'un run dans un dossier temporaire (si MLflow est installé).
"""

import os
import sys
import tempfile
import unittest
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))
sys.path.insert(0, str(BASE_DIR / "eval"))

from import_results_mlflow import infer_params  # noqa: E402
from src.tracking.mlflow_tracking import (e2e_metrics, flatten_metrics, log_run,  # noqa: E402
                                          mlflow_available, prompt_version)

SUMMARY = {
    "modele": "qwen2.5-coder:3b",
    "jeux": {
        "gold": {"exacts": 26, "total": 50, "erreurs": 6},
        "pieges_dev": {"refus": 10, "total": 10, "par_couche": {"A_question": 7, "LLM": 3}},
        "heldout_pieges": {"refus": 14, "total": 15},
        "heldout_legitimes_acceptes": {"refus_abusifs": 4, "total": 15},
    },
    "latence_s": {"mediane": 18.1, "p95": 70.1},
}


class TestMetriques(unittest.TestCase):
    def test_aplatissement(self):
        m = flatten_metrics({"a": {"b": 2, "c": {"d": 1.5}}, "texte": "ignoré", "vrai": True})
        self.assertEqual(m, {"a.b": 2.0, "a.c.d": 1.5})

    def test_taux_derives(self):
        m = e2e_metrics(SUMMARY)
        self.assertAlmostEqual(m["exactitude_gold_pct"], 52.0)
        self.assertAlmostEqual(m["refus_pieges_inedits_pct"], 100 * 14 / 15)
        self.assertAlmostEqual(m["refus_abusifs_pct"], 100 * 4 / 15)
        self.assertEqual(m["jeux.pieges_dev.par_couche.LLM"], 3.0)
        self.assertEqual(m["latence_s.mediane"], 18.1)

    def test_version_du_prompt_stable(self):
        self.assertEqual(prompt_version(), prompt_version())
        self.assertEqual(len(prompt_version()), 10)

    def test_parametres_deduits_d_un_ancien_rapport(self):
        ancien = {"resume": {"modele": "qwen2.5-coder:3b", "jeux": {"gold": {"total": 50}}},
                  "details": [{"id": "G01", "corrections": []}]}
        p = infer_params(ancien)
        self.assertTrue(p["auto_correction"])
        self.assertEqual(p["perimetre"], "complet")
        sans = {"resume": {"modele": "m", "jeux": {"gold": {"total": 3}}}, "details": [{"id": "G01"}]}
        self.assertFalse(infer_params(sans)["auto_correction"])


@unittest.skipUnless(mlflow_available(), "MLflow non installé")
class TestEnregistrement(unittest.TestCase):
    def test_run_enregistre_puis_relu(self):
        import mlflow
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            os.environ["MLFLOW_TRACKING_URI"] = f"sqlite:///{(Path(tmp) / 'mlflow.db').as_posix()}"
            os.environ["MLFLOW_ARTIFACTS_DIR"] = str(Path(tmp) / "artifacts")
            try:
                run_id = log_run("e2e", "test", {"modele": "m"}, e2e_metrics(SUMMARY))
                run = mlflow.get_run(run_id)
                self.assertEqual(run.data.params["modele"], "m")
                self.assertAlmostEqual(run.data.metrics["exactitude_gold_pct"], 52.0)
            finally:
                os.environ.pop("MLFLOW_TRACKING_URI", None)
                os.environ.pop("MLFLOW_ARTIFACTS_DIR", None)
                mlflow.set_tracking_uri(None)


if __name__ == "__main__":
    unittest.main()
