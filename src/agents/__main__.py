"""Analyse approfondie en ligne de commande (experts métier + synthèse COMEX).

python -m src.agents "Comment se porte le marché allemand en 2023 ?"
python -m src.agents "Saisonnalité à Agadir" --role Regional --region REG09
python -m src.agents "Bilan 2024" --sans-modele       # plan et synthèse par règles
"""

import argparse
import json

from src.agents.orchestrator import Orchestrateur
from src.security.rbac import UserContext


def main(argv=None):
    ap = argparse.ArgumentParser(description="Analyse multi-agents d'une question complexe")
    ap.add_argument("question")
    ap.add_argument("--role", choices=["Direction", "Analyste", "Regional"], default="Direction")
    ap.add_argument("--region", help="région du délégué (obligatoire pour Regional), ex. REG09")
    ap.add_argument("--utilisateur", default="ligne_de_commande", help="identifiant écrit dans l'audit")
    ap.add_argument("--sans-modele", action="store_true", help="ne pas appeler le modèle local")
    ap.add_argument("--json", action="store_true", help="résultat complet en JSON")
    args = ap.parse_args(argv)

    llm = None
    if not args.sans_modele:
        from src.llm.client import get_llm_client

        llm = get_llm_client()
    res = Orchestrateur(llm=llm).analyser(args.question, UserContext(args.utilisateur, args.role, args.region))
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2, default=str))
        return
    for e in res["raisonnement"]:
        print(f"[{e['resultat']:>7}] {e['etape']} : {e['detail']}")
    for r in res["experts"]:
        print(f"\n## {r['titre']}" + (f" — {r['refus']}" if r["refus"] else ""))
        for f in r["faits"]:
            print(f"- {f['texte']}")
        for m in r["remarques"]:
            print(f"  ({m})")
    print(
        f"\n## Synthèse ({'modèle, chiffres vérifiés' if (res['synthese'] or {}).get('redigee_par') == 'modele' else 'règles'})"
    )
    print(res["answer"])
    print(f"\n{res['duree_s']} s")


if __name__ == "__main__":
    main()
