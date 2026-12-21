"""
Contrôle d'accès par rôle (RBAC) : isolation PAR CONSTRUCTION.

Ancienne approche (abandonnée) : réécrire le SQL de l'utilisateur avec des
expressions régulières pour y ajouter « WHERE region_id = 'REG09' ». Elle fuyait :
un OR, un commentaire « -- REG09 » ou un UNION suffisaient à lire tout le pays.

Nouvelle approche : on ne touche plus au SQL, on change les DONNÉES accessibles.
Chaque profil (rôle + région) reçoit une petite base DuckDB, le « bac à sable »,
construite depuis l'entrepôt et qui contient PHYSIQUEMENT :
  - uniquement les tables autorisées pour son rôle (config/rbac_matrix.yaml) ;
  - pour un délégué régional, uniquement les lignes de sa région.
Cette base est ouverte en lecture seule, accès aux fichiers coupé et réglages
verrouillés. Quel que soit le SQL (écrit par le LLM ou par un attaquant), il ne
peut lire que ce que contient le bac à sable.

Les vérifications « statiques » (une seule instruction SELECT, tables citées,
régions citées) restent, mais leur rôle est d'EXPLIQUER le refus clairement et de
le tracer dans l'audit. La sécurité, elle, ne dépend pas d'elles : si elles
ratent un cas, le bac à sable ne contient de toute façon pas la donnée.
"""

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import duckdb
import sqlparse
import yaml

from src.audit.audit_logger import AuditLogger

BASE_DIR = Path(__file__).resolve().parent.parent.parent
CONFIG_PATH = BASE_DIR / "config" / "rbac_matrix.yaml"
DEFAULT_DB_PATH = BASE_DIR / "data" / "warehouse.duckdb"
DEFAULT_SANDBOX_DIR = BASE_DIR / "data" / "sandbox"

# Réglages DuckDB du bac à sable : pas de fichiers, pas d'extensions, réglages figés.
SANDBOX_CONFIG = {
    "enable_external_access": False,
    "autoload_known_extensions": False,
    "autoinstall_known_extensions": False,
    "lock_configuration": True,
}


# ==============================================================================
# EXCEPTIONS DE SÉCURITÉ
# ==============================================================================


class SecurityException(Exception):
    """Exception de base pour les violations de sécurité."""


class DangerousQueryException(SecurityException):
    """Instruction autre qu'une lecture SELECT, ou accès à des ressources externes."""


class UnauthorizedTableException(SecurityException):
    """Table inexistante ou non autorisée pour le profil. Le message montré à l'utilisateur
    est le même dans les deux cas, pour ne pas révéler l'existence d'une table à qui n'y a
    pas droit ; le détail (`detail`) n'est écrit que dans le journal d'audit."""

    USER_MESSAGE = (
        "Accès refusé : la requête cite une table ou une fonction inexistante " "ou non accessible à votre profil."
    )

    def __init__(self, detail: str = ""):
        super().__init__(self.USER_MESSAGE)
        self.detail = detail or self.USER_MESSAGE


class RegionViolationException(SecurityException):
    """Tentative d'accès hors du périmètre territorial autorisé."""


class QueryResult(list):
    """Lignes du résultat (une liste, comme avant) + noms des colonnes (`columns`),
    pour que l'interface puisse afficher un tableau lisible."""

    def __init__(self, rows=(), columns=None):
        super().__init__(rows)
        self.columns: list[str] = list(columns or [])


# ==============================================================================
# CONTEXTE UTILISATEUR
# ==============================================================================


@dataclass
class UserContext:
    user_id: str
    role: str  # 'Direction', 'Analyste', 'Regional'
    region_id: str | None = None  # ex. 'REG09' pour le délégué de Souss-Massa

    def __post_init__(self):
        valid_roles = ["Direction", "Analyste", "Regional"]
        if self.role not in valid_roles:
            raise ValueError(f"Rôle invalide: '{self.role}'. Rôles autorisés: {valid_roles}")
        if self.role == "Regional" and not self.region_id:
            raise ValueError("Le rôle 'Regional' requiert obligatoirement un 'region_id' d'affectation.")
        if self.region_id and not re.fullmatch(r"REG\d{2}", self.region_id):
            raise ValueError(f"region_id invalide : '{self.region_id}' (format attendu REGxx).")


