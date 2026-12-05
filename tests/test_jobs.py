"""The job runner: cancelling and stopping; locks per title or collection."""
import asyncio
import contextlib
import sqlite3

import pytest

from app import db, jobs
from app.util import KeyedLocks


async def test_cancelled_jobs_leave_nothing_behind(world, monkeypatch):
    runner = jobs.Runner()
    monkeypatch.setattr(jobs, "runner", runner)  # progress() asks the module's runner
    runner.start(scheduler=True)
    gate = asyncio.Event()

    async def blocking():
        await gate.wait()

    async def steps():
        for _ in range(200):
            jobs.progress(message="Working")
            await asyncio.sleep(0.01)

    async def never():
        raise AssertionError("ran although cancelled")

    first = runner.submit("first", "First", blocking)  # keeps the lane busy
    queued = runner.submit("queued", "Queued", never)
    await asyncio.sleep(0.05)
    runner.cancel(queued)
    gate.set()
    await runner.drain()
    assert db.get().scalar("SELECT status FROM jobs WHERE id=?", (queued,)) == "cancelled"
    assert db.get().scalar("SELECT status FROM jobs WHERE id=?", (first,)) == "done"
    runner.cancel(first)  # already done: nothing to remember
    assert runner.cancel_requested == set()

    running = runner.submit("steps", "Steps", steps)
    await asyncio.sleep(0.05)
    runner.cancel(running)
    await runner.drain()
    assert db.get().scalar("SELECT status FROM jobs WHERE id=?", (running,)) == "cancelled"
    assert runner.cancel_requested == set()

    scheduler = runner.scheduler_task
    await runner.stop()
    assert scheduler.done() and runner.scheduler_task is None


async def test_an_error_around_a_job_ends_only_that_job(world, monkeypatch):
    runner = jobs.Runner()
    monkeypatch.setattr(jobs, "runner", runner)
    runner.start()

    def broken(*args, **kwargs):
        raise RuntimeError("database is locked")

    async def fails():
        raise ValueError("Boom")

    async def works():
        return {"ok": True}

    monkeypatch.setattr(jobs, "event", broken)  # reporting the failure fails as well
    failed = runner.submit("fails", "Fails", fails)
    done = runner.submit("works", "Works", works)
    await runner.drain()
    assert db.get().scalar("SELECT status FROM jobs WHERE id=?", (failed,)) == "failed"
    assert db.get().scalar("SELECT status FROM jobs WHERE id=?", (done,)) == "done"
    await runner.stop()


async def test_failed_job_claim_releases_deduplication(world, monkeypatch):
    runner = jobs.Runner()
    database = db.get()
    read = database.one

    def fail_once(sql, params=()):
        if sql == "SELECT status FROM jobs WHERE id=?":
            monkeypatch.setattr(database, "one", read)
            raise sqlite3.OperationalError("database is locked")
        return read(sql, params)

    async def works():
        return {"ok": True}

    monkeypatch.setattr(database, "one", fail_once)
    runner.start(scheduler=False)
    try:
        failed = runner.submit("sync", "Sync", works, dedupe=True)
        await runner.drain(timeout=1)
        assert database.scalar("SELECT status FROM jobs WHERE id=?", (failed,)) == "failed"
        retry = runner.submit("sync", "Sync", works, dedupe=True)
        assert retry != failed
        await runner.drain(timeout=1)
        assert database.scalar("SELECT status FROM jobs WHERE id=?", (retry,)) == "done"
    finally:
        await runner.stop()


async def test_locks_per_key_take_turns_and_are_dropped():
    locks = KeyedLocks()
    steps = []

    async def hold(name, key="a"):
        async with locks.hold(key):
            steps.append(f"{name} in")
            await asyncio.sleep(0.01)
            steps.append(f"{name} out")

    await asyncio.gather(hold("one"), hold("two"), hold("other", key="b"))
    assert steps.index("one out") < steps.index("two in")
    assert steps.index("other in") < steps.index("one out")  # other keys don't wait
    assert len(locks) == 0

    async with locks.hold("a"):
        waiting = asyncio.ensure_future(hold("late"))
        await asyncio.sleep(0)
        waiting.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await waiting
    assert "late in" not in steps and len(locks) == 0

    with pytest.raises(ValueError):
        async with locks.hold("c"):
            raise ValueError("Boom")
    assert len(locks) == 0
