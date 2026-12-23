"""
Mesures de fonctionnement de l'API, au format Prometheus (GET /metrics).

Prometheus vient lire cette page toutes les 15 secondes et garde l'évolution des chiffres ;
Grafana les affiche. Deux familles de mesures :

1. Les mesures HTTP standard (prometheus-fastapi-instrumentator) : nombre de requêtes par
   point d'entrée et par famille de statut (2xx, 4xx, 5xx), temps de réponse.
2. Les mesures propres au copilote, qui disent ce que les mesures HTTP ne voient pas : un
   refus justifié, par exemple, est une réponse HTTP 200.

La page est lisible sans jeton, comme /sante : elle ne contient donc que des totaux.
Aucune question, aucun identifiant d'utilisateur, aucun chiffre de l'entrepôt n'y figure.
"""

import os
from typing import Any

from fastapi import FastAPI
from prometheus_client import CollectorRegistry, Counter, GCCollector, Histogram, PlatformCollector, ProcessCollector
from prometheus_fastapi_instrumentator import Instrumentator

# Bornes des histogrammes, en secondes. Celles de la bibliothèque s'arrêtent à 1 s ; une
# question prend ~0,1 s avec la doublure de LLM, ~16 s avec le modèle local, 90 s au plus.
BORNES_S = (0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 20, 30, 60, 90, 150, 300)


class Metriques:
    """Compteurs d'une application. Chaque application a son propre registre : les tests en
    créent plusieurs dans le même processus, sans additionner leurs chiffres."""

    def __init__(self, app: FastAPI):
        self.registre = CollectorRegistry()
        ProcessCollector(registry=self.registre)  # mémoire et processeur (sous Linux seulement)
        PlatformCollector(registry=self.registre)
        GCCollector(registry=self.registre)
        self.questions = Counter(
            "copilote_questions_total", "Questions traitées", ["type", "statut", "voie"], registry=self.registre
        )
        self.refus = Counter(
            "copilote_refus_total", "Questions refusées, par couche de refus", ["couche"], registry=self.registre
        )
        self.auth_refusees = Counter(
            "copilote_auth_refusees_total", "Appels avec un jeton absent ou inconnu", registry=self.registre
        )
        self.traitement = Histogram(
            "copilote_traitement_seconds",
            "Temps de traitement d'une question",
            ["type"],
            buckets=BORNES_S,
            registry=self.registre,
        )
        self.attente = Histogram(
            "copilote_attente_seconds", "Temps passé dans la file d'attente", buckets=BORNES_S, registry=self.registre
        )
        (
            Instrumentator(registry=self.registre, excluded_handlers=["/metrics"])
            .instrument(app, latency_lowr_buckets=BORNES_S)
            .expose(app, endpoint="/metrics", summary="Mesures pour Prometheus (sans jeton)")
        )

    def compter(self, type_: str, reponse: dict[str, Any]) -> None:
        """Compte une réponse livrée (`type_` : « question » ou « analyse »)."""
        # Voie suivie : formule validée de la couche KPI, SQL écrit par le modèle, ou aucun calcul
        voie = "kpi" if reponse.get("indicateur") else "sql" if reponse.get("sql") else "aucune"
        if type_ == "analyse":
            voie = "experts"
        statut = reponse.get("status") or "INCONNU"
        self.questions.labels(type=type_, statut=statut, voie=voie).inc()
        if statut == "REFUS":
            self.refus.labels(couche=reponse.get("refusal_layer") or "inconnue").inc()
        self.traitement.labels(type=type_).observe(reponse.get("duree_s") or 0)
        self.attente.observe(reponse.get("attente_s") or 0)
