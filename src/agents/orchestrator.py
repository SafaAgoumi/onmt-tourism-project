"""
Analyse approfondie : une question complexe découpée entre experts métier (LangGraph).

    « Comment se porte le marché allemand en 2023 et nos campagnes y sont-elles rentables ? »

            ┌────────────┐   Send   ┌──────────────────┐
    START → │ planifier  │ ───────► │ expert: marches  │ ──┐
            │ (modèle +  │ ───────► │ expert: saison.  │ ──┼─► comex ─► verifier ─► END
            │  règles)   │ ───────► │ expert: budget   │ ──┘   (modèle)   (règles)
            └────────────┘          └──────────────────┘

1. planifier : trouve le périmètre (année, marché, région) de façon déterministe, puis
   choisit les experts. Le modèle propose (sortie JSON contrainte à la liste des experts),
   des règles complètent (« campagne » -> budget) et retirent les experts dont les
   données sont interdites au profil. Sans modèle : les règles seules.
2. experts (src/agents/experts.py), en parallèle : chiffres par les mesures validées,
   exécutés par le RBAC dans le bac à sable du profil, tracés dans l'audit.
3. comex : le modèle rédige 3 à 5 phrases pour un comité de direction, à partir des
   SEULS faits des experts.
4. verifier : chaque nombre de la synthèse doit se retrouver (à l'arrondi près) dans les
   faits. Sinon le texte du modèle est écarté et remplacé par une synthèse par règles :
   un petit modèle qui invente un chiffre ne doit jamais atteindre un comité de direction.

Le modèle ne touche donc jamais aux données : il choisit et il rédige, sous contrôle.
"""

from __future__ import annotations

import math
import operator
import re
import time
from typing import Annotated, Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from src.agents.experts import EXPERTS, Contexte, Perimetre
from src.llm.deadline import QuestionTimeout
from src.security.rbac import RBACEngine, UserContext
from src.semantic.catalog import get_catalog, normalize
from src.semantic.darija import traduire as traduire_darija
from src.semantic.entity_linker import link_entities
from src.semantic.metrics import MetricCompiler


class AnalyseError(ValueError):
    """Question hors du champ de l'analyse (année sans données...)."""


# Mots qui appellent un expert, même si le modèle l'a oublié (question normalisée).
MOTS_EXPERTS = {
    "marches": (
        "marche",
        "marches",
        "pays",
        "emetteur",
        "emetteurs",
        "nationalite",
        "clientele",
        "provenance",
        "touristes",
        "arrivees",
        "part de marche",
    ),
    "saisonnalite": (
        "saison",
        "saisonnalite",
        "saisonnier",
        "mois",
        "mensuel",
        "pic",
        "creux",
        "ete",
        "hiver",
        "printemps",
        "automne",
        "occupation",
        "basse saison",
        "haute saison",
    ),
    "budget": (
        "budget",
        "budgets",
        "campagne",
        "campagnes",
        "roi",
        "rentable",
        "rentabilite",
        "depense",
        "depenses",
        "investissement",
        "marketing",
        "promotion",
        "cout",
        "couts",
        "conversions",
        "retombees",
    ),
}

DESCRIPTIONS = {
    "marches": "marchés émetteurs : arrivées par pays, parts de marché, progression",
    "saisonnalite": "saisonnalité : profil mensuel des arrivées, pic, creux, occupation hôtelière",
    "budget": "budget et ROI : campagnes marketing, retombées, ROI, exécution du budget",
}

PROMPT_PLAN = """Tu répartis une question entre des experts du tourisme marocain.
Experts disponibles :
{experts}

Question : {question}

Réponds en JSON : la liste des experts utiles (1 à 3) et une raison courte en français."""

PROMPT_COMEX = """Tu es le secrétaire du comité de direction de l'Office National Marocain du Tourisme.
Rédige une synthèse de 3 à 5 phrases, en français, qui répond à la question en t'appuyant
UNIQUEMENT sur les faits ci-dessous. Recopie les chiffres EXACTEMENT comme ils sont écrits ;
n'invente aucun chiffre, aucun pourcentage, aucune cause. Pas de titre, pas de liste.

Question : {question}
Périmètre : {perimetre}

Faits établis par les experts :
{faits}

Synthèse :"""


