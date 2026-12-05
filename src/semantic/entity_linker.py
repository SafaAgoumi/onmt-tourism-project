"""
Reconnaissance d'entités (« entity linking ») : relier les mots de la question aux
valeurs EXACTES de l'entrepôt, avant d'appeler le LLM.

  « Combien de touristes allemands à Agadir en 2023 ? »
      allemands -> market_id = 'MKT04' (Allemagne)
      Agadir    -> region_id = 'REG09' (Souss-Massa)

Pourquoi : un petit modèle ne sait pas qu'Agadir est en Souss-Massa ni que la
région s'appelle 'REG09'. Laissé seul, il écrit `region_name LIKE '%Agadir%'`
(0 ligne) ou invente un identifiant. On lui donne donc les correspondances,
calculées de façon déterministe à partir du catalogue (même logique que le
guard-rail : noms, alias du glossaire, gentilés).
"""

from dataclasses import dataclass
from typing import List, Optional

from src.semantic.catalog import (DataCatalog, contains_phrase, get_catalog, normalize,
                                  word_matches_name)


BUDGET_CONTEXT = {"budget", "budgets", "budgetaire", "budgetaires", "poste", "postes", "alloue", "allouee",
                  "alloues", "engage", "engagee", "engages", "depense", "depenses", "dotation", "execution",
                  "enveloppe", "investissement", "investi", "investis"}


@dataclass(frozen=True)
class EntityHint:
    mention: str      # tel qu'écrit par l'utilisateur
    column: str       # colonne SQL à filtrer
    value: str        # valeur exacte présente dans l'entrepôt
    label: str        # libellé lisible

    def as_prompt_line(self) -> str:
        return f"- « {self.mention} » -> {self.column} = '{self.value}' ({self.label})"


def _original(question: str, norm_phrase: str) -> str:
    import re
    words = re.findall(r"\w+", question)
    target = norm_phrase.split()
    for i in range(len(words) - len(target) + 1):
        if [normalize(w) for w in words[i:i + len(target)]] == target:
            return " ".join(words[i:i + len(target)])
    return norm_phrase


def _entity_prefix(norm_value: str) -> str:
    """Forme courte acceptée pour une entité : les mots jusqu'au 2e mot significatif.
    « terre de lumiere france printemps » -> « terre de lumiere » ; « wizz air » -> « wizz air »."""
    words = norm_value.split()
    significant = [i for i, w in enumerate(words) if len(w) >= 4]
    if len(significant) < 2:
        return norm_value
    return " ".join(words[: significant[1] + 1])


def link_entities(question: str, catalog: Optional[DataCatalog] = None) -> List[EntityHint]:
    cat = catalog or get_catalog()
    q = normalize(question)
    hints: List[EntityHint] = []
    seen = set()

    def add(mention_norm: str, column: str, value: str, label: str):
        if (column, value) not in seen:
            seen.add((column, value))
            hints.append(EntityHint(_original(question, mention_norm), column, value, label))

    # 1. Entités nommées (événements, campagnes, partenaires, compagnies, postes, villes de départ)
    for norm_value, column, value in sorted(cat.entity_values, key=lambda e: -len(e[0])):
        for form in dict.fromkeys((norm_value, _entity_prefix(norm_value))):  # nom complet d'abord
            if contains_phrase(q, form):
                add(form, column, value, value)
                break

    # 2. Postes budgétaires désignés par un alias du glossaire (« digital », « salons »),
    #    seulement si la question parle de budget : dans « vols au départ de Lyon »,
    #    « vols » désigne des vols, pas le poste « Soutien Aérien & Co-marketing ».
    if any(w in BUDGET_CONTEXT for w in q.split()):
        for alias, item in cat.budget_aliases.items():
            if contains_phrase(q, alias):
                add(alias, "budget_item", item, item)

    # 3. Régions marocaines : nom de région, ville, pôle touristique (le plus long d'abord)
    for place, rid in sorted(cat.moroccan_places.items(), key=lambda kv: -len(kv[0])):
        if rid and len(place) >= 3 and contains_phrase(q, place):
            add(place, "region_id", rid, cat.region_labels.get(rid, rid))

    # 4. Marchés émetteurs : nom, alias ou gentilé (codes de 3 lettres exclus : « CAN 2025 »
    #    désigne une compétition, pas le Canada)
    tokens = q.split()
    for alias, mid in sorted(cat.markets.items(), key=lambda kv: -len(kv[0])):
        if len(alias) < 4:
            continue
        if contains_phrase(q, alias):
            add(alias, "market_id", mid, cat.market_labels.get(mid, mid))
        elif " " not in alias:
            # Gentilé du glossaire au masculin pluriel (« allemands ») : accepter aussi le
            # féminin et le singulier (« allemandes », « allemande ») via la forme « allemand ».
            forms = [alias] + ([alias[:-1]] if alias.endswith("s") and len(alias) >= 6 else [])
            for tok in tokens:
                if any(word_matches_name(tok, f) for f in forms):
                    add(tok, "market_id", mid, cat.market_labels.get(mid, mid))
                    break
    return _drop_nested(hints)


def _drop_nested(hints: List[EntityHint]) -> List[EntityHint]:
    """Retire une entité dont la mention est incluse dans la mention d'une autre :
    dans « salon FITUR Madrid 2022 », « Madrid » fait partie du nom de l'événement,
    ce n'est pas une ville de départ ; dans « Terre de Lumière - France Printemps »,
    « France » fait partie du nom de la campagne, ce n'est pas un marché à filtrer."""
    norms = [normalize(h.mention) for h in hints]
    return [h for h, n in zip(hints, norms)
            if not any(len(o) > len(n) and contains_phrase(o, n) for o in norms)]
