import os
import shutil
import sqlite3
from contextlib import ExitStack
from pathlib import Path
from time import time
from typing import BinaryIO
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
    is_lock: bool


def upload_directory() -> Path:
    directory = Path(os.getenv("SIMTERM_UPLOAD_DIR") or "uploads").expanduser()
    return PROJECT_ROOT / directory


def initialize() -> None:
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""
            CREATE TABLE IF NOT EXISTS uploaded_files (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                storage_key TEXT NOT NULL UNIQUE,
                size INTEGER NOT NULL,
                uploaded_by TEXT NOT NULL REFERENCES users(username),
                uploaded_at INTEGER NOT NULL,
                is_lock INTEGER NOT NULL DEFAULT 0 CHECK (is_lock IN (0, 1)),
                deleted_by TEXT REFERENCES users(username),
                deleted_at INTEGER
            )
        """)
        columns = {row[1] for row in db.execute("PRAGMA table_info(uploaded_files)")}
        if "is_lock" not in columns:
            db.execute(
                "ALTER TABLE uploaded_files ADD COLUMN is_lock "
                "INTEGER NOT NULL DEFAULT 0 CHECK (is_lock IN (0, 1))"
            )


def list_files() -> list[FileInfo]:
    with connection() as db:
        db.row_factory = sqlite3.Row
        rows = db.execute("""
            SELECT id, name, size, uploaded_by, uploaded_at, is_lock
            FROM uploaded_files WHERE deleted_at IS NULL ORDER BY id DESC
        """)
        return [FileInfo(**row) for row in rows]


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
                        is_lock=False,
                    )
                )
        cleanup.pop_all()
    return result


def set_lock(file_id: int, is_lock: bool) -> None:
    with connection() as db:
        cursor = db.execute(
            "UPDATE uploaded_files SET is_lock = ? WHERE id = ? AND deleted_at IS NULL",
            (is_lock, file_id),
        )
        if not cursor.rowcount:
            raise HTTPException(404, "file not found")


def _unlocked_file(db: sqlite3.Connection, file_id: int) -> tuple[str, Path]:
    row = db.execute(
        "SELECT name, storage_key, is_lock FROM uploaded_files "
        "WHERE id = ? AND deleted_at IS NULL",
        (file_id,),
    ).fetchone()
    if row is None:
        raise HTTPException(404, "file not found")
    name, storage_key, is_lock = row
    if is_lock:
        raise HTTPException(403, "File is locked")
    return name, upload_directory() / storage_key


def open_download(file_id: int) -> tuple[str, BinaryIO]:
    # Serialize the check and open with lock changes and deletion, then stream without a DB lock.
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        name, path = _unlocked_file(db, file_id)
        return name, path.open("rb")


def remove(file_id: int, username: str) -> None:
    with connection() as db:
        db.execute("BEGIN IMMEDIATE")
        _, path = _unlocked_file(db, file_id)
        db.execute(
            "UPDATE uploaded_files SET deleted_by = ?, deleted_at = ? WHERE id = ?",
            (username, int(time()), file_id),
        )
        # A failed unlink raises before commit, so the record remains visible.
        path.unlink()
