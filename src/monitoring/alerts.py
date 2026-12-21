"""
Monitoring proactif : détection d'anomalies et alertes (CPS §7.3, critère n°3).

Principe (expliqué pas à pas)
-----------------------------
Le moteur ne connaît PAS les anomalies injectées : il applique les mêmes règles
génériques à tous les indicateurs, puis on vérifie après coup ce qu'il a trouvé
(eval/run_alert_eval.py), comme pour le jeu « held-out » du garde-fou.

Pour chaque indicateur (« détecteur ») et chaque cellule (ex. marché × mois) :

1. Valeur observée  v = numérateur / dénominateur (ex. nuits occupées / nuits disponibles).
2. Valeur des pairs P = même calcul sur toutes les AUTRES cellules du même mois
   (les autres marchés, les autres régions...). Les pairs absorbent la saisonnalité
   et la croissance générale : si tout le monde progresse de 20 %, ce n'est pas une anomalie.
3. Part relative  r = v / P. En temps normal, elle est stable d'une année à l'autre
   pour un même mois.
4. Référence  r̂ = médiane de r sur les années disponibles pour ce même mois.
   La médiane résiste à une année exceptionnelle (une anomalie ne fausse pas sa propre référence).
5. Écart  e = r / r̂ − 1, et valeur attendue = P × r̂.
6. Score robuste  z = écart (en log) / dispersion habituelle des écarts du détecteur
   (MAD × 1,4826, l'équivalent robuste d'un écart-type).
7. Alerte si |z| ≥ Z_MIN (statistiquement anormal) ET |e| ≥ EFFET_MIN (assez grand
   pour compter métier). Les deux conditions évitent les alertes sur du bruit
   et les alertes « significatives » mais insignifiantes.

Ensuite :
- Niveau le plus explicatif : si la baisse touche tout le marché allemand, on émet une
  alerte nationale et pas 12 alertes régionales qui la répètent ; si un seul couple
  marché × région explique le mouvement national, on garde le couple, plus précis.
- Épisodes : des mois consécutifs anormaux dans le même sens forment une seule alerte.
- Diffusion : chaque profil ne reçoit que les alertes de son périmètre RBAC, et la
  diffusion est tracée dans le journal d'audit.

Limite assumée : avec 3 années de données, la référence utilise toutes les années
(analyse rétrospective). En production, on n'utiliserait que l'historique passé.
"""

import hashlib
import math
import statistics
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import duckdb

BASE_DIR = Path(__file__).resolve().parent.parent.parent
DEFAULT_DB = BASE_DIR / "data" / "warehouse.duckdb"

Z_MIN = 4.0  # anomalie statistique : au moins 4 « écarts-types robustes »
EFFET_MIN = 0.10  # anomalie métier : au moins 10 % d'écart à l'attendu
MIN_ANNEES = 3  # années nécessaires pour une médiane robuste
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


@dataclass(frozen=True)
class Detector:
    name: str
    label: str
    table: str
    numerator: str
    denominator: str | None
    keys: tuple[str, ...]
    unit: str = ""
    scale: float = 1.0

    def is_parent_of(self, other: "Detector") -> bool:
        return (
            self.table == other.table
            and self.numerator == other.numerator
            and self.denominator == other.denominator
            and set(self.keys) < set(other.keys)
        )


DETECTORS: list[Detector] = [
    Detector("arrivees_marche", "Arrivées touristiques", "fact_arrivals", "SUM(arrivals_count)", None, ("market_id",)),
    Detector("arrivees_region", "Arrivées touristiques", "fact_arrivals", "SUM(arrivals_count)", None, ("region_id",)),
    Detector(
        "arrivees_marche_region",
        "Arrivées touristiques",
        "fact_arrivals",
        "SUM(arrivals_count)",
        None,
        ("market_id", "region_id"),
    ),
    Detector(
        "sieges_region",
        "Capacité aérienne (sièges)",
        "fact_air_connectivity",
        "SUM(capacity_seats)",
        None,
        ("region_id",),
    ),
    Detector(
        "occupation_region",
        "Taux d'occupation hôtelière",
        "fact_hotel_perf",
        "SUM(occupied_room_nights)",
        "SUM(available_room_nights)",
        ("region_id",),
        " %",
        100.0,
    ),
    Detector("nuitees_region", "Nuitées hôtelières", "fact_hotel_perf", "SUM(overnight_stays)", None, ("region_id",)),
    Detector(
        "execution_budget",
        "Taux d'exécution budgétaire",
        "fact_budget",
        "SUM(committed_amount_mad)",
        "SUM(allocated_amount_mad)",
        ("region_id", "budget_item"),
        " %",
        100.0,
    ),
]


