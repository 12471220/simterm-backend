from hashlib import sha256
from secrets import token_urlsafe
from time import time

from . import users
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


def create(username: str, previous: str | None) -> str | None:
    token = token_urlsafe(32)
    now = int(time())
    with connection() as db:
        # An admin can delete the account while its password is being verified.
        result = db.execute(
            "INSERT INTO sessions (session_id_hash, username, created_at, expires_at) "
            "SELECT ?, username, ?, ? FROM users WHERE username = ? AND deleted_at IS NULL",
            (_digest(token), now, now + MAX_AGE, username),
        )
        if not result.rowcount:
            return None
        db.execute("DELETE FROM sessions WHERE expires_at <= ?", (now,))
        if previous:
            db.execute("DELETE FROM sessions WHERE session_id_hash = ?", (_digest(previous),))
    return token


def lookup(token: str | None) -> tuple[str, list[str]] | None:
    if not token:
        return None
    with connection() as db:
        row = db.execute(
            """
            SELECT users.username
            FROM sessions JOIN users USING (username)
            WHERE sessions.session_id_hash = ? AND sessions.expires_at > ?
              AND users.deleted_at IS NULL
            """,
            (_digest(token), int(time())),
        ).fetchone()
        if row is None:
            return None
        return row[0], users.roles_for(db, row[0])


def revoke(token: str | None) -> None:
    if token:
        with connection() as db:
            db.execute("DELETE FROM sessions WHERE session_id_hash = ?", (_digest(token),))
