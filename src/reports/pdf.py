"""
Mise en page PDF d'une note de conjoncture (ReportLab) et ses graphiques (matplotlib).

    from src.reports.pdf import render_pdf
    pdf_bytes = render_pdf(note)          # note : src.reports.note.Note

Choix expliqués
---------------
- Gabarit FICTIF : bandeau « document pédagogique, données synthétiques » sur chaque page.
  Le document ne doit jamais pouvoir passer pour une publication officielle.
- Polices standard du PDF (Helvetica) : rien à installer, identique sous Windows et dans
  l'image Docker. Elles couvrent le français (accents, espaces insécables).
- Tout texte venant des données (noms de campagnes, messages d'alerte) est échappé avant
  d'être placé dans un paragraphe ReportLab, qui interprète un petit HTML : un nom
  contenant « < » ou « & » ne casse pas la mise en page et n'injecte rien.
- Graphiques (méthode du skill dataviz) : un graphique = une question ; l'année de la
  note en bleu, l'année précédente en gris (repère) ; traits fins, grille discrète,
  légende ET étiquettes directes ; les valeurs exactes sont aussi dans les tableaux.
"""

from __future__ import annotations

import io
from xml.sax.saxutils import escape

import matplotlib

matplotlib.use("Agg")  # pas d'écran : rendu en mémoire
import matplotlib.pyplot as plt
from matplotlib.ticker import FuncFormatter
from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    Image,
    KeepTogether,
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from src.reports.note import Note, fmt_evolution, fmt_nombre, fmt_valeur

# Couleurs (palette de référence du skill dataviz, mode clair)
BLEU = "#257de0"  # série principale : l'année de la note
GRIS = "#9c9c9c"  # repère : l'année précédente
TEXTE = "#191919"
TEXTE_2 = "#666666"
GRILLE = "#e6e6e6"
ACCENT = colors.HexColor("#0b6e69")  # bandeau du gabarit (même vert-bleu que l'interface)

LARGEUR = A4[0] - 36 * mm
MOIS_COURTS = ["janv.", "févr.", "mars", "avr.", "mai", "juin", "juil.", "août", "sept.", "oct.", "nov.", "déc."]


# ------------------------------------------------------------------------------
# Graphiques
# ------------------------------------------------------------------------------
def _axes(fig_w_mm: float, fig_h_mm: float):
    fig, ax = plt.subplots(figsize=(fig_w_mm / 25.4, fig_h_mm / 25.4), dpi=200)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(GRILLE)
    ax.tick_params(colors=TEXTE_2, labelsize=7, length=0)
    ax.set_axisbelow(True)
    return fig, ax


def _png(fig) -> io.BytesIO:
    buf = io.BytesIO()
    fig.savefig(buf, format="png", bbox_inches="tight", facecolor="white")
    plt.close(fig)
    buf.seek(0)
    return buf


def chart_mensuel(note: Note) -> io.BytesIO | None:
    """Arrivées mois par mois : l'année de la note contre l'année précédente."""
    if not note.mensuel:
        return None
    fig, ax = _axes(170, 62)
    x = list(range(12))
    for annee, couleur, largeur, marqueur in ((note.precedente, GRIS, 1.3, None), (note.annee, BLEU, 1.8, "o")):
        y = note.mensuel.get(annee) or []
        pts = [(i, v) for i, v in zip(x, y, strict=False) if v is not None]
        if not pts:
            continue
        ax.plot(
            [p[0] for p in pts],
            [p[1] for p in pts],
            color=couleur,
            linewidth=largeur,
            marker=marqueur,
            markersize=3.5,
            markeredgecolor="white",
            markeredgewidth=0.8,
            label=str(annee),
            zorder=3,
        )
        ax.annotate(
            str(annee), xy=pts[-1], xytext=(6, 0), textcoords="offset points", va="center", fontsize=7, color=TEXTE_2
        )  # étiquette directe
    ax.set_xticks(x, MOIS_COURTS)
    ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: fmt_nombre(v)))
    ax.grid(axis="y", color=GRILLE, linewidth=0.6)
    ax.set_ylim(bottom=0)
    ax.set_xlim(-0.3, 11.8)
    ax.legend(loc="upper left", frameon=False, fontsize=7, labelcolor=TEXTE_2, ncols=2)
    return _png(fig)


