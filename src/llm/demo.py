"""
Client de DÉMONSTRATION : le copilote en ligne, sans modèle de langage.

L'hébergement gratuit (Azure App Service F1, 1 Go de mémoire) ne peut pas faire tourner
Ollama. Ce client remplace donc le modèle par des réponses préparées, avec une règle :
répondre EXACTEMENT à ce qui est demandé, ou refuser.

- Question de référence (eval/questions_gold.jsonl, ou sa version en darija), mot pour mot :
  le client rend la demande validée à la main (eval/kpi_gold.jsonl) ou, à défaut, le SQL de
  référence. Le calcul, le contrôle d'accès et l'audit sont ceux du vrai copilote.
- Toute autre question : refus, même si elle ressemble à une question connue. « Combien
  d'arrivées en 2022 ? » ne reçoit jamais le chiffre de 2023.

Seuls les accents, les majuscules et la ponctuation sont ignorés dans la comparaison.
Ne pas s'en servir pour mesurer la qualité du copilote : les réponses sont connues d'avance.
"""

import json
from pathlib import Path
from typing import Any

from src.llm.client import BaseLLMClient
from src.semantic.catalog import normalize
from src.semantic.darija import traduire

EVAL_DIR = Path(__file__).resolve().parent.parent.parent / "eval"

# Où se trouve la question dans chaque prompt : (début, fins possibles)
REPERES_SQL = ("\nQuestion utilisateur : ", ("\nENTITÉS RECONNUES :", "\nSQL :"))
REPERES_KPI = ("\n### À TOI\nQuestion : ", ("\nEntités reconnues :", "\nDemande :"))
REFUS = (
    "REFUS : cette version en ligne est une démonstration sans modèle de langage. "
    "Elle répond seulement aux questions préparées (voir les pistes)."
)


def lire_jsonl(chemin: Path) -> list[dict[str, Any]]:
    return [json.loads(ligne) for ligne in chemin.read_text(encoding="utf-8").splitlines() if ligne.strip()]


def question_du_prompt(prompt: str, reperes: tuple[str, tuple[str, ...]]) -> str:
    """Question écrite dans un prompt du copilote ; "" si le prompt n'en contient pas."""
    debut, fins = reperes
    _, trouve, suite = prompt.rpartition(debut)
    if not trouve:
        return ""
    for fin in fins:
        suite = suite.split(fin, 1)[0]
    return suite


class DemoClient(BaseLLMClient):
    model = "démonstration (sans modèle de langage)"
    demonstration = True

    def __init__(self, dossier: Path = EVAL_DIR):
        gold = {q["id"]: q for q in lire_jsonl(dossier / "questions_gold.jsonl")}
        demandes = {int(k["id"].lstrip("G")): k["requete"] for k in lire_jsonl(dossier / "kpi_gold.jsonl")}
        self.reponses: dict[str, dict[str, Any]] = {
            normalize(q["question"]): {"sql": q["sql"], "demande": demandes.get(i)} for i, q in gold.items()
        }
        # Le pipeline traduit la darija avant d'appeler le modèle : on enregistre la traduction
        for q in lire_jsonl(dossier / "questions_darija.jsonl"):
            if q.get("gold") in gold:
                self.reponses[normalize(traduire(q["question"]).francais)] = self.reponses[
                    normalize(gold[q["gold"]]["question"])
                ]

    def _reponse(self, prompt: str, reperes: tuple[str, tuple[str, ...]]) -> dict[str, Any] | None:
        return self.reponses.get(normalize(question_du_prompt(prompt, reperes)))

    def generate(self, prompt: str, temperature: float = 0.0) -> str:
        """SQL de référence ou refus. Un autre prompt (synthèse d'analyse) reçoit une réponse
        vide : l'orchestrateur écrit alors la synthèse par règles."""
        if REPERES_SQL[0] not in prompt:
            return ""
        connue = self._reponse(prompt, REPERES_SQL)
        return connue["sql"] if connue else REFUS

    def generate_json(self, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
        """Demande de mesure validée ; vide si la question n'est pas préparée, ou si on demande
        autre chose qu'une mesure (choix des experts : les règles prennent le relais)."""
        connue = self._reponse(prompt, REPERES_KPI)
        return dict(connue["demande"]) if connue and connue["demande"] else {}