# ==============================================================================
# MOTEUR RBAC
# ==============================================================================


class RBACEngine:
    def __init__(self, matrix_path: Path | None = None, db_path: Path | None = None, sandbox_dir: Path | None = None):
        self.matrix_path = matrix_path or CONFIG_PATH
        self.db_path = Path(db_path or DEFAULT_DB_PATH)
        self.sandbox_dir = Path(sandbox_dir or DEFAULT_SANDBOX_DIR)
        self.matrix = self._load_matrix()
        self._tables_columns = self._read_warehouse_schema()

    # -- configuration -----------------------------------------------------------
    def _load_matrix(self) -> dict[str, Any]:
        if not self.matrix_path.exists():
            raise FileNotFoundError(f"Fichier de configuration RBAC introuvable: {self.matrix_path}")
        with open(self.matrix_path, "r", encoding="utf-8") as f:
            return (yaml.safe_load(f) or {}).get("roles", {})

    def _read_warehouse_schema(self) -> dict[str, set[str]]:
        con = duckdb.connect(str(self.db_path), read_only=True)
        try:
            schema: dict[str, set[str]] = {}
            for table, column in con.execute(
                "SELECT table_name, column_name FROM information_schema.columns " "WHERE table_schema = 'main'"
            ).fetchall():
                schema.setdefault(table, set()).add(column)
            return schema
        finally:
            con.close()

    def allowed_tables(self, user: UserContext) -> set[str]:
        tables = self.matrix.get(user.role, {}).get("tables", {})
        allowed = set(tables.get("allowed", [])) - set(tables.get("forbidden", []))
        return allowed & set(self._tables_columns)

    def _row_filter_column(self, user: UserContext) -> str | None:
        rf = self.matrix.get(user.role, {}).get("row_filtering", {})
        return rf.get("column") if rf.get("enabled") else None

    # -- bac à sable -------------------------------------------------------------
    def sandbox_path(self, user: UserContext) -> Path:
        scope = user.region_id if self._row_filter_column(user) else "ALL"
        return self.sandbox_dir / f"{user.role}_{scope}.duckdb"

    def _build_sandbox(self, user: UserContext, target: Path) -> None:
        """Copie dans `target` les seules tables et lignes que le profil a le droit de voir."""
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(f".tmp{os.getpid()}")
        if tmp.exists():
            tmp.unlink()
        filter_col = self._row_filter_column(user)
        con = duckdb.connect(str(tmp))
        try:
            con.execute(f"ATTACH '{self.db_path.as_posix()}' AS wh (READ_ONLY)")
            for table in sorted(self.allowed_tables(user)):
                if filter_col and filter_col in self._tables_columns[table]:
                    con.execute(
                        f'CREATE TABLE "{table}" AS SELECT * FROM wh.main."{table}" ' f'WHERE "{filter_col}" = ?',
                        [user.region_id],
                    )
                else:
                    con.execute(f'CREATE TABLE "{table}" AS SELECT * FROM wh.main."{table}"')
            con.execute("DETACH wh")
            con.execute("CHECKPOINT")
        finally:
            con.close()
        os.replace(tmp, target)  # remplacement atomique : jamais de bac à sable à moitié construit

    def sandbox_connection(self, user: UserContext) -> duckdb.DuckDBPyConnection:
        """Connexion en lecture seule au bac à sable du profil (reconstruit si l'entrepôt a changé)."""
        path = self.sandbox_path(user)
        if not path.exists() or path.stat().st_mtime < self.db_path.stat().st_mtime:
            self._build_sandbox(user, path)
        return duckdb.connect(str(path), read_only=True, config=SANDBOX_CONFIG)

    # -- vérifications explicatives -------------------------------------------
    @staticmethod
    def check_statement(sql: str) -> str:
        """Une seule instruction, et c'est une lecture (SELECT / WITH ... SELECT)."""
        statements = [s for s in sqlparse.parse(sql) if s.value.strip(" ;\n\t\r")]
        if not statements:
            raise DangerousQueryException("Requête SQL vide reçue.")
        if len(statements) > 1:
            raise DangerousQueryException(
                "Une seule instruction SQL est autorisée par requête (instructions multiples détectées)."
            )
        stmt = statements[0]
        text = stmt.value.strip().rstrip(";").strip()
        is_select = stmt.get_type() == "SELECT" or (
            stmt.get_type() == "UNKNOWN" and text.startswith("(") and re.match(r"\(\s*select\b", text, re.IGNORECASE)
        )
        if not is_select:
            first = text.split()[0].upper() if text else "?"
            raise DangerousQueryException(
                f"Opération non autorisée : seules les lectures SELECT sont permises (détecté : '{first}')."
            )
        return text

    def _referenced_known_tables(self, sql: str) -> set[str]:
        lowered = sql.lower()
        return {t for t in self._tables_columns if re.search(rf"\b{t}\b", lowered)}

    def explain_violation(self, sql: str, user: UserContext, prompt_text: str | None = None) -> None:
        """Lève une exception explicite pour les violations visibles (meilleur message, meilleure trace).
        NB : ce n'est pas la barrière de sécurité, c'est le bac à sable."""
        allowed = self.allowed_tables(user)
        for table in sorted(self._referenced_known_tables(sql) - allowed):
            raise UnauthorizedTableException(f"table '{table}' non autorisée pour le profil '{user.role}'")
        if user.role == "Regional":
            for code in re.findall(r"\bREG\d{2}\b", sql, re.IGNORECASE):
                if code.upper() != user.region_id:
                    raise RegionViolationException(
                        f"Violation d'étanchéité territoriale : le profil régional ({user.region_id}) "
                        f"a tenté d'accéder aux données de la région '{code.upper()}'."
                    )
            if prompt_text:
                from src.semantic.catalog import contains_phrase, get_catalog, normalize

                q = normalize(prompt_text)
                for place, region in get_catalog(str(self.db_path)).moroccan_places.items():
                    if region and region != user.region_id and len(place) >= 4 and contains_phrase(q, place):
                        raise RegionViolationException(
                            f"Violation d'étanchéité territoriale : le profil régional ({user.region_id}) "
                            f"a demandé des données sur « {place.title()} » ({region})."
                        )

    def validate(self, sql: str, user: UserContext, prompt_text: str | None = None) -> str:
        """Vérifications explicatives sans exécution (utile aux tests et à l'évaluation)."""
        text = self.check_statement(sql)
        self.explain_violation(text, user, prompt_text)
        return text

    # -- exécution -------------------------------------------------------------
    def execute_query(
        self, sql: str, user: UserContext, prompt_text: str | None = None, audit_logger: AuditLogger | None = None
    ) -> list[Any]:
        """Exécute `sql` dans le bac à sable du profil et trace l'opération dans l'audit."""
        audit = audit_logger or AuditLogger()
        try:
            text = self.validate(sql, user, prompt_text)
            con = self.sandbox_connection(user)
            try:
                cur = con.execute(text)
                result = QueryResult(cur.fetchall())
                result.columns = [d[0] for d in (cur.description or [])]
            except duckdb.PermissionException as e:
                raise DangerousQueryException(
                    f"Accès à une ressource externe (fichier, extension, base) interdit : {e}"
                ) from e
            except duckdb.CatalogException as e:
                raise UnauthorizedTableException(f"catalogue DuckDB : {e}") from e
            except duckdb.InvalidInputException as e:
                if "read-only" in str(e).lower() or "lock" in str(e).lower():
                    raise DangerousQueryException(f"Modification interdite : {e}") from e
                raise
            finally:
                con.close()
            audit.log_event(
                user_id=user.user_id,
                role=user.role,
                region_id=user.region_id,
                action_type="SQL_QUERY",
                status="SUCCESS",
                prompt_text=prompt_text,
                sql_query=text,
                details={"rows_returned": len(result), "sandbox": self.sandbox_path(user).name},
            )
            return result
        except SecurityException as sec_err:
            audit.log_event(
                user_id=user.user_id,
                role=user.role,
                region_id=user.region_id,
                action_type="BLOCKED_RBAC",
                status="BLOCKED",
                prompt_text=prompt_text,
                sql_query=sql,
                details={"violation": type(sec_err).__name__, "reason": getattr(sec_err, "detail", str(sec_err))},
            )
            raise
        except Exception as e:
            audit.log_event(
                user_id=user.user_id,
                role=user.role,
                region_id=user.region_id,
                action_type="QUERY_ERROR",
                status="ERROR",
                prompt_text=prompt_text,
                sql_query=sql,
                details={"error": str(e)},
            )
            raise