def chart_marches(note: Note) -> io.BytesIO | None:
    """Premiers marchés émetteurs de l'année : une seule série, valeur au bout de chaque barre."""
    if not note.marches:
        return None
    lignes = list(reversed(note.marches))  # le premier en haut
    fig, ax = _axes(170, 8 + 6.5 * len(lignes))
    noms = [m["marche"] for m in lignes]
    valeurs = [m["arrivees"] or 0 for m in lignes]
    ax.barh(noms, valeurs, height=0.62, color=BLEU, zorder=3)
    for i, m in enumerate(lignes):
        ax.annotate(
            f"{fmt_nombre(m['arrivees'])}  ({fmt_valeur(m['part'], '%')})",
            xy=(valeurs[i], i),
            xytext=(4, 0),
            textcoords="offset points",
            va="center",
            fontsize=7,
            color=TEXTE,
        )
    ax.xaxis.set_major_formatter(FuncFormatter(lambda v, _: fmt_nombre(v)))
    ax.grid(axis="x", color=GRILLE, linewidth=0.6)
    ax.set_xlim(0, max(valeurs) * 1.28)
    ax.tick_params(axis="y", labelsize=7.5, labelcolor=TEXTE)
    return _png(fig)


# ------------------------------------------------------------------------------
# Styles et briques
# ------------------------------------------------------------------------------
def _styles():
    base = getSampleStyleSheet()
    s = {
        "titre": ParagraphStyle(
            "titre",
            parent=base["Title"],
            fontName="Helvetica-Bold",
            fontSize=20,
            leading=24,
            alignment=0,
            textColor=colors.HexColor(TEXTE),
            spaceAfter=2,
        ),
        "sous_titre": ParagraphStyle(
            "sous_titre", parent=base["Normal"], fontSize=9.5, textColor=colors.HexColor(TEXTE_2), spaceAfter=10
        ),
        "h2": ParagraphStyle(
            "h2",
            parent=base["Heading2"],
            fontName="Helvetica-Bold",
            fontSize=12.5,
            textColor=ACCENT,
            spaceBefore=12,
            spaceAfter=5,
        ),
        "corps": ParagraphStyle(
            "corps", parent=base["Normal"], fontSize=9.5, leading=13.5, textColor=colors.HexColor(TEXTE)
        ),
        "puce": ParagraphStyle(
            "puce",
            parent=base["Normal"],
            fontSize=10,
            leading=14.5,
            leftIndent=10,
            bulletIndent=0,
            textColor=colors.HexColor(TEXTE),
            spaceAfter=2,
        ),
        "petit": ParagraphStyle(
            "petit", parent=base["Normal"], fontSize=7.5, leading=10, textColor=colors.HexColor(TEXTE_2)
        ),
        "cellule": ParagraphStyle("cellule", parent=base["Normal"], fontSize=8.5, leading=11),
        "tete": ParagraphStyle("tete", parent=base["Normal"], fontName="Helvetica-Bold", fontSize=8.5, leading=11),
        "tete_d": ParagraphStyle(
            "tete_d", parent=base["Normal"], fontName="Helvetica-Bold", fontSize=8.5, leading=11, alignment=TA_RIGHT
        ),
        "cellule_d": ParagraphStyle("cellule_d", parent=base["Normal"], fontSize=8.5, leading=11, alignment=TA_RIGHT),
        "sql": ParagraphStyle(
            "sql",
            parent=base["Code"],
            fontName="Courier",
            fontSize=6.5,
            leading=8.2,
            leftIndent=0,
            textColor=colors.HexColor(TEXTE_2),
            spaceAfter=6,
        ),
    }
    return s


def _p(text: str, style) -> Paragraph:
    return Paragraph(escape(str(text)), style)


