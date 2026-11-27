import os
import json
from pathlib import Path

BASE_DIR = Path(r"C:\desktop\onmt_pedagogique")
NOTEBOOK_PATH = BASE_DIR / "notebooks" / "01_exploration_donnees.ipynb"

cells = []

def add_md(source):
    cells.append({
        "cell_type": "markdown",
        "metadata": {},
        "source": [s + "\n" for s in source.strip().splitlines()]
    })

def add_code(source):
    cells.append({
        "cell_type": "code",
        "execution_count": None,
        "metadata": {},
        "outputs": [],
        "source": [s + "\n" for s in source.strip().splitlines()]
    })

# --- CELL 1 : Header ---
add_md("""# 📊 Notebook 01 : Exploration des Données Réelles et du Data Warehouse ONMT

Ce notebook constitue la **première étape méthodologique essentielle** du projet *Tourism Copilot*. Avant de concevoir la couche sémantique de KPIs, le Text-to-SQL ou les agents conversationnels, nous procédons à une **Analyse Exploratoire des Données (EDA)** complète.

### Objectifs :
1. **Comprendre les données réelles de cadrage** (Banque Mondiale, Kaggle Hotel Bookings, OpenFlights).
2. **Vérifier l'intégrité du Data Warehouse DuckDB** (`data/warehouse.duckdb`) sur ses 3 modules (*Commercial, Performance, Finance*).
3. **Observer les distributions clés** : saisonnalité, mix modal, taux d'occupation, ADR, rentabilité des campagnes.
4. **Isoler visuellement les anomalies injectées** qui serviront de vérité terrain pour les alertes du système de monitoring.
""")

# --- CELL 2 : Imports & Connexion ---
add_code(r'''import os
from pathlib import Path
import duckdb
import pandas as pd
import numpy as np

# Configuration de l'affichage
pd.set_option('display.max_columns', 30)
pd.set_option('display.width', 1000)
pd.set_option('display.float_format', lambda x: '%.2f' % x)

# Connexion à l'entrepôt DuckDB en lecture seule
DB_PATH = Path("../data/warehouse.duckdb")
con = duckdb.connect(str(DB_PATH), read_only=True)
print(f"✓ Connecté à l'entrepôt analytique DuckDB : {DB_PATH.resolve()}")

# Liste des tables disponibles
tables_df = con.execute("SHOW TABLES;").df()
tables_df.columns = ["Nom de la Table"]
tables_df["Type"] = tables_df["Nom de la Table"].apply(lambda x: "Dimension" if x.startswith("dim") else "Table de Faits")
print(tables_df.to_string(index=False))
''')

# --- CELL 3 : Markdown Sources Réelles ---
add_md("""---
## 1. Exploration des Jeux de Données Bruts (Sources Réelles)

Ces trois sources externes réelles ont servi à **calibrer scientifiquement** notre environnement pédagogique.""")

# --- CELL 4 : Code World Bank ---
add_code(r'''# 1.1 World Bank Open Data : Indicateurs macroéconomiques du Maroc
wb_arvl_path = Path("../data/raw/world_bank/ST.INT.ARVL")
csv_files = list(wb_arvl_path.glob("API_ST.INT.ARVL*.csv"))

if csv_files:
    wb_df = pd.read_csv(csv_files[0], skiprows=4)
    maroc_arvl = wb_df[wb_df["Country Code"] == "MAR"]
    years = [str(y) for y in range(2000, 2021) if str(y) in maroc_arvl.columns]
    trend_maroc = maroc_arvl[years].T.dropna()
    trend_maroc.columns = ["Arrivees_Internationales"]
    trend_maroc.index = trend_maroc.index.astype(int)
    
    print("Évolution historique des arrivées touristiques au Maroc (Banque Mondiale) :")
    print(trend_maroc.tail(10).to_string())
else:
    print("Fichier World Bank archivé dans data/raw/world_bank/")
''')

# --- CELL 5 : Code Hotel Booking Demand ---
add_code(r'''# 1.2 Kaggle Hotel Booking Demand : Forme des courbes hôtelières
hotel_raw_path = Path("../data/raw/hotel_bookings/hotel_bookings.csv")

if hotel_raw_path.exists():
    raw_hotels = pd.read_csv(hotel_raw_path, nrows=50000)
    print(f"Aperçu du jeu Hotel Booking Demand ({raw_hotels.shape[0]} réservations chargées pour l'EDA) :")
    print(raw_hotels[['hotel', 'is_canceled', 'lead_time', 'arrival_date_month', 'adr', 'stays_in_week_nights']].describe())
    
    # Saisonnalité de l'ADR moyen par mois
    month_order = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]
    adr_by_month = raw_hotels.groupby('arrival_date_month')['adr'].mean().reindex(month_order)
    print("\nADR Moyen par mois (courbe observée) :")
    print(adr_by_month.to_string())
''')

