"""
Guard-rails de refus : « refuser plutôt qu'inventer » (CPS ONMT, exigence 26).

Trois couches successives, chacune pilotée par le catalogue des données
(src/semantic/catalog.py) et non par une liste de pièges écrite à la main :

  Couche A — AVANT le LLM, sur la question (ScopeGuardRail)
      Repère les années, pays et territoires cités et vérifie qu'ils existent
      dans l'entrepôt. Déterministe, gratuit, explicable.

  Couche B — APRÈS le LLM, sur le SQL généré (SQLGroundingCheck)
      Chaque valeur filtrée (market_name = 'Japon', budget_item = 'Hélicoptères',
      YEAR(date) = 2019) doit exister dans la colonne visée. Attrape les
      hallucinations du LLM que la couche A n'a pas vues.

  Couche C — APRÈS l'exécution, sur le résultat (check_result)
      Aucune ligne, ou uniquement des NULL : on répond « pas de donnée »,
      jamais « 0 ».

Limite assumée : un concept absent du modèle (« touristes martiens »,
« taux de satisfaction ») ne contient aucune entité vérifiable ; seul le LLM
peut le refuser, et c'est mesuré à part (eval/run_guardrail_eval.py).

Remarque : ces couches sont des contrôles de QUALITÉ. Si l'une d'elles rate un
cas, la réponse est moins bonne, mais aucune donnée n'est exposée. La SÉCURITÉ
(qui a le droit de voir quoi) relève du RBAC (src/security/rbac.py).
"""

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from src.semantic.catalog import DataCatalog, contains_phrase, get_catalog, mentions_name, normalize, word_matches_name


@dataclass
class GuardRailResult:
    is_allowed: bool
    refusal_reason: str | None = None
    refusal_message: str | None = None
    detected_entities: dict | None = None


def _refuse(reason: str, message: str) -> GuardRailResult:
    return GuardRailResult(is_allowed=False, refusal_reason=reason, refusal_message=f"Demande refusée : {message}")


def _fmt_years(years: Iterable[int]) -> str:
    ys = sorted(years)
    return f"{ys[0]} à {ys[-1]}" if len(ys) > 1 else str(ys[0])


def _original(query_text: str, norm_phrase: str) -> str:
    """Retrouve l'orthographe de l'utilisateur : « noumea » -> « Nouméa »."""
    words = re.findall(r"\w+", query_text)
    target = norm_phrase.split()
    n = len(target)
    for i in range(len(words) - n + 1):
        if [normalize(w) for w in words[i : i + n]] == target:
            return " ".join(words[i : i + n])
    return norm_phrase.title()


YEAR_RE = re.compile(r"\b(1[89]\d{2}|2[01]\d{2})\b")

# Marqueurs qui introduisent forcément un territoire : ce qui suit DOIT être marocain.
STRICT_PLACE_MARKERS = {"region", "ville", "province", "prefecture", "commune", "wilaya"}
# Prépositions de lieu : une ville étrangère qui les suit est une demande territoriale.
PLACE_PREPOSITIONS = {"a", "au", "aux", "dans", "de", "d", "du", "des", "depuis", "vers", "sur", "en", "pour"}
# Vocabulaire aérien : une ville de départ des vols est alors légitime.
AIR_CONTEXT = {
    "vol",
    "vols",
    "aerien",
    "aerienne",
    "aeriens",
    "aeriennes",
    "liaison",
    "liaisons",
    "route",
    "routes",
    "siege",
    "sieges",
    "passager",
    "passagers",
    "depart",
    "provenance",
    "compagnie",
    "compagnies",
    "connectivite",
    "ligne",
    "lignes",
    "load",
    "factor",
}
MASK = "_"


# ==============================================================================
# COUCHE A : la question
# ==============================================================================


