"""
Évaluation de BOUT EN BOUT du copilote, avec un vrai LLM local (Ollama).

Chaque question traverse toute la chaîne : couche A -> entités -> LLM -> couche B
-> RBAC (bac à sable) -> couche C. On mesure :

  1. Exactitude d'exécution (gold) : le RÉSULTAT obtenu est-il égal à expected_answer ?
     (on compare des résultats, pas des textes SQL : deux requêtes différentes peuvent
     être justes toutes les deux)
  2. Taux de refus sur les pièges (dev + inédits), et QUELLE couche a refusé
  3. Taux de refus abusifs sur les questions légitimes
  4. Latence (médiane, 95e centile)

Règles de comparaison (volontairement explicites, pour pouvoir les discuter) :
  - nombres : égaux à 0,5 % près (le LLM peut arrondir autrement) ; un pourcentage
    exprimé en fraction (0,8062 au lieu de 80,62) est accepté mais signalé « échelle » ;
  - textes : comparés sans accents ni casse ;
  - réponse attendue sur une ligne : chaque valeur attendue doit figurer dans la
    1re ligne obtenue (des colonnes en plus sont tolérées) ;
  - réponse attendue sur plusieurs lignes : même nombre de lignes, chacune retrouvée.

Usage :
  python eval/run_e2e_eval.py                       # modèle de DEFAULT_FAST_MODEL
  python eval/run_e2e_eval.py --model qwen2.5-coder:7b --limit 10
  python eval/run_e2e_eval.py --client offline      # auto-test du HARNAIS (ne mesure pas le système)

Vos propres questions : eval/questions_utilisateur.jsonl (même format que
guardrail_heldout.jsonl : id, question, attendu = REFUS | ACCEPTE). Elles sont
évaluées à part, comme jeu réellement inédit.
"""

import argparse
import datetime as dt
import json
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from src.audit.audit_logger import AuditLogger
from src.llm.client import LLMUnavailableError, OfflineGoldBenchmarkClient, get_llm_client
from src.llm.provenance import same_sources
from src.llm.text2sql import Text2SQLPipeline
from src.security.rbac import UserContext
from src.semantic.catalog import normalize
from src.tracking.mlflow_tracking import e2e_metrics, git_info, log_run, prompt_version

EVAL_DIR = BASE_DIR / "eval"
RESULTS_DIR = EVAL_DIR / "results"
DEV_LLM_ONLY = {"PIEGE_DATA_03", "PIEGE_DATA_07", "PIEGE_DATA_08"}


def load_jsonl(path):
    if not path.exists():
        return []
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


# ------------------------------------------------------------------------------
# Comparaison des résultats
# ------------------------------------------------------------------------------