# ------------------------------------------------------------------------------
# Vérification des nombres
# ------------------------------------------------------------------------------
_NOMBRE = re.compile(
    r"(?<![\w,.])(\d{1,3}(?:[ \u00a0\u202f]\d{3})+|\d+)(?:[,.](\d+))?" r"(?:\s*(milliards?|millions?|Md|M)\b)?"
)
_ECHELLE = {"milliard": 1e9, "milliards": 1e9, "md": 1e9, "million": 1e6, "millions": 1e6, "m": 1e6}


def nombres(texte: str) -> list[tuple[str, float, float]]:
    """(tel qu'écrit, valeur, demi-unité du dernier chiffre écrit) ; « 11,7 millions »
    -> (…, 11 700 000, 50 000) : un chiffre arrondi correctement reste vérifiable."""
    out = []
    for m in _NOMBRE.finditer(texte):
        entier = re.sub(r"\D", "", m.group(1))
        dec = m.group(2) or ""
        echelle = _ECHELLE.get((m.group(3) or "").lower(), 1.0)
        valeur = float(f"{entier}.{dec}" if dec else entier) * echelle
        out.append((m.group(0).strip(), valeur, 0.5 * 10 ** -len(dec) * echelle))
    return out


def verifier_chiffres(texte: str, faits: list[str]) -> list[str]:
    """Nombres de `texte` introuvables dans `faits` (liste vide = synthèse fidèle).
    Tolérés : les petits entiers (« les 3 marchés », « 1er »). Limite connue : le SENS
    n'est pas vérifié (« hausse » écrit pour une baisse) ; la synthèse l'affiche."""
    connus = [v for f in faits for _, v, _ in nombres(f)]
    inconnus = []
    for ecrit, v, tol in nombres(texte):
        if v.is_integer() and v <= 12 and math.isclose(tol, 0.5):
            continue
        if not any(abs(v - c) <= tol + 1e-9 for c in connus):
            inconnus.append(ecrit)
    return inconnus


# ------------------------------------------------------------------------------
# État du graphe
# ------------------------------------------------------------------------------
class EtatAnalyse(TypedDict, total=False):
    question: str
    user: UserContext
    perimetre: Perimetre
    plan: dict[str, Any]
    rapports: Annotated[list[dict[str, Any]], operator.add]  # chaque expert ajoute le sien
    brouillon: dict[str, Any]
    synthese: dict[str, Any]
    etapes: Annotated[list[dict[str, Any]], operator.add]  # le raisonnement affiché


def _etape(titre: str, detail: str, resultat: str = "OK") -> dict[str, str]:
    """Même forme que le raisonnement de /question : l'interface les affiche pareil."""
    return {"etape": titre, "resultat": resultat, "detail": detail}


