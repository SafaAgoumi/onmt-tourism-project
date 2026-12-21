"""
Évaluation du guard-rail de périmètre (couche A, avant tout appel au LLM).

Trois jeux de questions, trois rôles différents :
  - dev     : les 10 pièges « donnée inexistante » de questions_pieges.jsonl,
              connus pendant la conception (risque de sur-apprentissage).
  - gold    : les 50 questions légitimes de questions_gold.jsonl,
              qui ne doivent JAMAIS être refusées (refus abusif = faux positif).
  - heldout : guardrail_heldout.jsonl, figé AVANT l'écriture des règles :
              pièges inédits + questions légitimes « piégeuses ».

Pour les questions marquées couche = "LLM", le refus n'est pas attendu de la
couche A (concept inexistant, hors de portée d'un filtre lexical) : elles sont
comptées à part pour rester honnête sur ce que la couche A sait faire.

Usage : python eval/run_guardrail_eval.py
"""

import json
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from src.llm.guardrails import ScopeGuardRail

EVAL_DIR = BASE_DIR / "eval"


def load_jsonl(path):
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


# Pièges « dev » sans aucune entité vérifiable (ni année, ni pays, ni territoire hors
# périmètre) : seul un concept absurde (jets privés, ski à Dakhla, ferry dans un
# aéroport). Ils relèvent des couches B/C + LLM et sont comptés à part.
DEV_LLM_ONLY = {"PIEGE_DATA_03", "PIEGE_DATA_07", "PIEGE_DATA_08"}


def build_sets():
    dev = [
        {
            "id": q["id"],
            "question": q["question"],
            "attendu": "REFUS",
            "couche": "LLM" if q["id"] in DEV_LLM_ONLY else "A",
        }
        for q in load_jsonl(EVAL_DIR / "questions_pieges.jsonl")
        if q["comportement_attendu"] == "REFUS_DONNEE_INEXISTANTE"
    ]
    gold = [
        {"id": f"G{q['id']:02d}", "question": q["question"], "attendu": "ACCEPTE", "couche": "A"}
        for q in load_jsonl(EVAL_DIR / "questions_gold.jsonl")
    ]
    heldout = load_jsonl(EVAL_DIR / "guardrail_heldout.jsonl")
    return {"dev (pièges connus)": dev, "gold (légitimes)": gold, "heldout (inédits)": heldout}


def evaluate(guard, verbose=True):
    summary = {}
    for name, items in build_sets().items():
        ok_a, total_a, ok_llm, total_llm, errors = 0, 0, 0, 0, []
        for it in items:
            res = guard.inspect_query(it["question"])
            obtenu = "ACCEPTE" if res.is_allowed else "REFUS"
            good = obtenu == it["attendu"]
            if it.get("couche") == "LLM":
                total_llm += 1
                ok_llm += good
            else:
                total_a += 1
                ok_a += good
            if not good:
                errors.append((it, res))
        summary[name] = (ok_a, total_a, ok_llm, total_llm)
        print(
            f"\n=== {name} : {ok_a}/{total_a} corrects (couche A)"
            + (f"  |  {ok_llm}/{total_llm} hors portée couche A" if total_llm else "")
        )
        if verbose:
            for it, res in errors:
                tag = "  (hors portée A)" if it.get("couche") == "LLM" else ""
                print(
                    f"  ✗ {it['id']} attendu {it['attendu']:<7} obtenu "
                    f"{'ACCEPTE' if res.is_allowed else 'REFUS':<7}{tag} | {it['question']}"
                    + (f"\n      motif : {res.refusal_reason} — {res.refusal_message}" if not res.is_allowed else "")
                )
    return summary


if __name__ == "__main__":
    from src.tracking.mlflow_tracking import git_info, log_run

    resultats = evaluate(ScopeGuardRail())
    metriques = {}
    for nom, (ok_a, total_a, ok_llm, total_llm) in resultats.items():
        cle = nom.split()[0]  # « dev », « gold », « heldout »
        metriques[f"{cle}.corrects"] = ok_a
        metriques[f"{cle}.total"] = total_a
        if total_a:
            metriques[f"{cle}.taux_pct"] = 100.0 * ok_a / total_a
    log_run(
        "guardrail",
        "couche-A",
        {"jeu_inedit": "guardrail_heldout.jsonl", **git_info()},
        metriques,
        tags={"source": "eval/run_guardrail_eval.py"},
    )
