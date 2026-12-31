import sqlite3
from collections.abc import Iterable
from secrets import token_urlsafe
from time import time

from argon2 import Type
from pwdlib import PasswordHash
from pwdlib.hashers.argon2 import Argon2Hasher
from pydantic import BaseModel

from .database import connection, initialize as initialize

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
