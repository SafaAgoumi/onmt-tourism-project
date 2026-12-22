"""
API HTTP du copilote (FastAPI).

Lancer :   uvicorn src.api.main:app --port 8000
Documentation interactive : http://localhost:8000/docs

Points d'entrée
---------------
- GET  /sante     sans jeton : l'entrepôt et le LLM local sont-ils prêts ?
- GET  /metrics   sans jeton : mesures de fonctionnement pour Prometheus, totaux seulement
                  (src/api/metriques.py)
- GET  /moi       le profil associé au jeton (rôle, région, tables accessibles)
- POST /question  une question en français -> réponse sourcée, ou refus expliqué
- POST /analyse   analyse approfondie : la question est répartie entre experts métier
                  (marchés, saisonnalité, budget/ROI) puis synthétisée pour un comité de
                  direction, chiffres vérifiés (src/agents, orchestration LangGraph)
- GET  /alertes   les alertes du monitoring, limitées au périmètre du profil
- GET  /rapport   note de conjoncture PDF de l'année, dans le périmètre du profil
                  (src/reports : chiffres par les formules validées, aucun texte du LLM)
- GET  /historique             ses propres échanges (question, statut, aperçu), du plus récent
- GET  /historique/{id}        un échange complet, réponse telle qu'elle a été livrée
- GET  /historique/verification  la chaîne d'audit est-elle intacte ?
- GET  /app/      l'interface de conversation (dossier app/ : HTML, CSS, JS sans
                  ressource externe) ; « / » y redirige

Choix expliqués
---------------
- Le profil vient du jeton (src/api/auth.py), jamais du corps de la requête.
- Le copilote ne traite qu'UNE question à la fois : sur un processeur sans carte
  graphique, deux générations en parallèle ne vont pas plus vite et doublent la mémoire.
  Les questions suivantes attendent leur tour ; au-delà de API_QUEUE_TIMEOUT secondes
  d'attente, l'API répond 503 avec « Retry-After » au lieu de bloquer indéfiniment.
- Les fonctions de traitement sont synchrones (`def`) : FastAPI les exécute dans un fil
  séparé, le serveur reste joignable (/sante) pendant qu'une question est calculée.
- Chaque question a un budget de temps (API_QUESTION_TIMEOUT, 90 s par défaut) : au-delà,
  le copilote s'arrête et répond « DELAI_DEPASSE » au lieu d'occuper la file plusieurs
  minutes (src/llm/deadline.py). Les questions de la couche KPI prennent ~15-20 s.
- Au démarrage, le modèle est chargé en mémoire puis une question de préchauffage est
  posée (profil « prechauffage », visible dans l'audit) ; API_PRECHARGER=0 pour
  désactiver. Le modèle reste chargé API_KEEP_ALIVE (30 min par défaut) après la
  dernière question : la première vraie question ne paie pas ces coûts.
- Chaque refus d'authentification est écrit dans le journal d'audit.
- Historique : chaque échange (question + réponse livrée) est une entrée du journal
  d'audit (ECHANGE_QUESTION / ECHANGE_ANALYSE), réponse comprise dans le hachage chaîné.
  On ne lit que ses propres échanges ; rien ne peut être modifié ni effacé.
"""

import json
import os
import threading
import time
from collections.abc import Callable
from contextlib import asynccontextmanager, nullcontext
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import RedirectResponse, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from src.api.auth import TokenStore
from src.api.metriques import Metriques
from src.audit.audit_logger import AuditLogger
from src.llm.client import LLMUnavailableError, get_llm_client
from src.llm.deadline import DeadlineLLM, QuestionTimeout
from src.security.rbac import UserContext