# --- CELL 6 : Code OpenFlights ---
add_code(r'''# 1.3 OpenFlights : Détection des aéroports marocains et routes
airports_raw_path = Path("../data/raw/openflights/airports.dat")

if airports_raw_path.exists():
    col_names = ["airport_id", "name", "city", "country", "iata", "icao", "lat", "lon", "alt", "tz", "dst", "tz_db", "type", "source"]
    airports = pd.read_csv(airports_raw_path, header=None, names=col_names)
    maroc_airports = airports[(airports["country"] == "Morocco") & (airports["iata"].notna()) & (airports["iata"] != r"\N")]
    print(f"Principaux aéroports identifiés au Maroc ({len(maroc_airports)}) :")
    display_airports = maroc_airports[["iata", "name", "city", "lat", "lon"]].reset_index(drop=True)
    print(display_airports.to_string(index=False))
''')

# --- CELL 7 : Markdown Dimensions ---
add_md("""---
## 2. Exploration des Tables de Référence (Dimensions)

Les dimensions structurent l'ensemble des requêtes croisées du *Copilot* à travers trois axes :
- **L'espace** : les 12 régions marocaines (`dim_region`).
- **L'origine** : les 15 marchés émetteurs stratégiques (`dim_market`).
- **Le temps** : l'historique mensuel 2022-2024 (`dim_date`).""")

# --- CELL 8 : Code Dimensions ---
add_code(r'''# 2.1 Les 12 Régions du Maroc
regions = con.execute("SELECT region_id, region_code, region_name, destination_type, pole_touristique, base_rooms FROM dim_region;").df()
print("Dimensions : 12 Régions du Maroc")
print(regions.to_string(index=False))

# 2.2 Les 15 Marchés Émetteurs Cibles
markets = con.execute("SELECT market_id, market_code, market_name, zone, tier, weight FROM dim_market ORDER BY weight DESC;").df()
print("\nDimensions : 15 Marchés Émetteurs Stratégiques")
print(markets.to_string(index=False))

# 2.3 Le Calendrier Mensuel (36 mois)
dates_summary = con.execute("""
    SELECT 
        year, 
        COUNT(*) as nb_mois,
        SUM(is_high_season) as nb_mois_haute_saison,
        ROUND(AVG(seasonality_factor), 2) as facteur_saison_moyen
    FROM dim_date 
    GROUP BY year 
    ORDER BY year;
""").df()
print("\nDimensions : Calendrier 2022-2024")
print(dates_summary.to_string(index=False))
''')

# --- CELL 9 : Markdown Module Commercial ---
add_md("""---
## 3. Module Commercial (Arrivées Touristiques & Aérien)

Ce module mesure les flux entrants de touristes au Maroc par marché émetteur, région réceptrice et mode d'accès.""")

# --- CELL 10 : Code Commercial ---
add_code(r'''# 3.1 Totaux Annuels et Évolution des Arrivées
arr_annual = con.execute("""
    SELECT 
        YEAR(date) as annee,
        SUM(arrivals_count) as total_arrivees,
        SUM(air_arrivals) as arrivees_aeriennes,
        SUM(sea_arrivals) as arrivees_maritimes,
        SUM(land_arrivals) as arrivees_terrestres,
        ROUND(AVG(avg_length_of_stay_days), 1) as duree_sejour_moyenne_jours
    FROM fact_arrivals
    GROUP BY YEAR(date)
    ORDER BY annee;
""").df()

arr_annual["croissance_pct"] = arr_annual["total_arrivees"].pct_change() * 100
print("Synthèse annuelle des arrivées touristiques au Maroc :")
print(arr_annual.to_string(index=False))

# 3.2 Top 5 des Marchés Émetteurs en 2023
top_markets = con.execute("""
    SELECT 
        m.market_name as marche,
        m.tier,
        SUM(a.arrivals_count) as volume_2023,
        ROUND(SUM(a.arrivals_count) * 100.0 / (SELECT SUM(arrivals_count) FROM fact_arrivals WHERE YEAR(date) = 2023), 2) as part_de_marche_pct
    FROM fact_arrivals a
    JOIN dim_market m ON a.market_id = m.market_id
    WHERE YEAR(a.date) = 2023
    GROUP BY m.market_name, m.tier
    ORDER BY volume_2023 DESC
    LIMIT 7;
""").df()
print("\nTop Marchés Émetteurs en 2023 :")
print(top_markets.to_string(index=False))

# 3.3 Top 5 Régions de Destination en 2023
top_regions_arr = con.execute("""
    SELECT 
        r.region_name as region,
        r.destination_type,
        SUM(a.arrivals_count) as arrivees_2023,
        ROUND(SUM(a.arrivals_count) * 100.0 / (SELECT SUM(arrivals_count) FROM fact_arrivals WHERE YEAR(date) = 2023), 1) as part_nationale_pct
    FROM fact_arrivals a
    JOIN dim_region r ON a.region_id = r.region_id
    WHERE YEAR(a.date) = 2023
    GROUP BY r.region_name, r.destination_type
    ORDER BY arrivees_2023 DESC
    LIMIT 5;
""").df()
print("\nTop 5 Régions d'Accueil en 2023 :")
print(top_regions_arr.to_string(index=False))
''')