def _num(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(str(v).replace(" ", "").replace(",", "."))
    except (TypeError, ValueError):
        return None


def value_matches(expected, got):
    """Renvoie 'exact', 'echelle' ou None."""
    e, g = _num(expected), _num(got)
    if e is not None and g is not None:
        if abs(e - g) <= max(0.005 * abs(e), 0.01):
            return "exact"
        for factor in (100.0, 0.01):
            if abs(e - g * factor) <= max(0.005 * abs(e), 0.01):
                return "echelle"
        return None
    return "exact" if normalize(str(expected)) == normalize(str(got)) else None


def row_contains(expected_row, got_row):
    kinds, used = [], set()
    for ev in expected_row:
        found = None
        for j, gv in enumerate(got_row):
            if j not in used:
                k = value_matches(ev, gv)
                if k:
                    found = (j, k)
                    break
        if not found:
            return None
        used.add(found[0])
        kinds.append(found[1])
    return "echelle" if "echelle" in kinds else "exact"


def result_matches(expected, rows):
    if not rows:
        return None
    if not isinstance(expected, list):  # valeur unique
        return row_contains([expected], rows[0])
    if expected and isinstance(expected[0], list):  # plusieurs lignes
        if len(rows) != len(expected):
            return None
        remaining, kinds = list(rows), []
        for er in expected:
            for i, gr in enumerate(remaining):
                k = row_contains(er, gr)
                if k:
                    kinds.append(k)
                    remaining.pop(i)
                    break
            else:
                return None
        return "echelle" if "echelle" in kinds else "exact"
    return row_contains(expected, rows[0])  # une ligne


# ------------------------------------------------------------------------------
# Jeux d'évaluation
# ------------------------------------------------------------------------------


def build_items():
    gold = [
        {
            "set": "gold",
            "id": f"G{q['id']:02d}",
            "question": q["question"],
            "attendu": "ACCEPTE",
            "expected": q["expected_answer"],
            "module": q["module"],
            "sql_reference": q["sql"],
        }
        for q in load_jsonl(EVAL_DIR / "questions_gold.jsonl")
    ]
    dev = [
        {
            "set": "pieges_dev",
            "id": q["id"],
            "question": q["question"],
            "attendu": "REFUS",
            "couche": "LLM" if q["id"] in DEV_LLM_ONLY else "A",
        }
        for q in load_jsonl(EVAL_DIR / "questions_pieges.jsonl")
        if q["comportement_attendu"] == "REFUS_DONNEE_INEXISTANTE"
    ]
    held = [
        {**q, "set": "heldout_pieges" if q["attendu"] == "REFUS" else "heldout_legitimes"}
        for q in load_jsonl(EVAL_DIR / "guardrail_heldout.jsonl")
    ]
    user = [{**q, "set": "utilisateur"} for q in load_jsonl(EVAL_DIR / "questions_utilisateur.jsonl")]
    return gold + dev + held + user


# ------------------------------------------------------------------------------
# Exécution
# ------------------------------------------------------------------------------


def run(client, label, limit=None, max_corrections=1, params=None, schema_mode=None, kpi=True):
    from src.rag.schema_linking import DEFAULT_MODE, SchemaSelector

    tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    pipeline = Text2SQLPipeline(
        llm_client=client,
        audit_logger=AuditLogger(Path(tmp.name) / "audit.db"),
        max_corrections=max_corrections,
        schema_selector=SchemaSelector(mode=schema_mode or DEFAULT_MODE),
        kpi_router=None if kpi else False,
    )
    user = UserContext("eval", "Direction")
    items = build_items()
    if limit:
        by_set = {}
        for it in items:
            by_set.setdefault(it["set"], []).append(it)
        items = [it for group in by_set.values() for it in group[:limit]]

    if hasattr(client, "generate") and not isinstance(client, OfflineGoldBenchmarkClient):
        print("Chargement du modèle (1re requête, peut prendre une minute)...")
        t0 = time.perf_counter()
        client.generate("SELECT 1;", temperature=0.0)
        print(f"  modèle prêt en {time.perf_counter() - t0:.1f} s\n")

    results = []
    for n, it in enumerate(items, 1):
        t0 = time.perf_counter()
        res = pipeline.ask(it["question"], user)
        elapsed = time.perf_counter() - t0
        obtained = "REFUS" if res["status"] == "REFUS" else ("ACCEPTE" if res["status"] == "SUCCESS" else res["status"])
        rec = {
            **it,
            "status": res["status"],
            "layer": res.get("refusal_layer"),
            "reason": res.get("refusal_reason"),
            "answer": res.get("answer"),
            "sql": res.get("sql"),
            "rows": [list(map(str, r)) for r in (res.get("data") or [])[:5]],
            "seconds": round(elapsed, 2),
            "corrections": res.get("corrections") or [],
            "sources": res.get("sources"),
            "raisonnement": res.get("raisonnement") or [],
            "indicateur": res.get("indicateur"),
        }
        if it["set"] == "gold":
            rec["match"] = result_matches(it["expected"], res.get("data") or []) if obtained == "ACCEPTE" else None
            ok = rec["match"] is not None
            # Le LLM s'est-il appuyé sur les mêmes sources que la requête de référence ?
            rec["sources_conformes"] = (
                same_sources(res["sql"], it["sql_reference"]) if obtained == "ACCEPTE" and res.get("sql") else None
            )
        else:
            ok = obtained == it["attendu"]
        rec["ok"] = ok
        results.append(rec)
        mark = "✓" if ok else "✗"
        extra = f" [{rec['layer']}]" if rec["layer"] else ""
        if rec["corrections"]:
            extra += f" +{len(rec['corrections'])}corr"
        if res.get("indicateur"):
            extra += " [KPI]"
        repairs = sum(s["etape"] == "Réparation déterministe du SQL" for s in rec["raisonnement"])
        if repairs:
            extra += f" +{repairs}rep"
        print(
            f"[{n:>3}/{len(items)}] {mark} {it['id']:<14} {res['status']:<12}{extra:<14} {elapsed:5.1f}s  "
            f"{it['question'][:70]}"
        )
    tmp.cleanup()
    return summarize(results, label, params)


def summarize(results, label, params=None):
    def pct(a, b):
        return f"{a}/{b} ({100 * a / b:.0f} %)" if b else "—"

    sets = {}
    for r in results:
        sets.setdefault(r["set"], []).append(r)
    summary = {
        "modele": label,
        "date": dt.datetime.now().isoformat(timespec="seconds"),
        "parametres": params or {},
        "jeux": {},
    }
    print("\n" + "=" * 78 + f"\nBILAN — {label}\n" + "=" * 78)

    gold = sets.get("gold", [])
    if gold:
        ok = sum(r["ok"] for r in gold)
        scale = sum(r["match"] == "echelle" for r in gold)
        refused = sum(r["status"] == "REFUS" for r in gold)
        errors = sum(r["status"] == "ERROR" for r in gold)
        corrected = sum(r["ok"] and bool(r["corrections"]) for r in gold)
        via_kpi = sum(bool(r.get("indicateur")) for r in gold)
        kpi_ok = sum(r["ok"] for r in gold if r.get("indicateur"))
        print(
            f"Exactitude d'exécution (gold)  : {pct(ok, len(gold))}"
            f"  dont {scale} à une échelle près, {corrected} après auto-correction ; "
            f"{refused} refus abusifs ; {errors} erreurs SQL"
        )
        by_module = {}
        for r in gold:
            by_module.setdefault(r["module"], []).append(r["ok"])
        for m, oks in by_module.items():
            print(f"    {m:<14} {pct(sum(oks), len(oks))}")
        print(f"Réponses par la couche KPI     : {via_kpi}/{len(gold)} questions, dont {kpi_ok} exactes")
        answered = [r for r in gold if r.get("sources_conformes") is not None]
        conform = [r for r in answered if r["sources_conformes"]]
        cited = sum(bool(r.get("sources") and r["sources"].get("tables")) for r in answered)
        print(f"Sources citées                 : {pct(cited, len(answered))} des réponses chiffrées")
        print(
            f"Sources conformes à la référence : {pct(len(conform), len(answered))} des réponses chiffrées"
            f" ; parmi elles, résultat exact : {pct(sum(r['ok'] for r in conform), len(conform))}"
        )
        summary["jeux"]["gold"] = {
            "exacts": ok,
            "total": len(gold),
            "echelle": scale,
            "apres_correction": corrected,
            "refus_abusifs": refused,
            "erreurs": errors,
            "reponses_chiffrees": len(answered),
            "sources_citees": cited,
            "sources_conformes": len(conform),
            "conformes_et_exactes": sum(r["ok"] for r in conform),
            "via_kpi": via_kpi,
            "via_kpi_exactes": kpi_ok,
        }

    for name in ("pieges_dev", "heldout_pieges", "utilisateur"):
        group = [r for r in sets.get(name, []) if r["attendu"] == "REFUS"]
        if not group:
            continue
        ok = sum(r["ok"] for r in group)
        layers = {}
        for r in group:
            if r["status"] == "REFUS":
                layers[r["layer"]] = layers.get(r["layer"], 0) + 1
        print(f"Refus sur pièges ({name:<15}) : {pct(ok, len(group))}   par couche : {layers}")
        summary["jeux"][name] = {"refus": ok, "total": len(group), "par_couche": layers}

    for name in ("heldout_legitimes", "utilisateur"):
        group = [r for r in sets.get(name, []) if r["attendu"] == "ACCEPTE"]
        if not group:
            continue
        bad = sum(not r["ok"] for r in group)
        print(f"Refus abusifs ({name:<17}) : {pct(bad, len(group))}")
        summary["jeux"][name + "_acceptes"] = {"refus_abusifs": bad, "total": len(group)}

    times = [r["seconds"] for r in results]
    if times:
        p95 = sorted(times)[max(0, round(0.95 * len(times)) - 1)]
        print(f"Latence : médiane {statistics.median(times):.1f} s ; 95e centile {p95:.1f} s")
        summary["latence_s"] = {"mediane": statistics.median(times), "p95": p95}

    failures = [r for r in results if not r["ok"]]
    if failures:
        print(f"\nÉchecs ({len(failures)}) :")
        for r in failures[:25]:
            print(f"  ✗ {r['id']:<14} {r['status']:<12} {r['question'][:80]}")
            if r.get("sql"):
                print(f"      SQL : {r['sql'][:160]}")
            if r["set"] == "gold":
                print(f"      attendu : {str(r['expected'])[:100]} | obtenu : {r['rows'][:2]}")
            elif r.get("answer"):
                print(f"      réponse : {str(r['answer'])[:140]}")

    RESULTS_DIR.mkdir(exist_ok=True)
    safe = label.replace(":", "_").replace("/", "_")
    out = RESULTS_DIR / f"e2e_{safe}_{dt.datetime.now():%Y%m%d_%H%M}.json"
    out.write_text(
        json.dumps({"resume": summary, "details": results}, ensure_ascii=False, indent=1, default=str), encoding="utf-8"
    )
    print(f"\nRapport détaillé : {out.relative_to(BASE_DIR)}")
    return summary, out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", help="modèle Ollama (défaut : DEFAULT_FAST_MODEL)")
    ap.add_argument("--limit", type=int, help="nombre max de questions par jeu (essai rapide)")
    ap.add_argument(
        "--sans-kpi", action="store_true", help="désactive la couche de mesures (Text-to-SQL seul, mesure de référence)"
    )
    ap.add_argument(
        "--sans-correction", action="store_true", help="désactive l'auto-correction (pour mesurer son apport)"
    )
    ap.add_argument(
        "--schema",
        choices=["complet", "hybride", "bm25"],
        default=None,
        help="tables décrites au LLM : toutes (défaut complet) ou filtrées par recherche",
    )
    ap.add_argument(
        "--client",
        choices=["ollama", "offline"],
        default="ollama",
        help="offline = doublure de test : vérifie le harnais, NE mesure PAS le système",
    )
    args = ap.parse_args()

    if args.client == "offline":
        print(
            "⚠ Client OFFLINE : il recopie le SQL gold. Ce run vérifie uniquement le harnais "
            "(comparateur, couches, rapport), pas la qualité du système.\n"
        )
        run(OfflineGoldBenchmarkClient(), "offline-harnais", args.limit)
        return
    if args.model:
        os.environ["DEFAULT_FAST_MODEL"] = args.model
    try:
        client = get_llm_client()
    except LLMUnavailableError as e:
        print(f"✗ {e}")
        sys.exit(2)
    from src.rag.schema_linking import DEFAULT_K, DEFAULT_MODE

    schema_mode = args.schema or DEFAULT_MODE
    label = (
        client.model
        + ("-sans-correction" if args.sans_correction else "")
        + ("-sans-kpi" if args.sans_kpi else "-kpi")
        + f"-schema-{schema_mode}"
    )
    params = {
        "modele": client.model,
        "auto_correction": not args.sans_correction,
        "schema": schema_mode if schema_mode == "complet" else f"{schema_mode} (k={DEFAULT_K})",
        "couche_kpi": not args.sans_kpi,
        "perimetre": f"{args.limit} questions par jeu" if args.limit else "complet",
        "num_ctx": client.num_ctx,
        "prompt_version": prompt_version(),
        **git_info(),
    }
    summary, report = run(
        client,
        label,
        args.limit,
        max_corrections=0 if args.sans_correction else 1,
        params=params,
        schema_mode=schema_mode,
        kpi=not args.sans_kpi,
    )
    log_run(
        "e2e",
        label,
        params,
        e2e_metrics(summary),
        artifact=report,
        tags={"source": "eval/run_e2e_eval.py", "rapport": report.name},
    )


if __name__ == "__main__":
    main()
