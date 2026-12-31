import sqlite3
import sys
from hashlib import sha256
from time import time

import pytest
from fastapi.testclient import TestClient

from app import create_user, sessions, users
from app.database import connection
from app.main import app


@pytest.fixture(autouse=True)
def storage(tmp_path, monkeypatch):
    monkeypatch.setenv("SIMTERM_DB_PATH", str(tmp_path / "roles.sqlite3"))
    monkeypatch.setenv("SIMTERM_UPLOAD_DIR", str(tmp_path / "uploads"))


def test_single_role_migration_preserves_sessions_files_and_custom_roles():
    with connection() as db:
        db.execute("""
            CREATE TABLE users (
                username TEXT PRIMARY KEY NOT NULL, password_hash TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'user'
            )
        """)
        db.executemany(
            "INSERT INTO users VALUES (?, 'original-hash', ?)",
            [("alice", "user"), ("bob", "admin"), ("carol", "editor"), ("dan", "editor")],
        )
        db.execute("""
            CREATE TABLE sessions (
                session_id_hash TEXT PRIMARY KEY, username TEXT REFERENCES users(username) ON DELETE CASCADE,
                created_at INTEGER, expires_at INTEGER
            )
        """)
        db.execute("""
            CREATE TABLE uploaded_files (
                id INTEGER PRIMARY KEY, name TEXT, storage_key TEXT, size INTEGER,
                uploaded_by TEXT REFERENCES users(username), uploaded_at INTEGER,
                deleted_by TEXT REFERENCES users(username), deleted_at INTEGER
            )
        """)
    token = "legacy-session"
    with connection() as db:
        # Seed a session from before the users table had a deleted_at column.
        now = int(time())
        db.execute(
            "INSERT INTO sessions (session_id_hash, username, created_at, expires_at) "
            "VALUES (?, 'bob', ?, ?)",
            (sha256(token.encode()).hexdigest(), now, now + sessions.MAX_AGE),
        )
        db.execute("""
            INSERT INTO uploaded_files
                (name, storage_key, size, uploaded_by, uploaded_at, deleted_by, deleted_at)
            VALUES ('old.txt', 'old', 0, 'alice', 1, 'bob', 2)
        """)

    users.initialize()
    users.initialize()
    assert sessions.lookup(token) == sessions.Session("bob", ["admin"], sessions.PreviousLogin(None, None))
    with connection() as db:
        assert [r[1] for r in db.execute("PRAGMA table_info(users)")] == [
            "id", "username", "password_hash", "deleted_at", "last_login_at", "last_login_ip"
        ]
        assert db.execute("SELECT DISTINCT password_hash FROM users").fetchall() == [("original-hash",)]
        assert users.roles_for(db, "alice") == ["user"]
        assert users.roles_for(db, "carol") == users.roles_for(db, "dan") == ["editor"]
        assert db.execute("SELECT COUNT(*) FROM granted WHERE granted_by IS NULL").fetchone() == (4,)
        assert db.execute("SELECT uploaded_by, deleted_by FROM uploaded_files").fetchone() == ("alice", "bob")
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
    users.change_role("alice", "user", actor="bob", grant=False)
    users.initialize()
    with connection() as db:
        assert users.roles_for(db, "alice") == []


def test_create_user_cli_without_roles_and_with_repeated_roles(monkeypatch):
    monkeypatch.setattr(create_user, "getpass", lambda prompt: "test pass")
    monkeypatch.setattr(sys, "argv", ["create_user", "alice"])
    create_user.main()
    assert users.authenticate("alice", "test pass") == []
    with connection() as db:
        assert db.execute("SELECT COUNT(*) FROM granted").fetchone() == (0,)
        assert set(db.execute("SELECT name FROM roles")) == {("admin",), ("uploader",), ("downloader",)}
    monkeypatch.setattr(sys, "argv", [
        "create_user", "bob", "--role", "editor", "--role", "admin", "--role", " editor ",
    ])
    create_user.main()
    assert users.authenticate("bob", "test pass") == ["admin", "editor"]
    with pytest.raises(ValueError):
        users.create_user("guest-role", "test pass", roles=["admin", "guest"])


