"""The app around its database: brought to life at the start, and again after a backup of the database came back."""
from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from . import config, db, jobs, settings
from .arr import library as arr_library
from .flows import engine as flow_engine
from .flows import store as flow_store
from .lists import runs
from .posters import backup as poster_backup
from .posters import refsign
from .posters import tasks as poster_tasks
from .posters.sources import mediux, mediux_account
from .web import auth, hooks

log = logging.getLogger("programarr")


class Busy(Exception):
    """Requests that were under way did not end in time."""


class Requests:
    """The API requests under way. One that waits for Plex while the database is swapped would go on with the other
    database and change a row there that has the same number. So they end first, and new ones wait."""

    def __init__(self) -> None:
        self.count = 0
        self.open, self.idle = asyncio.Event(), asyncio.Event()
        self.open.set()
        self.idle.set()

    @asynccontextmanager
    async def one(self) -> AsyncIterator[None]:
        while not self.open.is_set():
            await self.open.wait()
        self.count += 1
        self.idle.clear()
        try:
            yield
        finally:
            self.count -= 1
            if not self.count:
                self.idle.set()

    @asynccontextmanager
    async def paused(self, seconds: float) -> AsyncIterator[None]:
        """Raises Busy when those under way take longer than this."""
        self.open.clear()
        try:
            try:
                await asyncio.wait_for(self.idle.wait(), seconds)
            except TimeoutError as exc:
                raise Busy from exc
            yield
        finally:
            self.open.set()


requests = Requests()


async def begin() -> None:
    """The start of the process. With a database that cannot be used, the app runs without one: then it only offers
    the backups, and starts for real with the one the user restores."""
    try:
        start()
    except Exception as exc:
        log.exception("The database cannot be used")
        await stop()
        db.close()
        db.problem = str(exc) if isinstance(exc, db.Unusable) else f"The database cannot be opened: {exc or type(exc).__name__}."


def start() -> None:
    """Open the database and forget everything that was read from another one."""
    from . import db_backup  # it starts the app again itself

    db_backup.before_update()
    db.init(config.DATA_DIR / "programarr.db")
    settings.reset_cache()
    refsign.reset()
    auth.reset_rate_limit()
    hooks.reset()
    mediux.reset()
    mediux_account.reset()
    arr_library.reset()
    poster_backup.forget_stats()
    flow_engine.reset()
    runs.recover()
    flow_store.recover()
    jobs.runner.start(scheduler=config.SCHEDULER)
    if config.SCHEDULER:
        jobs.runner.later(20, poster_tasks.refresh_mediux)  # names renamed at MediUX' move, followed designers
    db.problem = None


async def stop() -> None:
    mediux_account.reset()  # a sign-in waiting for approval ends with the app
    await jobs.runner.stop()
