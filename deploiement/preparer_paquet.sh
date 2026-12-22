#!/usr/bin/env bash
# Rassemble dans paquet/ ce que l'application en ligne utilise, et rien d'autre :
# ni tests, ni notebooks, ni journal d'audit, ni fichier de jetons.
#
#     bash deploiement/preparer_paquet.sh <version>
#
# L'entrepôt doit exister (python -m src.data.generator).
set -euo pipefail

version="${1:?version attendue (identifiant du commit)}"
rm -rf paquet
mkdir -p paquet/config paquet/data paquet/eval

cp -r src app requirements.txt paquet/
git ls-files config | xargs -I{} cp {} paquet/config/    # fichiers versionnés seulement
cp data/warehouse.duckdb paquet/data/
cp eval/questions_gold.jsonl eval/kpi_gold.jsonl eval/questions_darija.jsonl paquet/eval/
find paquet -name __pycache__ -type d -prune -exec rm -rf {} +
echo "$version" > paquet/VERSION
du -sh paquet
