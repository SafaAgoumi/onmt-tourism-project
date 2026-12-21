"""
Construction des référentiels géographiques versionnés utilisés par le guard-rail.

Ces fichiers servent à RECONNAÎTRE qu'un mot désigne un pays ou une ville ;
c'est ensuite l'entrepôt DuckDB (dim_market, dim_region, ...) qui dit si ce
pays ou cette ville fait partie du périmètre. Aucun nom n'est choisi à la main.

Sources :
  - countries_fr.json : noms français des pays (CLDR / Unicode, via la
    bibliothèque `babel`). Seuls les codes ISO 3166-1 alpha-2 sont gardés
    (les agrégats comme « Europe » ou « Union européenne » sont exclus).
  - world_cities.json : villes desservies par un aéroport (OpenFlights,
    data/raw/openflights/airports.dat), hors Maroc.

Script de construction, exécuté une fois (nécessite `babel` et data/raw) :
    python src/semantic/reference/build_reference.py
Les JSON produits sont versionnés : le projet n'a pas besoin de babel à l'exécution.
"""

import csv
import json
from pathlib import Path

from babel import Locale

HERE = Path(__file__).resolve().parent
BASE_DIR = HERE.parent.parent.parent
AIRPORTS = BASE_DIR / "data" / "raw" / "openflights" / "airports.dat"

# Territoires exclus du référentiel « pays étrangers » :
#   MA : le Maroc lui-même (pays de destination)
#   EH : le CLDR liste « Sahara occidental » séparément ; pour l'ONMT ce
#        territoire correspond aux régions marocaines REG10-REG12 (dim_region)
EXCLUDED = {"MA", "EH"}


def build_countries():
    fr = Locale("fr")
    rows = [
        {"iso2": code, "name_fr": name}
        for code, name in sorted(fr.territories.items())
        if len(code) == 2
        and code.isalpha()
        and code.isupper()
        and code not in EXCLUDED
        and code not in {"EU", "EZ", "UN", "QO", "ZZ", "XA", "XB"}
    ]
    out = HERE / "countries_fr.json"
    out.write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{len(rows)} pays -> {out.name}")


def build_cities():
    cities = set()
    with open(AIRPORTS, encoding="utf-8") as f:
        for row in csv.reader(f):
            city, country = row[2].strip(), row[3].strip()
            if city and country != "Morocco" and city != "\\N":
                cities.add((city, country))
    rows = {c: k for c, k in sorted(cities)}  # {ville: pays}, format compact
    out = HERE / "world_cities.json"
    out.write_text(json.dumps(rows, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"{len(rows)} villes -> {out.name}")


if __name__ == "__main__":
    build_countries()
    build_cities()
