"""A database that cannot be used: the app starts all the same, and offers its backups. And the backup that is made
before each update of the database."""
import asyncio
import errno
import os
import shutil
import sqlite3
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from app import config, db, db_backup, settings
from app.db_backup import BEFORE_RESTORE, BEFORE_UPDATE, KEEP, MANUAL
from app.flows import store as flow_store

NEWER = db.SCHEMA_VERSION + 1
NO_DATABASE = "Programarr has no database it can use. Restore a backup."


@pytest.fixture(autouse=True)
def then_and_now(world):
    """A backup from then, and a database that has changed since."""
    settings.update({"setup_done": True, "base_url": "https://then.example.ch"})
    asyncio.run(db_backup.create(MANUAL))
    settings.set("base_url", "https://now.example.ch")
    yield
    config.APP_PASSWORD = ""
    db.problem = None


def app() -> TestClient:
    from app.main import create_app  # here, as it reads the data folder that the fixture sets

    return TestClient(create_app(), headers={"X-Programarr": "1"})


def change(*statements: str) -> None:
    """While the app is off."""
    db.close()
    with closing(sqlite3.connect(db_backup._live())) as conn:
        for statement in statements:
            conn.execute(statement)
        conn.commit()


def cut_off(statement: str) -> None:
    """The app was killed right after this, so it is only in the log beside the database."""
    db.close()
    with closing(sqlite3.connect(db_backup._live())) as conn:
        conn.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, True)
        conn.execute(statement)
        conn.commit()


def of_kind(kind: str) -> list[db_backup.Backup]:
    return [backup for backup in db_backup.listing() if backup.kind == kind]


def content(path, sql: str = "SELECT value FROM settings WHERE key='base_url'"):
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro&immutable=1", uri=True)) as conn:
        return conn.execute(sql).fetchone()[0]


def page(client) -> dict:
    return client.get("/api/database/backups").json()


def restore(client, backup: db_backup.Backup, status: int = 200) -> dict:
    response = client.post("/api/database/restore", json={"name": backup.path.name})
    assert response.status_code == status, response.text
    return response.json()


# -- without a database ---------------------------------------------------------------------------------------
def test_a_newer_database_leaves_only_the_backups():
    settings.set("mediux_account", {"access": "a", "refresh": "only once"})
    change(f"PRAGMA user_version={NEWER}")
    with app() as client:
        assert client.get("/api/auth/state").json()["recovery"] is True
        assert page(client)["problem"] == ("The database comes from a newer version of Programarr "
                                           f"(schema {NEWER}, this version knows {db.SCHEMA_VERSION}).")
        assert page(client)["next"] is None and [row["kind"] for row in page(client)["backups"]] == ["manual"]
        health = client.get("/health")
        assert health.status_code == 200 and health.json()["ok"] is False
        for method, path in (("GET", "/api/status"), ("POST", "/api/database/backups"), ("POST", "/api/settings"),
                             ("POST", "/api/hooks/radarr"), ("GET", "/img/poster/1")):
            answer = client.request(method, path)
            assert (answer.status_code, answer.json()["detail"]) == (503, NO_DATABASE), path

        assert restore(client, of_kind(MANUAL)[0])["message"] == "Database restored"
        assert client.get("/api/auth/state").json()["recovery"] is False and client.get("/health").json()["ok"] is True
        assert client.get("/api/settings").json()["values"]["base_url"] == "https://then.example.ch"
        assert settings.get("mediux_account") == {"access": "a", "refresh": "only once"}  # MediUX knows only this one
        kept, = of_kind(BEFORE_RESTORE)
        assert kept.problem == "Made by a newer version of Programarr" and kept.schema == NEWER
        assert content(kept.path) == '"https://now.example.ch"'
    with app() as client:
        assert client.get("/api/auth/state").json()["recovery"] is False


def test_only_who_signs_in_gets_to_the_backups():
    config.APP_PASSWORD = "secret"  # pragma: allowlist secret
    change(f"PRAGMA user_version={NEWER}")
    with app() as client:
        name = of_kind(MANUAL)[0].path.name
        assert client.get("/api/database/backups").status_code == 401
        assert client.post("/api/database/restore", json={"name": name}).status_code == 401
        assert client.get("/api/auth/state").json()["signed_in"] is False
        assert client.post("/api/auth/login", json={"password": config.APP_PASSWORD}).json()["recovery"] is True
        restore(client, of_kind(MANUAL)[0])
        state = client.get("/api/auth/state").json()
        assert state["signed_in"] is True and state["recovery"] is False  # the same session goes on


def test_a_damaged_database():
    db.close()
    db_backup._live().write_bytes(b"not a database" * 100)
    with app() as client:
        assert page(client)["problem"] == "The database cannot be opened: file is not a database."
        restore(client, of_kind(MANUAL)[0])
        assert settings.get("base_url") == "https://then.example.ch"
        assert [backup.problem for backup in of_kind(BEFORE_RESTORE)] == ["Not readable"]


@pytest.mark.parametrize(("statement", "damaged", "problem", "kept"), [
    (f"PRAGMA user_version={NEWER}", False, "comes from a newer version", "Made by a newer version of Programarr"),
    ("UPDATE settings SET value='1' WHERE key='base_url'", True, "file is not a database", "Not readable"),
], ids=["newer", "damaged"])
def test_a_database_it_cannot_use_stays_as_it_is(statement, damaged, problem, kept):
    """The newer version goes on with it, or somebody repairs it. So this one changes neither the file nor its log."""
    live = db_backup._live()
    log = live.with_name(f"{live.name}-wal")
    cut_off(statement)
    if damaged:
        live.write_bytes(b"not a database" * 100)
    before = live.read_bytes(), log.read_bytes()
    assert before[1]
    with app() as client:
        assert problem in page(client)["problem"]
    assert (live.read_bytes(), log.read_bytes()) == before
    with app() as client:
        restore(client, of_kind(MANUAL)[0])
        assert [backup.problem for backup in of_kind(BEFORE_RESTORE)] == [kept]
        assert of_kind(BEFORE_RESTORE)[0].path.read_bytes() == before[0]


