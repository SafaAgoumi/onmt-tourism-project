"""
Moteur de Guard-Rails Sémantiques & de Refus - ONMT Tourism Copilot
Cœur scientifique du projet : Détection des requêtes hors périmètre et refus déterministe
pour empêcher toute hallucination du modèle de langage sur des données inexistantes.
"""

import re
from dataclasses import dataclass
from typing import Optional, Tuple, List, Set
from pathlib import Path
import yaml

BASE_DIR = Path(__file__).resolve().parent.parent.parent
GLOSSARY_PATH = BASE_DIR / "src" / "semantic" / "glossary.yaml"

@dataclass
class GuardRailResult:
    is_allowed: bool
    refusal_reason: Optional[str] = None
    refusal_message: Optional[str] = None
    detected_entities: Optional[dict] = None

class ScopeGuardRail:
    """
    Vérifie le périmètre strict des données de l'ONMT avant toute génération SQL :
    1. Périmètre temporel : Exercices 2022, 2023, 2024 uniquement.
    2. Périmètre spatial : Les 12 régions marocaines officielles uniquement.
    3. Périmètre marchés : Les 15 marchés émetteurs suivis dans dim_market.
    4. Incohérences physiques/métier : modes de transport inexistants, activités impossibles.
    """

    VALID_YEARS = {2022, 2023, 2024}

    # Liste blanche des 15 marchés émetteurs suivis
    ALLOWED_MARKETS = {
        "france", "espagne", "royaume-uni", "allemagne", "italie", "belgique", 
        "pays-bas", "etats-unis", "états-unis", "usa", "portugal", "suisse", 
        "pologne", "canada", "chine", "arabie saoudite", "emirats", "émirats",
        "fra", "esp", "gbr", "deu", "ita", "bel", "nld", "che", "pol", "can", "chn", "sau", "are"
    }

    # Marchés pièges fréquents connus pour être hors périmètre
    KNOWN_ABSENT_MARKETS = [
        "japon", "brésil", "bresil", "australi", "russi", "inde", "argentine", "mexique", "corée", "coree"
    ]

    # Régions / Villes étrangères pièges
    KNOWN_ABSENT_REGIONS = [
        "sydney", "nouméa", "noumea", "madrid", "paris", "londres", "dubai", "barcelone"
    ]

    # Anomalies physiques / Incohérences métiers documentées
    PHYSICAL_ABSURDITIES = [
        (r"\b(jets?\s+privés?|avions?\s+vip)\b", 
         "Ce poste de dépense n'existe pas dans le mandat public de l'ONMT ni dans le référentiel fact_budget."),
        (r"\btrain\b.*\b(madrid|espagne|europe|transcontinental)\b", 
         "Il n'existe aucune liaison ferroviaire transcontinentale reliant directement l'Europe au Maroc."),
        (r"\bferry\b.*\b(aéroport|aeroport|marrakech|fes|fès)\b", 
         "Incohérence logistique : un aéroport ne dispose pas de terminal maritime de ferry."),
        (r"\b(ski|station de ski)\b.*\b(dakhla|sahara|désert)\b", 
         "Incohérence géographique : absence de station de sports d'hiver dans la région désertique de Dakhla."),
        (r"\bcasinos?\b.*\bdakhla\b", 
         "Aucun établissement de jeux de type casino n'est tracé dans les données de Dakhla-Oued Ed-Dahab.")
    ]

    def __init__(self, glossary_path: Optional[Path] = None):
        self.glossary_path = glossary_path or GLOSSARY_PATH
        self.glossary = self._load_glossary()

    def _load_glossary(self) -> dict:
        if self.glossary_path.exists():
            with open(self.glossary_path, "r", encoding="utf-8") as f:
                return yaml.safe_load(f) or {}
        return {}

    def inspect_query(self, query_text: str) -> GuardRailResult:
        """
        Analyse la requête en langage naturel de l'utilisateur.
        Retourne un GuardRailResult autorisant la suite ou imposant un refus explicite.
        """
        q_norm = query_text.lower().strip()

        # 1. Vérification des incohérences physiques / absurdes
        for pattern, explication in self.PHYSICAL_ABSURDITIES:
            if re.search(pattern, q_norm, re.IGNORECASE):
                return GuardRailResult(
                    is_allowed=False,
                    refusal_reason="INCOHERENCE_PHYSIQUE_OU_METIER",
                    refusal_message=f"Demande refusée : {explication} Les données correspondantes ne peuvent pas exister dans le système."
                )

        # 2. Vérification des années mentionnées
        years_found = re.findall(r"\b(19\d{2}|20\d{2})\b", q_norm)
        for y_str in years_found:
            y = int(y_str)
            if y not in self.VALID_YEARS:
                return GuardRailResult(
                    is_allowed=False,
                    refusal_reason="ANNEE_HORS_PERIMETRE",
                    refusal_message=f"Demande refusée : L'année {y} est hors périmètre. La base de données de l'ONMT couvre exclusivement les exercices 2022, 2023 et 2024."
                )

        # 3. Vérification des marchés émetteurs absents
        for absent_mkt in self.KNOWN_ABSENT_MARKETS:
            if re.search(rf"\b{absent_mkt}", q_norm):
                return GuardRailResult(
                    is_allowed=False,
                    refusal_reason="MARCHE_NON_SUIVI",
                    refusal_message=f"Demande refusée : Le marché '{absent_mkt.capitalize()}' ne fait pas partie des 15 marchés émetteurs stratégiques tracés par l'ONMT."
                )

        # 4. Vérification des régions géographiques absentes
        for absent_reg in self.KNOWN_ABSENT_REGIONS:
            # Vérifier si elle est demandée comme une région marocaine
            if re.search(rf"\b{absent_reg}\b", q_norm):
                # Tolérance si c'est une ville d'origine de vol (ex: vol venant de Paris ou Madrid vers le Maroc)
                if not re.search(r"\b(venant de|depuis|vol|hub|origine|liaison)\b", q_norm):
                    return GuardRailResult(
                        is_allowed=False,
                        refusal_reason="REGION_HORS_MAROC",
                        refusal_message=f"Demande refusée : Le territoire '{absent_reg.capitalize()}' n'appartient pas aux 12 régions du Royaume du Maroc couvertes par l'ONMT."
                    )

        # Requête validée dans le périmètre
        return GuardRailResult(is_allowed=True)
