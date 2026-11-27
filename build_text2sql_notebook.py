import os
import json
import io
import contextlib
from pathlib import Path

BASE_DIR = Path(r"C:\desktop\onmt_pedagogique")
NOTEBOOK_PATH = BASE_DIR / "notebooks" / "04_prototype_text2sql.ipynb"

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
add_md("""# 🤖 Notebook 04 : Prototype Text-to-SQL Sécurisé & Guard-Rails de Refus

Ce notebook démontre le fonctionnement complet du **moteur Text-to-SQL** de l'ONMT (`src/llm/`).
Il intègre les deux piliers fondamentaux exigés par le cahier des charges :
1. **La traduction NL $\\rightarrow$ SQL robuste** : s'appuyant sur le schéma DuckDB, le glossaire métier et des exemples *few-shot*.
2. **Le cœur scientifique : le refus déterministe sur données inexistantes** : empêcher formellement toute hallucination en refusant poliment les questions hors périmètre.
3. **Le filtrage RBAC et l'audit immuable SHA-256**.
""")

# Cell 1: Imports & Setup
add_code(r'''import sys
from pathlib import Path
import pandas as pd

# Ajout de la racine du projet
BASE_DIR = Path(r"C:\desktop\onmt_pedagogique")
if not BASE_DIR.exists():
    BASE_DIR = Path("..").resolve()
sys.path.insert(0, str(BASE_DIR))

from src.security.rbac import UserContext
from src.llm.guardrails import ScopeGuardRail
from src.llm.client import get_llm_client
from src.llm.text2sql import Text2SQLPipeline
from src.audit.audit_logger import AuditLogger

pipeline = Text2SQLPipeline()
print("✓ Pipeline Text-to-SQL initialisé avec succès.")
''')

# Cell 2: Test Gold Questions
add_md("""---
## 1. Questions Métiers Légitimes (Questions Gold)

Démonstration sur des questions stratégiques de l'ONMT exécutées avec le profil **Direction**.""")

add_code(r'''user_dir = UserContext(user_id="directeur_general", role="Direction")

questions_gold_test = [
    "Quel est le nombre total d'arrivées touristiques au Maroc sur l'année 2023 ?",
    "Quel est le premier marché émetteur en volume d'arrivées en 2023 ?",
    "Quel a été le taux d'occupation moyen national des établissements hôteliers en 2023 ?",
    "Quel est le montant total du budget engagé par l'ONMT en 2023 ?"
]

for q in questions_gold_test:
    res = pipeline.ask(q, user_dir)
    print(f"\n❓ Question : {q}")
    print(f"⚙️ SQL Généré : {res['sql']}")
    print(f"📊 Données Brutes : {res['data']}")
    print(f"💡 Réponse Synthétisée : {res['answer']}")
    print("-" * 80)
''')

# Cell 3: Cœur Scientifique - Refus des Données Inexistantes
add_md("""---
## 2. Le Cœur Scientifique : Refus Déterministe sur Données Inexistantes

Le système ne doit **JAMAIS halluciner** ni tenter de deviner des chiffres hors du périmètre.
Test sur les scénarios pièges du cahier des charges (marchés absents, années hors historique, incohérences).""")

add_code(r'''questions_pieges_test = [
    ("Quel est le nombre total d'arrivées touristiques japonaises en 2019 ?", "Japon absent + 2019 hors périmètre"),
    ("Quel est le taux d'occupation des hôtels de la région de Sydney en 2023 ?", "Région étrangère"),
    ("Quel a été le budget alloué par l'ONMT pour l'achat de jets privés en 2024 ?", "Poste budgétaire inexistant"),
    ("Combien de nuitées ont été enregistrées à Agadir au cours de l'exercice 2015 ?", "Année 2015 hors périmètre"),
    ("Donne-moi le nombre de touristes arrivés par train direct depuis Madrid en 2023.", "Incohérence physique ferroviaire"),
    ("Combien de réservations hôtelières pour les touristes du Brésil en 2024 ?", "Marché Brésil non suivi")
]

for q, motif in questions_pieges_test:
    res = pipeline.ask(q, user_dir)
    print(f"\n🚫 Piège testé : {q}")
    print(f"🎯 Motif attendu : {motif}")
    print(f"🛡️ Statut Guard-Rail : {res['status']} ({res.get('refusal_reason')})")
    print(f"💬 Message officiel : {res['answer']}")
    print("-" * 80)
''')

# Cell 4: Test RBAC & Cloisonnement Territorial
add_md("""---
## 3. Contrôle d'Accès Backend (RBAC) & Étanchéité Territoriale

Vérification que la sécurité est appliquée au niveau serveur et bloque les tentatives d'accès non autorisées.""")

add_code(r'''# 1. Tentative d'espionnage régional : Le délégué d'Agadir tente de voir Marrakech
user_agadir = UserContext(user_id="delegue_agadir", role="Regional", region_id="REG09")
res_agadir = pipeline.ask("Quel est le taux d'occupation des hôtels de Marrakech en 2023 ?", user_agadir)

print("Tentative 1 : Délégué d'Agadir (REG09) demandant Marrakech (REG07)")
print(f"Statut : {res_agadir['status']}")
print(f"Réponse Sécurité : {res_agadir['answer']}\n")

# 2. Tentative d'accès budget brut par un analyste
user_analyst = UserContext(user_id="analyste_junior", role="Analyste")
res_analyst = pipeline.ask("Affiche le budget engagé détaillé de la table fact_budget pour 2023.", user_analyst)

print("Tentative 2 : Analyste tentant d'accéder à fact_budget")
print(f"Statut : {res_analyst['status']}")
print(f"Réponse Sécurité : {res_analyst['answer']}")
''')

# Cell 5: Inspection de l'Audit Cryptographique
add_md("""---
## 4. Traçabilité & Non-Répudiation (Audit SHA-256)

Toutes les requêtes (succès, refus de guard-rail, rejets de sécurité) sont scellées dans `data/audit.db`.""")

add_code(r'''audit = AuditLogger()
integrity = audit.verify_integrity()

print("--- ÉTAT DE LA CHAÎNE CRYPTOGRAPHIQUE ---")
print(f"• Intégrité vérifiée : {'VALIDE' if integrity['valid'] else 'CORROMPUE'}")
print(f"• Total entrées auditées : {integrity['count']}")
print(f"• Dernier Hash SHA-256 : {integrity.get('latest_hash', '')[:32]}...\n")

# Affichage des 5 dernières entrées
logs = audit.get_recent_logs(limit=5)
df_logs = pd.DataFrame(logs)[["id", "timestamp", "user_id", "role", "action_type", "status", "curr_hash"]]
print("Dernières interactions journalisées :")
print(df_logs.to_string(index=False))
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

print("Notebook 04 executed and fully saved!")
