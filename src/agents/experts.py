"""
Les experts métier : Marchés, Saisonnalité, Budget/ROI.

Un expert = un « dossier d'analyse » fixe, écrit par un analyste humain : une liste de
calculs à faire pour un périmètre (année, marché, région). Il n'utilise PAS le modèle de
langage : chaque chiffre est une mesure validée (src/semantic/metrics.yaml), compilée en
SQL et exécutée par le RBAC dans le bac à sable du profil, avec trace dans l'audit.

Pourquoi pas un agent LLM qui écrit ses propres requêtes ? Parce qu'un modèle de 3B rate
justement les requêtes complexes (évaluation : 0 sur 9 hors couche KPI). Le « travail
d'agent » qui reste au modèle est ailleurs : choisir les experts (planification) et
rédiger la synthèse (COMEX), sous contrôle (src/agents/orchestrator.py).

Chaque expert renvoie des FAITS : une phrase, les nombres qu'elle contient (pour vérifier
plus tard la synthèse du COMEX), la formule et le SQL (pour la traçabilité).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from src.reports.note import MOIS, _mois_index, fmt_evolution, fmt_nombre, fmt_valeur
from src.security.rbac import RBACEngine, SecurityException, UserContext
from src.semantic.metrics import MetricCompiler, MetricQuery, UnsupportedQuery


# ------------------------------------------------------------------------------
# Structures
# ------------------------------------------------------------------------------
@dataclass
class Perimetre:
    annee: int
    marche: str | None = None  # identifiant, ex. MKT04
    marche_libelle: str | None = None
    region: str | None = None  # identifiant, ex. REG09
    region_libelle: str | None = None

    @property
    def precedente(self) -> int:
        return self.annee - 1

    def filtres(self, *dimensions: str) -> dict[str, list[str]]:
        f = {}
        if self.marche and "marche" in dimensions:
            f["marche"] = [self.marche]
        if self.region and "region" in dimensions:
            f["region"] = [self.region]
        return f

    def libelle(self) -> str:
        parts = [p for p in (self.marche_libelle, self.region_libelle) if p]
        return f"{' · '.join(parts) or 'Maroc'} · {self.annee}"


@dataclass
class Fait:
    texte: str
    nombres: list[str] = field(default_factory=list)  # tels qu'écrits dans le texte
    formules: list[str] = field(default_factory=list)
    sql: list[str] = field(default_factory=list)


@dataclass
class RapportExpert:
    expert: str
    titre: str
    faits: list[Fait] = field(default_factory=list)
    refus: str | None = None  # accès refusé, ou expert hors du profil
    remarques: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


class Contexte:
    """Ce dont un expert a besoin pour calculer : compilateur, RBAC, audit, utilisateur."""

    def __init__(self, user: UserContext, rbac: RBACEngine, audit, compiler: MetricCompiler, question: str):
        self.user, self.rbac, self.audit, self.compiler, self.question = user, rbac, audit, compiler, question

    def allowed(self, *mesures: str) -> bool:
        tables = self.rbac.allowed_tables(self.user)
        return all(set(self.compiler.base_tables(m)) <= tables for m in mesures)

    def run(self, expert: str, q: MetricQuery, trace: list[tuple[list[str], str]]):
        """Compile et exécute ; None si la mesure ne se calcule pas sur ce périmètre.
        Une SecurityException remonte : c'est un refus, pas un « pas de données »."""
        try:
            sql = self.compiler.compile(q)
        except UnsupportedQuery:
            return None
        rows = self.rbac.execute_query(
            sql, self.user, prompt_text=f"Analyse [{expert}] : {self.question}", audit_logger=self.audit
        )
        trace.append(([self.compiler.formula(m) for m in q.mesures], sql))
        return rows


def _fait(texte: str, nombres: list[str], trace: list[tuple[list[str], str]]) -> Fait:
    formules = sorted({f for fs, _ in trace for f in fs})
    return Fait(texte, nombres, formules, [s for _, s in trace])


def _num(v) -> float | None:
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


# ------------------------------------------------------------------------------
# Experts
# ------------------------------------------------------------------------------
class Expert:
    nom = ""
    titre = ""
    mesures_requises: tuple[str, ...] = ()

    def analyser(self, p: Perimetre, ctx: Contexte) -> RapportExpert:
        rapport = RapportExpert(self.nom, self.titre)
        if not any(ctx.allowed(m) for m in self.mesures_requises):
            rapport.refus = "Données hors du périmètre de votre profil."
            return rapport
        try:
            self._analyser(p, ctx, rapport)
        except SecurityException as e:
            rapport.refus = f"Accès refusé par le contrôle d'accès : {e}"
        if not rapport.faits and not rapport.refus:
            rapport.remarques.append("Aucune donnée pour ce périmètre.")
        return rapport

    def _analyser(self, p: Perimetre, ctx: Contexte, rapport: RapportExpert):
        raise NotImplementedError


