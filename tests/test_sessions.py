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


def test_welcome_reports_only_the_accounts_last_successful_login(client, monkeypatch):
    now = 1_800_000_000
    monkeypatch.setattr(sessions, "time", lambda: now)
    with TestClient(app, client=("192.0.2.1", 1234)) as first:
        login = first.post("/api/login", json=ACCOUNT, headers={"X-Forwarded-For": "192.0.2.99"})
        assert login.headers["x-current-ip"] == "192.0.2.1"
        assert "x-last-login-at" not in login.headers
        assert "x-last-login-ip" not in login.headers
        assert first.post("/api/logout").status_code == 204

    now += 10
    assert client.post("/api/login", json={**ACCOUNT, "password": "wrong"}).status_code == 401
    users.create_user("bob", "test")
    bob = client.post("/api/login", json={"username": "bob", "password": "test"})
    assert "x-last-login-at" not in bob.headers
    now += sessions.MAX_AGE
    sessions.initialize()
    with TestClient(app, client=("2001:db8::2", 1234)) as second:
        login = second.post("/api/login", json=ACCOUNT, headers={"Origin": "http://localhost:5173"})
        assert login.json() == PRINCIPAL
        assert login.headers["x-current-ip"] == "2001:db8::2"
        assert login.headers["x-last-login-at"] == "1800000000"
        assert login.headers["x-last-login-ip"] == "192.0.2.1"
        exposed = login.headers["access-control-expose-headers"].lower().split(", ")
        assert {"x-current-ip", "x-last-login-at", "x-last-login-ip"} <= set(exposed)


def test_restore_keeps_previous_login_but_uses_current_ip(client, monkeypatch):
    now = 1_800_000_000
    monkeypatch.setattr(sessions, "time", lambda: now)
    with TestClient(app, client=("2001:db8::1", 1234)) as device:
        device.post("/api/login", json=ACCOUNT)
        now += 10
        device.post("/api/login", json=ACCOUNT)
        now += 10
        other = client.post("/api/login", json=ACCOUNT)
        assert other.headers["x-last-login-at"] == "1800000010"
        assert other.headers["x-last-login-ip"] == "2001:db8::1"
        assert "x-current-ip" not in other.headers  # TestClient's default host is not an IP.

        with TestClient(app, client=("192.0.2.3", 1234), cookies=device.cookies) as moved:
            restored = moved.get("/api/me")
            assert restored.headers["x-current-ip"] == "192.0.2.3"
            assert restored.headers["x-last-login-at"] == "1800000000"
            assert restored.headers["x-last-login-ip"] == "2001:db8::1"

        now += 10
        guest = device.post("/api/login/guest", json={})
        assert guest.headers["x-current-ip"] == "2001:db8::1"
        assert guest.headers["cache-control"] == "no-store"
        assert "x-last-login-at" not in guest.headers
        assert "x-last-login-ip" not in guest.headers
        again = device.post("/api/login", json=ACCOUNT)
        assert again.headers["x-last-login-at"] == "1800000020"
        assert "x-last-login-ip" not in again.headers


def test_existing_session_migrates_without_inventing_login_history(tmp_path, monkeypatch):
    monkeypatch.setenv("SIMTERM_DB_PATH", str(tmp_path / "legacy.sqlite3"))
    monkeypatch.setenv("SIMTERM_UPLOAD_DIR", str(tmp_path / "uploads"))
    with connection() as db:
        db.execute(
            "CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT UNIQUE, "
            "password_hash TEXT NOT NULL, deleted_at INTEGER)"
        )
        db.execute("INSERT INTO users VALUES (1, 'alice', 'legacy', NULL)")
        db.execute(
            "CREATE TABLE sessions (session_id_hash TEXT PRIMARY KEY, username TEXT, "
            "created_at INTEGER, expires_at INTEGER)"
        )
        db.execute(
            "INSERT INTO sessions VALUES (?, 'alice', 100, 200)",
            (sha256(b"existing").hexdigest(),),
        )
    monkeypatch.setattr(sessions, "time", lambda: 150)
    with TestClient(app, client=("192.0.2.4", 1234), cookies={"session_id": "existing"}) as client:
        users.initialize()
        sessions.initialize()
        restored = client.get("/api/me")
        assert restored.json() == PRINCIPAL
        assert restored.headers["x-current-ip"] == "192.0.2.4"
        assert "x-last-login-at" not in restored.headers


def test_welcome_headers_in_openapi(client):
    paths = client.get("/openapi.json").json()["paths"]
    for path, method in [("/api/login", "post"), ("/api/me", "get"), ("/api/login/guest", "post")]:
        response = paths[path][method]["responses"]["200"]
        assert response["content"]["application/json"]["schema"]["$ref"].endswith("/Principal")
        expected = {"X-Current-IP"}
        if path != "/api/login/guest":
            expected.update({"X-Last-Login-At", "X-Last-Login-IP"})
        assert set(response["headers"]) == expected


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
