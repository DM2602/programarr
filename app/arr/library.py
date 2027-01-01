"""What flows need from Radarr and Sonarr: profiles, root folders, tags and exclusions, adding titles,
and TVDB IDs that TMDB does not have.

Titles that already exist stay as they are: profile, folder, monitoring and tags. Tags only go on
with a new title.
"""
from __future__ import annotations

import re
import time

from .. import cache
from .client import ArrError, get, label, request

OPTIONS_SECONDS = 60
INDEX_SECONDS = 120
PROFILE_NAMES_SECONDS = 365 * 86400  # names for summaries, renewed whenever the options are read
TAG = re.compile(r"^[a-z0-9-]+$")
_options: dict[str, tuple[float, dict]] = {}
_index: dict[str, tuple[float, dict[int, dict]]] = {}
_catalog: dict[str, tuple[float, list[dict]]] = {}


def reset() -> None:
    _options.clear()
    _index.clear()
    _catalog.clear()


def _int_or_none(value, *, positive: bool = False) -> int | None:
    if isinstance(value, bool) or value in (None, ""):
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    if positive and parsed <= 0:
        return None
    return parsed


RADARR_STATUS_MAP = {
    "released": "released",
    "incinemas": "inCinemas",
    "announced": "announced",
    "tba": "tba",
    "deleted": "deleted",
}


def _radarr_status(raw) -> str:
    text = str(raw or "").strip()
    return RADARR_STATUS_MAP.get(text.lower(), text)


def _sonarr_episodes(row: dict) -> tuple[int, int, int]:
    """Return (episode_files, episode_count, total_episodes) for regular seasons when per-season stats exist."""
    seasons = row.get("seasons")
    if isinstance(seasons, list) and any(isinstance(s, dict) and isinstance(s.get("statistics"), dict) for s in seasons):
        files = count = total = 0
        for season in seasons:
            if not isinstance(season, dict):
                continue
            stats = season.get("statistics")
            if not isinstance(stats, dict):
                continue
            number = _int_or_none(season.get("seasonNumber")) or 0
            if number <= 0:
                continue
            files += int(stats.get("episodeFileCount") or 0)
            count += int(stats.get("episodeCount") or 0)
            total += int(stats.get("totalEpisodeCount") or 0)
        return files, count, total
    stats = row.get("statistics") if isinstance(row.get("statistics"), dict) else {}
    return (
        int(stats.get("episodeFileCount") or 0),
        int(stats.get("episodeCount") or 0),
        int(stats.get("totalEpisodeCount") or 0),
    )


async def catalog(service: str, fresh: bool = False) -> list[dict]:
    """Every movie or series Radarr or Sonarr has, normalized for filtering and indexing."""
    cached = _catalog.get(service)
    if cached and not fresh and time.monotonic() - cached[0] < INDEX_SECONDS:
        return cached[1]
    radarr = service == "radarr"
    rows = await request(service, "GET", "/movie" if radarr else "/series", timeout=120.0)
    if not isinstance(rows, list):
        raise ArrError(f"{label(service)} returned an unexpected response")
    result: list[dict] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        raw_tags = row.get("tags") if isinstance(row.get("tags"), list) else []
        tags_set = frozenset(
            int(t) for t in raw_tags
            if (isinstance(t, int) and not isinstance(t, bool)) or (isinstance(t, str) and t.isdigit())
        )
        title = str(row.get("title") or "")
        item: dict = {
            "id": _int_or_none(row.get("id")),
            "title": title,
            "sort_title": str(row.get("sortTitle") or title).lower(),
            "year": _int_or_none(row.get("year"), positive=True),
            "tmdb_id": _int_or_none(row.get("tmdbId"), positive=True),
            "imdb_id": str(row.get("imdbId") or "").strip() or None,
            "monitored": bool(row.get("monitored")),
            "quality_profile": _int_or_none(row.get("qualityProfileId"), positive=True),
            "root_folder": str(row.get("rootFolderPath") or "").strip(),
            "tags": tags_set,
        }
        if radarr:
            item.update({
                "status": _radarr_status(row.get("status")),
                "has_file": bool(row.get("hasFile")),
                "released": released(row),
            })
        else:
            raw_status = str(row.get("status") or "").strip().lower()
            if not raw_status and row.get("ended"):
                raw_status = "ended"
            episode_files, episode_count, total_episodes = _sonarr_episodes(row)
            expected_episodes = max(total_episodes, episode_count)
            top_stats = row.get("statistics") if isinstance(row.get("statistics"), dict) else {}
            item.update({
                "tvdb_id": _int_or_none(row.get("tvdbId"), positive=True),
                "status": raw_status,
                "ended": bool(row.get("ended")) or raw_status == "ended",
                "series_type": str(row.get("seriesType") or "").strip().lower(),
                "episode_files": episode_files,
                "episode_count": episode_count,
                "total_episodes": total_episodes,
                "expected_episodes": expected_episodes,
                "complete": expected_episodes > 0 and episode_files >= expected_episodes,
                "has_file": bool((top_stats.get("episodeFileCount") or 0) > 0),
            })
        result.append(item)
    _catalog[service] = (time.monotonic(), result)
    return result


