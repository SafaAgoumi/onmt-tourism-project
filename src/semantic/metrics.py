"""
Moteur de mesures : transforme une demande structurée en SQL, à partir des seules
définitions validées de metrics.yaml.

  demande = MetricQuery(mesures=["taux_occupation"], annees=[2023], par=["region"],
                        ordre="asc", limite=1)
  compile_query(demande)  ->  SQL DuckDB (une CTE par mesure, puis jointure)

Le LLM ne choisit que la STRUCTURE (quelle mesure, quels filtres, quel regroupement) ;
la formule vient d'ici. Une demande impossible à exprimer (mois sur une table annuelle,
filtre sur une dimension que la table n'a pas…) lève UnsupportedQuery : le pipeline
repasse alors au Text-to-SQL classique, il ne force jamais une réponse approchée.

Le SQL produit n'est pas exécuté ici : il suit le même chemin que le SQL du LLM
(vérification des valeurs, bac à sable RBAC, contrôle du résultat, sources).
"""

import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

METRICS_PATH = Path(__file__).resolve().parent / "metrics.yaml"
MONTHS = [
    "Janvier",
    "Février",
    "Mars",
    "Avril",
    "Mai",
    "Juin",
    "Juillet",
    "Août",
    "Septembre",
    "Octobre",
    "Novembre",
    "Décembre",
]
COMPARISONS = ("variation_pct", "variation_abs")

# Colonne filtrée par le SQL -> dimension (pour les entités reconnues dans la question)
HINT_DIMENSION = {
    "region_id": "region",
    "market_id": "marche",
    "budget_item": "poste_budgetaire",
    "campaign_name": "campagne",
    "event_name": "evenement",
    "airline_name": "compagnie",
    "origin_city": "ville_depart",
    "destination_airport": "aeroport",
}


class UnsupportedQuery(ValueError):
    """La demande ne peut pas être calculée avec les mesures définies."""


@dataclass
class MetricQuery:
    mesures: list[str]
    annees: list[int] = field(default_factory=list)
    mois: list[int] = field(default_factory=list)
    filtres: dict[str, list[str]] = field(default_factory=dict)
    par: list[str] = field(default_factory=list)
    ordre: str | None = None  # "desc" | "asc"
    limite: int | None = None
    comparer: str | None = None  # "variation_pct" | "variation_abs" (entre les 2 années)

    def as_dict(self) -> dict[str, Any]:
        return {k: v for k, v in self.__dict__.items() if v not in (None, [], {})}


@lru_cache(maxsize=2)
def load_metrics(path: str = str(METRICS_PATH)) -> dict[str, Any]:
    return yaml.safe_load(Path(path).read_text(encoding="utf-8"))


def _quote(value: Any) -> str:
    return "'" + str(value).replace("'", "''") + "'"


