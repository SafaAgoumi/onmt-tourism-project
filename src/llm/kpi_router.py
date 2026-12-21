"""
Choix d'une mesure par le LLM : il remplit une demande structurée au lieu d'écrire du SQL.

Un modèle de 3B se trompe surtout en ÉCRIVANT le calcul : jointure qui multiplie les
lignes, ratio dont le numérateur égale le dénominateur, colonne inventée. Choisir
« taux_occupation, par région, du plus faible au plus fort, 1 résultat » dans une liste
est une tâche bien plus simple. La formule, elle, vient de src/semantic/metrics.yaml.

Le décodage est CONTRAINT par un schéma JSON (structured outputs d'Ollama) : le modèle
ne peut citer qu'une mesure et une dimension qui existent. Les VALEURS de filtre restent
libres, pour que la vérification des valeurs (couche B) refuse une valeur inexistante
(« le poste Hélicoptères ») exactement comme dans le Text-to-SQL : une liste fermée
forcerait le modèle à choisir une valeur réelle, et une question piège recevrait le
chiffre d'autre chose.

Quand aucune mesure ne convient, le modèle répond « aucune » et le pipeline passe au
Text-to-SQL classique.

CONTRÔLE DE COUVERTURE (déterministe). Un petit modèle prend volontiers une mesure
VOISINE : « le chiffre d'affaires des stations de ski de Dakhla » devient le revenu
hôtelier de Dakhla, « les passagers arrivés par ferry à l'aéroport de Marrakech »
devient les arrivées maritimes de Marrakech. Le chiffre est réel, mais il répond à une
autre question. On vérifie donc que chaque mot significatif de la question est expliqué :
par le vocabulaire des mesures CHOISIES (metrics.yaml, « mots » et libellé), par une
entité reconnue ou un lieu connu, par une date, ou par un mot d'analyse générique
(« total », « quelle région », « évolution »…). Un mot inexpliqué (« ski », « ferry »,
« hélicoptères », « satisfaction ») renvoie au Text-to-SQL, qui a ses propres refus.
"""

import re
from collections.abc import Iterable
from typing import Any

from src.semantic.entity_linker import EntityHint
from src.semantic.metrics import (
    COMPARISONS,
    HINT_DIMENSION,
    MetricCompiler,
    MetricQuery,
    UnsupportedQuery,
    normalize_filters,
)

NONE = "aucune"

# Mots d'analyse et mots-outils : ils ne désignent aucune donnée particulière.
GENERIC_WORDS = set("""
le la les l un une des du de d au aux a en et ou par pour sur dans avec sans ce cet cette ces
son sa ses leur leurs qui que qu quoi quel quelle quels quelles combien comment est sont ont ete
etait etaient fait il elle ils on y se s ne pas plus moins tres tout tous toute toutes entre
vers chez depuis selon donne donner moi nous vous mon ma mes votre vos notre nos affiche
afficher liste lister indique indiquer montre montrer calcule calculer peux pouvez dire je veux
voudrais savoir connaitre total totale totaux nombre volume montant valeur niveau moyen moyenne
moyens moyennes global globale globales national nationale nationaux ensemble cumul cumule
cumulee annee annees annuel annuelle mois mensuel mensuelle trimestre trimestriel semestre
premier premiere deuxieme dernier derniere record absolu absolue eleve elevee eleves haut haute
fort forte forts faible faibles bas basse grand grande grands meilleur meilleure pire classement
top principal principaux principale importante important evolution evolue croissance hausse
baisse augmentation augmente diminution variation compare comparee comparaison comparer rapport
ecart difference part proportion pourcentage taux ratio repartition detail chaque region regions
regional regionale marche marches pays maroc marocain marocaine royaume tourisme touristique
touristiques enregistre enregistree enregistrees enregistres atteint generee genere generes
realise realisee connu affiche accueilli comptabilise comptabilisees compte comptent possede
regroupe regroupent offre propose dernierement depuis ete etait ville villes destination
destinations type types compagnie compagnies aerienne aeriennes aeroport poste postes budgetaire
budgetaires campagne campagnes evenement evenements salon salons festival canal canaux
international internationaux internationale onmt office ayant echelle tableau bord recapitulatif
synthese correlation lien dirham dirhams mad venus janvier fevrier mars avril mai juin juillet
aout septembre octobre novembre decembre
""".split())  # noqa: SIM905 (liste lisible, un mot par entrée)
MIN_WORD = 3
FILTER_DIMENSIONS = [
    "region",
    "marche",
    "type_destination",
    "compagnie",
    "aeroport",
    "ville_depart",
    "poste_budgetaire",
    "campagne",
    "canal",
    "evenement",
    "type_evenement",
]

