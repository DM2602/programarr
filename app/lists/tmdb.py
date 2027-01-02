"""TMDB charts, public TMDB lists and TMDB Discover."""
from __future__ import annotations

import re
from typing import Any, ClassVar

from .. import cache, services
from ..flows.codes import COUNTRIES, GENRES, genre_ids
from ..media import tmdb
from .base import Adapter, Fetched, Field, RawEntry, SourceError, gaps

CHARTS = {
    "trending-movie-day": ("Trending movies today", "/trending/movie/day", "movie"),
    "trending-movie-week": ("Trending movies this week", "/trending/movie/week", "movie"),
    "trending-show-day": ("Trending shows today", "/trending/tv/day", "show"),
    "trending-show-week": ("Trending shows this week", "/trending/tv/week", "show"),
    "popular-movie": ("Popular movies", "/movie/popular", "movie"),
    "top-rated-movie": ("Top rated movies", "/movie/top_rated", "movie"),
    "now-playing-movie": ("Movies in cinemas", "/movie/now_playing", "movie"),
    "upcoming-movie": ("Upcoming movies", "/movie/upcoming", "movie"),
    "popular-show": ("Popular shows", "/tv/popular", "show"),
    "top-rated-show": ("Top rated shows", "/tv/top_rated", "show"),
    "airing-today-show": ("Shows airing today", "/tv/airing_today", "show"),
    "on-the-air-show": ("Shows on the air", "/tv/on_the_air", "show"),
    "list": ("TMDB list", "", "any"),
}
_LIST = re.compile(r"(?:themoviedb\.org/list/)?(\d+)")


class Tmdb(Adapter):
    key = "tmdb"
    label = "TMDB"
    fields: ClassVar[list[Field]] = [
        Field("chart", "List", "select", options=[(key, value[0]) for key, value in CHARTS.items()],
              default="trending-movie-week"),
        Field("list", "List address or ID", "text", default="", required=False,
              placeholder="https://www.themoviedb.org/list/1234", when={"chart": ["list"]}),
        Field("limit", "Titles", "number", default=20, min=1, max=200),
    ]

    def clean(self, params: dict) -> dict:
        clean = super().clean(params)
        if clean["chart"] == "list":
            found = _LIST.search(clean["list"])
            if not found:
                raise SourceError("List: paste the address or the number")
            clean["list"] = found.group(1)
        else:
            clean["list"] = ""
        return clean

    def describe(self, params: dict) -> str:
        if params["chart"] == "list":
            return f"TMDB list {params['list']}"
        return f"TMDB: {CHARTS[params['chart']][0]}"

    async def fetch(self, params: dict) -> Fetched:
        _, path, kind = CHARTS[params["chart"]]
        if params["chart"] == "list":
            path = f"/list/{params['list']}"
        rows: list[dict] = []
        page_number, pages, unreadable, ended_early = 1, 1, 0, False
        try:
            while len(rows) < params["limit"] and page_number <= min(pages, 20):
                found, pages, broken = await tmdb.page(path, kind, page_number)
                unreadable += broken
                if not found and not broken and page_number > 1:
                    ended_early = True
                    break
                rows += found
                page_number += 1
        except tmdb.TmdbError as exc:
            raise SourceError(str(exc)) from exc
        if not rows and params["chart"] == "list":
            raise SourceError("TMDB list is empty or private")
        if not pages:
            raise SourceError("TMDB returned 404")
        entries = [
            RawEntry(position=index + 1, title=row["title"], year=row["year"], kind=row["kind"],
                     ids={"tmdb": row["tmdb_id"]},
                     url=f"https://www.themoviedb.org/{'movie' if row['kind'] == 'movie' else 'tv'}/{row['tmdb_id']}")
            for index, row in enumerate(rows[: params["limit"]])
        ]
        notes = gaps(len(entries), unreadable, ended_early)
        return Fetched(entries, notes, complete=not notes)


PROVIDER_TTL = 24 * 3600
MAX_DISCOVER_PAGES = 20
DISCOVER_TYPES = [("movies", "Movies"), ("shows", "Shows")]
DISCOVER_SORTS: dict[str, tuple[str, str, str]] = {
    "popularity": ("Popularity", "popularity.desc", "popularity.desc"),
    "rating": ("Rating (highest)", "vote_average.desc", "vote_average.desc"),
    "votes": ("Most votes", "vote_count.desc", "vote_count.desc"),
    "release_desc": ("Newest", "primary_release_date.desc", "first_air_date.desc"),
    "release_asc": ("Oldest", "primary_release_date.asc", "first_air_date.asc"),
}
MONETIZATION_SCOPES: dict[str, tuple[str, str, str]] = {
    "flatrate": ("Subscription (flatrate)", "flatrate", "subscription"),
    "streaming": ("Subscription or free (with/without ads)", "flatrate|free|ads", "subscription/free"),
    "rent": ("Rental only", "rent", "rent"),
    "buy": ("Purchase only", "buy", "buy"),
    "rent_buy": ("Rent or buy", "rent|buy", "rent/buy"),
    "all": ("All (subscription, free, rent or buy)", "flatrate|free|ads|rent|buy", "all offers"),
}
_PROVIDER_ID = re.compile(r"^[1-9]\d*$")


