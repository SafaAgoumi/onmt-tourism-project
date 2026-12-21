"""
Questions en darija : traduction mot à mot vers le français, AVANT le copilote.

    « Ch7al mn touriste ja l lmaghrib f 3am 2023 ? »
    « شحال من سائح جا للمغرب فعام 2023؟ »
        -> « combien de touristes sont arrivés au Maroc en 2023 ? »

Pourquoi un lexique et pas le modèle de langage ?
- Le modèle local (qwen2.5-coder:3b) comprend mal la darija, surtout en lettres arabes :
  mesuré sur eval/questions_darija.jsonl (README, section darija).
- Toute la suite du copilote (garde-fous, entités, couche KPI) travaille sur du français
  normalisé, où les lettres arabes DISPARAISSENT (src/semantic/catalog.normalize) : sans
  traduction, « البرازيل » (le Brésil) passerait inaperçu et le copilote répondrait le total.
- Un lexique est vérifiable : la réponse affiche la question comprise et la
  correspondance de chaque mot ; un collègue complète src/semantic/darija.yaml.

Règle de prudence : un mot en lettres arabes (ou en « arabizi » avec un chiffre-lettre,
comme « ch7al ») qui n'est pas dans le lexique n'est PAS ignoré. La question est refusée
en citant ce mot : il pourrait désigner un pays ou une période absents des données.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import yaml

LEXIQUE_PATH = Path(__file__).with_name("darija.yaml")

_ARABE = re.compile(r"[؀-ۿ]")
_TASHKEEL = re.compile(r"[ً-ٰٟـ]")  # voyelles brèves, tatweel
_CHIFFRES_ARABES = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
_ARABIZI = re.compile(r"[a-z][379]|^[379][a-z]{2,}")  # ch7al, m3a, 3am, 9al
_ORDINAL = re.compile(r"^\d+(e|er|re|eme|ème)$")  # « 3e », « 1er » : français
_JETON = re.compile(r"[A-Za-zÀ-ÿ0-9]+(?:'[A-Za-zÀ-ÿ0-9]+)?|[ء-ي٠-٩ٮ-ۓۺ-ۿ]+|[%?؟,،.!]")

# Préfixes collés : en lettres arabes « للمغرب » = « لل » + « مغرب » ; en arabizi « flmaghrib ».
PREFIXES_ARABES = [
    ("وال", "et"),
    ("فال", "en"),
    ("بال", "par"),
    ("لل", "à"),
    ("ال", ""),
    ("و", "et"),
    ("ف", "en"),
    ("ب", "par"),
    ("ل", "à"),
    ("د", "de"),
]
PREFIXES_LATINS = [("f", "en"), ("w", "et"), ("l", ""), ("d", "de"), ("b", "par")]

VILLES = (
    "Marrakech|Agadir|Tanger|Tétouan|Casablanca|Rabat|Salé|Kénitra|Fès|Meknès|Essaouira|Ouarzazate|"
    "Dakhla|Laâyoune|Oujda|Nador|Chefchaouen|Errachidia|Safi|El Jadida"
)
NOMS_PLURIELS = "touristes|touriste|sièges|arrivées|nuitées|dirhams|chambres|lits|vols|Espagnols|Français|Allemands"

# Remise en forme du français produit mot à mot : lisible pour le collègue, et mieux
# compris par la suite du copilote (« le taux d'occupation le plus faible »).
RETOUCHES = [
    (r"\b(en|à) (le )?Maroc\b", "au Maroc"),
    (rf"\ben (?=({VILLES})\b)", "à "),
    (r"\ben l'aéroport\b", "à l'aéroport"),
    (r"\ben les\b", "dans les"),
    (r"\bà (région|régions)\b", r"pour la \1"),
    (r"\bvisité (région|régions)\b", r"visité la \1"),
    (r"\bà le\b", "au"),
    (r"\bà les\b", "aux"),
    (r"\bde le\b", "du"),
    (r"\bde les\b", "des"),
    (r"\ben (l')?année (\d{4})\b", r"en \2"),
    (r"\bannée (\d{4})\b", r"\1"),
    (r"\ble plus (ROI|RevPAR|ADR)\b", r"le \1 le plus élevé"),
    (r"\ble plus (élevé|faible) (ROI|RevPAR|ADR|taux d'occupation|taux d'exécution|taux)\b", r"le \2 le plus \1"),
    (rf"\ble plus (?=({NOMS_PLURIELS})\b)", "le plus de "),
    (r"\bles (\w+) leurs\b", r"leurs \1"),
    (r"\b(marché|mois|région) premier\b", r"premier \1"),
    (r"\b(est|sont) (premier|marché)\b", r"\1 le \2"),
    (r"\b(est|a été|a) part\b", r"\1 la part"),
    (r"\b(est|a été) (taux|budget|ROI|RevPAR|ADR|nombre)\b", r"\1 le \2"),
    (r"\bquel (est|a été) la\b", r"quelle \1 la"),
    (r"\bquel (région|compagnie|campagne|ville|année|part)\b", r"quelle \1"),
    (r"\bquels sont (\d+) (de|des)\b", r"quels sont les \1"),
    (r"\bde (budget|Brésil|Japon|Canada|Portugal|Qatar|Mexique|Sénégal)\b", r"du \1"),
    (r"\bde (Royaume-Uni)\b", r"du \1"),
    (r"\bde (Pays-Bas|États-Unis|Émirats arabes unis)\b", r"des \1"),
    (r"\b(de|en|à) \1\b", r"\1"),
    (r"\bde (?=[AEIOUÉÈaeiouéèhH])", "d'"),
    (r"\s+([?,.!%])", r"\1"),
    (r"\s{2,}", " "),
]


def normaliser_arabe(mot: str) -> str:
    mot = _TASHKEEL.sub("", unicodedata.normalize("NFC", mot))
    for a, b in (
        ("أ", "ا"),
        ("إ", "ا"),
        ("آ", "ا"),
        ("ٱ", "ا"),
        ("ى", "ي"),
        ("ة", "ه"),
        ("گ", "ك"),
        ("ڭ", "ك"),
        ("ؤ", "و"),
        ("ئ", "ي"),
    ):
        mot = mot.replace(a, b)
    return mot


def normaliser_latin(mot: str) -> str:
    """Rapproche les orthographes de l'arabizi : ch7al = chhal = chal, sbanyoul = sbanyul.
    Le 3 (ع) est gardé : « 3la » (sur) et « a3la » (le plus élevé) restent distincts."""
    mot = unicodedata.normalize("NFKD", mot.lower())
    mot = "".join(c for c in mot if not unicodedata.combining(c)).replace("'", "")
    if re.search(r"[a-z]", mot):  # chiffres-lettres, pas les nombres
        for a, b in (("7", "h"), ("9", "q"), ("5", "kh"), ("8", "gh"), ("2", "a")):  # 3 (ع) reste 3
            mot = mot.replace(a, b)
    mot = mot.replace("sh", "ch").replace("ou", "u").replace("ee", "i")
    return re.sub(r"(.)\1+", r"\1", mot)


def cle(mot: str) -> str:
    return normaliser_arabe(mot) if _ARABE.search(mot) else normaliser_latin(mot)


@dataclass
class Lexique:
    mots: dict[str, str]
    expressions: dict[tuple[str, ...], str]
    marqueurs: set[str]
    longueur_max: int

    @classmethod
    def charger(cls, path: Path = LEXIQUE_PATH) -> Lexique:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        mots, expressions = {}, {}
        for fr, formes in (data.get("mots") or {}).items():
            for f in formes:
                mots.setdefault(cle(str(f)), str(fr))
        for fr, formes in (data.get("expressions") or {}).items():
            for f in formes:
                cles = tuple(cle(m) for m in _JETON.findall(str(f).translate(_CHIFFRES_ARABES)))
                if len(cles) == 1:  # « t7ttat » : un seul mot
                    mots.setdefault(cles[0], str(fr))
                else:
                    expressions.setdefault(cles, str(fr))
        return cls(
            mots,
            expressions,
            {cle(str(m)) for m in data.get("marqueurs_latins") or []},
            max((len(k) for k in expressions), default=1),
        )


@lru_cache(maxsize=1)
def lexique() -> Lexique:
    return Lexique.charger()


@dataclass
class Traduction:
    source: str
    langue: str  # francais | darija_latine | darija_arabe
    francais: str
    correspondances: list[tuple[str, str]] = field(default_factory=list)
    inconnus: list[str] = field(default_factory=list)

    @property
    def est_darija(self) -> bool:
        return self.langue != "francais"

    def as_dict(self) -> dict:
        return {
            "langue": self.langue,
            "question_source": self.source,
            "question_comprise": self.francais,
            "correspondances": [f"{d} → {f or '∅'}" for d, f in self.correspondances],
            "mots_inconnus": self.inconnus,
        }


def detecter(question: str, lex: Lexique | None = None) -> str:
    if _ARABE.search(question):
        return "darija_arabe"
    lex = lex or lexique()
    jetons = [j for j in _JETON.findall(question) if j[0].isalnum()]
    arabizi = any(_ARABIZI.search(j.lower()) and not _ORDINAL.match(j.lower()) for j in jetons)
    marqueurs = sum(cle(j) in lex.marqueurs for j in jetons)
    return "darija_latine" if arabizi or marqueurs >= 2 else "francais"


def _mot(jeton: str, lex: Lexique) -> tuple[str | None, str]:
    """(français, forme reconnue) ; (None, jeton) si inconnu."""
    k = cle(jeton)
    if k in lex.mots:
        return lex.mots[k], jeton
    arabe = bool(_ARABE.search(jeton))
    for prefixe, fr in (PREFIXES_ARABES if arabe else PREFIXES_LATINS):
        p = normaliser_arabe(prefixe) if arabe else prefixe
        reste = k[len(p) :]
        if k.startswith(p) and len(reste) >= (2 if arabe else 3):
            for essai in ((reste, "ال" + reste) if arabe else (reste,)):
                if essai in lex.mots:
                    return " ".join(x for x in (fr, lex.mots[essai]) if x), jeton
    return None, jeton


def traduire(question: str, lex: Lexique | None = None) -> Traduction:
    """Français inchangé ; darija traduite mot à mot (expressions d'abord)."""
    lex = lex or lexique()
    langue = detecter(question, lex)
    if langue == "francais":
        return Traduction(question, langue, question)
    jetons = _JETON.findall(question.translate(_CHIFFRES_ARABES))
    cles = [cle(j) for j in jetons]
    sortie, correspondances, inconnus = [], [], []
    i = 0
    while i < len(jetons):
        for n in range(min(lex.longueur_max, len(jetons) - i), 1, -1):  # expressions
            fr = lex.expressions.get(tuple(cles[i : i + n]))
            if fr is not None:
                sortie.append(fr)
                correspondances.append((" ".join(jetons[i : i + n]), fr))
                i += n
                break
        else:
            j = jetons[i]
            i += 1
            if j in "؟?":
                sortie.append("?")
                continue
            if j in "،,.!%":
                (
                    sortie.append(
                        ",",
                    )
                    if j == "،"
                    else sortie.append(j)
                )
                continue
            fr, forme = _mot(j, lex)
            if fr is not None:
                if fr:
                    sortie.append(fr)
                correspondances.append((forme, fr))
            elif j.isdigit():
                sortie.append(j)
            elif _ARABE.search(j) or (_ARABIZI.search(j.lower()) and not _ORDINAL.match(j.lower())):
                inconnus.append(j)
                sortie.append(j)
            else:
                sortie.append(j)  # mot français ou nom propre : gardé
    francais = " ".join(sortie)
    for motif, remplacement in RETOUCHES:
        francais = re.sub(motif, remplacement, francais)
    francais = francais.strip()
    if francais and not francais.endswith("?"):
        francais += " ?"
    francais = francais[0].upper() + francais[1:] if francais else francais
    return Traduction(question, langue, francais, correspondances, list(dict.fromkeys(inconnus)))
