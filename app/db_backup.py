"""Backups of the database: one every night, one before each update of its tables, and going back to one of them.

They lie in /data/database-backups and hold what Programarr keeps in its database: settings and keys, linked sets,
corrections, exclusions, flows and collections. Poster files are not part of it.

SQLite makes the backup itself over a connection of its own, so the app goes on working. A backup is checked before it
counts, and older ones only go once a new one is there. The folder can be a mount of its own.
"""
from __future__ import annotations

import asyncio
import contextlib
import filecmp
import logging
import os
import re
import shutil
import sqlite3
import struct
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from datetime import time as clock
from pathlib import Path

from . import config, db, jobs, lifecycle, notify, settings
from .flows import store as flow_store
from .posters import tasks as poster_tasks
from .util import event

log = logging.getLogger("programarr.database")

NIGHTLY, MANUAL, BEFORE_RESTORE, BEFORE_UPDATE = "nightly", "manual", "before-restore", "before-update"
KEEP = {NIGHTLY: 7, MANUAL: 3, BEFORE_RESTORE: 3, BEFORE_UPDATE: 5}
HOUR = 3  # the nightly backup is due from this hour on, in the container's time
RETRY_SECONDS = 3600  # after one that failed
WAIT_SECONDS = 30  # for the requests under way, before the database is swapped
JOB = "database_backup"
STAMP = "%Y-%m-%d-%H%M%S"
NAME = re.compile(rf"programarr-(\d{{4}}-\d{{2}}-\d{{2}}-\d{{6}})-({'|'.join(KEEP)})\.db")
# These stay as they are now: MediUX takes each refresh token only once, Radarr, Sonarr and Plex know today's webhook
# address, and tonight's backup is there.
CURRENT = ("mediux_account", "hook_token", "last_database_backup")

_lock = asyncio.Lock()  # one backup or restore at a time
_restoring: set[asyncio.Task] = set()
_retry_at = 0.0
_reported: date | None = None  # the night whose failed backup was reported


class BackupError(Exception):
    """A backup that cannot be made or used; the message is for the user."""


@dataclass(frozen=True)
class Backup:
    path: Path
    kind: str
    made: datetime  # the container's time
    size: int
    schema: int | None  # None: not a SQLite database

    @property
    def problem(self) -> str | None:
        """Why this version cannot go back to it."""
        if not self.schema:
            return "Not readable"
        if self.schema > db.SCHEMA_VERSION:
            return "Made by a newer version of Programarr"
        return None


def root() -> Path:
    return config.DATA_DIR / "database-backups"


def _live() -> Path:
    return config.DATA_DIR / "programarr.db"


def reset() -> None:
    """A new start of the app: nothing is under way, and drafts left by one that was cut off go."""
    global _lock, _retry_at, _reported
    _lock, _retry_at, _reported = asyncio.Lock(), 0.0, None
    for draft in (*config.DATA_DIR.glob(".programarr.db.*"), *root().glob(".programarr-*")):
        with contextlib.suppress(OSError):
            draft.unlink()


# -- files -------------------------------------------------------------------------------------------
def _reason(exc: BaseException) -> str:
    return (exc.strerror if isinstance(exc, OSError) else None) or str(exc) or exc.__class__.__name__


def _beside(path: Path, suffix: str) -> Path:
    return path.with_name(path.name + suffix)


def _discard(path: Path) -> None:
    for suffix in ("", "-journal", "-wal", "-shm"):
        with contextlib.suppress(OSError):
            _beside(path, suffix).unlink(missing_ok=True)


def _blank(path: Path) -> None:
    """An empty file that only its owner can read, before anything is in it: the database holds every key."""
    path.unlink(missing_ok=True)
    os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))


def _flush(path: Path) -> None:
    with open(path, "rb+") as file:
        os.fsync(file.fileno())


def _copy(source: Path, target: Path) -> None:
    """A file nobody writes to, copied whole or not at all, also to another file system."""
    draft = target.with_name(f".{target.name}.tmp")
    try:
        _blank(draft)
        shutil.copyfile(source, draft)
        _flush(draft)
        os.replace(draft, target)
    finally:
        _discard(draft)


