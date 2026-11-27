"""
Constructeur de Prompts Spécialisés Text-to-SQL - ONMT Tourism Copilot
Injecte le schéma DuckDB, le glossaire métier et des exemples few-shot
pour contraindre le LLM à générer du SQL 100% valide et sans hallucination.
"""

from pathlib import Path
from typing import List, Dict, Any, Optional
import yaml

BASE_DIR = Path(__file__).resolve().parent.parent.parent
GLOSSARY_PATH = BASE_DIR / "src" / "semantic" / "glossary.yaml"
KPIS_PATH = BASE_DIR / "src" / "semantic" / "kpis.yaml"

SYSTEM_PROMPT_TEXT2SQL = """Tu es l'assistant analytique expert de l'Office National Marocain du Tourisme (ONMT).
Ton rôle est de traduire les questions métiers en langage naturel en requêtes SQL DuckDB exactes, optimisées et sécurisées.

### RÈGLES CRITIQUES D'EXÉCUTION :
1. Génère UNIQUEMENT une requête SQL DuckDB valide. Pas d'introduction, pas de markdown supplémentaire, pas d'explications textuelles autour du bloc SQL.
2. N'utilise QUE les 12 tables et colonnes explicitement décrites dans le schéma ci-dessous. N'invente JAMAIS de tables ni de colonnes.
3. Seules les requêtes de lecture (SELECT / WITH) sont autorisées. Toute commande d'altération (DROP, UPDATE, INSERT, DELETE) est formellement interdite.
4. GESTION DES DATES DUCKDB :
   - La colonne 'date' est de type DATE.
   - Utilise impérativement `YEAR(date) = 2023` ou `MONTH(date) = 2`, JAMAIS de `SUBSTR(date, 1, 4)`.
5. CALCULS & DIVISIONS :
   - Protège toujours les divisions contre la division par zéro avec `NULLIF(denominateur, 0)`.
   - Arrondis les montants monétaires et pourcentages avec `ROUND(..., 2)`.
6. RESPECT DU PÉRIMÈTRE :
   - Périmètre temporel : années 2022, 2023, 2024.
   - Si la question porte sur une donnée totalement inexistante dans le schéma ou hors du Maroc, réponds strictement : "REFUS : Donnée inexistante".
"""

