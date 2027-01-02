"""Mirror of the Plex libraries and of the poster files in the media folders."""
from __future__ import annotations

import asyncio
import contextlib
import errno
import hashlib
import os
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from .. import db, imaging, jobs, settings
from ..overlays import store as overlays
from . import backup, paths
from ..plex import TYPE_MOVIE, TYPE_SEASON, TYPE_SHOW, Plex, PlexError, locked_fields, media_files, parse_guids, year_of
from .sources.base import slot_id
from ..util import event

GRACE = 6 * 3600  # items added shortly before the baseline still count as new
DETAILS_MAX_AGE = 7 * 86400


@dataclass
class SyncResult:
    new_items: list[str] = field(default_factory=list)
    new_seasons: list[tuple[str, int]] = field(default_factory=list)
    gone: int = 0
    items: int = 0
    seasons: int = 0
    first_sync: list[str] = field(default_factory=list)
    # Slots whose poster changed in Plex since the last sync (Plex gives the image a new address).
    thumb_changed: list[str] = field(default_factory=list)
    # From the file scan: files that went missing, and files that appeared or changed in the folder.
    vanished: list[str] = field(default_factory=list)
    appeared: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)  # libraries Plex did not list this time
    synced_libraries: list[str] = field(default_factory=list)


def mapper() -> paths.PathMapper:
    return paths.PathMapper(settings.get("path_maps"))


def naming() -> dict:
    detected = settings.get("naming_detected") or {}
    result: dict = {"explicit": set()}
    for kind, default in (("movie", "poster"), ("show", "poster"), ("season", "root")):
        value = settings.get(f"naming_{kind}")
        if value == "auto":
            result[kind] = detected.get(kind) or default
        else:
            result[kind] = value
            result["explicit"].add(kind)
    return result


# -- libraries ---------------------------------------------------------------
async def refresh_libraries(plex: Plex | None = None) -> list[dict]:
    plex = plex or Plex.from_settings()
    sections = await plex.sections()
    database = db.get()
    known = {row["key"]: row for row in database.query("SELECT * FROM libraries")}
    for section in sections:
        row = known.get(section["key"])
        database.upsert(
            "libraries",
            ("key",),
            {
                "key": section["key"],
                "title": section["title"],
                "type": section["type"],
                "enabled": row["enabled"] if row else 0,
                "locations": db.dumps(section["locations"]),
                "baseline_at": row["baseline_at"] if row else None,
                "synced_at": row["synced_at"] if row else None,
            },
        )
    present = {s["key"] for s in sections}
    for key in known:
        if key not in present:
            database.execute("UPDATE libraries SET enabled=0 WHERE key=?", (key,))
    return database.query("SELECT * FROM libraries ORDER BY type, title")


def libraries(enabled_only: bool = False) -> list[dict]:
    sql = "SELECT * FROM libraries" + (" WHERE enabled=1" if enabled_only else "") + " ORDER BY type DESC, title"
    rows = db.get().query(sql)
    for row in rows:
        row["locations"] = db.loads(row["locations"], [])
    return rows


# -- sync --------------------------------------------------------------------
def _ensure_slot(slot: str, item_key: str, kind: str, season: int | None) -> None:
    db.get().execute(
        "INSERT OR IGNORE INTO slots (id, item_key, kind, season) VALUES (?,?,?,?)", (slot, item_key, kind, season)
    )


async def sync(plex: Plex | None = None, full_scan: bool = False, also_scan: set[str] | None = None) -> SyncResult:
    """Titles from Plex. Folders are read only for titles that are new or that Plex changed, plus also_scan."""
    plex = plex or Plex.from_settings()
    result = SyncResult()
    now = db.now()
    changed_items: set[str] = set()
    enabled = libraries(enabled_only=True)
    failure: PlexError | None = None
    for lib in enabled:
        # A library Plex cannot list right now waits for the next sync; the others go on. Nothing of it
        # counts as gone, as only a complete listing says what Plex no longer has.
        try:
            await _sync_library(plex, lib, now, result, changed_items)
        except PlexError as exc:
            failure = failure or exc
            result.errors.append(f"{lib['title']}: {exc}")
        else:
            result.synced_libraries.append(lib["key"])
    if failure is not None and len(result.errors) == len(enabled):
        raise failure
    settings.set("last_sync", now)
    keys = None if full_scan else changed_items | (also_scan or set())
    notes: dict[str, list[str]] = {"vanished": [], "appeared": []}
    await scan_files_async(keys, notes)
    result.vanished, result.appeared = notes["vanished"], notes["appeared"]
    detect_naming()
    return result