def _table(entetes: list[str], lignes: list[list[str]], largeurs: list[float], st, droite_a_partir: int = 1):
    data = [[_p(h, st["tete"] if i < droite_a_partir else st["tete_d"]) for i, h in enumerate(entetes)]]
    for ligne in lignes:
        data.append([_p(v, st["cellule"] if i < droite_a_partir else st["cellule_d"]) for i, v in enumerate(ligne)])
    t = Table(data, colWidths=largeurs, repeatRows=1)
    t.setStyle(
        TableStyle(
            [
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("LINEBELOW", (0, 0), (-1, 0), 0.8, colors.HexColor(TEXTE_2)),
                ("LINEBELOW", (0, 1), (-1, -1), 0.3, colors.HexColor(GRILLE)),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("TOPPADDING", (0, 0), (-1, -1), 3),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
            ]
        )
    )
    return t


def _image(buf: io.BytesIO, largeur: float) -> Image:
    img = Image(buf)
    ratio = img.imageHeight / img.imageWidth
    img.drawWidth, img.drawHeight = largeur, largeur * ratio
    return img


# ------------------------------------------------------------------------------
# Document
# ------------------------------------------------------------------------------
def render_pdf(note: Note) -> bytes:
    st = _styles()
    buf = io.BytesIO()

    def page(canvas, doc):
        w, h = A4
        canvas.saveState()
        canvas.setFillColor(ACCENT)
        canvas.rect(0, h - 11 * mm, w, 11 * mm, stroke=0, fill=1)
        canvas.setFillColor(colors.white)
        canvas.setFont("Helvetica-Bold", 8.5)
        canvas.drawString(18 * mm, h - 7 * mm, "ONMT · Copilote analytique")
        canvas.setFont("Helvetica", 8)
        canvas.drawRightString(w - 18 * mm, h - 7 * mm, "Document pédagogique · données synthétiques · ne pas diffuser")
        canvas.setFillColor(colors.HexColor(TEXTE_2))
        canvas.setFont("Helvetica", 7)
        canvas.drawString(
            18 * mm,
            10 * mm,
            f"{note.titre} · {note.perimetre} · générée le " f"{note.genere_le:%d/%m/%Y à %H:%M} pour {note.profil}",
        )
        canvas.drawRightString(w - 18 * mm, 10 * mm, f"page {doc.page}")
        canvas.restoreState()

    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=18 * mm,
        rightMargin=18 * mm,
        topMargin=20 * mm,
        bottomMargin=18 * mm,
        title=note.titre,
        author="Copilote ONMT (version pédagogique)",
        subject=note.perimetre,
    )
    story = [
        _p(note.titre, st["titre"]),
        _p(
            f"Périmètre : {note.perimetre} · comparaison avec {note.precedente} · " f"profil {note.profil}",
            st["sous_titre"],
        ),
    ]

    # L'essentiel
    story.append(_p("L'essentiel", st["h2"]))
    for phrase in note.synthese:
        story.append(Paragraph(escape(phrase), st["puce"], bulletText="•"))

    # Chiffres clés
    if note.chiffres:
        story.append(_p("Chiffres clés", st["h2"]))
        lignes = [
            [
                f.libelle,
                fmt_valeur(f.valeur, f.unite),
                fmt_valeur(f.precedente, f.unite),
                fmt_evolution(f.evolution, f.mode),
            ]
            for f in note.chiffres
        ]
        story.append(
            _table(
                ["Indicateur", str(note.annee), str(note.precedente), "Évolution"],
                lignes,
                [LARGEUR * 0.49, LARGEUR * 0.18, LARGEUR * 0.18, LARGEUR * 0.15],
                st,
            )
        )
        story.append(Spacer(1, 2))
        story.append(_p("Évolution en % pour les volumes et les montants, en points pour les taux.", st["petit"]))

    # Saisonnalité
    mensuel = chart_mensuel(note)
    if mensuel:
        story.append(
            KeepTogether(
                [
                    _p(f"Arrivées de touristes par mois, {note.annee} et {note.precedente}", st["h2"]),
                    _image(mensuel, LARGEUR),
                ]
            )
        )

    # Marchés émetteurs
    marches = chart_marches(note)
    if marches:
        bloc = [
            _p(f"Premiers marchés émetteurs en {note.annee} (arrivées et part)", st["h2"]),
            _image(marches, LARGEUR),
            Spacer(1, 4),
        ]
        lignes = [
            [m["marche"], fmt_nombre(m["arrivees"]), fmt_valeur(m["part"], "%"), fmt_evolution(m["evolution"], "pct")]
            for m in note.marches
        ]
        bloc.append(
            _table(
                ["Marché émetteur", f"Arrivées {note.annee}", "Part", f"Évolution / {note.precedente}"],
                lignes,
                [LARGEUR * 0.40, LARGEUR * 0.22, LARGEUR * 0.16, LARGEUR * 0.22],
                st,
            )
        )
        story.append(KeepTogether(bloc))

    # Régions
    if note.regions:
        cols = [c for c in ("arrivees", "nuitees", "taux_occupation") if c in note.regions[0]]
        noms = {"arrivees": "Arrivées", "nuitees": "Nuitées", "taux_occupation": "Taux d'occupation"}
        lignes = [
            [r["region"]] + [fmt_valeur(r[c], "%" if c == "taux_occupation" else "") for c in cols]
            for r in note.regions
        ]
        largeur_reste = (LARGEUR * 0.58) / len(cols)
        story.append(
            KeepTogether(
                [
                    _p(f"Régions en {note.annee}", st["h2"]),
                    _table(
                        ["Région"] + [noms[c] for c in cols], lignes, [LARGEUR * 0.42] + [largeur_reste] * len(cols), st
                    ),
                ]
            )
        )

    # Alertes (titre et tableau ensemble : jamais un titre seul en bas de page)
    titre_alertes = _p(f"Alertes du monitoring en {note.annee}", st["h2"])
    if note.alertes:
        lignes = [[a.severite, a.periode, a.message] for a in note.alertes]
        story.append(
            KeepTogether(
                [
                    titre_alertes,
                    _table(
                        ["Sévérité", "Période", "Constat"],
                        lignes,
                        [LARGEUR * 0.12, LARGEUR * 0.18, LARGEUR * 0.70],
                        st,
                        droite_a_partir=99,
                    ),
                ]
            )
        )
    else:
        story.append(KeepTogether([titre_alertes, _p("Aucune alerte dans ce périmètre pour l'année.", st["corps"])]))

    # Sources et méthode
    story.append(_p("Sources et méthode", st["h2"]))
    story.append(
        _p(
            "Chaque chiffre de cette note est calculé par une formule validée de la couche "
            "sémantique (src/semantic/metrics.yaml), exécutée dans le bac à sable de données du "
            "profil et tracée dans le journal d'audit. Les phrases de « L'essentiel » sont écrites "
            "par des règles à partir de ces chiffres : aucun texte n'est rédigé par le modèle de "
            "langage. Les données sont synthétiques (graine fixe) : elles servent à l'apprentissage "
            "et ne décrivent pas la réalité.",
            st["corps"],
        )
    )
    story.append(Spacer(1, 6))
    story.append(_p("Formules", st["corps"]))
    story.append(
        _table(
            ["Mesure", "Formule"],
            [[m, f] for m, f in sorted(note.formules.items())],
            [LARGEUR * 0.25, LARGEUR * 0.75],
            st,
            droite_a_partir=99,
        )
    )
    story.append(Spacer(1, 6))
    story.append(
        _p("Fichiers sources : " + ", ".join(f"data/synthetic/{t}.parquet" for t in sorted(note.tables)), st["petit"])
    )
    story.append(PageBreak())
    story.append(_p("Annexe : requêtes exécutées", st["h2"]))
    for titre, sql in note.requetes:
        story.append(_p(titre, st["petit"]))
        story.append(_p(sql, st["sql"]))

    doc.build(story, onFirstPage=page, onLaterPages=page)
    return buf.getvalue()
