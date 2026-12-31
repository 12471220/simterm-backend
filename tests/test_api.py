import sqlite3
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from app import sessions, users
from app.database import connection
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


def test_admin_lists_live_roles_by_id(client):
    users.create_user("root", "original", roles=["admin"])
    client.post("/api/login", json={"username": "root", "password": "original"})
    with connection() as db:
        db.execute("INSERT INTO roles VALUES (?, ?, ?)", (42, "auditor", "Read reports"))
    roles = client.get("/api/roles").json()
    assert [role["id"] for role in roles] == sorted(role["id"] for role in roles)
    assert roles[-1] == {"id": 42, "name": "auditor", "description": "Read reports"}
    assert any(role["name"] == "admin" for role in roles)
    assert "get" in client.get("/openapi.json").json()["paths"]["/api/roles"]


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
def test_everyone_can_register_but_only_admins_can_list_or_delete_users(client, name, roles):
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
    denied = 401 if name == "guest" else 403
    assert client.get("/api/roles").status_code == denied
    assert client.get("/api/users").status_code == denied
    assert client.delete("/api/users", params={"username": "new"}).status_code == denied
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


def test_user_deletion_checks_origin_actor_and_target(client):
    users.create_user("root", "test pass", role="admin")
    users.create_user("alice", "test pass")
    client.post("/api/login", json={"username": "root", "password": "test pass"})
    target = {"username": "alice"}
    headers = {"Origin": "https://untrusted.example"}
    assert client.delete("/api/users", params=target, headers=headers).status_code == 403
    assert client.delete("/api/users", params={"username": " root "}).status_code == 403
    for invalid in [{}, {"username": " "}, {**target, "actor": "root"}]:
        assert client.delete("/api/users", params=invalid).status_code == 422
    for name in ["guest", "Alice", "missing"]:
        assert client.delete("/api/users", params={"username": name}).status_code == 404
    with pytest.raises(PermissionError):
        users.delete_user("root", actor="alice")
    assert users.list_users() == {"alice": [], "root": ["admin"]}
    assert client.delete("/api/users", params=target).status_code == 204
    assert users.list_users() == {"root": ["admin"]}


def test_user_deletion_revokes_all_sessions_and_preserves_file_history(client):
    name = "Alice 陈/+&?"
    account = {"username": name, "password": "test pass"}
    users.create_user("root", "test pass", role="admin")
    users.create_user(**account, roles=["admin", "uploader"])
    client.post("/api/login", json={"username": "root", "password": "test pass"})
    with TestClient(app) as member, TestClient(app) as second:
        for browser in [member, second]:
            assert browser.post("/api/login", json=account).status_code == 200
        uploaded = member.post("/api/files", files=[
            ("files", ("keep.txt", b"kept")), ("files", ("old.txt", b"removed")),
        ])
        keep, old = uploaded.json()
        assert member.delete(f"/api/files/{old['id']}").status_code == 204
        response = client.delete("/api/users", params={"username": f"  {name}  "})
        assert response.status_code == 204 and not response.content
        users.initialize()
        assert member.get("/api/me").status_code == second.get("/api/me").status_code == 401
        assert member.post("/api/login", json=account).status_code == 401
        assert client.post("/api/users", json=account).status_code == 409
        assert client.delete("/api/users", params={"username": name}).status_code == 404
        for action in ["grant", "revoke"]:
            request = {"username": name, "role": "admin"}
            assert client.post(f"/api/roles/{action}", json=request).status_code == 404
        assert client.get("/api/users").json() == [{"id": "root", "roles": ["admin"]}]
        assert client.get("/api/files").json() == [keep]
        assert client.get(f"/api/files/{keep['id']}/download").content == b"kept"

    with connection() as db:
        assert db.execute(
            "SELECT password_hash, deleted_at > 0, last_login_at, last_login_ip "
            "FROM users WHERE username = ?", (name,)
        ).fetchone() == ("", 1, None, None)
        assert users.roles_for(db, name) == []
        assert db.execute("SELECT username FROM sessions").fetchall() == [("root",)]
        assert db.execute(
            "SELECT uploaded_by, deleted_by FROM uploaded_files ORDER BY id"
        ).fetchall() == [(name, None), (name, name)]
        assert not db.execute("PRAGMA foreign_key_check").fetchall()