class ScopeGuardRail:
    def __init__(self, catalog: DataCatalog | None = None):
        self.catalog = catalog or get_catalog()
        cat = self.catalog
        # Noms des marchés suivis, triés du plus long au plus court (« emirats arabes unis » avant « emirats »)
        self._market_phrases = sorted(cat.markets, key=len, reverse=True)
        # Pays étrangers : noms d'un seul mot d'abord, pour que « turcs » cite la Turquie
        # et non les « Îles Turques-et-Caïques »
        self._foreign = sorted(cat.foreign_countries.items(), key=lambda kv: (len(kv[0].split()), kv[0]))
        self._named = sorted(cat.named_entities, key=len, reverse=True)

    # -- utilitaires -----------------------------------------------------------
    @staticmethod
    def _mask_phrase(text: str, phrase: str) -> str:
        n = len(phrase.split())
        return re.sub(rf"(?<!\S){re.escape(phrase)}(?!\S)", " ".join([MASK] * n), text)

    def _mask_markets(self, text: str) -> str:
        """Remplace par « _ » les mots désignant un marché SUIVI (noms, alias, gentilés)."""
        for phrase in self._market_phrases:
            text = self._mask_phrase(text, phrase)
        tokens = text.split()
        single_words = [p for p in self._market_phrases if " " not in p and len(p) >= 4]
        tokens = [MASK if any(word_matches_name(t, w) for w in single_words) else t for t in tokens]
        return " ".join(tokens)

    def _year_belongs_to_entity(self, tokens: list[str], i: int) -> bool:
        """« CAN 2025 », « FITUR Madrid 2022 » : l'année fait partie du nom d'une entité existante."""
        if i == 0:
            return False
        bigram = f"{tokens[i - 1]} {tokens[i]}"
        return any(contains_phrase(e, bigram) for e in self._named)

    def _is_moroccan(self, tokens: Sequence[str], start: int) -> bool:
        for n in (3, 2, 1):
            phrase = " ".join(tokens[start : start + n])
            if phrase in self.catalog.moroccan_places or phrase.split()[0] == MASK:
                return True
        return False

    def _city_at(self, tokens: Sequence[str], start: int) -> str | None:
        for n in (3, 2, 1):
            phrase = " ".join(tokens[start : start + n])
            if len(tokens[start : start + n]) == n and phrase in self.catalog.world_cities and len(phrase) >= 4:
                return phrase
        return None

    # -- point d'entrée --------------------------------------------------------
    def inspect_query(self, query_text: str) -> GuardRailResult:
        cat = self.catalog
        q = normalize(query_text)
        tokens = q.split()

        # 1. Années : chaque année citée doit exister dans dim_date
        #    (sauf si elle fait partie du nom d'une entité réelle : « Ahead of CAN 2025 »)
        for i, tok in enumerate(tokens):
            if YEAR_RE.fullmatch(tok) and int(tok) not in cat.years and not self._year_belongs_to_entity(tokens, i):
                return _refuse(
                    "ANNEE_HORS_PERIMETRE",
                    f"l'année {tok} n'existe pas dans les données ; " f"l'entrepôt couvre {_fmt_years(cat.years)}.",
                )

        # 2. On retire les entités nommées légitimes (événements, campagnes, compagnies,
        #    partenaires) puis les marchés suivis : ce qui reste ne doit citer aucun pays étranger.
        masked = q
        for ent in self._named:
            masked = self._mask_phrase(masked, ent)
        masked = self._mask_markets(masked)

        matches = [display for norm_name, display in self._foreign if mentions_name(masked, norm_name)]
        if matches:
            # « coréens » -> Corée du Nord ET Corée du Sud : on cite les noms d'un mot d'abord,
            # puis toutes les variantes ambiguës
            single = [m for m in matches if len(normalize(m).split()) == 1]
            shown = single[:1] if single else matches[:3]
            if shown:
                display = " / ".join(shown)
                return _refuse(
                    "MARCHE_NON_SUIVI",
                    f"le marché « {display} » ne fait pas partie des {len(cat.market_names)} "
                    f"marchés émetteurs présents dans les données "
                    f"({', '.join(cat.market_names)}).",
                )

        # 3. Territoires
        mtoks = masked.split()
        air_context = any(t in AIR_CONTEXT for t in mtoks)
        for i, tok in enumerate(mtoks[:-1]):
            # 3a. « région de X », « ville de X », « province de X » : X doit être marocain
            #     (seulement la forme « marqueur + de/d/du + nom » : « la région la plus visitée » n'est pas visée)
            if tok in STRICT_PLACE_MARKERS and mtoks[i + 1] in {"de", "d", "du"}:
                j = i + 2
                while j < len(mtoks) and mtoks[j] in {"la", "le", "l"}:
                    j += 1
                if (
                    j < len(mtoks)
                    and not self._is_moroccan(mtoks, j)
                    and not mtoks[j].isdigit()
                    and mtoks[j] not in AIR_CONTEXT
                ):
                    candidate = mtoks[j]
                    if candidate in cat.world_cities or len(candidate) >= 4:
                        return _refuse(
                            "TERRITOIRE_HORS_PERIMETRE",
                            f"« {_original(query_text, candidate)} » n'est pas l'une des "
                            f"{len(cat.region_names)} régions marocaines couvertes par les données.",
                        )
            # 3b. « à Lyon », « depuis Tokyo » : ville étrangère après une préposition de lieu
            if tok in PLACE_PREPOSITIONS:
                city = self._city_at(mtoks, i + 1)
                if city is None or self._is_moroccan(mtoks, i + 1):
                    continue
                if air_context and city in cat.origin_cities:
                    continue  # « vols au départ de Lyon » : liaison existante
                if city in cat.origin_cities:
                    return _refuse(
                        "VILLE_HORS_CONTEXTE",
                        f"« {_original(query_text, city)} » n'apparaît dans les données que comme ville de "
                        f"départ des vols vers le Maroc ; seuls les indicateurs de connectivité "
                        f"aérienne (vols, sièges, passagers) existent pour cette ville.",
                    )
                if air_context:
                    return _refuse(
                        "VILLE_ORIGINE_INCONNUE",
                        f"aucune liaison aérienne au départ de « {_original(query_text, city)} » "
                        f"n'existe dans les données de connectivité.",
                    )
                return _refuse(
                    "TERRITOIRE_HORS_PERIMETRE",
                    f"« {_original(query_text, city)} » n'est pas un territoire marocain ; les indicateurs "
                    f"territoriaux couvrent les {len(cat.region_names)} régions du Royaume.",
                )

        return GuardRailResult(is_allowed=True)