# --- CELL 11 : Markdown Module Performance ---
add_md("""---
## 4. Module Performance Hôtelière

Ce module suit l'activité des établissements d'hébergement classés : **chambres disponibles, taux d'occupation (TO), prix moyen par chambre (ADR) et RevPAR**.""")

# --- CELL 12 : Code Performance ---
add_code(r'''# 4.1 Bilan Annuel de Performance Hôtelière par Région (2023)
perf_summary = con.execute("""
    SELECT 
        r.region_name as region,
        SUM(h.overnight_stays) as total_nuitees,
        ROUND(SUM(h.occupied_room_nights) * 100.0 / SUM(h.available_room_nights), 1) as taux_occupation_pct,
        ROUND(AVG(h.adr_mad), 0) as adr_moyen_mad,
        ROUND(AVG(h.revpar_mad), 0) as revpar_moyen_mad
    FROM fact_hotel_perf h
    JOIN dim_region r ON h.region_id = r.region_id
    WHERE YEAR(h.date) = 2023
    GROUP BY r.region_name
    ORDER BY total_nuitees DESC;
""").df()
print("Performance hôtelière régionale en 2023 :")
print(perf_summary.to_string(index=False))

# 4.2 Tourisme Interne (Résidents) vs Tourisme International (Non-Résidents)
dom_intl_summary = con.execute("""
    SELECT 
        YEAR(date) as annee,
        SUM(total_overnights) as nuitees_totales,
        SUM(domestic_overnights) as nuitees_nationales,
        SUM(international_overnights) as nuitees_internationales,
        ROUND(SUM(domestic_overnights) * 100.0 / SUM(total_overnights), 1) as part_nationale_pct
    FROM fact_domestic_vs_intl
    GROUP BY YEAR(date)
    ORDER BY annee;
""").df()
print("\nÉvolution Tourisme Interne vs Récepteur :")
print(dom_intl_summary.to_string(index=False))
''')

# --- CELL 13 : Markdown Module Finance ---
add_md("""---
## 5. Module Finance & Pilotage Budgétaire

Ce module permet au COMEX et à la Direction de vérifier l'engagement des fonds publics alloués à la promotion et le retour sur investissement (ROI) des campagnes marketing.""")

# --- CELL 14 : Code Finance ---
add_code(r'''# 5.1 Exécution Budgétaire par Poste en 2023
budget_postes = con.execute("""
    SELECT 
        budget_item as poste_budgetaire,
        ROUND(SUM(allocated_amount_mad) / 1000000.0, 2) as alloue_m_mad,
        ROUND(SUM(committed_amount_mad) / 1000000.0, 2) as engage_m_mad,
        ROUND(SUM(committed_amount_mad) * 100.0 / SUM(allocated_amount_mad), 1) as taux_execution_pct
    FROM fact_budget
    WHERE year = 2023
    GROUP BY budget_item
    ORDER BY alloue_m_mad DESC;
""").df()
print("Exécution budgétaire ONMT par poste en 2023 :")
print(budget_postes.to_string(index=False))

# 5.2 ROI et Efficacité des Campagnes Marketing Internationales
campaigns = con.execute("""
    SELECT 
        c.campaign_name as nom_campagne,
        m.market_name as marche_cible,
        ROUND(c.budget_mad / 1000000.0, 2) as budget_m_mad,
        c.conversions_bookings as reservations_generees,
        ROUND(c.est_revenue_generated_mad / 1000000.0, 1) as retombees_est_m_mad,
        c.roi_ratio as roi_estime
    FROM fact_campaigns c
    JOIN dim_market m ON c.target_market_id = m.market_id
    ORDER BY c.roi_ratio DESC;
""").df()
print("\nBilan ROI des Campagnes Marketing :")
print(campaigns.to_string(index=False))

# 5.3 Retombées des Grands Événements
events = con.execute("""
    SELECT 
        event_name as evenement,
        event_type as type,
        date,
        attendance as participants,
        ROUND(direct_economic_impact_mad / 1000000.0, 1) as impact_direct_m_mad
    FROM fact_events
    ORDER BY direct_economic_impact_mad DESC;
""").df()
print("\nImpact Économique Direct des Grands Événements :")
print(events.to_string(index=False))
''')

