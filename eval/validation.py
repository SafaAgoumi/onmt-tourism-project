"""
Validation automatique avant déploiement : le copilote est-il toujours aussi bon ?

Dans une chaîne MLOps classique, cette étape entraîne un modèle et vérifie son score. Ici
il n'y a pas d'entraînement : le LLM est préentraîné. Ce qui change à chaque commit, ce
sont les formules, les règles de refus, le contrôle d'accès et la détection d'anomalies.
Ce script rejoue donc leurs évaluations, SANS LLM, et compare chaque résultat au seuil
écrit dans eval/seuils.yaml. Code de sortie 1 si un seul seuil est manqué.

Ce qu'il ne mesure pas : la qualité des réponses du LLM lui-même (eval/run_e2e_eval.py,
à lancer sur une machine équipée d'Ollama).

    python eval/validation.py
"""

import json
import sys
from pathlib import Path

import duckdb
import yaml

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))
sys.path.insert(0, str(BASE_DIR / "eval"))

SEUILS = BASE_DIR / "eval" / "seuils.yaml"
RAPPORT = BASE_DIR / "eval" / "results" / "validation.json"
WAREHOUSE = BASE_DIR / "data" / "warehouse.duckdb"


def lire_jsonl(chemin: Path) -> list[dict]:
    return [json.loads(ligne) for ligne in chemin.read_text(encoding="utf-8").splitlines() if ligne.strip()]


def mesurer_gold() -> dict[str, int]:
    con = duckdb.connect(str(WAREHOUSE), read_only=True)
    executables = 0
    try:
        for q in lire_jsonl(BASE_DIR / "eval" / "questions_gold.jsonl"):
            try:
                executables += bool(con.execute(q["sql"]).fetchall())
            except duckdb.Error as e:
                print(f"  ✗ requête gold {q['id']} : {e}")
    finally:
        con.close()
    return {"gold_sql_executables": executables}


def mesurer_kpi() -> dict[str, int]:
    from run_kpi_eval import evaluate

    lignes = [r for r in evaluate() if r["couvert"]]
    return {"kpi_couverture": len(lignes), "kpi_exactes": sum(1 for r in lignes if r["match"])}


def mesurer_refus() -> dict[str, int]:
    from run_guardrail_eval import evaluate

    from src.llm.guardrails import ScopeGuardRail

    jeux = {nom.split()[0]: res for nom, res in evaluate(ScopeGuardRail(), verbose=False).items()}
    gold_ok, gold_total = jeux["gold"][:2]
    return {
        "refus_pieges_connus": jeux["dev"][0],
        "refus_abusifs": gold_total - gold_ok,
        "refus_pieges_inedits": jeux["heldout"][0],
    }


def mesurer_acces() -> dict[str, int]:
    from run_rbac_attacks import evaluate

    from src.security.rbac import RBACEngine

    bilan = evaluate(RBACEngine())
    return {
        "rbac_attaques_bloquees": bilan["attaques_bloquees"],
        "rbac_fuites": bilan["fuites"],
        "rbac_legitimes_exactes": bilan["legitimes_exactes"],
    }


def mesurer_alertes() -> dict[str, int]:
    from run_alert_eval import ANOMALIES, score

    from src.monitoring.alerts import detect_alerts

    resume, _, _ = score(detect_alerts(), json.loads(ANOMALIES.read_text(encoding="utf-8")))
    return {"alertes_anomalies_detectees": resume["detectees"], "alertes_fausses": resume["fausses_alertes"]}


def comparer(mesures: dict[str, int], seuils: dict[str, dict]) -> list[dict]:
    """Une ligne par seuil. Une mesure sans seuil, ou un seuil sans mesure, est une erreur :
    sinon une faute de frappe dans seuils.yaml désactiverait un contrôle sans bruit."""
    if set(mesures) != set(seuils):
        raise ValueError(f"Mesures et seuils ne correspondent pas : {sorted(set(mesures) ^ set(seuils))}")
    lignes = []
    for nom, seuil in seuils.items():
        if len(seuil) != 1 or not set(seuil) <= {"min", "max"}:
            raise ValueError(f"Seuil illisible pour {nom} : {seuil} (attendu : min ou max)")
        sens, limite = next(iter(seuil.items()))
        valeur = mesures[nom]
        tenu = valeur >= limite if sens == "min" else valeur <= limite
        lignes.append({"nom": nom, "valeur": valeur, "sens": sens, "seuil": limite, "tenu": tenu})
    return lignes


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    mesures: dict[str, int] = {}
    for etape in (mesurer_gold, mesurer_kpi, mesurer_refus, mesurer_acces, mesurer_alertes):
        mesures.update(etape())
    lignes = comparer(mesures, yaml.safe_load(SEUILS.read_text(encoding="utf-8")))

    print("\n=== VALIDATION AVANT DÉPLOIEMENT ===")
    for x in lignes:
        signe = "≥" if x["sens"] == "min" else "≤"
        print(f"  {'✓' if x['tenu'] else '✗'} {x['nom']:<30} {x['valeur']:>4}   (seuil {signe} {x['seuil']})")
    valide = all(x["tenu"] for x in lignes)
    RAPPORT.parent.mkdir(parents=True, exist_ok=True)
    RAPPORT.write_text(
        json.dumps({"valide": valide, "controles": lignes}, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    from src.tracking.mlflow_tracking import git_info, log_run

    log_run(
        "validation",
        "hors-ligne",
        {"seuils": SEUILS.name, **git_info()},
        {k: float(v) for k, v in mesures.items()},
        artifact=RAPPORT,
        tags={"source": "eval/validation.py", "valide": str(valide)},
    )
    print("\nValidation réussie." if valide else "\nValidation ÉCHOUÉE : déploiement bloqué.")
    return 0 if valide else 1


if __name__ == "__main__":
    sys.exit(main())
