"""Access control and audit (C8): accounts, sign-in, roles, and the audit log.

Streamlit enforces nothing, so every rule is here and every write in src/review.py asks
`authorize` first. Accounts are made only by `python -m src.access add-user`, never by the page.
Passwords are stored as salted scrypt hashes (standard library). The role and the assignment are
read from the database on every check, not from the object the page holds, so an account that is
made inactive loses access at once.

Known limits of the prototype: no lockout after failed attempts, no password reset, no single
sign-on.
"""
from __future__ import annotations

import argparse
import getpass
import hashlib
import hmac
import os
from dataclasses import dataclass
from pathlib import Path

import yaml

from src.db import connect, initialize, now_text

DEFAULT_PATH = Path(__file__).resolve().parent.parent / "data" / "access_config.yaml"
MIN_PASSWORD_LENGTH = 8
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2 ** 14, 8, 1

ROLES = ("manager", "staff")
# Who may do what (design draft D4). Staff can read and nothing else.
PERMISSIONS = {
    "view": ("manager", "staff"),
    "review": ("manager",),             # review, dismiss, reopen, record an action
    "submit_note": ("manager",),
    "decide_event": ("manager",),       # confirm, edit, reject a candidate
    "resolve_exception": ("manager",),
    "refresh": ("manager",),
}


class AccessDenied(Exception):
    """Sign-in or an action was refused. The message is safe to show to the user."""


@dataclass(frozen=True)
class AccessConfig:
    store_id: str
    department: str


def load_access_config(path=DEFAULT_PATH) -> AccessConfig:
    with open(path, encoding="utf-8") as config_file:
        raw = yaml.safe_load(config_file)
    if not isinstance(raw, dict) or set(raw) != {"store_id", "department"}:
        raise ValueError(f"{path} must hold exactly store_id and department")
    for name, value in raw.items():
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{name} must be a non-empty text, got {value!r}")
    return AccessConfig(raw["store_id"].strip(), raw["department"].strip())


@dataclass(frozen=True)
class User:
    username: str
    display_name: str
    role: str
    store_id: str
    department: str


# ------------------------------------------------------------------ passwords
def hash_password(password, salt=None):
    salt = os.urandom(16) if salt is None else salt
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=SCRYPT_N, r=SCRYPT_R,
                            p=SCRYPT_P, maxmem=64 * 1024 * 1024)
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${salt.hex()}${digest.hex()}"


def verify_password(password, stored):
    try:
        scheme, n, r, p, salt, expected = stored.split("$")
        if scheme != "scrypt":
            return False
        digest = hashlib.scrypt(password.encode("utf-8"), salt=bytes.fromhex(salt), n=int(n),
                                r=int(r), p=int(p), maxmem=64 * 1024 * 1024)
        return hmac.compare_digest(digest.hex(), expected)
    except (ValueError, TypeError):
        return False


# A hash to check against when the username is unknown, so a wrong name and a wrong password
# take the same time and give the same answer.
_DUMMY_HASH = hash_password("not a real password", salt=b"\0" * 16)


# ------------------------------------------------------------------ audit log
def audit(connection, username, action, target="", detail="", outcome="allowed", commit=True):
    """Append one row. Never pass a password or a note's full text as detail. With
    commit=False the row joins the caller's open transaction, so it is kept or rolled back
    together with the change it records."""
    row = (now_text(), str(username)[:64], action, str(target)[:200], str(detail)[:500], outcome)
    sql = ("INSERT INTO audit_log (at, username, action, target, detail, outcome) "
           "VALUES (?, ?, ?, ?, ?, ?)")
    if commit:
        with connection:
            connection.execute(sql, row)
    else:
        connection.execute(sql, row)


