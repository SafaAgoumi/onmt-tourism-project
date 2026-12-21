"""
Corpus documentaire du RAG : on découpe la documentation du projet en « fiches »
(chunks) courtes, chacune avec un identifiant stable et sa source.

Une fiche = une unité de sens qu'on veut pouvoir citer :
  - kpi:<id>        une fiche par KPI (kpis.yaml) : définition, formule, SQL, seuils ;
  - table:<nom>     une fiche par table de l'entrepôt : rôle, module, fichier, colonnes ;
  - glossaire:<x>   les référentiels du glossaire (régions, marchés, aéroports, postes) ;
  - rbac:<profil>   les droits d'accès de chaque profil (config/rbac_matrix.yaml) ;
  - doc:<fichier>#<section>   chaque section « ## » des documents Markdown.

Découper par unité de sens (plutôt que tous les 500 caractères) rend les sources
citables (« fiche KPI RevPAR ») et évite de couper une formule en deux.
"""

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path

import duckdb
import yaml

from src.semantic.catalog import normalize

BASE_DIR = Path(__file__).resolve().parent.parent.parent
SEMANTIC_DIR = BASE_DIR / "src" / "semantic"
DOCS = [
    BASE_DIR / "docs" / "cahier_des_charges_pedagogique.md",
    BASE_DIR / "docs" / "architecture.md",
    BASE_DIR / "README.md",
]
DEFAULT_DB = BASE_DIR / "data" / "warehouse.duckdb"


@dataclass
class Chunk:
    id: str
    kind: str  # kpi | table | glossaire | doc
    title: str
    text: str
    source: str  # fichier (et section) d'origine, relatif au projet
    meta: dict[str, str] = field(default_factory=dict)


def _rel(path: Path) -> str:
    return path.relative_to(BASE_DIR).as_posix()


def kpi_chunks() -> list[Chunk]:
    path = SEMANTIC_DIR / "kpis.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    out = []
    for k in data.get("kpis", []):
        lines = [
            (f"KPI {k.get('name')} (code {k.get('code')}), catégorie {k.get('category')}, " f"unité {k.get('unit')}."),
            f"Définition : {k.get('description', '')}",
            f"Formule : {k.get('formula', '')}",
        ]
        if k.get("sql_template"):
            lines.append("Calcul SQL : " + " ".join(str(k["sql_template"]).split()))
        if k.get("benchmark_thresholds"):
            seuils = ", ".join(f"{n} = {v}" for n, v in k["benchmark_thresholds"].items())
            lines.append(f"Seuils de référence : {seuils}")
        out.append(
            Chunk(
                f"kpi:{k['id']}",
                "kpi",
                k.get("name", k["id"]),
                "\n".join(lines),
                f"{_rel(path)} ({k['id']})",
                {"category": str(k.get("category", ""))},
            )
        )
    return out


def table_chunks(db_path: Path = DEFAULT_DB) -> list[Chunk]:
    from src.llm.prompts import COLUMN_NOTES, TABLE_NOTES

    glossary = yaml.safe_load((SEMANTIC_DIR / "glossary.yaml").read_text(encoding="utf-8")) or {}
    modules = glossary.get("modules", {})
    con = duckdb.connect(str(db_path), read_only=True)
    try:
        cols = con.execute(
            "SELECT table_name, column_name, data_type FROM information_schema.columns "
            "WHERE table_schema = 'main' ORDER BY table_name, ordinal_position"
        ).fetchall()
    finally:
        con.close()
    by_table: dict[str, list[str]] = {}
    for t, c, dtype in cols:
        note = COLUMN_NOTES.get(c)
        by_table.setdefault(t, []).append(f"{c} ({dtype}{' : ' + note if note else ''})")
    out = []
    for t, columns in by_table.items():
        text = (
            f"Table {t} : {TABLE_NOTES.get(t, '')}. Module {modules.get(t, '?')}, "
            f"fichier data/synthetic/{t}.parquet.\nColonnes : " + "; ".join(columns)
        )
        out.append(
            Chunk(
                f"table:{t}",
                "table",
                f"Table {t}",
                text,
                f"entrepôt DuckDB ({t})",
                {"table": t, "module": modules.get(t, "")},
            )
        )
    return out


def glossary_chunks() -> list[Chunk]:
    path = SEMANTIC_DIR / "glossary.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    out = []
    for name, ent in (data.get("entities") or {}).items():
        mapping = ent.get("mapping") or {}
        pairs = ", ".join(f"{k} → {v}" for k, v in mapping.items()) if isinstance(mapping, dict) else str(mapping)
        text = (
            f"{ent.get('description', name)} (table {ent.get('table', '?')}, "
            f"colonne {ent.get('id_column', '?')}).\nCorrespondances : {pairs}"
        )
        out.append(Chunk(f"glossaire:{name}", "glossaire", f"Glossaire : {name}", text, f"{_rel(path)} ({name})"))
    return out


def rbac_chunks() -> list[Chunk]:
    path = BASE_DIR / "config" / "rbac_matrix.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    out = []
    for role, spec in (data.get("roles") or {}).items():
        tables = spec.get("tables", {})
        rows = spec.get("row_filtering", {}) or {}
        text = (
            f"Profil {role} : {spec.get('description', '')}.\n"
            f"Tables autorisées : {', '.join(tables.get('allowed', []))}.\n"
            f"Tables interdites : {', '.join(tables.get('forbidden', [])) or 'aucune'}.\n"
            f"Filtrage des lignes : {'oui, ' + str(rows.get('column', '')) if rows.get('enabled') else 'non'}"
            f"{' — ' + rows['description'] if rows.get('description') else ''}."
        )
        out.append(Chunk(f"rbac:{role}", "rbac", f"Droits d'accès du profil {role}", text, f"{_rel(path)} ({role})"))
    return out


def doc_chunks() -> list[Chunk]:
    out = []
    for path in DOCS:
        if not path.exists():
            continue
        text = path.read_text(encoding="utf-8")
        # Les blocs de code (commandes, schémas ASCII) ne sont pas des connaissances métier et
        # leurs exemples de questions parasitent la recherche : on les retire.
        text = re.sub(r"(?ms)^```.*?^```[ \t]*$", "", text)
        # découpe sur les titres « ## »
        parts = re.split(r"(?m)^## ", text)
        for part in parts[1:]:
            title, _, body = part.partition("\n")
            body = body.strip()
            if len(body) < 40:
                continue
            slug = normalize(title).replace(" ", "-")[:40].strip("-")
            out.append(
                Chunk(
                    f"doc:{path.stem}#{slug}",
                    "doc",
                    f"{path.name} — {title.strip()}",
                    f"{title.strip()}\n{body}",
                    f"{_rel(path)} § {title.strip()}",
                )
            )
    return out


def build_corpus(db_path: Path = DEFAULT_DB) -> list[Chunk]:
    chunks = kpi_chunks() + table_chunks(db_path) + glossary_chunks() + rbac_chunks() + doc_chunks()
    ids = [c.id for c in chunks]
    duplicates = {i for i in ids if ids.count(i) > 1}
    if duplicates:
        raise ValueError(f"Identifiants de fiches en double : {sorted(duplicates)}")
    return chunks


def corpus_fingerprint(chunks: list[Chunk]) -> str:
    """Change dès qu'une fiche change : sert à savoir s'il faut réindexer."""
    h = hashlib.sha256()
    for c in chunks:
        h.update(f"{c.id}\x00{c.text}\x00".encode())
    return h.hexdigest()[:16]