APP_DIR = Path(__file__).resolve().parent.parent.parent / "app"
# En-têtes de l'interface : la page ne charge que ses propres fichiers (aucun script
# injecté ne peut s'exécuter ni envoyer de données ailleurs) et ne peut pas être
# affichée dans le cadre d'un autre site.
UI_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}
# Commit déployé (fichier écrit par le pipeline) : les tests de fumée savent ainsi quelle
# version répond. Absent sur un poste de travail.
VERSION_FILE = APP_DIR.parent / "VERSION"
VERSION = VERSION_FILE.read_text(encoding="utf-8").strip() if VERSION_FILE.exists() else "locale"
MAX_ROWS = int(os.getenv("API_MAX_ROWS", "500"))
QUEUE_TIMEOUT_S = float(os.getenv("API_QUEUE_TIMEOUT", "180"))
QUESTION_TIMEOUT_S = float(os.getenv("API_QUESTION_TIMEOUT", "90"))
ANALYSE_TIMEOUT_S = float(os.getenv("API_ANALYSE_TIMEOUT", "150"))  # 2 appels au modèle, ~40-60 s
KEEP_ALIVE = os.getenv("API_KEEP_ALIVE", "30m")
PRELOAD = os.getenv("API_PRECHARGER", "1") != "0"
WARMUP_QUESTION = "Quel est le nombre total d'arrivées touristiques en 2023 ?"


class Question(BaseModel):
    question: str = Field(
        min_length=3, max_length=500, examples=["Combien de touristes français sont arrivés en 2023 ?"]
    )


class Reponse(BaseModel):
    status: str = Field(description="SUCCESS, REFUS, BLOCKED_RBAC, ERROR ou DELAI_DEPASSE")
    answer: str | None = None
    answer_detail: str | None = None
    refusal_reason: str | None = None
    refusal_layer: str | None = None
    sql: str | None = None
    colonnes: list[str] = []
    data: list[list[Any]] = []
    lignes_total: int = 0
    tronque: bool = False
    sources: dict[str, Any] | None = None
    indicateur: dict[str, Any] | None = None
    raisonnement: list[dict[str, str]] = []
    traduction: dict[str, Any] | None = Field(
        None, description="question en darija : la question comprise " "en français et la correspondance des mots"
    )
    attente_s: float = Field(description="temps passé à attendre son tour (file)")
    duree_s: float = Field(description="temps de traitement par le copilote")
    echange_id: int | None = Field(None, description="numéro de l'échange dans le journal d'audit")


class Analyse(BaseModel):
    status: str = Field(description="SUCCESS, AUCUN_RESULTAT ou HORS_CHAMP")
    answer: str | None = Field(None, description="synthèse pour le comité de direction")
    plan: dict[str, Any] | None = Field(None, description="périmètre et experts retenus, par qui")
    experts: list[dict[str, Any]] = Field([], description="constats de chaque expert, formules et SQL")
    synthese: dict[str, Any] | None = Field(None, description="rédigée par le modèle ou par règles")
    raisonnement: list[dict[str, str]] = []
    traduction: dict[str, Any] | None = None
    attente_s: float = 0
    duree_s: float = 0
    echange_id: int | None = None


