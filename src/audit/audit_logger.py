"""
Journal d'Audit Immuable Cryptographique - ONMT Tourism Copilot
Conforme aux exigences d'audit et de conformité (Cour des Comptes / IGF)
Implémente un registre SQLite append-only avec chaînage de hachage SHA-256.
"""

import sqlite3
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional, Dict, Any, List, Tuple

BASE_DIR = Path(__file__).resolve().parent.parent.parent
DEFAULT_AUDIT_DB = BASE_DIR / "data" / "audit.db"
GENESIS_HASH = "0" * 64

class AuditLogger:
    def __init__(self, db_path: Optional[Path] = None):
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
            conn.commit()

    def _compute_hash(self, entry_id: int, timestamp: str, user_id: str, role: str, 
                      region_id: Optional[str], action_type: str, prompt_text: Optional[str], 
                      sql_query: Optional[str], status: str, prev_hash: str) -> str:
        """Calcule le hachage SHA-256 scellant l'entrée et chaîné à l'entrée précédente."""
        payload = f"{entry_id}|{timestamp}|{user_id}|{role}|{region_id or ''}|{action_type}|{prompt_text or ''}|{sql_query or ''}|{status}|{prev_hash}"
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

    def log_event(self, user_id: str, role: str, action_type: str, status: str,
                  region_id: Optional[str] = None, prompt_text: Optional[str] = None,
                  sql_query: Optional[str] = None, details: Optional[Dict[str, Any]] = None) -> int:
        """Enregistre un événement de manière immuable avec chaînage cryptographique."""
        timestamp = datetime.now(timezone.utc).isoformat()
        details_str = json.dumps(details, ensure_ascii=False) if details else ""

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
                next_id, timestamp, user_id, role, region_id,
                action_type, prompt_text, sql_query, status, prev_hash
            )

            cursor.execute("""
                INSERT INTO audit_log (
                    id, timestamp, user_id, role, region_id, action_type,
                    prompt_text, sql_query, status, details, prev_hash, curr_hash
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """, (
                next_id, timestamp, user_id, role, region_id, action_type,
                prompt_text, sql_query, status, details_str, prev_hash, curr_hash
            ))
            conn.commit()
            return next_id

    def verify_integrity(self) -> Dict[str, Any]:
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
                        "error": f"Rupture de chaîne à l'entrée #{entry_id} : prev_hash attendu '{expected_prev_hash[:16]}...', trouvé '{row['prev_hash'][:16]}...'."
                    }

                # 2. Recalcul et vérification du hash courant
                recomputed_hash = self._compute_hash(
                    entry_id, row["timestamp"], row["user_id"], row["role"],
                    row["region_id"], row["action_type"], row["prompt_text"],
                    row["sql_query"], row["status"], row["prev_hash"]
                )

                if recomputed_hash != row["curr_hash"]:
                    return {
                        "valid": False,
                        "tampered_at_id": entry_id,
                        "error": f"Falsification de données détectée à l'entrée #{entry_id} : contenu altéré."
                    }

                expected_prev_hash = row["curr_hash"]

            return {
                "valid": True,
                "count": len(rows),
                "latest_hash": expected_prev_hash,
                "message": f"Intégrité vérifiée avec succès sur {len(rows)} entrées chaînées."
            }

    def get_recent_logs(self, limit: int = 50) -> List[Dict[str, Any]]:
        """Récupère les dernières entrées d'audit."""
        with self._get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT ?;", (limit,))
            return [dict(row) for row in cursor.fetchall()]
