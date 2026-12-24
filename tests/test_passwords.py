import sqlite3
from contextlib import closing

import pytest
from argon2 import Parameters, Type, extract_parameters

from app import users


@pytest.fixture
def database(tmp_path, monkeypatch):
    path = tmp_path / "users.sqlite3"
    monkeypatch.setenv("SIMTERM_DB_PATH", str(path))
    users.initialize()
    with closing(sqlite3.connect(path)) as db:
        yield db


def test_password_parameters_and_random_salts(database):
    users.create_user("alice", "same test password")
    users.create_user("bob", "same test password")
    first, second = [row[0] for row in database.execute("SELECT password_hash FROM users")]
    assert first != second
    assert extract_parameters(first) == Parameters(
        type=Type.ID,
        version=19,
        memory_cost=65_536,
        time_cost=3,
        parallelism=4,
        salt_len=16,
        hash_len=32,
    )


def test_existing_hash_still_authenticates(database):
    # Generated with pwdlib 0.4.2's recommended settings before the change.
    old_hash = (
        "$argon2id$v=19$m=65536,t=3,p=4$Ua7BpwhEbHqA/Gfj93uPtg"
        "$1tnn/Pcqa8PUZdFl873wpDEO5QKeL4+Udhqd/BhEpcg"
    )
    with database:
        database.execute(
            "INSERT INTO users (username, password_hash) VALUES (?, ?)",
            ("existing", old_hash),
        )
    assert users.authenticate("existing", "example password for test") == "user"