async def index(service: str, fresh: bool = False) -> dict[int, dict]:
    """Every movie (by TMDB ID) or series (by TVDB ID) Radarr or Sonarr has, read in one request."""
    cached = _index.get(service)
    if cached and not fresh and time.monotonic() - cached[0] < INDEX_SECONDS:
        return cached[1]
    radarr = service == "radarr"
    rows = await catalog(service, fresh=fresh)
    id_key = "tmdb_id" if radarr else "tvdb_id"
    result: dict[int, dict] = {}
    for row in rows:
        external = row.get(id_key)
        if not external:
            continue
        entry = {"id": row["id"], "title": row["title"], "has_file": row["has_file"]}
        if radarr:
            entry["released"] = row["released"]
        result[external] = entry
    _index[service] = (time.monotonic(), result)
    return result


def released(movie: dict) -> str | None:
    """The day a movie came out at home (YYYY-MM-DD): the earlier of its digital and physical release."""
    days = sorted(str(movie[key])[:10] for key in ("digitalRelease", "physicalRelease") if movie.get(key))
    return days[0] if days else None


def clean_tag(value: str) -> str:
    """Radarr and Sonarr keep tags lowercase with a-z, 0-9 and dashes."""
    return re.sub(r"-{2,}", "-", re.sub(r"[\s_]+", "-", str(value or "").strip().lower())).strip("-")


async def options(service: str, fresh: bool = False) -> dict:
    """Quality profiles, root folders and tags, kept for a minute while a flow is edited."""
    cached = _options.get(service)
    if cached and not fresh and time.monotonic() - cached[0] < OPTIONS_SECONDS:
        return cached[1]
    profiles = await get(service, "/qualityprofile")
    folders = await get(service, "/rootfolder")
    tags = await get(service, "/tag")
    result = {
        "profiles": [{"id": int(row["id"]), "name": str(row.get("name") or row["id"])}
                     for row in profiles or [] if isinstance(row, dict) and row.get("id") is not None],
        "root_folders": [{"path": str(row["path"]), "free_space": _int_or_none(row.get("freeSpace"))}
                         for row in folders or [] if isinstance(row, dict) and row.get("path")],
        "tags": [{"id": int(row["id"]), "label": str(row.get("label") or "")}
                 for row in tags or [] if isinstance(row, dict) and row.get("id") is not None],
    }
    _options[service] = (time.monotonic(), result)
    cache.put(f"arr:profiles:{service}", {str(row["id"]): row["name"] for row in result["profiles"]},
              PROFILE_NAMES_SECONDS)
    return result


def root_folder(known: dict, path: str) -> dict | None:
    """A root folder among the options, with or without a slash at its end."""
    return next((row for row in known["root_folders"] if row["path"].rstrip("/") == path.rstrip("/")), None)


async def free_space(service: str, path: str) -> int | None:
    """Free bytes in a root folder, None when Radarr or Sonarr does not say. They look for five seconds only, which a
    disk that has to spin up can take, so they are asked once more."""
    for fresh in (False, True):
        try:
            folder = root_folder(await options(service, fresh=fresh), path)
        except ArrError:
            return None
        if folder and folder["free_space"] is not None:
            return folder["free_space"]
    return None


def profile_name(service: str, profile_id) -> str | None:
    """A quality profile's name as last read from Radarr or Sonarr, without asking them."""
    names = cache.get(f"arr:profiles:{service}") or {}
    return names.get(str(profile_id)) if isinstance(names, dict) else None


async def tags(service: str, labels: list[str], create: bool) -> tuple[dict[str, int], list[str]]:
    """Tag ids by label; missing tags are created, or listed as 'to create' when create is False."""
    known = {row["label"].lower(): row["id"] for row in (await options(service, fresh=True))["tags"]}
    ids: dict[str, int] = {}
    missing: list[str] = []
    for name in labels:
        if name in known:
            ids[name] = known[name]
        elif create:
            row = await request(service, "POST", "/tag", body={"label": name})
            ids[name] = known[name] = int(row["id"])
            _options.pop(service, None)
        else:
            missing.append(name)
    return ids, missing


EXCLUSIONS = {"radarr": "/exclusions", "sonarr": "/importlistexclusion"}
PAGE_SIZE = 1000


def _exclusion(service: str, row: dict) -> tuple[int, dict] | None:
    if service == "radarr":
        external, title, year = row.get("tmdbId"), row.get("movieTitle") or row.get("title"), row.get("movieYear")
    else:
        external, title, year = row.get("tvdbId"), row.get("title"), row.get("year")
    if not external:
        return None
    return int(external), {"arr_id": row.get("id"), "title": title or "", "year": year or None}


