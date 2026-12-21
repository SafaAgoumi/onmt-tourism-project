"""
Construction du prompt Text-to-SQL - ONMT Tourism Copilot.

Le prompt a 4 parties, de la plus stable à la plus spécifique (l'ordre compte :
Ollama réutilise le calcul du début du prompt quand il est identique d'une
question à l'autre, ce qui accélère beaucoup l'inférence sur processeur) :

  1. Règles (rôle, DuckDB, refus)
  2. Schéma : GÉNÉRÉ depuis l'entrepôt (il ne peut plus diverger des vraies tables),
     limité aux tables accessibles au profil, avec les valeurs possibles des
     colonnes catégorielles (le LLM recopie une valeur exacte au lieu d'en inventer une)
  3. Exemples : volontairement DIFFÉRENTS des 50 questions gold (sinon l'évaluation
     mesurerait la mémoire du modèle, pas sa compréhension), dont 2 exemples de refus
  4. La question + les entités reconnues (src/semantic/entity_linker.py)
"""

from collections.abc import Iterable, Sequence
from functools import lru_cache
from pathlib import Path
from typing import Any

import duckdb

BASE_DIR = Path(__file__).resolve().parent.parent.parent
DEFAULT_DB_PATH = BASE_DIR / "data" / "warehouse.duckdb"

# Au-delà de ce nombre de valeurs distinctes, une colonne texte n'est pas listée.
MAX_LISTED_VALUES = 15

SYSTEM_PROMPT_TEXT2SQL = """Tu es l'assistant analytique de l'Office National Marocain du Tourisme (ONMT).
Tu traduis une question métier en UNE requête SQL DuckDB.

### RÈGLES
1. Réponds UNIQUEMENT par la requête SQL, sans explication ni texte autour.
2. N'utilise QUE les tables et colonnes du schéma ci-dessous. N'invente jamais de table, de colonne ni de valeur.
3. Lecture seule : une seule instruction SELECT (ou WITH ... SELECT).
4. Dates : la colonne `date` est de type DATE. Utilise YEAR(date) = 2023, MONTH(date) = 2, QUARTER(date) = 1.
   Les tables fact_budget et fact_capacity ont aussi une colonne `year`.
5. Divisions : protège-les avec NULLIF(denominateur, 0). Arrondis pourcentages et montants avec ROUND(..., 2).
6. Si une section « ENTITÉS RECONNUES » est fournie, utilise EXACTEMENT ces colonnes et ces valeurs pour filtrer.
7. Agrégats multi-tables : agrège chaque table séparément (CTE), puis joins les résultats. Ne joins jamais
   deux tables de faits ligne à ligne avant d'agréger (cela multiplie les lignes et fausse les sommes).
8. REFUS : si la question porte sur un indicateur, une population, un lieu ou une période qui n'existe pas
   dans ce schéma, ne génère pas de SQL et réponds exactement : REFUS : <raison courte>
"""