def _log_of(live: Path) -> Path | None:
    """What SQLite has not written back into the database: it was cut off, is damaged, or another program uses it."""
    wal = _beside(live, "-wal")
    return wal if wal.exists() and wal.stat().st_size else None


def _keep(live: Path, kind: str) -> Path:
    """The database as it is, while nobody works in it: also a damaged one, or one from a newer version."""
    kept = _new_path(kind)
    try:
        if wal := _log_of(live):
            _copy(wal, _beside(kept, "-wal"))
        _copy(live, kept)
    except OSError:
        _discard(kept)
        raise
    return kept


def _new_path(kind: str) -> Path:
    """For a backup made now. It is always the newest of its kind, also after the clock was wrong: the oldest ones go."""
    root().mkdir(parents=True, exist_ok=True, mode=0o700)  # for its owner only, like the files
    made = max([datetime.now(), *(made + timedelta(seconds=1) for made, _, _ in _files(kind)[:1])])
    return root() / f"programarr-{made:{STAMP}}-{kind}.db"


def _files(kind: str | None = None) -> list[tuple[datetime, str, Path]]:
    """Time, kind and path of the backups, the newest first. Other files in the folder are left alone."""
    found = []
    for path in root().glob("programarr-*.db"):
        match = NAME.fullmatch(path.name)
        if match and kind in (None, match[2]):
            with contextlib.suppress(ValueError):  # a date that does not exist
                found.append((datetime.strptime(match[1], STAMP), match[2], path))
    return sorted(found, reverse=True)


def _schema(path: Path) -> int | None:
    """PRAGMA user_version, read from the header without opening the database. A log beside it can have another one."""
    if _log_of(path):
        return db.version(path)
    with open(path, "rb") as file:
        header = file.read(100)
    if len(header) < 100 or not header.startswith(b"SQLite format 3\0"):
        return None
    return struct.unpack(">I", header[60:64])[0]


def listing() -> list[Backup]:
    """The backups, the newest first. Reads the folder, so off the event loop."""
    found = []
    for made, kind, path in _files():
        with contextlib.suppress(OSError):  # gone meanwhile, or not ours to read
            found.append(Backup(path, kind, made, path.stat().st_size, _schema(path)))
    return found


