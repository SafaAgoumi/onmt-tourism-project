import os
import json
import io
import contextlib
from pathlib import Path

BASE_DIR = Path(r"C:\desktop\onmt_pedagogique")
NOTEBOOK_PATH = BASE_DIR / "notebooks" / "03_kpis_validation.ipynb"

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

# Header
add_md("""# 📐 Notebook 03 : Couche Sémantique & Validation des KPIs Officiels

Ce notebook valide l'implémentation de la **Couche Sémantique** de l'ONMT (`src/semantic/`).
La couche sémantique assure que le LLM et les agents n'inventent jamais de formules au hasard, mais s'appuient sur un **registre formel YAML (`kpis.yaml`)** et des **fonctions Python déterministes et testées**.

### Périmètre :
- **15 KPIs essentiels** couvrant la Performance hôtelière, le Commercial, l'Aérien et la Finance.
- Test de calcul unitaire sur DuckDB (`data/warehouse.duckdb`).
- Validation du dispatcher central `compute_kpi(...)`.
""")

# Cell 1: Imports
add_code(r'''import sys
import os
from pathlib import Path
import yaml
import duckdb
import pandas as pd

# Résolution robuste de la racine du projet
BASE_DIR = Path(r"C:\desktop\onmt_pedagogique")
if not BASE_DIR.exists():
    BASE_DIR = Path("..").resolve()
sys.path.insert(0, str(BASE_DIR))

from src.semantic.calculator import (
    get_connection,
    compute_kpi,
    calculate_revpar,
    calculate_adr,
    calculate_occupancy_rate,
    calculate_alos,
    calculate_domestic_share,
    calculate_market_share,
    calculate_tcam,
    calculate_ism,
    calculate_hhi,
    calculate_gini,
    calculate_load_factor,
    calculate_budget_execution,
    calculate_cost_per_tourist,
    calculate_campaign_roi
)

con = get_connection(BASE_DIR / "data" / "warehouse.duckdb")
print("✓ Connecté à DuckDB pour la validation sémantique.")
''')

# Cell 2: Lecture kpis.yaml
add_code(r'''# Chargement et affichage du catalogue kpis.yaml
kpis_yaml_path = BASE_DIR / "src" / "semantic" / "kpis.yaml"
with open(kpis_yaml_path, "r", encoding="utf-8") as f:
    registry = yaml.safe_load(f)

kpi_catalog = []
for k in registry["kpis"]:
    kpi_catalog.append({
        "Code": k["code"],
        "Nom Officiel": k["name"],
        "Catégorie": k["category"],
        "Unité": k["unit"],
        "Formule Résumée": k["formula"]
    })

df_kpis = pd.DataFrame(kpi_catalog)
print(f"Catalogue des {len(df_kpis)} KPIs Officiels enregistrés :")
print(df_kpis.to_string(index=False))
''')

# Cell 3: Performance KPIs
add_code(r'''# Validation Module Performance (Exercice 2023)
to_nat = calculate_occupancy_rate(con, year=2023)
adr_nat = calculate_adr(con, year=2023)
revpar_nat = calculate_revpar(con, year=2023)
pti_nat = calculate_domestic_share(con, year=2023)

print("--- INDICATEURS CLÉS DE PERFORMANCE HÔTELIÈRE (2023) ---")
print(f"• Taux d'Occupation National (TO)       : {to_nat:.2f} %")
print(f"• Prix Moyen par Chambre Louée (ADR)    : {adr_nat:.2f} MAD")
print(f"• Revenu par Chambre Disponible (RevPAR): {revpar_nat:.2f} MAD")
print(f"• Part du Tourisme Interne (PTI)        : {pti_nat:.2f} %")

# Déclinaison par région phare
print("\nDéclinaison par pôle touristique :")
for reg_code, reg_name in [("REG07", "Marrakech-Safi"), ("REG09", "Souss-Massa"), ("REG01", "Tanger-Tétouan")]:
    reg_revpar = calculate_revpar(con, year=2023, region_id=reg_code)
    reg_to = calculate_occupancy_rate(con, year=2023, region_id=reg_code)
    reg_alos = calculate_alos(con, year=2023, region_id=reg_code)
    print(f"  -> {reg_name:<25} : RevPAR = {reg_revpar:>6.1f} MAD | TO = {reg_to:>5.1f} % | Séjour = {reg_alos:>4.1f} j")
''')