def test_grants_and_revocations_apply_to_active_sessions():
    with TestClient(app) as admin, TestClient(app) as member:
        users.create_user("alice", "test pass")
        users.create_user("bob", "test pass", roles=["admin", "uploader"])
        for client, name in [(member, "alice"), (admin, "bob")]:
            assert client.post("/api/login", json={"username": name, "password": "test pass"}).is_success

        def change(action, role, expected):
            response = admin.post(f"/api/roles/{action}", json={"username": "alice", "role": role})
            assert response.status_code == 200
            assert response.json() == {"id": "alice", "roles": expected}
            assert member.get("/api/me").json() == response.json()

        payload = {"files": ("file.txt", b"data")}
        assert member.post("/api/files", files=payload).status_code == 403
        change("grant", "uploader", ["uploader"])
        change("grant", "uploader", ["uploader"])
        with connection() as db:
            assert db.execute(
                "SELECT granted_by, granted_at > 0 FROM granted WHERE username = 'alice'"
            ).fetchall() == [("bob", 1)]
        uploaded = member.post("/api/files", files=payload)
        assert uploaded.status_code == 201
        url = f"/api/files/{uploaded.json()[0]['id']}/download"
        assert member.get(url).status_code == 403
        change("grant", "downloader", ["downloader", "uploader"])
        assert member.get(url).content == b"data"
        change("revoke", "downloader", ["uploader"])
        assert member.get(url).status_code == 403
        change("grant", "admin", ["admin", "uploader"])
        assert member.get(url).content == b"data"
        change("revoke", "admin", ["uploader"])
        assert member.get(url).status_code == 403
        assert member.post("/api/files", files=payload).status_code == 201
        change("revoke", "uploader", [])
        change("revoke", "uploader", [])
        assert member.post("/api/files", files=payload).status_code == 403


def test_role_management_requires_admin_trusted_origin_and_valid_target():
    with TestClient(app) as client:
        users.create_user("alice", "test pass", role="uploader")
        users.create_user("bob", "test pass", role="admin")
        payload = {"username": "alice", "role": "admin"}
        for name, status in [(None, 401), ("alice", 403), ("bob", 200)]:
            if name:
                client.post("/api/login", json={"username": name, "password": "test pass"})
            for path in ["/api/roles/grant", "/api/roles/revoke"]:
                if status != 200:
                    assert client.post(path, json=payload).status_code == status
                    continue
                headers = {"Origin": "https://untrusted.example"}
                assert client.post(path, json=payload, headers=headers).status_code == 403
                for bad in [{"username": "guest"}, {"role": "missing"}]:
                    assert client.post(path, json=payload | bad).status_code == 404
                for bad in [{"role": " "}, {"granted_by": "alice"}]:
                    assert client.post(path, json=payload | bad).status_code == 422
        with connection() as db:
            assert users.roles_for(db, "alice") == ["uploader"]
            assert users.roles_for(db, "bob") == ["admin"]
        with pytest.raises(PermissionError):
            users.change_role("alice", "admin", actor="alice", grant=True)


def test_failed_grant_rolls_back_new_user_and_custom_role():
    users.initialize()
    with connection() as db:
        db.execute("""
            CREATE TRIGGER fail_grant BEFORE INSERT ON granted
            BEGIN
                SELECT RAISE(ABORT, 'failed grant');
            END
        """)
    with pytest.raises(sqlite3.IntegrityError, match="failed grant"):
        users.create_user("alice", "test pass", roles=["editor"])
    with connection() as db:
        assert not db.execute("SELECT * FROM users").fetchall()
        assert not db.execute("SELECT * FROM roles WHERE name = 'editor'").fetchall()