def _discover_kind(type_value: Any) -> str:
    return "show" if type_value == "shows" else "movie"


async def watch_providers(kind: str, region: str) -> list[dict]:
    """TMDB watch providers available in a two-letter country region, cached per media type and region."""
    if not tmdb.configured():
        raise SourceError(services.missing("tmdb"))
    if kind not in ("movie", "show"):
        raise SourceError("Type: choose Movies or Shows")
    code = str(region or "").strip().upper()
    if code not in COUNTRIES:
        raise SourceError("Region: select a two-letter country code, e.g. CH")
    cache_key = f"tmdb:providers:{kind}:{code}"
    cached = cache.get(cache_key)
    if cached is not None:
        return cached
    try:
        data = await tmdb.get(
            f"/watch/providers/{tmdb.KINDS[kind]}",
            {"watch_region": code, "language": "en-US"},
        )
    except tmdb.TmdbError as exc:
        raise SourceError(str(exc)) from exc
    if data is None or not isinstance(data.get("results"), list):
        raise SourceError("TMDB sent unexpected watch provider data")
    by_id: dict[int, tuple[int, str]] = {}
    for row in data.get("results") or []:
        if not isinstance(row, dict):
            continue
        pid = row.get("provider_id")
        name = " ".join(str(row.get("provider_name") or "").split())
        if not (isinstance(pid, int) and not isinstance(pid, bool) and pid > 0 and name):
            continue
        priorities = row.get("display_priorities")
        if isinstance(priorities, dict) and isinstance(priorities.get(code), int) and not isinstance(priorities.get(code), bool):
            prio = priorities[code]
        elif isinstance(row.get("display_priority"), int) and not isinstance(row.get("display_priority"), bool):
            prio = row["display_priority"]
        else:
            prio = 9999
        current = by_id.get(pid)
        if current is None or prio < current[0]:
            by_id[pid] = (prio, name)
    ordered = sorted(by_id.items(), key=lambda item: (item[1][0], item[1][1].casefold(), item[0]))
    providers = [{"id": pid, "name": name} for pid, (_, name) in ordered]
    cache.put(cache_key, providers, PROVIDER_TTL)
    return providers


def discover_query(params: dict) -> tuple[str, str, dict[str, Any]]:
    """Build the strict allowlisted TMDB v3 Discover path and query parameters for movies or TV shows."""
    kind = _discover_kind(params["type"])
    path = f"/discover/{tmdb.KINDS[kind]}"
    _, movie_sort, tv_sort = DISCOVER_SORTS[params["sort"]]
    query: dict[str, Any] = {
        "include_adult": "false",
        "sort_by": movie_sort if kind == "movie" else tv_sort,
    }
    date_field = "primary_release_date" if kind == "movie" else "first_air_date"
    if params.get("from_year") is not None:
        query[f"{date_field}.gte"] = f"{int(params['from_year']):04d}-01-01"
    if params.get("to_year") is not None:
        query[f"{date_field}.lte"] = f"{int(params['to_year']):04d}-12-31"
    if params.get("genre"):
        ids = genre_ids(params["genre"], kind)
        query["with_genres"] = "|".join(str(gid) for gid in ids)
    if params.get("min_score") is not None:
        query["vote_average.gte"] = params["min_score"]
    if params.get("min_votes") is not None:
        query["vote_count.gte"] = int(params["min_votes"])
    if params.get("region"):
        query["watch_region"] = params["region"]
        query["with_watch_monetization_types"] = MONETIZATION_SCOPES[params["monetization"]][1]
        if params.get("provider"):
            query["with_watch_providers"] = params["provider"]
    return path, kind, query


def _format_score(value: float | int) -> str:
    return str(int(value)) if float(value).is_integer() else f"{value:g}"


