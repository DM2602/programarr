"""Backups of the database: every night, on demand, and going back to one in the running app."""
import asyncio
import errno
import os
import re
import shutil
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
from pathlib import Path

import pytest

from app import db, db_backup, jobs, settings
from app.arr import library as arr_library
from app.db_backup import BEFORE_RESTORE, MANUAL, NIGHTLY, BackupError
from app.flows import engine as flow_engine
from app.flows import store as flow_store
from app.posters import binding, library
from app.posters.sources import mediux_account
from tests.test_web import client, run, setup_library, wait_job  # noqa: F401 - fixture and helpers

DAY = 86400


@pytest.fixture(autouse=True)
def fresh(world):
    db_backup.reset()
    settings.set("setup_done", True)


def names(kind: str | None = None) -> list[str]:
    return [path.name for _, _, path in db_backup._files(kind)]


def content(path, sql: str = "SELECT value FROM settings WHERE key='base_url'"):
    """Read by another program: nothing but this one file is needed."""
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro&immutable=1", uri=True)) as conn:
        return conn.execute(sql).fetchone()[0]


def at(text: str) -> float:
    return datetime.strptime(text, "%Y-%m-%d %H:%M").timestamp()


# -- making one --------------------------------------------------------------------------------------------
async def test_a_backup_is_whole_and_private():
    db.get().execute("PRAGMA wal_checkpoint(TRUNCATE)")
    settings.set("base_url", "https://in-the-log.example.ch")  # only in the write-ahead log so far
    path = await db_backup.create(MANUAL)
    assert content(path) == '"https://in-the-log.example.ch"'
    assert content(path, "PRAGMA quick_check") == "ok" and content(path, "PRAGMA user_version") == db.SCHEMA_VERSION
    assert [entry.name for entry in db_backup.root().iterdir()] == [path.name]  # no log and no draft beside it
    assert not list(db.get().path.parent.glob(".programarr*"))
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600 and db_backup.root().stat().st_mode & 0o777 == 0o700
    found = db_backup.listing()
    assert [(backup.kind, backup.size, backup.problem) for backup in found] == [(MANUAL, path.stat().st_size, None)]
    assert abs(found[0].made.timestamp() - time.time()) < 60


async def test_only_the_newest_of_each_kind_stay():
    first = await db_backup.create(MANUAL)
    for kind in (NIGHTLY, MANUAL, BEFORE_RESTORE):
        for day in range(1, 11):
            shutil.copyfile(first, first.with_name(f"programarr-2026-11-{day:02d}-030000-{kind}.db"))
    others = ["programarr-2026-11-01-030000-nightly.db.old", "programarr-2026-02-31-030000-nightly.db", "notes.txt"]
    for name in others:
        first.with_name(name).write_text("not ours")
    newest = await db_backup.create(NIGHTLY)
    assert names(NIGHTLY) == [newest.name] + [f"programarr-2026-11-{day:02d}-030000-nightly.db" for day in range(10, 4, -1)]
    assert len(names(MANUAL)) == 11 and len(names(BEFORE_RESTORE)) == 10
    await db_backup.create(MANUAL)
    assert len(names(MANUAL)) == 3 and len(names(NIGHTLY)) == 7
    assert all(first.with_name(name).read_text() == "not ours" for name in others)


async def test_a_new_backup_is_always_the_newest():
    """Also several in one second, or after the clock was ahead: otherwise the new one would be the first to go."""
    first, second, third = [(await db_backup.create(MANUAL)).name for _ in range(3)]
    assert names() == [third, second, first]
    db_backup._discard(db_backup.root() / second)
    fourth, fifth = [(await db_backup.create(MANUAL)).name for _ in range(2)]
    assert names() == [fifth, fourth, third]
    for day in range(1, 8):
        shutil.copyfile(db_backup.root() / third, db_backup.root() / f"programarr-2040-01-{day:02d}-030000-nightly.db")
    assert (await db_backup.create(NIGHTLY)).name == names(NIGHTLY)[0] == "programarr-2040-01-07-030001-nightly.db"