class ExpertMarches(Expert):
    nom = "marches"
    titre = "Marchés émetteurs"
    mesures_requises = ("arrivees",)

    def _analyser(self, p, ctx, rapport):
        y2 = [p.precedente, p.annee]
        lieu = f" vers {p.region_libelle}" if p.region else ""
        if p.marche:
            t = []
            rows = ctx.run(
                self.nom,
                MetricQuery(["arrivees"], annees=y2, comparer="variation_pct", filtres=p.filtres("marche", "region")),
                t,
            )
            if rows and rows[0][1] is not None:
                _prev, cur, evo = map(_num, rows[0])
                n1, n2 = fmt_nombre(cur), fmt_evolution(evo, "pct")
                rapport.faits.append(
                    _fait(
                        f"Arrivées en provenance du marché {p.marche_libelle}{lieu} en {p.annee} : {n1} "
                        f"({n2} par rapport à {p.precedente}).",
                        [n1, n2],
                        t,
                    )
                )
            t = []
            rows = ctx.run(
                self.nom,
                MetricQuery(["arrivees"], annees=[p.annee], par=["marche"], ordre="desc", filtres=p.filtres("region")),
                t,
            )
            if rows:
                noms = [r[0] for r in rows]
                total = sum(_num(r[1]) or 0 for r in rows)
                if p.marche_libelle in noms:
                    i = noms.index(p.marche_libelle)
                    part = fmt_valeur(100 * (_num(rows[i][1]) or 0) / total, "%") if total else "—"
                    rang = "1er" if i == 0 else f"{i + 1}e"
                    rapport.faits.append(
                        _fait(
                            f"{p.marche_libelle} est le {rang} marché émetteur sur {len(noms)}{lieu}, "
                            f"avec {part} des arrivées.",
                            [part],
                            t,
                        )
                    )
            if not p.region:
                t = []
                rows = ctx.run(
                    self.nom,
                    MetricQuery(
                        ["arrivees"],
                        annees=[p.annee],
                        par=["region"],
                        ordre="desc",
                        limite=3,
                        filtres=p.filtres("marche"),
                    ),
                    t,
                )
                if rows:
                    liste = ", ".join(f"{r[0]} ({fmt_nombre(_num(r[1]))})" for r in rows)
                    rapport.faits.append(
                        _fait(
                            f"Principales régions visitées par ce marché : {liste}.",
                            [fmt_nombre(_num(r[1])) for r in rows],
                            t,
                        )
                    )
        else:
            t = []
            rows = ctx.run(
                self.nom, MetricQuery(["arrivees"], annees=y2, comparer="variation_pct", filtres=p.filtres("region")), t
            )
            if rows and rows[0][1] is not None:
                _prev, cur, evo = map(_num, rows[0])
                n1, n2 = fmt_nombre(cur), fmt_evolution(evo, "pct")
                rapport.faits.append(
                    _fait(f"Arrivées totales{lieu} en {p.annee} : {n1} ({n2} sur un an).", [n1, n2], t)
                )
            t = []
            rows = ctx.run(
                self.nom,
                MetricQuery(
                    ["arrivees", "part_de_marche"],
                    annees=[p.annee],
                    par=["marche"],
                    ordre="desc",
                    limite=3,
                    filtres=p.filtres("region"),
                ),
                t,
            )
            if rows:
                liste = ", ".join(f"{r[0]} ({fmt_valeur(_num(r[2]), '%')})" for r in rows)
                rapport.faits.append(
                    _fait(
                        f"Trois premiers marchés émetteurs : {liste}.", [fmt_valeur(_num(r[2]), "%") for r in rows], t
                    )
                )
            t = []
            rows = ctx.run(
                self.nom,
                MetricQuery(
                    ["arrivees"], annees=y2, par=["marche"], comparer="variation_pct", filtres=p.filtres("region")
                ),
                t,
            )
            valides = [r for r in rows or [] if _num(r[3]) is not None]
            if valides:
                top = max(valides, key=lambda r: _num(r[3]))
                n = fmt_evolution(_num(top[3]), "pct")
                rapport.faits.append(_fait(f"Plus forte progression : {top[0]} ({n}).", [n], t))


