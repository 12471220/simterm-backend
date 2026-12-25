import os
import shutil
from contextlib import ExitStack
from pathlib import Path
from time import time
from uuid import uuid4

from fastapi import HTTPException, UploadFile
from pydantic import BaseModel

from . import PROJECT_ROOT
from .database import connection


class FileInfo(BaseModel):
    id: int
    name: str
    size: int
    uploaded_by: str
    uploaded_at: int


def upload_directory() -> Path:
    directory = Path(os.getenv("SIMTERM_UPLOAD_DIR") or "uploads").expanduser()
    return PROJECT_ROOT / directory


def initialize() -> None:
    with connection() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS uploaded_files (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                storage_key TEXT NOT NULL UNIQUE,
                size INTEGER NOT NULL,
                uploaded_by TEXT NOT NULL REFERENCES users(username),
                uploaded_at INTEGER NOT NULL,
                deleted_by TEXT REFERENCES users(username),
                deleted_at INTEGER
            )
        """)


def list_files() -> list[FileInfo]:
    with connection() as db:
        rows = db.execute("""
            SELECT id, name, size, uploaded_by, uploaded_at
            FROM uploaded_files WHERE deleted_at IS NULL ORDER BY id DESC
        """)
        return [
            FileInfo(id=key, name=name, size=size, uploaded_by=owner, uploaded_at=timestamp)
            for key, name, size, owner, timestamp in rows
        ]


def store(files: list[UploadFile], username: str) -> list[FileInfo]:
    root = upload_directory()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    records: list[tuple[str, str, int]] = []
    # Keep SQLite's write lock short. Discard the whole batch if any copy or insert fails.
    with ExitStack() as cleanup:
        for file in files:
            name = file.filename or ""
            if (
                not name.strip() or name in {".", ".."} or not name.isprintable()
                or "/" in name or "\\" in name or len(name.encode()) > 255
            ):
                raise HTTPException(422, "Invalid file name")
            storage_key = uuid4().hex
            path = root / storage_key
            with path.open("xb") as target:
                cleanup.callback(path.unlink, missing_ok=True)
                shutil.copyfileobj(file.file, target, length=1024 * 1024)
                records.append((name, storage_key, target.tell()))

        result = []
        timestamp = int(time())
        with connection() as db:
            for name, storage_key, size in records:
                cursor = db.execute(
                    "INSERT INTO uploaded_files (name, storage_key, size, uploaded_by, uploaded_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (name, storage_key, size, username, timestamp),
                )
                result.append(
                    FileInfo(
                        id=cursor.lastrowid,
                        name=name,
                        size=size,
                        uploaded_by=username,
                        uploaded_at=timestamp,
                    )
                )
        cleanup.pop_all()
    return result


def remove(file_id: int, username: str, *, admin: bool) -> None:
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT storage_key, uploaded_by FROM uploaded_files "
            "WHERE id = ? AND deleted_at IS NULL",
            (file_id,),
        ).fetchone()
        if row is None:
            raise HTTPException(404, "file not found")
        storage_key, owner = row
        if not admin and owner != username:
            raise HTTPException(403, "permission declined: you can only remove your own files")

        db.execute(
            "UPDATE uploaded_files SET deleted_by = ?, deleted_at = ? WHERE id = ?",
            (username, int(time()), file_id),
        )
        # A failed unlink raises before commit, so the record remains visible.
        (upload_directory() / storage_key).unlink()
