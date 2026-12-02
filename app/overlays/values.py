"""The values overlays show: a rating from MDBList, what Plex knows about the video (4K, HDR, DV), and the
dates from Sonarr and Radarr for the status band (see status.py).

Ratings live in the media cache with the list titles: each title of the library gets a row by its TMDB ID
(without TMDB details, those come when a list needs them), and MDBList is asked as often as the ratings
setting says. Plex answers 4K, HDR and Dolby Vision through its own filters, a few requests per library;
a show counts when most of its episodes do.
"""
from __future__ import annotations

import logging

from .. import cache, db
from ..media import mdblist
from ..plex import TYPE_EPISODE, TYPE_MOVIE, TYPE_SHOW, Plex, PlexError
from ..util import event
from . import status

log = logging.getLogger("programarr.overlays")

VIDEO_MAX_AGE = 6 * 3600
FLAGS = (("4k", {"resolution": "4k"}), ("hdr", {"hdr": 1}), ("dovi", {"dovi": 1}))
OPPOSITE = {"hdr": {"hdr": 0}, "dovi": {"dovi": 0}}
RATINGS_PER_RUN = 2000  # titles; MDBList answers 100 per request
RATINGS_PER_RUN_SINGLE = 150  # when MDBList refuses batches: one request per title, 1000 a day for free accounts


def rating(item: dict, source: str) -> float | None:
    """The value on a scale of 10, or None: IMDb as IMDb shows it, the others from MDBList's 0-100 scores."""
    tmdb_id = _int(item.get("tmdb_id"))
    if not tmdb_id or item.get("type") not in ("movie", "show"):
        return None
    row = db.get().one("SELECT imdb_rating, scores FROM media_cache WHERE kind=? AND tmdb_id=?",
                       (item["type"], tmdb_id))
    if not row:
        return None
    if source == "imdb" and row["imdb_rating"]:
        return round(float(row["imdb_rating"]), 1)
    scores = db.loads(row["scores"], {}) or {}
    value = scores.get(source)
    return round(float(value) / 10, 1) if value else None


def loaded(library_key: str) -> dict[str, bool]:
    """Which values the library has had at least once; previews show no badge for the others yet."""
    database = db.get()
    rated = database.scalar(
        "SELECT 1 FROM items i JOIN media_cache m ON m.kind=i.type AND m.tmdb_id=CAST(i.tmdb_id AS INTEGER) "
        "WHERE i.library_key=? AND i.gone=0 AND m.scores IS NOT NULL LIMIT 1", (library_key,), None)
    video = database.scalar("SELECT 1 FROM items WHERE library_key=? AND video_at IS NOT NULL LIMIT 1",
                            (library_key,), None)
    dates = database.scalar("SELECT 1 FROM items WHERE library_key=? AND dates_at IS NOT NULL LIMIT 1",
                            (library_key,), None)
    return {"rating": bool(rated), "quality": bool(video), "status": bool(dates)}


