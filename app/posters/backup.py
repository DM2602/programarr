"""A copy of every poster file, kept by title so it survives a deleted folder or a re-added title.

Copies share a library and external ID directory so a re-added title can find its posters again.
The name identifies the poster or season, the Plex item within that directory and the content.
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import re
import time
import uuid
from pathlib import Path

from .. import config, db, imaging, jobs, settings
from .sources.base import ImageRef, parse_slot_id, slot_id
from ..util import event, safe_name

HASH_CHARS = 12


def root() -> Path:
    return config.DATA_DIR / "backup"


def enabled() -> bool:
    return bool(settings.get("backup_posters"))


def _identifier(item: dict) -> str | None:
    order = ("tmdb", "imdb") if item.get("type") == "movie" else ("tvdb", "tmdb", "imdb")
    return next((key for key in order if item.get(f"{key}_id")), None)


def title_dir(item: dict) -> Path | None:
    """The folder for one title; None without an ID that stays when Plex adds the title again."""
    name = _identifier(item)
    if not name:
        return None
    value = item[f"{name}_id"]
    return root() / safe_name(str(item.get("library_key") or "0")) / safe_name(f"{item['type']}-{name}-{value}")


def slot_name(kind: str, season: int | None) -> str:
    return f"season-{int(season or 0):02d}" if kind == "season" else "poster"


def _edition(name: str, key: str) -> str:
    """A reversible, path-safe item key. No other edition may prune this slot's files."""
    return f"{name}-k{key.encode().hex()}"


def _copies(folder: Path, name: str) -> list[Path]:
    if not folder.is_dir():
        return []
    return sorted((p for p in folder.iterdir() if p.is_file() and p.stem.rpartition("-")[0] == name),
                  key=lambda p: p.stat().st_mtime, reverse=True)


def _previous_copy(item: dict, folder: Path, name: str, *, warn: bool = True) -> Path | None:
    """Recover a re-added title or an older ID-only backup without guessing between editions."""
    if not folder.is_dir():
        return None
    pattern = re.compile(rf"{name}(?:-k[0-9a-f]+)?-[0-9a-f]{{{HASH_CHARS}}}")
    candidates = [p for p in folder.iterdir() if pattern.fullmatch(p.stem) and p.is_file()]
    owner = _edition(name, item["key"])
    if not candidates or any(p.stem.rpartition("-")[0] == owner for p in candidates):
        return None
    field = f"{_identifier(item)}_id"
    peers = db.get().query(
        f"SELECT key, folder, gone, synced_at FROM items WHERE library_key=? AND type=? AND {field}=? AND key<>?",
        (item["library_key"], item["type"], item[field], item["key"]))
    active = [peer for peer in peers if not peer["gone"]]
    # A library refresh can give one of several editions a new Plex key in the same folder.
    location = item.get("folder")
    if location and not any(peer["folder"] == location for peer in active):
        old = {_edition(name, peer["key"]) for peer in peers if peer["gone"] and peer["folder"] == location}
        matches = [p for p in candidates if p.stem.rpartition("-")[0] in old]
        if len(matches) == 1:
            return matches[0]
    # Never inherit the last remaining backup of an edition that coexisted with this one.
    if not active and len(candidates) == 1:
        first_seen = item.get("first_seen") or 0
        if all((peer["synced_at"] or 0) < first_seen for peer in peers):
            return candidates[0]
    if warn:
        event("warning", "backup", f"{item['title']}: ambiguous {name} backup. Choose a poster for this edition.",
              item["key"])
    return None


def _write_name(item: dict, folder: Path, kind: str, season: int | None) -> str:
    """Adopt an unambiguous old copy once, keeping its content hash until a new write succeeds."""
    name = slot_name(kind, season)
    owner = _edition(name, item["key"])
    previous = _previous_copy(item, folder, name, warn=False)
    if previous:
        previous.rename(folder / f"{owner}-{previous.name.rpartition('-')[2]}")
    return owner


def find(item: dict, kind: str, season: int | None) -> Path | None:
    folder = title_dir(item)
    if folder is None:
        return None
    name = slot_name(kind, season)
    copies = _copies(folder, _edition(name, item["key"]))
    if copies:
        return copies[0]
    if not folder.is_dir():
        return None
    last = db.get().scalar("SELECT action FROM history WHERE slot_id=? AND action IN ('write','remove') "
                           "ORDER BY id DESC LIMIT 1", (slot_id(kind, item["key"], season),))
    if last == "remove":
        return None
    return _previous_copy(item, folder, name)