RULES = """Tu es l'assistant analytique de l'Office National Marocain du Tourisme (ONMT).
Tu ne réponds PAS par du SQL : tu choisis, dans le catalogue ci-dessous, la mesure qui répond à la
question et tu remplis une demande JSON.

### CHAMPS
- mesures : une ou plusieurs mesures du catalogue. Si aucune ne répond EXACTEMENT à la question,
  réponds ["aucune"] (une autre méthode prendra le relais). Ne prends jamais une mesure voisine.
- annees : années citées. mois : numéros des mois cités (février = 2 ; premier trimestre = 1, 2, 3).
- filtres : valeurs qui restreignent le calcul, par dimension. Recopie les ENTITÉS RECONNUES.
  Si la question cite un critère qui n'est pas dans les entités reconnues, mets-le quand même tel quel.
- par : dimension(s) de regroupement, SEULEMENT si la question demande un classement ou un détail
  (« par région », « quelle région… », « quel mois… »). Une valeur nationale, globale, « au Maroc »
  ou « totale » se calcule sans regroupement : par = [].
- ordre : "desc" pour le plus grand / premier / record, "asc" pour le plus faible, sinon "aucun".
- limite : nombre de résultats demandés (« quelle région » = 1, « les 3 régions » = 3), sinon 0.
- comparer : "variation_pct" (évolution, croissance en %) ou "variation_abs" (écart en valeur) entre
  les DEUX années de « annees » ; sinon "aucune".
"""

EXAMPLES = [
    (
        "Combien de passagers aériens ont été transportés en 2024 ?",
        [],
        {
            "mesures": ["passagers"],
            "annees": [2024],
            "mois": [],
            "filtres": {},
            "par": [],
            "ordre": "aucun",
            "limite": 0,
            "comparer": "aucune",
        },
    ),
    (
        "Quelles sont les 2 compagnies qui ont transporté le plus de passagers en 2022 ?",
        [],
        {
            "mesures": ["passagers"],
            "annees": [2022],
            "mois": [],
            "filtres": {},
            "par": ["compagnie"],
            "ordre": "desc",
            "limite": 2,
            "comparer": "aucune",
        },
    ),
    (
        "De combien de pourcents le budget engagé à Fès a-t-il évolué entre 2022 et 2024 ?",
        ["« Fès » -> region = 'REG03' (Fès-Meknès)"],
        {
            "mesures": ["budget_engage"],
            "annees": [2022, 2024],
            "mois": [],
            "filtres": {"region": ["REG03"]},
            "par": [],
            "ordre": "aucun",
            "limite": 0,
            "comparer": "variation_pct",
        },
    ),
    (
        "Donne le taux d'exécution du budget mois par mois en juillet et août 2024.",
        [],
        {
            "mesures": ["taux_execution"],
            "annees": [2024],
            "mois": [7, 8],
            "filtres": {},
            "par": ["mois"],
            "ordre": "aucun",
            "limite": 0,
            "comparer": "aucune",
        },
    ),
    (
        "Quels partenariats avec des tour-opérateurs ont été clôturés ?",
        [],
        {
            "mesures": ["aucune"],
            "annees": [],
            "mois": [],
            "filtres": {},
            "par": [],
            "ordre": "aucun",
            "limite": 0,
            "comparer": "aucune",
        },
    ),
]


def _root(word: str) -> str:
    return word[: max(4, len(word) - 3)]


def _matches(token: str, vocab: set[str]) -> bool:
    if token in vocab or token.rstrip("sx") in vocab:
        return True
    if len(token) < 4:  # « d », « des » : pas de rapprochement par préfixe
        return False
    r = _root(token)
    return any(v.startswith(r) or token.startswith(_root(v)) for v in vocab if len(v) >= 4)


SHARE_WORDS = {
    "part",
    "parts",
    "proportion",
    "pourcentage",
    "pourcent",
    "pourcents",
    "poids",
    "represente",
    "representent",
    "quote",
}
INTERROGATIVES = {"quel", "quelle", "quels", "quelles"}


