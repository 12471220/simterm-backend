from hashlib import sha256

import pytest
from fastapi.testclient import TestClient

from app import sessions, users
from app.database import connection
from app.main import app

ACCOUNT = {"username": "alice", "password": "test password"}
PRINCIPAL = {"id": "alice", "roles": []}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("SIMTERM_DB_PATH", str(tmp_path / "sessions.sqlite3"))
    monkeypatch.setenv("SIMTERM_UPLOAD_DIR", str(tmp_path / "uploads"))
    with TestClient(app) as client:
        users.create_user(**ACCOUNT)
        yield client


def test_login_and_restore_with_current_role(client):
    assert client.get("/api/me").status_code == 401
    login = client.post("/api/login", json=ACCOUNT)
    assert login.json() == PRINCIPAL
    cookie = login.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie and "path=/api" in cookie
    assert "max-age=604800" in cookie
    with connection() as db:
        digest, lifetime = db.execute(
            "SELECT session_id_hash, expires_at - created_at FROM sessions"
        ).fetchone()
        assert digest == sha256(client.cookies["session_id"].encode()).hexdigest()
        assert lifetime == 7 * 24 * 60 * 60
    users.create_user("bob", "test pass", role="admin")
    users.change_role("alice", "uploader", actor="bob", grant=True)

    sessions.initialize()
    me = client.get("/api/me")
    assert me.status_code == 200
    assert me.headers["cache-control"] == "no-store"
    assert me.json() == {"id": "alice", "roles": ["uploader"]}


def test_session_expiry_is_enforced_by_server(client, monkeypatch):
    now = 1_800_000_000
    monkeypatch.setattr(sessions, "time", lambda: now)
    client.post("/api/login", json=ACCOUNT)
    now += sessions.MAX_AGE - 1
    assert client.get("/api/me").status_code == 200
    now += 1
    assert client.get("/api/me").status_code == 401


def test_logout_only_ends_current_session(client):
    client.post("/api/login", json=ACCOUNT)
    with TestClient(app) as second:
        second.post("/api/login", json=ACCOUNT)
        result = client.post("/api/logout")
        assert result.status_code == 204
        assert "session_id" not in client.cookies
        assert client.get("/api/me").status_code == 401
        assert client.post("/api/logout").status_code == 204
        assert second.get("/api/me").json() == PRINCIPAL
        with connection() as db:
            assert db.execute("SELECT COUNT(*) FROM sessions").fetchone() == (1,)


def test_repeated_login_replaces_session_and_guest_is_not_persistent(client):
    client.post("/api/login", json=ACCOUNT)
    first = client.cookies["session_id"]
    client.post("/api/login", json=ACCOUNT)
    assert client.cookies["session_id"] != first
    with connection() as db:
        assert db.execute("SELECT COUNT(*) FROM sessions").fetchone() == (1,)

    guest = client.post("/api/login/guest", json={})
    assert guest.json() == {"id": "guest", "roles": ["guest"]}
    assert "session_id" not in client.cookies
    assert client.get("/api/me").status_code == 401
    with connection() as db:
        assert db.execute("SELECT COUNT(*) FROM sessions").fetchone() == (0,)


def test_failed_login_does_not_create_session(client):
    result = client.post("/api/login", json={**ACCOUNT, "password": "wrong"})
    assert result.status_code == 401
    assert "session_id" not in client.cookies
    assert client.get("/api/me").status_code == 401


def test_cookie_and_browser_origin_policy(client, monkeypatch):
    monkeypatch.setenv("SIMTERM_COOKIE_SECURE", "true")
    headers = {"Origin": "http://localhost:5173"}
    result = client.post("/api/login", json=ACCOUNT, headers=headers)
    assert result.headers["access-control-allow-credentials"] == "true"
    assert result.headers["access-control-allow-origin"] == headers["Origin"]
    assert "secure" in result.headers["set-cookie"].lower()
    for path in ("/api/login", "/api/login/guest", "/api/logout"):
        rejected = client.post(path, json=ACCOUNT, headers={"Origin": "https://untrusted.example"})
        assert rejected.status_code == 403
        assert "set-cookie" not in rejected.headers