def _store(folder: Path, name: str, sha1: str, ext: str, write) -> bool:
    """Write one copy unless the same content is there already; older copies of the slot go."""
    target = folder / f"{name}-{sha1[:HASH_CHARS]}{ext}"
    if target.exists():
        return False
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / f".{target.name}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        write(tmp)
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)
    for old in _copies(folder, name):
        if old != target:
            old.unlink(missing_ok=True)
    forget_stats()
    return True


def save_bytes(item: dict, kind: str, season: int | None, data: bytes, ext: str) -> bool:
    """Right after Programarr wrote a poster."""
    folder = title_dir(item)
    if folder is None or not enabled():
        return False
    try:
        name = _write_name(item, folder, kind, season)
        return _store(folder, name, hashlib.sha1(data).hexdigest(), ext, lambda p: p.write_bytes(data))
    except OSError as exc:
        event("warning", "backup", f"Backup failed for {item.get('title')}: {exc.strerror or exc}", item.get("key"))
        return False


class _Changed(Exception):
    """Not the clean poster the scan saw: nothing is copied."""


def _plan(item: dict, slot: dict) -> tuple[Path, str, str, Path] | None:
    """What to copy for a file found in the folder (written by anyone): the folder, the copy's name, the
    content hash from the scan and the file. A poster with overlays is backed up as its clean original,
    so a restore draws them afresh."""
    # Late import: overlays write posters through apply, which backs them up here.
    from ..overlays import store as overlays

    folder = title_dir(item)
    path = Path(slot["file"]) if slot.get("file") else None
    if folder is None or path is None or not slot.get("file_sha1"):
        return None
    kind, _, season = parse_slot_id(slot["id"])
    name = _write_name(item, folder, kind, season)
    # Even a missing original must not let a drawn file replace the last clean backup.
    drawn = overlays.state(slot["id"])
    if drawn and drawn["drawn_sha1"] == slot["file_sha1"]:
        return folder, name, drawn["original_sha1"], Path(drawn["original"])
    return folder, name, slot["file_sha1"], path


def _copy(plan: tuple[Path, str, str, Path]) -> bool:
    """One copy, only if the file still has the content the database knows (no database work here)."""
    folder, name, sha1, source = plan

    def write(target: Path) -> None:
        digest = hashlib.sha1()
        with open(source, "rb") as src, open(target, "wb") as dst:
            for chunk in iter(lambda: src.read(1024 * 1024), b""):
                digest.update(chunk)
                dst.write(chunk)
        if digest.hexdigest() != sha1:
            raise _Changed
        if (imaging.read_stamp_file(target) or {}).get("ov"):
            raise _Changed  # overlays on an unknown original: the last clean copy stays

    try:
        return _store(folder, name, sha1, source.suffix.lower(), write)
    except _Changed:
        return False


def _copy_all(plans: list[tuple[Path, str, str, Path]]) -> tuple[int, int]:
    saved = failed = 0
    for plan in plans:
        try:
            saved += _copy(plan)
        except OSError:
            failed += 1
    return saved, failed


def drop(item: dict, kind: str, season: int | None) -> int:
    """Remove the copies of a slot: a poster removed on purpose must not come back."""
    folder = title_dir(item)
    if folder is None:
        return 0
    name = slot_name(kind, season)
    copies = _copies(folder, _edition(name, item["key"]))
    if not copies and _copies(folder, name):
        # Only an unambiguous legacy copy may be removed without an exact key.
        previous = _previous_copy(item, folder, name)
        if previous and previous.stem.rpartition("-")[0] == name:
            copies = [previous]
    for path in copies:
        path.unlink(missing_ok=True)
    if copies:
        forget_stats()
    return len(copies)


