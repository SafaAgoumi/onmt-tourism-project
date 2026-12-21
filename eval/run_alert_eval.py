"""
Évaluation du monitoring proactif contre la vérité terrain (eval/anomalies.json).

Le moteur (src/monitoring/alerts.py) ne lit jamais anomalies.json : ses règles sont
génériques. Ce script compare ensuite ses alertes aux 6 anomalies injectées par le
générateur et mesure :
  - le rappel      : anomalies retrouvées / anomalies injectées ;
  - la précision   : alertes correspondant à une vraie anomalie / alertes émises ;
  - la sensibilité aux seuils (Z_MIN, EFFET_MIN), pour montrer que le résultat ne tient
    pas à un réglage « au millimètre ».

Une alerte correspond à une anomalie si : même table, au moins un mois en commun,
et chaque valeur de son périmètre (REGxx, MKTxx, poste budgétaire) figure dans la cible.

Usage : python eval/run_alert_eval.py
"""

import json
import re
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from src.monitoring.alerts import EFFET_MIN, Z_MIN, detect_alerts

ANOMALIES = BASE_DIR / "eval" / "anomalies.json"
RESULTS_DIR = BASE_DIR / "eval" / "results"
GRILLE = [(3.0, 0.05), (3.0, 0.10), (4.0, 0.05), (Z_MIN, EFFET_MIN), (5.0, 0.10), (6.0, 0.10)]


def anomaly_months(period: str):
    """'2024-01 à 2024-03 (T1 2024)' -> ['2024-01', '2024-02', '2024-03']"""
    found = re.findall(r"(\d{4})-(\d{2})", period)
    (y1, m1), (y2, m2) = found[0], found[-1]
    start, end = int(y1) * 12 + int(m1) - 1, int(y2) * 12 + int(m2) - 1
    return [f"{i // 12}-{i % 12 + 1:02d}" for i in range(start, end + 1)]


def matches(alert, anomaly) -> bool:
    return (
        alert.table == anomaly["table"]
        and set(alert.mois) & set(anomaly_months(anomaly["period"]))
        and all(v in anomaly["target"] for v in alert.perimetre.values())
    )


def score(alerts, anomalies):
    detected = {a["anomaly_id"]: [al.alert_id for al in alerts if matches(al, a)] for a in anomalies}
    true_alerts = [al for al in alerts if any(matches(al, a) for a in anomalies)]
    false_alerts = [al for al in alerts if al not in true_alerts]
    n_det = sum(1 for v in detected.values() if v)
    return (
        {
            "anomalies": len(anomalies),
            "detectees": n_det,
            "alertes": len(alerts),
            "vraies_alertes": len(true_alerts),
            "fausses_alertes": len(false_alerts),
            "rappel_pct": 100.0 * n_det / len(anomalies),
            "precision_pct": 100.0 * len(true_alerts) / len(alerts) if alerts else 0.0,
        },
        detected,
        false_alerts,
    )


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    anomalies = json.loads(ANOMALIES.read_text(encoding="utf-8"))

    alerts = detect_alerts()
    summary, detected, false_alerts = score(alerts, anomalies)

    print("=" * 78)
    print(f"MONITORING PROACTIF — seuils Z_MIN={Z_MIN}, EFFET_MIN={EFFET_MIN:.0%}")
    print("=" * 78)
    for a in anomalies:
        ids = detected[a["anomaly_id"]]
        found = [al for al in alerts if al.alert_id in ids]
        etat = "✓" if ids else "✗"
        detail = " ; ".join(f"{al.indicateur} {al.ecart_pct:+.1f} %" for al in found) or "non détectée"
        print(f"  {etat} {a['anomaly_id']} {a['target'][:45]:45} {a['magnitude']:>5} → {detail}")
    print(f"\nRappel    : {summary['detectees']}/{summary['anomalies']} ({summary['rappel_pct']:.0f} %)")
    print(f"Précision : {summary['vraies_alertes']}/{summary['alertes']} ({summary['precision_pct']:.0f} %)")
    for al in false_alerts:
        print(f"  ✗ fausse alerte : {al.message}")

    print("\nSensibilité aux seuils :")
    print(f"  {'Z_MIN':>5} {'EFFET':>6} {'rappel':>7} {'alertes':>8} {'fausses':>8}")
    grille = []
    for z, e in GRILLE:
        s, _, _ = score(detect_alerts(z_min=z, effet_min=e), anomalies)
        grille.append({"z_min": z, "effet_min": e, **s})
        mark = "  ← retenu" if (z, e) == (Z_MIN, EFFET_MIN) else ""
        print(
            f"  {z:>5} {e:>6.0%} {s['detectees']:>4}/{s['anomalies']} {s['alertes']:>8} "
            f"{s['fausses_alertes']:>8}{mark}"
        )

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    out = RESULTS_DIR / "alertes_eval.json"
    out.write_text(
        json.dumps(
            {
                "resume": summary,
                "detection": detected,
                "sensibilite": grille,
                "alertes": [al.as_dict() for al in alerts],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"\nRapport détaillé : {out.relative_to(BASE_DIR)}")

    try:
        from src.tracking.mlflow_tracking import git_info, log_run

        log_run(
            "alertes",
            f"z{Z_MIN}_effet{EFFET_MIN:.2f}",
            params={
                "z_min": Z_MIN,
                "effet_min": EFFET_MIN,
                "detecteurs": len({a.detector for a in alerts}),
                **git_info(),
            },
            metrics={k: float(v) for k, v in summary.items()},
            artifact=out,
        )
    except Exception as exc:  # noqa: BLE001 — le suivi MLflow ne doit jamais faire échouer l'évaluation
        print(f"ℹ Suivi MLflow ignoré : {exc}")


if __name__ == "__main__":
    main()
