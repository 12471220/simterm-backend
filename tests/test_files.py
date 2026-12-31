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
        assert set(row) == {"id", "name", "size", "uploaded_by", "uploaded_at", "is_lock"}
        assert row["is_lock"] is False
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


def test_uploader_regular_user_and_guest_cannot_download_lock_or_remove(client):
    login(client, "alice", "uploader")
    (row,) = upload(client, ("test.txt", b"one")).json()
    url = f"/api/files/{row['id']}"

    def denied(status):
        assert client.get(url + "/download").status_code == status
        for value in (True, False):
            assert client.put(url + "/lock", json={"is_lock": value}).status_code == status
        assert client.delete(url).status_code == status
        assert client.get("/api/files").json() == [row]

    denied(403)
    login(client, "bob", "user")
    denied(403)
    client.post("/api/login/guest", json={})
    denied(401)
    assert [p.read_bytes() for p in files.upload_directory().iterdir()] == [b"one"]


def test_downloader_can_only_download_unlocked_files(client):
    login(client, "alice", "admin")
    first, second = upload(client, ("same.txt", b"one"), ("same.txt", b"two")).json()
    url = f"/api/files/{first['id']}"
    locked = f"/api/files/{second['id']}"
    assert client.put(locked + "/lock", json={"is_lock": True}).status_code == 204

    login(client, "bob", "downloader")
    assert client.get(url + "/download").content == b"one"
    denied = client.get(locked + "/download")
    assert denied.status_code == 403
    assert denied.json() == {"detail": "File is locked"}
    assert upload(client, ("new.txt", b"new")).status_code == 403
    assert client.put(url + "/lock", json={"is_lock": True}).status_code == 403
    assert client.put(locked + "/lock", json={"is_lock": False}).status_code == 403
    assert client.delete(url).status_code == 403
    assert client.get("/api/files").json() == [{**second, "is_lock": True}, first]
    assert {p.read_bytes() for p in files.upload_directory().iterdir()} == {b"one", b"two"}


def test_lock_download_and_admin_removal_keep_audit_history(client):
    login(client, "alice", "uploader")
    data = b"\xff\x00" * 200_000
    first, second = upload(client, ("报告 1.txt", data), ("报告 1.txt", b"")).json()
    url = f"/api/files/{first['id']}"

    login(client, "charlie", "admin")
    for _ in range(2):
        assert client.put(url + "/lock", json={"is_lock": True}).status_code == 204
    files.initialize()
    assert client.get("/api/files").json() == [second, {**first, "is_lock": True}]
    for response in [client.get(url + "/download"), client.delete(url)]:
        assert response.status_code == 403
        assert response.json()["detail"] == "File is locked"
    assert {p.read_bytes() for p in files.upload_directory().iterdir()} == {data, b""}
    empty = client.get(f"/api/files/{second['id']}/download")
    assert empty.status_code == 200 and empty.content == b""
    with connection() as db:
        assert db.execute("SELECT deleted_by, deleted_at FROM uploaded_files").fetchall() == [
            (None, None), (None, None)
        ]

    assert client.put(url + "/lock", json={"is_lock": False}).status_code == 204
    response = client.get(url + "/download")
    assert response.status_code == 200
    assert response.content == data
    assert response.headers["content-type"] == "application/octet-stream"
    assert response.headers["content-disposition"] == (
        "attachment; filename*=UTF-8''%E6%8A%A5%E5%91%8A%201.txt"
    )
    assert response.headers["cache-control"] == "no-store"
    assert client.delete(url).status_code == 204
    assert client.delete(url).status_code == 404
    assert client.get(url + "/download").status_code == 404
    assert client.put(url + "/lock", json={"is_lock": True}).status_code == 404
    assert client.get("/api/files").json() == [second]
    assert [p.read_bytes() for p in files.upload_directory().iterdir()] == [b""]
    with connection() as db:
        records = db.execute(
            "SELECT uploaded_by, deleted_by, deleted_at >= uploaded_at "
            "FROM uploaded_files ORDER BY id"
        ).fetchall()
    assert records == [("alice", "charlie", 1), ("alice", None, None)]
    assert upload(client, ("admin.txt", b"text")).status_code == 201


def test_role_changes_are_effective_without_relogin(client):
    login(client, "alice", "admin")
    (row,) = upload(client, ("example", b"text")).json()
    users.change_role("alice", "admin", actor="alice", grant=False)
    assert client.get("/api/me").json() == {"id": "alice", "roles": []}
    assert client.delete(f"/api/files/{row['id']}").status_code == 403
    assert client.get(f"/api/files/{row['id']}/download").status_code == 403
    assert client.put(f"/api/files/{row['id']}/lock", json={"is_lock": True}).status_code == 403
    assert upload(client, ("new", b"data")).status_code == 403


def test_limits_and_invalid_names_leave_no_partial_uploads(client):
    login(client, "alice", "uploader")
    assert client.post("/api/files", files={"other": ("b", b"2")}).status_code == 422
    assert client.post("/api/files", json={}).status_code == 415
    assert upload(client, ("a", b"1"), ("subdir/b", b"2")).status_code == 422
    assert upload(client, ("big", b"x" * 1024**2), ("b", b"y")).status_code == 413
    assert upload(client, *[("test", b"text")] * 5).status_code == 400
    assert client.get("/api/files").json() == []
    assert not list(files.upload_directory().glob("*"))


def test_storage_failure_does_not_change_directory(client, monkeypatch):
    login(client, "alice", "admin")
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
    assert client.put("/api/files/1/lock", headers=headers, json={"is_lock": True}).status_code == 403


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
    login(client, "alice", "admin")
    keep, delete = upload(client, ("one", b"keep"), ("two", b"delete")).json()
    assert client.delete(f"/api/files/{delete['id']}").status_code == 204
    # Recreate the previous schema with both live and deleted records.
    with connection() as db:
        db.execute("ALTER TABLE uploaded_files DROP COLUMN is_lock")
        db.execute("PRAGMA user_version = 0")
    files.initialize()
    files.initialize()
    assert client.get("/api/files").json() == [keep]
    assert [file.read_bytes() for file in files.upload_directory().iterdir()] == [b"keep"]
    with connection() as db:
        assert db.execute("SELECT COUNT(*) FROM uploaded_files").fetchone() == (2,)
        assert db.execute("SELECT is_lock FROM uploaded_files").fetchall() == [(0,), (0,)]


def test_invalid_file_operations_and_missing_storage(client):
    login(client, "alice", "admin")
    (row,) = upload(client, ("one", b"text")).json()
    url = f"/api/files/{row['id']}"
    for body in [{}, {"is_lock": "false"}, {"is_lock": 2}]:
        assert client.put(url + "/lock", json=body).status_code == 422
    assert client.delete(f"/api/files/{2**63}").status_code == 422
    assert client.get("/api/files/0/download").status_code == 422
    assert client.put("/api/files/-1/lock", json={"is_lock": True}).status_code == 422
    next(files.upload_directory().iterdir()).unlink()
    assert client.get(url + "/download").status_code == 404
    assert client.get("/api/files").json() == [row]


def test_file_api_schema(client):
    assert client.get("/docs").status_code == 200
    schema = client.get("/openapi.json").json()
    paths = schema["paths"]
    assert "put" in paths["/api/files/{file_id}/lock"]
    download = paths["/api/files/{file_id}/download"]["get"]
    assert "application/octet-stream" in download["responses"]["200"]["content"]
    info = schema["components"]["schemas"]["FileInfo"]
    assert info["properties"]["is_lock"]["type"] == "boolean"
