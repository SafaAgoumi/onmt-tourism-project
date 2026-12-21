"""
Évaluation du RAG documentaire, en trois parties.

1. Recherche documentaire (sans LLM) — eval/questions_docs.jsonl, écrit avant toute mesure :
   les questions reformulent les fiches avec d'autres mots. Pour chaque méthode
   (bm25, embeddings, hybride) :
     - succès@1 / succès@3 : une fiche pertinente est-elle en tête / dans le top 3 ?
     - MRR : moyenne de 1/rang de la première fiche pertinente (1 = toujours première).
2. Liaison au schéma (sans LLM) — les 50 questions gold : retrouve-t-on, parmi les
   fiches « table », toutes les tables de faits du SQL de référence ? C'est ce qui
   dira si le RAG peut alléger le prompt du Text-to-SQL sans lui retirer une table utile.
3. Réponses (avec le LLM local, option --generation) : bonne fiche citée sur les
   questions D, « information non trouvée » sur les questions hors corpus H.

Usage :
  python eval/run_rag_eval.py                 # parties 1 et 2 (quelques secondes)
  python eval/run_rag_eval.py --generation    # + partie 3 (~10 min avec qwen2.5-coder:3b)
"""

import argparse
import json
import statistics
import sys
import time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from src.llm.provenance import explain_sql
from src.rag.corpus import build_corpus
from src.rag.retrievers import DEFAULT_EMBED_MODEL, EmbeddingUnavailableError, get_retriever

QUESTIONS = BASE_DIR / "eval" / "questions_docs.jsonl"
GOLD = BASE_DIR / "eval" / "questions_gold.jsonl"
RESULTS_DIR = BASE_DIR / "eval" / "results"