TABLE_SCHEMAS = """
### SCHÉMA DU DATA WAREHOUSE DUCKDB (12 TABLES) :

1. dim_region (12 régions du Maroc)
   - region_id VARCHAR (ex: 'REG01'..'REG12') [CLÉ PRIMAIRE]
   - region_code VARCHAR (ex: 'TTA', 'CAS', 'MSF', 'SMA')
   - region_name VARCHAR (ex: 'Marrakech-Safi', 'Souss-Massa', 'Tanger-Tétouan-Al Hoceïma')
   - destination_type VARCHAR (ex: 'Balnéaire & Soleil', 'Culturelle & Événementielle')
   - base_rooms INTEGER

2. dim_market (15 marchés émetteurs)
   - market_id VARCHAR (ex: 'MKT01'..'MKT15') [CLÉ PRIMAIRE]
   - market_code VARCHAR (ex: 'FRA', 'ESP', 'GBR', 'DEU', 'USA')
   - market_name VARCHAR (ex: 'France', 'Espagne', 'Royaume-Uni', 'Allemagne')
   - tier VARCHAR (ex: 'Tier 1', 'Tier 2', 'Tier 3')
   - weight DOUBLE

3. dim_date (36 mois : 2022-01 à 2024-12)
   - date DATE [CLÉ PRIMAIRE]
   - year INTEGER (2022, 2023, 2024)
   - month INTEGER (1..12)
   - month_name VARCHAR ('Janvier'..'Décembre')
   - quarter VARCHAR ('Q1'..'Q4')
   - season VARCHAR ('Hiver', 'Printemps', 'Été', 'Automne')
   - is_high_season INTEGER (0 ou 1)
   - major_event VARCHAR

4. fact_arrivals (Arrivées mensuelles par marché et région)
   - arrival_id VARCHAR [CLÉ PRIMAIRE]
   - date DATE [FK -> dim_date.date]
   - market_id VARCHAR [FK -> dim_market.market_id]
   - region_id VARCHAR [FK -> dim_region.region_id]
   - arrivals_count INTEGER (volume de touristes arrivés)
   - air_arrivals INTEGER (arrivées aériennes)
   - sea_arrivals INTEGER (arrivées maritimes)
   - land_arrivals INTEGER (arrivées terrestres)
   - avg_length_of_stay_days DOUBLE (durée moyenne de séjour)

5. fact_air_connectivity (Vols et sièges mensuels par liaison)
   - connectivity_id VARCHAR [CLÉ PRIMAIRE]
   - date DATE
   - route_code VARCHAR (ex: 'AT-CDG-CMN')
   - airline_name VARCHAR (ex: 'Royal Air Maroc', 'Ryanair')
   - origin_airport VARCHAR (ex: 'CDG', 'MAD', 'LGW')
   - destination_airport VARCHAR (ex: 'CMN', 'RAK', 'AGA', 'TNG', 'FEZ')
   - region_id VARCHAR [FK -> dim_region.region_id]
   - market_id VARCHAR [FK -> dim_market.market_id]
   - flights_count INTEGER
   - capacity_seats INTEGER (total sièges offerts)
   - passengers_count INTEGER (passagers effectifs)
   - load_factor DOUBLE (taux de remplissage entre 0 et 1)

6. fact_partnerships (Accords compagnies et TO)
   - partnership_id VARCHAR [CLÉ PRIMAIRE]
   - partner_name VARCHAR (ex: 'Ryanair', 'TUI Group')
   - partner_type VARCHAR ('Compagnie Aérienne', 'Tour Opérateur', 'OTA')
   - market_id VARCHAR
   - focus_region VARCHAR
   - committed_seats INTEGER
   - onmt_support_mad DOUBLE
   - status VARCHAR ('Actif', 'Clôturé')

7. fact_hotel_perf (Performance hôtelière mensuelle par région)
   - perf_id VARCHAR [CLÉ PRIMAIRE]
   - date DATE [FK -> dim_date.date]
   - region_id VARCHAR [FK -> dim_region.region_id]
   - total_rooms INTEGER
   - available_room_nights INTEGER (chambres disponibles * jours)
   - occupied_room_nights INTEGER (chambres louées)
   - overnight_stays INTEGER (nuitées totales enregistrées)
   - occupancy_rate_pct DOUBLE (taux d'occupation en %)
   - adr_mad DOUBLE (prix moyen chambre louée en Dirhams)
   - revpar_mad DOUBLE (revenu par chambre disponible en Dirhams)
   - avg_length_of_stay DOUBLE

8. fact_capacity (Capacité hôtelière annuelle régionale)
   - capacity_id VARCHAR
   - region_id VARCHAR
   - year INTEGER
   - classified_hotels_count INTEGER
   - total_rooms INTEGER
   - total_beds INTEGER (total lits)
   - rooms_5_star INTEGER
   - rooms_4_star INTEGER
   - rooms_3_star INTEGER
   - rooms_guest_houses_riads INTEGER

9. fact_domestic_vs_intl (Nuitées internes vs internationales)
   - dom_intl_id VARCHAR
   - date DATE
   - region_id VARCHAR
   - total_overnights INTEGER
   - domestic_overnights INTEGER (tourisme local marocain)
   - international_overnights INTEGER (touristes étrangers)
   - domestic_share_pct DOUBLE (part résidents en %)

10. fact_budget (Suivi budgétaire mensuel alloué / engagé)
    - budget_id VARCHAR
    - date DATE
    - year INTEGER
    - region_id VARCHAR
    - budget_item VARCHAR ('Campagnes Digitales & Médias', 'Salons & Workshops Professionnels', 'Soutien Aérien & Co-marketing', 'Relations Publiques & Éductours', 'Événements Culturels & Sportifs')
    - allocated_amount_mad DOUBLE (budget alloué)
    - committed_amount_mad DOUBLE (budget engagé)
    - execution_rate_pct DOUBLE (engagé / alloué * 100)

11. fact_campaigns (Campagnes promotionnelles et ROI)
    - campaign_id VARCHAR
    - campaign_name VARCHAR (ex: 'Terre de Lumière - France Printemps')
    - target_market_id VARCHAR
    - target_region_id VARCHAR
    - channel VARCHAR
    - budget_mad DOUBLE
    - impressions BIGINT
    - clicks BIGINT
    - conversions_bookings INTEGER
    - est_revenue_generated_mad DOUBLE
    - roi_ratio DOUBLE (revenus générés / budget investi)

12. fact_events (Événements majeurs et impact économique)
    - event_id VARCHAR
    - event_name VARCHAR (ex: 'Assemblées Annuelles FMI/Banque Mondiale Marrakech')
    - region_id VARCHAR
    - date DATE
    - attendance INTEGER
    - direct_economic_impact_mad DOUBLE
"""

