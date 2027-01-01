"""Background jobs in three lanes (interactive, background, lists and flows) plus the scheduler."""
from __future__ import annotations

import asyncio
import contextvars
import logging
import time
from typing import Any, Awaitable, Callable

from . import db, settings
from .util import event

log = logging.getLogger("programarr.jobs")

_current_job: contextvars.ContextVar[int | None] = contextvars.ContextVar("programarr_job", default=None)

# Housekeeping (clean-up, exclusion sync with Radarr and Sonarr) runs this often.
MAINTENANCE_SECONDS = 6 * 3600


class Cancelled(Exception):
    pass


class Runner:
    def __init__(self) -> None:
        self.queues: dict[str, asyncio.Queue] = {}
        self.workers: list[asyncio.Task] = []
        self.cancel_requested: set[int] = set()
        self.tasks: set[asyncio.Task] = set()
        self.scheduler_task: asyncio.Task | None = None
        self.started = False
        self.last_maintenance = 0.0

    # -- lifecycle -------------------------------------------------------
    def start(self, scheduler: bool = True) -> None:
        if self.started:
            return
        self.started = True
        database = db.get()
        database.execute(
            "UPDATE jobs SET status='failed', message='Stopped by a restart', finished_at=? "
            "WHERE status IN ('queued','running')",
            (db.now(),),
        )
        for lane in ("ui", "bg", "flows"):
            self.queues[lane] = asyncio.Queue()
            self.workers.append(asyncio.create_task(self._worker(lane)))
        if scheduler:
            self.scheduler_task = asyncio.create_task(self._scheduler())

    async def stop(self) -> None:
        tasks = [*self.workers, *self.tasks, *([self.scheduler_task] if self.scheduler_task else [])]
        for task in tasks:
            task.cancel()
        for task in tasks:
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        self.workers.clear()
        self.cancel_requested.clear()
        self.last_maintenance = 0.0
        self.scheduler_task = None
        self.started = False

    # -- submitting --------------------------------------------------------
    def submit(self, kind: str, title: str, func: Callable[..., Awaitable[Any]], *args, lane: str = "bg",
               dedupe: bool = False, **kwargs) -> int:
        if not self.started:  # before the row: a job no worker takes must not wait as queued
            raise RuntimeError("Jobs are not running yet")
        queue = self.queues[lane]
        database = db.get()
        if dedupe:
            existing = database.one(
                "SELECT id FROM jobs WHERE kind=? AND status IN ('queued','running') ORDER BY id LIMIT 1", (kind,)
            )
            if existing:
                return existing["id"]
        cursor = database.execute(
            "INSERT INTO jobs (kind, title, status, created_at) VALUES (?,?, 'queued', ?)", (kind, title, db.now())
        )
        job_id = cursor.lastrowid
        queue.put_nowait((job_id, func, args, kwargs))
        return job_id

    def later(self, seconds: float, func: Callable[..., Awaitable[Any]], *args) -> None:
        async def run():
            await asyncio.sleep(seconds)
            try:
                await func(*args)
            except Exception as exc:  # noqa: BLE001
                log.warning("Follow-up failed: %s", exc)

        task = asyncio.create_task(run())
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    def cancel(self, job_id: int) -> None:
        """A queued job is skipped; a running one stops at its next progress step."""
        database = db.get()
        cursor = database.execute(
            "UPDATE jobs SET status='cancelled', finished_at=? WHERE id=? AND status='queued'", (db.now(), job_id)
        )
        if not cursor.rowcount and database.scalar("SELECT status FROM jobs WHERE id=?", (job_id,)) == "running":
            self.cancel_requested.add(job_id)

    # -- worker --------------------------------------------------------------
    async def _worker(self, lane: str) -> None:
        """Takes the lane's jobs one after the other; an error around a job (the database) ends only
        that job, never the lane."""
        queue = self.queues[lane]
        while True:
            job_id, func, args, kwargs = await queue.get()
            try:
                await self._run(job_id, func, args, kwargs)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.exception("Job %s failed (%s)", job_id, lane)
                try:
                    db.get().execute(
                        "UPDATE jobs SET status='failed', message=?, finished_at=? "
                        "WHERE id=? AND status IN ('queued','running')",
                        (str(exc)[:500], db.now(), job_id),
                    )
                    event("error", "job", f"Job failed: {exc}")
                except Exception:
                    log.exception("Could not record failure of job %s", job_id)
            finally:
                self.cancel_requested.discard(job_id)
                queue.task_done()

    async def _run(self, job_id: int, func, args, kwargs) -> None:
        database = db.get()
        token = _current_job.set(job_id)
        try:
            row = database.one("SELECT status FROM jobs WHERE id=?", (job_id,))
            if not row or row["status"] == "cancelled":
                return
            database.execute("UPDATE jobs SET status='running', started_at=? WHERE id=?", (db.now(), job_id))
            try:
                result = await func(*args, **kwargs)
                status = "cancelled" if job_id in self.cancel_requested else "done"
                database.execute(
                    "UPDATE jobs SET status=?, result=?, finished_at=? WHERE id=?",
                    (status, db.dumps(result) if result is not None else None, db.now(), job_id),
                )
            except Cancelled:
                database.execute(
                    "UPDATE jobs SET status='cancelled', message='Cancelled', finished_at=? WHERE id=?",
                    (db.now(), job_id),
                )
        finally:
            _current_job.reset(token)

    async def drain(self, timeout: float = 30.0) -> None:
        """Wait until all queued jobs are done (tests and the demo)."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            busy = db.get().scalar("SELECT COUNT(*) FROM jobs WHERE status IN ('queued','running')", (), 0)
            if not busy and not self.tasks:
                return
            await asyncio.sleep(0.05)
        raise TimeoutError("Jobs are still running")

    # -- scheduler -------------------------------------------------------------
    async def _scheduler(self) -> None:
        from . import db_backup
        from .collections import home
        from .flows import engine as flows  # late imports: tasks and flows depend on most modules
        from .overlays import engine as overlays
        from .posters import tasks

        await asyncio.sleep(5)
        while True:
            try:
                db_backup.tick(time.time())
            except Exception as exc:  # noqa: BLE001
                log.warning("Scheduler (database backup): %s", exc)
            try:
                flows.start_due(int(time.time()))
            except Exception as exc:  # noqa: BLE001
                log.warning("Scheduler (flows): %s", exc)
            try:
                if settings.get("setup_done") and settings.get("plex_url"):
                    home.tick(time.time())
            except Exception as exc:  # noqa: BLE001
                log.warning("Scheduler (Home): %s", exc)
            try:
                if settings.get("setup_done") and settings.get("plex_url"):
                    overlays.tick(time.time())
            except Exception as exc:  # noqa: BLE001
                log.warning("Scheduler (overlays): %s", exc)
            try:
                now = time.time()
                for kind in due(now):
                    if kind == "sync":
                        self.submit("sync", "Sync with Plex", tasks.sync_and_process, dedupe=True)
                    elif kind == "setcheck":
                        self.submit("setcheck", "Check linked sets", tasks.check_sets, dedupe=True)
                    elif kind == "folders":
                        self.submit("folders", "Check folders", tasks.check_folders, dedupe=True)
                if now - self.last_maintenance >= MAINTENANCE_SECONDS:
                    self.last_maintenance = now
                    self.submit("maintenance", "Housekeeping", tasks.maintenance, dedupe=True)
            except Exception as exc:  # noqa: BLE001
                log.warning("Scheduler: %s", exc)
            await asyncio.sleep(30)


runner = Runner()


REGULAR = (("sync", "Plex sync", "last_sync"), ("setcheck", "Set check", "last_set_check"),
           ("folders", "Folder check", "last_folder_check"))


def intervals() -> dict[str, int]:
    """Seconds between the regular jobs, 0 = off."""
    return {
        "sync": max(5, int(settings.get("poll_minutes") or 15)) * 60,
        "setcheck": max(1, int(settings.get("set_check_hours") or 24)) * 3600,
        # Every folder on the disks: rarely, a sync reads only the folders of titles that changed.
        "folders": max(0, int(settings.get("folder_check_hours") or 0)) * 3600,
    }


def _state(kind: str, every: int) -> str:
    if not every:
        return "off"
    # Set checks write posters for pending seasons: only with automation on.
    if kind == "setcheck" and not settings.get("automation"):
        return "paused"
    return "on"


def due(now: float) -> list[str]:
    """Which regular jobs are due (Plex sync, set check, folder check)."""
    if not (settings.get("setup_done") and settings.get("plex_url")):
        return []
    every = intervals()
    return [kind for kind, _, last in REGULAR
            if _state(kind, every[kind]) == "on" and now - (settings.get(last) or 0) >= every[kind]]


def schedule(now: float) -> list[dict]:
    """The regular jobs with their interval, last and next run (dashboard)."""
    ready = bool(settings.get("setup_done") and settings.get("plex_url"))
    every = intervals()
    rows = []
    for kind, label, last_key in REGULAR:
        last = int(settings.get(last_key) or 0)
        state = _state(kind, every[kind])
        rows.append({
            "key": kind,
            "label": label,
            "interval": every[kind] or None,
            "last": last or None,
            "next": max(int(now), last + every[kind]) if ready and state == "on" else None,
            "state": state,
        })
    return rows


def progress(done: int | None = None, total: int | None = None, message: str | None = None) -> None:
    job_id = _current_job.get()
    if job_id is None:
        return
    values: dict = {}
    if done is not None:
        values["done"] = done
    if total is not None:
        values["total"] = total
    if message is not None:
        values["message"] = message[:300]
    if values:
        db.get().update("jobs", "id", job_id, values)
    if job_id in runner.cancel_requested:
        raise Cancelled()
