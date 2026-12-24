import os
import sqlite3
from contextlib import closing
from pathlib import Path
from secrets import token_urlsafe

from argon2 import Type
from pwdlib import PasswordHash
from pwdlib.hashers.argon2 import Argon2Hasher

DEFAULT_ROLE = "user"
_DEFAULT_DB = Path(__file__).resolve().parents[1] / "simterm.sqlite3"

# Keep hash generation stable across upgrades to pwdlib and argon2-cffi.
_passwords = PasswordHash([
    Argon2Hasher(
        type=Type.ID,
        time_cost=3,
        memory_cost=65_536,  # KiB
        parallelism=4,
        salt_len=16,
        hash_len=32,
    )
])
_dummy_hash = _passwords.hash(token_urlsafe())


def _connect() -> sqlite3.Connection:
    return sqlite3.connect(os.getenv("SIMTERM_DB_PATH", str(_DEFAULT_DB)))


def initialize() -> None:
    with closing(_connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""
            CREATE TABLE IF NOT EXISTS users (
                username TEXT PRIMARY KEY NOT NULL,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'user'
            )
        """)
        columns = {row[1] for row in db.execute("PRAGMA table_info(users)")}
        if "role" not in columns:
            db.execute("ALTER TABLE users ADD COLUMN role TEXT NOT NULL DEFAULT 'user'")


def create_user(username: str, password: str, role: str = DEFAULT_ROLE) -> None:
    username = username.strip()
    if not username or username.casefold() == "guest":
        raise ValueError("Username cannot be empty or guest.")
    if not password:
        raise ValueError("Password cannot be empty.")

    role = role.strip()
    if not role:
        raise ValueError("Role cannot be empty.")

    password_hash = _passwords.hash(password)
    with closing(_connect()) as db, db:
        try:
            db.execute(
                "INSERT INTO users (username, password_hash, role) VALUES (?, ?, ?)",
                (username, password_hash, role),
            )
        except sqlite3.IntegrityError as exc:
            raise ValueError("Username already exists.") from exc


def authenticate(username: str, password: str) -> str | None:
    """Return the stored role on success, or None for invalid credentials."""
    with closing(_connect()) as db:
        row = db.execute(
            "SELECT password_hash, role FROM users WHERE username = ?", (username,)
        ).fetchone()

    # Do the same password verification work for unknown users.
    valid = _passwords.verify(password, row[0] if row else _dummy_hash)
    return row[1] if row is not None and valid else None
