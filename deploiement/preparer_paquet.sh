#!/usr/bin/env bash
# Prépare dans paquet/ les deux seuls fichiers envoyés à Azure :
#
#   application.tar.gz   le code utile, l'entrepôt et TOUTES les bibliothèques, déjà installées
#   demarrer.sh          la commande de démarrage
#
# Pourquoi installer ici : le plan gratuit d'Azure ne donne que 3 minutes de processeur par
# tranche de 5 minutes. Y lancer « pip install » épuise ce quota et arrête l'application.
#
#     bash deploiement/preparer_paquet.sh <version>
#
# L'entrepôt doit exister (python -m src.data.generator).
set -euo pipefail

version="${1:?version attendue (identifiant du commit)}"
contenu=paquet/contenu
rm -rf paquet
mkdir -p "$contenu"/{config,data,eval,bibliotheques}

# Ce que l'application en ligne utilise, et rien d'autre : ni tests, ni notebooks, ni journal
# d'audit, ni fichier de jetons (config : fichiers versionnés seulement).
cp -r src app "$contenu/"
git ls-files config | xargs -I{} cp {} "$contenu/config/"
cp data/warehouse.duckdb "$contenu/data/"
cp eval/questions_gold.jsonl eval/kpi_gold.jsonl eval/questions_darija.jsonl "$contenu/eval/"
echo "$version" > "$contenu/VERSION"

# Bibliothèques compilées pour le Linux d'Azure (Python 3.12), quel que soit celui de cette machine
python -m pip install --quiet --disable-pip-version-check --target "$contenu/bibliotheques" \
    --only-binary=:all: --python-version 3.12 --implementation cp \
    --platform manylinux_2_28_x86_64 --platform manylinux_2_27_x86_64 \
    --platform manylinux_2_17_x86_64 --platform manylinux2014_x86_64 \
    -r requirements.txt

find "$contenu" -name __pycache__ -type d -prune -exec rm -rf {} +
find "$contenu/bibliotheques" -name tests -type d -prune -exec rm -rf {} +
# Code compilé d'avance : autant de processeur économisé à chaque démarrage
python -m compileall -q "$contenu/bibliotheques" "$contenu/src"

tar -czf paquet/application.tar.gz -C "$contenu" .
cp deploiement/demarrer.sh paquet/
rm -rf "$contenu"
du -h paquet/*
