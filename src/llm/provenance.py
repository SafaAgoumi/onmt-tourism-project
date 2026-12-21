"""
Provenance d'une réponse : d'où vient le chiffre ? (CPS §7.3, critère n°1 ; exigences 2 et 26)

  « Toute réponse doit citer précisément le fichier source et les filtres appliqués. »

Les sources sont EXTRAITES du SQL réellement exécuté, jamais rédigées par le LLM :
la citation décrit exactement ce qui a été calculé et ne peut pas être inventée.

  SELECT ROUND(SUM(occupied_room_nights) * 100.0 / NULLIF(SUM(available_room_nights), 0), 2)
         AS taux_occupation FROM fact_hotel_perf WHERE region_id = 'REG09' AND YEAR(date) = 2023
  ->
  Fichier  : data/synthetic/fact_hotel_perf.parquet (table fact_hotel_perf, module Performance)
  Filtres  : région = Souss-Massa (REG09) ; année = 2023
  Formule  : taux_occupation = somme(chambres louées x jours) × 100 / somme(chambres disponibles x jours)

Dans la version pédagogique, chaque table de l'entrepôt correspond à un fichier Parquet
de data/synthetic/, l'équivalent des fichiers QVD de Qlik Sense dans le CPS.
"""

import re
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from pathlib import Path

import duckdb
import yaml

from src.semantic.catalog import DataCatalog, get_catalog

BASE_DIR = Path(__file__).resolve().parent.parent.parent
DEFAULT_DB_PATH = BASE_DIR / "data" / "warehouse.duckdb"
GLOSSARY_PATH = BASE_DIR / "src" / "semantic" / "glossary.yaml"
DATA_FILES_DIR = "data/synthetic"