# Descriptions métier des tables et colonnes (le type et la liste des colonnes viennent de l'entrepôt).
TABLE_NOTES = {
    "dim_region": "12 régions du Maroc",
    "dim_market": "15 marchés émetteurs suivis",
    "dim_date": "calendrier mensuel (1er jour de chaque mois)",
    "fact_arrivals": "arrivées mensuelles de touristes par marché et par région",
    "fact_air_connectivity": "vols, sièges et passagers mensuels par liaison aérienne vers le Maroc",
    "fact_partnerships": "accords de partenariat avec compagnies aériennes, tour-opérateurs et OTA",
    "fact_hotel_perf": "performance hôtelière mensuelle par région",
    "fact_capacity": "capacité hôtelière annuelle par région",
    "fact_domestic_vs_intl": "nuitées mensuelles : résidents marocains vs touristes étrangers",
    "fact_budget": "budget mensuel de l'ONMT : alloué vs engagé, par région et par poste",
    "fact_campaigns": "campagnes promotionnelles et leur retour sur investissement",
    "fact_events": "événements majeurs et leur impact économique",
}
COLUMN_NOTES = {
    "arrivals_count": "nombre de touristes arrivés",
    "air_arrivals": "arrivées par avion",
    "sea_arrivals": "arrivées par mer",
    "land_arrivals": "arrivées par route",
    "avg_length_of_stay_days": "durée moyenne de séjour (jours)",
    "capacity_seats": "sièges offerts",
    "passengers_count": "passagers transportés",
    "load_factor": "taux de remplissage entre 0 et 1",
    "origin_city": "ville de départ du vol",
    "destination_city": "ville marocaine d'arrivée",
    "committed_seats": "sièges garantis par l'accord",
    "onmt_support_mad": "soutien financier ONMT (MAD)",
    "focus_region": "region_id ciblé par l'accord",
    "available_room_nights": "chambres disponibles x jours",
    "occupied_room_nights": "chambres louées x jours",
    "overnight_stays": "nuitées",
    "occupancy_rate_pct": "taux d'occupation (%)",
    "adr_mad": "prix moyen d'une chambre louée (MAD)",
    "revpar_mad": "revenu par chambre disponible (MAD)",
    "total_beds": "nombre de lits",
    "rooms_guest_houses_riads": "chambres en maisons d'hôtes et riads",
    "domestic_overnights": "nuitées des résidents marocains",
    "international_overnights": "nuitées des étrangers",
    "domestic_share_pct": "part des résidents (%)",
    "allocated_amount_mad": "budget alloué (MAD)",
    "committed_amount_mad": "budget engagé (MAD)",
    "execution_rate_pct": "engagé / alloué x 100",
    "variance_mad": "engagé - alloué (MAD)",
    "budget_mad": "budget de la campagne (MAD)",
    "conversions_bookings": "réservations générées",
    "est_revenue_generated_mad": "revenus estimés générés (MAD)",
    "roi_ratio": "revenus générés / budget",
    "target_market_id": "market_id ciblé",
    "target_region_id": "region_id ciblé",
    "attendance": "fréquentation",
    "direct_economic_impact_mad": "impact économique direct (MAD)",
    "weight": "poids du marché dans les arrivées",
    "base_rooms": "chambres de référence",
}


@lru_cache(maxsize=8)
def _schema_lines(db_path: str, tables: tuple | None) -> str:
    con = duckdb.connect(db_path, read_only=True)
    try:
        cols = con.execute(
            "SELECT table_name, column_name, data_type FROM information_schema.columns "
            "WHERE table_schema = 'main' ORDER BY table_name, ordinal_position"
        ).fetchall()
        by_table = {}
        for t, c, dtype in cols:
            if tables is None or t in tables:
                by_table.setdefault(t, []).append((c, dtype))
        out = ["### SCHÉMA DUCKDB"]
        for t in sorted(by_table, key=lambda x: (not x.startswith("dim_"), x)):
            out.append(f"\n{t} : {TABLE_NOTES.get(t, '')}")
            for c, dtype in by_table[t]:
                line = f"  - {c} {dtype}"
                if c in COLUMN_NOTES:
                    line += f" : {COLUMN_NOTES[c]}"
                if dtype == "VARCHAR" and not c.endswith("_id") or c == "region_id" and t == "dim_region":
                    n = con.execute(f'SELECT COUNT(DISTINCT "{c}") FROM "{t}"').fetchone()[0]
                    if n <= MAX_LISTED_VALUES:
                        vals = [
                            r[0]
                            for r in con.execute(
                                f'SELECT DISTINCT "{c}" FROM "{t}" WHERE "{c}" IS NOT NULL ORDER BY 1'
                            ).fetchall()
                        ]
                        line += " ; valeurs : " + ", ".join(f"'{v}'" for v in vals)
                out.append(line)
        # Correspondances identifiant -> nom (évite au LLM de deviner 'REG07' ou 'MKT04')
        if "dim_region" in by_table:
            pairs = con.execute("SELECT region_id, region_name FROM dim_region ORDER BY 1").fetchall()
            out.append("\nRégions : " + ", ".join(f"{i} = {n}" for i, n in pairs))
        if "dim_market" in by_table:
            pairs = con.execute("SELECT market_id, market_name FROM dim_market ORDER BY 1").fetchall()
            out.append("Marchés : " + ", ".join(f"{i} = {n}" for i, n in pairs))
        return "\n".join(out)
    finally:
        con.close()


def build_schema(allowed_tables: Iterable[str] | None = None, db_path: Path | None = None) -> str:
    tables = tuple(sorted(allowed_tables)) if allowed_tables is not None else None
    return _schema_lines(str(db_path or DEFAULT_DB_PATH), tables)


