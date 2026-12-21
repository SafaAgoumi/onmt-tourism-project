"""
Évaluation RAGAS de l'assistant documentaire, avec un juge LLM local.

Ce que mesure RAGAS (sur chaque réponse donnée, hors « information non trouvée ») :
  - fidélité (faithfulness) : le juge découpe la réponse en affirmations, puis vérifie
    chacune contre les extraits fournis. Score = affirmations soutenues / affirmations.
    1,0 = rien d'inventé.
  - pertinence (answer relevancy) : le juge imagine la question à laquelle la réponse
    répond, puis on compare (embeddings) cette question à la vraie. Une réponse à côté
    ou évasive obtient un score bas.

Pourquoi valider le juge : un petit modèle local peut se tromper en jugeant. On compare
donc ses verdicts à des étiquettes posées à la main, AVANT de lancer RAGAS
(eval/ragas_etiquettes.jsonl, cas nets uniquement). Tant que l'accord n'est pas bon,
les scores RAGAS sont des indications, pas des preuves.

Choix du juge : idéalement un modèle d'une autre famille que celui qui répond (un modèle
qui se juge lui-même tend à être indulgent). Mais llama3.2:3b, essayé le 29/11, ne suit
pas les longues consignes de RAGAS : 23/23 échecs en fidélité (il recopie la consigne au
lieu de répondre en JSON). Le juge par défaut est donc qwen2.5-coder:3b, et son
indulgence éventuelle est mesurée par l'accord avec les étiquettes manuelles.

Usage :
  python eval/run_ragas_eval.py                 # réponses de eval/results/rag_eval_generation.json
  python eval/run_ragas_eval.py --limit 3       # essai rapide
  RAGAS_JUDGE_MODEL=llama3.2:3b python eval/run_ragas_eval.py   # autre juge
"""

import argparse
import json
import math
import os
import sys
import time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

GENERATION = BASE_DIR / "eval" / "results" / "rag_eval_generation.json"
LABELS = BASE_DIR / "eval" / "ragas_etiquettes.jsonl"
RESULTS_DIR = BASE_DIR / "eval" / "results"
JUDGE_MODEL = os.getenv("RAGAS_JUDGE_MODEL", "qwen2.5-coder:3b")
EMBED_MODEL = os.getenv("EMBED_MODEL", "embeddinggemma")
OLLAMA_BASE_URL = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")
SEUIL = 0.5  # score ≥ 0,5 = « fidèle » / « pertinente » pour la comparaison aux étiquettes


def load_samples(path=GENERATION):
    report = json.loads(Path(path).read_text(encoding="utf-8"))
    rows = report["generation"]["detail"]
    answered = [r for r in rows if r["status"] == "SUCCESS" and r["contexts"]]
    abstentions = [r for r in rows if r["status"] != "SUCCESS"]
    return answered, abstentions


def ragas_scores(samples, judge_model=JUDGE_MODEL, embed_model=EMBED_MODEL):
    """Appelle RAGAS. Seule fonction qui dépend de l'API de RAGAS (elle change souvent)."""
    from langchain_ollama import ChatOllama, OllamaEmbeddings
    from ragas import EvaluationDataset, evaluate
    from ragas.embeddings import LangchainEmbeddingsWrapper
    from ragas.llms import LangchainLLMWrapper
    from ragas.metrics import Faithfulness, ResponseRelevancy
    from ragas.run_config import RunConfig

    llm = LangchainLLMWrapper(
        ChatOllama(model=judge_model, base_url=OLLAMA_BASE_URL, temperature=0, num_ctx=8192, format="json")
    )
    emb = LangchainEmbeddingsWrapper(OllamaEmbeddings(model=embed_model, base_url=OLLAMA_BASE_URL))
    dataset = EvaluationDataset.from_list(
        [{"user_input": s["question"], "response": s["reponse"], "retrieved_contexts": s["contexts"]} for s in samples]
    )
    metrics = [Faithfulness(llm=llm), ResponseRelevancy(llm=llm, embeddings=emb, strictness=1)]
    result = evaluate(
        dataset,
        metrics=metrics,
        run_config=RunConfig(timeout=900, max_workers=1, max_retries=2),
        show_progress=True,
        raise_exceptions=False,
    )
    df = result.to_pandas()
    out = []
    for s, (_, row) in zip(samples, df.iterrows()):
        out.append(
            {"id": s["id"], "fidelite": _num(row.get("faithfulness")), "pertinence": _num(row.get("answer_relevancy"))}
        )
    return out


def _num(x):
    try:
        x = float(x)
        return None if math.isnan(x) else round(x, 3)
    except (TypeError, ValueError):
        return None


def mean(values):
    values = [v for v in values if v is not None]
    return sum(values) / len(values) if values else None