async def test_a_failed_backup_removes_nothing(monkeypatch):
    for _ in range(3):
        await db_backup.create(MANUAL)
    before = names()
    monkeypatch.setattr(shutil, "disk_usage", lambda path: shutil._ntuple_diskusage(10**9, 10**9, 1))
    with pytest.raises(BackupError, match="Not enough free space"):
        await db_backup.create(MANUAL)
    monkeypatch.undo()

    def full(source, target):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(shutil, "copyfile", full)
    with pytest.raises(BackupError, match="No space left on device"):
        await db_backup.create(MANUAL)
    assert names() == before and not list(db.get().path.parent.glob(".programarr*"))


async def test_a_damaged_database_does_not_push_out_good_backups():
    good = await db_backup.create(NIGHTLY)
    database = db.get()
    database.execute("CREATE TABLE filler (text TEXT)")
    database.conn.executemany("INSERT INTO filler VALUES (?)", [("x" * 900,) for _ in range(400)])
    database.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    root_page = database.scalar("SELECT rootpage FROM sqlite_master WHERE name='filler'")
    page = database.scalar("PRAGMA page_size")
    with open(database.path, "r+b") as file:
        file.seek((root_page - 1) * page)
        file.write(b"\x00" * page)
    with pytest.raises(BackupError, match="damaged|malformed"):
        await db_backup.create(NIGHTLY)
    assert names() == [good.name]


# -- every night -------------------------------------------------------------------------------------------
def test_when_the_next_one_is_due():
    settings.set("last_database_backup", int(at("2026-12-30 03:00")))
    assert db_backup.next_at(at("2026-12-30 03:01")) == at("2026-12-31 03:00")
    assert db_backup.next_at(at("2026-12-31 02:59")) == at("2026-12-31 03:00")
    assert db_backup.next_at(at("2026-12-31 03:00")) == at("2026-12-31 03:00")
    settings.set("last_database_backup", int(at("2026-12-31 03:00")))
    assert db_backup.next_at(at("2026-12-31 03:00")) == at("2027-01-01 03:00")
    # Off for some nights: one is made at the start, and the next one at its regular time.
    assert db_backup.next_at(at("2027-01-04 19:30")) == at("2027-01-04 19:30")
    settings.set("last_database_backup", int(at("2027-01-04 19:30")))
    assert db_backup.next_at(at("2027-01-04 23:00")) == at("2027-01-05 03:00")
    settings.set("last_database_backup", int(at("2027-01-05 01:00")))  # before three it still is the night before
    assert db_backup.next_at(at("2027-01-05 02:00")) == at("2027-01-05 03:00")
    settings.set("last_database_backup", int(at("2040-01-01 03:00")))  # the clock was ahead
    assert db_backup.next_at(at("2027-01-05 02:00")) == at("2027-01-05 02:00")


async def test_once_a_night(monkeypatch):
    jobs.runner.start(scheduler=False)
    try:
        settings.set("setup_done", False)
        db_backup.tick(time.time())
        assert not db.get().scalar("SELECT COUNT(*) FROM jobs")  # nothing to keep yet
        settings.set("setup_done", True)
        db_backup.tick(time.time())
        db_backup.tick(time.time())
        await jobs.runner.drain()
        db_backup.tick(time.time())
        await jobs.runner.drain()
        assert len(names(NIGHTLY)) == 1
        assert db.get().query("SELECT kind, status FROM jobs") == [{"kind": "database_backup", "status": "done"}]
        # One made by hand does not replace the nightly one.
        settings.set("last_database_backup", 0)
        await db_backup.run(MANUAL)
        assert db_backup.next_at(time.time()) <= time.time()
    finally:
        await jobs.runner.stop()


