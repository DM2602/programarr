"""The job runner: cancelling and stopping."""
import asyncio

from app import db, jobs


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