class ExpertSaisonnalite(Expert):
    nom = "saisonnalite"
    titre = "Saisonnalité"
    mesures_requises = ("arrivees", "taux_occupation")

    def _analyser(self, p, ctx, rapport):
        if ctx.allowed("arrivees"):
            t = []
            rows = ctx.run(
                self.nom,
                MetricQuery(["arrivees"], annees=[p.annee], par=["mois"], filtres=p.filtres("marche", "region")),
                t,
            )
            serie = [None] * 12
            for mois, v in rows or []:
                serie[_mois_index(mois)] = _num(v)
            if any(v for v in serie):
                total = sum(v or 0 for v in serie)
                pic = max(range(12), key=lambda i: serie[i] or 0)
                creux = min(range(12), key=lambda i: serie[i] if serie[i] is not None else float("inf"))
                n_pic, n_creux = fmt_nombre(serie[pic]), fmt_nombre(serie[creux])
                ratio = f"{fmt_nombre(serie[pic] / serie[creux], 1)}" if serie[creux] else "—"
                rapport.faits.append(
                    _fait(
                        f"Pic des arrivées en {MOIS[pic]} ({n_pic}), creux en {MOIS[creux]} ({n_creux}) : "
                        f"le mois le plus fort pèse {ratio} fois le plus faible.",
                        [n_pic, n_creux, ratio],
                        t,
                    )
                )
                ete = fmt_valeur(100 * sum(serie[i] or 0 for i in (5, 6, 7)) / total, "%")
                rapport.faits.append(_fait(f"L'été (juin à août) concentre {ete} des arrivées de l'année.", [ete], t))
        if ctx.allowed("taux_occupation") and not p.marche:
            t = []
            rows = ctx.run(
                self.nom,
                MetricQuery(["taux_occupation"], annees=[p.annee], par=["mois"], filtres=p.filtres("region")),
                t,
            )
            serie = {_mois_index(m): _num(v) for m, v in rows or [] if v is not None}
            if serie:
                hi, lo = max(serie, key=serie.get), min(serie, key=serie.get)
                n_hi, n_lo = fmt_valeur(serie[hi], "%"), fmt_valeur(serie[lo], "%")
                rapport.faits.append(
                    _fait(
                        f"Taux d'occupation hôtelier : maximum en {MOIS[hi]} ({n_hi}), minimum en {MOIS[lo]} ({n_lo}).",
                        [n_hi, n_lo],
                        t,
                    )
                )
        elif p.marche:
            rapport.remarques.append("Le taux d'occupation n'est pas ventilé par marché émetteur.")


class ExpertBudget(Expert):
    nom = "budget"
    titre = "Budget et ROI"
    mesures_requises = ("budget_campagnes", "budget_engage")

    def _analyser(self, p, ctx, rapport):
        cible = f" ciblant {p.marche_libelle}" if p.marche else ""
        if ctx.allowed("budget_campagnes"):
            t = []
            rows = ctx.run(
                self.nom,
                MetricQuery(
                    ["budget_campagnes", "revenus_campagnes", "conversions"],
                    annees=[p.annee],
                    filtres=p.filtres("marche", "region"),
                ),
                t,
            )
            budget, revenus, conv = map(_num, rows[0]) if rows else (None, None, None)
            if budget:
                t2 = []
                roi_rows = ctx.run(
                    self.nom, MetricQuery(["roi_campagne"], annees=[p.annee], filtres=p.filtres("marche", "region")), t2
                )
                roi = _num(roi_rows[0][0]) if roi_rows else None
                nb, nr, nroi = fmt_valeur(budget, "MAD"), fmt_valeur(revenus, "MAD"), fmt_nombre(roi, 2)
                rapport.faits.append(
                    _fait(
                        f"Campagnes{cible} en {p.annee} : {nb} investis pour {nr} de retombées estimées "
                        f"(ROI de {nroi}), {fmt_nombre(conv)} réservations attribuées.",
                        [nb, nr, nroi, fmt_nombre(conv)],
                        t + t2,
                    )
                )
                t = []
                rows = ctx.run(
                    self.nom,
                    MetricQuery(
                        ["roi_campagne"],
                        annees=[p.annee],
                        par=["campagne"],
                        ordre="desc",
                        limite=1,
                        filtres=p.filtres("marche", "region"),
                    ),
                    t,
                )
                if rows:
                    n = fmt_nombre(_num(rows[0][1]), 2)
                    rapport.faits.append(_fait(f"Campagne la plus rentable : « {rows[0][0]} » (ROI de {n}).", [n], t))
            else:
                rapport.remarques.append(f"Aucune campagne{cible} en {p.annee}.")
        if ctx.allowed("budget_engage") and not p.marche:
            t = []
            rows = ctx.run(
                self.nom,
                MetricQuery(
                    ["budget_alloue", "budget_engage", "taux_execution"], annees=[p.annee], filtres=p.filtres("region")
                ),
                t,
            )
            if rows and rows[0][0] is not None:
                alloue, engage, taux = map(_num, rows[0])
                na, ne, nt = fmt_valeur(alloue, "MAD"), fmt_valeur(engage, "MAD"), fmt_valeur(taux, "%")
                rapport.faits.append(
                    _fait(f"Budget {p.annee} : {ne} engagés sur {na} alloués (exécution {nt}).", [na, ne, nt], t)
                )
            t = []
            rows = ctx.run(
                self.nom, MetricQuery(["cout_par_touriste"], annees=[p.annee], filtres=p.filtres("region")), t
            )
            if rows and rows[0][0] is not None:
                n = fmt_valeur(_num(rows[0][0]), "MAD")
                rapport.faits.append(_fait(f"Budget engagé par touriste arrivé : {n}.", [n], t))
        elif p.marche and ctx.allowed("budget_engage"):
            rapport.remarques.append("Le budget de l'ONMT n'est pas ventilé par marché émetteur.")


EXPERTS: dict[str, Expert] = {e.nom: e for e in (ExpertMarches(), ExpertSaisonnalite(), ExpertBudget())}