class TmdbDiscover(Adapter):
    key = "tmdb_discover"
    label = "TMDB Discover"
    fields: ClassVar[list[Field]] = [
        Field("type", "Type", "select", options=DISCOVER_TYPES, default="movies"),
        Field("sort", "Sort by", "select", options=[(k, v[0]) for k, v in DISCOVER_SORTS.items()],
              default="popularity"),
        Field("genre", "Genre", "select",
              options=[("", "Any"), *[(k, v[0]) for k, v in GENRES.items()]], default="", required=False),
        Field("from_year", "From year", "number", default=None, required=False, min=1880, max=2100,
              placeholder="Any"),
        Field("to_year", "To year", "number", default=None, required=False, min=1880, max=2100,
              placeholder="Any", hint="Release year for movies, first-air year for shows."),
        Field("min_score", "Minimum score", "decimal", default=None, required=False, min=0, max=10, step=0.1,
              placeholder="0–10", hint="TMDB user score (0–10)."),
        Field("min_votes", "Minimum votes", "number", default=None, required=False, min=0, max=1_000_000,
              placeholder="Any"),
        Field("region", "Region", "select",
              options=[("", "Any region"), *[(code, code) for code in COUNTRIES]], default="", required=False,
              hint="Country for streaming or rental availability, e.g. Switzerland (CH)."),
        Field("provider", "Watch provider", "select", default="", required=False, dynamic="tmdb.providers"),
        Field("monetization", "Availability", "select",
              options=[(k, v[0]) for k, v in MONETIZATION_SCOPES.items()], default="flatrate",
              hint="Subscription vs rental/purchase scope when a region is selected."),
        Field("limit", "Titles", "number", default=20, min=1, max=200),
    ]

    def missing(self) -> str | None:
        return services.missing("tmdb")

    def clean(self, params: dict) -> dict:
        raw = dict(params or {})
        if isinstance(raw.get("region"), str):
            raw["region"] = raw["region"].strip().upper()
        clean = super().clean(raw)
        kind = _discover_kind(clean["type"])
        clean["genre"] = clean["genre"] or ""
        clean["region"] = clean["region"] or ""
        if clean["from_year"] is not None and clean["to_year"] is not None and clean["from_year"] > clean["to_year"]:
            raise SourceError("Start year is after end year")
        if clean["genre"] and not genre_ids(clean["genre"], kind):
            only_for = "movies" if kind == "show" else "shows"
            raise SourceError(f"Genre: {GENRES[clean['genre']][0]} is only available for {only_for}")
        provider = str(clean.get("provider") or "").strip()
        if provider:
            if not _PROVIDER_ID.fullmatch(provider):
                raise SourceError("Watch provider: choose a valid provider")
            if not clean["region"]:
                raise SourceError("Watch provider: choose a region first")
        clean["provider"] = provider
        if not clean["region"]:
            if raw.get("monetization") not in (None, "", "flatrate"):
                raise SourceError("Availability: choose a region first")
            clean["monetization"] = "flatrate"
        return clean

    def _provider_label(self, params: dict) -> str:
        provider = str(params.get("provider") or "").strip()
        region = str(params.get("region") or "").strip().upper()
        if not provider:
            return ""
        kind = _discover_kind(params.get("type"))
        try:
            cached = cache.get(f"tmdb:providers:{kind}:{region}")
        except Exception:
            cached = None
        if isinstance(cached, list):
            for row in cached:
                if isinstance(row, dict) and str(row.get("id")) == provider and row.get("name"):
                    return str(row["name"])
        return f"provider #{provider}"

    def describe(self, params: dict) -> str:
        kind_word = "shows" if params.get("type") == "shows" else "movies"
        genre_key = str(params.get("genre") or "")
        head = f"{GENRES[genre_key][0]} {kind_word}" if genre_key in GENRES else kind_word.capitalize()
        parts = [head]
        low, high = params.get("from_year"), params.get("to_year")
        if low is not None and high is not None:
            parts.append(str(low) if low == high else f"{low}–{high}")
        elif low is not None:
            parts.append(f"from {low}")
        elif high is not None:
            parts.append(f"up to {high}")
        if params.get("min_score") is not None:
            parts.append(f"≥ {_format_score(params['min_score'])}")
        if params.get("min_votes") is not None:
            parts.append(f"≥ {params['min_votes']} votes")
        region = str(params.get("region") or "")
        if region:
            scope = MONETIZATION_SCOPES.get(str(params.get("monetization") or "flatrate"), MONETIZATION_SCOPES["flatrate"])[2]
            if params.get("provider"):
                parts.append(f"on {self._provider_label(params)} ({region}, {scope})")
            else:
                parts.append(f"in {region} ({scope})")
        sort_key = str(params.get("sort") or "popularity")
        if sort_key in DISCOVER_SORTS and sort_key != "popularity":
            parts.append(f"by {DISCOVER_SORTS[sort_key][0].lower()}")
        return f"TMDB Discover: {', '.join(parts)}"

    async def fetch(self, params: dict) -> Fetched:
        missing = self.missing()
        if missing:
            raise SourceError(missing)
        path, kind, query = discover_query(params)
        if params.get("provider"):
            providers = await watch_providers(kind, params["region"])
            if params["provider"] not in {str(row["id"]) for row in providers}:
                raise SourceError(
                    f"Watch provider #{params['provider']} is not available for {params['type']} in {params['region']}"
                )
        limit = int(params["limit"])
        rows: list[dict] = []
        seen: set[int] = set()
        notes: list[str] = []
        complete = True
        page_number = 1
        expected_pages: int | None = None
        expected_total: int | None = None
        raw_rows_read = 0
        while len(rows) < limit and page_number <= min(
            expected_pages if expected_pages is not None else 1, MAX_DISCOVER_PAGES
        ):
            try:
                page = await tmdb.discover_page(path, kind, page_number, query)
            except tmdb.TmdbError as exc:
                if page_number == 1:
                    raise SourceError(str(exc)) from exc
                notes.append(f"Only {len(rows)} of {limit} titles read (page {page_number}): {exc}")
                complete = False
                break
            if page_number == 1:
                expected_pages = page.total_pages
                expected_total = page.total_results
            elif page.total_pages != expected_pages or page.total_results != expected_total:
                notes.append(
                    f"Only {len(rows)} of {limit} titles read (page {page_number}): "
                    f"TMDB changed totals from {expected_pages} pages/{expected_total} results "
                    f"to {page.total_pages} pages/{page.total_results} results"
                )
                complete = False
                break
            if page.invalid_rows:
                noun = "result" if page.invalid_rows == 1 else "results"
                notes.append(f"TMDB sent {page.invalid_rows} incomplete {noun} on page {page_number}")
                complete = False
            raw_rows_read += len(page.rows) + page.invalid_rows
            if not page.rows:
                if page_number == 1:
                    if page.total_results > 0 or page.total_pages > 1:
                        if complete:
                            notes.append(f"Only 0 of {limit} titles read: TMDB ended early on page 1")
                        complete = False
                else:
                    notes.append(f"Only {len(rows)} of {limit} titles read: TMDB ended early on page {page_number}")
                    complete = False
                break
            added_this_page = 0
            for row in page.rows:
                tmdb_id = int(row["tmdb_id"])
                if tmdb_id in seen:
                    continue
                seen.add(tmdb_id)
                rows.append(row)
                added_this_page += 1
                if len(rows) >= limit:
                    break
            if page_number > 1 and added_this_page == 0:
                notes.append(
                    f"Only {len(rows)} of {limit} titles read: TMDB repeated page {page_number} with no new titles"
                )
                complete = False
                break
            if expected_total is not None and raw_rows_read > expected_total:
                notes.append(f"TMDB returned more results than reported ({raw_rows_read} vs {expected_total})")
                complete = False
                break
            if (
                expected_pages is not None
                and page_number == expected_pages
                and expected_total is not None
            ):
                if raw_rows_read < expected_total:
                    notes.append(
                        f"Only {raw_rows_read} of {expected_total} reported titles read: "
                        "TMDB returned fewer results than declared"
                    )
                    complete = False
                    break
                expected_unique = min(limit, expected_total)
                if len(rows) < expected_unique:
                    notes.append(
                        f"Only {len(rows)} of {expected_unique} expected unique titles read: "
                        "TMDB returned duplicate IDs instead of expected results"
                    )
                    complete = False
                    break
            page_number += 1
        if (
            complete
            and len(rows) < limit
            and expected_pages is not None
            and page_number > MAX_DISCOVER_PAGES
            and expected_pages > MAX_DISCOVER_PAGES
        ):
            notes.append(
                f"Only {len(rows)} of {limit} unique titles read after {MAX_DISCOVER_PAGES} pages "
                f"(TMDB reported {expected_pages} pages)"
            )
            complete = False
        entries = [
            RawEntry(
                position=index + 1,
                title=row["title"],
                year=row["year"],
                kind=row["kind"],
                ids={"tmdb": row["tmdb_id"]},
                url=f"https://www.themoviedb.org/{'movie' if row['kind'] == 'movie' else 'tv'}/{row['tmdb_id']}",
            )
            for index, row in enumerate(rows[:limit])
        ]
        return Fetched(entries, notes=notes, complete=complete)