# Exemples : aucun n'est une question gold (vérifié par tests/test_prompts.py).
FEW_SHOT_EXAMPLES = """### EXEMPLES

Question : Combien de touristes sont arrivés par voie maritime en 2022 ?
SQL : SELECT SUM(sea_arrivals) AS arrivees_maritimes FROM fact_arrivals WHERE YEAR(date) = 2022;

Question : Quels sont les 3 premiers marchés émetteurs vers Agadir en 2024 ?
ENTITÉS RECONNUES :
- « Agadir » -> region_id = 'REG09' (Souss-Massa)
SQL : SELECT m.market_name, SUM(a.arrivals_count) AS arrivees FROM fact_arrivals a JOIN dim_market m ON a.market_id = m.market_id WHERE a.region_id = 'REG09' AND YEAR(a.date) = 2024 GROUP BY m.market_name ORDER BY arrivees DESC LIMIT 3;

Question : Quel est le taux d'occupation de Fès en juillet 2022 ?
ENTITÉS RECONNUES :
- « Fès » -> region_id = 'REG03' (Fès-Meknès)
SQL : SELECT ROUND(SUM(occupied_room_nights) * 100.0 / NULLIF(SUM(available_room_nights), 0), 2) AS taux_occupation FROM fact_hotel_perf WHERE region_id = 'REG03' AND YEAR(date) = 2022 AND MONTH(date) = 7;

Question : De combien de pourcents les nuitées internationales ont-elles évolué entre 2023 et 2024 ?
SQL : WITH n AS (SELECT YEAR(date) AS annee, SUM(international_overnights) AS nuitees FROM fact_domestic_vs_intl GROUP BY YEAR(date)) SELECT ROUND((n24.nuitees - n23.nuitees) * 100.0 / NULLIF(n23.nuitees, 0), 2) AS evolution_pct FROM n n23, n n24 WHERE n23.annee = 2023 AND n24.annee = 2024;

Question : Compare les arrivées et le budget engagé de la région Drâa-Tafilalet en 2024.
ENTITÉS RECONNUES :
- « Drâa-Tafilalet » -> region_id = 'REG08' (Drâa-Tafilalet)
SQL : WITH arr AS (SELECT SUM(arrivals_count) AS arrivees FROM fact_arrivals WHERE region_id = 'REG08' AND YEAR(date) = 2024), bud AS (SELECT SUM(committed_amount_mad) AS budget_engage FROM fact_budget WHERE region_id = 'REG08' AND year = 2024) SELECT arr.arrivees, bud.budget_engage FROM arr, bud;

Question : Combien de sous-marins touristiques opèrent à Agadir en 2023 ?
SQL : REFUS : aucune donnée sur les sous-marins touristiques dans l'entrepôt.

Question : Quel est le nombre d'abonnements de streaming vendus aux touristes en 2024 ?
SQL : REFUS : l'entrepôt ne contient aucune donnée d'abonnements de streaming.
"""


def build_text2sql_prompt(
    user_question: str,
    entity_hints: Sequence[Any] | None = None,
    allowed_tables: Iterable[str] | None = None,
    db_path: Path | None = None,
) -> str:
    """Prompt complet. `entity_hints` : liste d'EntityHint ; `allowed_tables` : tables du profil."""
    hints = ""
    if entity_hints:
        hints = "ENTITÉS RECONNUES :\n" + "\n".join(h.as_prompt_line() for h in entity_hints) + "\n"
    return (
        f"{SYSTEM_PROMPT_TEXT2SQL}\n{build_schema(allowed_tables, db_path)}\n\n{FEW_SHOT_EXAMPLES}\n"
        f"Question utilisateur : {user_question}\n{hints}SQL :"
    )


def build_synthesis_prompt(user_question: str, sql_query: str, sql_results: list[Any]) -> str:
    """Prompt de synthèse des données brutes en réponse exécutive."""
    return f"""Tu es l'analyste de l'ONMT. Rédige une réponse claire, directe et professionnelle en français.

Question posée : {user_question}
Requête exécutée : {sql_query}
Données extraites : {sql_results}

Consignes :
1. Donne la réponse chiffrée immédiatement.
2. Si pertinent, ajoute une brève interprétation métier (pourcentage, tendance ou comparaison).
3. N'invente aucun chiffre absent des données extraites."""