MONTHS = [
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
FUNCTION_LABELS = {"SUM": "somme", "AVG": "moyenne", "COUNT": "nombre", "MIN": "minimum", "MAX": "maximum"}
FILTER_LABELS = {
    "region_id": "région",
    "target_region_id": "région ciblée",
    "focus_region": "région ciblée",
    "market_id": "marché",
    "target_market_id": "marché ciblé",
    "budget_item": "poste budgétaire",
    "campaign_name": "campagne",
    "event_name": "événement",
    "partner_name": "partenaire",
    "airline_name": "compagnie",
    "origin_city": "ville de départ",
    "destination_city": "ville d'arrivée",
    "status": "statut",
    "year": "année",
    "market_code": "marché (code)",
    "market_name": "marché",
    "region_name": "région",
    "region_code": "région (code)",
    "destination_airport": "aéroport d'arrivée",
    "origin_airport": "aéroport de départ",
    "campaign_id": "campagne (identifiant)",
    "partnership_id": "partenariat (identifiant)",
    "channel": "canal",
    "event_type": "type d'événement",
    "destination_type": "type de destination",
    "season": "saison",
    "quarter": "trimestre",
}


@dataclass
class Provenance:
    tables: list[dict[str, str]] = field(default_factory=list)  # {table, module, fichier}
    columns: list[str] = field(default_factory=list)
    filters: list[str] = field(default_factory=list)
    formulas: list[dict[str, str]] = field(default_factory=list)  # {nom, expression}

    def as_dict(self) -> dict:
        return asdict(self)

    def as_text(self) -> str:
        lines = ["Sources :"]
        for t in self.tables:
            lines.append(f"- Fichier : {t['fichier']} (table {t['table']}, module {t['module']})")
        if self.columns:
            lines.append(f"- Champs : {', '.join(self.columns)}")
        lines.append(f"- Filtres : {' ; '.join(self.filters) if self.filters else 'aucun (ensemble des données)'}")
        for f in self.formulas:
            lines.append(f"- Formule : {f['nom']} = {f['expression']}")
        return "\n".join(lines)


# ------------------------------------------------------------------------------
# Référentiels : schéma de l'entrepôt, modules, libellés de colonnes
# ------------------------------------------------------------------------------


@lru_cache(maxsize=4)
def _schema(db_path: str) -> dict[str, list[str]]:
    con = duckdb.connect(db_path, read_only=True)
    try:
        out: dict[str, list[str]] = {}
        for t, c in con.execute(
            "SELECT table_name, column_name FROM information_schema.columns "
            "WHERE table_schema = 'main' ORDER BY table_name, ordinal_position"
        ).fetchall():
            out.setdefault(t, []).append(c)
        return out
    finally:
        con.close()


@lru_cache(maxsize=1)
def _modules() -> dict[str, str]:
    data = yaml.safe_load(GLOSSARY_PATH.read_text(encoding="utf-8")) or {}
    return data.get("modules", {})


def _column_label(column: str) -> str:
    from src.llm.prompts import COLUMN_NOTES

    return COLUMN_NOTES.get(column, column.replace("_", " "))


# ------------------------------------------------------------------------------
# Analyse du SQL
# ------------------------------------------------------------------------------


def _strip_strings_and_comments(sql: str) -> str:
    sql = re.sub(r"--[^\n]*", " ", sql)
    return re.sub(r"'(?:[^']|'')*'", "''", sql)


def _mask_strings(sql: str) -> str:
    """Même longueur que `sql`, contenu des chaînes et commentaires remplacé par des espaces :
    on cherche dans le texte masqué, on extrait dans le texte d'origine."""
    sql = re.sub(r"--[^\n]*", lambda m: " " * len(m.group(0)), sql)
    return re.sub(r"'(?:[^']|'')*'", lambda m: "'" + " " * (len(m.group(0)) - 2) + "'", sql)


def _value_label(column: str, value: str, cat: DataCatalog) -> str:
    if column in ("region_id", "target_region_id", "focus_region") and value in cat.region_labels:
        return f"{cat.region_labels[value]} ({value})"
    if column in ("market_id", "target_market_id") and value in cat.market_labels:
        return f"{cat.market_labels[value]} ({value})"
    return value


def _filters(sql: str, cat: DataCatalog) -> list[str]:
    no_comments = re.sub(r"--[^\n]*", " ", sql)
    out: list[str] = []

    def add(text):
        if text not in out:
            out.append(text)

    for col, op, val in re.findall(
        r"(?:\b\w+\.)?\b(\w+)\s*(=|<>|!=|\bI?LIKE\b)\s*'((?:[^']|'')*)'", no_comments, re.IGNORECASE
    ):
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", val):
            continue
        label = FILTER_LABELS.get(col.lower(), col)
        sign = {"=": "=", "<>": "≠", "!=": "≠"}.get(op, "contient")
        shown = val.strip("%") if sign == "contient" else _value_label(col.lower(), val, cat)
        add(f"{label} {sign} {shown}")
    for col, items in re.findall(r"(?:\b\w+\.)?\b(\w+)\s+IN\s*\(([^()]*'[^()]*)\)", no_comments, re.IGNORECASE):
        vals = [_value_label(col.lower(), v, cat) for v in re.findall(r"'((?:[^']|'')*)'", items)]
        add(f"{FILTER_LABELS.get(col.lower(), col)} ∈ {', '.join(vals)}")
    for fn, op, vals in re.findall(
        r"\b(YEAR|MONTH|QUARTER)\s*\(\s*[\w.]+\s*\)\s*(=|>=|<=|>|<|IN)\s*\(?\s*" r"(\d+(?:\s*,\s*\d+)*)",
        no_comments,
        re.IGNORECASE,
    ):
        nums = [int(v) for v in re.findall(r"\d+", vals)]
        fn = fn.upper()
        if fn == "YEAR":
            label, shown = "année", [str(n) for n in nums]
        elif fn == "MONTH":
            label, shown = "mois", [MONTHS[n - 1] if 1 <= n <= 12 else str(n) for n in nums]
        else:
            label, shown = "trimestre", [f"T{n}" for n in nums]
        sign = "∈" if op.upper() == "IN" or len(nums) > 1 else op
        add(f"{label} {sign} {', '.join(shown)}")
    for op, val in re.findall(r"(?:\b\w+\.)?\byear\s*(=|>=|<=|>|<)\s*(\d{4})", no_comments, re.IGNORECASE):
        add(f"année {op} {val}")
    for col, op, val in re.findall(
        r"(?:\b\w+\.)?\b(\w+)\s*(>=|<=|>|<)\s*'(\d{4}-\d{2}-\d{2})'", no_comments, re.IGNORECASE
    ):
        add(f"{col} {op} {val}")
    for col, op, val in re.findall(
        r"(?:\b\w+\.)?\b(\w+)\s*(>=|<=|>|<)\s*(\d+(?:\.\d+)?)\b", no_comments, re.IGNORECASE
    ):
        if col.lower() not in ("year",) and not re.search(
            rf"\b(YEAR|MONTH|QUARTER)\s*\(\s*[\w.]*{col}", no_comments, re.IGNORECASE
        ):
            add(f"{_column_label(col)} {op} {val}")
    return out


def _unwrap(expr: str, fn: str) -> str:
    """ROUND(x, 2) -> x ; NULLIF(x, 0) -> x ; COALESCE(x, 0) -> x (garde le 1er argument)."""
    pattern = re.compile(rf"\b{fn}\s*\(", re.IGNORECASE)
    while True:
        m = pattern.search(expr)
        if not m:
            return expr
        start, depth, i, comma = m.end(), 1, m.end(), None
        while i < len(expr) and depth:
            c = expr[i]
            if c == "(":
                depth += 1
            elif c == ")":
                depth -= 1
            elif c == "," and depth == 1 and comma is None:
                comma = i
            i += 1
        first = expr[start : comma if comma is not None else i - 1]
        expr = expr[: m.start()] + first.strip() + expr[i:]


def _humanize(expr: str, columns: set) -> str:
    for fn in ("ROUND", "NULLIF", "COALESCE"):
        expr = _unwrap(expr, fn)
    expr = re.sub(r"\b[A-Za-z_]\w*\.([A-Za-z_]\w*)\b", r"\1", expr)  # a.col -> col (pas « 100.0 »)
    expr = re.sub(r"\s*\*\s*1\.0\b", "", expr)  # conversion en décimal
    expr = re.sub(r"\bCOUNT\s*\(\s*DISTINCT\s+(\w+)\s*\)", r"nombre distinct(\1)", expr, flags=re.IGNORECASE)
    expr = re.sub(r"\bCOUNT\s*\(\s*\*\s*\)", "nombre de lignes", expr, flags=re.IGNORECASE)
    for fn, label in FUNCTION_LABELS.items():
        expr = re.sub(rf"\b{fn}\s*\(", f"{label}(", expr, flags=re.IGNORECASE)
    expr = re.sub(r"\b(\w+)\b", lambda m: _column_label(m.group(1)) if m.group(1) in columns else m.group(1), expr)
    expr = expr.replace("*", "×").replace("100.0", "100")
    return re.sub(r"\s+", " ", expr).strip()


def _formulas(sql: str, columns: set) -> list[dict[str, str]]:
    original = re.sub(r"--[^\n]*", lambda m: " " * len(m.group(0)), sql)
    s = _mask_strings(sql)
    out: list[dict[str, str]] = []
    renames: dict[str, str] = {}  # « est_revenue_generated_mad AS rev » : rev -> son libellé
    for m in re.finditer(r"\bAS\s+(\w+)\b", s, re.IGNORECASE):
        j, depth = m.start() - 1, 0
        while j >= 0:
            c = s[j]
            if c == ")":
                depth += 1
            elif c == "(":
                if depth == 0:
                    break
                depth -= 1
            elif (
                c == ","
                and depth == 0
                or depth == 0
                and re.search(r"\b(SELECT|DISTINCT)\s*$", s[max(0, j - 9) : j + 1], re.IGNORECASE)
            ):
                break
            j -= 1
        masked = s[j + 1 : m.start()].strip()
        expr = re.sub(r"^(SELECT|DISTINCT)\b", "", original[j + 1 : m.start()].strip(), flags=re.IGNORECASE).strip()
        plain = re.fullmatch(r"(?:SELECT\s+|DISTINCT\s+)?(?:[A-Za-z_]\w*\.)?(\w+)", masked, re.IGNORECASE)
        if plain and plain.group(1) in columns:
            renames[m.group(1)] = _column_label(plain.group(1))
            continue
        if "(" in masked and re.search(r"\b(SUM|AVG|COUNT|MIN|MAX)\s*\(|[*/]", masked, re.IGNORECASE):
            item = {"nom": m.group(1), "expression": _humanize(expr, columns)}
            if item not in out:
                out.append(item)
    return _inline_intermediates(out, renames)


def _inline_intermediates(
    formulas: list[dict[str, str]], renames: dict[str, str] | None = None
) -> list[dict[str, str]]:
    """« nights_per_arrival = n / a » avec n = somme(nuitées) : on remplace n et a par leur
    définition, puis on ne garde que les formules finales (celles qu'aucune autre n'utilise)."""
    used = set()
    resolved: dict[str, str] = dict(renames or {})
    for f in formulas:
        expr = f["expression"]
        for name, definition in resolved.items():
            pattern = rf"(?<![\w.']){re.escape(name)}(?![\w('])"
            if re.search(pattern, expr):
                used.add(name)
                expr = re.sub(pattern, lambda _m, d=definition: f"[{d}]", expr)
        resolved[f["nom"]] = expr
        f["expression"] = expr
    return [f for f in formulas if f["nom"] not in used]


def explain_sql(sql: str, catalog: DataCatalog | None = None, db_path: Path | None = None) -> Provenance:
    """Sources, champs, filtres et formules d'une requête SQL exécutée."""
    cat = catalog or get_catalog()
    schema = _schema(str(db_path or DEFAULT_DB_PATH))
    modules = _modules()
    clean = _strip_strings_and_comments(sql)
    lowered = clean.lower()

    tables = [t for t in schema if re.search(rf"\b{t}\b", lowered)]
    tables.sort(key=lambda t: (not t.startswith("fact_"), lowered.find(t)))
    columns_known = {c for t in tables for c in schema[t]}
    columns = []
    for word in re.findall(r"\b\w+\b", clean):
        if word in columns_known and word not in columns:
            columns.append(word)
    return Provenance(
        tables=[
            {"table": t, "module": modules.get(t, "?"), "fichier": f"{DATA_FILES_DIR}/{t}.parquet"} for t in tables
        ],
        columns=columns,
        filters=_filters(sql, cat),
        formulas=_formulas(sql, columns_known),
    )


# ------------------------------------------------------------------------------
# Comparaison de sources (évaluation)
# ------------------------------------------------------------------------------

KEY_FILTER_PREFIXES = ("région", "marché", "année", "mois", "trimestre")


def source_signature(sql: str, catalog: DataCatalog | None = None) -> dict[str, frozenset]:
    """Ce qui doit coïncider pour dire que deux requêtes s'appuient sur les mêmes sources :
    les tables de faits interrogées et les filtres clés (région, marché, période)."""
    p = explain_sql(sql, catalog)
    return {
        "tables": frozenset(t["table"] for t in p.tables if t["table"].startswith("fact_")),
        "filtres": frozenset(f for f in p.filters if f.startswith(KEY_FILTER_PREFIXES)),
    }


def same_sources(sql_obtained: str, sql_reference: str, catalog: DataCatalog | None = None) -> bool:
    return source_signature(sql_obtained, catalog) == source_signature(sql_reference, catalog)