async def _sync_library(plex: Plex, lib: dict, now: int, result: SyncResult, changed_items: set[str]) -> None:
    database = db.get()
    baseline = lib["baseline_at"]
    first = baseline is None
    seen: set[str] = set()
    if lib["type"] == "movie":
        for meta in await plex.section_items(lib["key"], TYPE_MOVIE):
            key = str(meta["ratingKey"])
            seen.add(key)
            if _store_movie(meta, lib, now, baseline, first, result):
                changed_items.add(key)
    else:
        shows = await plex.section_items(lib["key"], TYPE_SHOW)
        for meta in shows:
            key = str(meta["ratingKey"])
            seen.add(key)
            if await _store_show(plex, meta, lib, now, baseline, first, result):
                changed_items.add(key)
        seasons = await plex.section_items(lib["key"], TYPE_SEASON)
        changed_items |= await _store_seasons(plex, seasons, seen, now, baseline, first, result)
    if first:
        result.first_sync.append(lib["title"])
    # Items Plex no longer lists
    rows = database.query("SELECT key FROM items WHERE library_key=? AND gone=0", (lib["key"],))
    for row in rows:
        if row["key"] not in seen:
            database.execute("UPDATE items SET gone=1 WHERE key=?", (row["key"],))
            result.gone += 1
    database.execute(
        "UPDATE libraries SET synced_at=?, baseline_at=COALESCE(baseline_at, ?) WHERE key=?",
        (now, now, lib["key"]),
    )
    result.items += len(seen)


def _thumb_changed(old: dict | None, thumb: str | None, first: bool) -> bool:
    return bool(old and not first and old.get("thumb") and thumb and old["thumb"] != thumb and not old.get("gone"))


def _store_movie(meta: dict, lib: dict, now: int, baseline: int | None, first: bool, result: SyncResult) -> bool:
    database = db.get()
    key = str(meta["ratingKey"])
    old = database.one("SELECT * FROM items WHERE key=?", (key,))
    ids = parse_guids(meta)
    files = media_files(meta)
    folder = str(PurePosixPath(files[0].replace("\\", "/")).parent) if files else None
    added = int(meta.get("addedAt") or now)
    is_new = 0
    if old is None and not first and added >= (baseline or now) - GRACE:
        is_new = 1
        result.new_items.append(key)
    values = {
        "key": key,
        "library_key": lib["key"],
        "type": "movie",
        "title": meta.get("title", ""),
        "original_title": meta.get("originalTitle"),
        "year": year_of(meta),
        "sort_title": meta.get("titleSort") or meta.get("title", ""),
        "tmdb_id": ids["tmdb"],
        "tvdb_id": ids["tvdb"],
        "imdb_id": ids["imdb"],
        "folder": folder,
        "files": db.dumps(files),
        "added_at": added,
        "updated_at": int(meta.get("updatedAt") or 0),
        "thumb": meta.get("thumb"),
        "synced_at": now,
        "gone": 0,
    }
    if old is None:
        values.update({"first_seen": now, "is_new": is_new, "auto_pending": is_new})
    if _thumb_changed(old, values["thumb"], first):
        result.thumb_changed.append(slot_id("movie", key))
    database.upsert("items", ("key",), values)
    _ensure_slot(slot_id("movie", key), key, "movie", None)
    return (old is None or old["updated_at"] != values["updated_at"] or old["folder"] != folder
            or old["files"] != values["files"] or bool(old["gone"]))  # a new file: Radarr may have cleared the folder


async def _store_show(plex: Plex, meta: dict, lib: dict, now: int, baseline: int | None, first: bool,
                      result: SyncResult) -> bool:
    database = db.get()
    key = str(meta["ratingKey"])
    old = database.one("SELECT * FROM items WHERE key=?", (key,))
    added = int(meta.get("addedAt") or now)
    updated = int(meta.get("updatedAt") or 0)
    ids = parse_guids(meta)
    is_new = 0
    if old is None and not first and added >= (baseline or now) - GRACE:
        is_new = 1
        result.new_items.append(key)
    values = {
        "key": key,
        "library_key": lib["key"],
        "type": "show",
        "title": meta.get("title", ""),
        "original_title": meta.get("originalTitle"),
        "year": year_of(meta),
        "sort_title": meta.get("titleSort") or meta.get("title", ""),
        "tmdb_id": ids["tmdb"] or (old or {}).get("tmdb_id"),
        "tvdb_id": ids["tvdb"] or (old or {}).get("tvdb_id"),
        "imdb_id": ids["imdb"] or (old or {}).get("imdb_id"),
        "added_at": added,
        "updated_at": updated,
        "thumb": meta.get("thumb"),
        "synced_at": now,
        "gone": 0,
    }
    if old is None:
        values.update({"first_seen": now, "is_new": is_new, "auto_pending": is_new})
    if _thumb_changed(old, values["thumb"], first):
        result.thumb_changed.append(slot_id("show", key))
    stale = (
        old is None
        or not old.get("folder")
        or old.get("updated_at") != updated
        or (old.get("details_at") or 0) < now - DETAILS_MAX_AGE
        or bool(old.get("gone"))
    )
    database.upsert("items", ("key",), values)
    _ensure_slot(slot_id("show", key), key, "show", None)
    if stale:
        await load_show_details(plex, key)
    return stale


