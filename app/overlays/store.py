"""What each library draws, the posters that carry overlays and their clean originals.

A library starts in dry run: Programarr shows what it would draw and writes nothing. Live, the movie and
show posters in the folders carry the overlays; the clean poster (from a set, chosen by hand, or the file
found in the folder) is kept under /data/originals/<library>/<movie|show>-<id>/, keyed by TMDB, TVDB or
IMDb ID like the backup, so a title Plex adds again finds it. Season posters stay as they are.
"""
from __future__ import annotations

import hashlib
import os
import uuid
from pathlib import Path

from .. import config, db
from ..util import safe_name
from . import draw, status

SOURCES = {
    "mdblist": "MDBList score",
    "imdb": "IMDb",
    "tmdb": "TMDB",
    "trakt": "Trakt",
    "letterboxd": "Letterboxd",
    "tomatoes": "Rotten Tomatoes",
}
DEFAULTS = {  # everything off until switched on: a library without saved options draws nothing
    "rating": {"on": False, "source": "mdblist", "corner": "tl", "size": "m"},
    "quality": {"on": False, "dovi": True, "corner": "tr", "size": "m"},  # dovi off: Dolby Vision shows as HDR
    # The band across the bottom; shows: new, finale and countdown, movies: new (release).
    "status": {"on": False, "new": True, "finale": True, "countdown": True, "new_days": 7, "countdown_days": 30,
               "language": "en", "dates": "full", "size": "m"},
}
CHOICES = {"new_days": status.NEW_DAYS, "countdown_days": status.COUNTDOWN_DAYS, "language": status.LANGUAGES,
           "dates": status.DATES}
KINDS = ("movie", "show")  # the posters that get overlays


class ConfigError(ValueError):
    """An overlay option out of range; the message is for the UI."""


def normalise(raw: dict | None) -> dict:
    """Options with defaults filled in; unknown values are refused."""
    raw = raw or {}
    if not isinstance(raw, dict):
        raise ConfigError("Options must be an object")
    result: dict = {}
    for kind, defaults in DEFAULTS.items():
        given = raw.get(kind) or {}
        if not isinstance(given, dict):
            raise ConfigError(f"Options for {kind} must be an object")
        values = {**defaults, **given}
        if "corner" in defaults and values["corner"] not in draw.CORNERS:
            raise ConfigError(f"Unknown corner: {values['corner']}")
        for key, allowed in CHOICES.items():
            if key in defaults and values[key] not in allowed:
                raise ConfigError(f"Unknown {key.replace('_', ' ')}: {values[key]}")
        if values["size"] not in draw.SIZES:
            raise ConfigError(f"Unknown size: {values['size']}")
        if kind == "rating" and values["source"] not in SOURCES:
            raise ConfigError(f"Unknown rating source: {values['source']}")
        result[kind] = {key: bool(values[key]) if isinstance(default, bool) else values[key]
                        for key, default in defaults.items()}
    return result


def library(library_key: str) -> dict:
    """The library's overlay settings (dry run with the defaults until saved)."""
    row = db.get().one("SELECT * FROM overlay_libraries WHERE library_key=?", (library_key,))
    if not row:
        return {"library_key": library_key, "mode": "dry_run", "config": normalise(None), "changed_at": None,
                "run_at": None, "live_at": None, "summary": {}, "error": None, "saved": False}
    return {**row, "config": normalise(db.loads(row["config"], {})), "summary": db.loads(row["summary"], {}) or {},
            "saved": True}


def live_libraries() -> list[str]:
    rows = db.get().query("SELECT o.library_key FROM overlay_libraries o JOIN libraries l ON l.key=o.library_key "
                          "WHERE o.mode='live' AND l.enabled=1")
    return [row["library_key"] for row in rows]


def is_live(library_key: str | None) -> bool:
    if not library_key:
        return False
    return db.get().scalar("SELECT 1 FROM overlay_libraries WHERE library_key=? AND mode='live'", (library_key,), 0) == 1


def save(library_key: str, options: dict) -> dict:
    current = library(library_key)
    database = db.get()
    database.upsert("overlay_libraries", ("library_key",), {
        "library_key": library_key, "mode": current["mode"], "config": db.dumps(normalise(options)),
        "changed_at": db.now()})
    return library(library_key)


