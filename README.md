# Tourism Copilot : assistant analytique pour l'ONMT (version pédagogique)

Adaptation pédagogique du CPS ONMT n° DA/15/26 (« Solution d'IA de pilotage
conversationnel sur l'infrastructure Qlik Sense »). Les fichiers QVD de l'ONMT sont
remplacés par un entrepôt DuckDB alimenté par des données synthétiques calibrées sur
des sources publiques (World Bank, Kaggle Hotel Booking Demand, OpenFlights).

Le LLM tourne **uniquement en local** (Ollama), conformément à l'exigence de
souveraineté du CPS : aucune donnée n'est envoyée à une API externe.

---

## Structure

```text
onmpt_pedagogique/
├── config/            # settings.py, matrice RBAC (rbac_matrix.yaml)
├── data/
│   ├── raw/           # sources publiques (non versionnées, cf. downloader)
│   ├── synthetic/     # 12 tables CSV / Parquet générées (versionnées)
│   └── warehouse.duckdb  # entrepôt construit par le générateur (non versionné)
├── eval/              # questions gold (50), pièges (20), anomalies injectées, run_eval.py
├── notebooks/         # notebooks pédagogiques 01 → 05
├── src/
│   ├── data/          # downloader.py (sources brutes), generator.py (données + entrepôt)
│   ├── semantic/      # couche sémantique : kpis.yaml, glossary.yaml, calculator.py
│   ├── llm/           # Text-to-SQL : guard-rails, prompts, client LLM, pipeline
│   ├── security/      # RBAC backend
│   ├── audit/         # journal d'audit chaîné SHA-256
│   ├── agents/        # (à faire) orchestration multi-agents
│   ├── monitoring/    # (à faire) alertes proactives
│   ├── reports/       # (à faire) génération de notes / PDF
│   └── api/           # (à faire) API FastAPI
├── app/               # (à faire) interface conversationnelle
├── tests/             # tests unitaires (unittest)
└── docs/              # architecture, cahier des charges pédagogique
```

## Démarrage

```bash
pip install -r requirements.txt

# 1. (optionnel) Re-télécharger les sources publiques dans data/raw/
python -m src.data.downloader

# 2. Générer les données synthétiques, l'entrepôt DuckDB et la vérité terrain
#    (graine fixe = 42 : résultat identique à chaque exécution)
python -m src.data.generator

# 3. Lancer les tests
python -m unittest discover -s tests -t .

# 4. Vérifier que les 50 requêtes gold s'exécutent
python eval/run_eval.py

# 5. Mesurer le guard-rail de refus (pièges connus, questions légitimes, pièges inédits)
python eval/run_guardrail_eval.py

# 6. Rejouer la batterie d'attaques contre le RBAC
python eval/run_rbac_attacks.py
```

Le RBAC n'analyse plus le SQL pour le réécrire : chaque profil (rôle + région) est
servi par une base DuckDB dédiée, `data/sandbox/<Rôle>_<Région>.duckdb`, qui ne
contient physiquement que ses tables et ses lignes autorisées. Elle est ouverte en
lecture seule, sans accès aux fichiers ni aux extensions, et reconstruite
automatiquement quand l'entrepôt change.

Les référentiels de reconnaissance géographique (`src/semantic/reference/*.json` :
pays CLDR en français, villes OpenFlights) sont versionnés. Pour les reconstruire
(nécessite `babel` et `data/raw/`) : `python src/semantic/reference/build_reference.py`.

## État d'avancement

| Brique | État |
|---|---|
| Données synthétiques + entrepôt DuckDB (3 modules, 2022-2024) | ✅ |
| Couche sémantique (15 KPIs) | ✅ |
| Journal d'audit chaîné | ✅ |
| Guard-rails de refus (3 couches pilotées par le catalogue de données) | ✅ couche A : 26/27 sur pièges inédits, 0 refus abusif sur 50 gold ; concepts absurdes laissés au LLM |
| RBAC backend (bac à sable DuckDB par profil, lecture seule, sans accès fichiers) | ✅ 15/15 attaques bloquées, 0 fuite, requêtes légitimes exactes |
| Évaluation Text-to-SQL avec un vrai LLM | ⚠️ à faire : le client « offline » recopie le SQL gold |
| Multi-agents, alertes, rapports, interface | ⬜ à faire |