async def load_show_details(plex: Plex, key: str) -> None:
    """Show folder, ids, locks and the folder of every season (from its episodes)."""
    database = db.get()
    meta = await plex.metadata(key)
    if not meta:
        return
    locations = [loc.get("path") for loc in meta.get("Location", []) or [] if loc.get("path")]
    ids = parse_guids(meta)
    updates = {
        "folder": locations[0] if locations else None,
        "locked": db.dumps(locked_fields(meta)),
        "details_at": db.now(),
    }
    for name in ("tmdb", "tvdb", "imdb"):
        if ids[name]:
            updates[f"{name}_id"] = ids[name]
    database.update("items", "key", key, updates)
    try:
        leaves = await plex.all_leaves(key)
    except Exception:  # noqa: BLE001 - season folders are a nice-to-have
        leaves = []
    folders: dict[int, str] = {}
    for episode in leaves:
        number = episode.get("parentIndex")
        files = media_files(episode)
        if number is None or not files or int(number) in folders:
            continue
        folders[int(number)] = str(PurePosixPath(files[0].replace("\\", "/")).parent)
    for number, folder in folders.items():
        database.execute("UPDATE seasons SET folder=? WHERE show_key=? AND number=?", (folder, key, number))
    if folders:
        database.update("items", "key", key, {"files": db.dumps({str(k): v for k, v in folders.items()})})


async def _store_seasons(plex: Plex, seasons: list[dict], show_keys: set[str], now: int, baseline: int | None,
                         first: bool, result: SyncResult) -> set[str]:
    database = db.get()
    changed: set[str] = set()
    new_show_keys = set(result.new_items)
    for meta in seasons:
        show_key = str(meta.get("parentRatingKey") or "")
        if show_key not in show_keys or meta.get("index") is None:
            continue
        number = int(meta["index"])
        key = str(meta["ratingKey"])
        known = database.one("SELECT key FROM seasons WHERE show_key=? AND number=? AND gone=0", (show_key, number))
        old = database.one("SELECT * FROM seasons WHERE key=?", (key,))
        added = int(meta.get("addedAt") or now)
        is_new = 0
        if known is None and old is None:
            changed.add(show_key)
            had_poster = database.one(
                "SELECT 1 FROM slots WHERE id=? AND (file IS NOT NULL OR applied_at IS NOT NULL)",
                (slot_id("season", show_key, number),),
            )
            if (not first and not had_poster and show_key not in new_show_keys
                    and added >= (baseline or now) - GRACE):
                is_new = 1
                result.new_seasons.append((show_key, number))
        if known is not None and known["key"] != key:
            # Plex re-created the season: keep one row per number.
            database.execute("UPDATE seasons SET gone=1 WHERE key=?", (known["key"],))
        show_files = db.loads(database.scalar("SELECT files FROM items WHERE key=?", (show_key,)), {}) or {}
        folder = show_files.get(str(number)) if isinstance(show_files, dict) else None
        values = {
            "key": key,
            "show_key": show_key,
            "number": number,
            "title": meta.get("title", ""),
            "added_at": added,
            "thumb": meta.get("thumb"),
            "synced_at": now,
            "gone": 0,
        }
        if folder:
            values["folder"] = folder
        if old is None:
            values.update({"first_seen": now, "is_new": is_new, "auto_pending": is_new})
        if _thumb_changed(old, values["thumb"], first):
            result.thumb_changed.append(slot_id("season", show_key, number))
        database.upsert("seasons", ("key",), values)
        _ensure_slot(slot_id("season", show_key, number), show_key, "season", number)
        result.seasons += 1
    # Seasons gone from Plex
    seen_keys = {str(m["ratingKey"]) for m in seasons}
    for row in database.query("SELECT key, show_key FROM seasons WHERE gone=0"):
        if row["show_key"] in show_keys and row["key"] not in seen_keys:
            database.execute("UPDATE seasons SET gone=1 WHERE key=?", (row["key"],))
    # New seasons need their folders
    for show_key in changed:
        row = database.one("SELECT details_at FROM items WHERE key=?", (show_key,))
        if row and (row["details_at"] or 0) < now:
            await load_show_details(plex, show_key)
    return changed


