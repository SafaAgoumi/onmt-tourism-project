"""
Catalogue des données : ce qui EXISTE réellement dans l'entrepôt DuckDB.

Principe : le périmètre n'est jamais écrit à la main dans le code. Il est lu
dans l'entrepôt (dim_date, dim_market, dim_region, valeurs des colonnes
textuelles) et complété par le glossaire métier (alias : « Britanniques »,
« Agadir » -> REG09...). Si demain on ajoute le Japon dans dim_market, le
guard-rail l'accepte automatiquement, sans modifier une ligne de code.

Les référentiels de src/semantic/reference/ (pays CLDR, villes OpenFlights)
servent uniquement à RECONNAÎTRE qu'un mot est un pays ou une ville ;
c'est ce catalogue qui décide s'il est dans le périmètre.
"""

import json
import re
import unicodedata
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import duckdb
import yaml

BASE_DIR = Path(__file__).resolve().parent.parent.parent
DEFAULT_DB_PATH = BASE_DIR / "data" / "warehouse.duckdb"
GLOSSARY_PATH = BASE_DIR / "src" / "semantic" / "glossary.yaml"
REFERENCE_DIR = BASE_DIR / "src" / "semantic" / "reference"

# Colonnes textuelles dont on mémorise toutes les valeurs (au-delà, ce n'est
# plus une catégorie mais un identifiant ou un texte libre).
MAX_CATEGORICAL_DISTINCT = 1000


# ==============================================================================
# NORMALISATION DU TEXTE
# ==============================================================================


def normalize(text: str) -> str:
    """Minuscules, sans accents, apostrophes/tirets -> espaces, ponctuation supprimée.
    « Région de Tanger-Tétouan » -> « region de tanger tetouan »."""
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = text.lower().replace("’", "'")
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def contains_phrase(haystack: str, phrase: str) -> bool:
    """`phrase` apparaît-elle comme suite de mots entiers dans `haystack` (tous deux normalisés) ?"""
    return bool(phrase) and f" {phrase} " in f" {haystack} "


# ==============================================================================
# MORPHOLOGIE DES GENTILÉS (Turquie -> turcs, Japon -> japonaises, Inde -> indiens)
# ==============================================================================

# Suffixes de gentilés et d'adjectifs de nationalité en français.
DEMONYM_SUFFIXES = (
    "e",
    "es",
    "s",
    "ien",
    "iens",
    "ienne",
    "iennes",
    "en",
    "ens",
    "enne",
    "ennes",
    "ais",
    "aise",
    "aises",
    "ois",
    "oise",
    "oises",
    "ain",
    "ains",
    "aine",
    "aines",
    "an",
    "ans",
    "ane",
    "anes",
    "in",
    "ins",
    "ine",
    "ines",
    "ique",
    "iques",
    "que",
    "ques",
    "ote",
    "otes",
)
# Pour les radicaux très courts (« ind » pour Inde, « mal » pour Mali), seuls
# les suffixes longs sont permis : sinon « indique » serait pris pour l'Inde.
SHORT_STEM_SUFFIXES = ("ien", "iens", "ienne", "iennes", "ain", "ains", "aine", "aines")

# Mots qui ne désignent pas, seuls, un pays (« Îles Cocos », « République dominicaine »).
GENERIC_GEO_WORDS = {
    "ile",
    "iles",
    "republique",
    "royaume",
    "etats",
    "etat",
    "pays",
    "saint",
    "sainte",
    "nouvelle",
    "nouveau",
    "territoire",
    "territoires",
    "terres",
    "cote",
    "grande",
    "federation",
    "principaute",
    "sultanat",
    "emirats",
    "unis",
    "unie",
    "sud",
    "nord",
    "est",
    "ouest",
    "occidental",
    "occidentale",
    "centrale",
    "central",
    "des",
    "du",
    "de",
    "la",
    "le",
    "les",
    "et",
    "ras",
    "region",
    "administrative",
    "speciale",
    "mineures",
    "eloignees",
    "outre",
    "mer",
}


def _stems(word: str) -> list[str]:
    """Radicaux d'un nom de pays : turquie -> [turqu, turc], japon -> [japon]."""
    stem = word
    for ending in ("ie", "e", "a"):
        if stem.endswith(ending) and len(stem) - len(ending) >= 3:
            stem = stem[: -len(ending)]
            break
    stems = [stem]
    if stem.endswith("qu"):  # turqu -> turc, mexiqu -> mexic
        stems.append(stem[:-2] + "c")
    return stems


