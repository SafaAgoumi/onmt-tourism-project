# Tourism Copilot - Assistant Intelligent pour l'ONMT

Ce projet est une adaptation pédagogique du cahier des charges de l'**Office National Marocain du Tourisme (ONMT)**. Il implémente un assistant conversationnel analytique fondé sur une architecture Text-to-SQL, multi-agents (LangGraph), une couche sémantique de KPIs, un contrôle d'accès strict (RBAC) et un journal d'audit cryptographique.

---

## 📁 Structure du Projet

```text
tourism-copilot/
├── README.md
├── docker-compose.yml
├── .env.example
├── config/                  # Paramètres globaux et matrice RBAC
│   ├── settings.py
│   └── rbac_matrix.yaml
├── data/
│   ├── raw/                 # Données réelles : World Bank, Kaggle, OpenFlights
│   ├── synthetic/           # Données synthétiques consolidées (CSV / Parquet)
│   └── warehouse.duckdb     # Entrepôt analytique DuckDB (3 modules)
├── notebooks/               # 5 notebooks pédagogiques d'expérimentation
├── src/
│   ├── data/                # Ingestion et génération des données
│   ├── semantic/            # Définition des KPIs (kpis.yaml) et glossaire
│   ├── security/            # Contrôle RBAC et étanchéité des données
│   ├── audit/               # Journal immuable (hachage SHA-256 chaîné)
│   ├── llm/                 # Client LLM, prompts et guard-rails
│   ├── agents/              # Orchestration multi-agents (LangGraph)
│   ├── monitoring/          # Scheduler APScheduler et règles d'alertes
│   ├── reports/             # Moteur de génération de notes et PDF
│   └── api/                 # API backend FastAPI
├── app/                     # Interface utilisateur Streamlit
├── tests/                   # Tests unitaires du projet
├── eval/                    # Jeux d'évaluation (50 gold + 20 pièges/RBAC)
└── docs/                    # Architecture et spécifications
```

---

## 🚀 Démarrage Rapide

1. **Prérequis** :
   ```bash
   pip install duckdb pandas pyarrow
   ```

2. **Vérifier l'entrepôt et lancer le benchmark d'évaluation** :
   ```bash
   python eval/run_eval.py
   ```
