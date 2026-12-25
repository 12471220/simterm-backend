import os
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

_DEFAULT_DB = Path(__file__).resolve().parents[1] / "simterm.sqlite3"


@contextmanager
def connection() -> Iterator[sqlite3.Connection]:
    path = os.getenv("SIMTERM_DB_PATH", str(_DEFAULT_DB))
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("PRAGMA foreign_keys = ON")
        yield db