def test_a_restore_that_fails_leaves_everything_as_it_was(monkeypatch):
    change(f"PRAGMA user_version={NEWER}")
    backup = of_kind(MANUAL)[0]
    with app() as client:
        problem = page(client)["problem"]

        def still_waiting(answer: dict, text: str) -> None:
            assert text in answer["detail"] and page(client)["problem"] == problem
            assert client.get("/api/status").status_code == 503 and not of_kind(BEFORE_RESTORE)
            assert content(db_backup._live()) == '"https://now.example.ch"'
            assert content(db_backup._live(), "PRAGMA user_version") == NEWER

        with monkeypatch.context() as patch:  # the restored one opens, but the app does not work with it
            patch.setattr(flow_store, "recover", lambda: 1 / 0)
            still_waiting(restore(client, backup, status=400), "Nothing restored: division by zero")
        with monkeypatch.context() as patch:  # it cannot take its place
            patch.setattr(os, "replace", lambda *args: (_ for _ in ()).throw(OSError(errno.EIO, "Input/output error")))
            still_waiting(restore(client, backup, status=400), "Nothing restored: Input/output error")
        backup.path.write_bytes(b"nothing")
        still_waiting(restore(client, backup, status=400), "This backup cannot be used: Not readable")


# -- before an update -------------------------------------------------------------------------------------------
@pytest.fixture
def update(monkeypatch):
    """Starts the app as a version with one more change to the tables, and returns why it has no database, if so."""
    version = db.SCHEMA_VERSION

    def start(script: str = "CREATE TABLE IF NOT EXISTS later (a);") -> str | None:
        with monkeypatch.context() as patch:
            patch.setattr(db, f"SCHEMA_V{version}", script)
            with app() as client:
                return page(client)["problem"]

    return start


def old(*statements: str) -> None:
    change(f"PRAGMA user_version={db.SCHEMA_VERSION - 1}", *statements)


def test_each_update_keeps_the_database_of_before(update):
    for number in range(1, KEEP[BEFORE_UPDATE] + 2):  # the same step again and again, as after going back
        old(f"UPDATE settings SET value='\"{number}\"' WHERE key='base_url'")
        assert update() is None
        newest = of_kind(BEFORE_UPDATE)[0]
        assert (content(newest.path), newest.schema) == (f'"{number}"', db.SCHEMA_VERSION - 1)
        assert newest.path.stat().st_mode & 0o777 == 0o600
        with app() as client:  # no update, no backup
            assert page(client)["problem"] is None and of_kind(BEFORE_UPDATE)[0] == newest
    assert [content(backup.path) for backup in of_kind(BEFORE_UPDATE)] == [f'"{n}"' for n in (6, 5, 4, 3, 2)]


def test_what_is_only_in_the_log_is_kept_too(update):
    old()
    cut_off("UPDATE settings SET value='\"in the log\"' WHERE key='base_url'")
    assert content(db_backup._live()) == '"https://now.example.ch"'
    assert update() is None and settings.get("base_url") == "in the log"
    assert content(of_kind(BEFORE_UPDATE)[0].path) == '"in the log"'


def test_an_update_that_fails_changes_nothing(update):
    old()
    broken = "CREATE TABLE half (a); INSERT INTO nowhere VALUES (1);"
    versions = f"{db.SCHEMA_VERSION - 1} to {db.SCHEMA_VERSION}"
    for _ in range(2):  # starting it again makes no second backup of the same database
        assert update(broken) == f"The database could not be updated from schema {versions}: no such table: nowhere."
        assert len(of_kind(BEFORE_UPDATE)) == 1
        assert content(db_backup._live(), "SELECT COUNT(*) FROM sqlite_master WHERE name='half'") == 0
        assert content(db_backup._live(), "PRAGMA user_version") == db.SCHEMA_VERSION - 1
    assert update() is None and settings.get("base_url") == "https://now.example.ch"


def test_no_update_without_a_backup(update, monkeypatch):
    old()

    def full(source, target):
        raise OSError(errno.ENOSPC, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(shutil, "copyfile", full)
        assert update() == "The database needs an update, and no backup could be made before: No space left on device."
        assert content(db_backup._live(), "PRAGMA user_version") == db.SCHEMA_VERSION - 1 and not of_kind(BEFORE_UPDATE)
    assert update() is None and len(of_kind(BEFORE_UPDATE)) == 1


def test_backups_of_earlier_versions_move_to_the_others():
    db.close()
    for version in (20, 21):
        path = config.DATA_DIR / f"programarr-pre-v{version}.db"
        shutil.copyfile(of_kind(MANUAL)[0].path, path)
        with closing(sqlite3.connect(path)) as conn:
            conn.execute(f"PRAGMA user_version={version}")
        os.utime(path, (1_790_000_000, 1_790_000_000))  # the same second, as after copying the folder elsewhere
    with app() as client:
        assert page(client)["problem"] is None
        assert sorted(backup.schema for backup in of_kind(BEFORE_UPDATE)) == [20, 21]
        assert all(backup.path.stat().st_mode & 0o777 == 0o600 for backup in of_kind(BEFORE_UPDATE))
        assert not list(config.DATA_DIR.glob("programarr-pre-v*"))