# ==============================================================================
# COUCHE B : le SQL généré par le LLM
# ==============================================================================

_STRING_CMP = re.compile(r"(?:\b\w+\.)?\b(\w+)\s*(=|<>|!=|\bi?like\b)\s*'((?:[^']|'')*)'", re.IGNORECASE)
_IN_LIST = re.compile(r"(?:\b\w+\.)?\b(\w+)\s+in\s*\(([^()]*)\)", re.IGNORECASE)
_YEAR_CMP = re.compile(
    r"(?:\byear\s*\(\s*[\w.]+\s*\)|(?:\b\w+\.)?\byear\b)\s*(=|>=|<=|>|<|in\s*\()\s*(\d{4}(?:\s*,\s*\d{4})*)",
    re.IGNORECASE,
)
_DATE_CMP = re.compile(r"(=|>=|<=|>|<|between|and)\s*'(\d{4})-\d{2}-\d{2}'", re.IGNORECASE)


def _like_to_regex(pattern: str) -> re.Pattern:
    out = "".join(".*" if c == "%" else "." if c == "_" else re.escape(c) for c in normalize_keep_wildcards(pattern))
    return re.compile(f"^{out}$")


def normalize_keep_wildcards(pattern: str) -> str:
    parts = re.split(r"([%_])", pattern)
    return "".join(p if p in ("%", "_") else normalize(p) for p in parts)