def test_failed_session_revocation_rolls_back_account_deletion(client):
    users.create_user("root", "test pass", role="admin")
    account = {"username": "alice", "password": "test pass"}
    users.create_user(**account, role="uploader")
    client.post("/api/login", json=account)
    with connection() as db:
        db.execute("""
            CREATE TRIGGER fail_revoke BEFORE DELETE ON sessions
            BEGIN
                SELECT RAISE(ABORT, 'failed revocation');
            END
        """)
    with pytest.raises(sqlite3.IntegrityError, match="failed revocation"):
        users.delete_user("alice", actor="root")
    assert client.get("/api/me").json() == {"id": "alice", "roles": ["uploader"]}
    assert users.authenticate(**account) == ["uploader"]


def test_deletion_between_password_check_and_session_creation(client, monkeypatch):
    users.create_user("root", "test pass", role="admin")
    users.create_user("alice", "test pass")
    client.post("/api/login", json={"username": "root", "password": "test pass"})
    create_session = sessions.create

    def delete_before_create(username, previous, ip):
        users.delete_user(username, actor="root")
        return create_session(username, previous, ip)

    monkeypatch.setattr(sessions, "create", delete_before_create)
    result = client.post("/api/login", json={"username": "alice", "password": "test pass"})
    assert result.status_code == 401
    assert "set-cookie" not in result.headers
    assert client.get("/api/me").json()["id"] == "root"


def test_account_ids_survive_migration_and_deletion(tmp_path, monkeypatch):
    monkeypatch.setenv("SIMTERM_DB_PATH", str(tmp_path / "legacy.sqlite3"))
    monkeypatch.setenv("SIMTERM_UPLOAD_DIR", str(tmp_path / "uploads"))
    with connection() as db:
        db.execute("CREATE TABLE users (username TEXT PRIMARY KEY, password_hash TEXT NOT NULL, deleted_at INTEGER)")
        db.execute("INSERT INTO users VALUES ('z', 'legacy', NULL), ('old', '', 123)")
    with TestClient(app) as client:
        users.create_user("root", "test pass", roles=["uploader", "admin"])
        users.create_user("1", "test pass")
        url = "/api/users?details=true"
        assert client.get(url).status_code == 401
        assert client.delete("/api/users?id=1").status_code == 401
        client.post("/api/login", json={"username": "1", "password": "test pass"})
        assert client.get(url).status_code == 403
        assert client.delete("/api/users?id=1").status_code == 403
        client.post("/api/login", json={"username": "root", "password": "test pass"})
        expected = [
            {"id": 4, "username": "1", "roles": []},
            {"id": 3, "username": "root", "roles": ["admin", "uploader"]},
            {"id": 1, "username": "z", "roles": []},
        ]
        assert client.get(url).json() == expected
        for query in ["id=0", "id=-1", "id=abc", "id=9223372036854775808", "id=1&username=1", "id=4&id=1"]:
            assert client.delete(f"/api/users?{query}").status_code == 422
        assert client.delete("/api/users?id=3").status_code == 403
        assert client.delete("/api/users?id=2").status_code == 404
        assert client.delete("/api/users?id=1").status_code == 204
        assert client.delete("/api/users?id=1").status_code == 404
        users.initialize()
        assert client.get(url).json() == expected[:2]
        assert client.delete("/api/users?username=1").status_code == 204
        users.create_user("alice", "test pass")
        assert client.get(url).json() == [
            {"id": 5, "username": "alice", "roles": []}, expected[1],
        ]


def test_user_management_schema(client):
    schema = client.get("/openapi.json").json()
    routes = schema["paths"]["/api/users"]
    assert "200" in routes["get"]["responses"]
    assert {"201", "409", "422"} <= routes["post"]["responses"].keys()
    deletion = routes["delete"]
    assert {"204", "401", "403", "404", "422"} <= deletion["responses"].keys()
    assert [(p["name"], p["in"], p["required"]) for p in deletion["parameters"]] == [
        ("username", "query", False), ("id", "query", False)
    ]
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
