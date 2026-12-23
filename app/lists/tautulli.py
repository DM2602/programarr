"""Tautulli: what most people watched on your server, and what was watched most."""
from __future__ import annotations

from typing import Any, ClassVar

import httpx

from .. import db, http, settings
from ..plex import Plex, PlexError, parse_guids, year_of
from .base import Adapter, Fetched, Field, RawEntry, SourceError, int_or_none

EXTRA_ROWS = 25  # asked for on top: live TV is on Tautulli's lists too and gets left out


def configured() -> bool:
    return bool(settings.get("tautulli_url") and settings.get("tautulli_key"))


async def call(command: str, params: dict | None = None, url: str | None = None, key: str | None = None) -> Any:
    """The data of one Tautulli API command."""
    base = (url or settings.get("tautulli_url") or "").strip().rstrip("/")
    key = key or settings.get("tautulli_key")
    if not base or not key:
        raise SourceError("Tautulli: address and API key are required")
    query = {**{name: value for name, value in (params or {}).items() if value not in (None, "")},
             "cmd": command, "apikey": key}  # as an address parameter: the header only works in newer versions
    async with http.client(timeout=60.0, headers={"Accept": "application/json"}, origin=base) as client:
        try:
            response = await client.get(f"{base}/api/v2", params=query)
        except httpx.HTTPError as exc:
            raise SourceError(f"Cannot reach Tautulli ({base}): {exc.__class__.__name__}") from exc
        except http.RedirectRefused as exc:
            raise SourceError(f"Tautulli {exc}: use that address under Settings › Services") from exc
    try:
        answer = response.json()["response"]
        message = str(answer.get("message") or "")
    except (ValueError, KeyError, TypeError, AttributeError):
        raise SourceError(f"Tautulli returned {response.status_code}" if response.status_code >= 400
                          else "Tautulli sent no API answer, check the address") from None
    if response.status_code == 401 or "apikey" in message.lower():
        raise SourceError("Tautulli rejects the API key")
    if "not enabled" in message.lower():
        raise SourceError("Tautulli: the API is off (Tautulli's settings, Web Interface)")
    if response.status_code >= 400 or answer.get("result") != "success":
        raise SourceError(f"Tautulli: {message[:200] or response.status_code}")
    return answer.get("data")


async def test(url: str | None = None, key: str | None = None) -> str:
    info = await call("get_tautulli_info", url=url, key=key)
    version = info.get("tautulli_version") if isinstance(info, dict) else None
    return f"Connected to Tautulli {str(version or '').removeprefix('v')}".rstrip()


class Tautulli(Adapter):
    key = "tautulli"
    label = "Tautulli"
    fields: ClassVar[list[Field]] = [
        Field("chart", "List", "select", options=[("popular", "Most popular"), ("watched", "Most watched")],
              default="popular"),
        Field("type", "Type", "select", options=[("movies", "Movies"), ("shows", "Shows")], default="movies"),
        Field("by", "Rank by", "select", options=[("plays", "Plays"), ("duration", "Watch time")], default="plays",
              when={"chart": ["watched"]}),
        Field("days", "Days", "number", default=30, min=1, max=3650),
        Field("library", "Library", "select", default="all", dynamic="tautulli.libraries"),
        Field("limit", "Titles", "number", default=20, min=1, max=250),
    ]

    def missing(self) -> str | None:
        return None if configured() else "Set up Tautulli under Settings › Services"

    @staticmethod
    def _library(params: dict) -> dict | None:
        """The library behind the choice; Tautulli counts by Plex' library number."""
        return db.get().one("SELECT key, title, type FROM libraries WHERE key=?", (params["library"],))

    def clean(self, params: dict) -> dict:
        clean = super().clean(params)
        if clean["chart"] != "watched":
            clean["by"] = "plays"
        if clean["library"] != "all":
            library = self._library(clean)
            if library is None:
                raise SourceError("Library: select one of the libraries under Settings › Plex")
            if library["type"] != ("movie" if clean["type"] == "movies" else "show"):
                raise SourceError(f"Library: {library['title']} has no {clean['type']}")
        return clean

    def describe(self, params: dict) -> str:
        what = "most popular" if params["chart"] == "popular" else "most watched"
        days = "1 day" if params["days"] == 1 else f"{params['days']} days"
        library = self._library(params) if params["library"] != "all" else None
        return f"Tautulli {what} {params['type']} – {days}" + (f", {library['title']}" if library else "")

    def name(self, params: dict) -> str:
        return "Most popular" if params["chart"] == "popular" else "Most watched"

    async def fetch(self, params: dict) -> Fetched:
        stat = f"{'popular' if params['chart'] == 'popular' else 'top'}_{'movies' if params['type'] == 'movies' else 'tv'}"
        data = await call("get_home_stats", {
            "stat_id": stat, "time_range": params["days"], "stats_type": params["by"],
            "stats_count": params["limit"] + EXTRA_ROWS,
            "section_id": None if params["library"] == "all" else params["library"],
        })
        cards = [card for card in (data if isinstance(data, list) else [data]) if isinstance(card, dict)]
        card = next((card for card in cards if card.get("stat_id") == stat), None)
        if card is None or not isinstance(card.get("rows"), list):
            raise SourceError("Tautulli sent no statistics")
        kind = "movie" if params["type"] == "movies" else "show"
        entries: list[RawEntry] = []
        for row in card["rows"]:
            if not isinstance(row, dict) or row.get("live") or len(entries) >= params["limit"]:
                continue
            entries.append(await self._entry(row, kind, len(entries) + 1))
        return Fetched(entries)

    @staticmethod
    async def _entry(row: dict, kind: str, position: int) -> RawEntry:
        """The title with its IDs from Plex; Tautulli itself only knows Plex' number for it."""
        key = str(row.get("rating_key") or "")
        title, ids = str(row.get("title") or ""), {}
        year = int_or_none(row.get("year")) if kind == "movie" else None  # for shows it is an episode's year
        known = db.get().one("SELECT title, year, tmdb_id, tvdb_id, imdb_id FROM items WHERE key=? AND type=?", (key, kind))
        if known:
            title, year = known["title"] or title, known["year"] or year
            ids = {"tmdb": known["tmdb_id"], "tvdb": known["tvdb_id"], "imdb": known["imdb_id"]}
        elif key:
            meta = await _from_plex(key, kind)  # a library that is not under Settings › Plex, or a new title
            if meta:
                title, year, ids = meta.get("title") or title, year_of(meta) or year, parse_guids(meta)
            else:  # gone from Plex: the old agents' address may hold an ID
                ids = parse_guids({"guid": row.get("guid")})
        numbers = {"tmdb": int_or_none(ids.get("tmdb")), "tvdb": int_or_none(ids.get("tvdb")), "imdb": ids.get("imdb")}
        seconds = int_or_none(row.get("total_duration"))
        counts = {"viewers": int_or_none(row.get("users_watched")), "plays": int_or_none(row.get("total_plays")),
                  "hours": round(seconds / 3600, 1) if seconds else None}
        return RawEntry(position=position, title=title, year=year, kind=kind,
                        ids={name: value for name, value in numbers.items() if value},
                        extra={name: value for name, value in counts.items() if value})


async def _from_plex(key: str, kind: str) -> dict | None:
    plex = Plex.from_settings()
    if not plex.configured or not key.isdigit():
        return None
    try:
        meta = await plex.metadata(key)
    except PlexError:
        return None
    return meta if meta and meta.get("type") == kind else None
