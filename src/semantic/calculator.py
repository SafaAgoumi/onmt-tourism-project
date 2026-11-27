"""
Calculateur Déterministe de la Couche Sémantique - ONMT Tourism Copilot
Implémente les calculs exacts des 15 KPIs essentiels sur DuckDB
"""

import math
from pathlib import Path
from typing import Optional, Dict, Any, List
import duckdb
import numpy as np

BASE_DIR = Path(__file__).resolve().parent.parent.parent
DEFAULT_DB_PATH = BASE_DIR / "data" / "warehouse.duckdb"

def get_connection(db_path: Optional[Path] = None):
    p = db_path or DEFAULT_DB_PATH
    return duckdb.connect(str(p), read_only=True)

# ==============================================================================
# 1. MODULE PERFORMANCE HÔTELIÈRE
# ==============================================================================

def calculate_revpar(con, year: Optional[int] = None, region_id: Optional[str] = None, **kwargs) -> float:
    """Calcule le RevPAR moyen (MAD) avec filtres optionnels."""
    clauses = []
    if year:
        clauses.append(f"YEAR(date) = {year}")
    if region_id:
        clauses.append(f"region_id = '{region_id}'")
    where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    
    query = f"SELECT ROUND(AVG(revpar_mad), 2) FROM fact_hotel_perf {where_sql};"
    res = con.execute(query).fetchone()[0]
    return float(res) if res is not None else 0.0

def calculate_adr(con, year: Optional[int] = None, region_id: Optional[str] = None, **kwargs) -> float:
    """Calcule le Prix Moyen par Chambre louée ADR (MAD)."""
    clauses = []
    if year:
        clauses.append(f"YEAR(date) = {year}")
    if region_id:
        clauses.append(f"region_id = '{region_id}'")
    where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    
    query = f"SELECT ROUND(AVG(adr_mad), 2) FROM fact_hotel_perf {where_sql};"
    res = con.execute(query).fetchone()[0]
    return float(res) if res is not None else 0.0

def calculate_occupancy_rate(con, year: Optional[int] = None, region_id: Optional[str] = None, **kwargs) -> float:
    """Calcule le Taux d'Occupation Hôtelier (TO en %)."""
    clauses = []
    if year:
        clauses.append(f"YEAR(date) = {year}")
    if region_id:
        clauses.append(f"region_id = '{region_id}'")
    where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    
    query = f"""
        SELECT ROUND(SUM(occupied_room_nights) * 100.0 / NULLIF(SUM(available_room_nights), 0), 2) 
        FROM fact_hotel_perf {where_sql};
    """
    res = con.execute(query).fetchone()[0]
    return float(res) if res is not None else 0.0

def calculate_alos(con, year: Optional[int] = None, region_id: Optional[str] = None, **kwargs) -> float:
    """Calcule la Durée Moyenne de Séjour (ALOS / DMS en jours)."""
    clauses = []
    if year:
        clauses.append(f"YEAR(date) = {year}")
    if region_id:
        clauses.append(f"region_id = '{region_id}'")
    where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    
    query = f"""
        WITH arr AS (
            SELECT SUM(arrivals_count) as a FROM fact_arrivals {where_sql}
        ),
        nit AS (
            SELECT SUM(overnight_stays) as n FROM fact_hotel_perf {where_sql}
        )
        SELECT ROUND(nit.n * 1.0 / NULLIF(arr.a, 0), 2) FROM arr, nit;
    """
    res = con.execute(query).fetchone()[0]
    return float(res) if res is not None else 0.0

def calculate_domestic_share(con, year: Optional[int] = None, region_id: Optional[str] = None, **kwargs) -> float:
    """Calcule la Part du Tourisme Interne (PTI en %)."""
    clauses = []
    if year:
        clauses.append(f"YEAR(date) = {year}")
    if region_id:
        clauses.append(f"region_id = '{region_id}'")
    where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    
    query = f"""
        SELECT ROUND(SUM(domestic_overnights) * 100.0 / NULLIF(SUM(total_overnights), 0), 2)
        FROM fact_domestic_vs_intl {where_sql};
    """
    res = con.execute(query).fetchone()[0]
    return float(res) if res is not None else 0.0

def calculate_bed_occupancy(con, year: int = 2023, region_id: Optional[str] = None, **kwargs) -> float:
    """Calcule le Taux d'Utilisation des Lits (PTR en %)."""
    clauses_cap = [f"year = {year}"]
    clauses_perf = [f"YEAR(date) = {year}"]
    if region_id:
        clauses_cap.append(f"region_id = '{region_id}'")
        clauses_perf.append(f"region_id = '{region_id}'")
        
    w_cap = "WHERE " + " AND ".join(clauses_cap)
    w_perf = "WHERE " + " AND ".join(clauses_perf)
    
    query = f"""
        WITH cap AS (
            SELECT SUM(total_beds) as b FROM fact_capacity {w_cap}
        ),
        nit AS (
            SELECT SUM(overnight_stays) as n FROM fact_hotel_perf {w_perf}
        )
        SELECT ROUND(nit.n * 100.0 / NULLIF(cap.b * 365, 0), 2) FROM cap, nit;
    """
    res = con.execute(query).fetchone()[0]
    return float(res) if res is not None else 0.0