def load_jsonl(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def retrieval_scores(retriever, questions, k=5):
    rows, ranks = [], []
    for q in questions:
        ids = [h.chunk.id for h in retriever.search(q["question"], k)]
        rank = next((i for i, cid in enumerate(ids, 1) if cid in q["pertinents"]), None)
        ranks.append(rank)
        rows.append({"id": q["id"], "rang": rank, "top": ids[:3]})
    n = len(questions)
    return {
        "succes_at1_pct": 100.0 * sum(r == 1 for r in ranks) / n,
        "succes_at3_pct": 100.0 * sum(r is not None and r <= 3 for r in ranks) / n,
        "mrr": sum(1.0 / r for r in ranks if r) / n,
    }, rows


def schema_scores(retriever, gold, ks=(3, 5)):
    out, misses = {}, []
    for k in ks:
        ok = 0
        for g in gold:
            needed = {t["table"] for t in explain_sql(g["sql"]).tables if t["table"].startswith("fact_")}
            got = {h.chunk.meta.get("table") for h in retriever.search(g["question"], k, kinds=["table"])}
            if needed <= got:
                ok += 1
            elif k == max(ks):
                misses.append({"id": g["id"], "manque": sorted(needed - got)})
        out[f"tables_completes_at{k}_pct"] = 100.0 * ok / len(gold)
    return out, misses


def generation_scores(retriever, questions):
    from src.rag.assistant import DocAssistant

    assistant = DocAssistant(retriever)
    rows, latencies = [], []
    for q in questions:
        t0 = time.perf_counter()
        res = assistant.ask(q["question"])
        latencies.append(time.perf_counter() - t0)
        if q["pertinents"]:
            ok = res["status"] == "SUCCESS" and any(s["id"] in q["pertinents"] for s in res["sources"])
        else:
            ok = res["status"] != "SUCCESS"
        rows.append(
            {
                **q,
                "ok": ok,
                "status": res["status"],
                "reponse": res["answer"],
                "sources": [s["id"] for s in res["sources"]],
                "contexts": res["contexts"],
            }
        )
        print(f"  {'✓' if ok else '✗'} {q['id']} {res['status']:<17} {res['answer'][:90]}")
    d = [r for r in rows if r["pertinents"]]
    h = [r for r in rows if not r["pertinents"]]
    return {
        "reponses_sourcees_correctes_pct": 100.0 * sum(r["ok"] for r in d) / len(d),
        "hors_corpus_refuses_pct": 100.0 * sum(r["ok"] for r in h) / len(h) if h else 0.0,
        "latence_mediane_s": statistics.median(latencies),
    }, rows


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    parser.add_argument("--generation", action="store_true", help="évaluer aussi les réponses du LLM")
    parser.add_argument("--mode-generation", default="embeddings")
    args = parser.parse_args()

    chunks = build_corpus()
    questions = load_jsonl(QUESTIONS)
    doc_q = [q for q in questions if q["pertinents"]]
    gold = load_jsonl(GOLD)

    retrievers = {"bm25": get_retriever("bm25", chunks)}
    for mode in ("embeddings", "hybride"):
        try:
            t0 = time.perf_counter()
            retrievers[mode] = get_retriever(mode, chunks)
            print(f"ℹ {mode} prêt ({DEFAULT_EMBED_MODEL}, {time.perf_counter() - t0:.1f} s)")
        except EmbeddingUnavailableError as exc:
            print(f"ℹ {mode} ignoré : {exc}")
            break

    report = {"corpus": len(chunks), "modele_embeddings": DEFAULT_EMBED_MODEL, "methodes": {}}
    print("=" * 78)
    print(
        f"RECHERCHE — {len(doc_q)} questions documentaires, {len(chunks)} fiches ; liaison au schéma "
        f"sur {len(gold)} questions gold"
    )
    print("=" * 78)
    print(f"  {'méthode':<11} {'succès@1':>9} {'succès@3':>9} {'MRR':>6} {'tables@3':>9} {'tables@5':>9}")
    for name, r in retrievers.items():
        s, rows = retrieval_scores(r, doc_q)
        t, misses = schema_scores(r, gold)
        report["methodes"][name] = {**s, **t, "detail": rows, "schema_manques": misses}
        print(
            f"  {name:<11} {s['succes_at1_pct']:>8.0f}% {s['succes_at3_pct']:>8.0f}% {s['mrr']:>6.2f} "
            f"{t['tables_completes_at3_pct']:>8.0f}% {t['tables_completes_at5_pct']:>8.0f}%"
        )
    for name, m in report["methodes"].items():
        rates = [f"{row['id']} (rang {row['rang'] or '>5'})" for row in m["detail"] if row["rang"] != 1]
        print(f"\n  {name} — pas en tête : {', '.join(rates) or 'aucune'}")

    if args.generation:
        mode = args.mode_generation if args.mode_generation in retrievers else "bm25"
        print(f"\nRÉPONSES (LLM local, recherche {mode}) :")
        g, rows = generation_scores(retrievers[mode], questions)
        report["generation"] = {**g, "mode": mode, "detail": rows}
        print(
            f"\n  Réponses correctes et sourcées : {g['reponses_sourcees_correctes_pct']:.0f} % ; "
            f"hors corpus refusées : {g['hors_corpus_refuses_pct']:.0f} % ; "
            f"latence médiane {g['latence_mediane_s']:.1f} s"
        )

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    out = RESULTS_DIR / ("rag_eval_generation.json" if args.generation else "rag_eval.json")
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nRapport détaillé : {out.relative_to(BASE_DIR)}")

    try:
        from src.tracking.mlflow_tracking import git_info, log_run

        metrics = {
            f"{n}.{k}": v for n, m in report["methodes"].items() for k, v in m.items() if isinstance(v, (int, float))
        }
        if "generation" in report:
            metrics.update(
                {f"generation.{k}": v for k, v in report["generation"].items() if isinstance(v, (int, float))}
            )
        run_name = DEFAULT_EMBED_MODEL if "embeddings" in retrievers else "bm25_seul"
        log_run(
            "rag",
            f"{run_name}{'_generation' if args.generation else ''}",
            params={
                "corpus_fiches": len(chunks),
                "modele_embeddings": DEFAULT_EMBED_MODEL,
                "methodes": ",".join(retrievers),
                "generation": args.generation,
                **git_info(),
            },
            metrics=metrics,
            artifact=out,
        )
    except Exception as exc:  # noqa: BLE001 — le suivi MLflow ne doit jamais faire échouer l'évaluation
        print(f"ℹ Suivi MLflow ignoré : {exc}")


if __name__ == "__main__":
    main()
