"""
Liaison au schéma (« schema linking ») : ne montrer au LLM que les tables utiles.

Sans filtrage, le prompt Text-to-SQL décrit les 12 tables (≈ 9 000 caractères de
schéma sur ≈ 12 000). Sur un processeur, la lecture du prompt est une grande part du
temps de réponse, et chaque colonne inutile est une occasion de se tromper.

Méthode :
  1. On cherche, parmi les fiches « table » du corpus RAG, les plus proches de la
     question (recherche hybride : mots exacts + sens). Mesuré sur les 50 questions
     gold : toutes les tables de faits nécessaires sont dans le top 5 (eval/run_rag_eval.py).
  2. On garde les k meilleures tables de faits AUTORISÉES au profil (le RBAC reste
     la frontière : on filtre dans les tables permises, jamais au-delà).
  3. On ajoute toujours les dimensions (régions, marchés, calendrier) : elles sont
     petites et servent à presque toutes les jointures.

Si la recherche est indisponible (pas d'Ollama, pas de ChromaDB), on retombe sur BM25,
puis, en dernier recours, sur le schéma complet : le filtrage ne doit jamais empêcher
de répondre.

Résultat mesuré (eval/run_e2e_eval.py, 90 questions, qwen2.5-coder:3b) : aucun gain
d'exactitude (gold 25/50 en complet, 23/50 en hybride, 25/50 en BM25), alors que les
tables nécessaires étaient bien fournies. Les écarts entre runs viennent de l'instabilité
du petit modèle, pas du filtrage. Le schéma COMPLET reste donc le défaut ; le filtrage
est une option (SCHEMA_FILTER=hybride|bm25, ou --schema dans l'évaluation).
"""

import os
from pathlib import Path
from typing import Iterable, List, Optional, Tuple

DIMENSIONS = ("dim_region", "dim_market", "dim_date")
DEFAULT_MODE = os.getenv("SCHEMA_FILTER", "complet")      # complet | hybride | bm25
DEFAULT_K = int(os.getenv("SCHEMA_K", "5"))


class SchemaSelector:
    def __init__(self, mode: str = DEFAULT_MODE, k: int = DEFAULT_K, db_path: Optional[Path] = None,
                 retriever=None):
        if retriever is not None:               # moteur fourni (tests) : on filtre avec lui
            mode = getattr(retriever, "name", "personnalisé")
        self.mode, self.k, self.db_path = mode, k, db_path
        self._retriever = retriever
        self.method = mode

    def _get_retriever(self):
        if self._retriever is None and self.mode != "complet":
            from src.rag.corpus import DEFAULT_DB, build_corpus
            from src.rag.retrievers import EmbeddingUnavailableError, get_retriever
            # Corpus complet (même index ChromaDB que l'assistant documentaire) ;
            # le filtre kinds=["table"] est appliqué à la recherche.
            chunks = build_corpus(self.db_path or DEFAULT_DB)
            try:
                self._retriever = get_retriever(self.mode, chunks)
            except EmbeddingUnavailableError:
                self._retriever, self.method = get_retriever("bm25", chunks), "bm25 (repli)"
        return self._retriever

    def select(self, question: str, allowed: Iterable[str]) -> Tuple[List[str], str]:
        """Renvoie (tables à décrire au LLM, méthode utilisée)."""
        allowed = set(allowed)
        if self.mode == "complet":
            return sorted(allowed), "complet"
        try:
            hits = self._get_retriever().search(question, 20, kinds=["table"])
        except Exception:                       # recherche en panne : schéma complet
            return sorted(allowed), "complet (recherche indisponible)"
        facts = [h.chunk.meta["table"] for h in hits
                 if h.chunk.meta.get("table") in allowed and h.chunk.meta["table"] not in DIMENSIONS]
        chosen = list(dict.fromkeys(facts))[:self.k]
        if not chosen:                          # aucune table reconnue : ne pas priver le LLM
            return sorted(allowed), "complet (aucune table reconnue)"
        return [d for d in DIMENSIONS if d in allowed] + chosen, self.method