# ==============================================================================
# 2. MODULE COMMERCIAL & AÉRIEN
# ==============================================================================

def calculate_market_share(con, year: int = 2023, market_id: Optional[str] = None, **kwargs) -> Any:
    """Calcule la Part de Marché (PDM en %) d'un marché ou de l'ensemble."""
    if market_id:
        query = f"""
            WITH tot AS (SELECT SUM(arrivals_count) as t FROM fact_arrivals WHERE YEAR(date) = {year})
            SELECT ROUND(SUM(arrivals_count) * 100.0 / tot.t, 2)
            FROM fact_arrivals, tot
            WHERE YEAR(date) = {year} AND market_id = '{market_id}'
            GROUP BY tot.t;
        """
        res = con.execute(query).fetchone()
        return float(res[0]) if res else 0.0
    else:
        query = f"""
            WITH tot AS (SELECT SUM(arrivals_count) as t FROM fact_arrivals WHERE YEAR(date) = {year})
            SELECT m.market_name, ROUND(SUM(a.arrivals_count) * 100.0 / tot.t, 2) as share_pct
            FROM fact_arrivals a
            JOIN dim_market m ON a.market_id = m.market_id, tot
            WHERE YEAR(a.date) = {year}
            GROUP BY m.market_name, tot.t
            ORDER BY share_pct DESC;
        """
        return con.execute(query).fetchall()

def calculate_tcam(con, year_start: int = 2022, year_end: int = 2024, **kwargs) -> float:
    """Calcule le Taux de Croissance Annuel Moyen (TCAM / CAGR en %)."""
    if "year" in kwargs and kwargs["year"]:
        year_end = kwargs["year"]
        year_start = 2022
    if year_start == year_end:
        return 0.0
        
    query = f"""
        WITH yearly AS (
            SELECT YEAR(date) as yr, SUM(arrivals_count) as total FROM fact_arrivals GROUP BY 1
        )
        SELECT ROUND((POW(y_fin.total * 1.0 / y_deb.total, 1.0 / (y_fin.yr - y_deb.yr)) - 1) * 100, 2)
        FROM yearly y_deb, yearly y_fin
        WHERE y_deb.yr = {year_start} AND y_fin.yr = {year_end};
    """
    res = con.execute(query).fetchone()[0]
    return float(res) if res is not None else 0.0

def calculate_ism(con, year: int = 2023, **kwargs) -> List[Dict[str, Any]]:
    """Calcule l'Indice de Saisonnalité Mensuelle (ISM en base 100)."""
    query = f"""
        WITH ann AS (
            SELECT SUM(arrivals_count) / 12.0 as avg_month FROM fact_arrivals WHERE YEAR(date) = {year}
        ),
        mth AS (
            SELECT MONTH(date) as m, SUM(arrivals_count) as c FROM fact_arrivals WHERE YEAR(date) = {year} GROUP BY 1
        )
        SELECT mth.m, ROUND(mth.c * 100.0 / ann.avg_month, 1) as ism
        FROM mth, ann
        ORDER BY mth.m;
    """
    rows = con.execute(query).fetchall()
    return [{"month": r[0], "ism": float(r[1])} for r in rows]

def calculate_hhi(con, year: int = 2023, **kwargs) -> float:
    """Calcule l'Indice de Concentration des Marchés (Herfindahl-Hirschman HHI)."""
    query = f"""
        WITH tot AS (
            SELECT SUM(arrivals_count) as t FROM fact_arrivals WHERE YEAR(date) = {year}
        ),
        shares AS (
            SELECT (SUM(arrivals_count) * 100.0 / tot.t) as s
            FROM fact_arrivals, tot
            WHERE YEAR(date) = {year}
            GROUP BY market_id, tot.t
        )
        SELECT ROUND(SUM(s * s), 1) FROM shares;
    """
    res = con.execute(query).fetchone()[0]
    return float(res) if res is not None else 0.0

def calculate_gini(con, year: int = 2023, **kwargs) -> float:
    """Calcule le Coefficient de Gini de Répartition Spatiale entre les 12 régions."""
    query = f"""
        SELECT SUM(arrivals_count) as arr
        FROM fact_arrivals
        WHERE YEAR(date) = {year}
        GROUP BY region_id
        ORDER BY arr ASC;
    """
    vals = [r[0] for r in con.execute(query).fetchall()]
    n = len(vals)
    if n == 0 or sum(vals) == 0:
        return 0.0
    
    # Standard Gini formula
    arr = np.array(vals, dtype=float)
    index = np.arange(1, n + 1)
    gini = (2.0 * np.sum(index * arr) / (n * np.sum(arr))) - (n + 1.0) / n
    return round(float(gini), 3)

