"""
Importe dans MLflow les rapports d'évaluation déjà produits (eval/results/e2e_*.json).

Utile pour les évaluations lancées avant l'intégration de MLflow : leur configuration
est déduite du rapport lui-même quand elle n'y est pas écrite :
  - auto-correction : le champ « corrections » existe dans les détails ;
  - périmètre       : 50 questions gold = évaluation complète, sinon essai partiel.

Un rapport déjà importé (même nom de fichier) n'est pas réimporté.

Usage : python eval/import_results_mlflow.py
"""

import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from src.tracking.mlflow_tracking import (EXPERIMENTS, e2e_metrics, load_report, log_run,  # noqa: E402
                                          mlflow_available)

RESULTS_DIR = BASE_DIR / "eval" / "results"


def infer_params(report):
    resume, details = report["resume"], report["details"]
    params = dict(resume.get("parametres") or {})
    if not params:
        gold_total = resume.get("jeux", {}).get("gold", {}).get("total", 0)
        params = {
            "modele": resume.get("modele", "inconnu").replace("-sans-correction", ""),
            "auto_correction": any("corrections" in d for d in details),
            "perimetre": "complet" if gold_total == 50 else f"essai ({gold_total} questions gold)",
            "git_commit": "inconnu (rapport antérieur à MLflow)",
        }
    return params


def already_imported():
    import mlflow
    names = set()
    for exp_name in EXPERIMENTS.values():
        exp = mlflow.get_experiment_by_name(exp_name)
        if exp:
            runs = mlflow.search_runs([exp.experiment_id], output_format="list")
            names.update(r.data.tags.get("rapport", "") for r in runs)
    return names


def main():
    if not mlflow_available():
        print("✗ MLflow n'est pas installé : python -m pip install mlflow")
        sys.exit(2)
    import mlflow
    from src.tracking.mlflow_tracking import DEFAULT_TRACKING_URI
    import os
    mlflow.set_tracking_uri(os.getenv("MLFLOW_TRACKING_URI", DEFAULT_TRACKING_URI))

    done = already_imported()
    reports = sorted(p for p in RESULTS_DIR.glob("e2e_*.json") if "offline" not in p.name)
    for path in reports:
        if path.name in done:
            print(f"  déjà importé : {path.name}")
            continue
        report = load_report(path)
        params = infer_params(report)
        label = f"{params['modele']} | correction={params['auto_correction']} | {params['perimetre']}"
        log_run("e2e", label, params, e2e_metrics(report["resume"]), artifact=path,
                tags={"source": "import", "rapport": path.name, "date_evaluation": report["resume"].get("date", "")})


if __name__ == "__main__":
    main()
