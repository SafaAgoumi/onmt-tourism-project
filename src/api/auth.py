"""
Authentification de l'API par jeton (« Bearer token »).

Principe, pas à pas
-------------------
1. Chaque collègue reçoit un jeton secret, tiré au hasard (`secrets.token_urlsafe`).
   Il l'envoie à chaque appel dans l'en-tête  `Authorization: Bearer <jeton>`.
2. Le serveur ne garde PAS le jeton, seulement son empreinte SHA-256, dans
   `config/api_users.yaml` (fichier local, hors Git). Si ce fichier fuit, les jetons
   ne fuient pas : on ne peut pas retrouver un jeton depuis son empreinte.
3. Le profil (rôle, région) est lu dans ce fichier, jamais dans la requête : un délégué
   régional ne peut pas se déclarer « Direction ». Le RBAC (bacs à sable) s'applique
   ensuite exactement comme dans le reste du copilote.

Créer un jeton :
    python -m src.api.auth ajouter dg_01 Direction
    python -m src.api.auth ajouter reg_souss Regional --region REG09
Le jeton s'affiche UNE seule fois : à transmettre au collègue par un canal sûr.

Sur un hébergeur, le fichier local n'existe pas : la variable d'environnement API_USERS le
remplace. Elle contient les profils et les EMPREINTES, jamais les jetons :
    python -m src.api.auth exporter dg_01 reg_souss
"""

import argparse
import hashlib
import hmac
import json
import os
import secrets
from dataclasses import asdict, dataclass
from pathlib import Path

import yaml

from src.security.rbac import UserContext

BASE_DIR = Path(__file__).resolve().parent.parent.parent
DEFAULT_USERS_PATH = Path(os.getenv("API_USERS_PATH", BASE_DIR / "config" / "api_users.yaml"))


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ApiUser:
    user_id: str
    role: str
    region_id: str | None
    token_sha256: str

    def context(self) -> UserContext:
        return UserContext(self.user_id, self.role, self.region_id)


class TokenStore:
    """Associe une empreinte de jeton à un profil."""

    def __init__(self, users: list[ApiUser]):
        for u in users:
            u.context()  # rôle et région vérifiés dès le chargement
        self.users = users

    @classmethod
    def load(cls, path: Path | None = None) -> "TokenStore":
        en_ligne = os.getenv("API_USERS") if path is None else None
        path = Path(path or DEFAULT_USERS_PATH)
        if en_ligne:
            data = json.loads(en_ligne)
        elif path.exists():
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        else:
            return cls([])
        return cls(
            [
                ApiUser(u["user_id"], u["role"], u.get("region_id"), u["token_sha256"])
                for u in data.get("utilisateurs", [])
            ]
        )

    def authenticate(self, token: str) -> UserContext | None:
        digest = token_hash(token)
        found = None
        for u in self.users:
            # comparaison à temps constant, sur toutes les entrées (pas de sortie anticipée)
            if hmac.compare_digest(digest, u.token_sha256):
                found = u
        return found.context() if found else None


def add_user(user_id: str, role: str, region_id: str | None = None, path: Path | None = None) -> str:
    """Crée (ou remplace) le jeton d'un utilisateur et renvoie le jeton en clair."""
    path = Path(path or DEFAULT_USERS_PATH)
    UserContext(user_id, role, region_id)  # même validation que le RBAC
    data: dict = {"utilisateurs": []}
    if path.exists():
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {"utilisateurs": []}
    token = secrets.token_urlsafe(32)
    users = [u for u in data.get("utilisateurs", []) if u["user_id"] != user_id]
    users.append({"user_id": user_id, "role": role, "region_id": region_id, "token_sha256": token_hash(token)})
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump({"utilisateurs": users}, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return token


def main(argv=None):
    ap = argparse.ArgumentParser(description="Gestion des jetons de l'API du copilote")
    sub = ap.add_subparsers(dest="cmd", required=True)
    add = sub.add_parser("ajouter", help="créer ou renouveler le jeton d'un utilisateur")
    add.add_argument("user_id")
    add.add_argument("role", choices=["Direction", "Analyste", "Regional"])
    add.add_argument("--region", help="région d'affectation (obligatoire pour Regional), ex. REG09")
    sub.add_parser("lister", help="lister les utilisateurs (sans les jetons)")
    exp = sub.add_parser("exporter", help="valeur de API_USERS pour un hébergeur (empreintes seulement)")
    exp.add_argument("user_id", nargs="+")
    args = ap.parse_args(argv)

    if args.cmd == "ajouter":
        token = add_user(args.user_id, args.role, args.region)
        print(f"Jeton de {args.user_id} ({args.role}) — affiché une seule fois :\n{token}")
    elif args.cmd == "exporter":
        users = {u.user_id: asdict(u) for u in TokenStore.load().users}
        absents = [n for n in args.user_id if n not in users]
        if absents:
            ap.error(f"utilisateur inconnu : {', '.join(absents)}")
        print(json.dumps({"utilisateurs": [users[n] for n in args.user_id]}))
    else:
        for u in TokenStore.load().users:
            print(f"{u.user_id:<15} {u.role:<10} {u.region_id or ''}")


if __name__ == "__main__":
    main()
