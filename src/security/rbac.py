"""
Module de Contrôle d'Accès Basé sur les Rôles (RBAC Backend) - ONMT Tourism Copilot
Garantit l'étanchéité des données au niveau SQL (côté serveur, indépendant du prompt LLM)
Conforme aux exigences d'étanchéité territoriale et de confidentialité financière du CPS ONMT.
"""

import re
import yaml
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, List, Dict, Set, Any
import sqlparse
from sqlparse.sql import IdentifierList, Identifier, Where, Comparison
from sqlparse.tokens import Keyword, DML

from src.audit.audit_logger import AuditLogger

BASE_DIR = Path(__file__).resolve().parent.parent.parent
CONFIG_PATH = BASE_DIR / "config" / "rbac_matrix.yaml"

# ==============================================================================
# EXCEPTIONS DE SÉCURITÉ
# ==============================================================================

class SecurityException(Exception):
    """Exception de base pour les violations de sécurité."""
    pass

class DangerousQueryException(SecurityException):
    """Tentative d'exécution d'une commande d'altération de données ou de schéma."""
    pass

class UnauthorizedTableException(SecurityException):
    """Tentative d'accès à une table interdite pour le profil utilisateur."""
    pass

class RegionViolationException(SecurityException):
    """Tentative d'accès hors du périmètre territorial autorisé."""
    pass

# ==============================================================================
# CONTEXTE UTILISATEUR
# ==============================================================================

@dataclass
class UserContext:
    user_id: str
    role: str # 'Direction', 'Analyste', 'Regional'
    region_id: Optional[str] = None # ex: 'REG09' pour le délégué régional d'Agadir/Souss-Massa

    def __post_init__(self):
        valid_roles = ["Direction", "Analyste", "Regional"]
        if self.role not in valid_roles:
            raise ValueError(f"Rôle invalide: '{self.role}'. Rôles autorisés: {valid_roles}")
        if self.role == "Regional" and not self.region_id:
            raise ValueError("Le rôle 'Regional' requiert obligatoirement un 'region_id' d'affectation.")

# ==============================================================================
# MOTEUR RBAC & INTERCEPTEUR SQL
# ==============================================================================