# -- making one --------------------------------------------------------------------------------------
async def _in_thread(work: Callable, *args):
    """File work off the event loop. A thread cannot be stopped, so when cancelled this waits for its end."""
    task = asyncio.create_task(asyncio.to_thread(work, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.gather(task, return_exceptions=True)
        raise


def _examine(conn: sqlite3.Connection) -> None:
    found = [str(row[0]) for row in conn.execute("PRAGMA quick_check(3)")]
    if found != ["ok"]:
        raise BackupError(f"The database is damaged: {'; '.join(found)[:200]}")


def _make(source: Path, kind: str) -> Path:
    """A consistent and checked copy of the database in use; afterwards the oldest of its kind goes."""
    draft = source.with_name(f".{source.name}.backup")  # here and not in the folder: a network share may not lock files
    try:
        if shutil.disk_usage(source.parent).free < 2 * source.stat().st_size:  # the database needs room to work
            raise BackupError("Not enough free space")
        _blank(draft)
        with contextlib.closing(sqlite3.connect(f"{source.as_uri()}?mode=ro", uri=True, timeout=30)) as live, \
                contextlib.closing(sqlite3.connect(draft)) as copy:
            live.backup(copy)
            copy.execute("PRAGMA journal_mode=DELETE")  # one file, nothing beside it
            _examine(copy)
        target = _new_path(kind)
        _copy(draft, target)
    except (sqlite3.Error, OSError) as exc:
        raise BackupError(_reason(exc)) from exc
    finally:
        _discard(draft)
    _prune(kind)
    return target


def _prune(kind: str) -> None:
    for _, _, path in _files(kind)[KEEP[kind]:]:
        _discard(path)


def before_update() -> None:
    """Keeps the database before a new version changes its tables: the only way back from that. Without this backup
    there is no update. One that failed can be tried many times, so a database that did not change is kept once."""
    _adopt()
    live = _live()
    schema = db.version(live)
    if not schema or schema >= db.SCHEMA_VERSION:
        return  # no update, or a database this version cannot use, which then stays exactly as it is
    with contextlib.suppress(sqlite3.Error), contextlib.closing(sqlite3.connect(live)) as conn:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()  # the last start may have been cut off, its update too
    try:
        newest = next((path for _, _, path in _files(BEFORE_UPDATE)), None)
        if newest is None or _log_of(live) or not filecmp.cmp(live, newest, shallow=False):
            _keep(live, BEFORE_UPDATE)
            _prune(BEFORE_UPDATE)
    except OSError as exc:
        raise db.Unusable(f"The database needs an update, and no backup could be made before: {_reason(exc)}.") from exc


def _adopt() -> None:
    """Up to 0.1.5 these backups lay beside the database, one per version, as programarr-pre-v21.db."""
    for path in config.DATA_DIR.glob("programarr-pre-v*.db"):
        with contextlib.suppress(OSError):
            root().mkdir(parents=True, exist_ok=True, mode=0o700)
            made = datetime.fromtimestamp(path.stat().st_mtime)
            while (target := root() / f"programarr-{made:{STAMP}}-{BEFORE_UPDATE}.db").exists():
                made += timedelta(seconds=1)
            _copy(path, target)
            path.unlink()


async def create(kind: str = MANUAL) -> Path:
    """Backs up the database as it is now. Raises BackupError, and then no older backup is gone."""
    async with _lock:
        return await _in_thread(_make, _live(), kind)


async def run(kind: str = MANUAL) -> dict:
    """The job. A nightly backup that fails is tried again after an hour and reported once a night."""
    global _retry_at, _reported
    try:
        target = await create(kind)
    except BackupError as exc:
        if kind == NIGHTLY:
            _retry_at = time.time() + RETRY_SECONDS
            if _reported != _night(time.time()):
                _reported = _night(time.time())
                await notify.send("error", "Database backup failed", str(exc), path="/settings/database")
        raise BackupError(f"Database backup failed: {exc}") from exc
    if kind == NIGHTLY:
        settings.set("last_database_backup", db.now())
    event("info", "database", f"Database backed up: {target.name}")
    return {"ok": True, "message": "Database backed up"}


# -- every night -------------------------------------------------------------------------------------
def _night(at: float) -> date:
    """The night a time belongs to: it goes from HOUR to HOUR."""
    return (datetime.fromtimestamp(at) - timedelta(hours=HOUR)).date()


def next_at(now: float) -> int:
    """When the next nightly backup is due. One that was missed while the app was off is due at once."""
    if _night(settings.get("last_database_backup")) != _night(now):
        return int(max(now, _retry_at))
    return int(datetime.combine(_night(now) + timedelta(days=1), clock(HOUR)).timestamp())


def tick(now: float) -> None:
    """From the scheduler."""
    if settings.get("setup_done") and next_at(now) <= now:
        jobs.runner.submit(JOB, "Back up database", run, NIGHTLY, lane="ui", dedupe=True)


# -- going back ----------------------------------------------------------------------------------------
def _prepare(source: Path, draft: Path) -> None:
    """The backup beside the database, checked and brought up to this version, ready to take its place."""
    _discard(draft)
    try:
        for suffix in ("", "-wal") if _beside(source, "-wal").exists() else ("",):
            _blank(_beside(draft, suffix))
            shutil.copyfile(_beside(source, suffix), _beside(draft, suffix))
        with contextlib.closing(sqlite3.connect(draft)) as conn:
            _examine(conn)
        with contextlib.closing(db.Database(draft)) as database:
            # The job that made this backup was still running in it.
            database.execute("DELETE FROM jobs WHERE kind=? AND status IN ('queued','running')", (JOB,))
            database.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()  # only the file itself takes the place
        _flush(draft)
    except (BackupError, sqlite3.Error, OSError, RuntimeError) as exc:
        raise BackupError(f"This backup cannot be used: {_reason(exc)}") from exc


def _stays() -> dict:
    """The settings that stay as they are now, as far as the database can be read."""
    if not db.problem:
        return {key: settings.get(key) for key in CURRENT}
    with contextlib.suppress(sqlite3.Error), \
            contextlib.closing(sqlite3.connect(f"{_live().as_uri()}?mode=ro", uri=True)) as conn:
        marks = ",".join("?" for _ in CURRENT)
        found = {key: db.loads(value) for key, value in
                 conn.execute(f"SELECT key, value FROM settings WHERE key IN ({marks})", CURRENT)}
        return {key: value for key, value in found.items() if isinstance(value, type(settings.DEFAULTS[key]))}
    return {}


def _swap(draft: Path, live: Path) -> Path:
    """Closes the database and puts the prepared one in its place. Returns where the one from before is kept."""
    if not db.problem:
        with contextlib.suppress(sqlite3.Error):  # damaged, which may be why the user goes back
            db.get().conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    db.close()
    kept = _keep(live, BEFORE_RESTORE)
    wal = _beside(live, "-wal")
    try:
        for suffix in ("-wal", "-shm"):  # beside the new file SQLite would take the old log for its own
            _beside(live, suffix).unlink(missing_ok=True)
        os.replace(draft, live)
    except OSError:
        if _beside(kept, "-wal").exists() and not wal.exists():
            _copy(_beside(kept, "-wal"), wal)  # the database stays where it is, so its log goes back beside it
        _discard(kept)
        raise
    return kept


def _swap_back(kept: Path, draft: Path, live: Path) -> None:
    """The database from before takes its place again."""
    db.close()
    _copy(kept, draft)
    for suffix in ("-wal", "-shm"):
        _beside(live, suffix).unlink(missing_ok=True)
    os.replace(draft, live)
    if _beside(kept, "-wal").exists():
        _copy(_beside(kept, "-wal"), _beside(live, "-wal"))
    _discard(kept)


async def _replace(draft: Path, live: Path) -> tuple[Path, dict]:
    """The app ends with one database and starts again with the prepared one. Returns where the one from before is
    kept, and what stays as it was in it."""
    await lifecycle.stop()
    # No await until the app works again: nothing may ask for the database in between.
    problem, current = db.problem, _stays()

    def as_before() -> None:
        if problem:  # the app goes on without a database
            db.close()
            db.problem = problem
        else:
            lifecycle.start()

    try:
        kept = _swap(draft, live)
    except OSError as exc:
        as_before()
        raise BackupError(f"Nothing restored: {_reason(exc)}") from exc
    try:
        lifecycle.start()
    except Exception as exc:
        log.exception("The restored database does not work")
        await lifecycle.stop()
        _swap_back(kept, draft, live)
        as_before()
        raise BackupError(f"Nothing restored: {_reason(exc)}") from exc
    return kept, current


async def _restore(backup: Backup) -> None:
    live = _live()
    draft = live.with_name(f".{live.name}.restore")
    async with _lock:
        try:
            await _in_thread(_prepare, backup.path, draft)
            async with lifecycle.requests.paused(WAIT_SECONDS):
                kept, current = await _replace(draft, live)
        except lifecycle.Busy as exc:
            raise BackupError("Nothing restored: another change is still running") from exc
        finally:
            _discard(draft)
        settings.update(current)
        flow_store.skip_missed(db.now())
        event("info", "database", f"Database restored from {backup.path.name}. The one from before: {kept.name}")
        _prune(BEFORE_RESTORE)
        if settings.get("setup_done") and settings.get("plex_url"):
            # First the folders: posters written since are recognised before anything else looks at them.
            jobs.runner.submit("folders", "Check folders", poster_tasks.check_folders, True, dedupe=True)
            jobs.runner.submit("sync", "Sync with Plex", poster_tasks.sync_and_process, dedupe=True)


async def restore(name: str) -> None:
    """Goes back to a backup; the database of now is kept as a backup of its own. Raises BackupError, and then the
    app goes on with the database it had."""
    backup = next((backup for backup in await asyncio.to_thread(listing) if backup.path.name == name), None)
    if backup is None:
        raise BackupError("Backup not found")
    if backup.problem:
        raise BackupError(f"This backup cannot be used: {backup.problem}")
    # A task of its own: closing the page must not leave the app without its database.
    task = asyncio.create_task(_restore(backup))
    _restoring.add(task)
    task.add_done_callback(_restoring.discard)
    await asyncio.shield(task)