class MetricCompiler:
    def __init__(self, metrics: dict[str, Any] | None = None):
        m = metrics or load_metrics()
        self.metrics = m
        self.tables, self.measures, self.dimensions = m["tables"], m["mesures"], set(m["dimensions"])

    # ------------------------------------------------------------------ définitions
    def definition(self, name: str) -> dict[str, Any]:
        if name not in self.measures:
            raise UnsupportedQuery(f"mesure inconnue : {name}")
        return self.measures[name]

    def base_tables(self, name: str) -> list[str]:
        d = self.definition(name)
        kind = d.get("type", "simple")
        if kind == "ratio":
            return self.base_tables(d["num"]) + self.base_tables(d["den"])
        if kind == "part":
            return self.base_tables(d["base"])
        return [d["table"]]

    def formula(self, name: str) -> str:
        """Formule lisible, pour les sources de la réponse."""
        d = self.definition(name)
        kind = d.get("type", "simple")
        if kind == "ratio":
            factor = f" x {d['facteur']}" if str(d.get("facteur", 1)) != "1" else ""
            return f"{self.formula(d['num'])} / {self.formula(d['den'])}{factor}"
        if kind == "part":
            return f"{self.formula(d['base'])} filtré / même total tous {d['sur']} confondus x 100"
        return f"{d['expr']} sur {d['table']}"

    # ------------------------------------------------------------------ expressions
    def _dim_expr(self, table: str, dim: str) -> tuple[str, str | None]:
        """(expression SQL de la dimension pour cette table, jointure nécessaire ou None)."""
        cols = self.tables[table]
        time = cols["temps"]
        if dim in ("annee", "mois", "trimestre"):
            if time == "year":
                if dim != "annee":
                    raise UnsupportedQuery(f"{table} est un relevé annuel : pas de {dim}")
                return "t.year", None
            fn = {"annee": "YEAR", "mois": "MONTH", "trimestre": "QUARTER"}[dim]
            return f"{fn}(t.{time})", None
        if dim == "region":
            return "r.region_name", "region"
        if dim == "type_destination":
            return "r.destination_type", "region"
        if dim == "marche":
            return "mk.market_name", "marche"
        if dim in cols:
            return f"t.{cols[dim]}", None
        raise UnsupportedQuery(f"{table} n'a pas de dimension {dim}")

    def _filter_expr(self, table: str, dim: str, values: list[Any]) -> tuple[str, str | None]:
        cols = self.tables[table]
        if dim == "region":  # filtre sur l'identifiant
            if "region" not in cols:
                raise UnsupportedQuery(f"{table} n'a pas de dimension region")
            expr, join = f"t.{cols['region']}", None
        elif dim == "marche":
            if "marche" not in cols:
                raise UnsupportedQuery(f"{table} n'a pas de dimension marche")
            expr, join = f"t.{cols['marche']}", None
        else:
            expr, join = self._dim_expr(table, dim)
        if dim in ("annee", "mois", "trimestre"):
            vals = [str(int(v)) for v in values]
        else:
            vals = [_quote(v) for v in values]
        return (f"{expr} = {vals[0]}" if len(vals) == 1 else f"{expr} IN ({', '.join(vals)})"), join

    def _simple_cte(
        self,
        name: str,
        q: MetricQuery,
        keys: list[str],
        skip_filter: str | None = None,
        annees: list[int] | None = None,
    ) -> str:
        d = self.definition(name)
        table = d["table"]
        joins, selects, groups, conds = set(), [], [], []
        for k in keys:
            expr, join = self._dim_expr(table, k)
            selects.append(f"{expr} AS {k}")
            groups.append(expr)
            if join:
                joins.add(join)
        years = q.annees if annees is None else annees
        filters = dict(q.filtres)
        if years:
            filters["annee"] = years
        if q.mois:
            filters["mois"] = q.mois
        for dim, values in filters.items():
            if dim == skip_filter or not values:
                continue
            cond, join = self._filter_expr(table, dim, values)
            conds.append(cond)
            if join:
                joins.add(join)
        cols = self.tables[table]
        sql = f"SELECT {', '.join(selects + [d['expr'] + ' AS v'])} FROM {table} t"
        if "region" in joins:
            sql += f" JOIN dim_region r ON t.{cols['region']} = r.region_id"
        if "marche" in joins:
            sql += f" JOIN dim_market mk ON t.{cols['marche']} = mk.market_id"
        if conds:
            sql += " WHERE " + " AND ".join(conds)
        if groups:
            sql += " GROUP BY " + ", ".join(groups)
        return sql

    def _measure_ctes(
        self, name: str, q: MetricQuery, keys: list[str], prefix: str, annees: list[int] | None = None
    ) -> tuple[list[str], str]:
        """CTE(s) qui calculent la mesure par clé ; renvoie (définitions, nom de la CTE finale)."""
        d = self.definition(name)
        kind = d.get("type", "simple")
        digits = d.get("arrondi", 2 if kind in ("ratio", "part") else None)
        if kind == "simple":
            body = self._simple_cte(name, q, keys, annees=annees)
            if digits is not None:
                inner = f"{prefix}_x"
                return (
                    [
                        f"{inner} AS ({body})",
                        f"{prefix} AS (SELECT {self._cols(keys)}ROUND(v, {digits}) AS v FROM {inner})",
                    ],
                    prefix,
                )
            return [f"{prefix} AS ({body})"], prefix
        if kind == "ratio":
            n_defs, n = self._measure_ctes(d["num"], q, keys, f"{prefix}_n", annees)
            d_defs, dd = self._measure_ctes(d["den"], q, keys, f"{prefix}_d", annees)
            factor = d.get("facteur", 1)
            expr = f"ROUND({n}.v * {factor} * 1.0 / NULLIF({dd}.v, 0), {digits})"
            final = f"{prefix} AS (SELECT {self._cols(keys, n)}{expr} AS v FROM {n} {self._join(dd, keys)})"
            return [*n_defs, *d_defs, final], prefix
        if kind == "part":
            over = d["sur"]
            if not q.filtres.get(over) and over not in keys:
                raise UnsupportedQuery(f"une part de {over} demande un {over} précis ou un regroupement par {over}")
            base = d["base"]
            n_defs, n = self._measure_ctes(base, q, keys, f"{prefix}_n", annees)
            total_keys = [k for k in keys if k != over]
            total_q = MetricQuery(**{**q.__dict__, "filtres": {k: v for k, v in q.filtres.items() if k != over}})
            t_defs, t = self._measure_ctes(base, total_q, total_keys, f"{prefix}_t", annees)
            expr = f"ROUND({n}.v * 100.0 / NULLIF({t}.v, 0), {digits})"
            final = f"{prefix} AS (SELECT {self._cols(keys, n)}{expr} AS v FROM {n} {self._join(t, total_keys)})"
            return [*n_defs, *t_defs, final], prefix
        raise UnsupportedQuery(f"type de mesure inconnu : {kind}")

    @staticmethod
    def _cols(keys: list[str], alias: str | None = None) -> str:
        return "".join(f"{alias + '.' if alias else ''}{k}, " for k in keys)

    @staticmethod
    def _join(other: str, keys: list[str]) -> str:
        return f"JOIN {other} USING ({', '.join(keys)})" if keys else f"CROSS JOIN {other}"

    # ------------------------------------------------------------------ compilation
    def validate(self, q: MetricQuery) -> None:
        if not q.mesures:
            raise UnsupportedQuery("aucune mesure")
        for name in q.mesures:
            self.definition(name)
        for dim in list(q.par) + list(q.filtres):
            if dim not in self.dimensions:
                raise UnsupportedQuery(f"dimension inconnue : {dim}")
        if q.comparer:
            if q.comparer not in COMPARISONS:
                raise UnsupportedQuery(f"comparaison inconnue : {q.comparer}")
            if len(q.annees) != 2 or len(q.mesures) != 1:
                raise UnsupportedQuery("une comparaison porte sur une mesure et deux années")
            if "annee" in q.par:
                raise UnsupportedQuery("comparaison et regroupement par année sont incompatibles")
        if q.ordre not in (None, "asc", "desc"):
            raise UnsupportedQuery(f"ordre inconnu : {q.ordre}")

    def compile(self, q: MetricQuery) -> str:
        self.validate(q)
        keys = list(dict.fromkeys(q.par))
        ctes: list[str] = []
        if q.comparer:
            name = q.mesures[0]
            y1, y2 = sorted(int(y) for y in q.annees)
            a_defs, a = self._measure_ctes(name, q, keys, "m_a", annees=[y1])
            b_defs, b = self._measure_ctes(name, q, keys, "m_b", annees=[y2])
            ctes = a_defs + b_defs
            change = (
                f"ROUND(({b}.v - {a}.v) * 100.0 / NULLIF({a}.v, 0), 2)"
                if q.comparer == "variation_pct"
                else f"ROUND({b}.v - {a}.v, 2)"
            )
            outputs = [f"{a}.v AS {name}_{y1}", f"{b}.v AS {name}_{y2}", f"{change} AS {q.comparer}"]
            source, order_col = f"{a} {self._join(b, keys)}", q.comparer
            first = a
        else:
            outputs, joined = [], []
            for i, name in enumerate(q.mesures):
                defs, cte = self._measure_ctes(name, q, keys, f"m{i}")
                ctes += defs
                outputs.append(f"{cte}.v AS {name}")
                joined.append(cte)
            first = joined[0]
            source = first + "".join(f" {self._join(c, keys)}" for c in joined[1:])
            order_col = q.mesures[0]
        selects = [
            f"list_extract({_quote_list(MONTHS)}, {first}.mois) AS mois" if k == "mois" else f"{first}.{k}"
            for k in keys
        ]
        sql = f"WITH {', '.join(ctes)} SELECT {', '.join(selects + outputs)} FROM {source}"
        if q.ordre:
            sql += f" ORDER BY {order_col} {q.ordre.upper()} NULLS LAST"
        elif keys:
            sql += " ORDER BY " + ", ".join(f"{first}.{k}" for k in keys)
        if q.limite:
            sql += f" LIMIT {int(q.limite)}"
        return sql + ";"


