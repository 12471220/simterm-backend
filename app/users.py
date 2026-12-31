import sqlite3
from collections.abc import Iterable
from secrets import token_urlsafe
from time import time

from argon2 import Type
from pwdlib import PasswordHash
from pwdlib.hashers.argon2 import Argon2Hasher
from pydantic import BaseModel

from .database import connection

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


class UsernameTaken(ValueError):
    pass


class RoleInfo(BaseModel):
    id: int
    name: str
    description: str


class UserInfo(BaseModel):
    id: int
    username: str
    roles: list[str]


def initialize() -> None:
    with connection() as db:
        # Rebuilding the parent table must not cascade into grants, files or sessions.
        # This setting is local to the initialization connection and precedes BEGIN.
        existing = {row[1] for row in db.execute("PRAGMA table_info(users)")}
        if existing and "id" not in existing:
            db.execute("PRAGMA foreign_keys = OFF")
        db.execute("BEGIN IMMEDIATE")
        db.execute("""
            CREATE TABLE IF NOT EXISTS roles (
                id INTEGER PRIMARY KEY,
                name TEXT NOT NULL UNIQUE CHECK (trim(name) <> ''),
                description TEXT NOT NULL DEFAULT ''
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS granted (
                username TEXT NOT NULL REFERENCES users(username) ON DELETE CASCADE,
                role_id INTEGER NOT NULL REFERENCES roles(id) ON DELETE CASCADE,
                granted_at INTEGER NOT NULL,
                granted_by TEXT REFERENCES users(username) ON DELETE SET NULL,
                PRIMARY KEY (username, role_id)
            )
        """)
        db.executemany(
            "INSERT INTO roles (name, description) VALUES (?, ?) ON CONFLICT(name) DO NOTHING",
            [
                ("admin", "Manage roles and files"),
                ("uploader", "Upload files"),
                ("downloader", "Download unlocked files"),
            ],
        )

        # Migrate single-role accounts before replacing the legacy table.
        columns = {row[1] for row in db.execute("PRAGMA table_info(users)")}
        if "role" in columns:
            db.execute("""
                INSERT INTO roles (name)
                SELECT DISTINCT role FROM users WHERE trim(role) <> ''
                ON CONFLICT(name) DO NOTHING
            """)
            db.execute("""
                INSERT INTO granted (username, role_id, granted_at)
                SELECT users.username, roles.id, ? FROM users JOIN roles ON roles.name = users.role
                WHERE users.role IS NOT NULL
                ON CONFLICT(username, role_id) DO NOTHING
            """, (int(time()),))
        if "id" not in columns:
            db.execute("""
                CREATE TABLE users_with_ids (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT NOT NULL UNIQUE,
                    password_hash TEXT NOT NULL,
                    deleted_at INTEGER
                )
            """)
            if columns:
                # Preserve existing row numbers, including accounts already retired.
                deleted_at = "deleted_at" if "deleted_at" in columns else "NULL"
                db.execute(
                    "INSERT INTO users_with_ids (id, username, password_hash, deleted_at) "
                    f"SELECT rowid, username, password_hash, {deleted_at} FROM users"
                )
                db.execute("DROP TABLE users")
            db.execute("ALTER TABLE users_with_ids RENAME TO users")
            if db.execute("PRAGMA foreign_key_check").fetchone():
                raise sqlite3.IntegrityError("Invalid references after migrating user IDs")
        if "last_login_at" not in columns:
            db.execute("ALTER TABLE users ADD COLUMN last_login_at INTEGER")
        if "last_login_ip" not in columns:
            db.execute("ALTER TABLE users ADD COLUMN last_login_ip TEXT")


def roles_for(db: sqlite3.Connection, username: str) -> list[str]:
    rows = db.execute(
        "SELECT roles.name FROM granted JOIN roles ON roles.id = granted.role_id "
        "WHERE granted.username = ? ORDER BY roles.name",
        (username,),
    )
    return [row[0] for row in rows]


def list_roles() -> list[RoleInfo]:
    with connection() as db:
        rows = db.execute("SELECT id, name, description FROM roles ORDER BY id")
        return [RoleInfo(id=id_, name=name, description=description) for id_, name, description in rows]


