"""The app around its database: brought to life at the start, and again after a backup of the database came back."""
from __future__ import annotations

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


def start() -> None:
    """Open the database and forget everything that was read from another one."""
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


async def stop() -> None:
    mediux_account.reset()  # a sign-in waiting for approval ends with the app
    await jobs.runner.stop()