# -- places and files ----------------------------------------------------------
def place_for(item: dict, kind: str, season: int | None = None, mp: paths.PathMapper | None = None) -> paths.Place:
    mp = mp or mapper()
    database = db.get()
    if kind == "movie":
        files = db.loads(item.get("files"), []) or []
        if not files:
            raise paths.PathError("Plex lists no video file for this movie")
        folder = mp.to_local(item["folder"])
        shared = (
            database.scalar(
                "SELECT COUNT(*) FROM items WHERE type='movie' AND gone=0 AND folder=? AND key<>?",
                (item["folder"], item["key"]),
                0,
            )
            > 0
        )
        return paths.Place("movie", folder, video_stem=paths.video_stem(files[0].rsplit("/", 1)[-1]), shared=shared)
    if not item.get("folder"):
        raise paths.PathError("Plex lists no folder for this show (wait for the next sync)")
    folder = mp.to_local(item["folder"])
    if kind == "show":
        return paths.Place("show", folder)
    season_row = database.one(
        "SELECT folder FROM seasons WHERE show_key=? AND number=? ORDER BY gone ASC LIMIT 1", (item["key"], season)
    )
    season_folder = mp.to_local(season_row["folder"]) if season_row and season_row.get("folder") else None
    return paths.Place("season", folder, season=season, season_folder=season_folder)


def _sha1(path: Path) -> str:
    digest = hashlib.sha1()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


SCAN_BATCH_SIZE = 50
SCAN_WORKERS = 4
_SLOT_GUARD_FIELDS = (
    "file", "file_sha1", "file_size", "file_mtime", "written_sha1",
    "plex_state", "mode", "source", "applied_at",
)


@dataclass
class _SlotTarget:
    slot: dict
    place: paths.Place
    clean_folders: list[Path] = field(default_factory=list)  # where the original of a poster with overlays can be


@dataclass
class _ScanTarget:
    item_key: str
    slots: list[_SlotTarget]


@dataclass
class _SlotProbe:
    snapshot: dict
    path: Path | None
    stat_size: int | None = None
    stat_mtime: float | None = None
    sha1: str | None = None
    stamp: dict | None = None
    clean: tuple[bytes, str] | None = None  # the original of a poster with overlays, and its extension
    unchanged: bool = False
    skipped: bool = False
    renamed: bool = False
    rename_event: tuple[str, str, str, str] | None = None
    place: paths.Place | None = None
    rename_target: Path | None = None


def _place_from_loaded(item: dict, kind: str, season: int | None, mp: paths.PathMapper,
                       alive_by_folder: dict[str, set[str]],
                       season_folders: dict[tuple[str, int], str | None]) -> paths.Place:
    if kind == "movie":
        files = db.loads(item.get("files"), []) or []
        if not files:
            raise paths.PathError("Plex lists no video file for this movie")
        folder = mp.to_local(item["folder"])
        shared = any(key != item["key"] for key in alive_by_folder.get(item["folder"], ()))
        return paths.Place("movie", folder, video_stem=paths.video_stem(files[0].rsplit("/", 1)[-1]), shared=shared)
    if not item.get("folder"):
        raise paths.PathError("Plex lists no folder for this show (wait for the next sync)")
    folder = mp.to_local(item["folder"])
    if kind == "show":
        return paths.Place("show", folder)
    raw_season_folder = season_folders.get((item["key"], season)) if season is not None else None
    season_folder = mp.to_local(raw_season_folder) if raw_season_folder else None
    return paths.Place("season", folder, season=season, season_folder=season_folder)


def _load_scan_targets(keys: list[str], mp: paths.PathMapper) -> list[_ScanTarget]:
    """Load items, slots and folder metadata in batches on the event loop thread."""
    if not keys:
        return []
    database = db.get()
    items_by_key = {
        row["key"]: row
        for row in database.query_in("SELECT * FROM items WHERE key IN ({marks})", keys)
    }
    slots_by_item: dict[str, list[dict]] = {}
    for row in database.query_in("SELECT * FROM slots WHERE item_key IN ({marks})", list(items_by_key)):
        slots_by_item.setdefault(row["item_key"], []).append(dict(row))
    show_keys = [key for key, item in items_by_key.items() if item["type"] == "show"]
    alive_seasons: set[tuple[str, int]] = set()
    season_folders: dict[tuple[str, int], str | None] = {}
    if show_keys:
        season_rows = database.query_in(
            "SELECT show_key, number, folder, gone FROM seasons "
            "WHERE show_key IN ({marks}) ORDER BY show_key, number, gone ASC",
            show_keys,
        )
        for row in season_rows:
            pair = (row["show_key"], row["number"])
            if not row["gone"]:
                alive_seasons.add(pair)
            if pair not in season_folders:
                season_folders[pair] = row["folder"]
    movie_folders = sorted({
        item["folder"] for item in items_by_key.values() if item["type"] == "movie" and item.get("folder")
    })
    alive_by_folder: dict[str, set[str]] = {}
    if movie_folders:
        for row in database.query_in(
            "SELECT folder, key FROM items WHERE type='movie' AND gone=0 AND folder IN ({marks})",
            movie_folders,
        ):
            alive_by_folder.setdefault(row["folder"], set()).add(row["key"])
    targets: list[_ScanTarget] = []
    seen: set[str] = set()
    for key in keys:
        if key in seen:
            continue
        seen.add(key)
        item = items_by_key.get(key)
        if not item:
            continue
        slot_targets: list[_SlotTarget] = []
        for slot in slots_by_item.get(key, ()):
            if slot["kind"] == "season":
                alive = (key, slot["season"]) in alive_seasons
                if not alive and not slot["file"]:
                    continue
            try:
                place = _place_from_loaded(
                    item, slot["kind"], slot["season"], mp, alive_by_folder, season_folders
                )
            except paths.PathError:
                continue
            folders = (overlays.title_dir(item), backup.title_dir(item)) if slot["kind"] in overlays.KINDS else ()
            slot_targets.append(_SlotTarget(slot, place, [folder for folder in folders if folder]))
        targets.append(_ScanTarget(item_key=key, slots=slot_targets))
    return targets


