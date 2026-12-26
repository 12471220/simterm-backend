import sqlite3
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from app import users
from app.main import app


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("SIMTERM_DB_PATH", str(tmp_path / "test.sqlite3"))
    monkeypatch.setenv("SIMTERM_UPLOAD_DIR", str(tmp_path / "uploads"))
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
    assert response.json() == {"id": "alice", "roles": []}
    assert client.get("/api/me").json() == response.json()


def test_login_returns_stored_roles(client):
    users.create_user("bob", "test pass", roles=["uploader", "editor", "editor"])
    response = client.post(
        "/api/login",
        json={"username": "bob", "password": "test pass", "role": "other", "roles": ["admin"]},
    )
    assert response.status_code == 200
    assert response.json() == {"id": "bob", "roles": ["editor", "uploader"]}
    assert client.get("/api/me").json() == response.json()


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
            "SELECT password_hash FROM users WHERE username = 'existing'"
        ).fetchone() == ("original-hash",)
        assert users.roles_for(db, "existing") == []
    assert users.authenticate("bob", "test pass") == ["editor"]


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
    assert users.authenticate("alice", "original") == []


def test_admin_creates_unique_roleless_user_without_switching_sessions(client):
    users.create_user("root", "original", roles=["uploader", "admin"])
    client.post("/api/login", json={"username": "root", "password": "original"})
    account = {"username": "  Alice Chen  ", "password": " test secret "}
    created = client.post("/api/users", json=account)
    assert created.status_code == 201
    assert created.json() == {"id": "Alice Chen", "roles": []}
    assert "set-cookie" not in created.headers
    duplicate = client.post("/api/users", json={"username": "Alice Chen", "password": "replacement"})
    assert duplicate.status_code == 409
    assert "replacement" not in duplicate.text
    assert users.authenticate("Alice Chen", "replacement") is None

    admin = {"id": "root", "roles": ["admin", "uploader"]}
    assert client.get("/api/me").json() == admin
    listing = client.get("/api/users")
    assert listing.status_code == 200
    assert listing.headers["cache-control"] == "no-store"
    assert listing.json() == [created.json(), admin]
    assert client.post("/api/login", json=account).json() == created.json()
    assert client.get("/api/users").status_code == 403


@pytest.mark.parametrize("name, roles", [("guest", []), ("alice", []), ("bob", ["uploader", "downloader"])])
def test_everyone_can_register_but_only_admins_can_list_users(client, name, roles):
    if name == "guest":
        client.post("/api/login/guest", json={})
    else:
        users.create_user(name, "test pass", roles=roles)
        client.post("/api/login", json={"username": name, "password": "test pass"})

    account = {"username": "new", "password": "test password"}
    response = client.post("/api/users", json=account)
    assert response.status_code == 201
    assert response.json() == {"id": "new", "roles": []}
    assert "set-cookie" not in response.headers
    assert client.get("/api/users").status_code == (401 if name == "guest" else 403)
    if name == "guest":
        assert client.get("/api/me").status_code == 401
    else:
        assert client.get("/api/me").json() == {"id": name, "roles": sorted(roles)}
    assert client.post("/api/users", json=account).status_code == 409
    assert client.post("/api/login", json=account).json() == response.json()


def test_public_registration_validates_origin_and_rejects_role_injection(client):
    account = {"username": "new", "password": "never echo this"}
    headers = {"Origin": "https://untrusted.example"}
    assert client.post("/api/users", json=account, headers=headers).status_code == 403
    for invalid in [
        {"username": " "}, {"username": "gUeSt"}, {"username": "bad\nname"},
        {"password": ""}, {"roles": ["admin"]}, {"role": "admin"},
    ]:
        response = client.post("/api/users", json=account | invalid)
        assert response.status_code == 422
        assert account["password"] not in response.text
    assert users.list_users() == {}


def test_user_management_schema(client):
    schema = client.get("/openapi.json").json()
    routes = schema["paths"]["/api/users"]
    assert "200" in routes["get"]["responses"]
    assert {"201", "409", "422"} <= routes["post"]["responses"].keys()
    account = schema["components"]["schemas"]["NewUser"]
    assert account["properties"]["password"]["writeOnly"] is True
    assert set(account["required"]) == {"username", "password"}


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