@dataclass
class Cell:
    """Une observation mensuelle d'un détecteur, avec son écart à l'attendu."""

    detector: Detector
    keys: dict[str, str]
    year: int
    month: int
    value: float
    expected: float
    deviation: float
    z: float = 0.0

    @property
    def sign(self) -> int:
        return 1 if self.deviation > 0 else -1


@dataclass
class Alert:
    alert_id: str
    detector: str
    indicateur: str
    table: str
    module: str
    perimetre: dict[str, str]  # clés techniques : {'region_id': 'REG09'}
    perimetre_libelle: str  # « Souss-Massa (REG09) »
    periode: str  # « février 2023 » ou « janvier à mars 2024 »
    mois: list[str]  # ['2023-02']
    observe: float
    attendu: float
    ecart_pct: float
    z_max: float
    severite: str
    sens: str
    message: str
    sql: str
    sources: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


# ------------------------------------------------------------------------------
# 1. Calcul des écarts
# ------------------------------------------------------------------------------


def _fetch(con, det: Detector):
    keys = ", ".join(det.keys)
    den = det.denominator or "COUNT(*) * 0 + 1"
    sql = (
        f"SELECT {keys}, YEAR(date) AS y, MONTH(date) AS m, {det.numerator} AS num, {den} AS den "
        f"FROM {det.table} GROUP BY {keys}, y, m"
    )
    return con.execute(sql).fetchall()


def _robust_scale(values: Sequence[float]) -> float:
    """MAD × 1,4826 : dispersion « normale » des écarts, insensible aux valeurs extrêmes."""
    if not values:
        return 0.0
    med = statistics.median(values)
    mad = statistics.median(abs(v - med) for v in values)
    return 1.4826 * mad


def compute_cells(con, det: Detector) -> list[Cell]:
    rows = _fetch(con, det)
    nk = len(det.keys)
    totals: dict[tuple[int, int], list[float]] = {}
    for *k, y, m, num, den in rows:
        t = totals.setdefault((y, m), [0.0, 0.0])
        t[0] += num or 0
        t[1] += den or 0

    # part relative r = v / P (P = les autres cellules du même mois)
    ratios: dict[tuple[tuple[str, ...], int], dict[int, tuple[float, float, float]]] = {}
    for row in rows:
        k, (y, m, num, den) = tuple(row[:nk]), row[nk:]
        if not den or not num:
            continue
        peers_num, peers_den = totals[(y, m)][0] - num, totals[(y, m)][1] - den
        if peers_num <= 0 or peers_den <= 0:
            continue
        v, p = num / den, peers_num / peers_den
        ratios.setdefault((k, m), {})[y] = (v, p, v / p)

    cells: list[Cell] = []
    for (k, m), by_year in ratios.items():
        if len(by_year) < MIN_ANNEES:
            continue
        ref = statistics.median(r for _, _, r in by_year.values())
        for y, (v, p, r) in by_year.items():
            cells.append(Cell(det, dict(zip(det.keys, k)), y, m, v * det.scale, p * ref * det.scale, r / ref - 1))

    # La cellule qui sert elle-même de médiane a un écart nul par construction :
    # on l'exclut de l'estimation de la dispersion, sinon celle-ci serait sous-estimée.
    logs = [math.log1p(c.deviation) for c in cells if c.deviation != 0]
    center = statistics.median(logs) if logs else 0.0
    scale = _robust_scale(logs) or 1e-9
    for c in cells:
        c.z = (math.log1p(c.deviation) - center) / scale
    return cells


def anomalous_cells(
    con, detectors: Sequence[Detector] = DETECTORS, z_min: float = Z_MIN, effet_min: float = EFFET_MIN
) -> list[Cell]:
    out = []
    for det in detectors:
        out += [c for c in compute_cells(con, det) if abs(c.z) >= z_min and abs(c.deviation) >= effet_min]
    return out


# ------------------------------------------------------------------------------
# 2. Niveau le plus explicatif, puis regroupement en épisodes
# ------------------------------------------------------------------------------


def _mirrors(child: Cell, parent: Cell) -> bool:
    """L'alerte détaillée ne fait que répéter l'alerte agrégée (même sens, même ampleur)."""
    return child.sign == parent.sign and abs(child.deviation - parent.deviation) <= 0.5 * abs(parent.deviation)