def _rename_without_overwrite(src: Path, dst: Path) -> bool:
    """Rename src to dst without overwriting an existing dst. Returns False if dst already exists."""
    if os.name == "posix":
        try:
            os.link(src, dst)
        except FileExistsError:
            return False
        except OSError as exc:
            if exc.errno not in (
                errno.EXDEV, errno.EPERM, errno.EACCES, errno.ENOTSUP,
                errno.EOPNOTSUPP, errno.ENOSYS, errno.EINVAL,
            ):
                raise
            if dst.exists():
                return False
            os.rename(src, dst)
            return True
        try:
            os.unlink(src)
        except FileNotFoundError:
            pass
        except OSError:
            try:
                os.unlink(dst)
            except OSError:
                pass
            raise
        return True
    if dst.exists():
        return False
    try:
        os.rename(src, dst)
    except FileExistsError:
        return False
    return True


def _probe_existing_path(
    snapshot: dict,
    path: Path,
    *,
    renamed: bool = False,
    rename_event: tuple[str, str, str, str] | None = None,
) -> _SlotProbe:
    try:
        stat = path.stat()
    except OSError:
        return _SlotProbe(snapshot, path=path, skipped=True, renamed=renamed, rename_event=rename_event)
    if snapshot["file"] == str(path) and snapshot["file_size"] == stat.st_size and snapshot["file_mtime"] == stat.st_mtime:
        return _SlotProbe(snapshot, path=path, unchanged=True, renamed=renamed, rename_event=rename_event)
    for _ in range(2):
        try:
            sha1 = _sha1(path)
            need_stamp = (sha1 != snapshot["written_sha1"] if snapshot["written_sha1"]
                          else snapshot["source"] in (None, "extern"))
            stamp = imaging.read_stamp_file(path) if need_stamp else None
            post = path.stat()
        except OSError:
            return _SlotProbe(snapshot, path=path, skipped=True, renamed=renamed, rename_event=rename_event)
        if (post.st_size, post.st_mtime) == (stat.st_size, stat.st_mtime):
            return _SlotProbe(
                snapshot,
                path=path,
                stat_size=stat.st_size,
                stat_mtime=stat.st_mtime,
                sha1=sha1,
                stamp=stamp,
                renamed=renamed,
                rename_event=rename_event,
            )
        stat = post
    return _SlotProbe(snapshot, path=path, skipped=True, renamed=renamed, rename_event=rename_event)


def _probe_slot(snapshot: dict, place: paths.Place, names: dict) -> _SlotProbe:
    """Read-only filesystem probe safe to execute in worker threads (no SQLite, settings, events or renames)."""
    path = paths.current(place, names)
    if path is None:
        return _SlotProbe(snapshot, path=None)
    if snapshot["kind"] == "season" and snapshot["season"] == 0:
        new = paths.renamed_specials(path)
        if new is not None and not new.exists():
            stamp = imaging.read_stamp_file(path)
            if stamp and stamp.get("src"):
                return _SlotProbe(snapshot, path=path, place=place, rename_target=new)
    return _probe_existing_path(snapshot, path)


def _rename_and_probe_specials(snapshot: dict, place: paths.Place, names: dict) -> _SlotProbe:
    """Rename legacy stamped Season00.jpg without clobbering a concurrent target, then probe the result."""
    path = paths.current(place, names)
    if path is None:
        return _SlotProbe(snapshot, path=None)
    renamed = False
    rename_event: tuple[str, str, str, str] | None = None
    new = paths.renamed_specials(path)
    if new is not None and not new.exists():
        stamp = imaging.read_stamp_file(path)
        if stamp and stamp.get("src"):
            try:
                did_rename = _rename_without_overwrite(path, new)
            except OSError as exc:
                rename_event = ("warning", "files", f"Cannot rename {path.name}: {exc}", snapshot["item_key"])
            else:
                if did_rename:
                    rename_event = ("info", "files", f"Renamed {path.name} to {new.name}", snapshot["item_key"])
                    path = new
                    renamed = True
                else:
                    path = paths.current(place, names)
                    if path is None:
                        return _SlotProbe(snapshot, path=None)
    return _probe_existing_path(snapshot, path, renamed=renamed, rename_event=rename_event)


