"""Tracearr: the same lists as Tautulli's, from a service that watches Plex, Jellyfin and Emby servers."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any, ClassVar

import httpx

from .. import db, http, settings
from .base import Fetched, Field, RawEntry, SourceError, int_or_none
from .watched import Watched, form

NEEDED = "3.1.4"  # the first version with /top-media (November 2026)
PAGE = 1000
MAX_PAGES = 10
# What decides between titles with the same number. Tracearr takes its internal IDs, so with few viewers
# most of a list would be in random order.
ORDER = {
    "viewers": ("unique_users", "plays", "watch_time_ms"),
    "plays": ("plays", "unique_users", "watch_time_ms"),
    "watch_time": ("watch_time_ms", "plays", "unique_users"),
}


def configured() -> bool:
    return bool(settings.get("tracearr_url") and settings.get("tracearr_key"))


async def call(path: str, params: dict | None = None, url: str | None = None, key: str | None = None) -> dict:
    """One answer of Tracearr's public API."""
    base = (url or settings.get("tracearr_url") or "").strip().rstrip("/")
    key = (key or settings.get("tracearr_key") or "").strip()
    if not base or not key:
        raise SourceError("Tracearr: address and API key are required")
    if not key.isascii():
        raise SourceError("Tracearr rejects the API key")  # copied with an ellipsis or the like: no header takes it
    query = {name: value for name, value in (params or {}).items() if value not in (None, "")}
    headers = {"Accept": "application/json", "Authorization": f"Bearer {key}"}
    async with http.client(timeout=60.0, headers=headers, origin=base) as client:
        try:
            response = await client.get(f"{base}/api/v2/public/{path}", params=query)
        except httpx.HTTPError as exc:
            raise SourceError(f"Cannot reach Tracearr ({base}): {exc.__class__.__name__}") from exc
        except http.RedirectRefused as exc:
            raise SourceError(f"Tracearr {exc}: use that address under Settings › Services") from exc
    status = response.status_code
    try:
        answer = response.json()
    except ValueError:
        answer = None
    if not isinstance(answer, dict):
        raise SourceError(f"Tracearr returned {status}" if status >= 400
                          else "Tracearr sent no API answer, check the address")
    if status == 401:
        raise SourceError("Tracearr rejects the API key")
    if status == 404 and answer.get("error") == "Not Found":  # its own answer, so the address is right
        raise SourceError(f"Tracearr {NEEDED} or newer is required")
    if status == 429:
        raise SourceError("Tracearr: too many requests, try again in a minute")
    if status >= 400:
        message = str(answer.get("message") or "")[:200]
        raise SourceError(message if message.startswith("Tracearr") else
                          f"Tracearr: {message}" if message else f"Tracearr returned {status}")
    return answer


def _rows(answer: dict) -> list[dict]:
    if not isinstance(answer.get("data"), list):
        raise SourceError("Tracearr sent no statistics")
    return [row for row in answer["data"] if isinstance(row, dict)]


async def test(url: str | None = None, key: str | None = None) -> str:
    version = (await call("servers", url=url, key=key)).get("tracearr_version")
    await call("top-media", {"media_type": "movie", "days": 1, "pageSize": 1}, url=url, key=key)
    return f"Connected to Tracearr {version or ''}".rstrip()


async def servers() -> dict[str, list[str]]:
    """The media servers Tracearr watches: name -> IDs (usually one)."""
    found: dict[str, list[str]] = {}
    for row in _rows(await call("servers")):
        if row.get("server_name") and row.get("server_id"):
            found.setdefault(str(row["server_name"]), []).append(str(row["server_id"]))
    return found


async def _server_id(name: str) -> str | None:
    if name == "all":
        return None
    ids = (await servers()).get(name) or []
    if not ids:
        raise SourceError(f"Tracearr has no server named {name}")
    if len(ids) > 1:
        raise SourceError(f"Tracearr has {len(ids)} servers named {name}, give each its own name")
    return ids[0]


def _in_library(key: str) -> Callable[[dict], bool]:
    """Whether a title is in this Plex library: Tracearr's ranking does not know libraries."""
    names = ("tmdb_id", "tvdb_id", "imdb_id")
    known = {(name, str(row[name])) for row in db.get().query(
        "SELECT tmdb_id, tvdb_id, imdb_id FROM items WHERE library_key=? AND gone=0", (key,)) for name in names if row[name]}
    return lambda row: any((name, str(row.get(name))) in known for name in names)


def _ranked(rows: list[dict], sort: str) -> list[dict]:
    rows = sorted(rows, key=lambda row: str(row.get("last_watched_day") or ""), reverse=True)
    return sorted(rows, key=lambda row: [-(int_or_none(row.get(name)) or 0) for name in ORDER[sort]])


class Tracearr(Watched):
    key = "tracearr"
    label = "Tracearr"
    fields: ClassVar[list[Field]] = form(
        "tracearr", 365, Field("server", "Server", "select", default="all", dynamic="tracearr.servers"))

    def missing(self) -> str | None:
        return None if configured() else "Set up Tracearr under Settings › Services"

    async def fetch(self, params: dict) -> Fetched:
        kind = "movie" if params["type"] == "movies" else "show"
        sort = "viewers" if params["chart"] == "popular" else "watch_time" if params["by"] == "duration" else "plays"
        query: dict[str, Any] = {"media_type": kind, "days": params["days"], "sort": sort, "pageSize": PAGE,
                                 "server_id": await _server_id(params["server"])}
        rows: list[dict] = []
        for _ in range(MAX_PAGES):
            answer = await call("top-media", query)
            rows += _rows(answer)
            query["cursor"] = (answer.get("meta") or {}).get("nextCursor")
            if not query["cursor"]:
                break
        if params["library"] != "all":
            rows = list(filter(_in_library(params["library"]), rows))
        return Fetched([self._entry(row, kind, position)
                        for position, row in enumerate(_ranked(rows, sort)[:params["limit"]], 1)])

    @staticmethod
    def _entry(row: dict, kind: str, position: int) -> RawEntry:
        ids = {"tmdb": int_or_none(row.get("tmdb_id")), "tvdb": int_or_none(row.get("tvdb_id")), "imdb": row.get("imdb_id")}
        counts = {"viewers": int_or_none(row.get("unique_users")), "plays": int_or_none(row.get("plays")),
                  "hours": round((int_or_none(row.get("watch_time_ms")) or 0) / 3_600_000, 1)}
        return RawEntry(position=position, title=str(row.get("title") or ""), year=int_or_none(row.get("year")), kind=kind,
                        ids={name: value for name, value in ids.items() if value},
                        extra={name: value for name, value in counts.items() if value})
