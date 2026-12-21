"""
Recherche dans le corpus : trois méthodes, comparées par eval/run_rag_eval.py.

1. BM25 (lexical) : compte les mots communs entre la question et la fiche, en
   donnant plus de poids aux mots rares. Rapide, sans modèle, mais ne comprend pas
   les synonymes (« remplissage » ≠ « load factor »).
2. Embeddings + ChromaDB (sémantique) : un modèle local (Ollama) transforme chaque
   texte en vecteur ; deux textes de même sens ont des vecteurs proches. ChromaDB
   stocke ces vecteurs sur disque (data/rag_index/) et retrouve les plus proches.
3. Hybride : on fusionne les deux classements (Reciprocal Rank Fusion), ce qui
   cumule la précision des mots exacts (codes, noms de colonnes) et le sens.

Tout reste local : le modèle d'embeddings tourne dans Ollama, l'index est un dossier.
"""

import json
import math
import os
import urllib.request
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from src.rag.corpus import BASE_DIR, Chunk, build_corpus, corpus_fingerprint
from src.semantic.catalog import normalize

INDEX_DIR = BASE_DIR / "data" / "rag_index"
DEFAULT_EMBED_MODEL = os.getenv("EMBED_MODEL", "embeddinggemma")
OLLAMA_BASE_URL = os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")

# Mots vides français : ils n'aident pas à distinguer les fiches.
STOPWORDS = {
    "le",
    "la",
    "les",
    "l",
    "un",
    "une",
    "des",
    "de",
    "du",
    "d",
    "et",
    "ou",
    "a",
    "au",
    "aux",
    "en",
    "dans",
    "par",
    "pour",
    "sur",
    "avec",
    "sans",
    "est",
    "sont",
    "quel",
    "quelle",
    "quels",
    "quelles",
    "que",
    "qui",
    "quoi",
    "comment",
    "combien",
    "ce",
    "cette",
    "ces",
    "se",
    "sa",
    "son",
    "ses",
    "leur",
    "leurs",
    "il",
    "elle",
    "on",
    "ne",
    "pas",
    "plus",
    "moins",
    "y",
    "the",
    "of",
    "to",
    "is",
}

# Instructions de tâche attendues par certains modèles d'embeddings (requête vs document).
EMBED_PREFIXES = {
    "embeddinggemma": ("task: search result | query: ", "title: none | text: "),
    "nomic-embed-text": ("search_query: ", "search_document: "),
}


@dataclass
class Hit:
    chunk: Chunk
    score: float
    rank: int


def tokenize(text: str) -> list[str]:
    return [t for t in normalize(text).split() if t not in STOPWORDS and len(t) > 1]


# ------------------------------------------------------------------------------
# 1. BM25
# ------------------------------------------------------------------------------


class BM25Retriever:
    name = "bm25"

    def __init__(self, chunks: Sequence[Chunk], k1: float = 1.5, b: float = 0.75):
        self.chunks = list(chunks)
        self.docs = [tokenize(f"{c.title} {c.text}") for c in self.chunks]
        self.avgdl = sum(map(len, self.docs)) / max(len(self.docs), 1)
        df = Counter(t for d in self.docs for t in set(d))
        n = len(self.docs)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}
        self.tf = [Counter(d) for d in self.docs]
        self.k1, self.b = k1, b

    def search(self, query: str, k: int = 5, kinds: Sequence[str] | None = None) -> list[Hit]:
        q = tokenize(query)
        scored = []
        for i, (tf, doc) in enumerate(zip(self.tf, self.docs)):
            if kinds and self.chunks[i].kind not in kinds:
                continue
            s = 0.0
            for t in q:
                if t in tf:
                    f = tf[t]
                    s += self.idf[t] * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * len(doc) / self.avgdl))
            if s > 0:
                scored.append((s, i))
        scored.sort(reverse=True)
        return [Hit(self.chunks[i], s, r) for r, (s, i) in enumerate(scored[:k], 1)]


# ------------------------------------------------------------------------------
# 2. Embeddings (Ollama) + ChromaDB
# ------------------------------------------------------------------------------


class EmbeddingUnavailableError(RuntimeError):
    pass


