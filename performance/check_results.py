"""
Décision automatique après le test JMeter : un seuil dépassé arrête le pipeline.

JMeter mesure, mais ne fait pas échouer la commande quand c'est lent. Ce script lit ses
résultats (results.jtl à la racine du projet, un CSV) et vérifie, pour chaque type de requête, le taux d'erreur
et le P95 : le temps en dessous duquel se trouvent 95 % des réponses.

    python performance/check_results.py
"""

import csv
import math
import sys
from collections import defaultdict
from pathlib import Path

RESULTATS = Path(__file__).resolve().parent.parent / "results.jtl"
TAUX_ERREUR_MAX = 0.01
# P95 maximal en ms, par requête du plan JMeter (colonne « label »). Voir README, « CI/CD ».
P95_MAX_MS = {"profil": 500, "question": 5000}


def p95(temps: list[int]) -> int:
    return sorted(temps)[math.ceil(0.95 * len(temps)) - 1]


def controler(lignes: list[dict]) -> list[str]:
    """Affiche les mesures et renvoie la liste des seuils non tenus."""
    groupes = defaultdict(list)
    for ligne in lignes:
        groupes[ligne["label"]].append(ligne)
    echecs = []
    for label, p95_max in P95_MAX_MS.items():
        groupe = groupes.pop(label, [])
        if not groupe:
            echecs.append(f"{label} : aucune requête mesurée")
            continue
        erreurs = sum(x["success"].lower() != "true" for x in groupe) / len(groupe)
        mesure = p95([int(x["elapsed"]) for x in groupe])
        print(f"{label:<10} {len(groupe):>4} requêtes   erreurs {erreurs:.1%}   P95 {mesure} ms (max {p95_max})")
        if erreurs > TAUX_ERREUR_MAX:
            echecs.append(f"{label} : {erreurs:.1%} d'erreurs (max {TAUX_ERREUR_MAX:.0%})")
        if mesure > p95_max:
            echecs.append(f"{label} : P95 de {mesure} ms (max {p95_max})")
    echecs += [f"{label} : requête sans seuil défini" for label in groupes]
    return echecs


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    with RESULTATS.open(encoding="utf-8", newline="") as f:
        echecs = controler(list(csv.DictReader(f)))
    for e in echecs:
        print(f"✗ {e}")
    print("Performances ÉCHOUÉES." if echecs else "Performances validées.")
    return 1 if echecs else 0


if __name__ == "__main__":
    sys.exit(main())