def _quote_list(values: list[str]) -> str:
    return "[" + ", ".join(_quote(v) for v in values) + "]"


def normalize_filters(filters: dict[str, list[str]], catalog=None) -> dict[str, list[str]]:
    """Remplace les noms lisibles par les identifiants de l'entrepôt quand c'est sans
    ambiguïté (« Agadir » -> REG09, « Allemagne » -> MKT04, « digital » -> poste exact).
    Une valeur inconnue est laissée telle quelle : la vérification des valeurs (couche B)
    la refusera, comme dans le Text-to-SQL."""
    from src.semantic.catalog import get_catalog, normalize

    cat = catalog or get_catalog()
    exact = {(col, n): v for n, col, v in cat.entity_values}
    out: dict[str, list[str]] = {}
    for dim, values in filters.items():
        fixed = []
        for v in values:
            n = normalize(str(v))
            if dim == "region" and not re.fullmatch(r"REG\d{2}", str(v)):
                v = cat.moroccan_places.get(n) or v
            elif dim == "marche" and not re.fullmatch(r"MKT\d{2}", str(v)):
                v = cat.markets.get(n) or v
            elif dim == "poste_budgetaire":
                v = exact.get(("budget_item", n)) or cat.budget_aliases.get(n) or v
            else:
                col = {
                    "campagne": "campaign_name",
                    "evenement": "event_name",
                    "compagnie": "airline_name",
                    "ville_depart": "origin_city",
                }.get(dim)
                v = exact.get((col, n), v) if col else v
            fixed.append(v)
        out[dim] = list(dict.fromkeys(fixed))
    return out