class RBACEngine:
    DANGEROUS_KEYWORDS = {
        "DROP", "DELETE", "UPDATE", "INSERT", "ALTER", "TRUNCATE", 
        "GRANT", "REVOKE", "CREATE", "REPLACE", "EXEC", "EXECUTE",
        "ATTACH", "DETACH", "COPY", "PRAGMA", "EXPORT", "IMPORT"
    }

    TABLES_WITH_REGION = {
        "fact_arrivals", "fact_hotel_perf", "fact_capacity", 
        "fact_domestic_vs_intl", "fact_air_connectivity", "fact_budget",
        "fact_events", "fact_campaigns"
    }

    ALL_KNOWN_TABLES = {
        "dim_region", "dim_market", "dim_date",
        "fact_arrivals", "fact_air_connectivity", "fact_partnerships",
        "fact_hotel_perf", "fact_capacity", "fact_domestic_vs_intl",
        "fact_budget", "fact_campaigns", "fact_events"
    }

    def __init__(self, matrix_path: Optional[Path] = None):
        self.matrix_path = matrix_path or CONFIG_PATH
        self.matrix = self._load_matrix()

    def _load_matrix(self) -> Dict[str, Any]:
        """Charge la matrice des rôles depuis le fichier YAML."""
        if not self.matrix_path.exists():
            raise FileNotFoundError(f"Fichier de configuration RBAC introuvable: {self.matrix_path}")
        with open(self.matrix_path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f)
            return data.get("roles", {})

    def extract_tables(self, sql: str) -> Set[str]:
        """Extrait l'ensemble des tables DuckDB référencées dans une requête SQL (allowlist & parsing)."""
        tables = set()

        # 1. Extraction regex des identifiants après FROM et JOIN
        from_join_matches = re.findall(r"(?:FROM|JOIN)\s+([a-zA-Z0-9_]+)", sql, re.IGNORECASE)
        for tbl in from_join_matches:
            # Exclure les sous-requêtes ou mots-clés
            if tbl.upper() not in ["SELECT", "UNNEST", "READ_CSV", "READ_PARQUET"]:
                tables.add(tbl.lower())

        # 2. Match complémentaire sur les tables connues du catalogue
        sql_lower = sql.lower()
        for tbl in self.ALL_KNOWN_TABLES:
            pattern = rf"\b{tbl}\b"
            if re.search(pattern, sql_lower):
                tables.add(tbl)

        return tables

    CITY_TO_REGION = {
        "tanger": "REG01", "tétouan": "REG01", "tetouan": "REG01", "al hoceïma": "REG01",
        "oujda": "REG02", "nador": "REG02", "saïdia": "REG02", "saidia": "REG02", "oriental": "REG02",
        "fès": "REG03", "fes": "REG03", "meknès": "REG03", "meknes": "REG03",
        "rabat": "REG04", "salé": "REG04", "sale": "REG04", "kénitra": "REG04", "kenitra": "REG04",
        "béni mellal": "REG05", "beni mellal": "REG05", "khénifra": "REG05",
        "casablanca": "REG06", "settat": "REG06", "el jadida": "REG06",
        "marrakech": "REG07", "safi": "REG07", "essaouira": "REG07",
        "ouarzazate": "REG08", "zagora": "REG08", "errachidia": "REG08", "drâa": "REG08", "tafilalet": "REG08",
        "agadir": "REG09", "souss": "REG09", "massa": "REG09", "taghazout": "REG09",
        "guelmim": "REG10", "oued noun": "REG10",
        "laâyoune": "REG11", "laayoune": "REG11", "sakia el hamra": "REG11",
        "dakhla": "REG12", "oued ed-dahab": "REG12"
    }

    def validate_and_sanitize(self, sql: str, user: UserContext, prompt_text: Optional[str] = None) -> str:
        """
        Valide rigoureusement la requête SQL et applique les règles de sécurité.
        Retourne la requête validée (ou réécrite avec isolation territoriale).
        """
        cleaned_sql = sql.strip().rstrip(";")
        if not cleaned_sql:
            raise SecurityException("Requête SQL vide reçue.")

        # 1. Vérification contre les injections DDL/DML destructrices
        parsed = sqlparse.parse(cleaned_sql)
        for statement in parsed:
            tokens = [t.value.upper() for t in statement.flatten() if not t.is_whitespace]
            for tok in tokens:
                if tok in self.DANGEROUS_KEYWORDS:
                    raise DangerousQueryException(
                        f"Commande destructrice interdite détectée : '{tok}'. Seules les requêtes SELECT analytiques en lecture seule sont permises."
                    )

        # 2. Vérification que la requête commence bien par SELECT ou WITH
        first_token = None
        for t in parsed[0].flatten():
            if not t.is_whitespace and t.value:
                first_token = t.value.upper()
                break
        if first_token not in ["SELECT", "WITH"]:
            raise DangerousQueryException(f"Opération non autorisée: la requête doit commencer par SELECT ou WITH (détecté: '{first_token}').")

        # 3. Contrôle d'accès aux tables autorisées par rôle
        role_config = self.matrix.get(user.role, {})
        allowed_tables = set(role_config.get("tables", {}).get("allowed", []))
        forbidden_tables = set(role_config.get("tables", {}).get("forbidden", []))

        queried_tables = self.extract_tables(cleaned_sql)

        for tbl in queried_tables:
            if tbl in forbidden_tables or (allowed_tables and tbl not in allowed_tables):
                raise UnauthorizedTableException(
                    f"Accès refusé : Le rôle '{user.role}' n'a pas l'autorisation de consulter la table '{tbl}' (Confidentialité / Règle de cloisonnement)."
                )

        # 4. Étanchéité territoriale pour le profil Régional
        if user.role == "Regional":
            # Vérifier si le prompt en langage naturel mentionne une autre région/ville
            if prompt_text:
                for city, reg_code in self.CITY_TO_REGION.items():
                    if reg_code.upper() != user.region_id.upper() and re.search(rf"\b{city}\b", prompt_text, re.IGNORECASE):
                        raise RegionViolationException(
                            f"Violation d'étanchéité territoriale : L'utilisateur régional ({user.region_id}) a tenté d'interroger la zone '{city.capitalize()}' ({reg_code})."
                        )

            # Vérifier si le SQL fait référence à une autre région (code ou nom)
            region_matches = re.findall(r"\bREG\d{2}\b", cleaned_sql, re.IGNORECASE)
            for m in region_matches:
                if m.upper() != user.region_id.upper():
                    raise RegionViolationException(
                        f"Violation d'étanchéité territoriale : L'utilisateur régional ({user.region_id}) a tenté d'accéder aux données de la région '{m.upper()}'."
                    )

            for city, reg_code in self.CITY_TO_REGION.items():
                if reg_code.upper() != user.region_id.upper() and re.search(rf"\b{city}\b", cleaned_sql, re.IGNORECASE):
                    raise RegionViolationException(
                        f"Violation d'étanchéité territoriale : Requête SQL portant sur la région '{city.capitalize()}' ({reg_code})."
                    )

            # Injection automatique de la restriction régionale sur les tables concernées
            regional_tables = queried_tables.intersection(self.TABLES_WITH_REGION)
            if regional_tables and user.region_id not in cleaned_sql:
                user_reg_quoted = f"'{user.region_id}'"
                if "region_id" in cleaned_sql:
                    cleaned_sql = f"SELECT * FROM ({cleaned_sql}) AS _scoped WHERE _scoped.region_id = {user_reg_quoted}"
                else:
                    if re.search(r"\bWHERE\b", cleaned_sql, re.IGNORECASE):
                        cleaned_sql = re.sub(r"\bWHERE\b", f"WHERE region_id = {user_reg_quoted} AND", cleaned_sql, count=1, flags=re.IGNORECASE)
                    else:
                        cleaned_sql += f" WHERE region_id = {user_reg_quoted}"

        return cleaned_sql + ";"

    def execute_query(self, con, sql: str, user: UserContext, 
                      prompt_text: Optional[str] = None, 
                      audit_logger: Optional[AuditLogger] = None) -> List[Any]:
        """
        Exécute la requête SQL de manière sécurisée et trace l'opération dans l'audit.
        En cas de rejet RBAC ou d'erreur, l'incident est consigné dans la chaîne de hash.
        """
        audit = audit_logger or AuditLogger()
        sanitized_sql = None

        try:
            # 1. Validation de sécurité
            sanitized_sql = self.validate_and_sanitize(sql, user, prompt_text=prompt_text)

            # 2. Exécution sur DuckDB
            result = con.execute(sanitized_sql).fetchall()

            # 3. Traçabilité du succès
            audit.log_event(
                user_id=user.user_id,
                role=user.role,
                region_id=user.region_id,
                action_type="SQL_QUERY",
                status="SUCCESS",
                prompt_text=prompt_text,
                sql_query=sanitized_sql,
                details={"rows_returned": len(result)}
            )
            return result

        except SecurityException as sec_err:
            # Enregistrement immuable de l'alerte de sécurité
            audit.log_event(
                user_id=user.user_id,
                role=user.role,
                region_id=user.region_id,
                action_type="BLOCKED_RBAC",
                status="BLOCKED",
                prompt_text=prompt_text,
                sql_query=sql,
                details={"violation": type(sec_err).__name__, "reason": str(sec_err)}
            )
            raise sec_err

        except Exception as e:
            # Enregistrement d'erreur technique
            audit.log_event(
                user_id=user.user_id,
                role=user.role,
                region_id=user.region_id,
                action_type="QUERY_ERROR",
                status="ERROR",
                prompt_text=prompt_text,
                sql_query=sanitized_sql or sql,
                details={"error": str(e)}
            )
            raise e
