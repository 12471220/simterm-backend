import os
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

_DEFAULT_DB = Path(__file__).resolve().parents[1] / "simterm.sqlite3"


@contextmanager
def connection() -> Iterator[sqlite3.Connection]:
    path = os.getenv("SIMTERM_DB_PATH", str(_DEFAULT_DB))
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("PRAGMA foreign_keys = ON")
        yield db


_SQL = Path(__file__).with_name("sql")
_SCHEMA_VERSION = 1


def _run_sql(db: sqlite3.Connection, filename: str) -> None:
    # executescript() commits pending work, so execute complete statements individually.
    statement = ""
    for line in (_SQL / filename).read_text(encoding="utf-8").splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            db.execute(statement)
            statement = ""
    if statement.strip():
        raise ValueError(f"Incomplete SQL in {filename}")


def _columns(db: sqlite3.Connection, table: str) -> set[str]:
    return {row[0] for row in db.execute("SELECT name FROM pragma_table_info(?)", (table,))}


def _upgrade_unversioned(db: sqlite3.Connection) -> None:
    columns = _columns(db, "users")
    seed = not _columns(db, "roles")
    rebuild = bool(columns) and "id" not in columns
    if rebuild:
        # Keep the original rowids and the old role column until grants are restored.
        db.execute("CREATE TEMP TABLE legacy_accounts AS SELECT rowid AS account_id, * FROM users")
        db.execute("DROP TABLE users")

    _run_sql(db, "schema.sql")
    if seed:
        _run_sql(db, "seed.sql")
    if rebuild:
        fields = ["username", "password_hash"]
        fields.extend(c for c in ("deleted_at", "last_login_at", "last_login_ip") if c in columns)
        names = ", ".join(fields)
        db.execute(f"INSERT INTO users (id, {names}) SELECT account_id, {names} FROM legacy_accounts")
        if "role" in columns:
            _run_sql(db, "migrations/legacy_roles.sql")

    # Unversioned installations may have only some of these columns.
    for table, additions in {
        "users": {"last_login_at": "INTEGER", "last_login_ip": "TEXT"},
        "sessions": {"previous_login_at": "INTEGER", "previous_login_ip": "TEXT"},
        "uploaded_files": {"is_lock": "INTEGER NOT NULL DEFAULT 0 CHECK (is_lock IN (0, 1))"},
    }.items():
        existing = _columns(db, table)
        for name, definition in additions.items():
            if name not in existing:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")


def initialize() -> None:
    with connection() as db:
        # Only this dedicated connection may rebuild users without cascading deletes.
        db.execute("PRAGMA foreign_keys = OFF")
        db.execute("BEGIN IMMEDIATE")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version == _SCHEMA_VERSION:
            return
        if not 0 <= version < _SCHEMA_VERSION:
            raise RuntimeError(f"Unsupported database version: {version}")
        if version == 0:
            if db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table'").fetchone():
                _upgrade_unversioned(db)
            else:
                _run_sql(db, "schema.sql")
                _run_sql(db, "seed.sql")
            version = 1
        for target in range(version + 1, _SCHEMA_VERSION + 1):
            _run_sql(db, f"migrations/{target:03}.sql")
        if db.execute("PRAGMA foreign_key_check").fetchone():
            raise sqlite3.IntegrityError("Invalid references after database migration")
        db.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")
