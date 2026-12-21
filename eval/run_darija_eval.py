"""
Évaluation des questions en darija (eval/questions_darija.jsonl) avec le LLM local.

Chaque question darija est reliée à une question gold (même réponse attendue) ou est
un piège (marché ou année absents : refus attendu). Trois façons de la traiter :

    brut     la darija telle quelle au copilote (avant src/semantic/darija.py)
    llm      traduite en français par le modèle local, puis au copilote
    lexique  le comportement actuel : lexique darija -> français (src/semantic/darija.py)

    python eval/run_darija_eval.py --mode lexique
    python eval/run_darija_eval.py --mode brut --mode llm --mode lexique     # comparaison

Résultats : eval/results/darija_<mode>_<date>.json
"""

import argparse
import json
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from eval.run_e2e_eval import load_jsonl, result_matches
from src.audit.audit_logger import AuditLogger
from src.llm.client import get_llm_client
from src.llm.text2sql import Text2SQLPipeline
from src.rag.schema_linking import SchemaSelector
from src.security.rbac import UserContext

PROMPT_TRADUCTION = (
    "Traduis en français cette question écrite en darija marocaine (arabe dialectal du "
    "Maroc, en lettres arabes ou latines). Réponds uniquement par la question traduite.\n\n"
    "Question : {q}\nTraduction :"
)


def run(mode: str, llm, items, gold) -> dict:
    tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    pipe = Text2SQLPipeline(
        llm_client=llm,
        audit_logger=AuditLogger(Path(tmp.name) / "audit.db"),
        schema_selector=SchemaSelector(mode="complet"),
    )
    if mode != "lexique":
        # Contourner le lexique pour mesurer l'existant : la question part telle quelle.
        import src.llm.text2sql as t2s
        from src.semantic.darija import Traduction

        t2s.traduire_darija = lambda q: Traduction(q, "francais", q)
    user = UserContext("eval_darija", "Direction")
    details = []
    for n, it in enumerate(items, 1):
        t0 = time.perf_counter()
        q = it["question"]
        if mode == "llm":
            q = (llm.generate(PROMPT_TRADUCTION.format(q=q)).strip().splitlines() or [""])[0]
        res = pipe.ask(q, user)
        if "gold" in it:
            ok = (
                res["status"] == "SUCCESS"
                and result_matches(gold[it["gold"]]["expected_answer"], res.get("data") or []) is not None
            )
        else:
            ok = res["status"] == "REFUS"
        rec = {
            "id": it["id"],
            "ecriture": it["ecriture"],
            "question": it["question"],
            "envoye": q if mode == "llm" else (res.get("traduction") or {}).get("question_comprise", q),
            "status": res["status"],
            "couche": res.get("refusal_layer"),
            "ok": ok,
            "kpi": bool(res.get("indicateur")),
            "secondes": round(time.perf_counter() - t0, 1),
            "lignes": [list(map(str, r)) for r in (res.get("data") or [])[:3]],
        }
        details.append(rec)
        print(
            f"[{n:>2}/{len(items)}] {'✓' if ok else '✗'} {it['id']:<4} {res['status']:<13} "
            f"{rec['secondes']:5.1f}s  {rec['envoye'][:70]}",
            flush=True,
        )
    tmp.cleanup()

    def score(sel):
        return f"{sum(r['ok'] for r in sel)}/{len(sel)}"

    resume = {
        "mode": mode,
        "modele": getattr(llm, "model", "?"),
        "gold": score([r for r in details if not r["id"].startswith("DP")]),
        "pieges": score([r for r in details if r["id"].startswith("DP")]),
        "lettres_latines": score([r for r in details if r["ecriture"] == "latine"]),
        "lettres_arabes": score([r for r in details if r["ecriture"] == "arabe"]),
        "total": score(details),
        "secondes_mediane": sorted(r["secondes"] for r in details)[len(details) // 2],
    }
    print(json.dumps(resume, ensure_ascii=False))
    return {"resume": resume, "details": details}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--mode", action="append", choices=["brut", "llm", "lexique"])
    args = ap.parse_args(argv)
    gold = {q["id"]: q for q in load_jsonl(ROOT / "eval" / "questions_gold.jsonl")}
    items = load_jsonl(ROOT / "eval" / "questions_darija.jsonl")
    llm = get_llm_client()
    out_dir = ROOT / "eval" / "results"
    out_dir.mkdir(exist_ok=True)
    for mode in args.mode or ["lexique"]:
        res = run(mode, llm, items, gold)
        path = out_dir / f"darija_{mode}_{datetime.now():%Y%m%d_%H%M}.json"
        path.write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"-> {path.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