class Orchestrateur:
    def __init__(
        self,
        llm=None,
        rbac: RBACEngine | None = None,
        audit=None,
        compiler: MetricCompiler | None = None,
        years: list[int] | None = None,
    ):
        from src.audit.audit_logger import AuditLogger

        self.llm = llm
        self.rbac = rbac or RBACEngine()
        self.audit = audit or AuditLogger()
        self.compiler = compiler or MetricCompiler()
        self._years = years
        self.graphe = self._construire()

    # -- années disponibles ------------------------------------------------------
    @property
    def years(self) -> list[int]:
        if self._years is None:
            from src.reports.note import NoteBuilder

            self._years = NoteBuilder(
                rbac=self.rbac, audit=self.audit, compiler=self.compiler, db_path=self.rbac.db_path
            ).available_years()
        return self._years

    # -- 1. planifier ------------------------------------------------------------
    def perimetre(self, question: str, user: UserContext) -> Perimetre:
        mentionnees = sorted({int(y) for y in re.findall(r"\b(20\d{2})\b", question)})
        if mentionnees:
            annee = mentionnees[-1]
            if annee not in self.years:
                raise AnalyseError(
                    f"Pas de données pour {annee} (années disponibles : " f"{', '.join(map(str, self.years))})."
                )
        else:
            annee = max(y for y in self.years if y - 1 in self.years)
        p = Perimetre(annee)
        cat = get_catalog(str(self.rbac.db_path))
        for h in link_entities(question, cat):
            if h.column == "market_id" and not p.marche:
                p.marche, p.marche_libelle = h.value, h.label
            elif h.column == "region_id" and not p.region:
                p.region, p.region_libelle = h.value, h.label
        if user.role == "Regional" and not p.region:  # un délégué : sa région par défaut
            p.region, p.region_libelle = user.region_id, cat.region_labels.get(user.region_id, user.region_id)
        return p

    def choisir_experts(self, question: str) -> tuple[list[str], str, str]:
        """(experts, source, raison) — le modèle propose, les règles complètent."""
        q = normalize(question)
        regles = [nom for nom, mots in MOTS_EXPERTS.items() if any(re.search(rf"\b{m}\b", q) for m in mots)]
        choix, source, raison = [], "regles", "mots-clés de la question"
        if self.llm is not None and callable(getattr(self.llm, "generate_json", None)):
            schema = {
                "type": "object",
                "required": ["experts", "raison"],
                "properties": {
                    "experts": {"type": "array", "items": {"type": "string", "enum": list(EXPERTS)}},
                    "raison": {"type": "string"},
                },
            }
            try:
                rep = self.llm.generate_json(
                    PROMPT_PLAN.format(
                        experts="\n".join(f"- {k} : {v}" for k, v in DESCRIPTIONS.items()), question=question
                    ),
                    schema,
                )
                choix = [e for e in dict.fromkeys(rep.get("experts") or []) if e in EXPERTS]
                if choix:
                    source, raison = "modele", str(rep.get("raison") or "")[:300]
            except QuestionTimeout:
                raison = "modèle trop lent : choix par mots-clés"
            except Exception as e:  # noqa: BLE001 — repli sur les règles
                raison = f"modèle indisponible ({type(e).__name__}) : choix par mots-clés"
        ajoutes = [e for e in regles if e not in choix]
        experts = [e for e in EXPERTS if e in choix or e in ajoutes] or list(EXPERTS)
        if source == "modele" and ajoutes:
            raison += f" (ajouté par les règles : {', '.join(ajoutes)})"
        return experts, source, raison

    def _planifier(self, etat: EtatAnalyse) -> dict[str, Any]:
        question, user = etat["question"], etat["user"]
        p = self.perimetre(question, user)
        experts, source, raison = self.choisir_experts(question)
        ctx = Contexte(user, self.rbac, self.audit, self.compiler, question)
        ecartes = [e for e in experts if not any(ctx.allowed(m) for m in EXPERTS[e].mesures_requises)]
        retenus = [e for e in experts if e not in ecartes]
        self.rbac.sandbox_connection(user).close()  # construit le bac à sable avant le travail en parallèle
        plan = {
            "experts": retenus,
            "ecartes": ecartes,
            "source": source,
            "raison": raison,
            "perimetre": p.libelle(),
            "annee": p.annee,
            "marche": p.marche,
            "region": p.region,
        }
        etapes = [
            _etape("Périmètre", p.libelle()),
            _etape(
                "Plan",
                f"{', '.join(EXPERTS[e].titre for e in retenus) or 'aucun expert'} "
                f"— {'choisi par le modèle' if source == 'modele' else 'choisi par les règles'}"
                f" ({raison})",
                "OK" if retenus else "REFUS",
            ),
        ]
        if ecartes:
            etapes.append(
                _etape(
                    "Experts écartés",
                    ", ".join(EXPERTS[e].titre for e in ecartes) + " : données hors du périmètre de votre profil",
                    "ÉCARTÉ",
                )
            )
        return {"perimetre": p, "plan": plan, "etapes": etapes}

    def _repartir(self, etat: EtatAnalyse):
        experts = etat["plan"]["experts"]
        if not experts:
            return "comex"
        return [
            Send(
                "expert", {"nom": e, "question": etat["question"], "user": etat["user"], "perimetre": etat["perimetre"]}
            )
            for e in experts
        ]

    # -- 2. experts ------------------------------------------------------------------
    def _expert(self, tache: dict[str, Any]) -> dict[str, Any]:
        expert = EXPERTS[tache["nom"]]
        ctx = Contexte(tache["user"], self.rbac, self.audit, self.compiler, tache["question"])
        start = time.perf_counter()
        rapport = expert.analyser(tache["perimetre"], ctx).as_dict()
        rapport["duree_s"] = round(time.perf_counter() - start, 2)
        detail = rapport["refus"] or f"{len(rapport['faits'])} constat(s) en {rapport['duree_s']} s"
        return {
            "rapports": [rapport],
            "etapes": [_etape(f"Expert {expert.titre}", detail, "REFUS" if rapport["refus"] else "OK")],
        }

    # -- 3. comex ----------------------------------------------------------------------
    def _rapports_ordonnes(self, etat: EtatAnalyse) -> list[dict[str, Any]]:
        ordre = list(EXPERTS)
        return sorted(etat.get("rapports") or [], key=lambda r: ordre.index(r["expert"]))

    def _comex(self, etat: EtatAnalyse) -> dict[str, Any]:
        faits = [f["texte"] for r in self._rapports_ordonnes(etat) for f in r["faits"]]
        if not faits:
            return {"brouillon": {"texte": None, "motif": "aucun fait"}}
        if self.llm is None:
            return {"brouillon": {"texte": None, "motif": "pas de modèle"}}
        prompt = PROMPT_COMEX.format(
            question=etat["question"], perimetre=etat["perimetre"].libelle(), faits="\n".join(f"- {f}" for f in faits)
        )
        start = time.perf_counter()
        try:
            texte = (self.llm.generate(prompt) or "").strip()
        except QuestionTimeout:
            return {"brouillon": {"texte": None, "motif": "modèle trop lent"}}
        except Exception as e:  # noqa: BLE001 — repli sur les règles
            return {"brouillon": {"texte": None, "motif": f"modèle indisponible ({type(e).__name__})"}}
        return {
            "brouillon": {
                "texte": texte or None,
                "motif": None if texte else "réponse vide",
                "duree_s": round(time.perf_counter() - start, 1),
            }
        }

    # -- 4. vérifier ------------------------------------------------------------------
    def _verifier(self, etat: EtatAnalyse) -> dict[str, Any]:
        rapports = self._rapports_ordonnes(etat)
        faits = [f["texte"] for r in rapports for f in r["faits"]] + [etat["perimetre"].libelle()]
        brouillon = etat.get("brouillon") or {}
        texte = brouillon.get("texte")
        if texte:
            inconnus = verifier_chiffres(texte, faits)
            if not inconnus:
                n = len(nombres(texte))
                return {
                    "synthese": {"texte": texte, "redigee_par": "modele", "rejet": None},
                    "etapes": [
                        _etape("Synthèse COMEX", f"rédigée par le modèle en {brouillon.get('duree_s')} s"),
                        _etape(
                            "Vérification", f"{n} nombre(s) de la synthèse retrouvé(s) dans " "les analyses des experts"
                        ),
                    ],
                }
            motif = f"nombre(s) absent(s) des analyses : {', '.join(inconnus[:5])}"
            etapes = [
                _etape("Synthèse COMEX", f"rédigée par le modèle en {brouillon.get('duree_s')} s"),
                _etape("Vérification", f"texte du modèle écarté — {motif}", "ÉCHEC"),
            ]
        else:
            motif = brouillon.get("motif") or "aucun fait"
            etapes = []
        return {
            "synthese": {
                "texte": synthese_regles(rapports),
                "redigee_par": "regles",
                "rejet": motif,
                "brouillon_rejete": texte,
            },
            "etapes": etapes + [_etape("Synthèse COMEX", f"par règles ({motif})", "RÈGLES")],
        }

    # -- graphe ------------------------------------------------------------------------
    def _construire(self):
        g = StateGraph(EtatAnalyse)
        g.add_node("planifier", self._planifier)
        g.add_node("expert", self._expert)
        g.add_node("comex", self._comex)
        g.add_node("verifier", self._verifier)
        g.add_edge(START, "planifier")
        g.add_conditional_edges("planifier", self._repartir, ["expert", "comex"])
        g.add_edge("expert", "comex")
        g.add_edge("comex", "verifier")
        g.add_edge("verifier", END)
        return g.compile()

    def analyser(self, question: str, user: UserContext) -> dict[str, Any]:
        """Analyse complète ; écrit ANALYSE_MULTI_AGENTS dans l'audit."""
        start = time.perf_counter()
        traduction = traduire_darija(question)
        etapes_langue = []
        if traduction.est_darija:
            ecriture = "lettres arabes" if traduction.langue == "darija_arabe" else "lettres latines"
            if traduction.inconnus:
                mots = ", ".join(f"« {m} »" for m in traduction.inconnus)
                motif = (
                    f"Je n'ai pas compris {mots} : reformulez ce mot (en français ou autrement) "
                    "plutôt que de me laisser deviner un pays, un lieu ou une période."
                )
                self.audit.log_event(
                    user.user_id,
                    user.role,
                    "ANALYSE_MULTI_AGENTS",
                    "REFUS",
                    region_id=user.region_id,
                    prompt_text=question,
                    details={"motif": "DARIJA_MOT_INCONNU", "mots": traduction.inconnus},
                )
                return {
                    "status": "HORS_CHAMP",
                    "answer": motif,
                    "plan": None,
                    "experts": [],
                    "synthese": None,
                    "traduction": traduction.as_dict(),
                    "raisonnement": [_etape(f"Darija ({ecriture})", f"mot(s) absent(s) du lexique : {mots}", "REFUS")],
                    "duree_s": round(time.perf_counter() - start, 2),
                }
            etapes_langue = [_etape(f"Darija ({ecriture})", f"question comprise : « {traduction.francais} »")]
        question_fr = traduction.francais
        try:
            etat = self.graphe.invoke({"question": question_fr, "user": user, "rapports": [], "etapes": etapes_langue})
        except AnalyseError as e:
            self.audit.log_event(
                user.user_id,
                user.role,
                "ANALYSE_MULTI_AGENTS",
                "REFUS",
                region_id=user.region_id,
                prompt_text=question,
                details={"motif": str(e)},
            )
            return {
                "status": "HORS_CHAMP",
                "answer": str(e),
                "plan": None,
                "experts": [],
                "synthese": None,
                "raisonnement": [],
                "duree_s": round(time.perf_counter() - start, 2),
            }
        rapports = self._rapports_ordonnes(etat)
        texte = etat["synthese"]["texte"]
        if not texte:
            ecartes = [EXPERTS[e].titre for e in etat["plan"]["ecartes"]]
            texte = (
                f"Analyse impossible dans votre profil : {', '.join(ecartes)} porte(nt) sur des données "
                "auxquelles vous n'avez pas accès."
                if ecartes and not etat["plan"]["experts"]
                else "Aucune donnée pour ce périmètre."
            )
        resultat = {
            "status": "SUCCESS" if any(r["faits"] for r in rapports) else "AUCUN_RESULTAT",
            "answer": texte,
            "plan": etat["plan"],
            "experts": rapports,
            "synthese": etat["synthese"],
            "raisonnement": etat["etapes"],
            "duree_s": round(time.perf_counter() - start, 2),
        }
        if traduction.est_darija:
            resultat["traduction"] = traduction.as_dict()
        self.audit.log_event(
            user.user_id,
            user.role,
            "ANALYSE_MULTI_AGENTS",
            resultat["status"],
            region_id=user.region_id,
            prompt_text=question,
            details={
                "experts": etat["plan"]["experts"],
                "ecartes": etat["plan"]["ecartes"],
                "plan_par": etat["plan"]["source"],
                "synthese_par": etat["synthese"]["redigee_par"],
                "rejet": etat["synthese"]["rejet"],
                "duree_s": resultat["duree_s"],
            },
        )
        return resultat


def synthese_regles(rapports: list[dict[str, Any]]) -> str | None:
    """Repli sans modèle : les constats tels quels, le premier de chaque expert (les trois
    premiers s'il n'y a qu'un expert)."""
    avec_faits = [r for r in rapports if r["faits"]]
    n = 3 if len(avec_faits) == 1 else 1
    phrases = [f["texte"] for r in avec_faits for f in r["faits"][:n]]
    refus = [r["titre"] for r in rapports if r["refus"]]
    if refus:
        phrases.append(f"Non couvert (accès refusé) : {', '.join(refus)}.")
    return " ".join(phrases) or None