def _int(value) -> int | None:
    try:
        return int(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


async def refresh_ratings(library_key: str, days: int | None = None) -> dict:
    """Ask MDBList for the titles of a library whose ratings are missing or old."""
    if not mdblist.configured():
        return {"asked": 0, "configured": False}
    database = db.get()
    items = database.query(
        "SELECT key, type, title, year, tmdb_id, imdb_id, tvdb_id FROM items "
        "WHERE library_key=? AND gone=0 AND type IN ('movie','show') AND tmdb_id IS NOT NULL", (library_key,))
    with database.transaction():
        for item in items:
            tmdb_id = _int(item["tmdb_id"])
            if not tmdb_id:
                continue
            database.execute(
                "INSERT OR IGNORE INTO media_cache (kind, tmdb_id, imdb_id, tvdb_id, title, year) VALUES (?,?,?,?,?,?)",
                (item["type"], tmdb_id, item["imdb_id"], _int(item["tvdb_id"]), item["title"] or "", item["year"]))
    from .. import settings

    days = days if days is not None else int(settings.get("ratings_days") or 7)
    rows = database.query(
        "SELECT m.id FROM media_cache m JOIN items i ON m.kind=i.type AND m.tmdb_id=CAST(i.tmdb_id AS INTEGER) "
        "WHERE i.library_key=? AND i.gone=0 AND (m.ratings_at IS NULL OR m.ratings_at < ? "
        "  OR (m.scores IS NULL AND m.imdb_rating IS NOT NULL)) "  # rated before MDBList's scores were kept
        "GROUP BY m.id ORDER BY m.ratings_at IS NOT NULL, m.ratings_at",
        (library_key, db.now() - days * 86400))
    limit = RATINGS_PER_RUN_SINGLE if cache.get("mdblist:single") else RATINGS_PER_RUN
    ids = [row["id"] for row in rows][:limit]
    try:
        asked = await mdblist.refresh_ratings(ids, max_age_days=0) if ids else 0
    except mdblist.MdblistError as exc:
        event("warning", "overlays", f"Ratings from MDBList: {exc}")
        return {"asked": 0, "configured": True, "error": str(exc)}
    return {"asked": asked, "configured": True, "left": max(0, len(rows) - len(ids))}


async def _matching(plex: Plex, section_key: str, plex_type: int, flag: str, query: dict) -> list[dict] | None:
    """What Plex lists with the filter (episodes with their show's key), or None when Plex does not know
    the filter. Episodes are asked with the plain field, then with Plex' episode. prefix."""
    attempts = [query]
    if plex_type == TYPE_EPISODE:
        attempts.append({f"episode.{key}": value for key, value in query.items()})
    rows: list[dict] | None = None
    for attempt in attempts:
        try:
            rows = await plex.filtered(section_key, plex_type, attempt)
            break
        except PlexError as exc:
            if exc.status is None:
                raise  # Plex is not reachable
            rows = None  # refused (some versions answer 500 for Dolby Vision): the next way, or unknown
    if rows is None:
        return None
    total = await plex.count(section_key, plex_type)
    # An unknown filter is ignored and lists everything; the opposite then lists everything too.
    if total and len(rows) >= total and flag in OPPOSITE and await plex.count(section_key, plex_type, OPPOSITE[flag]):
        return None
    return rows


async def refresh_video(library_key: str, plex: Plex | None = None, force: bool = False) -> dict:
    """4K, HDR and Dolby Vision for the titles of a library, from Plex' filters."""
    database = db.get()
    lib = database.one("SELECT * FROM libraries WHERE key=?", (library_key,))
    if not lib:
        return {"checked": 0}
    stamp_key = f"overlays:video:{library_key}"
    if not force and cache.get(stamp_key):
        return {"checked": 0, "fresh": True}
    plex = plex or Plex.from_settings()
    unsupported: list[str] = []
    found: dict[str, set[str]] = {}
    episodes: dict[str, dict[str, int]] = {}
    if lib["type"] == "movie":
        for flag, query in FLAGS:
            keys = await _matching(plex, library_key, TYPE_MOVIE, flag, query)
            if keys is None:
                unsupported.append(flag)
                continue
            found[flag] = {row["key"] for row in keys}
    else:
        for show in await plex.section_items(library_key, TYPE_SHOW):
            database.execute("UPDATE items SET episodes=? WHERE key=?",
                             (_int(show.get("leafCount")), str(show.get("ratingKey"))))
        for flag, query in FLAGS:
            rows = await _matching(plex, library_key, TYPE_EPISODE, flag, query)
            if rows is None:
                unsupported.append(flag)
                continue
            counts: dict[str, int] = {}
            for row in rows:
                if row.get("show"):
                    counts[row["show"]] = counts.get(row["show"], 0) + 1
            episodes[flag] = counts
    items = database.query("SELECT key, type, episodes FROM items WHERE library_key=? AND gone=0", (library_key,))
    with database.transaction():
        for item in items:
            flags = []
            for flag, _ in FLAGS:
                if flag in unsupported:
                    continue
                if item["type"] == "movie" and item["key"] in found.get(flag, set()):
                    flags.append(flag)
                elif item["type"] == "show":
                    total = item["episodes"] or 0
                    if total and episodes.get(flag, {}).get(item["key"], 0) * 2 > total:
                        flags.append(flag)
            database.execute("UPDATE items SET video=?, video_at=? WHERE key=?", (",".join(flags), db.now(), item["key"]))
    cache.put(stamp_key, 1, VIDEO_MAX_AGE)
    if unsupported:
        cache.put(f"overlays:unsupported:{library_key}", unsupported, 7 * 86400)
        log.info("Plex cannot filter %s by %s", lib["title"], ", ".join(unsupported))
    else:
        cache.put(f"overlays:unsupported:{library_key}", [], 7 * 86400)
    return {"checked": len(items), "unsupported": unsupported}


def unsupported(library_key: str) -> list[str]:
    return cache.get(f"overlays:unsupported:{library_key}") or []


async def refresh(library_key: str, options: dict, force_video: bool = False) -> dict:
    """The values the library's overlays need, as far as they are due; dates are asked every run."""
    result: dict = {}
    if options["status"]["on"]:
        kind = db.get().scalar("SELECT type FROM libraries WHERE key=?", (library_key,), "")
        if kind in ("movie", "show"):
            result["dates"] = await status.refresh(library_key, kind)
    if options["rating"]["on"]:
        result["ratings"] = await refresh_ratings(library_key)
    if options["quality"]["on"]:
        try:
            result["video"] = await refresh_video(library_key, force=force_video)
        except PlexError as exc:
            event("warning", "overlays", f"Plex video details: {exc}")
            result["video"] = {"error": str(exc)}
    return result
