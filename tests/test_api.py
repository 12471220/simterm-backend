import sqlite3
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from app import users
from app.main import app


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("SIMTERM_DB_PATH", str(tmp_path / "test.sqlite3"))
    with TestClient(app) as client:
        yield client


def test_health_and_guest(client):
    assert client.get("/api/health").json() == {"status": "ok"}
    response = client.post("/api/login/guest", json={})
    assert response.status_code == 200
    assert response.json() == {"id": "guest", "roles": ["guest"]}


def test_login(client):
    users.create_user("alice", "test pass")
    response = client.post(
        "/api/login", json={"username": "alice", "password": "test pass"}
    )
    assert response.status_code == 200
    assert response.json() == {"id": "alice", "roles": ["user"]}


def test_login_returns_stored_role(client):
    users.create_user("bob", "test pass", role="editor")
    response = client.post(
        "/api/login",
        json={"username": "bob", "password": "test pass", "role": "other"},
    )
    assert response.status_code == 200
    assert response.json() == {"id": "bob", "roles": ["editor"]}


def test_empty_role_rejected(client):
    with pytest.raises(ValueError, match="Role cannot be empty"):
        users.create_user("alice", "test pass", role="  ")


def test_migrate_existing_accounts(tmp_path, monkeypatch):
    path = tmp_path / "legacy.sqlite3"
    monkeypatch.setenv("SIMTERM_DB_PATH", str(path))
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "CREATE TABLE users (username TEXT PRIMARY KEY NOT NULL, "
            "password_hash TEXT NOT NULL)"
        )
        db.execute("INSERT INTO users VALUES ('existing', 'original-hash')")

    users.initialize()
    users.create_user("bob", "test pass", role="editor")
    users.initialize()
    with closing(sqlite3.connect(path)) as db:
        assert db.execute(
            "SELECT password_hash, role FROM users WHERE username = 'existing'"
        ).fetchone() == ("original-hash", "user")
    assert users.authenticate("bob", "test pass") == "editor"


def test_invalid_credentials(client):
    users.create_user("alice", "test pass")
    for username in ("alice", "unknown", "guest", " "):
        response = client.post(
            "/api/login", json={"username": username, "password": "wrong"}
        )
        assert response.status_code == 401
        assert response.json() == {"detail": "Login incorrect"}


def test_malformed_login_hides_password(client):
    response = client.post("/api/login", json={"password": "test pass"})
    assert response.status_code == 422
    assert "test pass" not in response.text


def test_cannot_replace_existing_user_or_register_guest(client):
    users.create_user("alice", "original")
    for username in ("guest", " ", "alice"):
        with pytest.raises(ValueError):
            users.create_user(username, "replacement")
    assert users.authenticate("alice", "original") == "user"


def test_frontend_preflight(client):
    origin = "http://localhost:5173"
    response = client.options(
        "/api/login",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type",
        },
    )
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == origin