async def run() -> dict:
    """Copy current posters off the event loop, serialized with writes and removal of each title."""
    from .apply import item_lock

    if not enabled():
        return {"saved": 0, "checked": 0}
    database = db.get()
    titles = database.query(
        "SELECT DISTINCT s.item_key FROM slots s JOIN items i ON i.key=s.item_key "
        "WHERE s.file IS NOT NULL AND s.file_sha1 IS NOT NULL AND i.gone=0 ORDER BY s.item_key"
    )
    saved = failed = checked = 0
    for index, title in enumerate(titles):
        if index % 50 == 0:
            jobs.progress(index, len(titles), "Backing up posters…")
        item_key = title["item_key"]
        async with item_lock(item_key):
            item = database.one("SELECT * FROM items WHERE key=? AND gone=0", (item_key,))
            if item is None:
                continue
            slots = database.query("SELECT * FROM slots WHERE item_key=? AND file IS NOT NULL AND file_sha1 IS NOT NULL",
                                   (item_key,))
            checked += len(slots)
            plans = []
            for slot in slots:
                try:
                    if plan := _plan(item, slot):
                        plans.append(plan)
                except OSError:
                    failed += 1
            if not plans:
                continue
            copy = asyncio.create_task(asyncio.to_thread(_copy_all, plans))
            try:
                done, broken = await asyncio.shield(copy)
            except asyncio.CancelledError:
                # Cancelling the coroutine cannot stop its thread. Keep the title locked until the copy ends.
                await asyncio.gather(copy, return_exceptions=True)
                raise
            saved += done
            failed += broken
    if saved or failed:
        event("info", "backup", f"Poster backup: {saved} new copies" + (f", {failed} failed" if failed else ""))
    return {"saved": saved, "checked": checked, "failed": failed}


_stats: dict = {"at": 0.0, "value": None}


def forget_stats() -> None:
    _stats.update(at=0.0, value=None)


def stats(max_age: float = 0) -> dict:
    """Files and bytes in the backup; max_age reuses a count that young (seconds)."""
    if max_age and _stats["value"] is not None and time.time() - _stats["at"] < max_age:
        return dict(_stats["value"])
    count = size = 0
    base = root()
    if base.is_dir():
        for path in base.rglob("*"):
            if path.is_file() and not path.name.startswith("."):
                count += 1
                size += path.stat().st_size
    _stats.update(at=time.time(), value={"files": count, "bytes": size})
    return {"files": count, "bytes": size}


def ref_for(path: Path, kind: str, season: int | None) -> ImageRef:
    """An image reference to a copy, carrying the origin the file was stamped with."""
    stamp = imaging.read_stamp_file(path) or {}
    return ImageRef(
        source="backup",
        image_id=path.name,
        kind=kind,
        season=season,
        url=str(path),
        designer=stamp.get("by"),
        set_key=stamp.get("set"),
        extra={"src": stamp.get("src") or "backup", "img": stamp.get("img"), "mode": stamp.get("mode"),
               "kept": stamp.get("kept")},
    )


async def restore(item_key: str, slots: list[str] | None = None) -> list[str]:
    """Put the copies back for slots without a file; returns the restored slots."""
    from . import apply  # late import: apply writes copies through this module

    database = db.get()
    item = database.one("SELECT * FROM items WHERE key=?", (item_key,))
    if not item or item.get("gone") or not enabled():
        return []
    rows = database.query("SELECT * FROM slots WHERE item_key=? AND file IS NULL", (item_key,))
    # A copy of a set image keeps following its set, and one of Plex' own poster is still only that. Anything else
    # stays as it is.
    groups: dict[tuple[str, str], list] = {("backup", "set"): [], ("plex_file", "manual"): [], ("backup", "manual"): []}
    for row in rows:
        if slots is not None and row["id"] not in slots:
            continue
        kind, _, season = parse_slot_id(row["id"])
        if kind == "season" and not database.one(
                "SELECT 1 FROM seasons WHERE show_key=? AND number=? AND gone=0", (item_key, season)):
            continue
        path = find(item, kind, season)
        if path is None:
            continue
        ref = ref_for(path, kind, season)
        if ref.extra["mode"] == "set":
            group = ("backup", "set")
        else:
            kept = ref.extra["kept"] or apply.kept_from_plex(row)
            group = ("plex_file", "manual") if kept else ("backup", "manual")
        groups[group].append(apply.Assignment(row["id"], ref))
    restored: list[str] = []
    for (origin, mode), assignments in groups.items():
        if assignments:
            note = None if origin == "backup" else "Restored from backup"
            outcomes = await apply.apply(item_key, assignments, origin, mode, note=note)
            restored += [o.slot_id for o in outcomes if o.ok]
    if restored:
        event("info", "backup", f"{item['title']}: {len(restored)} poster(s) restored from backup", item_key)
    return restored
