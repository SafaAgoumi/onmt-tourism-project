import os
import json

BASE_DIR = r"C:\desktop\onmt_pedagogique"
NOTEBOOKS_DIR = os.path.join(BASE_DIR, "notebooks")

notebooks = [
    ("01_exploration_donnees.ipynb", "# 01 - Exploration des Données Réelles\n\nCe notebook explore les jeux de données bruts de la Banque Mondiale, Kaggle (Hotel Bookings) et OpenFlights."),
    ("02_generation_donnees_synthetiques.ipynb", "# 02 - Génération des Données Synthétiques & Injection d'Anomalies\n\nCe notebook détaille la logique de génération des dimensions, des tables de faits et de l'injection d'anomalies."),
    ("03_kpis_validation.ipynb", "# 03 - Couche Sémantique & Validation des KPIs\n\nCalcul et vérification des 15 KPIs essentiels définis dans kpis.yaml sur DuckDB."),
    ("04_prototype_text2sql.ipynb", "# 04 - Prototype Text-to-SQL & Guard-Rails\n\nExpérimentation de la conversion du langage naturel en requêtes DuckDB sécurisées avec règles de refus."),
    ("05_evaluation.ipynb", "# 05 - Évaluation Complète (Benchmark Gold & Pièges)\n\nÉvaluation automatisée du Copilot sur questions_gold.jsonl et questions_pieges.jsonl.")
]

for filename, title in notebooks:
    filepath = os.path.join(NOTEBOOKS_DIR, filename)
    if not os.path.exists(filepath):
        nb_content = {
            "cells": [
                {
                    "cell_type": "markdown",
                    "metadata": {},
                    "source": [title]
                },
                {
                    "cell_type": "code",
                    "execution_count": None,
                    "metadata": {},
                    "outputs": [],
                    "source": [
                        "import duckdb\n",
                        "import pandas as pd\n",
                        "\n",
                        "con = duckdb.connect('../data/warehouse.duckdb')\n",
                        "con.execute('SHOW TABLES;').df()\n"
                    ]
                }
            ],
            "metadata": {
                "language_info": {
                    "name": "python"
                }
            },
            "nbformat": 4,
            "nbformat_minor": 2
        }
        with open(filepath, "w", encoding="utf-8") as f:
            json.dump(nb_content, f, indent=2, ensure_ascii=False)
        print(f"Created notebook: {filename}")
