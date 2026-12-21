"""
Assistant documentaire (RAG) : répond aux questions sur les définitions, les règles
et le fonctionnement du copilote, en citant ses sources.

Étapes :
  1. Recherche : les k fiches les plus proches de la question (src/rag/retrievers.py).
  2. Génération : le LLM local reçoit UNIQUEMENT ces extraits numérotés et doit
     répondre à partir d'eux, en citant [1], [2]...
  3. Contrôle : si la réponse ne cite aucun extrait (ou cite un numéro qui n'existe
     pas), elle est remplacée par « information non trouvée ». On préfère ne pas
     répondre que répondre sans source (CPS §7.3, critère n°1).

Les questions chiffrées sur les données (« combien d'arrivées en 2023 ? ») relèvent
du Text-to-SQL, pas de cet assistant : la documentation ne contient pas les chiffres.

La réponse renvoie aussi les extraits utilisés (`contexts`) : c'est ce dont RAGAS
aura besoin pour juger la fidélité de la réponse à ses sources.
"""

import re
from typing import Any

NOT_FOUND = "Je ne trouve pas cette information dans la documentation du projet."

PROMPT = """Tu es l'assistant documentaire du Tourism Copilot de l'ONMT.
Réponds en français, en 1 à 4 phrases, UNIQUEMENT à partir des extraits ci-dessous.
Après chaque affirmation, cite l'extrait utilisé entre crochets, par exemple [1] ou [2].
Si les extraits ne contiennent pas la réponse, réponds exactement : {not_found}
N'invente ni chiffre, ni formule, ni règle.

### EXTRAITS
{extraits}

### QUESTION
{question}

### RÉPONSE
"""

CITATION_RE = re.compile(r"\[(\d+)\]")


class DocAssistant:
    def __init__(self, retriever=None, llm_client=None, k: int = 4):
        if retriever is None:
            from src.rag.retrievers import get_retriever

            retriever = get_retriever("embeddings")  # meilleure méthode mesurée sur la documentation
        if llm_client is None:
            from src.llm.client import get_llm_client

            llm_client = get_llm_client()
        self.retriever, self.llm, self.k = retriever, llm_client, k

    def build_prompt(self, question: str, hits) -> str:
        extraits = "\n\n".join(
            f"[{i}] {h.chunk.title} (source : {h.chunk.source})\n{h.chunk.text}" for i, h in enumerate(hits, 1)
        )
        return PROMPT.format(not_found=NOT_FOUND, extraits=extraits, question=question)

    def ask(self, question: str, kinds: list[str] | None = None) -> dict[str, Any]:
        hits = self.retriever.search(question, self.k, kinds)
        contexts = [h.chunk.text for h in hits]
        if not hits:
            return {
                "question": question,
                "answer": NOT_FOUND,
                "status": "NON_TROUVE",
                "sources": [],
                "contexts": [],
                "retrieved": [],
            }

        raw = self.llm.generate(self.build_prompt(question, hits)).strip()
        cited = sorted({int(n) for n in CITATION_RE.findall(raw)})
        valid = [n for n in cited if 1 <= n <= len(hits)]

        if NOT_FOUND.rstrip(".") in raw or not valid or len(valid) != len(cited):
            status, answer, sources = "NON_TROUVE", NOT_FOUND, []
            if cited and len(valid) != len(cited):
                status = "CITATION_INVALIDE"
        else:
            status, answer = "SUCCESS", raw
            sources = [
                {
                    "n": n,
                    "id": hits[n - 1].chunk.id,
                    "titre": hits[n - 1].chunk.title,
                    "source": hits[n - 1].chunk.source,
                }
                for n in valid
            ]
        return {
            "question": question,
            "answer": answer,
            "status": status,
            "sources": sources,
            "contexts": contexts,
            "retrieved": [h.chunk.id for h in hits],
            "raw": raw,
        }


def main(argv=None):
    import argparse
    import sys

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Poser une question à la documentation du copilote.")
    parser.add_argument("question")
    parser.add_argument("--mode", default="embeddings", choices=["bm25", "embeddings", "hybride"])
    args = parser.parse_args(argv)

    from src.rag.retrievers import get_retriever

    res = DocAssistant(get_retriever(args.mode)).ask(args.question)
    print(res["answer"])
    for s in res["sources"]:
        print(f"  [{s['n']}] {s['titre']} — {s['source']}")


if __name__ == "__main__":
    main()
