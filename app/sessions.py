from hashlib import sha256
from secrets import token_urlsafe
from time import time
from typing import NamedTuple

from . import users
from .database import connection

MAX_AGE = 7 * 24 * 60 * 60


class PreviousLogin(NamedTuple):
    at: int | None
    ip: str | None


class Session(NamedTuple):
    username: str
    roles: list[str]
    previous_login: PreviousLogin


def _digest(token: str) -> str:
    return sha256(token.encode()).hexdigest()


def initialize() -> None:
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""
            CREATE TABLE IF NOT EXISTS sessions (
                session_id_hash TEXT PRIMARY KEY NOT NULL,
                username TEXT NOT NULL REFERENCES users(username) ON DELETE CASCADE,
                created_at INTEGER NOT NULL,
                expires_at INTEGER NOT NULL
            )
        """)
        columns = {row[1] for row in db.execute("PRAGMA table_info(sessions)")}
        if "previous_login_at" not in columns:
            db.execute("ALTER TABLE sessions ADD COLUMN previous_login_at INTEGER")
        if "previous_login_ip" not in columns:
            db.execute("ALTER TABLE sessions ADD COLUMN previous_login_ip TEXT")
        db.execute("CREATE INDEX IF NOT EXISTS sessions_expiry ON sessions(expires_at)")
        db.execute("DELETE FROM sessions WHERE expires_at <= ?", (int(time()),))


def create(username: str, previous: str | None, ip: str | None) -> tuple[str, PreviousLogin] | None:
    token = token_urlsafe(32)
    with connection() as db:
        # Snapshot the previous login for this session before advancing the account's record.
        db.execute("BEGIN IMMEDIATE")
        now = int(time())
        # An admin can delete the account while its password is being verified.
        row = db.execute(
            "SELECT last_login_at, last_login_ip FROM users WHERE username = ? AND deleted_at IS NULL",
            (username,),
        ).fetchone()
        if row is None:
            return None
        db.execute(
            "INSERT INTO sessions (session_id_hash, username, created_at, expires_at, "
            "previous_login_at, previous_login_ip) VALUES (?, ?, ?, ?, ?, ?)",
            (_digest(token), username, now, now + MAX_AGE, *row),
        )
        db.execute(
            "UPDATE users SET last_login_at = ?, last_login_ip = ? WHERE username = ?",
            (now, ip, username),
        )
        db.execute("DELETE FROM sessions WHERE expires_at <= ?", (now,))
        if previous:
            db.execute("DELETE FROM sessions WHERE session_id_hash = ?", (_digest(previous),))
    return token, PreviousLogin(*row)


def lookup(token: str | None) -> Session | None:
    if not token:
        return None
    with connection() as db:
        row = db.execute(
            """
            SELECT users.username, sessions.previous_login_at, sessions.previous_login_ip
            FROM sessions JOIN users USING (username)
            WHERE sessions.session_id_hash = ? AND sessions.expires_at > ?
              AND users.deleted_at IS NULL
            """,
            (_digest(token), int(time())),
        ).fetchone()
        if row is None:
            return None
        username, at, ip = row
        return Session(username, users.roles_for(db, username), PreviousLogin(at, ip))


def revoke(token: str | None) -> None:
    if token:
        with connection() as db:
            db.execute("DELETE FROM sessions WHERE session_id_hash = ?", (_digest(token),))
