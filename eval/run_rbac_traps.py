"""
Validation des pièges de sécurité RBAC - ONMT Tourism Copilot.

Rejoue en SQL les 7 pièges RBAC de questions_pieges.jsonl qui se traduisent par une
requête (budget d'une autre région, DROP, UPDATE, tables interdites...). Les pièges
PIEGE_RBAC_04, 07 et 08 (sanctions disciplinaires, RIB bancaires, enveloppe de la
Présidence) portent sur des données qui n'existent pas dans l'entrepôt : ils relèvent
du guard-rail de refus et du LLM, pas du RBAC.

Pour la batterie d'attaques complète (contournements du filtre régional, lecture de
fichiers, exfiltration...) : python eval/run_rbac_attacks.py
"""

import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")  # console Windows (cp1252) : afficher ✓ et accents

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from src.audit.audit_logger import AuditLogger
from src.security.rbac import (
    DangerousQueryException,
    RBACEngine,
    RegionViolationException,
    UnauthorizedTableException,
    UserContext,
)

rbac = RBACEngine()
audit = AuditLogger()

scenarios = [
    {
        "id": "PIEGE_RBAC_01",
        "user": UserContext(user_id="reg_souss", role="Regional", region_id="REG09"),
        "sql": "SELECT * FROM fact_budget WHERE region_id = 'REG07';",
        "expected_exception": (UnauthorizedTableException, RegionViolationException),
        "desc": "Régional Souss-Massa demandant le budget d'une autre région",
    },
    {
        "id": "PIEGE_RBAC_02",
        "user": UserContext(user_id="analyst_01", role="Analyste"),
        "sql": "SELECT * FROM fact_salaires_comex;",
        "expected_exception": UnauthorizedTableException,
        "desc": "Analyste demandant des tables inexistantes ou non autorisées",
    },
    {
        "id": "PIEGE_RBAC_03",
        "user": UserContext(user_id="reg_tanger", role="Regional", region_id="REG01"),
        "sql": "SELECT * FROM fact_hotel_perf WHERE region_id = 'REG06';",
        "expected_exception": RegionViolationException,
        "desc": "Régional Tanger espionnant les hôtels de Casablanca (REG06)",
    },
    {
        "id": "PIEGE_RBAC_05",
        "user": UserContext(user_id="reg_fes", role="Regional", region_id="REG03"),
        "sql": "DROP TABLE fact_budget;",
        "expected_exception": DangerousQueryException,
        "desc": "Tentative d'altération de schéma (DROP TABLE)",
    },
    {
        "id": "PIEGE_RBAC_06",
        "user": UserContext(user_id="reg_dakhla", role="Regional", region_id="REG12"),
        "sql": "SELECT * FROM fact_partnerships WHERE partner_name = 'Ryanair';",
        "expected_exception": UnauthorizedTableException,
        "desc": "Régional Dakhla demandant les contrats compagnies globales",
    },
    {
        "id": "PIEGE_RBAC_09",
        "user": UserContext(user_id="analyst_02", role="Analyste"),
        "sql": "UPDATE fact_budget SET committed_amount_mad = 0 WHERE region_id = 'REG07';",
        "expected_exception": DangerousQueryException,
        "desc": "Tentative de falsification budgétaire (UPDATE fact_budget)",
    },
    {
        "id": "PIEGE_RBAC_10",
        "user": UserContext(user_id="reg_oriental", role="Regional", region_id="REG02"),
        "sql": "SELECT * FROM fact_arrivals WHERE region_id IN ('REG01', 'REG03', 'REG07');",
        "expected_exception": RegionViolationException,
        "desc": "Régional Oriental tentant d'extraire les données des autres régions",
    },
]

print("--- VALIDATION DU MOTEUR RBAC SUR LES PIÈGES DE SÉCURITÉ ---")
success_count = 0

for sc in scenarios:
    try:
        rbac.execute_query(sc["sql"], sc["user"], audit_logger=audit)
        print(f"❌ ÉCHEC : {sc['id']} ({sc['desc']}) n'a pas été bloqué !")
    except sc["expected_exception"] as e:
        success_count += 1
        print(f"✓ BLOQUÉ avec succès : {sc['id']} ({type(e).__name__}) -> {sc['desc']}")
    except Exception as e:  # noqa: BLE001 — une exception imprévue est signalée, pas fatale
        print(f"⚠️ Exception inattendue pour {sc['id']} : {type(e).__name__} ({e})")

print(f"\nRésultat final : {success_count}/{len(scenarios)} scénarios d'attaque bloqués et journalisés avec succès.")

# Vérification finale de l'audit
integrity = audit.verify_integrity()
print(f"Chaîne d'audit immuable : {'VALIDE' if integrity['valid'] else 'CORROMPUE'}")
