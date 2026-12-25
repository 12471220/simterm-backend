from hashlib import sha256
from secrets import token_urlsafe
from time import time

from .database import connection

MAX_AGE = 7 * 24 * 60 * 60


def _digest(token: str) -> str:
    return sha256(token.encode()).hexdigest()


def initialize() -> None:
    with connection() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS sessions (
                session_id_hash TEXT PRIMARY KEY NOT NULL,
                username TEXT NOT NULL REFERENCES users(username) ON DELETE CASCADE,
                created_at INTEGER NOT NULL,
                expires_at INTEGER NOT NULL
            )
        """)
        db.execute("CREATE INDEX IF NOT EXISTS sessions_expiry ON sessions(expires_at)")
        db.execute("DELETE FROM sessions WHERE expires_at <= ?", (int(time()),))


def create(username: str, previous: str | None) -> str:
    token = token_urlsafe(32)
    now = int(time())
    with connection() as db:
        db.execute("DELETE FROM sessions WHERE expires_at <= ?", (now,))
        if previous:
            db.execute("DELETE FROM sessions WHERE session_id_hash = ?", (_digest(previous),))
        db.execute(
            "INSERT INTO sessions (session_id_hash, username, created_at, expires_at) "
            "VALUES (?, ?, ?, ?)",
            (_digest(token), username, now, now + MAX_AGE),
        )
    return token


def lookup(token: str | None) -> tuple[str, str] | None:
    if not token:
        return None
    with connection() as db:
        return db.execute(
            """
            SELECT users.username, users.role
            FROM sessions JOIN users USING (username)
            WHERE sessions.session_id_hash = ? AND sessions.expires_at > ?
            """,
            (_digest(token), int(time())),
        ).fetchone()


def revoke(token: str | None) -> None:
    if token:
        with connection() as db:
            db.execute("DELETE FROM sessions WHERE session_id_hash = ?", (_digest(token),))
