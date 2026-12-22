#!/usr/bin/env bash
# Démarre l'application sur Azure App Service, sans rien installer.
#
# Le dossier du site (/home) est un disque réseau : lent, et peu fiable pour SQLite (journal
# d'audit). On décompresse donc l'application sur le disque local du conteneur. Il est vidé à
# chaque redémarrage : c'est aussi pourquoi l'historique en ligne repart de zéro.
set -euo pipefail

paquet="$(cd "$(dirname "$0")" && pwd)"
dossier="${DOSSIER_LOCAL:-/tmp/copilote}"

rm -rf "$dossier"
mkdir -p "$dossier"
tar -xzf "$paquet/application.tar.gz" -C "$dossier"
cd "$dossier"
export PYTHONPATH="$dossier/bibliotheques"
exec python -m uvicorn src.api.main:app --host 0.0.0.0 --port "${PORT:-8000}"