def create_app(
    pipeline=None,
    llm_client=None,
    tokens: TokenStore | None = None,
    audit: AuditLogger | None = None,
    alerts_provider: Callable[[], list] | None = None,
    queue_timeout_s: float = QUEUE_TIMEOUT_S,
    question_timeout_s: float = QUESTION_TIMEOUT_S,
    preload: bool | None = None,
    orchestrateur=None,
    analyse_timeout_s: float = ANALYSE_TIMEOUT_S,
) -> FastAPI:
    """Fabrique de l'application. Les tests injectent un pipeline et des jetons de test ;
    en production le pipeline est construit à la première question, et le modèle est
    préchargé en tâche de fond au démarrage (sans bloquer le démarrage)."""
    if preload is None:
        preload = PRELOAD and pipeline is None and llm_client is None

    @asynccontextmanager
    async def lifespan(_app):
        if preload:
            threading.Thread(target=preload_model, daemon=True).start()
        yield

    app = FastAPI(
        title="Copilote ONMT (version pédagogique)",
        version="0.1.0",
        lifespan=lifespan,
        description="Questions en français sur les données touristiques, "
        "réponses sourcées, contrôle d'accès par profil.",
    )
    metriques = app.state.metriques = Metriques(app)
    store = tokens if tokens is not None else TokenStore.load()
    audit_log = audit or AuditLogger()
    bearer = HTTPBearer(auto_error=False)
    copilot_turn = threading.Semaphore(1)  # une question à la fois
    build_lock = threading.Lock()
    report_lock = threading.Lock()  # matplotlib (pyplot) n'est pas sûr entre fils
    state: dict[str, Any] = {
        "pipeline": pipeline,
        "llm": llm_client,
        "alerts": None,
        "rbac": None,
        "orchestrateur": orchestrateur,
        "prechargement": {"etat": "desactive"},
    }

    # -- construction paresseuse -------------------------------------------------
    def get_llm():
        with build_lock:
            if state["llm"] is None:
                client = get_llm_client()  # LLMUnavailableError si Ollama absent
                if hasattr(client, "keep_alive"):
                    client.keep_alive = KEEP_ALIVE  # garder le modèle chargé
                state["llm"] = DeadlineLLM(client)  # budget de temps par question
            return state["llm"]

    def preload_model():
        """1. Charger le modèle en mémoire. 2. Poser une question de préchauffage : la
        première question paie aussi la lecture du long prompt de la couche KPI (Ollama
        la garde ensuite en cache) et le chargement des catalogues côté Python. Mesuré :
        > 45 s pour la 1re question sans préchauffage, 13 à 22 s ensuite."""
        state["prechargement"] = {"etat": "en cours"}
        try:
            llm = get_llm()
            loading = llm.preload() if callable(getattr(llm, "preload", None)) else 0.0
            info = {"etat": "fait", "chargement_s": round(loading, 1)}
            state["prechargement"] = {**info, "etat": "en cours"}
            start = time.perf_counter()
            with copilot_turn:  # les vraies questions attendent
                get_pipeline().ask(WARMUP_QUESTION, UserContext("prechauffage", "Direction"))
            state["prechargement"] = {**info, "prechauffage_s": round(time.perf_counter() - start, 1)}
        except Exception as e:  # noqa: BLE001 — affiché dans /sante
            state["prechargement"] = {"etat": "echec", "erreur": f"{type(e).__name__} : {e}"}

    def get_pipeline():
        if state["pipeline"] is None:
            llm = get_llm()
            with build_lock:
                if state["pipeline"] is None:
                    from src.llm.text2sql import Text2SQLPipeline

                    state["pipeline"] = Text2SQLPipeline(llm_client=llm, audit_logger=audit_log)
        return state["pipeline"]

    def get_orchestrateur():
        if state["orchestrateur"] is None:
            llm, rbac = get_llm(), get_rbac()
            with build_lock:
                if state["orchestrateur"] is None:
                    from src.agents.orchestrator import Orchestrateur

                    state["orchestrateur"] = Orchestrateur(llm=llm, rbac=rbac, audit=audit_log)
        return state["orchestrateur"]

    def get_alerts() -> list:
        with build_lock:
            if state["alerts"] is None:
                if alerts_provider is not None:
                    state["alerts"] = alerts_provider()
                else:
                    from src.monitoring.alerts import detect_alerts

                    state["alerts"] = detect_alerts()
            return state["alerts"]

    def get_rbac():
        if state["pipeline"] is not None:
            return state["pipeline"].rbac
        with build_lock:
            if state["rbac"] is None:
                from src.security.rbac import RBACEngine

                state["rbac"] = RBACEngine()
            return state["rbac"]

    # -- authentification --------------------------------------------------------
    def current_user(
        request: Request, cred: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]
    ) -> UserContext:
        user = store.authenticate(cred.credentials) if cred else None
        if user is None:
            metriques.auth_refusees.inc()
            audit_log.log_event(
                "inconnu",
                "aucun",
                "AUTH_REFUSEE",
                "REFUS",
                details={"chemin": request.url.path, "motif": "jeton absent" if cred is None else "jeton inconnu"},
            )
            raise HTTPException(401, "Jeton absent ou invalide.", headers={"WWW-Authenticate": "Bearer"})
        return user

    CurrentUser = Annotated[UserContext, Depends(current_user)]

    def timeout_response(question: str, user: UserContext) -> dict[str, Any]:
        audit_log.log_event(
            user.user_id,
            user.role,
            "DELAI_DEPASSE",
            "DELAI",
            region_id=user.region_id,
            prompt_text=question,
            details={"budget_s": question_timeout_s},
        )
        return {
            "status": "DELAI_DEPASSE",
            "answer": (
                f"La question a dépassé le temps maximal ({question_timeout_s:g} s) et a "
                "été arrêtée. Elle demande sans doute un calcul que le copilote ne "
                "connaît pas comme indicateur : reformulez-la plus simplement ou "
                "découpez-la en plusieurs questions."
            ),
            "data": [],
        }

    def tracer_echange(action: str, question: str, user: UserContext, reponse: dict[str, Any]) -> int:
        """Écrit l'échange (question + réponse livrée) dans le journal d'audit : c'est ce
        que l'historique relit. La réponse est scellée par le hachage chaîné."""
        return audit_log.log_event(
            user.user_id,
            user.role,
            action,
            reponse.get("status") or "INCONNU",
            region_id=user.region_id,
            prompt_text=question,
            sql_query=reponse.get("sql"),
            reponse=reponse,
        )

    def entete_echange(row: dict[str, Any]) -> dict[str, Any]:
        rep = json.loads(row["reponse"]) if row.get("reponse") else {}
        apercu = rep.get("answer") or ""
        return {
            "id": row["id"],
            "date": row["timestamp"],
            "type": "analyse" if row["action_type"] == "ECHANGE_ANALYSE" else "question",
            "question": row["prompt_text"],
            "statut": row["status"],
            "apercu": apercu[:220] + ("…" if len(apercu) > 220 else ""),
            "lignes": rep.get("lignes_total"),
            "duree_s": rep.get("duree_s"),
        }

    # -- points d'entrée ---------------------------------------------------------
    @app.get("/sante", summary="État du service (sans jeton)")
    def sante():
        from src.llm.text2sql import DEFAULT_DB_PATH

        try:
            llm = get_llm()
            llm_ok = getattr(llm, "is_available", lambda: True)()
            llm_info = {"pret": llm_ok, "modele": getattr(llm, "model", type(llm).__name__)}
        except LLMUnavailableError as e:
            llm_info = {"pret": False, "erreur": str(e)}
        entrepot = DEFAULT_DB_PATH.exists()
        return {
            "version": VERSION,
            "demonstration": llm_info["pret"] and getattr(llm, "demonstration", False),
            "statut": "ok" if entrepot and llm_info["pret"] else "degrade",
            "entrepot": entrepot,
            "llm": llm_info,
            "prechargement": state["prechargement"],
            "delai_question_s": question_timeout_s,
            "utilisateurs_configures": len(store.users),
        }

    @app.get("/moi", summary="Profil associé au jeton")
    def moi(user: CurrentUser):
        return {
            "user_id": user.user_id,
            "role": user.role,
            "region_id": user.region_id,
            "tables": sorted(get_rbac().allowed_tables(user)),
        }

    @app.post("/question", response_model=Reponse, summary="Poser une question")
    def question(body: Question, user: CurrentUser):
        start = time.perf_counter()
        try:
            pipe = get_pipeline()
        except LLMUnavailableError as e:
            raise HTTPException(503, f"LLM local indisponible : {e}") from e
        if not copilot_turn.acquire(timeout=queue_timeout_s):
            raise HTTPException(503, "Copilote occupé : réessayez dans un instant.", headers={"Retry-After": "30"})
        waited = time.perf_counter() - start
        start = time.perf_counter()
        budget = getattr(getattr(pipe, "llm", None), "budget", None)
        try:
            with budget(question_timeout_s) if budget else nullcontext():
                res = pipe.ask(body.question, user)
        except QuestionTimeout:
            res = timeout_response(body.question, user)
        except LLMUnavailableError as e:  # Ollama arrêté en cours de route
            raise HTTPException(503, f"LLM local indisponible : {e}") from e
        finally:
            copilot_turn.release()
        rows = res.get("data") or []
        out = {k: res.get(k) for k in Reponse.model_fields if k in res}
        out.update(
            data=[list(r) for r in rows[:MAX_ROWS]],
            lignes_total=len(rows),
            tronque=len(rows) > MAX_ROWS,
            attente_s=round(waited, 3),
            duree_s=round(time.perf_counter() - start, 3),
        )
        out = jsonable_encoder(out)
        metriques.compter("question", out)
        out["echange_id"] = tracer_echange("ECHANGE_QUESTION", body.question, user, out)
        return out

    @app.post("/analyse", response_model=Analyse, summary="Analyse approfondie (experts + synthèse)")
    def analyse(body: Question, user: CurrentUser):
        start = time.perf_counter()
        try:
            orch = get_orchestrateur()
        except LLMUnavailableError as e:
            raise HTTPException(503, f"LLM local indisponible : {e}") from e
        if not copilot_turn.acquire(timeout=queue_timeout_s):
            raise HTTPException(503, "Copilote occupé : réessayez dans un instant.", headers={"Retry-After": "30"})
        waited = time.perf_counter() - start
        budget = getattr(orch.llm, "budget", None)
        try:
            # Au-delà du budget, le modèle s'arrête et l'analyse se termine par règles :
            # les chiffres des experts restent livrés (pas de DELAI_DEPASSE ici).
            with budget(analyse_timeout_s) if budget else nullcontext():
                res = orch.analyser(body.question, user)
        finally:
            copilot_turn.release()
        res["attente_s"] = round(waited, 3)
        res = jsonable_encoder(res)
        metriques.compter("analyse", res)
        res["echange_id"] = tracer_echange("ECHANGE_ANALYSE", body.question, user, res)
        return res

    def note_builder():
        from src.reports.note import NoteBuilder

        return NoteBuilder(rbac=get_rbac(), audit=audit_log, alerts_provider=get_alerts)

    @app.get("/rapport/annees", summary="Années pour lesquelles une note peut être produite")
    def rapport_annees(user: CurrentUser):
        years = note_builder().available_years()
        return {"annees": [y for y in years if y - 1 in years]}

    @app.get(
        "/rapport",
        summary="Note de conjoncture PDF (périmètre du profil)",
        response_class=Response,
        responses={200: {"content": {"application/pdf": {}}}},
    )
    def rapport(user: CurrentUser, annee: Annotated[int, Query(ge=2000, le=2100)]):
        from src.reports.note import NoteError
        from src.reports.pdf import render_pdf

        try:
            with report_lock:
                note = note_builder().build(user, annee)
                pdf = render_pdf(note)
        except NoteError as e:
            raise HTTPException(422, str(e)) from e
        perimetre = user.region_id or "national"
        return Response(
            pdf,
            media_type="application/pdf",
            headers={
                "Content-Disposition": f'attachment; filename="note_conjoncture_{annee}_{perimetre}.pdf"',
                "Cache-Control": "no-store",
            },
        )

    @app.get("/alertes", summary="Alertes du monitoring dans le périmètre du profil")
    def alertes(
        user: CurrentUser,
        severite: Literal["critique", "élevée", "modérée"] | None = None,
        limite: Annotated[int, Query(ge=1, le=500)] = 50,
    ):
        from src.monitoring.alerts import deliver

        visibles = deliver(get_alerts(), user, get_rbac(), audit_log)
        if severite:
            visibles = [a for a in visibles if a.severite == severite]
        return jsonable_encoder({"nombre": len(visibles), "alertes": [a.as_dict() for a in visibles[:limite]]})

    # -- historique des échanges (lecture seule, ses propres échanges) ----------------
    @app.get("/historique", summary="Mes échanges, du plus récent au plus ancien")
    def historique(
        user: CurrentUser,
        limite: Annotated[int, Query(ge=1, le=100)] = 30,
        avant: Annotated[int | None, Query(ge=1, description="continuer avant cet échange")] = None,
    ):
        rows = audit_log.historique(user.user_id, limite, avant)
        return {"echanges": [entete_echange(r) for r in rows], "suite": rows[-1]["id"] if len(rows) == limite else None}

    @app.get("/historique/verification", summary="La chaîne d'audit est-elle intacte ?")
    def historique_verification(user: CurrentUser):
        v = audit_log.verify_integrity()
        return {"valide": v["valid"], "entrees": v.get("count")}

    @app.get("/historique/{entry_id}", summary="Un de mes échanges, tel qu'il a été livré")
    def historique_echange(entry_id: int, user: CurrentUser):
        row = audit_log.echange(user.user_id, entry_id)
        if row is None:  # inexistant ou à quelqu'un d'autre : même réponse
            raise HTTPException(404, "Échange introuvable.")
        return {
            **entete_echange(row),
            "empreinte": row["curr_hash"],
            "reponse": json.loads(row["reponse"]) if row["reponse"] else None,
        }

    # -- interface ----------------------------------------------------------------
    if APP_DIR.is_dir():
        app.mount("/app", StaticFiles(directory=APP_DIR, html=True), name="interface")

        @app.get("/", include_in_schema=False)
        def accueil():
            return RedirectResponse("/app/")

        @app.middleware("http")
        async def ui_headers(request: Request, call_next):
            response = await call_next(request)
            if request.url.path.startswith("/app"):
                response.headers.update(UI_HEADERS)
            return response

    return app


app = create_app()