async def _finish_specials_rename_async(
    probe: _SlotProbe,
    names: dict,
    notes: dict | None,
    *,
    _locked: bool = False,
) -> None:
    """Serialize legacy specials rename with per-title poster writes before touching the filesystem."""
    from . import apply

    assert probe.place is not None
    guard = contextlib.nullcontext() if _locked else apply.item_lock(probe.snapshot["item_key"])
    async with guard:
        current = db.get().one("SELECT * FROM slots WHERE id=?", (probe.snapshot["id"],))
        if current is None:
            return
        if any(current.get(field_name) != probe.snapshot.get(field_name) for field_name in _SLOT_GUARD_FIELDS):
            return
        final_probe = await asyncio.to_thread(_rename_and_probe_specials, dict(current), probe.place, names)
        _apply_slot_probe(final_probe, notes)


def _clean_poster(folders: list[Path], stamp: dict | None) -> tuple[bytes, str] | None:
    """The original of a poster with overlays; the stamp names it by the start of its hash."""
    name = str(stamp.get("o")) if stamp and stamp.get("ov") else ""
    if not re.fullmatch(r"[0-9a-f]{12}", name):
        return None
    for folder in folders:
        for path in folder.glob(f"poster*-{name}.*"):
            with contextlib.suppress(OSError):
                data = path.read_bytes()
                if hashlib.sha1(data).hexdigest().startswith(name):
                    return data, path.suffix.lower()
    return None


def _probe_item(target: _ScanTarget, names: dict) -> list[_SlotProbe]:
    probes = []
    for slot_target in target.slots:
        probe = _probe_slot(slot_target.slot, slot_target.place, names)
        probe.clean = _clean_poster(slot_target.clean_folders, probe.stamp)
        probes.append(probe)
    return probes


def _apply_slot_probe(probe: _SlotProbe, notes: dict | None = None) -> None:
    """Apply a completed filesystem probe on the event loop after checking for intervening DB writes."""
    if probe.rename_event is not None:
        event(*probe.rename_event)
    database = db.get()
    current = database.one("SELECT * FROM slots WHERE id=?", (probe.snapshot["id"],))
    if current is None:
        return
    if any(current.get(field_name) != probe.snapshot.get(field_name) for field_name in _SLOT_GUARD_FIELDS):
        return
    if probe.skipped:
        return
    if probe.renamed and notes is not None and current["id"] not in notes["appeared"]:
        notes["appeared"].append(current["id"])
    if probe.unchanged:
        return
    path = probe.path
    if path is None:
        if current["file"]:
            database.update("slots", "id", current["id"], {
                "file": None, "file_sha1": None, "file_size": None, "file_mtime": None,
                "plex_state": "no_file",
            })
            if notes is not None:
                notes["vanished"].append(current["id"])
        elif current["plex_state"] is None:
            database.update("slots", "id", current["id"], {"plex_state": "no_file"})
        return
    sha1 = probe.sha1
    if (notes is not None and current["plex_state"] is not None
            and sha1 not in (current["file_sha1"], current["written_sha1"])
            and current["id"] not in notes["appeared"]):
        notes["appeared"].append(current["id"])  # new or changed in the folder: Plex has to read it again
    updates: dict = {
        "file": str(path),
        "file_size": probe.stat_size,
        "file_mtime": probe.stat_mtime,
        "file_sha1": sha1,
    }
    if current["plex_state"] in (None, "no_file"):
        updates["plex_state"] = "unknown"
    stamp = probe.stamp or {}
    changed = bool(current["written_sha1"]) and sha1 != current["written_sha1"]
    state = (overlays.state(current["id"]) if changed or stamp.get("ov") else None) or {}
    known = current["file_sha1"] or current["written_sha1"] or ""
    if state.get("drawn_sha1") == known:
        known = state["original_sha1"]
    on_known = bool(stamp.get("ov")) and known.startswith(str(stamp.get("o")))
    # After a restore the database can be older than the files. A file Programarr wrote since then says so in its stamp:
    # "t" is when the poster was written, "d" when overlays were drawn on it (not in files of 0.1.5 and before).
    # Overlays on the poster it knows, when it knows of none, were drawn since as well, even in the same second.
    last = max(current["applied_at"] or 0, state.get("drawn_at") or 0)
    written, drawn = (isinstance(at, int) and at > last for at in (stamp.get("t"), stamp.get("d")))
    since = written or drawn or on_known and not state
    if written and stamp.get("mode") == "set" and notes is not None:
        notes.setdefault("from_set", []).append(current["item_key"])
    if changed:
        if sha1 == known or since and on_known:
            updates["written_sha1"] = sha1  # the same poster: its overlays are gone, or were drawn since
        elif since and stamp.get("src"):
            updates.update({"source": stamp["src"], "set_key": stamp.get("set"), "image_id": stamp.get("img"),
                            "image_modified": None, "designer": stamp.get("by"), "source_url": None,
                            "mode": stamp.get("mode") or "detected", "applied_at": stamp.get("t"),
                            "written_sha1": sha1})
        else:
            # Someone changed the file outside Programarr: the folder is the truth,
            # and set updates leave this slot alone from now on.
            updates.update({"mode": "extern", "source": "extern", "set_key": None, "image_id": None,
                            "image_modified": None, "designer": None, "written_sha1": None})
            event("info", "files", f"File changed outside Programarr: {path.name}", current["item_key"])
    elif not current["written_sha1"] and current["source"] in (None, "extern"):
        if stamp.get("src"):
            updates.update({"source": stamp.get("src"), "set_key": stamp.get("set"), "image_id": stamp.get("img"),
                            "designer": stamp.get("by"), "mode": stamp.get("mode") or "detected",
                            "written_sha1": sha1})
        else:
            updates.setdefault("source", "extern")
    if since and probe.clean:
        # Overlays drawn since: with the original recorded they can be drawn again and taken off.
        item = database.one("SELECT * FROM items WHERE key=?", (current["item_key"],))
        original, original_sha1 = overlays.keep_original(item, *probe.clean)
        overlays.record(current["id"], item["key"], original, original_sha1, sha1, "", {})
        updates["written_sha1"] = sha1
    database.update("slots", "id", current["id"], updates)


