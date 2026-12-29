"""Tests for non-blocking folder scans (PERF-03, #52)."""
from __future__ import annotations

import asyncio
import hashlib
import threading
import time

from app import db, jobs
from app.posters import library, paths, tasks
from tests.fakes.images import poster_for


async def test_check_folders_does_not_block_event_loop(world, monkeypatch):
    for index in range(20):
        world.plex.add_movie(f"Movie {index}", 2020, str(1000 + index))
    await world.enable_libraries()
    await library.sync()

    real_current = paths.current
    probed = 0
    lock = threading.Lock()

    def slow_current(place, names=None):
        nonlocal probed
        time.sleep(0.015)
        with lock:
            probed += 1
        return real_current(place, names)

    monkeypatch.setattr(paths, "current", slow_current)

    scan_task = asyncio.create_task(tasks.check_folders())
    await asyncio.sleep(0)
    started = time.perf_counter()
    await asyncio.sleep(0.01)
    callback_elapsed = time.perf_counter() - started
    result = await scan_task

    assert result["checked"] == 20
    assert probed == 20
    assert callback_elapsed < 0.12, f"Event loop blocked for {callback_elapsed:.3f}s"


async def test_check_folders_reports_progress_and_supports_cancellation(world, monkeypatch):
    for index in range(12):
        world.plex.add_movie(f"Cancel Movie {index}", 2021, str(2000 + index))
    await world.enable_libraries()
    await library.sync()

    real_current = paths.current
    probed = 0
    lock = threading.Lock()

    def slow_current(place, names=None):
        nonlocal probed
        time.sleep(0.03)
        with lock:
            probed += 1
        return real_current(place, names)

    monkeypatch.setattr(paths, "current", slow_current)

    jobs.runner.start(scheduler=False)
    try:
        job_id = jobs.runner.submit("folders", "Check folders", tasks.check_folders)
        deadline = time.monotonic() + 5.0
        saw_progress = False
        while time.monotonic() < deadline:
            row = db.get().one("SELECT status, done, total FROM jobs WHERE id=?", (job_id,))
            if row and row["done"] and row["done"] >= 1:
                assert row["total"] == 12
                saw_progress = True
                jobs.runner.cancel(job_id)
                break
            await asyncio.sleep(0.005)
        assert saw_progress, "Expected folder scan job to report progress before completion"

        while time.monotonic() < deadline:
            row = db.get().one("SELECT status, done, total FROM jobs WHERE id=?", (job_id,))
            if row and row["status"] not in ("queued", "running"):
                break
            await asyncio.sleep(0.01)

        assert row is not None
        assert row["status"] == "cancelled"
        assert row["done"] < row["total"]
        assert probed < 12
    finally:
        await jobs.runner.stop()


async def test_scan_skips_stale_probe_after_intervening_slot_write(world, monkeypatch):
    movie = world.plex.add_movie("Race Movie", 2022, "3001")
    folder = world.media / "movies" / "Race Movie (2022)"
    poster = folder / "poster.jpg"
    poster.write_bytes(poster_for("initial"))
    await world.enable_libraries()
    await library.sync()

    slot_id = f"m:{movie}"
    real_probe_slot = library._probe_slot
    started = threading.Event()
    release = threading.Event()

    def paused_probe_slot(snapshot, place, names):
        if snapshot["id"] == slot_id:
            started.set()
            assert release.wait(timeout=5.0)
        return real_probe_slot(snapshot, place, names)

    monkeypatch.setattr(library, "_probe_slot", paused_probe_slot)
    scan_task = asyncio.create_task(library.scan_files_async({movie}))
    assert await asyncio.to_thread(started.wait, 5.0)

    # Simulate an intervening apply/update writing authoritative state while the probe runs.
    poster.write_bytes(poster_for("newer-version") + b"extra")
    new_sha1 = "a" * 40
    db.get().update(
        "slots",
        "id",
        slot_id,
        {
            "file_sha1": new_sha1,
            "written_sha1": new_sha1,
            "mode": "set",
            "source": "mediux",
            "applied_at": db.now(),
        },
    )
    release.set()
    await scan_task

    slot = db.get().one("SELECT * FROM slots WHERE id=?", (slot_id,))
    assert slot["file_sha1"] == new_sha1
    assert slot["written_sha1"] == new_sha1
    assert slot["mode"] == "set"
    assert slot["source"] == "mediux"


async def test_scan_handles_file_changed_mid_hash(world, monkeypatch):
    movie = world.plex.add_movie("Volatile Movie", 2023, "3002")
    folder = world.media / "movies" / "Volatile Movie (2023)"
    poster = folder / "poster.jpg"
    data1 = poster_for("first")
    data2 = poster_for("second") + b"padding-to-change-size"
    poster.write_bytes(data1)
    await world.enable_libraries()
    await library.sync()

    slot_id = f"m:{movie}"
    real_sha1 = library._sha1

    # Case 1: file changes during first hash attempt, settles before retry.
    calls = 0

    def flip_once(path):
        nonlocal calls
        calls += 1
        digest = real_sha1(path)
        if calls == 1:
            path.write_bytes(data2)
        return digest

    monkeypatch.setattr(library, "_sha1", flip_once)
    db.get().update("slots", "id", slot_id, {"file_mtime": None})
    await library.scan_files_async({movie})

    stat_after = poster.stat()
    slot = db.get().one("SELECT * FROM slots WHERE id=?", (slot_id,))
    assert calls == 2
    assert slot["file_sha1"] == hashlib.sha1(data2).hexdigest()
    assert slot["file_size"] == stat_after.st_size
    assert slot["file_mtime"] == stat_after.st_mtime

    # Case 2: file keeps changing across both attempts -> probe is skipped cleanly.
    prev_sha1 = slot["file_sha1"]
    prev_size = slot["file_size"]
    change_calls = 0

    def always_changing(path):
        nonlocal change_calls
        change_calls += 1
        digest = real_sha1(path)
        path.write_bytes(data2 + (b"x" * change_calls))
        return digest

    monkeypatch.setattr(library, "_sha1", always_changing)
    db.get().update("slots", "id", slot_id, {"file_mtime": None})
    await library.scan_files_async({movie})

    slot_after = db.get().one("SELECT * FROM slots WHERE id=?", (slot_id,))
    assert change_calls == 2
    assert slot_after["file_sha1"] == prev_sha1
    assert slot_after["file_size"] == prev_size