async def test_a_failed_night_is_reported_once_and_tried_again(world, monkeypatch):
    jobs.runner.start(scheduler=False)
    now = [time.mktime((*time.localtime()[:3], 12, 0, 0, 0, 0, -1))]  # noon: the next night is not within these hours
    monkeypatch.setattr(db_backup.time, "time", lambda: now[0])

    def denied(source, target):
        raise OSError(errno.EACCES, "Permission denied")

    monkeypatch.setattr(db_backup, "_copy", denied)

    async def tick(seconds: int) -> None:
        now[0] += seconds
        db_backup.tick(now[0])
        await jobs.runner.drain()

    try:
        await tick(0)
        await tick(30)
        assert db.get().scalar("SELECT COUNT(*) FROM jobs") == 1 and db_backup.next_at(now[0]) == int(now[0] - 30 + 3600)
        await tick(3600)
        assert [row["message"] for row in db.get().query("SELECT message FROM jobs")] == \
            ["Database backup failed: Permission denied"] * 2
        assert world.discord.titles() == ["Database backup failed"]
        monkeypatch.undo()
        now[0] += 3600
        db_backup.tick(now[0])
        await jobs.runner.drain()
        assert len(names(NIGHTLY)) == 1 and world.discord.titles() == ["Database backup failed"]
    finally:
        await jobs.runner.stop()


# -- going back ---------------------------------------------------------------------------------------------
def backups(client) -> list[dict]:  # noqa: F811
    return client.get("/api/database/backups").json()["backups"]


def restore(client, name: str, status: int = 200) -> dict:  # noqa: F811
    response = client.post("/api/database/restore", json={"name": name})
    assert response.status_code == status, response.text
    return response.json()


def kept_before(client) -> str:  # noqa: F811
    return next(row["name"] for row in backups(client) if row["kind"] == "before-restore")


def settled(client) -> None:  # noqa: F811
    """The folder check and the sync after going back."""
    for job in client.get("/api/status").json()["jobs"]:
        assert wait_job(client, job["id"])["status"] == "done"


def test_back_to_a_backup(world, client):  # noqa: F811
    show, movie = setup_library(world, client)
    found = client.get(f"/api/items/{show}/sets").json()["sets"][0]
    assert run(client, "POST", f"/api/items/{show}/bind", json={"token": found["token"]})["result"]["written"] == 3
    settings.set("base_url", "https://then.example.ch")
    flow = flow_store.create("Kept", schedule_text="every:6h")
    job = run(client, "POST", "/api/database/backups")
    assert job["status"] == "done" and job["result"]["message"] == "Database backed up"
    then = backups(client)[0]
    assert then["kind"] == "manual" and then["problem"] is None and then["bytes"] > 0

    # Everything the database holds changes.
    binding.unbind(show)
    flow_store.delete(flow)
    settings.set("base_url", "https://now.example.ch")
    arr_library._index["radarr"] = (time.time(), {})
    restore(client, then["name"])
    assert binding.get(show)["designer"] == "willtong93" and flow_store.get(flow)["name"] == "Kept"
    assert settings.get("base_url") == client.get("/api/settings").json()["values"]["base_url"] == "https://then.example.ch"
    assert not arr_library._index  # read for the other database
    settled(client)
    assert db.get().query("SELECT kind, status, message FROM jobs WHERE status NOT IN ('done')") == []
    assert [row["title"] for row in client.get("/api/overview").json()["jobs"]][:2] == ["Sync with Plex", "Check folders"]

    # The database of before is a backup as well, and going back to it works the same way.
    assert sorted(row["kind"] for row in backups(client)) == ["before-restore", "manual"]
    restore(client, kept_before(client))
    assert not binding.get(show) and not flow_store.get(flow)
    assert client.get("/api/settings").json()["values"]["base_url"] == "https://now.example.ch"
    settled(client)
    folder = db.get().path.parent
    assert not list(folder.glob(".programarr*")) and client.get("/health").json()["ok"]


