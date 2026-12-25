import sqlite3
from pathlib import Path
from time import time

import pytest
from fastapi.testclient import TestClient

from app import files, users
from app.database import connection
from app.main import app


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("SIMTERM_DB_PATH", str(tmp_path / "test.sqlite3"))
    monkeypatch.setenv("SIMTERM_UPLOAD_DIR", str(tmp_path / "uploads"))
    monkeypatch.setenv("SIMTERM_UPLOAD_MAX_FILES", "4")
    monkeypatch.setenv("SIMTERM_UPLOAD_MAX_MIB", "1")
    with TestClient(app) as client:
        yield client


def login(client, name, role):
    users.create_user(name, "test-only", role=role)
    credentials = {"username": name, "password": "test-only"}
    assert client.post("/api/login", json=credentials).status_code == 200


def upload(client, *items):
    return client.post("/api/files", files=[("files", item) for item in items])


def test_upload_metadata_and_public_listing(client, tmp_path):
    login(client, "alice", "uploader")
    before = int(time())
    response = upload(client, ("报告 1.txt", b"abc"), ("报告 1.txt", b""), ("data.bin", b"\xff\x00"))
    assert response.status_code == 201, response.text
    rows = response.json()
    assert [row["size"] for row in rows] == [3, 0, 2]
    assert [row["name"] for row in rows] == ["报告 1.txt", "报告 1.txt", "data.bin"]
    assert len({row["id"] for row in rows}) == 3
    for row in rows:
        assert set(row) == {"id", "name", "size", "uploaded_by", "uploaded_at"}
        assert row["uploaded_by"] == "alice"
        assert before <= row["uploaded_at"] <= int(time())
    paths = list((tmp_path / "uploads").iterdir())
    assert {p.read_bytes() for p in paths} == {b"abc", b"", b"\xff\x00"}
    assert all(p.name not in {"报告 1.txt", "data.bin"} for p in paths)
    client.post("/api/logout")
    assert client.get("/api/files").json() == rows[::-1]


def test_guest_and_regular_user_cannot_write(client):
    client.post("/api/login/guest", json={})
    assert client.get("/api/files").json() == []
    assert upload(client, ("test", b"a")).status_code == 401
    assert client.delete("/api/files/1").status_code == 401
    login(client, "alice", "user")
    assert upload(client, ("test", b"a")).status_code == 403
    assert client.delete("/api/files/1").status_code == 403
    assert not files.upload_directory().exists()


def test_owner_and_admin_removal_keeps_audit_history(client):
    login(client, "alice", "uploader")
    own, other = upload(client, ("same.txt", b"one"), ("same.txt", b"two")).json()
    own_url = f"/api/files/{own['id']}"
    other_url = f"/api/files/{other['id']}"
    assert client.delete(own_url).status_code == 204
    assert client.delete(own_url).status_code == 404
    assert [p.read_bytes() for p in files.upload_directory().iterdir()] == [b"two"]
    login(client, "bob", "uploader")
    assert client.delete(other_url).status_code == 403
    assert client.get("/api/files").json() == [other]

    login(client, "charlie", "admin")
    assert client.delete(other_url).status_code == 204
    assert client.get("/api/files").json() == []
    assert not list(files.upload_directory().iterdir())
    with connection() as db:
        records = db.execute(
            "SELECT uploaded_by, deleted_by, deleted_at >= uploaded_at "
            "FROM uploaded_files ORDER BY id"
        ).fetchall()
    assert records == [("alice", "alice", 1), ("alice", "charlie", 1)]
    assert upload(client, ("admin.txt", b"text")).status_code == 201


def test_role_changes_are_effective_without_relogin(client):
    login(client, "alice", "uploader")
    (row,) = upload(client, ("example", b"text")).json()
    with connection() as db:
        db.execute("UPDATE users SET role = 'user' WHERE username = 'alice'")
    assert client.delete(f"/api/files/{row['id']}").status_code == 403
    assert upload(client, ("new", b"data")).status_code == 403


def test_limits_and_invalid_names_leave_no_partial_uploads(client):
    login(client, "alice", "uploader")
    assert client.post("/api/files", files={"other": ("b", b"2")}).status_code == 422
    assert client.post("/api/files", json={}).status_code == 415
    assert client.delete(f"/api/files/{2**63}").status_code == 422
    assert upload(client, ("a", b"1"), ("subdir/b", b"2")).status_code == 422
    assert upload(client, ("big", b"x" * 1024**2), ("b", b"y")).status_code == 413
    assert upload(client, *[("test", b"text")] * 5).status_code == 400
    assert client.get("/api/files").json() == []
    assert not list(files.upload_directory().glob("*"))


def test_storage_failure_does_not_change_directory(client, monkeypatch):
    login(client, "alice", "uploader")
    (row,) = upload(client, ("keep.txt", b"text")).json()

    def fail(*args, **kwargs):
        raise OSError("disk error")

    monkeypatch.setattr(files.shutil, "copyfileobj", fail)
    assert upload(client, ("incomplete", b"text")).status_code == 500
    assert len(list(files.upload_directory().iterdir())) == 1
    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", fail)
        assert client.delete(f"/api/files/{row['id']}").status_code == 500
    assert client.get("/api/files").json() == [row]


def test_browser_writes_require_trusted_origin(client):
    login(client, "alice", "admin")
    headers = {"Origin": "https://untrusted.example"}
    assert client.post("/api/files", headers=headers).status_code == 403
    assert client.delete("/api/files/1", headers=headers).status_code == 403


def test_failed_second_insert_rolls_back_metadata_and_storage(client):
    login(client, "alice", "uploader")
    with connection() as db:
        db.execute("""
            CREATE TRIGGER fail_second_insert BEFORE INSERT ON uploaded_files
            WHEN NEW.name = 'second'
            BEGIN
                SELECT RAISE(ABORT, 'simulated failure');
            END
        """)
    with pytest.raises(sqlite3.IntegrityError, match="simulated failure"):
        upload(client, ("first", b"data"), ("second", b"more"))
    assert client.get("/api/files").json() == []
    assert not list(files.upload_directory().iterdir())


def test_metadata_and_storage_survive_reinitialization(client):
    login(client, "alice", "uploader")
    keep, delete = upload(client, ("one", b"keep"), ("two", b"delete")).json()
    assert client.delete(f"/api/files/{delete['id']}").status_code == 204
    files.initialize()
    assert client.get("/api/files").json() == [keep]
    assert [file.read_bytes() for file in files.upload_directory().iterdir()] == [b"keep"]
    with connection() as db:
        assert db.execute("SELECT COUNT(*) FROM uploaded_files").fetchone() == (2,)
