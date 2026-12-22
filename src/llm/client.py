"""
Client Multi-Fournisseur de Modèles de Langage (LLM) - ONMT Tourism Copilot
Gère la communication avec Ollama (Llama 3.1 8B, Qwen 2.5 7B), les API cloud (Groq/OpenAI)
et intègre un moteur déterministe de secours pour les tests automatisés hors-ligne.
"""

import http.client
import json
import os
import re
import time
import urllib.error
import urllib.request
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent.parent.parent
GOLD_QUESTIONS_PATH = BASE_DIR / "eval" / "questions_gold.jsonl"


def extract_sql_from_response(raw_text: str) -> str:
    """Nettoie le texte renvoyé par le LLM pour extraire le SQL pur."""
    text = raw_text.strip()

    # 1. Extraction des blocs de code markdown ```sql ... ```
    match = re.search(r"```(?:sql)?\s*([\s\S]*?)\s*```", text, re.IGNORECASE)
    if match:
        text = match.group(1).strip()

    # 2. Nettoyage des préfixes éventuels
    if text.lower().startswith("sql :") or text.lower().startswith("sql:"):
        text = text[4:].strip()

    return text.rstrip(";") + ";"


class BaseLLMClient(ABC):
    @abstractmethod
    def generate(self, prompt: str, temperature: float = 0.0) -> str:
        """Génère une réponse textuelle à partir d'un prompt."""


class LLMUnavailableError(RuntimeError):
    """Aucun LLM local joignable : on échoue explicitement plutôt que de répondre au hasard."""