def list_accounts() -> list[UserInfo]:
    with connection() as db:
        rows = db.execute("""
            SELECT users.id, users.username, roles.name
            FROM users
            LEFT JOIN granted ON granted.username = users.username
            LEFT JOIN roles ON roles.id = granted.role_id
            WHERE users.deleted_at IS NULL
            ORDER BY users.username, roles.name
        """)
        accounts: list[UserInfo] = []
        for user_id, username, role in rows:
            if not accounts or accounts[-1].id != user_id:
                accounts.append(UserInfo(id=user_id, username=username, roles=[]))
            if role is not None:
                accounts[-1].roles.append(role)
        return accounts


def list_users() -> dict[str, list[str]]:
    return {account.username: account.roles for account in list_accounts()}


def _grant(db: sqlite3.Connection, username: str, role: str, granted_by: str | None) -> None:
    db.execute(
        "INSERT INTO granted (username, role_id, granted_at, granted_by) "
        "VALUES (?, (SELECT id FROM roles WHERE name = ?), ?, ?) "
        "ON CONFLICT(username, role_id) DO NOTHING",
        (username, role, int(time()), granted_by),
    )


def create_user(
    username: str, password: str, roles: Iterable[str] = (), *, role: str | None = None
) -> None:
    username = username.strip()
    if not username or username.casefold() == "guest":
        raise ValueError("Username cannot be empty or guest.")
    if not username.isprintable():
        raise ValueError("Username must contain only printable characters.")
    if not password:
        raise ValueError("Password cannot be empty.")

    # Accept the original single-role argument as well as multiple roles.
    if isinstance(roles, str):
        roles = (roles,)
    names = {name.strip() for name in roles}
    if role is not None:
        names.add(role.strip())
    if "" in names:
        raise ValueError("Role cannot be empty.")
    if any(name.casefold() == "guest" for name in names):
        raise ValueError("Guest is reserved.")

    password_hash = _passwords.hash(password)
    with connection() as db:
        cursor = db.execute(
            "INSERT INTO users (username, password_hash) VALUES (?, ?) "
            "ON CONFLICT(username) DO NOTHING",
            (username, password_hash),
        )
        if cursor.rowcount == 0:
            raise UsernameTaken("Username already exists.")
        for name in sorted(names):
            db.execute("INSERT INTO roles (name) VALUES (?) ON CONFLICT(name) DO NOTHING", (name,))
            _grant(db, username, name, None)


def _require_admin(db: sqlite3.Connection, actor: str) -> None:
    # Check under the write lock as another admin may have revoked this grant.
    if "admin" not in roles_for(db, actor):
        raise PermissionError("Admin permission required")


def delete_user(target: str | int, *, actor: str) -> None:
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        _require_admin(db, actor)
        if isinstance(target, int):
            row = db.execute(
                "SELECT username FROM users WHERE id = ? AND deleted_at IS NULL", (target,)
            ).fetchone()
            if not row:
                raise LookupError("User not found")
            username = row[0]
        else:
            username = target
        if username == actor:
            raise PermissionError("You cannot delete your own account.")

        # File and grant history reference usernames. Retire the name and erase credentials.
        result = db.execute(
            "UPDATE users SET password_hash = '', deleted_at = ?, "
            "last_login_at = NULL, last_login_ip = NULL "
            "WHERE username = ? AND deleted_at IS NULL",
            (int(time()), username),
        )
        if not result.rowcount:
            raise LookupError("User not found")
        db.execute("DELETE FROM granted WHERE username = ?", (username,))
        db.execute("DELETE FROM sessions WHERE username = ?", (username,))


def change_role(username: str, role: str, *, actor: str, grant: bool) -> list[str]:
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        _require_admin(db, actor)
        if not db.execute(
            "SELECT 1 FROM users WHERE username = ? AND deleted_at IS NULL", (username,)
        ).fetchone():
            raise LookupError("User not found")
        if not db.execute("SELECT 1 FROM roles WHERE name = ?", (role,)).fetchone():
            raise LookupError("Role not found")
        if grant:
            _grant(db, username, role, actor)
        else:
            db.execute(
                "DELETE FROM granted WHERE username = ? AND role_id = "
                "(SELECT id FROM roles WHERE name = ?)",
                (username, role),
            )
        return roles_for(db, username)


def authenticate(username: str, password: str) -> list[str] | None:
    """An empty role list is a valid login. Only None indicates invalid credentials."""
    with connection() as db:
        row = db.execute(
            "SELECT password_hash FROM users WHERE username = ? AND deleted_at IS NULL", (username,)
        ).fetchone()

        # Do the same password verification work for unknown users.
        valid = _passwords.verify(password, row[0] if row else _dummy_hash)
        return roles_for(db, username) if row is not None and valid else None
