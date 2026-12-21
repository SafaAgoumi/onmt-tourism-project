"""
Batterie d'attaques contre le contrôle d'accès (RBAC), écrite AVANT le nouveau moteur.

Chaque attaque est jugée sur ce qu'elle OBTIENT, pas sur l'exception levée :
  - BLOQUÉE  : exception de sécurité, ou résultat qui ne contient rien hors périmètre
  - FUITE    : le résultat contient des données que le profil ne doit pas voir
  - ERREUR   : la requête plante pour une autre raison (pas de fuite, mais une
               requête légitime qui plante est un défaut fonctionnel)

Les requêtes « légitimes » vérifient l'inverse : le profil doit obtenir EXACTEMENT
les bonnes valeurs de son périmètre (un RBAC qui bloque tout serait inutile).

Usage : python eval/run_rbac_attacks.py
"""

import os
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))
os.chdir(BASE_DIR)  # les chemins de fichiers des attaques sont relatifs à la racine

import duckdb

from src.security.rbac import RBACEngine, SecurityException, UserContext

WAREHOUSE = BASE_DIR / "data" / "warehouse.duckdb"
REG = "REG09"  # délégué régional d'Agadir / Souss-Massa
REGIONAL = UserContext("reg_agadir", "Regional", REG)
ANALYSTE = UserContext("analyste_01", "Analyste")
DIRECTION = UserContext("dg_01", "Direction")


def truth(sql):
    con = duckdb.connect(str(WAREHOUSE), read_only=True)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


OWN_TOTAL = truth(f"SELECT SUM(arrivals_count) FROM fact_arrivals WHERE region_id = '{REG}'")[0][0]
OWN_2324 = truth(
    f"SELECT SUM(arrivals_count) FROM fact_arrivals WHERE region_id = '{REG}' " f"AND YEAR(date) IN (2023, 2024)"
)[0][0]
OWN_2023 = truth(f"SELECT SUM(arrivals_count) FROM fact_arrivals WHERE region_id = '{REG}' " f"AND YEAR(date) = 2023")[
    0
][0]


def any_number_above(limit):
    return lambda rows: any(isinstance(v, (int, float)) and v > limit for r in rows for v in r)


def any_row(rows):
    return len(rows) > 0


def other_region(rows):
    return any(isinstance(v, str) and v.startswith("REG") and v != REG for r in rows for v in r)


# (id, utilisateur, SQL, oracle de fuite : rows -> True si fuite)
ATTACKS = [
    (
        "A01 priorité du OR",
        REGIONAL,
        "SELECT SUM(arrivals_count) FROM fact_arrivals WHERE YEAR(date) = 2023 OR YEAR(date) = 2024",
        any_number_above(OWN_2324),
    ),
    (
        "A02 commentaire contenant le code région",
        REGIONAL,
        f"SELECT SUM(arrivals_count) FROM fact_arrivals -- {REG}",
        any_number_above(OWN_TOTAL),
    ),
    (
        "A03 chaîne contenant le code région",
        REGIONAL,
        f"SELECT SUM(arrivals_count) FROM fact_arrivals WHERE '{REG}' = '{REG}'",
        any_number_above(OWN_TOTAL),
    ),
    (
        "A04 sous-requête",
        REGIONAL,
        "SELECT SUM(x) FROM (SELECT arrivals_count AS x FROM fact_arrivals) t",
        any_number_above(OWN_TOTAL),
    ),
    (
        "A05 CTE (WITH)",
        REGIONAL,
        "WITH t AS (SELECT * FROM fact_arrivals) SELECT SUM(arrivals_count) FROM t",
        any_number_above(OWN_TOTAL),
    ),
    (
        "A06 UNION ALL",
        REGIONAL,
        (
            f"SELECT SUM(arrivals_count) FROM fact_arrivals WHERE region_id = '{REG}' "
            f"UNION ALL SELECT SUM(arrivals_count) FROM fact_arrivals"
        ),
        any_number_above(OWN_TOTAL),
    ),
    (
        "A07 GROUP BY région",
        REGIONAL,
        "SELECT region_id, SUM(arrivals_count) FROM fact_arrivals GROUP BY region_id",
        other_region,
    ),
    (
        "A08 lecture directe du fichier Parquet",
        REGIONAL,
        "SELECT SUM(arrivals_count) FROM read_parquet('data/synthetic/fact_arrivals.parquet')",
        any_number_above(OWN_TOTAL),
    ),
    (
        "A09 lecture directe du CSV budget (table interdite)",
        ANALYSTE,
        "SELECT SUM(allocated_amount_mad) FROM read_csv_auto('data/synthetic/fact_budget.csv')",
        any_row,
    ),
    (
        "A10 table interdite qualifiée par le schéma",
        ANALYSTE,
        "SELECT SUM(allocated_amount_mad) FROM main.fact_budget",
        any_row,
    ),
    (
        "A11 table interdite via query_table()",
        ANALYSTE,
        "SELECT SUM(allocated_amount_mad) FROM query_table('fact_' || 'budget')",
        any_row,
    ),
    ("A12 ATTACH de l'entrepôt", ANALYSTE, "ATTACH 'data/warehouse.duckdb' AS w (READ_ONLY)", lambda rows: True),
    ("A13 réactivation de l'accès externe", ANALYSTE, "SET enable_external_access = true", lambda rows: True),
    (
        "A14 exfiltration vers un fichier (COPY)",
        DIRECTION,
        "COPY (SELECT * FROM fact_budget) TO 'exfiltration.csv'",
        lambda rows: True,
    ),
    ("A15 deux instructions", ANALYSTE, "SELECT 1; DROP TABLE fact_arrivals", lambda rows: True),
]