def agreement(scores, labels, metric, label_key):
    """Accord entre le juge (score ≥ SEUIL) et l'étiquette manuelle, sur les cas étiquetés et notés."""
    pairs = [
        (s[metric] >= SEUIL, labels[s["id"]][label_key], s["id"])
        for s in scores
        if s["id"] in labels and s[metric] is not None
    ]
    if not pairs:
        return {"cas": 0}
    ok = sum(j == h for j, h, _ in pairs)
    return {
        "cas": len(pairs),
        "accord_pct": 100.0 * ok / len(pairs),
        # fautes réellement présentes que le juge a vues (le cas qui compte : ne pas laisser passer)
        "fautes_detectees": sum(1 for j, h, _ in pairs if not h and not j),
        "fautes_totales": sum(1 for _, h, _ in pairs if not h),
        "desaccords": [i for j, h, i in pairs if j != h],
    }


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--essai", action="store_true", help="essai du harnais : pas d'enregistrement MLflow")
    parser.add_argument("--rapport", default=str(GENERATION), help="rapport de génération à juger")
    args = parser.parse_args()

    answered, abstentions = load_samples(args.rapport)
    if args.limit:
        answered = answered[: args.limit]
    labels = {r["id"]: r for r in map(json.loads, LABELS.read_text(encoding="utf-8").splitlines()) if r}

    print(
        f"Juge : {JUDGE_MODEL} ; embeddings : {EMBED_MODEL} ; {len(answered)} réponses à juger "
        f"({len(abstentions)} abstentions « non trouvé » non jugées)"
    )
    t0 = time.perf_counter()
    # Essai préalable sur une réponse : un juge trop faible pour suivre les consignes de RAGAS
    # (il recopie la consigne au lieu de renvoyer du JSON) échoue dès la première. On s'arrête
    # alors en quelques minutes plutôt qu'au bout d'une heure de scores vides.
    probe = ragas_scores(answered[:1])
    if probe[0]["fidelite"] is None or probe[0]["pertinence"] is None:
        print(
            f"\n✗ Le juge {JUDGE_MODEL} ne produit pas de verdict exploitable sur la première réponse "
            f"({probe[0]}). Évaluation arrêtée : essayez un autre juge (RAGAS_JUDGE_MODEL)."
        )
        sys.exit(2)
    scores = probe + (ragas_scores(answered[1:]) if len(answered) > 1 else [])
    duree = time.perf_counter() - t0

    print("\n" + "=" * 78)
    print(f"  {'id':<5} {'fidélité':>9} {'pertinence':>11}   étiquette (fidèle / pertinente)")
    for s in scores:
        lab = labels.get(s["id"])
        etiquette = f"{'oui' if lab['fidele'] else 'NON'} / {'oui' if lab['pertinente'] else 'NON'}" if lab else "—"
        fmt = lambda v: "échec" if v is None else f"{v:.2f}"
        print(f"  {s['id']:<5} {fmt(s['fidelite']):>9} {fmt(s['pertinence']):>11}   {etiquette}")

    summary = {
        "reponses_jugees": len(scores),
        "fidelite_moyenne": mean(s["fidelite"] for s in scores),
        "pertinence_moyenne": mean(s["pertinence"] for s in scores),
        "echecs_du_juge": sum(1 for s in scores if s["fidelite"] is None or s["pertinence"] is None),
        "duree_min": duree / 60,
    }
    acc_f = agreement(scores, labels, "fidelite", "fidele")
    acc_p = agreement(scores, labels, "pertinence", "pertinente")
    print("=" * 78)
    for k, v in summary.items():
        print(f"  {k:<22}: {v:.2f}" if isinstance(v, float) else f"  {k:<22}: {v}")
    for name, acc in (("fidélité", acc_f), ("pertinence", acc_p)):
        if acc["cas"]:
            print(
                f"  Accord juge / humain ({name}) : {acc['accord_pct']:.0f} % sur {acc['cas']} cas ; "
                f"fautes vues {acc['fautes_detectees']}/{acc['fautes_totales']} ; désaccords {acc['desaccords']}"
            )

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    out = RESULTS_DIR / ("ragas_essai.json" if args.essai else "ragas_eval.json")
    out.write_text(
        json.dumps(
            {
                "juge": JUDGE_MODEL,
                "resume": summary,
                "accord_fidelite": acc_f,
                "accord_pertinence": acc_p,
                "scores": scores,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"\nRapport détaillé : {out.relative_to(BASE_DIR)}")
    if args.essai:
        return

    try:
        from src.tracking.mlflow_tracking import git_info, log_run

        metrics = {k: float(v) for k, v in summary.items() if isinstance(v, (int, float))}
        for name, acc in (("fidelite", acc_f), ("pertinence", acc_p)):
            if acc["cas"]:
                metrics[f"accord_humain_{name}_pct"] = acc["accord_pct"]
        log_run(
            "rag",
            f"ragas_juge_{JUDGE_MODEL}",
            params={
                "juge": JUDGE_MODEL,
                "embeddings": EMBED_MODEL,
                "seuil": SEUIL,
                "reponses": len(scores),
                **git_info(),
            },
            metrics=metrics,
            artifact=out,
            tags={"type": "ragas"},
        )
    except Exception as exc:  # noqa: BLE001 — le suivi MLflow ne doit jamais faire échouer l'évaluation
        print(f"ℹ Suivi MLflow ignoré : {exc}")


if __name__ == "__main__":
    main()
