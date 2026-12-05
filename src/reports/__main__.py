"""Produire une note de conjoncture PDF en ligne de commande.

    python -m src.reports --annee 2023                               # profil Direction, national
    python -m src.reports --annee 2023 --role Regional --region REG09
    python -m src.reports --annee 2024 --role Analyste --sortie note.pdf
"""

import argparse
from pathlib import Path

from src.monitoring.alerts import detect_alerts
from src.reports.note import NoteBuilder, NoteError
from src.reports.pdf import render_pdf
from src.security.rbac import UserContext


def main(argv=None):
    ap = argparse.ArgumentParser(description="Note de conjoncture touristique (PDF)")
    ap.add_argument("--annee", type=int, required=True)
    ap.add_argument("--role", choices=["Direction", "Analyste", "Regional"], default="Direction")
    ap.add_argument("--region", help="région du délégué (obligatoire pour Regional), ex. REG09")
    ap.add_argument("--utilisateur", default="ligne_de_commande", help="identifiant écrit dans l'audit")
    ap.add_argument("--sortie", type=Path, help="fichier PDF (défaut : note_conjoncture_<année>_<périmètre>.pdf)")
    args = ap.parse_args(argv)

    user = UserContext(args.utilisateur, args.role, args.region)
    try:
        note = NoteBuilder(alerts_provider=detect_alerts).build(user, args.annee)
    except NoteError as e:
        ap.error(str(e))
    sortie = args.sortie or Path(f"note_conjoncture_{args.annee}_{args.region or 'national'}.pdf")
    sortie.write_bytes(render_pdf(note))
    print(f"{note.titre} ({note.perimetre}) : {sortie} — {len(note.requetes)} requêtes tracées dans l'audit")


if __name__ == "__main__":
    main()
