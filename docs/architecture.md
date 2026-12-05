# Architecture du Projet - Tourism Copilot (ONMT)

## 1. Schéma d'Architecture Globale

```
                         ┌─────────────────────────────┐
                         │   Interface Utilisateur     │
                         │ (page web servie par l'API) │
                         └──────────────┬──────────────┘
                                        │
                         ┌──────────────▼──────────────┐
                         │       FastAPI Gateway       │
                         │      (Contrôle RBAC)        │
                         └──────────────┬──────────────┘
                                        │
           ┌────────────────────────────┼────────────────────────────┐
           │                            │                            │
┌──────────▼──────────┐      ┌──────────▼──────────┐      ┌──────────▼──────────┐
│  Orchestration      │      │  Couche Sémantique  │      │  Audit Immuable     │
│  Multi-Agents       │      │  (Registre KPIs)    │      │  (SQLite Hash-chain)│
│  (LangGraph)        │      │  - kpis.yaml        │      │  - Traçabilité      │
│  - Marchés          │      │  - glossary.yaml    │      │  - Non-répudiation  │
│  - Saisonnalité     │      │  - Calculs Python   │      └─────────────────────┘
│  - Budget / ROI     │      └──────────┬──────────┘
│  - COMEX            │                 │
└──────────┬──────────┘                 │
           │ Text-to-SQL + Schéma       │
           └────────────►┌──────────────▼─────────────┐
                         │       DuckDB Engine        │
                         │    (data/warehouse.duckdb) │
                         ├────────────────────────────┤
                         │ Commercial / Performance / │
                         │          Finance           │
                         └────────────────────────────┘
```

## 2. Correspondance Cahier des Charges ONMT vs Version Pédagogique

| Composant CPS ONMT | Implémentation Pédagogique |
| :--- | :--- |
| Fichiers QVD Qlik | Tables Parquet / DuckDB (`data/warehouse.duckdb`) |
| 3 Modules métier | Commercial (`fact_arrivals`, etc.), Performance (`fact_hotel_perf`), Finance (`fact_budget`) |
| LLM Llama 70B souverain | LLM local léger (Qwen2.5 7B / Llama 3.1 8B) via Ollama |
| Couche sémantique 30+ KPIs | Registre YAML 15 KPIs essentiels (`kpis.yaml`) + fonctions Python |
| Traduction NL $\rightarrow$ requêtes QVD | Text-to-SQL sur DuckDB avec schéma, glossaire et few-shot |
| Multi-agents | 4 agents orchestrés avec LangGraph (`src/agents/`) : Marchés, Saisonnalité, Budget/ROI calculent par la couche KPI ; COMEX (LLM) rédige la synthèse, dont chaque nombre est vérifié |
| Monitoring proactif | Scheduler (APScheduler) + règles de détection d'anomalies |
| Rapports brandés | Génération PDF (WeasyPrint / ReportLab) avec template fictif ONMT |
| Sécurité & RBAC | 3 rôles (Direction, Analyste, Régional) avec filtrage côté backend |
| Audit immuable | Journal SQLite append-only avec chaînage de hash SHA-256 |
| Refus si donnée inexistante | Cœur scientifique : évaluation sur `questions_pieges.jsonl` |