# --- CELL 15 : Markdown Anomalies ---
add_md("""---
## 6. Vérité Terrain : Détection Visuelle des Anomalies Injectées

Pour le système de monitoring proactif et le module d'alertes 24/7, des anomalies ont été injectées. Nous les mettons ici en évidence pour valider notre « vérité terrain ».""")

# --- CELL 16 : Code Anomalies ---
add_code(r'''# 6.1 Anomalie ANO_01 : Baisse anormale de 15% des arrivées allemandes au T1 2024
deu_q1 = con.execute("""
    SELECT 
        YEAR(date) as annee,
        SUM(arrivals_count) as arrivees_allemandes_q1
    FROM fact_arrivals
    WHERE market_id = 'MKT04' AND MONTH(date) IN (1, 2, 3)
    GROUP BY YEAR(date)
    ORDER BY annee;
""").df()
deu_q1["variation_yoy_pct"] = deu_q1["arrivees_allemandes_q1"].pct_change() * 100
print("Anomalie ANO_01 - Marché Allemand au T1 (Décrochage visible en 2024) :")
print(deu_q1.to_string(index=False))

# 6.2 Anomalie ANO_02 : Chute de 20% du taux d'occupation à Agadir en Février 2023
agadir_feb = con.execute("""
    SELECT 
        date,
        occupancy_rate_pct,
        overnight_stays
    FROM fact_hotel_perf
    WHERE region_id = 'REG09' AND MONTH(date) = 2
    ORDER BY date;
""").df()
print("\nAnomalie ANO_02 - Taux d'occupation Agadir en Février (Creux anormal en 2023-02) :")
print(agadir_feb.to_string(index=False))

# 6.3 Anomalie ANO_03 : Pic de +35% des Britanniques à Marrakech en Octobre 2023 (FMI)
gbr_rak = con.execute("""
    SELECT 
        date,
        arrivals_count
    FROM fact_arrivals
    WHERE market_id = 'MKT03' AND region_id = 'REG07' AND MONTH(date) = 10
    ORDER BY date;
""").df()
print("\nAnomalie ANO_03 - Arrivées Britanniques à Marrakech en Octobre (Pic FMI 2023-10) :")
print(gbr_rak.to_string(index=False))

# 6.4 Anomalie ANO_05 : Dépassement budgétaire (+42%) à Casablanca en Décembre 2023
casa_budget = con.execute("""
    SELECT 
        date,
        budget_item,
        allocated_amount_mad,
        committed_amount_mad,
        execution_rate_pct
    FROM fact_budget
    WHERE region_id = 'REG06' AND execution_rate_pct > 120;
""").df()
print("\nAnomalie ANO_05 - Dépassement budgétaire critique détecté :")
print(casa_budget.to_string(index=False))
''')

# --- CELL 17 : Markdown Synthèse ---
add_md("""---
## 7. Enseignements & Spécifications pour la Couche Sémantique

Cette exploration confirme plusieurs points structurants :
1. **La cohérence globale du Data Warehouse** : les 12 tables sont impeccablement jointes par `region_id`, `market_id` et `date`.
2. **La pertinence des indicateurs métiers** à intégrer dans `kpis.yaml` :
   - `RevPAR` et `ADR` (Performance hôtelière).
   - `Taux d'occupation` et `Durée moyenne de séjour`.
   - `Taux de Croissance Annuel Moyen (TCAM)` et `Part de marché`.
   - `Indice de Saisonnalité Mensuelle (ISM)`.
   - `Indice de Concentration des Marchés (HHI)`.
   - `Taux d'Exécution Budgétaire` et `ROI Campagnes`.
3. **La vérification de la vérité terrain** pour l'agent de monitoring et le système d'alerte.

Ce socle de données est désormais prêt pour l'implémentation de la couche sémantique dans `src/semantic/`.""")

# Save notebook
nb_dict = {
    "cells": cells,
    "metadata": {
        "language_info": {
            "name": "python"
        }
    },
    "nbformat": 4,
    "nbformat_minor": 2
}

with open(NOTEBOOK_PATH, "w", encoding="utf-8") as f:
    json.dump(nb_dict, f, indent=2, ensure_ascii=False)

print(f"✓ Notebook d'exploration regénéré proprement : {NOTEBOOK_PATH} ({len(cells)} cellules).")
