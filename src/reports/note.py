"""
Note de conjoncture : les CHIFFRES et les PHRASES d'une note annuelle, pour un profil.

Principe, pas à pas
-------------------
1. Chaque chiffre est une MESURE VALIDÉE de la couche sémantique (src/semantic/metrics.yaml),
   compilée en SQL par le même compilateur que le copilote : une note et une réponse du
   copilote donnent toujours le même nombre pour la même question.
2. Chaque requête est exécutée par le RBAC, dans le BAC À SABLE du profil, et tracée dans
   le journal d'audit : une note pour le délégué de Souss-Massa ne contient physiquement
   que Souss-Massa ; une mesure dont la table est interdite au profil (le budget pour un
   analyste) est simplement absente de sa note.
3. Les phrases de synthèse sont écrites par des RÈGLES à partir de ces chiffres, pas par
   le modèle de langage : un modèle de 3B paramètres invente parfois des nombres, et une
   note officielle ne peut pas contenir un chiffre sans source.
4. La note garde la liste des formules et des requêtes exécutées : elles sont imprimées en
   annexe (traçabilité, CPS §7.3).

La mise en page PDF est dans src/reports/pdf.py ; ce module ne dépend pas de ReportLab.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import duckdb

from src.audit.audit_logger import AuditLogger
from src.security.rbac import RBACEngine, UserContext
from src.semantic.metrics import MetricCompiler, MetricQuery

BASE_DIR = Path(__file__).resolve().parent.parent.parent
DEFAULT_DB_PATH = BASE_DIR / "data" / "warehouse.duckdb"

MOIS = [
    "janvier",
    "février",
    "mars",
    "avril",
    "mai",
    "juin",
    "juillet",
    "août",
    "septembre",
    "octobre",
    "novembre",
    "décembre",
]

# Chiffres clés : (mesure, mode d'évolution). « pct » : variation en % ; « pts » : écart en
# points, pour les mesures qui sont déjà des pourcentages (un taux d'occupation qui passe
# de 65 % à 66 % progresse d'un point, pas de 1,5 %).
KEY_FIGURES = [
    ("arrivees", "pct"),
    ("nuitees", "pct"),
    ("taux_occupation", "pts"),
    ("revpar", "pct"),
    ("sieges", "pct"),
    ("taux_remplissage", "pts"),
    ("taux_execution", "pts"),
]
TOP_MARKETS = 10


class NoteError(ValueError):
    """Demande de note impossible (année sans données ou sans année de comparaison)."""


# ------------------------------------------------------------------------------
# Mise en forme des nombres, à la française
# ------------------------------------------------------------------------------
NBSP = " "  # espace insécable : « 14 463 001 » ne se coupe pas en fin de ligne


def fmt_nombre(x: float | None, decimales: int = 0) -> str:
    if x is None:
        return "—"
    texte = f"{x:,.{decimales}f}".replace(",", NBSP).replace(".", ",")
    return texte


def fmt_valeur(x: float | None, unite: str) -> str:
    if x is None:
        return "—"
    if unite == "%":
        return f"{fmt_nombre(x, 1)}{NBSP}%"
    if unite == "MAD":
        return f"{fmt_nombre(x, 0)}{NBSP}MAD"
    return fmt_nombre(x, 0)


def fmt_evolution(x: float | None, mode: str) -> str:
    if x is None:
        return "—"
    signe = "+" if x > 0 else ("-" if x < 0 else "")
    if mode == "pts":
        n = abs(x)
        return f"{signe}{fmt_nombre(n, 1)}{NBSP}pt{'s' if n >= 2 else ''}"
    return f"{signe}{fmt_nombre(abs(x), 1)}{NBSP}%"


def millions(x: float) -> str:
    return f"{fmt_nombre(x / 1e6, 1)}{NBSP}million{'s' if x >= 2e6 else ''}" if x >= 1e6 else fmt_nombre(x)


# ------------------------------------------------------------------------------
# Contenu de la note
# ------------------------------------------------------------------------------
@dataclass
class KeyFigure:
    mesure: str
    libelle: str
    unite: str
    valeur: float | None
    precedente: float | None
    evolution: float | None
    mode: str


@dataclass
class Note:
    annee: int
    precedente: int
    perimetre: str  # « Maroc (national) » ou « Souss-Massa (REG09) »
    profil: str  # « dg_01 · Direction »
    genere_le: datetime
    chiffres: list[KeyFigure] = field(default_factory=list)
    mensuel: dict[int, list[float | None]] = field(default_factory=dict)  # année -> 12 mois
    marches: list[dict[str, Any]] = field(default_factory=list)
    regions: list[dict[str, Any]] = field(default_factory=list)  # vide pour un profil régional
    alertes: list[Any] = field(default_factory=list)
    synthese: list[str] = field(default_factory=list)
    formules: dict[str, str] = field(default_factory=dict)  # mesure -> formule
    requetes: list[tuple[str, str]] = field(default_factory=list)  # (titre, SQL exécuté)
    tables: set[str] = field(default_factory=set)

    @property
    def titre(self) -> str:
        return f"Note de conjoncture touristique {self.annee}"

    def figure(self, mesure: str) -> KeyFigure | None:
        return next((f for f in self.chiffres if f.mesure == mesure), None)


class NoteBuilder:
    def __init__(
        self,
        rbac: RBACEngine | None = None,
        audit: AuditLogger | None = None,
        compiler: MetricCompiler | None = None,
        alerts_provider: Callable[[], list] | None = None,
        db_path: Path | None = None,
    ):
        self.db_path = Path(db_path or DEFAULT_DB_PATH)
        self.rbac = rbac or RBACEngine(db_path=self.db_path)
        self.audit = audit or AuditLogger()
        self.compiler = compiler or MetricCompiler()
        self.alerts_provider = alerts_provider

    def available_years(self) -> list[int]:
        con = duckdb.connect(str(self.db_path), read_only=True)
        try:
            return [y for (y,) in con.execute("SELECT DISTINCT YEAR(date) FROM fact_arrivals ORDER BY 1").fetchall()]
        finally:
            con.close()

    # -- requêtes ----------------------------------------------------------------
    def _run(self, note: Note, user: UserContext, titre: str, q: MetricQuery):
        sql = self.compiler.compile(q)
        rows = self.rbac.execute_query(sql, user, prompt_text=f"{note.titre} : {titre}", audit_logger=self.audit)
        note.requetes.append((titre, sql))
        for m in q.mesures:
            note.formules[m] = self.compiler.formula(m)
            note.tables.update(self.compiler.base_tables(m))
        return rows

    def _allowed(self, user: UserContext, mesure: str) -> bool:
        return set(self.compiler.base_tables(mesure)) <= self.rbac.allowed_tables(user)

    # -- construction --------------------------------------------------------------
    def build(self, user: UserContext, annee: int) -> Note:
        years = self.available_years()
        if annee not in years or annee - 1 not in years:
            comparables = [y for y in years if y - 1 in years]
            raise NoteError(f"Une note compare deux années : années possibles {comparables}.")
        if user.role == "Regional":
            from src.semantic.catalog import get_catalog

            label = get_catalog().region_labels.get(user.region_id, user.region_id)
            perimetre = f"{label} ({user.region_id})"
        else:
            perimetre = "Maroc (national)"
        note = Note(
            annee=annee,
            precedente=annee - 1,
            perimetre=perimetre,
            profil=f"{user.user_id} · {user.role}",
            genere_le=datetime.now(),
        )
        years2 = [annee - 1, annee]

        # 1. Chiffres clés, avec l'évolution sur un an
        for mesure, mode in KEY_FIGURES:
            if not self._allowed(user, mesure):
                continue
            definition = self.compiler.definition(mesure)
            comparer = "variation_pct" if mode == "pct" else "variation_abs"
            rows = self._run(note, user, definition["libelle"], MetricQuery([mesure], annees=years2, comparer=comparer))
            prev, cur, evo = rows[0] if rows else (None, None, None)
            note.chiffres.append(
                KeyFigure(
                    mesure, definition["libelle"], definition.get("unite", ""), _num(cur), _num(prev), _num(evo), mode
                )
            )

        # 2. Arrivées mois par mois, deux années
        if self._allowed(user, "arrivees"):
            rows = self._run(
                note, user, "Arrivées mensuelles", MetricQuery(["arrivees"], annees=years2, par=["annee", "mois"])
            )
            note.mensuel = {y: [None] * 12 for y in years2}
            for y, mois, v in rows:
                note.mensuel[int(y)][_mois_index(mois)] = _num(v)

            # 3. Marchés émetteurs : volume, part et évolution
            parts = self._run(
                note,
                user,
                "Part de marché par marché émetteur",
                MetricQuery(
                    ["arrivees", "part_de_marche"], annees=[annee], par=["marche"], ordre="desc", limite=TOP_MARKETS
                ),
            )
            evolutions = {
                m: _num(e)
                for m, _p, _c, e in self._run(
                    note,
                    user,
                    "Évolution des arrivées par marché émetteur",
                    MetricQuery(["arrivees"], annees=years2, par=["marche"], comparer="variation_pct"),
                )
            }
            note.marches = [
                {"marche": m, "arrivees": _num(a), "part": _num(p), "evolution": evolutions.get(m)} for m, a, p in parts
            ]

        # 4. Régions (profils nationaux seulement : un délégué n'a qu'une région)
        if user.role != "Regional" and all(self._allowed(user, m) for m in ("arrivees", "nuitees")):
            mesures = ["arrivees", "nuitees"] + (["taux_occupation"] if self._allowed(user, "taux_occupation") else [])
            rows = self._run(
                note,
                user,
                "Arrivées et hôtellerie par région",
                MetricQuery(mesures, annees=[annee], par=["region"], ordre="desc"),
            )
            note.regions = [dict(zip(["region", *mesures], (r[0], *map(_num, r[1:])), strict=True)) for r in rows]

        # 5. Alertes du monitoring : périmètre du profil, année de la note
        if self.alerts_provider is not None:
            from src.monitoring.alerts import alerts_for_user

            visibles = alerts_for_user(self.alerts_provider(), user, self.rbac)
            note.alertes = [a for a in visibles if any(m.startswith(str(annee)) for m in a.mois)]

        note.synthese = synthese(note)
        self.audit.log_event(
            user.user_id,
            user.role,
            "RAPPORT_GENERE",
            "SUCCESS",
            region_id=user.region_id,
            prompt_text=note.titre,
            details={
                "annee": annee,
                "requetes": len(note.requetes),
                "mesures": sorted(note.formules),
                "alertes": len(note.alertes),
            },
        )
        return note


def _num(v: Any) -> float | None:
    if v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _mois_index(mois: Any) -> int:
    if isinstance(mois, int | float):
        return int(mois) - 1
    return MOIS.index(str(mois).lower())


# ------------------------------------------------------------------------------
# Synthèse : des phrases écrites par des règles, à partir des chiffres de la note
# ------------------------------------------------------------------------------
def _sens(evolution: float, mode: str) -> str:
    if abs(evolution) < 0.05:  # moins de 0,05 % ou point : « stable »
        return "stable"
    mot = "en hausse" if evolution > 0 else "en baisse"
    return f"{mot} de {fmt_evolution(abs(evolution), mode).lstrip('+')}"


def synthese(note: Note) -> list[str]:
    phrases = []
    lieu = "le Maroc" if note.perimetre.startswith("Maroc") else f"la région {note.perimetre}"
    arr = note.figure("arrivees")
    if arr and arr.valeur is not None:
        phrase = f"En {note.annee}, {lieu} a accueilli {millions(arr.valeur)} de touristes"
        if arr.valeur < 1e6:
            phrase = f"En {note.annee}, {lieu} a accueilli {fmt_nombre(arr.valeur)} touristes"
        if arr.evolution is not None:
            phrase += f", {_sens(arr.evolution, 'pct')} par rapport à {note.precedente}"
        phrases.append(phrase + ".")
    if note.marches:
        premier, *suivants = note.marches
        phrase = f"Premier marché émetteur : {premier['marche']} " f"({fmt_valeur(premier['part'], '%')} des arrivées)"
        if len(suivants) >= 2:
            phrase += f", devant {suivants[0]['marche']} et {suivants[1]['marche']}"
        phrases.append(phrase + ".")
        en_hausse = [m for m in note.marches if m["evolution"] is not None]
        if en_hausse:
            top = max(en_hausse, key=lambda m: m["evolution"])
            phrases.append(
                f"Plus forte évolution parmi les {len(note.marches)} premiers marchés : "
                f"{top['marche']} ({fmt_evolution(top['evolution'], 'pct')})."
            )
    serie = note.mensuel.get(note.annee) or []
    if any(v is not None for v in serie):
        i = max(range(12), key=lambda k: serie[k] or 0)
        phrases.append(f"Mois le plus fréquenté : {MOIS[i]} ({fmt_nombre(serie[i])} arrivées).")
    occ = note.figure("taux_occupation")
    if occ and occ.valeur is not None:
        phrase = f"Le taux d'occupation hôtelier s'établit à {fmt_valeur(occ.valeur, '%')}"
        if occ.evolution is not None:
            phrase += f" ({fmt_evolution(occ.evolution, 'pts')} sur un an)"
        phrases.append(phrase + ".")
    exe = note.figure("taux_execution")
    if exe and exe.valeur is not None:
        phrases.append(
            f"Le budget est exécuté à {fmt_valeur(exe.valeur, '%')} "
            f"({fmt_evolution(exe.evolution, 'pts')} sur un an)."
        )
    if note.alertes:
        critiques = sum(1 for a in note.alertes if a.severite == "critique")
        phrase = f"{len(note.alertes)} alerte{'s' if len(note.alertes) > 1 else ''} du monitoring sur l'année"
        if critiques:
            phrase += f", dont {critiques} critique{'s' if critiques > 1 else ''}"
        phrases.append(phrase + " (détail en fin de note).")
    return phrases