class SQLGroundingCheck:
    def __init__(self, catalog: DataCatalog | None = None):
        self.catalog = catalog or get_catalog()

    def _value_exists(self, column: str, value: str, op: str) -> bool:
        values = self.catalog.categorical_values.get(column.lower())
        if values is None:
            return True  # colonne non catégorielle : rien à vérifier
        if op.lower() in ("like", "ilike"):
            rx = _like_to_regex(value.replace("''", "'"))
            return any(rx.match(v) for v in values)
        return normalize(value.replace("''", "'")) in values

    def columns_containing(self, value: str) -> list[str]:
        """Colonnes dont les valeurs contiennent exactement `value` (« MKT04 » -> [market_id, ...])."""
        v = normalize(value.replace("''", "'"))
        return sorted(c for c, vals in self.catalog.categorical_values.items() if v in vals)

    def _missing_value(self, col: str, value: str) -> GuardRailResult:
        """Valeur absente de la colonne visée. Si elle existe dans une AUTRE colonne, c'est une
        erreur du LLM (mauvaise colonne) et non une donnée inexistante : refus « corrigeable »,
        avec la piste à renvoyer au LLM pour une seconde tentative."""
        elsewhere = [c for c in self.columns_containing(value) if c != col.lower()]
        if elsewhere:
            r = _refuse(
                "VALEUR_MAL_PLACEE",
                f"la valeur « {value} » n'existe pas dans la colonne {col}, "
                f"mais elle existe dans : {', '.join(elsewhere)}.",
            )
            r.detected_entities = {"correctable": True}
            return r
        return _refuse("VALEUR_INEXISTANTE", f"la valeur « {value} » n'existe pas dans la colonne {col} des données.")

    def check_sql(self, sql: str) -> GuardRailResult:
        cat = self.catalog
        for col, op, value in _STRING_CMP.findall(sql):
            if op in ("<>", "!="):
                continue
            if not self._value_exists(col, value, op):
                return (
                    self._missing_value(col, value)
                    if op == "="
                    else _refuse(
                        "VALEUR_INEXISTANTE", f"la valeur « {value} » n'existe pas dans la colonne {col} des données."
                    )
                )
        for col, items in _IN_LIST.findall(sql):
            for value in re.findall(r"'((?:[^']|'')*)'", items):
                if not self._value_exists(col, value, "="):
                    return self._missing_value(col, value)
        # Années : en égalité (YEAR(date) = 2019, year IN (...)) chaque année doit exister ;
        # en bornes de plage (date < '2025-01-01'), il suffit qu'une borne tombe dans le périmètre.
        exact, bounds = [], []
        for op, grp in _YEAR_CMP.findall(sql):
            (exact if op.strip().lower() in ("=", "in (", "in(") or op.lower().startswith("in") else bounds).extend(
                int(y) for y in re.findall(r"\d{4}", grp)
            )
        for op, y in _DATE_CMP.findall(sql):
            (exact if op == "=" else bounds).append(int(y))
        for y in exact:
            if y not in cat.years:
                return _refuse(
                    "ANNEE_HORS_PERIMETRE", f"la requête porte sur {y}, absente des données ({_fmt_years(cat.years)})."
                )
        if bounds and not any(min(cat.years) <= y <= max(cat.years) for y in bounds):
            return _refuse(
                "ANNEE_HORS_PERIMETRE",
                f"la période demandée ({', '.join(map(str, sorted(set(bounds))))}) est hors des "
                f"données ({_fmt_years(cat.years)}).",
            )
        return GuardRailResult(is_allowed=True)


# ==============================================================================
# COUCHE C : le résultat
# ==============================================================================


def check_result(rows: list[Sequence[Any]]) -> GuardRailResult:
    if not rows:
        return _refuse("AUCUNE_DONNEE", "aucun enregistrement ne correspond à cette demande dans les données.")
    if all(v is None for row in rows for v in row):
        return _refuse("AUCUNE_DONNEE", "les données ne contiennent aucune valeur pour cette demande.")
    return GuardRailResult(is_allowed=True)