class OllamaClient(BaseLLMClient):
    """Client pour un serveur Ollama LOCAL (aucune donnée ne quitte la machine).

    num_ctx : taille de la fenêtre de contexte. Par défaut, Ollama ne garde que 2 048 à
    4 096 jetons ; notre prompt (schéma + exemples + entités) en fait ~2 500 en français.
    Sans ce réglage, le début du prompt (les règles !) serait silencieusement tronqué.
    """

    def __init__(
        self,
        base_url: str = "http://localhost:11434",
        model: str = "qwen2.5-coder:3b",
        num_ctx: int = 8192,
        timeout_s: int = 300,
    ):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.num_ctx = num_ctx
        self.timeout_s = timeout_s  # sur processeur seul, la 1re requête charge le modèle (lent)
        # Durée pendant laquelle Ollama garde le modèle en mémoire après une requête
        # (« 30m », « -1 » = toujours). None : réglage d'Ollama (5 minutes). L'API le
        # règle pour éviter de recharger le modèle ; l'évaluation garde le défaut.
        self.keep_alive: str | None = None

    def _options(self, payload: dict[str, Any]) -> dict[str, Any]:
        if self.keep_alive is not None:
            payload["keep_alive"] = self.keep_alive
        return payload

    def preload(self) -> float:
        """Charge le modèle en mémoire sans rien générer (requête sans prompt) ; renvoie
        la durée du chargement. Sert à ne pas faire payer le chargement à la 1re question."""
        start = time.perf_counter()
        # mêmes options que les vraies requêtes : un num_ctx différent ferait recharger le modèle
        payload = self._options({"model": self.model, "stream": False, "options": {"num_ctx": self.num_ctx}})
        req = urllib.request.Request(
            f"{self.base_url}/api/generate",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
            resp.read()
        return time.perf_counter() - start

    def installed_models(self) -> list[str]:
        req = urllib.request.Request(f"{self.base_url}/api/tags", headers={"User-Agent": "TourismCopilot"})
        with urllib.request.urlopen(req, timeout=3) as resp:
            return [m["name"] for m in json.loads(resp.read().decode("utf-8")).get("models", [])]

    def is_available(self) -> bool:
        """Vérifie si le démon Ollama tourne localement."""
        try:
            req = urllib.request.Request(f"{self.base_url}/api/tags", headers={"User-Agent": "TourismCopilot"})
            with urllib.request.urlopen(req, timeout=2) as resp:
                return resp.status == 200
        except (OSError, http.client.HTTPException, ValueError):
            return False

    def generate(self, prompt: str, temperature: float = 0.0) -> str:
        url = f"{self.base_url}/api/generate"
        payload = self._options(
            {
                "model": self.model,
                "prompt": prompt,
                "stream": False,
                "options": {"temperature": temperature, "num_ctx": self.num_ctx},
            }
        )
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})

        with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
            result = json.loads(resp.read().decode("utf-8"))
            return result.get("response", "")

    def generate_json(self, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
        """Réponse contrainte par un schéma JSON (« structured outputs » d'Ollama) :
        le décodage ne peut produire qu'un objet conforme (noms de mesures pris dans la
        liste, types respectés). Utilisé par la couche de mesures (src/llm/kpi_router.py)."""
        payload = self._options(
            {
                "model": self.model,
                "prompt": prompt,
                "stream": False,
                "format": schema,
                "options": {"temperature": 0.0, "num_ctx": self.num_ctx},
            }
        )
        req = urllib.request.Request(
            f"{self.base_url}/api/generate",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
            return json.loads(json.loads(resp.read().decode("utf-8")).get("response", "") or "{}")


class OfflineGoldBenchmarkClient(BaseLLMClient):
    """
    DOUBLURE DE TEST (mock) : ce client ne fait PAS de Text-to-SQL.
    Il recopie le SQL de la question gold qui partage le plus de mots avec la question.
    Il sert uniquement à tester la plomberie du pipeline (guard-rails, RBAC, audit) sans LLM.
    Ne JAMAIS l'utiliser pour mesurer la qualité du système : le score serait circulaire.
    """

    def __init__(self, gold_path: Path | None = None):
        self.gold_path = gold_path or GOLD_QUESTIONS_PATH
        self.knowledge_base = self._load_gold()

    def _load_gold(self) -> list[dict[str, Any]]:
        records = []
        if self.gold_path.exists():
            with open(self.gold_path, "r", encoding="utf-8") as f:
                for line in f:
                    if line.strip():
                        records.append(json.loads(line))
        return records

    def _normalize(self, text: str) -> str:
        t = text.lower()
        t = re.sub(r"[^\w\s]", "", t)
        return t.strip()

    def generate(self, prompt: str, temperature: float = 0.0) -> str:
        # Extraire la dernière question posée dans le prompt
        lines = prompt.strip().splitlines()
        last_question = ""
        for line in reversed(lines):
            if "question utilisateur :" in line.lower() or "question posée :" in line.lower():
                last_question = line.split(":", 1)[1].strip()
                break

        if not last_question:
            last_question = prompt

        norm_q = self._normalize(last_question)

        # Recherche de la question la plus proche dans la base gold
        best_match = None
        max_overlap = 0

        words_q = set(norm_q.split())

        for entry in self.knowledge_base:
            norm_gold = self._normalize(entry["question"])
            words_gold = set(norm_gold.split())
            overlap = len(words_q.intersection(words_gold))
            if overlap > max_overlap:
                max_overlap = overlap
                best_match = entry

        if best_match and max_overlap >= 3:
            return best_match["sql"]

        # Requête analytique par défaut si non reconnue
        return "SELECT SUM(arrivals_count) as total_arrivals FROM fact_arrivals WHERE YEAR(date) = 2023;"


def get_llm_client(force_offline: bool = False) -> BaseLLMClient:
    """Retourne le client LLM configuré.

    - LLM_PROVIDER=ollama (défaut) : Ollama local ; s'il est injoignable ou que le modèle
      n'est pas installé, on lève LLMUnavailableError (pas de repli silencieux).
    - LLM_PROVIDER=demo : version en ligne sans modèle, réponses préparées ou refus (src/llm/demo.py).
    - LLM_PROVIDER=offline ou force_offline=True : doublure de test, choisie EXPLICITEMENT.
    """
    provider = "offline" if force_offline else os.getenv("LLM_PROVIDER", "ollama").lower()
    if provider == "offline":
        return OfflineGoldBenchmarkClient()
    if provider == "demo":
        from src.llm.demo import DemoClient  # importe ce module : import différé

        return DemoClient()
    if provider != "ollama":
        raise LLMUnavailableError(
            f"Fournisseur LLM '{provider}' non pris en charge : seul un LLM local (Ollama) est autorisé "
            f"(souveraineté des données, CPS ONMT §4.5)."
        )
    client = OllamaClient(
        base_url=os.getenv("OLLAMA_BASE_URL", "http://localhost:11434"),
        model=os.getenv("DEFAULT_FAST_MODEL", "qwen2.5-coder:3b"),
    )
    if not client.is_available():
        raise LLMUnavailableError(
            f"Serveur Ollama injoignable sur {client.base_url}. Installez Ollama (ollama.com), "
            f"puis : ollama pull {client.model}"
        )
    models = client.installed_models()
    if not any(m == client.model or m.split(":")[0] == client.model for m in models):
        raise LLMUnavailableError(
            f"Le modèle '{client.model}' n'est pas installé dans Ollama (modèles présents : "
            f"{', '.join(models) or 'aucun'}). Lancez : ollama pull {client.model}"
        )
    return client