class KPIRouter:
    def __init__(self, llm, compiler: MetricCompiler | None = None):
        self.llm = llm
        self.compiler = compiler or MetricCompiler()

    @staticmethod
    def available(llm) -> bool:
        return callable(getattr(llm, "generate_json", None))

    # ------------------------------------------------------------------ catalogue
    def measures_for(self, allowed_tables: Iterable[str]) -> list[str]:
        """Mesures calculables avec les tables du profil (le RBAC reste la frontière)."""
        allowed = set(allowed_tables)
        return [m for m in self.compiler.measures if set(self.compiler.base_tables(m)) <= allowed]

    def _catalogue(self, measures: list[str]) -> str:
        lines = []
        for m in measures:
            d = self.compiler.measures[m]
            tables = self.compiler.base_tables(m)
            dims = sorted(
                {k for t in tables for k in self.compiler.tables[t] if k != "temps"}
                | ({"type_destination"} if all("region" in self.compiler.tables[t] for t in tables) else set())
            )
            when = "par année" if any(self.compiler.tables[t]["temps"] == "year" for t in tables) else "par mois"
            lines.append(f"- {m} : {d['libelle']} [{d['unite']}] ; relevé {when} ; dimensions : {', '.join(dims)}")
        return "\n".join(lines)

    def schema(self, measures: list[str]) -> dict[str, Any]:
        str_list = {"type": "array", "items": {"type": "string"}}
        return {
            "type": "object",
            "properties": {
                "mesures": {"type": "array", "items": {"type": "string", "enum": measures + [NONE]}},
                "annees": {"type": "array", "items": {"type": "integer"}},
                "mois": {"type": "array", "items": {"type": "integer"}},
                "filtres": {"type": "object", "properties": {d: str_list for d in FILTER_DIMENSIONS}},
                "par": {"type": "array", "items": {"type": "string", "enum": sorted(self.compiler.dimensions)}},
                "ordre": {"type": "string", "enum": ["aucun", "desc", "asc"]},
                "limite": {"type": "integer"},
                "comparer": {"type": "string", "enum": [NONE, *COMPARISONS]},
            },
            "required": ["mesures", "annees", "mois", "filtres", "par", "ordre", "limite", "comparer"],
        }

    def build_prompt(self, question: str, hints: list[EntityHint], measures: list[str]) -> str:
        import json

        parts = [RULES, "### CATALOGUE DES MESURES", self._catalogue(measures), "", "### EXEMPLES"]
        for q, h, answer in EXAMPLES:
            parts.append(f"Question : {q}")
            if h:
                parts.append("Entités reconnues : " + " ; ".join(h))
            parts.append("Demande : " + json.dumps(answer, ensure_ascii=False))
            parts.append("")
        parts.append("### À TOI")
        parts.append(f"Question : {question}")
        if hints:
            parts.append(
                "Entités reconnues : "
                + " ; ".join(
                    f"« {h.mention} » -> {HINT_DIMENSION.get(h.column, h.column)} = '{h.value}' ({h.label})"
                    for h in hints
                )
            )
        parts.append("Demande :")
        return "\n".join(parts)

    # ------------------------------------------------------------------ couverture
    def vocabulary(self, measures: Iterable[str]) -> set[str]:
        from src.semantic.catalog import normalize

        words: set[str] = set()
        for m in measures:
            d = self.compiler.measures[m]
            text = " ".join([d.get("libelle", ""), " ".join(d.get("mots", [])), m.replace("_", " ")])
            words.update(w for w in normalize(text).split() if len(w) >= MIN_WORD)
            if d.get("type") == "ratio":
                words |= self.vocabulary([d["num"], d["den"]])
            elif d.get("type") == "part":
                words |= self.vocabulary([d["base"]])
        return words

    def unexplained_terms(
        self,
        question: str,
        measures: Iterable[str],
        hints: list[EntityHint],
        dimensions: Iterable[str] = (),
        filter_values: dict | None = None,
    ) -> list[str]:
        """Mots significatifs de la question qu'aucune partie de la demande n'explique.

        dimensions : celles que la demande regroupe ou filtre ; leur vocabulaire, les valeurs
        de leur colonne et, pour region / marche, les noms et gentilés connus sont acceptés."""
        from src.semantic.catalog import get_catalog, normalize, word_matches_name

        cat = get_catalog()
        dims = set(dimensions)
        vocab = self.vocabulary(measures) | GENERIC_WORDS
        dim_words = self.compiler.metrics.get("vocabulaire_dimensions", {})
        for d in dims:
            vocab |= {w for x in dim_words.get(d, []) for w in normalize(x).split()}
            column = {"type_destination": "destination_type", "type_evenement": "event_type", "canal": "channel"}.get(d)
            if column:
                vocab |= {w for v in cat.categorical_values.get(column, ()) for w in v.split() if len(w) >= 4}
        explained = {w for h in hints for w in normalize(h.mention).split()}
        # Valeurs de filtre de la demande : la couche B vérifiera qu'elles existent
        explained |= {w for vals in (filter_values or {}).values() for v in vals for w in normalize(str(v)).split()}
        explained |= {w for h in hints for w in normalize(h.label).split()}
        places = {w for p in cat.moroccan_places for w in p.split()}
        market_words = [w for name in cat.markets for w in name.split() if len(w) >= 4]
        out = []
        for tok in re.findall(r"[a-z0-9]+", normalize(question)):
            if len(tok) < MIN_WORD or tok.isdigit() or tok in explained or tok in places:
                continue
            if "marche" in dims and any(word_matches_name(tok, w) for w in market_words):
                continue  # « allemandes » avec un filtre ou un regroupement par marché
            if not _matches(tok, vocab):
                out.append(tok)
        return list(dict.fromkeys(out))

    # ------------------------------------------------------------------ corrections
    def _triggers(self, dim: str) -> set[str]:
        from src.semantic.catalog import normalize

        words = self.compiler.metrics.get("vocabulaire_dimensions", {}).get(dim, [])
        return {normalize(w) for w in words}

    def refine(self, question: str, q: MetricQuery) -> tuple[MetricQuery, list[str]]:
        """Corrections DÉTERMINISTES de la forme de la demande, d'après les mots de la question.

        Le modèle choisit bien la mesure mais se trompe souvent sur la forme : il oublie le
        regroupement de « quel mois… », découpe par région une valeur nationale, prend une
        « part » pour un volume, met « Maroc » en filtre. Chaque correction est notée et
        affichée dans le raisonnement."""
        from src.semantic.catalog import normalize

        notes: list[str] = []
        tokens = re.findall(r"[a-z0-9]+", normalize(question))
        token_set = set(tokens)

        # 1. Valeurs de filtre qui ne désignent aucune donnée : « Maroc », « national »,
        #    « international ». Une valeur inconnue mais significative (« Hélicoptères ») est
        #    gardée : la couche B la refusera.
        for dim, values in list(q.filtres.items()):
            kept = [
                v for v in values if not set(normalize(str(v)).split()) <= (GENERIC_WORDS | {"maroc", "tout", "tous"})
            ]
            if kept != values:
                notes.append(
                    f"filtre {dim} = {', '.join(map(str, set(values) - set(kept)))} retiré " "(périmètre national)"
                )
                if kept:
                    q.filtres[dim] = kept
                else:
                    del q.filtres[dim]

        # 2. Regroupement demandé par la question : « quel mois », « quelle région »,
        #    « les 3 régions », « quel type de destination ».
        tables = {t for m in q.mesures for t in self.compiler.base_tables(m)}
        for i, tok in enumerate(tokens):
            nxt = tokens[i + 1 : i + 3]
            if tok in INTERROGATIVES or (tok == "les" and nxt and nxt[0].isdigit()):
                words = [w for w in nxt if not w.isdigit()][:1]
                for dim in self.compiler.dimensions:
                    if dim in ("annee",) or dim in q.par or not words:
                        continue
                    if words[0] in self._triggers(dim) or words[0].rstrip("sx") in self._triggers(dim):
                        # « quel type de destination » / « quel type d'événement » ; mais
                        # « quel événement » regroupe par événement, pas par type
                        if dim.startswith("type_") != (words[0] == "type"):
                            continue
                        if dim == "type_destination" and "destination" not in token_set:
                            continue
                        if dim == "type_evenement" and not ({"evenement", "evenements"} & token_set):
                            continue
                        try:
                            for t in tables:
                                self.compiler._dim_expr(t, dim)
                        except UnsupportedQuery:  # dimension absente d'une des tables
                            continue
                        q.par.append(dim)
                        notes.append(f"regroupement par {dim} ajouté (« {tok} {words[0]} »)")
                        break

        # 3. Regroupement sans mot de la question pour le justifier : retiré (« national »).
        for dim in list(q.par):
            if dim in ("annee", "mois") or q.par.count(dim) > 1:
                continue
            if not any(_matches(t, self._triggers(dim)) for t in tokens):
                q.par.remove(dim)
                notes.append(f"regroupement par {dim} retiré (la question ne le demande pas)")

        # 4. Une « part » sans mot de part dans la question : c'est le volume qui est demandé.
        for i, m in enumerate(q.mesures):
            d = self.compiler.measures[m]
            if d.get("type") == "part" and not (SHARE_WORDS & token_set):
                q.mesures[i] = d["base"]
                notes.append(f"{m} remplacé par {d['base']} (la question ne demande pas une part)")

        # 5. « De combien de dirhams… » : un écart en valeur, pas en pourcentage.
        unit = re.search(r"\bde combien d[e']?\s*(\w+)", normalize(question))
        if q.comparer == "variation_pct" and unit and not unit.group(1).startswith(("pour", "point")):
            q.comparer = "variation_abs"
            notes.append(f"comparaison en valeur (« de combien de {unit.group(1)} »)")

        # 6. Comparaison : le tri porte sur la variation ; sans regroupement, il n'a pas de sens.
        if not q.par and (q.ordre or q.limite) and not q.comparer:
            notes.append("tri et limite retirés (une seule valeur)")
            q.ordre, q.limite = None, None
        q.par = list(dict.fromkeys(q.par))
        return q, notes

    # ------------------------------------------------------------------ décision
    def route(
        self, question: str, hints: list[EntityHint], allowed_tables: Iterable[str]
    ) -> tuple[MetricQuery | None, dict[str, Any], str]:
        """(demande, réponse brute du LLM, explication). La demande vaut None si le LLM
        répond « aucune » ou si une entité reconnue ne peut pas servir de filtre."""
        measures = self.measures_for(allowed_tables)
        raw = self.llm.generate_json(self.build_prompt(question, hints, measures), self.schema(measures))
        chosen = [m for m in raw.get("mesures") or [] if m != NONE]
        if not chosen:
            return None, raw, "aucune mesure du catalogue ne répond à la question"
        filters: dict[str, list[str]] = {
            d: [str(v) for v in vals if str(v).strip()] for d, vals in (raw.get("filtres") or {}).items() if vals
        }
        # Les entités reconnues de façon déterministe font foi pour leur dimension. Une entité
        # que la couche de mesures ne sait pas filtrer (partenaire…) : on passe la main au SQL,
        # plutôt que de l'ignorer et de répondre pour un périmètre plus large que la question.
        for h in hints:
            dim = HINT_DIMENSION.get(h.column)
            if dim is None:
                return None, raw, f"l'entité « {h.mention} » ({h.column}) n'est pas une dimension des mesures"
            if h.value not in filters.get(dim, []):
                filters[dim] = list(dict.fromkeys(filters.get(dim, []) + [h.value]))
        q = MetricQuery(
            mesures=list(dict.fromkeys(chosen)),
            annees=sorted({int(y) for y in raw.get("annees") or []}),
            mois=sorted({int(m) for m in raw.get("mois") or [] if 1 <= int(m) <= 12}),
            filtres=normalize_filters(filters),
            par=list(dict.fromkeys(raw.get("par") or [])),
            ordre=raw.get("ordre") if raw.get("ordre") in ("asc", "desc") else None,
            limite=int(raw["limite"]) if raw.get("limite") and int(raw["limite"]) > 0 else None,
            comparer=raw.get("comparer") if raw.get("comparer") in COMPARISONS else None,
        )
        q, notes = self.refine(question, q)
        raw = {**raw, "_corrections": notes}
        try:
            self.compiler.validate(q)
        except UnsupportedQuery as err:
            return None, raw, f"demande incohérente après correction : {err}"
        used = list(q.filtres) + q.par + (["annee"] if q.annees else []) + (["mois"] if q.mois else [])
        unexplained = self.unexplained_terms(question, q.mesures, hints, used, q.filtres)
        if unexplained:
            return None, raw, (f"la demande ({', '.join(q.mesures)}) n'explique pas : " f"{', '.join(unexplained)}")
        return q, raw, "mesure choisie dans le catalogue"
