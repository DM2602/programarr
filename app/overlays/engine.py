"""Drawing the overlays onto a library's posters, keeping them current, and taking them off again.

A pass over a library brings the values up to date (ratings, video details) and looks at every movie or
show poster: drawn already with the same values (nothing to do), drawn with other values (drawn again
from the original), not drawn yet (the file in the folder becomes the original), no file (the poster
Plex shows is kept as file first, as Settings › Files does), or nothing to show (the original goes back).
In dry run the pass only counts. A poster Programarr writes later (a set, a new season's show poster, a
choice in Plex) gets its overlays right away.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import logging
import random
from collections import Counter
from pathlib import Path

from .. import db, imaging, jobs
from ..plex import Plex, PlexError
from ..posters import apply, library, paths
from ..posters.sources.base import SourceError, slot_id
from ..util import event
from . import draw, status, store, values

log = logging.getLogger("programarr.overlays")

SHORT = {"mdblist": "MDBList", "imdb": "IMDb", "tmdb": "TMDB", "trakt": "Trakt", "letterboxd": "Letterboxd",
         "tomatoes": "RT"}


def badges_for(item: dict, options: dict, today: dt.date | None = None) -> tuple[list[draw.Badge], dict]:
    """The badges a title gets with these options (the status band as of today), and what they show."""
    badges: list[draw.Badge] = []
    shown: dict = {}
    rating = options["rating"]
    if rating["on"]:
        value = values.rating(item, rating["source"])
        if value:
            badges.append(draw.rating_badge(value, rating["corner"], rating["size"]))
            shown["rating"] = value
            shown["source"] = rating["source"]
    quality = options["quality"]
    if quality["on"]:
        badge = draw.quality_badge(item.get("video"), quality["corner"], quality["size"], quality["dovi"])
        if badge:
            badges.append(badge)
            shown["quality"] = " ".join(badge.parts)
    found = status.label(item, options, today)
    if found:
        badges.append(draw.status_band(found[1], found[0], options["status"]["size"]))
        shown["status"] = found[1]
    return badges, shown


def describe(shown: dict) -> str:
    parts = []
    if shown.get("rating"):
        parts.append(f"{draw.rating_text(shown['rating'])} {SHORT.get(shown.get('source'), '')}".strip())
    if shown.get("quality"):
        parts.append(shown["quality"])
    if shown.get("status"):
        parts.append(shown["status"])
    return ", ".join(parts)


def inputs_of(original_sha1: str, badges: list[draw.Badge]) -> str:
    raw = db.dumps([original_sha1, draw.VERSION, [badge.signature() for badge in badges]])
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def compose(original: bytes, ext: str, badges: list[draw.Badge], shown: dict, original_sha1: str) -> bytes:
    """The poster with its overlays, stamped with where the original came from, what was drawn and when."""
    drawn = draw.render(original, ext, badges)
    info = {**(imaging.read_stamp(original) or {}), "ov": describe(shown), "o": original_sha1[:12], "d": db.now()}
    return imaging.stamp(drawn, ext, info)


def for_write(item: dict, kind: str) -> tuple[list[draw.Badge], dict] | None:
    """Badges for a poster Programarr is about to write: movie and show posters of a live library."""
    if kind not in store.KINDS or not store.is_live(item.get("library_key")):
        return None
    badges, shown = badges_for(item, store.library(item["library_key"])["config"])
    return (badges, shown) if badges else None


# -- one poster ---------------------------------------------------------------------------------------
def _removed_on_purpose(slot: str) -> bool:
    last = db.get().scalar("SELECT action FROM history WHERE slot_id=? AND action IN ('write','remove') "
                           "ORDER BY id DESC LIMIT 1", (slot,), "")
    return last == "remove"


def plan(item: dict, slot: dict, badges: list[draw.Badge]) -> str:
    """What a pass does with one poster: unchanged, redraw, draw, plex, restore, none, removed or lost."""
    state = store.state(slot["id"])
    drawn_in_folder = bool(state and slot["file"] and slot["file_sha1"] == state["drawn_sha1"])
    if drawn_in_folder and not Path(state["original"]).is_file():
        return "lost"  # the original is gone: drawing on the drawn file would stack the overlays
    if not badges:
        return "restore" if drawn_in_folder else "none"
    if drawn_in_folder:
        return "unchanged" if state["inputs"] == inputs_of(state["original_sha1"], badges) else "redraw"
    if slot["file"]:
        return "draw"
    if _removed_on_purpose(slot["id"]):
        return "removed"
    return "plex"


async def _hashes_of(original: bytes, original_sha1: str) -> dict | None:
    row = db.get().one("SELECT p, d, g FROM hashes WHERE key=?", (f"file:{original_sha1}",))
    if row:
        return row
    try:
        return await asyncio.to_thread(imaging.hashes, original)
    except imaging.ImageError:
        return None


def _note_file(slot: str, target: Path, data: bytes) -> str:
    stat = target.stat()
    sha1 = hashlib.sha1(data).hexdigest()
    db.get().update("slots", "id", slot, {"file_sha1": sha1, "written_sha1": sha1, "file_size": stat.st_size,
                                          "file_mtime": stat.st_mtime, "plex_state": "pending"})
    return sha1


async def _draw(item: dict, slot: dict, original: bytes, original_sha1: str,
                badges: list[draw.Badge], shown: dict) -> None:
    target = Path(slot["file"])
    data = await asyncio.to_thread(compose, original, target.suffix.lower(), badges, shown, original_sha1)
    hashes = await _hashes_of(original, original_sha1)
    # Keep and record together. Another edition can release the same file while we await rendering.
    original_path, _ = store.keep_original(item, original, target.suffix.lower())
    paths.write_atomic(target, data, expected_sha1=slot["file_sha1"])
    sha1 = _note_file(slot["id"], target, data)
    store.record(slot["id"], item["key"], original_path, original_sha1, sha1, inputs_of(original_sha1, badges), shown)
    if hashes:  # Match existing compares the clean poster, not the overlays
        db.get().upsert("hashes", ("key",), {"key": f"file:{sha1}", **hashes, "at": db.now()})


async def _change(item: dict, slot: dict, action: str, badges: list[draw.Badge], shown: dict) -> bool:
    target = Path(slot["file"])
    if action == "draw":
        data = await asyncio.to_thread(target.read_bytes)
        if hashlib.sha1(data).hexdigest() != slot["file_sha1"]:
            raise paths.PosterChanged(f"Poster changed before drawing: {target.name}")
        if (imaging.read_stamp(data) or {}).get("ov"):
            return False  # never stack overlays on an unknown original
        await _draw(item, slot, data, slot["file_sha1"], badges, shown)
        return True
    state = store.state(slot["id"])
    if not state or slot["file_sha1"] != state["drawn_sha1"]:
        return False
    data = await asyncio.to_thread(Path(state["original"]).read_bytes)
    if hashlib.sha1(data).hexdigest() != state["original_sha1"]:
        raise paths.PathError("The saved original has changed")
    if action == "restore":
        paths.write_atomic(target, data, expected_sha1=state["drawn_sha1"])
        _note_file(slot["id"], target, data)
        store.forget(slot["id"])
    else:
        await _draw(item, slot, data, state["original_sha1"], badges, shown)
    return True


async def act(item: dict, slot: dict, action: str, badges: list[draw.Badge], shown: dict,
              plex: Plex | None = None) -> bool:
    """Carry out a planned action; True when the folder changed and Plex has to read it."""
    if action == "plex":
        # The poster Plex shows becomes the file; writing it draws the overlays (apply).
        return await apply.keep_plex_poster(item["key"], slot["id"], plex)
    async with apply.item_lock(item["key"]):
        slot = db.get().one("SELECT * FROM slots WHERE id=?", (slot["id"],))
        if not slot or not slot["file"] or plan(item, slot, badges) != action:
            return False
        try:
            if not await _change(item, slot, action, badges, shown):
                return False
        except paths.PosterChanged:
            # Bypass the size/mtime shortcut even for a replacement with identical metadata.
            db.get().update("slots", "id", slot["id"], {"file_mtime": None})
            await library.scan_files_async({item["key"]}, _locked=True)
            slot = db.get().one("SELECT * FROM slots WHERE id=?", (slot["id"],))
            if not store.in_place(slot["id"]):
                event("info", "overlays", f"{item['title']}: poster changed outside Programarr, skipped", item["key"])
                return False
            # Drawn here after all, by a write the database did not know of (it came back from a backup).
            if not await _change(item, slot, "redraw" if badges else "restore", badges, shown):
                return False
    await apply.refresh_in_plex(item, [slot["id"]], plex)
    return True


# -- a library ---------------------------------------------------------------------------------------
def _titles(library_key: str) -> list[dict]:
    return db.get().query(
        "SELECT * FROM items WHERE library_key=? AND gone=0 AND type IN ('movie','show') ORDER BY sort_title",
        (library_key,))


def drawn_count(library_key: str) -> int:
    """Posters of the library whose file carries overlays drawn here."""
    return db.get().scalar(
        "SELECT COUNT(*) FROM overlay_state o JOIN slots s ON s.id=o.slot_id JOIN items i ON i.key=o.item_key "
        "WHERE i.library_key=? AND s.file IS NOT NULL AND s.file_sha1=o.drawn_sha1", (library_key,), 0)


async def run(library_key: str, write: bool | None = None) -> dict:
    """One pass over the library; writes only live (or with write=True)."""
    current = store.library(library_key)
    options = current["config"]
    live = current["mode"] == "live" if write is None else write
    lib = db.get().one("SELECT title FROM libraries WHERE key=?", (library_key,)) or {"title": library_key}
    jobs.progress(message="Updating ratings and video details…")
    refreshed = await values.refresh(library_key, options)
    titles = _titles(library_key)
    counts: Counter = Counter()
    plex = Plex.from_settings()
    error = None
    for index, item in enumerate(titles):
        if index % 20 == 0:
            jobs.progress(index, len(titles), "Drawing overlays…" if live else "Checking posters…")
        slot = db.get().one("SELECT * FROM slots WHERE id=?", (slot_id(item["type"], item["key"]),))
        if not slot:
            continue
        badges, shown = badges_for(item, options)
        action = plan(item, slot, badges)
        counts[action] += 1
        if badges:
            counts["with_overlays"] += 1
        if not live or action in ("unchanged", "none", "removed", "lost"):
            continue
        try:
            if await act(item, slot, action, badges, shown, plex):
                counts["written"] += 1
        except PlexError as exc:
            error = str(exc)
            counts["failed"] += 1
            if exc.status is None:
                break  # Plex is not reachable: the next pass goes on
        except (paths.PathError, imaging.ImageError, SourceError, OSError) as exc:
            counts["failed"] += 1
            event("warning", "overlays", f"{item['title']}: {exc}", item["key"])
    summary = {
        "titles": len(titles),
        "with_overlays": counts["with_overlays"],
        "drawn": drawn_count(library_key),
        "pending": 0 if live else counts["draw"] + counts["plex"] + counts["redraw"] + counts["restore"],
        "plex_posters": counts["plex"],
        "no_values": counts["none"] + counts["restore"],
        "removed": counts["removed"],
        "lost": counts["lost"],
        "failed": counts["failed"],
        "written": counts["written"],
        "live": live,
        "ratings": refreshed.get("ratings"),
        "video": refreshed.get("video"),
    }
    store.note_run(library_key, summary, error)
    if live and (counts["written"] or counts["failed"]):
        event("info", "overlays", f"Overlays, {lib['title']}: {counts['written']} poster(s) written"
                                  + (f", {counts['failed']} failed" if counts["failed"] else ""))
    return summary


async def go_live(library_key: str) -> dict:
    store.set_mode(library_key, "live")
    return await run(library_key, write=True)


async def remove(library_key: str) -> dict:
    """Back to dry run: every poster gets its original again."""
    store.set_mode(library_key, "dry_run")
    database = db.get()
    rows = database.query(
        "SELECT o.slot_id, o.item_key FROM overlay_state o JOIN items i ON i.key=o.item_key WHERE i.library_key=?",
        (library_key,))
    plex = Plex.from_settings()
    restored = dropped = lost = failed = 0
    for index, row in enumerate(rows):
        if index % 20 == 0:
            jobs.progress(index, len(rows), "Taking overlays off…")
        item = database.one("SELECT * FROM items WHERE key=?", (row["item_key"],))
        slot = database.one("SELECT * FROM slots WHERE id=?", (row["slot_id"],))
        if not item or not slot:
            store.forget(row["slot_id"])
            dropped += 1
            continue
        action = plan(item, slot, [])
        if action == "lost":
            lost += 1
            event("warning", "overlays", f"{item['title']}: clean original missing, kept overlay state", item["key"])
            continue
        try:
            if action == "restore" and await act(item, slot, action, [], {}, plex):
                restored += 1
                continue
        except (paths.PathError, OSError) as exc:
            failed += 1
            event("warning", "overlays", f"{item['title']}: cannot restore poster: {exc}", item["key"])
            continue
        if not store.in_place(row["slot_id"]):
            store.forget(row["slot_id"])  # the file was replaced meanwhile: it stays
            dropped += 1
    summary = {"restored": restored, "dropped": dropped, "lost": lost, "failed": failed}
    lib = database.one("SELECT title FROM libraries WHERE key=?", (library_key,)) or {"title": library_key}
    event("info", "overlays", f"Overlays taken off, {lib['title']}: {restored} poster(s) back to the original")
    await run(library_key, write=False)  # counts for the dry run
    return summary


def tick(now: float) -> None:
    """From the scheduler: on a new day the live libraries with a status band are drawn again, so a
    countdown moves on and a new episode stops being new even without a sync."""
    from .. import settings

    today = dt.datetime.fromtimestamp(now, dt.UTC).astimezone().date().isoformat()
    last = settings.get("overlay_day")
    if last == today:
        return
    settings.set("overlay_day", today)
    if last and any(store.library(key)["config"]["status"]["on"] for key in store.live_libraries()):
        jobs.runner.submit("overlays_day", "Overlays for the new day", refresh_live, dedupe=True)


async def refresh_live() -> dict:
    """After a sync: new titles, new values and replaced files in the live libraries."""
    result = {}
    for library_key in store.live_libraries():
        try:
            summary = await run(library_key)
        except PlexError as exc:
            event("warning", "overlays", f"Overlays: {exc}")
            break
        result[library_key] = summary["written"]
    return result


# -- previews ---------------------------------------------------------------------------------------
def samples(library_key: str, options: dict, count: int = 12, seed: int = 0) -> list[dict]:
    """Titles to show the overlays on: with values first (a few in 4K when the quality badge is on),
    the newest first, or a shuffle with a seed."""
    titles = _titles(library_key)
    rows = []
    for item in titles:
        rows.append((item, badges_for(item, options)[1]))
    if seed:
        random.Random(seed).shuffle(rows)
    else:
        rows.sort(key=lambda entry: -(entry[0].get("added_at") or 0))
    with_values = [entry for entry in rows if entry[1]]
    chosen = with_values[:count]
    special = ("quality", "status")
    for key in special:  # a few that show the badge or band, when none of the newest does
        if not options[key]["on"] or any(entry[1].get(key) for entry in chosen):
            continue
        showing = [entry for entry in with_values if entry[1].get(key) and entry not in chosen][:3]
        plain = [entry for entry in reversed(chosen) if not any(entry[1].get(name) for name in special)]
        drop = plain[:len(showing)]
        chosen = [entry for entry in chosen if entry not in drop][:count - len(showing)] + showing
    if len(chosen) < count:
        chosen += [entry for entry in rows if entry not in chosen][:count - len(chosen)]
    database = db.get()
    result = []
    for item, shown in chosen:
        slot = database.one("SELECT * FROM slots WHERE id=?", (slot_id(item["type"], item["key"]),)) or {}
        state = store.in_place(slot["id"]) if slot.get("id") else None
        result.append({
            "item_key": item["key"], "title": item["title"], "year": item.get("year"), "type": item["type"],
            "rating": shown.get("rating"), "quality": shown.get("quality"), "status": shown.get("status"),
            "has_file": bool(slot.get("file")),
            "drawn": describe(state["drawn"]) if state else None,
        })
    return result


async def base_image(item: dict, plex: Plex | None = None) -> bytes:
    """The clean poster to preview on: the original, the file in the folder, or what Plex shows."""
    slot = db.get().one("SELECT * FROM slots WHERE id=?", (slot_id(item["type"], item["key"]),)) or {}
    state = store.in_place(slot["id"]) if slot.get("id") else None
    if state:
        return await asyncio.to_thread(Path(state["original"]).read_bytes)
    if slot.get("file"):
        try:
            data = await asyncio.to_thread(Path(slot["file"]).read_bytes)
            if not (imaging.read_stamp(data) or {}).get("ov"):
                return data
        except OSError:
            pass
    plex = plex or Plex.from_settings()
    if not item.get("thumb"):
        raise PlexError("Plex shows no poster for this title")
    data, _ = await plex.thumb(item["thumb"], width=800, height=1200)
    return data


async def preview(item_key: str, options: dict, width: int = 400) -> bytes:
    item = db.get().one("SELECT * FROM items WHERE key=?", (item_key,))
    if not item:
        raise SourceError("Title not found")
    data = await base_image(item)
    badges, _ = badges_for(item, options)
    return await asyncio.to_thread(draw.render, data, ".jpg", badges, width)
