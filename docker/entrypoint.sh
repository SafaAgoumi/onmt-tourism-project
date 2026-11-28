#!/usr/bin/env bash
# Point d'entrée du conteneur : construit l'entrepôt DuckDB s'il n'existe pas encore
# (il n'est pas versionné : il est régénéré à l'identique par le générateur, graine 42).
set -euo pipefail
if [ ! -f data/warehouse.duckdb ]; then
    echo "Entrepôt absent : génération des données (graine fixe)..."
    python -m src.data.generator > /dev/null
fi
exec "$@"