def most_explanatory(cells: list[Cell]) -> list[Cell]:
    drop = set()
    for i, parent in enumerate(cells):
        children = [
            j
            for j, c in enumerate(cells)
            if parent.detector.is_parent_of(c.detector)
            and (c.year, c.month) == (parent.year, parent.month)
            and all(c.keys[k] == v for k, v in parent.keys.items())
        ]
        if not children:
            continue
        mirroring = [j for j in children if _mirrors(cells[j], parent)]
        drop.update(mirroring)  # le mouvement est général : on garde l'agrégat
        if not mirroring:
            drop.add(i)  # un détail l'explique : on garde le détail
    return [c for i, c in enumerate(cells) if i not in drop]


def _episodes(cells: list[Cell]) -> list[list[Cell]]:
    groups: dict[tuple, list[Cell]] = {}
    for c in cells:
        groups.setdefault((c.detector.name, tuple(sorted(c.keys.items())), c.sign), []).append(c)
    episodes = []
    for group in groups.values():
        group.sort(key=lambda c: (c.year, c.month))
        current = [group[0]]
        for c in group[1:]:
            prev = current[-1]
            if (c.year * 12 + c.month) - (prev.year * 12 + prev.month) == 1:
                current.append(c)
            else:
                episodes.append(current)
                current = [c]
        episodes.append(current)
    return episodes


# ------------------------------------------------------------------------------
# 3. Mise en forme : message, sévérité, SQL de vérification, sources
# ------------------------------------------------------------------------------


def _severity(dev: float) -> str:
    a = abs(dev)
    return "critique" if a >= 0.25 else "élevée" if a >= 0.15 else "modérée"


def _period_label(ep: list[Cell]) -> str:
    first, last = ep[0], ep[-1]
    if len(ep) == 1:
        return f"{MOIS[first.month - 1]} {first.year}"
    if first.year == last.year:
        return f"{MOIS[first.month - 1]} à {MOIS[last.month - 1]} {last.year}"
    return f"{MOIS[first.month - 1]} {first.year} à {MOIS[last.month - 1]} {last.year}"


def _labels(keys: dict[str, str], catalog) -> str:
    parts = []
    for k, v in keys.items():
        if k == "region_id":
            parts.append(f"{catalog.region_labels.get(v, v)} ({v})")
        elif k == "market_id":
            parts.append(f"marché {catalog.market_labels.get(v, v)} ({v})")
        else:
            parts.append(v)
    return " / ".join(parts)


def _fmt(x: float, unit: str) -> str:
    s = f"{x:,.2f}" if unit else f"{x:,.0f}"
    return s.replace(",", " ").replace(".", ",") + unit


def _signed(x: float) -> str:
    return f"{x:+.1f}".replace(".", ",")


def _sql(det: Detector, keys: dict[str, str], ep: list[Cell]) -> str:
    value = (
        f"{det.numerator}"
        if not det.denominator
        else f"ROUND({det.numerator} * {det.scale} / NULLIF({det.denominator}, 0), 2)"
    )
    where = " AND ".join(f"{k} = '{v.replace(chr(39), chr(39) * 2)}'" for k, v in keys.items())
    months = ", ".join(f"'{c.year}-{c.month:02d}-01'" for c in ep)
    return (
        f"SELECT YEAR(date) AS annee, MONTH(date) AS mois, {value} AS valeur FROM {det.table} "
        f"WHERE {where} AND date IN ({months}) GROUP BY annee, mois ORDER BY annee, mois"
    )


