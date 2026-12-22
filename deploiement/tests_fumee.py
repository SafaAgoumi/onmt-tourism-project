"""
Tests de fumée : l'application qui vient d'être déployée répond-elle vraiment ?

Un déploiement « réussi » veut seulement dire que les fichiers sont arrivés. Ce script
interroge l'adresse publique et vérifie l'essentiel ; un échec met le pipeline au rouge.

    URL=https://… VERSION=<commit> JETON=<jeton de test> python deploiement/tests_fumee.py

Il attend d'abord que la NOUVELLE version réponde (/sante donne le commit déployé) : sinon
on testerait l'ancienne, encore en ligne pendant le redémarrage.
"""

import json
import os
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

ATTENTE_MAX_S = 600  # le plan gratuit démarre lentement
PAUSE_S = 15
QUESTION_CONNUE = "Quel est le nombre total d'arrivées touristiques au Maroc sur l'année 2023 ?"
QUESTION_INCONNUE = "Quel est le nombre total d'arrivées touristiques au Maroc sur l'année 2022 ?"

Reponse = tuple[int, str]
Appel = Callable[..., Reponse]


def appelant(url: str) -> Appel:
    """Fonction qui appelle l'application : (chemin, jeton, corps JSON) -> (code, texte)."""

    def appeler(chemin: str, jeton: str | None = None, corps: dict[str, Any] | None = None) -> Reponse:
        req = urllib.request.Request(url.rstrip("/") + chemin, data=json.dumps(corps).encode() if corps else None)
        if corps:
            req.add_header("Content-Type", "application/json")
        if jeton:
            req.add_header("Authorization", f"Bearer {jeton}")
        try:
            with urllib.request.urlopen(req, timeout=60) as rep:
                return rep.status, rep.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8", "replace")
        except OSError as e:  # pas encore démarrée, coupure
            return 0, str(e)

    return appeler


def attendre_version(appeler: Appel, version: str, attente_max_s: float = ATTENTE_MAX_S, pause_s: float = PAUSE_S):
    """/sante de la version attendue, ou None si elle n'est pas en ligne à temps."""
    fin = time.monotonic() + attente_max_s
    while True:
        code, texte = appeler("/sante")
        if code == 200:
            sante = json.loads(texte)
            if sante.get("version") == version:
                return sante
        arretee = " : application arrêtée, ou quota gratuit dépassé (portail Azure > Quotas)" if code == 403 else ""
        print(f"  … pas encore prête (code {code}{arretee})")
        if time.monotonic() >= fin:
            return None
        time.sleep(pause_s)


def verifier(appeler: Appel, sante: dict[str, Any], jeton: str) -> list[tuple[str, bool]]:
    """(contrôle, réussi) pour chaque point vérifié."""

    def statut(question: str) -> str:
        code, texte = appeler("/question", jeton, {"question": question})
        return json.loads(texte)["status"] if code == 200 else f"code {code}"

    metriques = appeler("/metrics")
    return [
        ("le service est en bon état, en mode démonstration", sante["statut"] == "ok" and sante["demonstration"]),
        ("la page de connexion s'affiche", "Copilote ONMT" in appeler("/app/login.html")[1]),
        ("sans jeton : accès refusé", appeler("/moi")[0] == 401),
        ("avec le jeton de test : accès accordé", appeler("/moi", jeton)[0] == 200),
        ("une question préparée reçoit une réponse", statut(QUESTION_CONNUE) == "SUCCESS"),
        ("une question voisine est refusée", statut(QUESTION_INCONNUE) == "REFUS"),
        ("les mesures Prometheus sont publiées", metriques[0] == 200 and "copilote_questions_total" in metriques[1]),
    ]


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    url, version, jeton = (os.environ.get(n, "") for n in ("URL", "VERSION", "JETON"))
    if not (url.startswith("https://") and version and jeton):  # jamais de jeton en clair sur le réseau
        print("✗ URL (https), VERSION et JETON sont nécessaires.")
        return 1
    appeler = appelant(url)
    sante = attendre_version(appeler, version)
    if sante is None:
        print(f"✗ la version {version} ne répond pas après {ATTENTE_MAX_S} s.")
        return 1
    controles = verifier(appeler, sante, jeton)
    for nom, reussi in controles:
        print(f"{'✓' if reussi else '✗'} {nom}")
    return 0 if all(reussi for _, reussi in controles) else 1


if __name__ == "__main__":
    sys.exit(main())
