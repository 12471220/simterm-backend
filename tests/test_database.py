import sqlite3

import pytest

from app import database
from app.database import connection, initialize


@pytest.fixture(autouse=True)
def storage(tmp_path, monkeypatch):
    monkeypatch.setenv("SIMTERM_DB_PATH", str(tmp_path / "test.sqlite3"))
    monkeypatch.setenv("SIMTERM_UPLOAD_DIR", str(tmp_path / "uploads"))


def test_seed_once_and_preserve_existing_role_catalog():
    initialize()
    with connection() as db:
        assert db.execute("PRAGMA user_version").fetchone() == (1,)
        assert set(db.execute("SELECT name FROM roles")) == {("admin",), ("uploader",), ("downloader",)}
        db.execute("DELETE FROM roles WHERE name = 'uploader'")
        db.execute("UPDATE roles SET description = 'Custom' WHERE name = 'admin'")
    for version in (1, 0):
        with connection() as db:
            db.execute(f"PRAGMA user_version = {version}")
        initialize()
        with connection() as db:
            assert db.execute("SELECT description FROM roles WHERE name = 'admin'").fetchone() == ("Custom",)
            assert not db.execute("SELECT 1 FROM roles WHERE name = 'uploader'").fetchone()
            assert db.execute("PRAGMA foreign_keys").fetchone() == (1,)


def test_failed_legacy_rebuild_restores_original_tables():
    with connection() as db:
        db.execute("CREATE TABLE users(username TEXT PRIMARY KEY, password_hash TEXT)")
        db.execute("INSERT INTO users VALUES ('alice', NULL)")
    with pytest.raises(sqlite3.IntegrityError):
        initialize()
    with connection() as db:
        assert db.execute("SELECT * FROM users").fetchall() == [("alice", None)]
        assert not db.execute("PRAGMA table_info(roles)").fetchall()
        assert db.execute("PRAGMA user_version").fetchone() == (0,)


def test_numbered_migrations_commit_together(tmp_path, monkeypatch):
    initialize()
    monkeypatch.setattr(database, "_SQL", tmp_path)
    monkeypatch.setattr(database, "_SCHEMA_VERSION", 3)
    scripts = tmp_path / "migrations"
    scripts.mkdir()
    (scripts / "002.sql").write_text("CREATE TABLE example (value TEXT);")
    last = scripts / "003.sql"
    last.write_text("INSERT INTO example VALUES (NULL, NULL);")
    with pytest.raises(sqlite3.OperationalError):
        initialize()
    with connection() as db:
        assert not db.execute("PRAGMA table_info(example)").fetchall()
        assert db.execute("PRAGMA user_version").fetchone() == (1,)
    last.write_text("INSERT INTO example VALUES ('ok');")
    initialize()
    initialize()
    with connection() as db:
        assert db.execute("SELECT * FROM example").fetchall() == [("ok",)]
        assert db.execute("PRAGMA user_version").fetchone() == (3,)


def test_reject_newer_version():
    with connection() as db:
        db.execute("PRAGMA user_version = 999")
    with pytest.raises(RuntimeError, match="999"):
        initialize()
    with connection() as db:
        assert db.execute("PRAGMA user_version").fetchone() == (999,)
        assert not db.execute("PRAGMA table_info(users)").fetchall()
