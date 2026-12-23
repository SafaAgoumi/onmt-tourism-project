# syntax=docker/dockerfile:1
# Tourism Copilot (ONMT, version pédagogique) : image reproductible
#
# Deux cibles :
#   runtime : le copilote et ses tests (léger)
#   eval    : + MLflow, ChromaDB, RAGAS, pytest, Ruff (évaluation IA)
#
# Le LLM (Ollama) n'est PAS dans l'image : il tourne sur la machine hôte, qui a
# déjà le modèle téléchargé ; le conteneur l'appelle via host.docker.internal.

FROM python:3.12-slim AS runtime

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_DEFAULT_TIMEOUT=120 \
    PIP_RETRIES=10 \
    PIP_RESUME_RETRIES=10
# Connexion lente : pip attend 120 s (au lieu de 15), réessaie 10 fois, et reprend un
# téléchargement coupé là où il s'était arrêté (pip >= 25.1, d'où la mise à jour ci-dessous).

WORKDIR /app

RUN --mount=type=cache,target=/root/.cache/pip pip install "pip>=25.1"

# Dépendances d'abord : cette couche reste en cache tant que requirements.txt ne change pas.
# Le cache pip (--mount=type=cache) garde les paquets déjà téléchargés d'une construction
# à l'autre, même après un échec : on ne retélécharge pas tout. Il n'entre pas dans l'image.
COPY requirements.txt .
RUN --mount=type=cache,target=/root/.cache/pip pip install -r requirements.txt

# Code, configuration, jeux d'évaluation et tests
COPY src/ src/
COPY app/ app/
COPY config/ config/
COPY eval/ eval/
COPY tests/ tests/
COPY performance/ performance/
COPY deploiement/ deploiement/
COPY monitoring/ monitoring/
COPY .github/workflows/ .github/workflows/
COPY data/synthetic/ data/synthetic/
# Documents lus par l'assistant documentaire (src/rag/corpus.py)
COPY docs/ docs/
COPY README.md .
COPY docker/entrypoint.sh /usr/local/bin/entrypoint.sh

# Utilisateur non privilégié (principe du moindre privilège)
RUN chmod +x /usr/local/bin/entrypoint.sh \
    && useradd --create-home --uid 1000 copilot \
    && chown -R copilot:copilot /app
USER copilot

ENTRYPOINT ["entrypoint.sh"]
CMD ["python", "-m", "unittest", "discover", "-s", "tests", "-t", "."]


FROM runtime AS eval
USER root
COPY requirements-eval.txt .
RUN --mount=type=cache,target=/root/.cache/pip pip install -r requirements-eval.txt
USER copilot
CMD ["python", "eval/run_e2e_eval.py"]
