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
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Dépendances d'abord : cette couche reste en cache tant que requirements.txt ne change pas
COPY requirements.txt .
RUN pip install -r requirements.txt

# Code, configuration, jeux d'évaluation et tests
COPY src/ src/
COPY app/ app/
COPY config/ config/
COPY eval/ eval/
COPY tests/ tests/
COPY data/synthetic/ data/synthetic/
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
RUN pip install -r requirements-eval.txt
USER copilot
CMD ["python", "eval/run_e2e_eval.py"]