def set_mode(library_key: str, mode: str) -> None:
    current = library(library_key)
    values = {"library_key": library_key, "mode": mode, "config": db.dumps(current["config"])}
    if mode == "live":
        values["live_at"] = db.now()
    db.get().upsert("overlay_libraries", ("library_key",), values)


def note_run(library_key: str, summary: dict, error: str | None = None) -> None:
    current = library(library_key)
    db.get().upsert("overlay_libraries", ("library_key",), {
        "library_key": library_key, "mode": current["mode"], "config": db.dumps(current["config"]),
        "run_at": db.now(), "summary": db.dumps(summary), "error": error})


# -- posters with overlays -----------------------------------------------------------------------------
def state(slot_id: str) -> dict | None:
    row = db.get().one("SELECT * FROM overlay_state WHERE slot_id=?", (slot_id,))
    if row:
        row["drawn"] = db.loads(row["drawn"], {}) or {}
    return row


def in_place(slot_id: str) -> dict | None:
    """The state when the file in the folder is the one drawn here and its original still exists."""
    row = db.get().one(
        "SELECT o.* FROM overlay_state o JOIN slots s ON s.id=o.slot_id "
        "WHERE o.slot_id=? AND s.file IS NOT NULL AND s.file_sha1=o.drawn_sha1", (slot_id,))
    if not row or not Path(row["original"]).is_file():
        return None
    row["drawn"] = db.loads(row["drawn"], {}) or {}
    return row


def original_in_place(slot_id: str) -> Path | None:
    row = in_place(slot_id)
    return Path(row["original"]) if row else None


def record(slot_id: str, item_key: str, original: Path, original_sha1: str, drawn_sha1: str, inputs: str,
           drawn: dict) -> None:
    previous = db.get().scalar("SELECT original FROM overlay_state WHERE slot_id=?", (slot_id,))
    db.get().upsert("overlay_state", ("slot_id",), {
        "slot_id": slot_id, "item_key": item_key, "original": str(original), "original_sha1": original_sha1,
        "drawn_sha1": drawn_sha1, "inputs": inputs, "drawn": db.dumps(drawn), "drawn_at": db.now()})
    if previous and previous != str(original):
        _drop_unused(Path(previous))


def forget(slot_id: str, keep_original: bool = False) -> None:
    """The poster no longer carries overlays (removed, or a clean poster written over it)."""
    row = db.get().one("SELECT original FROM overlay_state WHERE slot_id=?", (slot_id,))
    db.get().execute("DELETE FROM overlay_state WHERE slot_id=?", (slot_id,))
    if row and not keep_original:
        _drop_unused(Path(row["original"]))


# -- originals ---------------------------------------------------------------------------------------
def root() -> Path:
    return config.DATA_DIR / "originals"


def title_dir(item: dict) -> Path:
    """Keyed like the backup by an ID that stays when Plex adds the title again, else by Plex' key."""
    kind = item.get("type")
    order = ("tmdb", "imdb") if kind == "movie" else ("tvdb", "tmdb", "imdb")
    library_dir = root() / safe_name(str(item.get("library_key") or "0"))
    for name in order:
        value = item.get(f"{name}_id")
        if value:
            return library_dir / safe_name(f"{kind}-{name}-{value}")
    return library_dir / safe_name(f"{kind}-key-{item.get('key')}")


def _drop_unused(path: Path) -> None:
    """Two Plex editions can share a directory and even the same original."""
    if db.get().one("SELECT 1 FROM overlay_state WHERE original=? LIMIT 1", (str(path),)):
        return
    path.unlink(missing_ok=True)
    try:
        path.parent.rmdir()
    except OSError:
        pass  # not empty


def keep_original(item: dict, data: bytes, ext: str) -> tuple[Path, str]:
    """Store the clean poster. Only release its predecessor after recording the new reference."""
    sha1 = hashlib.sha1(data).hexdigest()
    folder = title_dir(item)
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"poster-{sha1[:12]}{ext}"
    if not target.exists():
        tmp = folder / f".{target.name}.{uuid.uuid4().hex[:8]}.tmp"
        try:
            tmp.write_bytes(data)
            os.replace(tmp, target)
        finally:
            tmp.unlink(missing_ok=True)
    return target, sha1


def stats() -> dict:
    count = size = 0
    base = root()
    if base.is_dir():
        for path in base.rglob("poster-*"):
            if path.is_file():
                count += 1
                size += path.stat().st_size
    return {"files": count, "bytes": size}