FEW_SHOT_EXAMPLES = """
### EXEMPLES FEW-SHOT D'APPRENTISSAGE :

Question : Quel est le nombre total d'arrivées touristiques au Maroc en 2023 ?
SQL :
SELECT SUM(arrivals_count) as total_arrivals FROM fact_arrivals WHERE YEAR(date) = 2023;

Question : Quel est le premier marché émetteur en volume en 2023 ?
SQL :
SELECT m.market_name, SUM(a.arrivals_count) as total_arrivals FROM fact_arrivals a JOIN dim_market m ON a.market_id = m.market_id WHERE YEAR(a.date) = 2023 GROUP BY m.market_name ORDER BY total_arrivals DESC LIMIT 1;

Question : Quel a été le taux d'occupation moyen à Marrakech en 2023 ?
SQL :
SELECT ROUND(SUM(occupied_room_nights) * 100.0 / NULLIF(SUM(available_room_nights), 0), 2) as to_marrakech FROM fact_hotel_perf WHERE region_id = 'REG07' AND YEAR(date) = 2023;

Question : Quel est le budget total engagé par l'ONMT en 2023 ?
SQL :
SELECT SUM(committed_amount_mad) as total_budget_engage_2023 FROM fact_budget WHERE year = 2023;

Question : Quelle est la part de marché de l'Allemagne en 2023 ?
SQL :
WITH tot AS (SELECT SUM(arrivals_count) as t FROM fact_arrivals WHERE YEAR(date) = 2023)
SELECT ROUND(SUM(a.arrivals_count) * 100.0 / tot.t, 2) as share_allemagne FROM fact_arrivals a JOIN dim_market m ON a.market_id = m.market_id, tot WHERE m.market_code = 'DEU' AND YEAR(a.date) = 2023 GROUP BY tot.t;
"""

def build_text2sql_prompt(user_question: str) -> str:
    """Construit le prompt complet injecté au modèle de langage."""
    return f"""{SYSTEM_PROMPT_TEXT2SQL}

{TABLE_SCHEMAS}

{FEW_SHOT_EXAMPLES}

Question utilisateur : {user_question}
SQL DuckDB :"""

def build_synthesis_prompt(user_question: str, sql_query: str, sql_results: List[Any]) -> str:
    """Construit le prompt pour synthétiser les données brutes en réponse exécutive."""
    return f"""Tu es l'analyste de l'ONMT. Rédige une réponse claire, directe et professionnelle en français pour le demandeur.

Question posée : {user_question}
Requête exécutée : {sql_query}
Données extraites : {sql_results}

Consignes :
1. Donne la réponse chiffrée immédiatement.
2. Si pertinent, ajoute une brève interprétation métier (pourcentage, tendance ou comparaison).
3. Sois concis et rigoureux."""