# Cell 4: Commercial & Aérien KPIs
add_code(r'''# Validation Module Commercial & Aérien
tcam = calculate_tcam(con, year_start=2022, year_end=2024)
hhi = calculate_hhi(con, year=2023)
gini = calculate_gini(con, year=2023)
load_factor = calculate_load_factor(con, year=2023)

print("--- INDICATEURS COMMERCIAUX & STRATÉGIQUES (2023) ---")
print(f"• TCAM Croissance Arrivées (2022-2024)  : +{tcam:.2f} % / an")
print(f"• Indice HHI Concentration Marchés      : {hhi:.1f} pts (Dépendance modérée < 2500)")
print(f"• Coefficient de Gini Spatial Régional  : {gini:.3f} (Concentration sur pôles phares)")
print(f"• Load Factor Aérien International (ATI): {load_factor:.2f} %")

# Part des 4 premiers marchés
print("\nTop Marchés Émetteurs (PDM %) :")
pdm_list = calculate_market_share(con, year=2023)
for row in pdm_list[:4]:
    print(f"  - {row[0]:<20} : {row[1]:>5.2f} %")
''')

# Cell 5: Finance & ROI KPIs
add_code(r'''# Validation Module Finance & ROI
teb = calculate_budget_execution(con, year=2023)
cost_pax = calculate_cost_per_tourist(con, year=2023)
campaigns_roi = calculate_campaign_roi(con)

print("--- INDICATEURS FINANCIERS & PILOTAGE (2023) ---")
print(f"• Taux d'Exécution Budgétaire Global (TEB) : {teb:.2f} %")
print(f"• Coût d'Acquisition par Touriste (CAT)    : {cost_pax:.2f} MAD / touriste")

print("\nRetour sur Investissement (ROI) des Campagnes :")
for c in campaigns_roi[:4]:
    print(f"  - {c[0]:<45} : ROI = {c[3]:>5.2f}:1 ({c[2]/1000000.0:>5.1f}M MAD générés)")
''')

# Cell 6: Dispatcher demonstration
add_code(r'''# Démonstration du Dispatcher Centralisé compute_kpi()
print("--- TEST DU DISPATCHER UNIFIÉ compute_kpi() ---")
for code in ["REVPAR", "ADR", "TO", "ALOS", "PTI", "TCAM", "HHI", "GINI", "ATI", "TEB", "CAT"]:
    val = compute_kpi(code, con=con, year=2023)
    print(f"compute_kpi('{code:<6}', year=2023) -> {val}")
''')

# Build notebook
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

print(f"Generated {NOTEBOOK_PATH}")

# Execute and capture outputs
os.chdir(BASE_DIR / "notebooks")
global_env = {}
exec_count = 1
for cell in nb_dict["cells"]:
    if cell["cell_type"] == "code":
        code_str = "".join(cell["source"]).replace("\r\n", "\n").replace("\r", "\n")
        out_io = io.StringIO()
        try:
            with contextlib.redirect_stdout(out_io), contextlib.redirect_stderr(out_io):
                exec(code_str, global_env)
            txt = out_io.getvalue()
            cell["execution_count"] = exec_count
            cell["outputs"] = [
                {
                    "output_type": "stream",
                    "name": "stdout",
                    "text": [line + "\n" for line in txt.splitlines()]
                }
            ] if txt else []
            print(f"Cell [{exec_count}] OK.")
        except Exception as e:
            print(f"Cell [{exec_count}] Error: {e}")
        exec_count += 1

with open(NOTEBOOK_PATH, "w", encoding="utf-8") as f:
    json.dump(nb_dict, f, indent=2, ensure_ascii=False)

print("Notebook 03 executed and fully saved!")