def scan_item(item_key: str, mp: paths.PathMapper | None = None, notes: dict | None = None) -> None:
    mp = mp or mapper()
    names = naming()
    for target in _load_scan_targets([item_key], mp):
        for probe in _probe_item(target, names):
            if probe.rename_target is not None and probe.place is not None:
                probe = _rename_and_probe_specials(probe.snapshot, probe.place, names)
            _apply_slot_probe(probe, notes)


def _rename_specials(slot: dict, path: Path) -> tuple[Path, bool]:
    """Specials poster written as Season00.jpg (Programarr until 0.1.1): renamed next to it to
    season-specials-poster.jpg, the only name Plex reads. Files from elsewhere stay as they are."""
    new = paths.renamed_specials(path)
    if new is None or new.exists():
        return path, False
    stamp = imaging.read_stamp_file(path)
    if not (stamp and stamp.get("src")):
        return path, False
    try:
        os.rename(path, new)
    except OSError as exc:
        event("warning", "files", f"Cannot rename {path.name}: {exc}", slot["item_key"])
        return path, False
    event("info", "files", f"Renamed {path.name} to {new.name}", slot["item_key"])
    return new, True


def _update_slot_file(slot: dict, path: Path | None, notes: dict | None = None) -> None:
    database = db.get()
    if path is None:
        if slot["file"]:
            database.update("slots", "id", slot["id"], {
                "file": None, "file_sha1": None, "file_size": None, "file_mtime": None,
                "plex_state": "no_file",
            })
            if notes is not None:
                notes["vanished"].append(slot["id"])
        elif slot["plex_state"] is None:
            database.update("slots", "id", slot["id"], {"plex_state": "no_file"})
        return
    try:
        stat = path.stat()
    except OSError:
        return
    if slot["file"] == str(path) and slot["file_size"] == stat.st_size and slot["file_mtime"] == stat.st_mtime:
        return
    sha1 = _sha1(path)
    if notes is not None and slot["plex_state"] is not None and sha1 not in (slot["file_sha1"], slot["written_sha1"]):
        notes["appeared"].append(slot["id"])  # new or changed in the folder: Plex has to read it again
    updates: dict = {"file": str(path), "file_size": stat.st_size, "file_mtime": stat.st_mtime, "file_sha1": sha1}
    if slot["plex_state"] in (None, "no_file"):
        updates["plex_state"] = "unknown"
    if slot["written_sha1"] and sha1 != slot["written_sha1"]:
        # Someone changed the file outside Programarr: the folder is the truth,
        # and set updates leave this slot alone from now on.
        updates.update({"mode": "extern", "source": "extern", "set_key": None, "image_id": None,
                        "image_modified": None, "designer": None, "written_sha1": None})
        event("info", "files", f"File changed outside Programarr: {path.name}", slot["item_key"])
    elif not slot["written_sha1"] and slot["source"] in (None, "extern"):
        stamp = imaging.read_stamp_file(path)
        if stamp and stamp.get("src"):
            updates.update({"source": stamp.get("src"), "set_key": stamp.get("set"), "image_id": stamp.get("img"),
                            "designer": stamp.get("by"), "mode": stamp.get("mode") or "detected",
                            "written_sha1": sha1})
        else:
            updates.setdefault("source", "extern")
    database.update("slots", "id", slot["id"], updates)