def test_what_stays_as_it_is_now(world, client):  # noqa: F811
    """MediUX takes each refresh token once, and Radarr, Sonarr and Plex know the webhook address of today."""
    setup_library(world, client)
    settings.set("mediux_account", {"refresh_token": "used-up", "username": "then"})
    run(client, "POST", "/api/database/backups")
    settings.set("mediux_account", {"refresh_token": "current", "username": "now"})
    settings.set("last_database_backup", 1234)
    hooks = client.post("/api/settings/hook-token").json()
    restore(client, backups(client)[0]["name"])
    assert settings.get("mediux_account") == {"refresh_token": "current", "username": "now"}
    assert client.get("/api/settings").json()["hooks"] == hooks and settings.get("last_database_backup") == 1234
    with closing(sqlite3.connect(db.get().path)) as conn:  # saved, not only remembered
        assert "current" in conn.execute("SELECT value FROM settings WHERE key='mediux_account'").fetchone()[0]
    settled(client)


def test_flows_wait_for_their_next_time(world, client):  # noqa: F811
    setup_library(world, client)
    flow, now = flow_store.create("Regular", schedule_text="every:6h"), db.now()
    db.get().update("flows", "id", flow, {"next_run_at": now - 60})
    run(client, "POST", "/api/database/backups")
    restore(client, backups(client)[0]["name"])
    assert flow_store.due(db.now()) == [] and now < flow_store.get(flow)["next_run_at"] <= now + 6 * 3600 + 5
    settled(client)


def test_a_running_job_ends_with_the_database_it_works_in(world, client):  # noqa: F811
    setup_library(world, client)
    run(client, "POST", "/api/database/backups")
    started, ended = threading.Event(), threading.Event()

    async def endless():
        started.set()
        try:
            await asyncio.sleep(60)
        finally:
            ended.set()

    job = client.portal.call(lambda: jobs.runner.submit("flow", "Endless", endless, lane="flows"))
    assert started.wait(5)
    flow_engine._jobs[7] = job
    restore(client, backups(client)[0]["name"])
    assert ended.is_set() and not flow_engine.busy(7)
    settled(client)
    assert run(client, "POST", "/api/database/backups")["status"] == "done"  # the lanes work again
    # In the database of before the job was cut off, like by a restart.
    restore(client, kept_before(client))
    assert db.get().one("SELECT status, message FROM jobs WHERE title='Endless'") == \
        {"status": "failed", "message": "Stopped by a restart"}
    settled(client)


@pytest.mark.parametrize(("damage", "message"), [
    ("unknown", "Backup not found"), ("text", "Not readable"), ("newer", "Made by a newer version of Programarr"),
    ("pages", "damaged|malformed"), ("migration", "duplicate column|already exists"),
])
def test_an_unusable_backup_changes_nothing(world, client, damage, message):  # noqa: F811
    setup_library(world, client)
    settings.set("base_url", "https://then.example.ch")
    run(client, "POST", "/api/database/backups")
    settings.set("base_url", "https://now.example.ch")
    name = backups(client)[0]["name"]
    path = db_backup.root() / name
    if damage == "unknown":
        name = "../programarr.db"
    elif damage == "text":
        path.write_text("This is not a database. " * 20)
    elif damage == "pages":
        data = bytearray(path.read_bytes())
        data[4096 * 3:4096 * 8] = b"\x07" * 4096 * 5
        path.write_bytes(data)
    else:  # a version this app does not know, or one whose changes are in it already
        with closing(sqlite3.connect(path)) as conn:
            conn.execute(f"PRAGMA user_version={db.SCHEMA_VERSION + 1 if damage == 'newer' else db.SCHEMA_VERSION - 1}")
    database = db.get()
    detail = restore(client, name, status=400)["detail"]
    assert re.search(message, detail) and (damage == "unknown" or detail.startswith("This backup cannot be used: "))
    assert db.get() is database and len(backups(client)) == 1  # not even closed
    assert settings.get("base_url") == "https://now.example.ch" and not list(database.path.parent.glob(".programarr*"))
    if damage in ("text", "newer"):
        assert message == backups(client)[0]["problem"]