def ollama_embedder(
    model: str = DEFAULT_EMBED_MODEL, base_url: str = OLLAMA_BASE_URL, timeout_s: int = 300
) -> Callable[[list[str], bool], list[list[float]]]:
    """Renvoie une fonction (textes, est_requete) -> vecteurs, servie par Ollama en local."""
    q_prefix, d_prefix = next((p for m, p in EMBED_PREFIXES.items() if model.startswith(m)), ("", ""))

    def embed(texts: list[str], is_query: bool = False) -> list[list[float]]:
        prefix = q_prefix if is_query else d_prefix
        body = json.dumps({"model": model, "input": [prefix + t for t in texts]}).encode("utf-8")
        req = urllib.request.Request(
            f"{base_url}/api/embed",
            data=body,
            headers={"Content-Type": "application/json", "User-Agent": "TourismCopilot"},
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                return json.loads(resp.read().decode("utf-8"))["embeddings"]
        except Exception as exc:
            raise EmbeddingUnavailableError(
                f"Modèle d'embeddings '{model}' indisponible via Ollama ({exc}). "
                f"Installez-le avec : ollama pull {model}"
            ) from exc

    embed.model_name = model
    return embed


class ChromaRetriever:
    """Index vectoriel persistant. Réindexe automatiquement si le corpus ou le modèle change."""

    name = "embeddings"

    def __init__(self, chunks: Sequence[Chunk], embed: Callable, index_dir: Path = INDEX_DIR, batch_size: int = 16):
        try:
            import chromadb
        except ImportError as exc:
            raise EmbeddingUnavailableError("ChromaDB non installé : python -m pip install chromadb") from exc
        self.chunks = {c.id: c for c in chunks}
        self.embed = embed
        self._query_cache: dict[str, list[list[float]]] = {}
        model = getattr(embed, "model_name", "inconnu")
        self.client = chromadb.PersistentClient(path=str(index_dir))
        collection_name = "onmt_" + "".join(ch if ch.isalnum() else "_" for ch in model)[:50]
        fingerprint = corpus_fingerprint(list(chunks))
        self.collection = self.client.get_or_create_collection(collection_name, metadata={"hnsw:space": "cosine"})
        if (self.collection.metadata or {}).get("fingerprint") != fingerprint or self.collection.count() != len(chunks):
            self._reindex(list(chunks), collection_name, fingerprint, batch_size)

    def _reindex(self, chunks: list[Chunk], name: str, fingerprint: str, batch_size: int):
        self.client.delete_collection(name)
        self.collection = self.client.create_collection(
            name, metadata={"hnsw:space": "cosine", "fingerprint": fingerprint}
        )
        for i in range(0, len(chunks), batch_size):
            batch = chunks[i : i + batch_size]
            self.collection.add(
                ids=[c.id for c in batch],
                documents=[c.text for c in batch],
                embeddings=self.embed([f"{c.title}\n{c.text}" for c in batch], False),
                metadatas=[{"kind": c.kind, "title": c.title, "source": c.source} for c in batch],
            )

    def search(self, query: str, k: int = 5, kinds: Sequence[str] | None = None) -> list[Hit]:
        where = {"kind": {"$in": list(kinds)}} if kinds else None
        if query not in self._query_cache:  # une question = un seul calcul de vecteur
            self._query_cache[query] = self.embed([query], True)
        res = self.collection.query(query_embeddings=self._query_cache[query], n_results=k, where=where)
        ids, dists = res["ids"][0], res["distances"][0]
        return [Hit(self.chunks[i], 1.0 - d, r) for r, (i, d) in enumerate(zip(ids, dists), 1)]


# ------------------------------------------------------------------------------
# 3. Hybride (Reciprocal Rank Fusion)
# ------------------------------------------------------------------------------


class HybridRetriever:
    """score(fiche) = Σ 1 / (60 + rang) sur les classements : récompense ce qui est bien
    classé par les deux méthodes, sans avoir à comparer des scores d'échelles différentes."""

    name = "hybride"

    def __init__(self, *retrievers, k_rrf: int = 60, depth: int = 20):
        self.retrievers, self.k_rrf, self.depth = retrievers, k_rrf, depth

    def search(self, query: str, k: int = 5, kinds: Sequence[str] | None = None) -> list[Hit]:
        scores: dict[str, float] = {}
        chunks: dict[str, Chunk] = {}
        for r in self.retrievers:
            for h in r.search(query, self.depth, kinds):
                scores[h.chunk.id] = scores.get(h.chunk.id, 0.0) + 1.0 / (self.k_rrf + h.rank)
                chunks[h.chunk.id] = h.chunk
        best = sorted(scores, key=scores.get, reverse=True)[:k]
        return [Hit(chunks[i], scores[i], r) for r, i in enumerate(best, 1)]


def get_retriever(mode: str = "hybride", chunks: Sequence[Chunk] | None = None, embed: Callable | None = None):
    """mode : 'bm25', 'embeddings' ou 'hybride'. Les deux derniers exigent ChromaDB et Ollama."""
    chunks = list(chunks) if chunks is not None else build_corpus()
    if mode == "bm25":
        return BM25Retriever(chunks)
    dense = ChromaRetriever(chunks, embed or ollama_embedder())
    return dense if mode == "embeddings" else HybridRetriever(BM25Retriever(chunks), dense)
