"""
Journal d'Audit Immuable Cryptographique - ONMT Tourism Copilot
Conforme aux exigences d'audit et de conformité (Cour des Comptes / IGF)
Implémente un registre SQLite append-only avec chaînage de hachage SHA-256.
"""

import hashlib
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent.parent.parent
DEFAULT_AUDIT_DB = BASE_DIR / "data" / "audit.db"
GENESIS_HASH = "0" * 64

# Un échange complet (question + réponse livrée) : ce que l'historique de l'interface relit.
# Les autres événements (exécutions SQL, refus internes…) restent dans le journal sans y figurer.
ECHANGES = ("ECHANGE_QUESTION", "ECHANGE_ANALYSE")


class AuditLogger:
    def __init__(self, db_path: Path | None = None):
        self.db_path = db_path or DEFAULT_AUDIT_DB
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _get_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self):
        """Initialise la table d'audit et les déclencheurs d'immuabilité."""
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS audit_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    region_id TEXT,
                    action_type TEXT NOT NULL,
                    prompt_text TEXT,
                    sql_query TEXT,
                    status TEXT NOT NULL,
                    details TEXT,
                    prev_hash TEXT NOT NULL,
                    curr_hash TEXT NOT NULL
                );
            """)

            # Verrouillage moteur SQLite : Interdiction totale de UPDATE et DELETE
            cursor.execute("""
                CREATE TRIGGER IF NOT EXISTS audit_prevent_update
                BEFORE UPDATE ON audit_log
                BEGIN
                    SELECT RAISE(ABORT, 'Modification interdite : le journal d audit ONMT est strictement append-only.');
                END;
            """)

            cursor.execute("""
                CREATE TRIGGER IF NOT EXISTS audit_prevent_delete
                BEFORE DELETE ON audit_log
                BEGIN
                    SELECT RAISE(ABORT, 'Suppression interdite : le journal d audit ONMT est strictement append-only.');
                END;
            """)

            # Colonne « reponse » ajoutée pour l'historique (réponse livrée, en JSON, scellée
            # par le hachage). Ajout de colonne seulement : les entrées existantes ne changent pas.
            colonnes = {r["name"] for r in cursor.execute("PRAGMA table_info(audit_log);")}
            if "reponse" not in colonnes:
                cursor.execute("ALTER TABLE audit_log ADD COLUMN reponse TEXT;")
            cursor.execute("CREATE INDEX IF NOT EXISTS audit_par_utilisateur ON audit_log (user_id, action_type, id);")
            conn.commit()

    def _compute_hash(
        self,
        entry_id: int,
        timestamp: str,
        user_id: str,
        role: str,
        region_id: str | None,
        action_type: str,
        prompt_text: str | None,
        sql_query: str | None,
        status: str,
        prev_hash: str,
        reponse: str | None = None,
    ) -> str:
        """Calcule le hachage SHA-256 scellant l'entrée et chaîné à l'entrée précédente.

        La réponse livrée n'entre dans le calcul que si elle existe : les entrées écrites
        avant l'historique (sans réponse) gardent exactement le même hachage."""
        payload = f"{entry_id}|{timestamp}|{user_id}|{role}|{region_id or ''}|{action_type}|{prompt_text or ''}|{sql_query or ''}|{status}|{prev_hash}"
        if reponse is not None:
            payload += f"|{reponse}"
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def get_latest_hash(self) -> str:
        """Récupère le hachage de la dernière entrée pour chaînage."""
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT curr_hash FROM audit_log ORDER BY id DESC LIMIT 1;")
            row = cursor.fetchone()
            if row:
                return row["curr_hash"]
            return GENESIS_HASH

    def log_event(
        self,
        user_id: str,
        role: str,
        action_type: str,
        status: str,
        region_id: str | None = None,
        prompt_text: str | None = None,
        sql_query: str | None = None,
        details: dict[str, Any] | None = None,
        reponse: dict[str, Any] | None = None,
    ) -> int:
        """Enregistre un événement de manière immuable avec chaînage cryptographique.

        `reponse` : la réponse livrée à l'utilisateur (échanges seulement), gardée en JSON
        et scellée par le hachage, pour pouvoir la relire telle quelle plus tard."""
        timestamp = datetime.now(UTC).isoformat()
        details_str = json.dumps(details, ensure_ascii=False) if details else ""
        reponse_str = (
            json.dumps(reponse, ensure_ascii=False, sort_keys=True, default=str) if reponse is not None else None
        )

        with self._get_connection() as conn:
            cursor = conn.cursor()
            # Verrou d'écriture dès la lecture du dernier maillon : deux requêtes simultanées
            # (API) ne peuvent pas lire le même dernier hash et prendre le même identifiant.
            cursor.execute("BEGIN IMMEDIATE;")

            # Récupération atomique du dernier hash et du prochain ID
            cursor.execute("SELECT id, curr_hash FROM audit_log ORDER BY id DESC LIMIT 1;")
            last_entry = cursor.fetchone()

            if last_entry:
                next_id = last_entry["id"] + 1
                prev_hash = last_entry["curr_hash"]
            else:
                next_id = 1
                prev_hash = GENESIS_HASH

            curr_hash = self._compute_hash(
                next_id,
                timestamp,
                user_id,
                role,
                region_id,
                action_type,
                prompt_text,
                sql_query,
                status,
                prev_hash,
                reponse_str,
            )

            cursor.execute(
                """
                INSERT INTO audit_log (
                    id, timestamp, user_id, role, region_id, action_type,
                    prompt_text, sql_query, status, details, prev_hash, curr_hash, reponse
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
                (
                    next_id,
                    timestamp,
                    user_id,
                    role,
                    region_id,
                    action_type,
                    prompt_text,
                    sql_query,
                    status,
                    details_str,
                    prev_hash,
                    curr_hash,
                    reponse_str,
                ),
            )
            conn.commit()
            return next_id

    def verify_integrity(self) -> dict[str, Any]:
        """
        Vérifie la chaîne cryptographique complète de la base d'audit.
        Retourne True si aucun hachage n'a été corrompu ou altéré.
        """
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM audit_log ORDER BY id ASC;")
            rows = cursor.fetchall()

            if not rows:
                return {"valid": True, "count": 0, "message": "Journal d audit vide."}

            expected_prev_hash = GENESIS_HASH

            for idx, row in enumerate(rows):
                entry_id = row["id"]

                # 1. Vérification du lien avec le bloc précédent
                if row["prev_hash"] != expected_prev_hash:
                    return {
                        "valid": False,
                        "tampered_at_id": entry_id,
                        "error": f"Rupture de chaîne à l'entrée #{entry_id} : prev_hash attendu '{expected_prev_hash[:16]}...', trouvé '{row['prev_hash'][:16]}...'.",
                    }

                # 2. Recalcul et vérification du hash courant
                recomputed_hash = self._compute_hash(
                    entry_id,
                    row["timestamp"],
                    row["user_id"],
                    row["role"],
                    row["region_id"],
                    row["action_type"],
                    row["prompt_text"],
                    row["sql_query"],
                    row["status"],
                    row["prev_hash"],
                    row["reponse"],
                )

                if recomputed_hash != row["curr_hash"]:
                    return {
                        "valid": False,
                        "tampered_at_id": entry_id,
                        "error": f"Falsification de données détectée à l'entrée #{entry_id} : contenu altéré.",
                    }

                expected_prev_hash = row["curr_hash"]

            return {
                "valid": True,
                "count": len(rows),
                "latest_hash": expected_prev_hash,
                "message": f"Intégrité vérifiée avec succès sur {len(rows)} entrées chaînées.",
            }

    def get_recent_logs(self, limit: int = 50) -> list[dict[str, Any]]:
        """Récupère les dernières entrées d'audit."""
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT ?;", (limit,))
            return [dict(row) for row in cursor.fetchall()]

    # -- historique des échanges d'un utilisateur ------------------------------------
    def historique(self, user_id: str, limite: int = 50, avant: int | None = None) -> list[dict[str, Any]]:
        """Échanges de cet utilisateur, du plus récent au plus ancien (lecture seule).
        `avant` : identifiant à partir duquel continuer (page suivante)."""
        sql = (
            "SELECT id, timestamp, action_type, prompt_text, status, reponse, curr_hash "
            "FROM audit_log WHERE user_id = ? AND action_type IN (?, ?)"
        )
        params: list[Any] = [user_id, *ECHANGES]
        if avant is not None:
            sql += " AND id < ?"
            params.append(avant)
        sql += " ORDER BY id DESC LIMIT ?;"
        params.append(limite)
        with self._get_connection() as conn:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def echange(self, user_id: str, entry_id: int) -> dict[str, Any] | None:
        """Un échange de cet utilisateur, ou None (inexistant ou appartenant à un autre)."""
        with self._get_connection() as conn:
            row = conn.execute(
                "SELECT id, timestamp, action_type, prompt_text, status, reponse, curr_hash "
                "FROM audit_log WHERE id = ? AND user_id = ? AND action_type IN (?, ?);",
                (entry_id, user_id, *ECHANGES),
            ).fetchone()
        return dict(row) if row else None
