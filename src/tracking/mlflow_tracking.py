"""
Suivi des évaluations avec MLflow (local, sans serveur).

Chaque évaluation devient un « run » MLflow :
  - paramètres : ce qui définit la configuration testée (modèle, auto-correction,
    version du prompt, commit git...) ;
  - métriques  : les chiffres obtenus (exactitude, taux de refus, latence...) ;
  - artefacts  : le rapport JSON complet, pour pouvoir relire chaque question.

On peut ensuite comparer les runs dans l'interface : `mlflow ui` puis
http://localhost:5000.

MLflow est facultatif : s'il n'est pas installé, `log_run` ne fait rien et le
signale. Une évaluation ne doit jamais échouer à cause du suivi.

Les données restent locales (dossier mlruns/), conformément à l'exigence de
souveraineté du CPS.
"""

import hashlib
import json
import os
import subprocess
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent.parent.parent
# MLflow 3 stocke le suivi dans une base (SQLite : un seul fichier local) et les pièces
# jointes (rapports JSON) dans un dossier. Les deux restent dans mlruns/.
MLRUNS_DIR = BASE_DIR / "mlruns"
DEFAULT_TRACKING_URI = f"sqlite:///{(MLRUNS_DIR / 'mlflow.db').as_posix()}"
DEFAULT_ARTIFACTS_DIR = MLRUNS_DIR / "artifacts"

EXPERIMENTS = {
    "e2e": "text2sql_bout_en_bout",
    "guardrail": "guardrail_couche_A",
    "rbac": "rbac_attaques",
    "alertes": "alertes_proactives",
    "rag": "rag_documentaire",
    "validation": "validation_avant_deploiement",
}


def mlflow_available() -> bool:
    try:
        import mlflow  # noqa: F401
        return True
    except ImportError:
        return False


def git_info() -> dict[str, str]:
    """Commit courant et présence de modifications non commitées (traçabilité du code testé)."""
    def run(*args):
        try:
            return subprocess.run(["git", *args], cwd=BASE_DIR, capture_output=True,
                                  text=True, timeout=10, check=False).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return ""
    commit = run("rev-parse", "--short", "HEAD") or "inconnu"
    dirty = bool(run("status", "--porcelain", "--", "src", "eval", "config"))
    return {"git_commit": commit, "git_modifs_non_commitees": str(dirty)}


def prompt_version() -> str:
    """Empreinte des règles et exemples du prompt Text-to-SQL : change dès qu'on les modifie."""
    from src.llm.prompts import FEW_SHOT_EXAMPLES, SYSTEM_PROMPT_TEXT2SQL
    return hashlib.sha256((SYSTEM_PROMPT_TEXT2SQL + FEW_SHOT_EXAMPLES).encode("utf-8")).hexdigest()[:10]


def flatten_metrics(summary: dict[str, Any], prefix: str = "") -> dict[str, float]:
    """{'jeux': {'gold': {'exacts': 26}}} -> {'jeux.gold.exacts': 26.0} (MLflow veut des nombres à plat)."""
    out: dict[str, float] = {}
    for key, value in summary.items():
        name = f"{prefix}{key}"
        if isinstance(value, dict):
            out.update(flatten_metrics(value, f"{name}."))
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            out[name] = float(value)
    return out


def _safe_metric_name(name: str) -> str:
    # MLflow accepte lettres, chiffres, _ - . / et espace : on remplace le reste
    return "".join(c if c.isalnum() or c in "_-./ " else "_" for c in name)


def tracking_uri() -> str:
    uri = os.getenv("MLFLOW_TRACKING_URI", DEFAULT_TRACKING_URI)
    if uri.startswith("sqlite:///"):                       # créer le dossier de la base si besoin
        Path(uri[len("sqlite:///"):]).parent.mkdir(parents=True, exist_ok=True)
    return uri


def setup_experiment(kind: str):
    """Pointe MLflow vers la base locale et crée l'expérience (pièces jointes dans mlruns/artifacts)."""
    import mlflow
    uri = tracking_uri()
    mlflow.set_tracking_uri(uri)
    name = EXPERIMENTS.get(kind, kind)
    if mlflow.get_experiment_by_name(name) is None:
        artifacts = Path(os.getenv("MLFLOW_ARTIFACTS_DIR", DEFAULT_ARTIFACTS_DIR))
        artifacts.mkdir(parents=True, exist_ok=True)
        mlflow.create_experiment(name, artifact_location=artifacts.resolve().as_uri())
    return mlflow.set_experiment(name)


def log_run(kind: str, run_name: str, params: dict[str, Any], metrics: dict[str, float],
            artifact: Path | None = None, tags: dict[str, str] | None = None) -> str | None:
    """Enregistre un run. Renvoie son identifiant, ou None si MLflow est absent."""
    if not mlflow_available():
        print("ℹ MLflow non installé : run non enregistré (python -m pip install mlflow).")
        return None
    import mlflow

    setup_experiment(kind)
    with mlflow.start_run(run_name=run_name) as run:
        mlflow.log_params({k: str(v) for k, v in params.items()})
        mlflow.log_metrics({_safe_metric_name(k): v for k, v in metrics.items()})
        mlflow.set_tags(tags or {})
        if artifact and Path(artifact).exists():
            mlflow.log_artifact(str(artifact))
        print(f"✓ Run MLflow enregistré : {EXPERIMENTS.get(kind, kind)} / {run_name}")
        return run.info.run_id


def e2e_metrics(summary: dict[str, Any]) -> dict[str, float]:
    """Métriques lisibles d'une évaluation de bout en bout (taux en %), en plus des comptes bruts."""
    metrics = flatten_metrics(summary.get("jeux", {}), "jeux.")
    metrics.update(flatten_metrics(summary.get("latence_s", {}), "latence_s."))
    jeux = summary.get("jeux", {})

    def rate(num, den):
        return 100.0 * num / den if den else None

    derived = {
        "exactitude_gold_pct": rate(jeux.get("gold", {}).get("exacts", 0), jeux.get("gold", {}).get("total", 0)),
        "refus_pieges_dev_pct": rate(jeux.get("pieges_dev", {}).get("refus", 0),
                                     jeux.get("pieges_dev", {}).get("total", 0)),
        "refus_pieges_inedits_pct": rate(jeux.get("heldout_pieges", {}).get("refus", 0),
                                         jeux.get("heldout_pieges", {}).get("total", 0)),
        "sources_conformes_pct": rate(jeux.get("gold", {}).get("sources_conformes", 0),
                                      jeux.get("gold", {}).get("reponses_chiffrees", 0)),
        "sources_citees_pct": rate(jeux.get("gold", {}).get("sources_citees", 0),
                                   jeux.get("gold", {}).get("reponses_chiffrees", 0)),
        "refus_abusifs_pct": rate(jeux.get("heldout_legitimes_acceptes", {}).get("refus_abusifs", 0),
                                  jeux.get("heldout_legitimes_acceptes", {}).get("total", 0)),
    }
    metrics.update({k: v for k, v in derived.items() if v is not None})
    return metrics


def load_report(path: Path) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))
