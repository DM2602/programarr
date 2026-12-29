"""Tests for non-blocking folder scans (PERF-03, #52)."""
from __future__ import annotations

import asyncio
import hashlib
import threading
import time

from app import db, imaging, jobs, settings
from app.posters import apply, library, paths, sources, tasks
from app.posters.apply import Assignment
from app.posters.sources.base import ImageRef
from tests.fakes.images import poster_for


def _upload_ref(kind: str, season: int | None = None, name: str = "upload-1") -> ImageRef:
    image_id = sources.store_upload(poster_for(name, "UP"))
    return ImageRef("upload", image_id, kind, season)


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


async def test_specials_rename_does_not_overwrite_concurrent_apply(world, monkeypatch):
    settings.set("naming_season", "folder")
    settings.set("conflicts", "keep")
    show = world.plex.add_show("Andor", 2022, "83867", seasons=[0, 1])
    await world.enable_libraries()
    await library.sync()

    slot_id = f"S:{show}:0"
    outcomes = await apply.apply(show, [Assignment(slot_id, _upload_ref("season", 0, "legacy-specials"))],
                                 "manual", "manual")
    assert outcomes[0].ok
    specials = world.media / "tv" / "Andor (2022)" / "Season 00" / "season-specials-poster.jpg"
    legacy = specials.with_name("Season00.jpg")
    specials.rename(legacy)
    legacy_bytes = legacy.read_bytes()
    stat_legacy = legacy.stat()
    db.get().update(
        "slots",
        "id",
        slot_id,
        {
            "file": str(legacy),
            "file_size": stat_legacy.st_size,
            "file_mtime": stat_legacy.st_mtime,
        },
    )

    real_probe_slot = library._probe_slot
    saw_rename_probe = threading.Event()
    release = threading.Event()

    def paused_probe_slot(snapshot, place, names):
        probe = real_probe_slot(snapshot, place, names)
        if snapshot["id"] == slot_id and probe.rename_target == specials:
            saw_rename_probe.set()
            assert release.wait(timeout=5.0)
        return probe

    monkeypatch.setattr(library, "_probe_slot", paused_probe_slot)
    scan_task = asyncio.create_task(library.scan_files_async({show}))
    assert await asyncio.to_thread(saw_rename_probe.wait, 5.0)

    # Concurrent apply writes season-specials-poster.jpg and leaves Season00.jpg (conflicts="keep").
    apply_outcomes = await apply.apply(show, [Assignment(slot_id, _upload_ref("season", 0, "new-specials"))],
                                       "manual", "manual")
    assert apply_outcomes[0].ok
    new_bytes = specials.read_bytes()
    assert new_bytes != legacy_bytes
    assert legacy.exists()
    applied_slot = db.get().one("SELECT * FROM slots WHERE id=?", (slot_id,))

    release.set()
    await scan_task

    assert specials.read_bytes() == new_bytes
    assert legacy.exists() and legacy.read_bytes() == legacy_bytes
    slot_after = db.get().one("SELECT * FROM slots WHERE id=?", (slot_id,))
    assert slot_after["file"] == str(specials)
    assert slot_after["file_sha1"] == applied_slot["file_sha1"]
    assert slot_after["written_sha1"] == applied_slot["written_sha1"]


async def test_specials_rename_serializes_with_item_lock_and_supports_prelocked_caller(world, monkeypatch):
    settings.set("naming_season", "folder")
    settings.set("conflicts", "keep")
    show = world.plex.add_show("LockedShow", 2022, "83868", seasons=[0, 1])
    show2 = world.plex.add_show("PrelockedShow", 2022, "83869", seasons=[0, 1])
    await world.enable_libraries()
    await library.sync()

    stamped_legacy = imaging.stamp(poster_for("legacy-1"), ".jpg", {"src": "upload", "mode": "manual"})
    legacy = world.media / "tv" / "LockedShow (2022)" / "Season 00" / "Season00.jpg"
    specials = legacy.with_name("season-specials-poster.jpg")
    legacy.write_bytes(stamped_legacy)

    real_probe_slot = library._probe_slot
    probe_done = threading.Event()

    def tracking_probe_slot(snapshot, place, names):
        probe = real_probe_slot(snapshot, place, names)
        if snapshot["id"] == f"S:{show}:0" and probe.rename_target == specials:
            probe_done.set()
        return probe

    monkeypatch.setattr(library, "_probe_slot", tracking_probe_slot)
    async with apply.item_lock(show):
        scan_task = asyncio.create_task(library.scan_files_async({show}))
        assert await asyncio.to_thread(probe_done.wait, 5.0)
        await asyncio.sleep(0.02)
        assert not specials.exists(), "Rename must wait for apply.item_lock"
        direct_bytes = poster_for("direct-write") + b"direct"
        specials.write_bytes(direct_bytes)

    await scan_task
    assert specials.read_bytes() == direct_bytes
    assert legacy.exists() and legacy.read_bytes() == stamped_legacy

    # Pre-locked caller (_locked=True, e.g. overlays/engine.py) must not deadlock and still renames.
    stamped_legacy2 = imaging.stamp(poster_for("legacy-2"), ".jpg", {"src": "upload", "mode": "manual"})
    legacy2 = world.media / "tv" / "PrelockedShow (2022)" / "Season 00" / "Season00.jpg"
    specials2 = legacy2.with_name("season-specials-poster.jpg")
    legacy2.write_bytes(stamped_legacy2)
    notes: dict[str, list[str]] = {"vanished": [], "appeared": []}
    async with apply.item_lock(show2):
        await asyncio.wait_for(library.scan_files_async({show2}, notes, _locked=True), timeout=5.0)

    assert specials2.exists() and not legacy2.exists()
    assert specials2.read_bytes() == stamped_legacy2
    assert f"S:{show2}:0" in notes["appeared"]
    assert db.get().one("SELECT 1 FROM events WHERE item_key=? AND message='Renamed Season00.jpg to season-specials-poster.jpg'", (show2,))