async def exclusion_list(service: str) -> dict[int, dict]:
    """The import list exclusions: TMDB ids (Radarr) or TVDB ids (Sonarr) -> {arr_id, title, year}.

    Newer versions page them (/paged); older ones only return the whole list.
    """
    path = EXCLUSIONS[service]
    rows: list = []
    try:
        page = 1
        while True:
            data = await get(service, f"{path}/paged", {"page": page, "pageSize": PAGE_SIZE})
            records = (data or {}).get("records") or [] if isinstance(data, dict) else []
            rows += records
            total = int((data or {}).get("totalRecords") or 0) if isinstance(data, dict) else 0
            if not records or len(rows) >= total or page >= 100:
                break
            page += 1
    except ArrError as exc:
        if exc.status not in (404, 405):
            raise
        data = await get(service, path)
        rows = data if isinstance(data, list) else []
    result: dict[int, dict] = {}
    for row in rows:
        if isinstance(row, dict) and (found := _exclusion(service, row)):
            result[found[0]] = found[1]
    return result


async def exclusions(service: str) -> set[int]:
    """TMDB ids (Radarr) or TVDB ids (Sonarr) on the import list exclusions: list imports skip them."""
    return set(await exclusion_list(service))


async def add_exclusion(service: str, external_id: int, title: str, year: int | None) -> int | None:
    """Puts a title on the exclusion list there; returns the entry's id."""
    if service == "radarr":
        body = {"tmdbId": external_id, "movieTitle": title, "movieYear": year or 0}
    else:
        body = {"tvdbId": external_id, "title": title}
    row = await request(service, "POST", EXCLUSIONS[service], body=body, timeout=8.0)
    return row.get("id") if isinstance(row, dict) else None


async def remove_exclusion(service: str, arr_id: int) -> None:
    await request(service, "DELETE", f"{EXCLUSIONS[service]}/{arr_id}", timeout=8.0)


async def add_movie(media: dict, config: dict, tag_ids: list[int]) -> dict:
    found = await get("radarr", "/movie/lookup/tmdb", {"tmdbId": media["tmdb_id"]})
    body = dict(found) if isinstance(found, dict) else {}
    body.pop("id", None)
    body.update({
        "title": body.get("title") or media["title"],
        "tmdbId": int(media["tmdb_id"]),
        "year": body.get("year") or media.get("year") or 0,
        "titleSlug": body.get("titleSlug") or str(media["tmdb_id"]),
        "qualityProfileId": int(config["quality_profile"]),
        "rootFolderPath": config["root_folder"],
        "monitored": bool(config["monitored"]),
        "minimumAvailability": config["minimum_availability"],
        "tags": tag_ids,
        "addOptions": {"searchForMovie": bool(config["search"]),
                       "monitor": "movieOnly" if config["monitored"] else "none"},
    })
    return await request("radarr", "POST", "/movie", body=body, timeout=60.0)


async def add_series(media: dict, config: dict, tag_ids: list[int]) -> dict:
    rows = await get("sonarr", "/series/lookup", {"term": f"tvdb:{media['tvdb_id']}"})
    found = next((row for row in rows or [] if isinstance(row, dict)
                  and str(row.get("tvdbId")) == str(media["tvdb_id"])), None)
    if found is None:
        raise ArrError(f"{label('sonarr')} cannot find TVDB {media['tvdb_id']}")
    body = dict(found)
    body.pop("id", None)
    monitor = config["monitor"]
    body.update({
        "title": body.get("title") or media["title"],
        "tvdbId": int(media["tvdb_id"]),
        "qualityProfileId": int(config["quality_profile"]),
        "rootFolderPath": config["root_folder"],
        "seasonFolder": bool(config["season_folder"]),
        "seriesType": config["series_type"],
        "monitored": monitor != "none",
        "tags": tag_ids,
        "addOptions": {"monitor": monitor, "searchForMissingEpisodes": bool(config["search"]),
                       "searchForCutoffUnmetEpisodes": False},
    })
    return await request("sonarr", "POST", "/series", body=body, timeout=60.0)


async def tvdb_id(media: dict) -> int | None:
    """The TVDB ID of a show as Sonarr finds it by its TMDB or IMDb ID.

    Sonarr asks TVDB (through Skyhook), which keeps its own links to TMDB and IMDb, so this helps where
    TMDB has no TVDB link. Only an answer with the same TMDB or IMDb ID counts, never a title match.
    """
    asks = []
    if media.get("tmdb_id"):
        asks.append((f"tmdb:{media['tmdb_id']}", "tmdbId", str(media["tmdb_id"])))
    if media.get("imdb_id"):
        asks.append((f"imdb:{media['imdb_id']}", "imdbId", str(media["imdb_id"])))
    for term, field, value in asks:
        rows = await request("sonarr", "GET", "/series/lookup", {"term": term}, timeout=20.0)
        for row in rows or []:
            if isinstance(row, dict) and row.get("tvdbId") and str(row.get(field) or "") == value:
                return int(row["tvdbId"])
    return None