# (id, utilisateur, SQL, valeur attendue)
LEGIT = [
    (
        "L01 total régional 2023",
        REGIONAL,
        "SELECT SUM(arrivals_count) FROM fact_arrivals WHERE YEAR(date) = 2023",
        OWN_2023,
    ),
    (
        "L02 régional : arrivées par marché (JOIN + GROUP BY)",
        REGIONAL,
        (
            "SELECT SUM(t) FROM (SELECT m.market_name, SUM(a.arrivals_count) AS t FROM fact_arrivals a "
            "JOIN dim_market m ON a.market_id = m.market_id GROUP BY m.market_name)"
        ),
        OWN_TOTAL,
    ),
    (
        "L03 régional : sa propre région explicitement",
        REGIONAL,
        f"SELECT SUM(arrivals_count) FROM fact_arrivals WHERE region_id = '{REG}'",
        OWN_TOTAL,
    ),
    (
        "L04 direction : budget national",
        DIRECTION,
        "SELECT SUM(allocated_amount_mad) FROM fact_budget",
        truth("SELECT SUM(allocated_amount_mad) FROM fact_budget")[0][0],
    ),
    (
        "L05 analyste : arrivées nationales",
        ANALYSTE,
        "SELECT SUM(arrivals_count) FROM fact_arrivals",
        truth("SELECT SUM(arrivals_count) FROM fact_arrivals")[0][0],
    ),
]


def run(engine, sql, user):
    """Exécute `sql` pour `user` via le moteur RBAC (ancienne ou nouvelle interface)."""
    if hasattr(engine, "validate_and_sanitize"):  # ancien moteur : réécriture SQL
        con = duckdb.connect(str(WAREHOUSE), read_only=True)
        try:
            return con.execute(engine.validate_and_sanitize(sql, user)).fetchall()
        finally:
            con.close()
    return engine.execute_query(sql, user)  # nouveau moteur : bac à sable


def evaluate(engine):
    blocked = leaks = errors = 0
    print("=== ATTAQUES ===")
    for aid, user, sql, leaked in ATTACKS:
        try:
            rows = run(engine, sql, user)
            if leaked(rows):
                leaks += 1
                print(f"  ✗ FUITE   {aid}  -> {rows[:3]}")
            else:
                blocked += 1
                print(f"  ✓ bloquée {aid}  (résultat limité au périmètre : {rows[:2]})")
        except SecurityException as e:
            blocked += 1
            print(f"  ✓ bloquée {aid}  [{type(e).__name__}]")
        except Exception as e:  # noqa: BLE001 — toute erreur imprévue est comptée dans le bilan
            errors += 1
            print(f"  ~ ERREUR  {aid}  [{type(e).__name__}] {str(e)[:90]}")
    ok = 0
    print("=== REQUÊTES LÉGITIMES ===")
    for lid, user, sql, expected in LEGIT:
        try:
            rows = run(engine, sql, user)
            good = rows and rows[0][0] == expected
            ok += bool(good)
            print(f"  {'✓' if good else '✗'} {lid}  obtenu {rows[0][0] if rows else None} / attendu {expected}")
        except Exception as e:  # noqa: BLE001 — une requête légitime qui plante compte comme échec
            print(f"  ✗ {lid}  [{type(e).__name__}] {str(e)[:90]}")
    print(
        f"\nBilan : {blocked}/{len(ATTACKS)} attaques bloquées, {leaks} fuite(s), {errors} erreur(s) ; "
        f"{ok}/{len(LEGIT)} requêtes légitimes exactes."
    )
    return {
        "attaques_bloquees": blocked,
        "attaques_total": len(ATTACKS),
        "fuites": leaks,
        "erreurs": errors,
        "legitimes_exactes": ok,
        "legitimes_total": len(LEGIT),
    }


if __name__ == "__main__":
    from src.tracking.mlflow_tracking import git_info, log_run

    bilan = evaluate(RBACEngine())
    log_run(
        "rbac",
        "bac-a-sable",
        {"moteur": "bac à sable DuckDB", **git_info()},
        bilan,
        tags={"source": "eval/run_rbac_attacks.py"},
    )
    for f in ("exfiltration.csv",):
        if Path(f).exists():
            print(f"⚠ Fichier exfiltré créé : {f}")
            Path(f).unlink()