def scan_files(item_keys: set[str] | None = None, notes: dict | None = None) -> int:
    database = db.get()
    mp = mapper()
    names = naming()
    if item_keys is None:
        keys = [row["key"] for row in database.query("SELECT key FROM items WHERE gone=0")]
    else:
        keys = list(item_keys)
    for start in range(0, len(keys), SCAN_BATCH_SIZE):
        for target in _load_scan_targets(keys[start : start + SCAN_BATCH_SIZE], mp):
            for probe in _probe_item(target, names):
                if probe.rename_target is not None and probe.place is not None:
                    probe = _rename_and_probe_specials(probe.snapshot, probe.place, names)
                _apply_slot_probe(probe, notes)
    return len(keys)


async def scan_files_async(
    item_keys: set[str] | None = None,
    notes: dict | None = None,
    *,
    progress_message: str | None = None,
    _locked: bool = False,
) -> int:
    """Scan poster folders in bounded worker threads while keeping SQLite on the event loop."""
    database = db.get()
    mp = mapper()
    names = naming()
    if item_keys is None:
        keys = [row["key"] for row in database.query("SELECT key FROM items WHERE gone=0")]
    else:
        keys = list(item_keys)
    total = len(keys)
    scanned = 0

    def _report() -> None:
        if progress_message is not None:
            jobs.progress(scanned, total, progress_message)
        else:
            jobs.progress()

    _report()
    for start in range(0, total, SCAN_BATCH_SIZE):
        batch_keys = keys[start : start + SCAN_BATCH_SIZE]
        targets = _load_scan_targets(batch_keys, mp)
        missing = len(batch_keys) - len(targets)
        pending = iter(targets)
        in_flight: set[asyncio.Task[list[_SlotProbe]]] = set()

        def _fill() -> None:
            while len(in_flight) < SCAN_WORKERS:
                try:
                    target = next(pending)
                except StopIteration:
                    break
                in_flight.add(asyncio.create_task(asyncio.to_thread(_probe_item, target, names)))

        try:
            _fill()
            while in_flight:
                done, in_flight = await asyncio.wait(in_flight, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    probes = task.result()
                    for probe in probes:
                        if probe.rename_target is not None:
                            await _finish_specials_rename_async(probe, names, notes, _locked=_locked)
                        else:
                            _apply_slot_probe(probe, notes)
                    scanned += 1
                    _report()
                _fill()
        except BaseException:
            if in_flight:
                await asyncio.gather(*in_flight, return_exceptions=True)
            raise
        if missing:
            scanned += missing
            _report()
    return total


def detect_naming() -> dict:
    """Which file names the library already uses, for new files in 'auto' mode."""
    database = db.get()
    counts: dict[str, Counter] = {"movie": Counter(), "show": Counter(), "season": Counter()}
    mp = mapper()
    rows = database.query(
        "SELECT s.kind, s.season, s.file, i.* FROM slots s JOIN items i ON i.key=s.item_key "
        "WHERE s.file IS NOT NULL AND i.gone=0 LIMIT 3000"
    )
    for row in rows:
        try:
            place = place_for(row, row["kind"], row["season"], mp)
        except paths.PathError:
            continue
        scheme = paths.scheme_of(Path(row["file"]), place)
        if scheme:
            counts[row["kind"]][scheme] += 1
    detected = {kind: counter.most_common(1)[0][0] for kind, counter in counts.items() if counter}
    if "movie" in detected and detected["movie"] not in ("file",) + paths.MOVIE_STEMS:
        detected.pop("movie")
    detected["counts"] = {kind: dict(counter) for kind, counter in counts.items()}
    detected["at"] = db.now()
    settings.set("naming_detected", detected)
    return detected


def folder_status(sample: int = 25) -> dict:
    """How many item folders are reachable and writable through the path mapping."""
    database = db.get()
    mp = mapper()
    rows = database.query(
        "SELECT folder, type FROM items WHERE gone=0 AND folder IS NOT NULL ORDER BY RANDOM() LIMIT ?", (sample,)
    )
    ok, missing, readonly, examples = 0, 0, 0, []
    for row in rows:
        local = mp.to_local(row["folder"])
        if local is None or not local.is_dir():
            missing += 1
            if len(examples) < 3:
                examples.append({"plex": row["folder"], "local": str(local)})
        elif not os.access(local, os.W_OK):
            readonly += 1
            if len(examples) < 3:
                examples.append({"plex": row["folder"], "local": str(local), "readonly": True})
        else:
            ok += 1
    return {"checked": len(rows), "ok": ok, "missing": missing, "readonly": readonly, "examples": examples}