def word_matches_name(token: str, name_word: str) -> bool:
    """Le mot `token` de la question désigne-t-il `name_word` (ou son gentilé) ?"""
    if token == name_word:
        return True
    for stem in _stems(name_word):
        if not token.startswith(stem) or token == stem:
            continue
        suffix = token[len(stem) :]
        allowed = SHORT_STEM_SUFFIXES if len(stem) < 4 else DEMONYM_SUFFIXES
        if suffix in allowed:
            return True
    return False


def distinctive_word(normalized_name: str) -> str | None:
    """Mot porteur d'un nom composé : « coree du sud » -> « coree », « iles cocos » -> « cocos »."""
    for w in normalized_name.split():
        if w not in GENERIC_GEO_WORDS and len(w) >= 4:
            return w
    return None


def mentions_name(question_norm: str, name_norm: str) -> bool:
    """La question (normalisée) mentionne-t-elle ce nom de pays, en toutes lettres ou par un gentilé ?"""
    if contains_phrase(question_norm, name_norm):
        return True
    word = distinctive_word(name_norm)
    if word is None:
        return False
    return any(word_matches_name(tok, word) for tok in question_norm.split())


# ==============================================================================
# CATALOGUE
# ==============================================================================


@dataclass
class DataCatalog:
    years: set[int]
    markets: dict[str, str]  # nom ou alias normalisé -> market_id
    market_names: list[str]  # noms officiels (pour les messages)
    moroccan_places: dict[str, str]  # lieu normalisé -> region_id
    region_names: list[str]
    origin_cities: set[str]  # villes de départ des vols (normalisées)
    named_entities: set[str]  # événements, campagnes, partenaires, compagnies
    foreign_countries: dict[str, str]  # pays hors périmètre : nom normalisé -> nom français
    world_cities: set[str]  # villes étrangères connues (normalisées)
    categorical_values: dict[str, set[str]] = field(default_factory=dict)  # colonne -> valeurs normalisées
    # Libellés pour la reconnaissance d'entités (src/semantic/entity_linker.py)
    region_labels: dict[str, str] = field(default_factory=dict)  # REG07 -> Marrakech-Safi
    market_labels: dict[str, str] = field(default_factory=dict)  # MKT04 -> Allemagne
    entity_values: list[tuple[str, str, str]] = field(default_factory=list)  # (normalisé, colonne, valeur exacte)
    budget_aliases: dict[str, str] = field(default_factory=dict)  # « digital » -> poste budgétaire

    # --------------------------------------------------------------------------
    @classmethod
    def from_duckdb(cls, db_path: Path | None = None, glossary_path: Path | None = None) -> "DataCatalog":
        con = duckdb.connect(str(db_path or DEFAULT_DB_PATH), read_only=True)
        try:
            return cls._build(con, glossary_path or GLOSSARY_PATH)
        finally:
            con.close()

    @classmethod
    def _build(cls, con, glossary_path: Path) -> "DataCatalog":
        glossary = {}
        if glossary_path.exists():
            glossary = yaml.safe_load(glossary_path.read_text(encoding="utf-8")) or {}
        entities = glossary.get("entities", {})

        def column(sql: str) -> list:
            return [r[0] for r in con.execute(sql).fetchall() if r[0] is not None]

        # 1. Périmètre temporel
        years = {int(y) for y in column("SELECT DISTINCT year FROM dim_date")}

        # 2. Marchés émetteurs : noms et codes de dim_market + alias du glossaire
        markets: dict[str, str] = {}
        market_names = []
        market_labels: dict[str, str] = {}
        for mid, code, name in con.execute(
            "SELECT market_id, market_code, market_name FROM dim_market ORDER BY market_id"
        ).fetchall():
            markets[normalize(name)] = mid
            markets[normalize(code)] = mid
            market_names.append(name)
            market_labels[mid] = name
        for alias, mid in entities.get("marches", {}).get("mapping", {}).items():
            markets[normalize(alias)] = mid

        # 3. Territoire marocain : régions (et chaque partie de leur nom), villes du glossaire,
        #    villes de destination des vols
        places: dict[str, str] = {}
        region_names = []
        region_labels: dict[str, str] = {}
        for rid, name, pole in con.execute(
            "SELECT region_id, region_name, pole_touristique FROM dim_region ORDER BY region_id"
        ).fetchall():
            region_names.append(name)
            region_labels[rid] = name
            for label in (name, pole):  # nom de la région et pôle touristique
                places[normalize(label)] = rid
                for part in re.split(r"[-/&]", label):
                    if len(normalize(part)) >= 3:
                        places[normalize(part)] = rid
        for alias, rid in entities.get("regions", {}).get("mapping", {}).items():
            places[normalize(alias)] = rid
        for city, rid in con.execute(
            "SELECT DISTINCT destination_city, region_id FROM fact_air_connectivity"
        ).fetchall():
            places[normalize(city)] = rid
        for alias in entities.get("aeroports", {}).get("mapping", {}):
            places.setdefault(normalize(alias), "")
        places["maroc"] = ""

        # 4. Entités nommées légitimes, même si elles contiennent un nom étranger ou une année
        #    (« FITUR Madrid 2022 », « Ahead of CAN 2025 », « Ryanair »)
        named = set()
        entity_values: list[tuple[str, str, str]] = []
        for table, col in (
            ("fact_events", "event_name"),
            ("fact_campaigns", "campaign_name"),
            ("fact_partnerships", "partner_name"),
            ("fact_air_connectivity", "airline_name"),
            ("fact_budget", "budget_item"),
        ):
            for v in column(f"SELECT DISTINCT {col} FROM {table}"):
                named.add(normalize(v))
                entity_values.append((normalize(v), col, v))
        origin_cities = set()
        for city in column("SELECT DISTINCT origin_city FROM fact_air_connectivity"):
            origin_cities.add(normalize(city))
            origin_cities.add(normalize(city).split()[0])  # « londres gatwick » -> « londres »
            entity_values.append((normalize(city), "origin_city", city))
        budget_aliases = {
            normalize(a): item for a, item in entities.get("postes_budgetaires", {}).get("mapping", {}).items()
        }

        # 5. Référentiels de reconnaissance : pays et villes étrangers HORS périmètre
        countries = json.loads((REFERENCE_DIR / "countries_fr.json").read_text(encoding="utf-8"))
        in_scope = set(markets)
        foreign_countries = {
            normalize(c["name_fr"]): c["name_fr"] for c in countries if normalize(c["name_fr"]) not in in_scope
        }
        cities = json.loads((REFERENCE_DIR / "world_cities.json").read_text(encoding="utf-8"))
        world_cities = {normalize(c) for c in cities} - set(places)
        # Un mot du vocabulaire de nos propres données (« salon » dans « Salons & Workshops »,
        # « centre » dans « Centre Impérial ») n'est pas une ville étrangère, même si un
        # aéroport porte ce nom (Salon-de-Provence). Les villes de départ restent des villes.
        domain_vocab = {w for ent in named for w in ent.split()}
        for sql in (
            "SELECT DISTINCT event_type FROM fact_events",
            "SELECT DISTINCT channel FROM fact_campaigns",
            "SELECT DISTINCT partner_type FROM fact_partnerships",
            "SELECT DISTINCT destination_type FROM dim_region",
        ):
            domain_vocab.update(w for v in column(sql) for w in normalize(v).split())
        for alias in entities.get("postes_budgetaires", {}).get("mapping", {}):
            domain_vocab.update(normalize(alias).split())
        domain_vocab -= origin_cities
        world_cities -= {w for w in domain_vocab if w.rstrip("s") in world_cities or w in world_cities}
        world_cities -= {w.rstrip("s") for w in domain_vocab}

        # 6. Valeurs de toutes les colonnes textuelles catégorielles (pour vérifier le SQL généré)
        categorical: dict[str, set[str]] = {}
        for table, col in con.execute(
            "SELECT table_name, column_name FROM information_schema.columns " "WHERE data_type = 'VARCHAR'"
        ).fetchall():
            n = con.execute(f'SELECT COUNT(DISTINCT "{col}") FROM "{table}"').fetchone()[0]
            if n <= MAX_CATEGORICAL_DISTINCT:
                vals = column(f'SELECT DISTINCT "{col}" FROM "{table}"')
                categorical.setdefault(col.lower(), set()).update(normalize(str(v)) for v in vals)

        return cls(
            years=years,
            markets=markets,
            market_names=market_names,
            moroccan_places=places,
            region_names=region_names,
            origin_cities=origin_cities,
            named_entities=named,
            foreign_countries=foreign_countries,
            world_cities=world_cities,
            categorical_values=categorical,
            region_labels=region_labels,
            market_labels=market_labels,
            entity_values=entity_values,
            budget_aliases=budget_aliases,
        )


@lru_cache(maxsize=4)
def get_catalog(db_path: str | None = None) -> DataCatalog:
    """Catalogue mis en cache (construit une fois par processus, ~0,1 s)."""
    return DataCatalog.from_duckdb(Path(db_path) if db_path else None)