def _build_alert(ep: list[Cell], catalog) -> Alert:
    from src.llm.provenance import explain_sql

    det, keys = ep[0].detector, ep[0].keys
    observed = sum(c.value for c in ep) / len(ep)
    expected = sum(c.expected for c in ep) / len(ep)
    dev = observed / expected - 1 if expected else 0.0
    z_max = max(ep, key=lambda c: abs(c.z)).z
    periode = _period_label(ep)
    perimetre = _labels(keys, catalog)
    sens = "hausse" if dev > 0 else "baisse"
    moyenne = " (moyenne mensuelle)" if len(ep) > 1 else ""
    sql = _sql(det, keys, ep)

    prov = explain_sql(sql)
    prov.filters = [perimetre, f"période = {periode}"]
    sources = prov.as_dict()
    sources["reference"] = (
        "part habituelle de ce périmètre par rapport à ses pairs pour le même mois "
        "(médiane des années disponibles), appliquée au niveau observé des pairs"
    )

    message = (
        f"{det.label} — {perimetre}, {periode} : {_fmt(observed, det.unit)} observé{moyenne} "
        f"contre {_fmt(expected, det.unit)} attendu ({_signed(100 * dev)} %). "
        f"{sens.capitalize()} anormale (score {_signed(z_max)})."
    )
    ident = hashlib.sha256(f"{det.name}|{sorted(keys.items())}|{ep[0].year}-{ep[0].month}".encode()).hexdigest()[:8]
    return Alert(
        alert_id=f"ALR-{ident}",
        detector=det.name,
        indicateur=det.label,
        table=det.table,
        module=sources["tables"][0]["module"] if sources.get("tables") else "",
        perimetre=dict(keys),
        perimetre_libelle=perimetre,
        periode=periode,
        mois=[f"{c.year}-{c.month:02d}" for c in ep],
        observe=round(observed, 2),
        attendu=round(expected, 2),
        ecart_pct=round(100 * dev, 1),
        z_max=round(z_max, 1),
        severite=_severity(dev),
        sens=sens,
        message=message,
        sql=sql,
        sources=sources,
    )


SEVERITY_ORDER = {"critique": 0, "élevée": 1, "modérée": 2}


def detect_alerts(
    db_path: Path = DEFAULT_DB,
    detectors: Sequence[Detector] = DETECTORS,
    z_min: float = Z_MIN,
    effet_min: float = EFFET_MIN,
) -> list[Alert]:
    """Analyse l'entrepôt complet (tâche de fond) et renvoie les alertes, les plus graves d'abord."""
    from src.semantic.catalog import get_catalog

    catalog = get_catalog()
    con = duckdb.connect(str(db_path), read_only=True)
    try:
        cells = anomalous_cells(con, detectors, z_min, effet_min)
    finally:
        con.close()
    alerts = [_build_alert(ep, catalog) for ep in _episodes(most_explanatory(cells))]
    return sorted(alerts, key=lambda a: (SEVERITY_ORDER[a.severite], -abs(a.ecart_pct)))


# ------------------------------------------------------------------------------
# 4. Diffusion selon le profil (RBAC) et traçabilité
# ------------------------------------------------------------------------------


def alerts_for_user(alerts: list[Alert], user, rbac_engine) -> list[Alert]:
    """Un profil ne voit que les alertes dont il pourrait lui-même interroger les données."""
    allowed = rbac_engine.allowed_tables(user)
    visible = [a for a in alerts if a.table in allowed]
    if user.role == "Regional":
        visible = [a for a in visible if a.perimetre.get("region_id") == user.region_id]
    return visible


def deliver(alerts: list[Alert], user, rbac_engine, audit_logger=None) -> list[Alert]:
    visible = alerts_for_user(alerts, user, rbac_engine)
    if audit_logger is not None:
        audit_logger.log_event(
            user.user_id,
            user.role,
            "ALERTES_DIFFUSEES",
            "SUCCESS",
            region_id=user.region_id,
            details={
                "nombre": len(visible),
                "alertes": [a.alert_id for a in visible],
                "masquees_hors_perimetre": len(alerts) - len(visible),
            },
        )
    return visible


def bulletin(alerts: list[Alert]) -> str:
    if not alerts:
        return "Aucune alerte sur votre périmètre."
    icons = {"critique": "🔴", "élevée": "🟠", "modérée": "🟡"}
    lines = [f"{len(alerts)} alerte(s) :"]
    for a in alerts:
        lines.append(f"{icons[a.severite]} [{a.severite}] {a.message}")
        files = ", ".join(t["fichier"] for t in a.sources.get("tables", []))
        lines.append(f"     Source : {files} (module {a.module}) — vérification : {a.sql}")
    return "\n".join(lines)


def main(argv=None):
    import argparse
    import sys

    from src.audit.audit_logger import AuditLogger
    from src.security.rbac import RBACEngine, UserContext

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Bulletin d'alertes proactives pour un profil.")
    parser.add_argument("--role", default="Direction", choices=["Direction", "Analyste", "Regional"])
    parser.add_argument("--region", default=None, help="REGxx, obligatoire pour le rôle Regional")
    parser.add_argument("--user", default="monitoring_cli")
    args = parser.parse_args(argv)

    user = UserContext(args.user, args.role, args.region)
    visible = deliver(detect_alerts(), user, RBACEngine(), AuditLogger())
    print(bulletin(visible))


if __name__ == "__main__":
    main()
