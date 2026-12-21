"""
Réparation déterministe des colonnes mal placées dans le SQL généré.

Un petit modèle écrit souvent une colonne qui n'existe pas dans la table visée, alors
qu'une forme ÉQUIVALENTE existe. DuckDB le signale par une « Binder Error » précise.
On corrige alors le SQL sans repasser par le LLM, mais seulement par des réécritures
qui ne changent pas le sens de la requête :

  R1  colonne calendaire absente, date présente :
        f.year   -> YEAR(f.date)        f.month -> MONTH(f.date)
  R2  date absente, année présente (fact_capacity) :
        YEAR(c.date) ou EXTRACT(YEAR FROM c.date) -> c.year

Écartées après mesure sur les SQL réels des évaluations (eval/results/e2e_*.json) :
  - déplacer une colonne vers l'autre table de la jointure qui la possède
    (m.month_name -> d.month_name). Sur le piège « jets privés », b.market_id devenait
    m.market_id : la condition de jointure « m.market_id = m.market_id » est toujours
    vraie, la jointure devient un produit cartésien et la somme est multipliée. Sur G03,
    la part de marché passait à 100 %. Une erreur visible devenait un chiffre faux sourcé.
  - deviner un nom approchant (overnights -> overnight_stays, budget_mad ->
    allocated_amount_mad) : ce serait choisir une donnée à la place du modèle.
Ces erreurs restent pour l'auto-correction par le LLM, qui reçoit le message de DuckDB.

Le SQL réparé repasse ensuite par toutes les vérifications (couche B, RBAC, couche C).
"""

import re
from dataclasses import dataclass
from functools import lru_cache

import duckdb

SQL_KEYWORDS = {
    "on",
    "where",
    "join",
    "left",
    "right",
    "inner",
    "outer",
    "full",
    "cross",
    "group",
    "order",
    "limit",
    "having",
    "union",
    "using",
    "natural",
    "as",
    "select",
    "with",
    "and",
    "or",
    "lateral",
}
CALENDAR = {"year": "YEAR", "month": "MONTH"}

QUALIFIED_RE = re.compile(r'Table "(\w+)" does not have a column named "(\w+)"')
UNQUALIFIED_RE = re.compile(r'Referenced column "(\w+)" not found in FROM clause')
SOURCE_RE = re.compile(r"\b(?:FROM|JOIN)\s+(\w+)(?:\s+(?:AS\s+)?(\w+))?", re.IGNORECASE)


@dataclass
class Repair:
    sql: str
    rule: str  # R1 ou R2
    detail: str  # explication lisible, affichée dans le raisonnement


@lru_cache(maxsize=4)
def warehouse_columns(db_path: str) -> dict[str, frozenset[str]]:
    """Colonnes de chaque table de l'entrepôt (lues une fois par processus)."""
    con = duckdb.connect(db_path, read_only=True)
    try:
        rows = con.execute("SELECT table_name, column_name FROM information_schema.columns").fetchall()
    finally:
        con.close()
    cols: dict[str, set] = {}
    for table, col in rows:
        cols.setdefault(table.lower(), set()).add(col.lower())
    return {t: frozenset(c) for t, c in cols.items()}


def sources(sql: str, columns: dict[str, frozenset[str]]) -> dict[str, str]:
    """Alias (ou nom) -> table de l'entrepôt, pour chaque FROM / JOIN d'une vraie table.

    Les CTE et sous-requêtes ne sont pas des tables de l'entrepôt : elles sont ignorées,
    et une erreur qui les concerne n'est pas réparée."""
    out: dict[str, str] = {}
    for table, alias in SOURCE_RE.findall(sql):
        table = table.lower()
        if table not in columns:
            continue
        out[table] = table
        if alias and alias.lower() not in SQL_KEYWORDS:
            out[alias.lower()] = table
    return out


def _sub(pattern: str, repl: str, sql: str) -> str | None:
    new, n = re.subn(pattern, repl, sql, flags=re.IGNORECASE)
    return new if n else None


def repair_sql(sql: str, error: str, columns: dict[str, frozenset[str]]) -> Repair | None:
    """Une réparation sûre pour l'erreur DuckDB donnée, ou None."""
    srcs = sources(sql, columns)

    m = QUALIFIED_RE.search(error)
    if m:
        alias, col = m.group(1), m.group(2).lower()
        table = srcs.get(alias.lower())
        if table is None:
            return None
        ref = rf"(?<![\w.]){re.escape(alias)}\.{col}\b"
        # R1 : f.year -> YEAR(f.date)
        if col in CALENDAR and "date" in columns[table]:
            new = _sub(ref, f"{CALENDAR[col]}({alias}.date)", sql)
            if new:
                return Repair(
                    new,
                    "R1",
                    f"{table} n'a pas de colonne {col} : {alias}.{col} " f"remplacé par {CALENDAR[col]}({alias}.date)",
                )
        # R2 : YEAR(c.date) -> c.year
        if col == "date" and "year" in columns[table]:
            new = _r2(sql, rf"{re.escape(alias)}\.", f"{alias}.year")
            if new:
                return Repair(
                    new,
                    "R2",
                    f"{table} n'a pas de colonne date mais une colonne year : "
                    f"YEAR({alias}.date) remplacé par {alias}.year",
                )
        return None

    m = UNQUALIFIED_RE.search(error)
    if m:
        col = m.group(1).lower()
        tables = set(srcs.values())
        if len(tables) != 1:  # plusieurs tables : à quelle table rattacher ? on ne devine pas
            return None
        table = tables.pop()
        if col in CALENDAR and "date" in columns[table]:
            # year nu, sauf « AS year » (alias de sortie) et « YEAR( » (fonction)
            new = _sub(rf"(?<![\w.])(?<!AS ){col}\b(?!\s*\()", f"{CALENDAR[col]}(date)", sql)
            if new:
                return Repair(
                    new, "R1", f"{table} n'a pas de colonne {col} : " f"{col} remplacé par {CALENDAR[col]}(date)"
                )
        if col == "date" and "year" in columns[table]:
            new = _r2(sql, "", "year")
            if new:
                return Repair(
                    new,
                    "R2",
                    f"{table} n'a pas de colonne date mais une colonne year : " "YEAR(date) remplacé par year",
                )
    return None


def _r2(sql: str, prefix: str, repl: str) -> str | None:
    """YEAR(<p>date) et EXTRACT(YEAR FROM <p>date) -> <repl>, si plus aucune autre
    référence à la date ne subsiste (sinon la réécriture ne suffirait pas)."""
    new = re.sub(
        rf"\b(?:YEAR\s*\(\s*{prefix}date\s*\)|EXTRACT\s*\(\s*YEAR\s+FROM\s+{prefix}date\s*\))",
        repl,
        sql,
        flags=re.IGNORECASE,
    )
    if new == sql or re.search(rf"(?<![\w.]){prefix}date\b", new, re.IGNORECASE):
        return None
    return new