def calculate_load_factor(con, year: Optional[int] = None, region_id: Optional[str] = None, **kwargs) -> float:
    """Calcule le Coefficient de Remplissage Aérien (Load Factor / ATI en %)."""
    clauses = []
    if year:
        clauses.append(f"YEAR(date) = {year}")
    if region_id:
        clauses.append(f"region_id = '{region_id}'")
    where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    
    query = f"""
        SELECT ROUND(SUM(passengers_count) * 100.0 / NULLIF(SUM(capacity_seats), 0), 2)
        FROM fact_air_connectivity {where_sql};
    """
    res = con.execute(query).fetchone()[0]
    return float(res) if res is not None else 0.0

# ==============================================================================
# 3. MODULE FINANCE & PILOTAGE
# ==============================================================================

def calculate_budget_execution(con, year: Optional[int] = None, region_id: Optional[str] = None, budget_item: Optional[str] = None, **kwargs) -> float:
    """Calcule le Taux d'Exécution Budgétaire (TEB en %)."""
    clauses = []
    if year:
        clauses.append(f"year = {year}")
    if region_id:
        clauses.append(f"region_id = '{region_id}'")
    if budget_item:
        clauses.append(f"budget_item = '{budget_item}'")
    where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    
    query = f"""
        SELECT ROUND(SUM(committed_amount_mad) * 100.0 / NULLIF(SUM(allocated_amount_mad), 0), 2)
        FROM fact_budget {where_sql};
    """
    res = con.execute(query).fetchone()[0]
    return float(res) if res is not None else 0.0

def calculate_cost_per_tourist(con, year: Optional[int] = 2023, region_id: Optional[str] = None, **kwargs) -> float:
    """Calcule le Coût d'Acquisition par Touriste (CAT en MAD/touriste)."""
    clauses_bgt = []
    clauses_arr = []
    if year:
        clauses_bgt.append(f"year = {year}")
        clauses_arr.append(f"YEAR(date) = {year}")
    if region_id:
        clauses_bgt.append(f"region_id = '{region_id}'")
        clauses_arr.append(f"region_id = '{region_id}'")
        
    w_bgt = ("WHERE " + " AND ".join(clauses_bgt)) if clauses_bgt else ""
    w_arr = ("WHERE " + " AND ".join(clauses_arr)) if clauses_arr else ""
    
    query = f"""
        WITH bgt AS (
            SELECT SUM(committed_amount_mad) as b FROM fact_budget {w_bgt}
        ),
        arr AS (
            SELECT SUM(arrivals_count) as a FROM fact_arrivals {w_arr}
        )
        SELECT ROUND(bgt.b * 1.0 / NULLIF(arr.a, 0), 2) FROM bgt, arr;
    """
    res = con.execute(query).fetchone()[0]
    return float(res) if res is not None else 0.0

def calculate_campaign_roi(con, campaign_id: Optional[str] = None, **kwargs) -> Any:
    """Calcule le ROI des Campagnes Marketing."""
    where_sql = f"WHERE campaign_id = '{campaign_id}'" if campaign_id else ""
    query = f"""
        SELECT 
            campaign_name,
            budget_mad,
            est_revenue_generated_mad,
            ROUND(est_revenue_generated_mad * 1.0 / NULLIF(budget_mad, 0), 2) as roi_ratio
        FROM fact_campaigns {where_sql}
        ORDER BY roi_ratio DESC;
    """
    if campaign_id:
        res = con.execute(query).fetchone()
        return float(res[3]) if res else 0.0
    return con.execute(query).fetchall()

# ==============================================================================
# DISPATCHER CENTRAL
# ==============================================================================

KPI_DISPATCH = {
    "REVPAR": calculate_revpar,
    "ADR": calculate_adr,
    "TO": calculate_occupancy_rate,
    "ALOS": calculate_alos,
    "PTI": calculate_domestic_share,
    "PTR": calculate_bed_occupancy,
    "PDM": calculate_market_share,
    "TCAM": calculate_tcam,
    "ISM": calculate_ism,
    "HHI": calculate_hhi,
    "GINI": calculate_gini,
    "ATI": calculate_load_factor,
    "TEB": calculate_budget_execution,
    "CAT": calculate_cost_per_tourist,
    "ROI": calculate_campaign_roi
}

def compute_kpi(kpi_code: str, con=None, **kwargs) -> Any:
    """Fonction générique pour appeler n'importe quel KPI par son code."""
    code = kpi_code.upper().strip()
    if code not in KPI_DISPATCH:
        raise ValueError(f"KPI code inconnu: '{kpi_code}'. Codes valides: {list(KPI_DISPATCH.keys())}")
    
    close_con = False
    if con is None:
        con = get_connection()
        close_con = True
        
    try:
        fn = KPI_DISPATCH[code]
        result = fn(con, **kwargs)
        return result
    finally:
        if close_con:
            con.close()