def version_17(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript("".join(getattr(db, f"SCHEMA_V{n}") for n in range(1, 18)) + "\nPRAGMA user_version=17;")
        conn.execute("INSERT INTO settings VALUES ('base_url', '\"https://v17.example.ch\"')")
        conn.commit()
    return path


def test_an_older_version_is_brought_up_to_date(world, client):  # noqa: F811
    path = version_17(db_backup.root() / "programarr-2026-11-20-030000-nightly.db")
    restore(client, path.name)
    assert db.get().scalar("PRAGMA user_version") == db.SCHEMA_VERSION and settings.get("base_url") == "https://v17.example.ch"
    assert content(path, "PRAGMA user_version") == 17  # the backup itself stays as it was


def test_what_takes_the_place_is_one_file(tmp_path, monkeypatch):
    """When SQLite cannot write the log back on closing it says nothing, and the log does not come along."""
    backup, draft, connect = version_17(tmp_path / "backup.db"), tmp_path / "draft.db", sqlite3.connect

    def leaves_its_log(*args, **kwargs) -> sqlite3.Connection:
        conn = connect(*args, **kwargs)
        conn.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, True)
        return conn

    monkeypatch.setattr(sqlite3, "connect", leaves_its_log)
    db_backup._prepare(backup, draft)
    assert content(draft, "PRAGMA user_version") == db.SCHEMA_VERSION


def test_back_out_when_the_restored_database_does_not_work(world, client, monkeypatch):  # noqa: F811
    setup_library(world, client)
    settings.set("base_url", "https://then.example.ch")
    run(client, "POST", "/api/database/backups")
    settings.set("base_url", "https://now.example.ch")
    recover = flow_store.recover

    def broken():
        if settings.get("base_url") == "https://then.example.ch":
            raise RuntimeError("no such table: flow_runs")
        recover()

    monkeypatch.setattr(flow_store, "recover", broken)
    assert "Nothing restored: no such table: flow_runs" in restore(client, backups(client)[0]["name"], status=400)["detail"]
    assert client.get("/api/settings").json()["values"]["base_url"] == "https://now.example.ch"
    assert [row["kind"] for row in backups(client)] == ["manual"] and not list(db.get().path.parent.glob(".programarr*"))
    assert run(client, "POST", "/api/database/backups")["status"] == "done"

    # The same when its place cannot be taken at all.
    def refuse(source, target):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(db_backup, "_copy", refuse)
    assert restore(client, backups(client)[0]["name"], status=400)["detail"] == "Nothing restored: No space left on device"
    monkeypatch.undo()
    assert client.get("/api/settings").json()["values"]["base_url"] == "https://now.example.ch"
    assert run(client, "POST", "/api/database/backups")["status"] == "done"


def test_nothing_is_lost_while_another_program_reads(world, client):  # noqa: F811
    """Then SQLite cannot write its log back into the database: it is kept beside the one from before."""
    setup_library(world, client)
    run(client, "POST", "/api/database/backups")
    db.get().execute("PRAGMA busy_timeout=50")
    with closing(sqlite3.connect(db.get().path)) as reader:
        reader.execute("BEGIN")
        reader.execute("SELECT COUNT(*) FROM settings").fetchone()
        settings.set("base_url", "https://in-the-log.example.ch")
        restore(client, backups(client)[0]["name"])
    assert settings.get("base_url") == ""
    settled(client)
    before = kept_before(client)
    assert (db_backup.root() / f"{before}-wal").exists()
    restore(client, before)
    assert settings.get("base_url") == "https://in-the-log.example.ch"
    settled(client)