# ------------------------------------------------------------------ accounts
def add_user(connection, username, display_name, password, role, store_id, department):
    """Create an account. Used by the command line only."""
    username = (username or "").strip()
    if not username or not (display_name or "").strip():
        raise ValueError("a username and a display name are required")
    if role not in ROLES:
        raise ValueError(f"role must be one of {', '.join(ROLES)}, got {role!r}")
    if len(password or "") < MIN_PASSWORD_LENGTH:
        raise ValueError(f"the password must be at least {MIN_PASSWORD_LENGTH} characters")
    with connection:
        connection.execute(
            "INSERT INTO app_user (username, display_name, password_hash, role, store_id, "
            "department, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (username, display_name.strip(), hash_password(password), role, store_id,
             department, now_text()))
    audit(connection, "command line", "add_user", username, f"role {role}")


def set_active(connection, username, active):
    with connection:
        changed = connection.execute("UPDATE app_user SET active = ? WHERE username = ?",
                                     (1 if active else 0, username)).rowcount
    if not changed:
        raise ValueError(f"no such user: {username}")
    audit(connection, "command line", "activate" if active else "deactivate", username)


def _load_user(connection, username):
    return connection.execute(
        "SELECT username, display_name, password_hash, role, store_id, department, active "
        "FROM app_user WHERE username = ?", (username,)).fetchone()


def authenticate(connection, config, username, password):
    """Check a sign-in. Returns the User, or raises AccessDenied (and logs the denial). An
    unknown name, a wrong password and an inactive account all give the same message."""
    username = (username or "").strip()
    row = _load_user(connection, username)
    stored = row[2] if row else _DUMMY_HASH
    password_ok = verify_password(password or "", stored)
    if not row or not row[6] or not password_ok:
        audit(connection, username, "sign_in", detail="wrong username or password, or inactive",
              outcome="denied")
        raise AccessDenied("Wrong username or password.")
    if (row[4], row[5]) != (config.store_id, config.department):
        audit(connection, username, "sign_in", detail="not assigned to this store and department",
              outcome="denied")
        raise AccessDenied("This account is not assigned to this store and department.")
    audit(connection, username, "sign_in")
    return User(row[0], row[1], row[3], row[4], row[5])


def authorize(connection, config, user, permission):
    """Raise AccessDenied unless this user may do this now. The account is read again from the
    database, so a change of role, assignment or activity applies at once. Returns the current
    User."""
    if permission not in PERMISSIONS:
        raise ValueError(f"unknown permission: {permission}")
    row = _load_user(connection, user.username) if user else None
    if (row is None or not row[6] or (row[4], row[5]) != (config.store_id, config.department)):
        audit(connection, user.username if user else "", permission,
              detail="not signed in, inactive or not assigned", outcome="denied")
        raise AccessDenied("Sign in with an account assigned to this store and department.")
    if row[3] not in PERMISSIONS[permission]:
        audit(connection, row[0], permission, detail=f"role {row[3]} may not do this",
              outcome="denied")
        raise AccessDenied(f"Your role ({row[3]}) may not do this.")
    return User(row[0], row[1], row[3], row[4], row[5])


# ------------------------------------------------------------------ command line
def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--db", default="data/deli.db")
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("add-user", help="create an account (asks for the password)")
    add.add_argument("username")
    add.add_argument("--name", required=True, help="the name shown on the page")
    add.add_argument("--role", choices=ROLES, required=True)
    for name in ("deactivate", "activate"):
        commands.add_parser(name, help=f"{name} an account").add_argument("username")
    args = parser.parse_args()
    config = load_access_config()
    connection = connect(args.db)
    try:
        initialize(connection)
        if args.command == "add-user":
            password = getpass.getpass("Password: ")
            if password != getpass.getpass("Repeat the password: "):
                raise SystemExit("The passwords do not match.")
            add_user(connection, args.username, args.name, password, args.role,
                     config.store_id, config.department)
            print(f"Created {args.role} account {args.username} for "
                  f"{config.store_id} / {config.department}.")
        else:
            set_active(connection, args.username, args.command == "activate")
            print(f"{args.username}: {args.command}d.")
    finally:
        connection.close()


if __name__ == "__main__":
    main()
