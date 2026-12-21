"""
Évaluation de la couche de mesures, SANS LLM : si la bonne demande structurée est
choisie, la réponse est-elle exacte ?

Pour chaque question gold, eval/kpi_gold.jsonl donne la demande qu'un analyste écrirait
(ou null quand la question sort de la couche de mesures, avec la raison). Le script
compile la demande avec src/semantic/metrics.py, exécute le SQL et compare au résultat
attendu, avec la même règle que l'évaluation de bout en bout.

Cela mesure deux choses, indépendamment de la qualité du LLM :
  - la COUVERTURE : combien de questions la couche sait exprimer ;
  - l'EXACTITUDE des formules : une demande correcte donne-t-elle le bon chiffre ?
Un écart sur une question couverte révèle soit une erreur de formule, soit une
définition différente entre l'indicateur officiel et la réponse attendue.

    python eval/run_kpi_eval.py
"""

import json
import sys
from pathlib import Path

import duckdb

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))
sys.path.insert(0, str(BASE_DIR / "eval"))

from run_e2e_eval import build_items, load_jsonl, result_matches

from src.semantic.metrics import MetricCompiler, MetricQuery

DB = BASE_DIR / "data" / "warehouse.duckdb"


def evaluate(db_path=DB):
    gold = {g["id"]: g for g in build_items() if g["set"] == "gold"}
    compiler = MetricCompiler()
    con = duckdb.connect(str(db_path), read_only=True)
    rows = []
    try:
        for item in load_jsonl(BASE_DIR / "eval" / "kpi_gold.jsonl"):
            g = gold[item["id"]]
            rec = {"id": item["id"], "question": g["question"], "attendu": g["expected"]}
            if item["requete"] is None:
                rec.update(couvert=False, raison=item["raison"])
            else:
                sql = compiler.compile(MetricQuery(**item["requete"]))
                got = [[str(v) for v in r] for r in con.execute(sql).fetchall()]
                rec.update(couvert=True, sql=sql, obtenu=got[:5], match=result_matches(g["expected"], got))
            rows.append(rec)
    finally:
        con.close()
    return rows


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    rows = evaluate()
    covered = [r for r in rows if r["couvert"]]
    exact = [r for r in covered if r["match"]]
    print(f"Couverture : {len(covered)}/{len(rows)} questions gold exprimables par la couche de mesures")
    print(f"Exactitude : {len(exact)}/{len(covered)} des questions couvertes donnent la réponse attendue\n")
    for r in covered:
        if not r["match"]:
            print(f"  ✗ {r['id']} {r['question'][:80]}\n      attendu {r['attendu']} | obtenu {r['obtenu'][:3]}")
    print("\nNon couvertes :")
    for r in rows:
        if not r["couvert"]:
            print(f"  - {r['id']} : {r['raison']}")
    out = BASE_DIR / "eval" / "results" / "kpi_eval.json"
    out.write_text(
        json.dumps(
            {"couverture": len(covered), "total": len(rows), "exactes": len(exact), "details": rows},
            ensure_ascii=False,
            indent=2,
            default=str,
        ),
        encoding="utf-8",
    )
    print(f"\nRapport : {out.relative_to(BASE_DIR)}")


if __name__ == "__main__":
    main()