def test_the_log_goes_back_when_the_swap_fails(world, client, monkeypatch):  # noqa: F811
    """The same, and then the database from the backup cannot take its place."""
    setup_library(world, client)
    run(client, "POST", "/api/database/backups")
    db.get().execute("PRAGMA busy_timeout=50")
    live, replace = db.get().path, os.replace

    def refuse(source, target):
        if target == live:
            raise OSError(errno.EIO, "Input/output error")
        replace(source, target)

    monkeypatch.setattr(os, "replace", refuse)
    with closing(sqlite3.connect(live)) as reader:
        reader.execute("BEGIN")
        reader.execute("SELECT COUNT(*) FROM settings").fetchone()
        settings.set("base_url", "https://in-the-log.example.ch")
        answer = restore(client, backups(client)[0]["name"], status=400)
    assert answer["detail"] == "Nothing restored: Input/output error"
    assert settings.get("base_url") == "https://in-the-log.example.ch"
    assert [row["kind"] for row in backups(client)] == ["manual"] and db.get().scalar("PRAGMA quick_check") == "ok"
    assert run(client, "POST", "/api/database/backups")["status"] == "done"


def test_a_backup_that_is_gone_meanwhile(world, client, monkeypatch):  # noqa: F811
    """Another backup can push it out while the restore waits for its turn."""
    setup_library(world, client)
    run(client, "POST", "/api/database/backups")
    found = db_backup.listing()
    monkeypatch.setattr(db_backup, "listing", lambda: found)
    found[0].path.unlink()
    answer = restore(client, found[0].path.name, status=400)
    assert answer["detail"] == "This backup cannot be used: No such file or directory"
    assert settings.get("plex_url") and not list(db.get().path.parent.glob(".programarr*"))


def test_requests_under_way_end_with_the_database_they_began_with(world, client, monkeypatch):  # noqa: F811
    """One that waits for Plex meanwhile would change the other database afterwards."""
    setup_library(world, client)
    run(client, "POST", "/api/database/backups")
    backup = backups(client)[0]["name"]
    waiting, goes_on = threading.Event(), threading.Event()

    async def slow(*args, **kwargs):
        waiting.set()
        while not goes_on.is_set():
            await asyncio.sleep(0.01)
        settings.set("base_url", "https://late.example.ch")

    monkeypatch.setattr(library, "refresh_libraries", slow)
    with ThreadPoolExecutor() as browser:
        try:
            slow_one = browser.submit(client.post, "/api/libraries/refresh")
            assert waiting.wait(5)
            monkeypatch.setattr(db_backup, "WAIT_SECONDS", 0.05)
            assert restore(client, backup, status=400)["detail"] == "Nothing restored: another change is still running"
            monkeypatch.setattr(db_backup, "WAIT_SECONDS", 5)
            restored = browser.submit(restore, client, backup)
            time.sleep(0.3)
            late = browser.submit(client.post, "/api/settings", json={"runs_keep_days": 77})
            time.sleep(0.1)
            assert not restored.done() and not late.done()  # for the slow one, and for the restore
        finally:
            goes_on.set()
        assert slow_one.result(5).status_code == late.result(5).status_code == 200 and restored.result(5)["ok"]
    assert settings.get("base_url") == "" and settings.get("runs_keep_days") == 77
    settled(client)
    assert content(db_backup.root() / kept_before(client)) == '"https://late.example.ch"'


def test_a_waiting_sign_in_ends(world, client):  # noqa: F811
    setup_library(world, client)
    run(client, "POST", "/api/database/backups")
    mediux_account._pending = {"user_code": "ABCD", "expires_at": time.time() + 600}
    restore(client, backups(client)[0]["name"])
    assert mediux_account._pending is None
    settled(client)


def test_dashboard_shows_the_nightly_backup(world, client):  # noqa: F811
    setup_library(world, client)
    row = next(row for row in client.get("/api/overview").json()["schedule"] if row["key"] == "database")
    assert row["label"] == "Database backup" and row["last"] is None and row["next"] <= time.time() + 1
    client.portal.call(db_backup.run, NIGHTLY)
    row = next(row for row in client.get("/api/overview").json()["schedule"] if row["key"] == "database")
    assert row["last"] and time.time() < row["next"] <= time.time() + DAY
    page = client.get("/api/database/backups").json()
    assert page["next"] == row["next"] and page["folder"] == str(db_backup.root()) and page["backups"][0]["kind"] == "nightly"
    assert page["keep"] == {"nightly": 7, "manual": 3, "before-restore": 3, "before-update": 5}
