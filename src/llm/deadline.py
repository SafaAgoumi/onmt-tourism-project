"""
Limite de temps par question.

Une question peut demander plusieurs appels au modèle : choix d'une mesure (couche KPI),
puis, en repli, génération du SQL et une correction. Chaque appel a son propre délai
réseau, mais rien ne bornait leur SOMME : une question hors couche KPI a occupé le
copilote plus de 4 minutes pendant le test de charge, et tout le monde attendait derrière.

`DeadlineLLM` enveloppe le client du modèle et donne à chaque question un budget :

    with llm.budget(90):
        pipeline.ask(question, user)

- avant chaque appel, s'il ne reste plus de temps : `QuestionTimeout` ;
- pendant un appel, le délai réseau est ramené au temps restant : un appel ne peut pas
  dépasser le budget (Ollama arrête la génération quand la connexion se ferme).

Le budget est propre au fil d'exécution (`threading.local`) : chaque requête de l'API
a le sien.
"""

import math
import threading
import time
from contextlib import contextmanager
from typing import Any

from src.llm.client import BaseLLMClient


class QuestionTimeout(RuntimeError):
    """Le budget de temps de la question est épuisé."""

    def __init__(self, seconds: float):
        super().__init__(f"délai de {seconds:g} s dépassé")
        self.seconds = seconds


class DeadlineLLM(BaseLLMClient):
    def __init__(self, inner: BaseLLMClient):
        self.inner = inner
        self._local = threading.local()
        self._timeout_lock = threading.Lock()
        # La couche KPI n'est active que si le client sait produire du JSON contraint :
        # on n'expose generate_json que si le client enveloppé le possède.
        if callable(getattr(inner, "generate_json", None)):
            self.generate_json = self._generate_json

    def __getattr__(self, name: str) -> Any:          # model, is_available, preload...
        if name == "inner":
            raise AttributeError(name)
        return getattr(self.inner, name)

    @contextmanager
    def budget(self, seconds: float):
        self._local.deadline = time.monotonic() + seconds
        self._local.seconds = seconds
        try:
            yield self
        finally:
            self._local.deadline = None

    def _remaining(self) -> float:
        deadline = getattr(self._local, "deadline", None)
        if deadline is None:
            return math.inf
        left = deadline - time.monotonic()
        if left <= 0:
            raise QuestionTimeout(self._local.seconds)
        return left

    def _call(self, fn, *args, **kwargs):
        left = self._remaining()
        original = getattr(self.inner, "timeout_s", None)
        if original is None or left == math.inf:
            return self._guard(fn, *args, **kwargs)
        # délai réseau ramené au temps restant (une question à la fois : pas de conflit)
        with self._timeout_lock:
            self.inner.timeout_s = max(1, min(original, math.ceil(left)))
            try:
                return self._guard(fn, *args, **kwargs)
            finally:
                self.inner.timeout_s = original

    def _guard(self, fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Exception:
            self._remaining()            # délai épuisé pendant l'appel : QuestionTimeout
            raise

    def generate(self, prompt: str, temperature: float = 0.0) -> str:
        return self._call(self.inner.generate, prompt, temperature=temperature)

    def _generate_json(self, prompt: str, schema: dict) -> dict:
        return self._call(self.inner.generate_json, prompt, schema)
