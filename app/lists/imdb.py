"""IMDb: the Top 250 and most popular charts, public lists and watchlists, advanced searches and keywords.

All of it comes from the interface imdb.com itself uses (api.graphql.imdb.com); the site's pages answer
programs with a browser check. Charts and searches are written out as queries. Lists run as the queries
IMDb stores for its own list pages, named by a hash that changes now and then: then the current one comes
from Kometa's IMDb-Hash repository (github.com/Kometa-Team/IMDb-Hash), or the query is written out too.
"""
from __future__ import annotations

import json
import re
from calendar import monthrange
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from typing import Any, ClassVar
from urllib.parse import parse_qsl, urlencode, urlsplit

import httpx

from .. import cache, http, settings
from ..util import plural
from .base import Adapter, Fetched, Field, RawEntry, SourceError, gaps, int_or_none

CHARTS = {
    "top-movies": ("Top 250 movies", "TOP_RATED_MOVIES"),
    "top-shows": ("Top 250 TV shows", "TOP_RATED_TV_SHOWS"),
    "popular-movies": ("Most popular movies", "MOST_POPULAR_MOVIES"),
    "popular-shows": ("Most popular TV shows", "MOST_POPULAR_TV_SHOWS"),
}
# IMDb's title types and what they are on TMDB; None: a movie or a show there, the IMDb ID decides.
KINDS = {
    "movie": "movie", "tvMovie": "movie", "video": "movie", "short": "movie", "tvSpecial": None, "tvShort": None,
    "tvSeries": "show", "tvMiniSeries": "show",
}
# On IMDb's lists too, but neither a movie nor a show.
OTHERS = ("tvEpisode", "videoGame", "musicVideo", "podcastSeries", "podcastEpisode")
TYPES = {"movies": ["movie", "tvMovie", "tvSpecial", "video"], "shows": ["tvSeries", "tvMiniSeries"]}
SORTS = {
    "popularity": ("Popularity", "POPULARITY", "ASC"),  # 1 is the most popular title
    "rating": ("Rating", "USER_RATING", "DESC"),
    "votes": ("Votes", "USER_RATING_COUNT", "DESC"),
    "newest": ("Newest", "RELEASE_DATE", "DESC"),
}
# Stored queries: name, the variable for the list, where the answer is, the hash's file at Kometa, the hash.
STORED = {
    "list": ("TitleListMainPage", "lsConst", "list", "LIST_HASH",
             "dc98c1b896ffcb97e619b888d27721ff40fea6985fd022bca920615ed744ee0b"),  # pragma: allowlist secret
    "watchlist": ("WatchListPageRefiner", "urConst", "predefinedList", "WATCHLIST_HASH",
                  "bd16984d2dec070e278187d502321c785bdf3d7771b172cc4b72002a4a6ce715"),  # pragma: allowlist secret
}
TITLE = "id titleText { text } releaseYear { year } titleType { id }"
SEARCH_PAGE = 250
LIST_PAGE = 100
MAX_PAGES = 50
NAME_DAYS = 30
WRITTEN = "written"  # instead of a hash: IMDb knows none of the ones we have
WRITTEN_HOURS = 6
NOT_FOUND, FORBIDDEN = "RESOURCE_NOT_FOUND", "FORBIDDEN"
_LIST = re.compile(r"(?:^|/list/)(ls\d+)(?![\w.])")
_USER = re.compile(r"(?:^|/user/)(ur\d+|p\.[a-z0-9]+)(?![\w.])", re.IGNORECASE)
_HASH = re.compile(r"^[0-9a-f]{64}$")


class ImdbError(SourceError):
    """IMDb answered with an error; code is IMDb's own name for it."""

    def __init__(self, message: str, code: str = ""):
        super().__init__(message)
        self.code = code


# -- requests --------------------------------------------------------------------------------------

class Word(str):
    """A fixed word of IMDb's interface, written without quotes."""


def literal(value: Any) -> str:
    """A value the way GraphQL writes it inside a query."""
    if isinstance(value, dict):
        return "{" + ", ".join(f"{key}: {literal(part)}" for key, part in value.items()) + "}"
    if isinstance(value, list):
        return "[" + ", ".join(literal(part) for part in value) + "]"
    if isinstance(value, Word):
        return str(value)
    return json.dumps(value, ensure_ascii=False)


def _dig(data: Any, *keys: str) -> Any:
    for key in keys:
        data = data.get(key) if isinstance(data, dict) else None
    return data


async def _post(body: dict) -> dict:
    """One question to IMDb; the answer's data, or an error with IMDb's reason."""
    headers = {
        "Accept": "application/json",
        "User-Agent": http.BROWSER_UA,  # as for every site read without an open API
        "x-imdb-client-name": "imdb-web-next",  # IMDb refuses requests that name no client
        "x-imdb-user-country": "US",  # titles in English, like the ones from TMDB
        "x-imdb-user-language": "en-US",
    }
    async with http.client(timeout=40.0, headers=headers) as client:
        try:
            response = await client.post(settings.get("imdb_api"), json=body)
        except httpx.HTTPError as exc:
            raise SourceError(f"Cannot reach IMDb: {exc.__class__.__name__}") from exc
    try:
        answer = response.json()
    except ValueError:
        answer = None
    data = _dig(answer, "data")
    if isinstance(data, dict) and any(value is not None for value in data.values()):
        return data  # one broken title in a list comes with an error next to all the others
    errors = _dig(answer, "errors")
    if isinstance(errors, list) and errors:  # sent with 200 as well as with 400
        code = str(_dig(errors[0], "extensions", "code") or "")
        message = str(_dig(errors[0], "message") or code or "unknown error")
        raise ImdbError(f"IMDb: {message[:200]}", code)
    if response.headers.get("x-amzn-waf-action") or response.status_code == 403:
        raise SourceError("IMDb refuses requests from this address (bot check)")
    if response.status_code == 429:
        raise SourceError("IMDb asks to slow down, try again later")
    if response.status_code >= 400:
        raise SourceError(f"IMDb returned {response.status_code}")
    if not isinstance(data, dict):
        raise SourceError("IMDb: unexpected answer")
    return data


async def _current_hash(name: str) -> str | None:
    """The hash Kometa keeps up to date, or None."""
    base = str(settings.get("imdb_hashes") or "").rstrip("/")
    try:
        async with http.client(timeout=20.0) as client:
            response = await client.get(f"{base}/{name}")
    except httpx.HTTPError:
        return None
    text = response.text.strip().lower() if response.status_code == 200 else ""
    return text if _HASH.match(text) else None


def _written(kind: str, variables: dict) -> str:
    """The stored query for a list, written out, with an answer of the same shape."""
    _, variable, root, _, _ = STORED[kind]
    which = f"{'id' if kind == 'list' else 'classType: WATCH_LIST, userId'}: {literal(variables[variable])}"
    after = f", after: {literal(variables['after'])}" if variables.get("after") else ""
    order = literal({name: Word(value) for name, value in variables["sort"].items()})
    return (f"{{ {root}({which}) {{ name {{ originalText }} "
            f"titleListItemSearch(first: {variables['first']}{after}, sort: {order}) "
            f"{{ pageInfo {{ hasNextPage endCursor }} edges {{ listItem: title {{ {TITLE} }} }} }} }} }}")


async def _list_page(kind: str, variables: dict) -> dict:
    """One page of a list: by IMDb's stored query, with a new hash when IMDb no longer knows ours, else written out."""
    operation, _, _, file, built_in = STORED[kind]

    async def ask(digest: str) -> dict | None:
        try:
            return await _post({"operationName": operation, "variables": variables,
                                "extensions": {"persistedQuery": {"version": 1, "sha256Hash": digest}}})
        except ImdbError as exc:
            if "persisted" in f"{exc.code} {exc}".lower():
                return None
            raise

    known = cache.get(f"imdb:{file}") or built_in
    if known != WRITTEN:
        data = await ask(known)
        if data is not None:
            return data
        current = await _current_hash(file)
        data = await ask(current) if current and current != known else None
        if data is not None:
            cache.put(f"imdb:{file}", current, NAME_DAYS * 86400)
            return data
    try:
        data = await _post({"query": _written(kind, variables)})
    except ImdbError as exc:
        if exc.code in (NOT_FOUND, FORBIDDEN):
            raise
        raise SourceError("IMDb changed how its lists are read, try again later") from exc
    cache.put(f"imdb:{file}", WRITTEN, WRITTEN_HOURS * 3600)
    return data


# -- advanced searches -----------------------------------------------------------------------------

_TITLE_TYPES = {
    "feature": "movie", "movie": "movie", "tv_series": "tvSeries", "tv_miniseries": "tvMiniSeries",
    "mini_series": "tvMiniSeries", "tv_movie": "tvMovie", "tv_special": "tvSpecial", "tv_short": "tvShort",
    "tvshort": "tvShort", "short": "short", "video": "video", "tv_episode": "tvEpisode", "video_game": "videoGame",
    "game": "videoGame", "music_video": "musicVideo", "podcast_series": "podcastSeries",
    "podcast_episode": "podcastEpisode",
}
_GENRES = {name.lower(): name for name in (
    "Action", "Adult", "Adventure", "Animation", "Biography", "Comedy", "Crime", "Documentary", "Drama", "Family",
    "Fantasy", "Film-Noir", "Game-Show", "History", "Horror", "Music", "Musical", "Mystery", "News", "Reality-TV",
    "Romance", "Sci-Fi", "Short", "Sport", "Talk-Show", "Thriller", "War", "Western")}
_SEARCH_SORTS = {
    "moviemeter": "POPULARITY", "alpha": "TITLE_REGIONAL", "user_rating": "USER_RATING",
    "num_votes": "USER_RATING_COUNT", "boxoffice_gross_us": "BOX_OFFICE_GROSS_DOMESTIC", "runtime": "RUNTIME",
    "year": "YEAR", "release_date": "RELEASE_DATE",
}
_EVENTS = {"oscar": "ev0000003", "emmy": "ev0000223", "golden_globe": "ev0000292", "razzie": "ev0000558"}
_AWARD_GROUP = re.compile(r"^(oscar|emmy|golden_globe|razzie)_(winner|nominee)s?$")
_BEST_GROUP = re.compile(r"^(?:oscar_)?best_(picture|director)_(winner|nominee)s?$")
_REGISTRY_GROUP = re.compile(r"^national_film_(?:registry|preservation_board_winners?)$")
_RANKED_GROUP = re.compile(r"^(top|bottom)_(\d+)$")
# Not a filter: where the visitor came from, the page's looks, how far it was scrolled.
_NO_FILTER = re.compile(r"^(?:explore|ref_?|view|count|start|page|pf_rd_\w+)$")


def _no(what: str) -> SourceError:
    return SourceError(f"Search: {what}")


def _title_type(value: str) -> str:
    if value.lower() not in _TITLE_TYPES:
        raise _no(f"unknown title type {value}")
    return _TITLE_TYPES[value.lower()]


def _genre(value: str) -> str:
    name = value.lower().replace("_", "-")
    if name not in _GENRES:
        raise _no(f"unknown genre {value}")
    return _GENRES[name]


def keyword(value: str) -> str:
    """As IMDb writes its keywords: "Time Loop" -> "time-loop"."""
    return re.sub(r"[\s_-]+", "-", value.strip().lower()).strip("-")


def _number_of(prefix: str) -> Callable[[str], str]:
    """An IMDb number such as co0002663."""
    def check(value: str) -> str:
        if not re.fullmatch(prefix + r"\d+", value):
            raise _no(f"cannot use {value}")
        return value
    return check


def _certificate(value: str) -> dict:
    region, _, rating = value.partition(":")
    if not region or not rating:
        raise _no(f"cannot use the certificate {value}")
    return {"rating": rating, "region": region.upper()}


def _day(value: str, last: bool) -> str:
    """2024, 2024-05 or 2024-05-17 as a day: the first or the last one of the period."""
    try:
        parts = [int(part) for part in value.split("-")]
        year, month, day = [*parts, *[None] * (3 - len(parts))]
        month = month or (12 if last else 1)
        return date(year, month, day or (monthrange(year, month)[1] if last else 1)).isoformat()
    except (TypeError, ValueError):
        raise _no(f"cannot read the date {value}") from None


def _amount(value: str, last: bool = False) -> int | float:
    try:
        number = float(value)
    except ValueError:
        raise _no(f"cannot read the number {value}") from None
    return int(number) if number.is_integer() else number


# Lists of values: the filter, where wanted and where excluded values go, how a value is written.
_VALUES: dict[str, tuple[str, str, str | None, Callable[[str], Any]]] = {
    "title_type": ("titleTypeConstraint", "anyTitleTypeIds", "excludeTitleTypeIds", _title_type),
    "genres": ("genreConstraint", "allGenreIds", "excludeGenreIds", _genre),
    "keywords": ("keywordConstraint", "allKeywords", "excludeKeywords", keyword),
    "interests": ("interestConstraint", "allInterestIds", "excludeInterestIds", _number_of("in")),
    "countries": ("originCountryConstraint", "allCountries", "excludeCountries", str.upper),
    "country_of_origin": ("originCountryConstraint", "anyPrimaryCountries", None, str.upper),
    "languages": ("languageConstraint", "allLanguages", "excludeLanguages", str.lower),
    "primary_language": ("languageConstraint", "anyPrimaryLanguages", None, str.lower),
    "companies": ("creditedCompanyConstraint", "anyCompanyIds", None, _number_of("co")),
    "role": ("titleCreditsConstraint", "allCredits", "excludeCredits", lambda value: {"nameId": _number_of("nm")(value)}),
    "characters": ("characterConstraint", "anyCharacterNames", None, str.lower),
    "certificates": ("certificateConstraint", "anyRegionCertificateRatings", None, _certificate),
    "lists": ("listConstraint", "inAllLists", "notInAnyList", _number_of("ls")),
    "locations": ("filmingLocationConstraint", "allLocations", None, str.lower),
    "plot": ("plotMatchingConstraint", "allPlotTextTerms", None, str.lower),
}
# From-to filters: the filter, its part, the names of both ends, how an end is written.
_RANGES: dict[str, tuple[str, str, str, str, Callable[..., Any]]] = {
    "release_date": ("releaseDateConstraint", "releaseDateRange", "start", "end", _day),
    "year": ("releaseDateConstraint", "releaseDateRange", "start", "end", _day),
    "user_rating": ("userRatingsConstraint", "aggregateRatingRange", "min", "max", _amount),
    "num_votes": ("userRatingsConstraint", "ratingsCountRange", "min", "max", _amount),
    "runtime": ("runtimeConstraint", "runtimeRangeMinutes", "min", "max", _amount),
    "moviemeter": ("", "", "min", "max", _amount),
}
_SAID = {"release_date": "released", "year": "released", "user_rating": "rating", "num_votes": "votes",
         "runtime": "minutes", "moviemeter": "popularity"}


def _filters(address: str) -> list[tuple[str, str]]:
    """The filters of a search address, without what only concerns the page."""
    text = (address or "").strip()
    parts = urlsplit(text if "://" in text else f"https://{text}")
    host = (parts.hostname or "").lower()
    if (host != "imdb.com" and not host.endswith(".imdb.com")) or "/search/title" not in parts.path:
        raise SourceError("Search: paste the address, e.g. https://www.imdb.com/search/title/?genres=horror")
    found = [(name, value.strip()) for name, value in parse_qsl(parts.query) if value.strip(" ,")]
    return [(name, value) for name, value in found if not _NO_FILTER.match(name)]


def search_address(address: str) -> str:
    """The same search as a short address; raises SourceError for filters Programarr cannot pass on."""
    filters = _filters(address)
    if not filters:
        raise SourceError("Search: the address has no filters")
    parse_search(filters)
    return f"https://www.imdb.com/search/title/?{urlencode(filters, safe=',!:')}"


def _ends(name: str, value: str) -> tuple[str, str]:
    """Both ends of "7,10", "7," or ",10"; a single value stands for both."""
    ends = [part.strip() for part in value.split(",")]
    if len(ends) > 2:
        raise _no(f"cannot read {name}={value}")
    return ends[0], ends[-1]


def _group(value: str) -> tuple[dict | None, dict | None]:
    """An IMDb title group: (place in a ranking, award)."""
    name = value.lower()
    if found := _RANKED_GROUP.match(name):
        ranking = "TOP_RATED_MOVIES" if found.group(1) == "top" else "LOWEST_RATED_MOVIES"
        return {"rankRange": {"max": int(found.group(2))}, "rankedTitleListType": Word(ranking)}, None
    if found := _AWARD_GROUP.match(name):
        award: dict[str, Any] = {"eventId": _EVENTS[found.group(1)]}
        won = found.group(2) == "winner"
    elif found := _BEST_GROUP.match(name):
        award = {"eventId": _EVENTS["oscar"], "searchAwardCategoryId": f"best{found.group(1).capitalize()}"}
        won = found.group(2) == "winner"
    elif _REGISTRY_GROUP.match(name):
        award, won = {"eventId": "ev0000468"}, False
    else:
        raise _no(f"unknown title group {value}")
    if won:
        award["winnerFilter"] = Word("WINNER_ONLY")
    return None, award


def parse_search(filters: list[tuple[str, str]]) -> tuple[dict, dict]:
    """The filters of a search address as IMDb's interface takes them: (constraints, sort)."""
    constraints: dict[str, dict] = {}
    rankings: list[dict] = []
    awards: list[dict] = []
    sort = {"sortBy": Word("POPULARITY"), "sortOrder": Word("ASC")}
    unknown: list[str] = []
    for name, value in filters:
        negated = name.startswith("!") or name.endswith("!")
        name = name.strip("!")
        if name in _VALUES:
            constraint, wanted, excluded, write = _VALUES[name]
            for part in (part.strip() for part in value.split(",")):
                not_this = negated or part.startswith("!")
                part = part.lstrip("!").strip()
                if not part:
                    continue
                if name == "lists" and part.lower() == "watchlist":
                    raise _no("your own watchlist needs an IMDb account, use its address as a list instead")
                field = excluded if not_this else wanted
                if field is None:
                    raise _no(f"cannot exclude {name.replace('_', ' ')}")
                constraints.setdefault(constraint, {}).setdefault(field, []).append(write(part))
        elif name in _RANGES and not negated:
            constraint, part, low, high, write = _RANGES[name]
            first, last = _ends(name, value)
            ends = {key: write(end, is_last) for key, end, is_last in ((low, first, False), (high, last, True)) if end}
            if name == "moviemeter":
                rankings.append({"rankRange": ends, "rankedTitleListType": Word("TITLE_METER")})
            else:
                constraints.setdefault(constraint, {})[part] = ends
        elif name == "groups" and not negated and "!" not in value:
            for part in filter(None, (part.strip() for part in value.split(","))):
                ranking, award = _group(part)
                rankings += [ranking] if ranking else []
                awards += [award] if award else []
        elif name == "title" and not negated:
            constraints["titleTextConstraint"] = {"searchTerm": value}
        elif name == "adult":
            if value.lower() == "include":
                constraints["explicitContentConstraint"] = {"explicitContentFilter": Word("INCLUDE_ADULT")}
        elif name == "sort":
            by, _, order = value.partition(",")
            if by not in _SEARCH_SORTS or order not in ("", "asc", "desc"):
                raise _no(f"cannot sort by {value}")
            sort = {"sortBy": Word(_SEARCH_SORTS[by]), "sortOrder": Word((order or "asc").upper())}
        elif name.replace("_", " ") not in unknown:
            unknown.append(name.replace("_", " "))
    if unknown:
        raise _no(f"IMDb's {'filter' if len(unknown) == 1 else 'filters'} {', '.join(unknown)} cannot be used here")
    if rankings:
        constraints["rankedTitleListConstraint"] = {"allRankedTitleLists": rankings}
    if awards:
        constraints["awardConstraint"] = {"allEventNominations": awards}
    types = constraints.get("titleTypeConstraint", {})
    left_out = types.get("excludeTitleTypeIds", [])
    chosen = [kind for kind in types.get("anyTitleTypeIds") or KINDS if kind in KINDS and kind not in left_out]
    if not chosen:
        raise _no("only movies and shows can be used, not episodes, games or podcasts")
    constraints["titleTypeConstraint"] = {"anyTitleTypeIds": chosen}
    return constraints, sort


def _describe_search(address: str) -> str:
    """The search in a few words: "feature, horror, rating 7–"."""
    said = []
    for name, value in _filters(address):
        if name in _RANGES:
            first, last = _ends(name, value)
            said.append(f"{_SAID[name]} {first if first == last else f'{first}–{last}'}")
        elif name not in ("sort", "adult"):
            words = [part.strip() for part in value.split(",") if part.strip()]
            said += [("not " if "!" in name or word.startswith("!") else "") + word.lstrip("!").replace("_", " ")
                     for word in words]
    return ", ".join(said)


# -- the source ------------------------------------------------------------------------------------

def list_ref(value: str) -> str:
    """'ls…' for a list, 'ur…' or 'p.…' for a user's watchlist."""
    text = (value or "").strip()
    if found := _LIST.search(text):
        return found.group(1)
    found = _USER.search(text)
    if found and "/ratings" not in text and "/reviews" not in text:
        return found.group(1)
    raise SourceError("List: paste the address, e.g. https://www.imdb.com/list/ls123456789/ or "
                      "https://www.imdb.com/user/ur12345678/watchlist/")


async def _user_id(profile: str) -> str:
    """The number behind a profile address with p.…, which watchlists are read by."""
    key = f"imdb:user:{profile}"
    known = cache.get(key)
    if known:
        return known
    data = await _post({"query": f"{{ userProfile(input: {{profileId: {literal(profile)}}}) {{ userId }} }}"})
    user = _dig(data, "userProfile", "userId")
    if not user:
        raise SourceError(f"IMDb has no user {profile}")
    cache.put(key, str(user), NAME_DAYS * 86400)
    return str(user)


class Imdb(Adapter):
    key = "imdb"
    label = "IMDb"
    fields: ClassVar[list[Field]] = [
        Field("chart", "List", "select", default="top-movies",
              options=[*((key, value[0]) for key, value in CHARTS.items()), ("list", "User list or watchlist"),
                       ("search", "Advanced search"), ("keywords", "Keywords")]),
        Field("list", "List address", "text", default="", placeholder="https://www.imdb.com/list/ls123456789/",
              when={"chart": ["list"]}),
        Field("search", "Search address", "text", default="", when={"chart": ["search"]},
              placeholder="https://www.imdb.com/search/title/?title_type=feature&genres=horror"),
        Field("keywords", "Keywords", "tokens", default=[], placeholder="time-loop", when={"chart": ["keywords"]},
              suggestions=["christmas", "halloween", "heist", "time-loop", "time-travel", "vampire", "zombie"]),
        Field("match", "Match", "select", default="any", options=[("any", "Any keyword"), ("all", "All keywords")],
              when={"chart": ["keywords"]}),
        Field("type", "Type", "select", default="movies", when={"chart": ["keywords"]},
              options=[("movies", "Movies"), ("shows", "Shows"), ("both", "Both")]),
        Field("sort", "Order", "select", default="popularity", when={"chart": ["keywords"]},
              options=[(key, value[0]) for key, value in SORTS.items()]),
        Field("votes", "Minimum votes", "number", required=False, min=1, max=10_000_000, when={"chart": ["keywords"]}),
        Field("limit", "Titles", "number", default=250, min=1, max=1000),
    ]

    def clean(self, params: dict) -> dict:
        clean = super().clean(params)
        chart = clean["chart"]
        clean["list"] = list_ref(clean["list"]) if chart == "list" else ""
        clean["search"] = search_address(clean["search"]) if chart == "search" else ""
        if chart == "keywords":
            clean["keywords"] = list(dict.fromkeys(filter(None, map(keyword, clean["keywords"]))))
            if not clean["keywords"]:
                raise SourceError("Keywords: add at least one")
        else:
            clean.update({"keywords": [], "match": "any", "type": "movies", "sort": "popularity", "votes": None})
        return clean

    def describe(self, params: dict) -> str:
        chart = params["chart"]
        if chart == "list":
            ref = params["list"]
            return cache.get(f"imdb:name:{ref}") or f"IMDb {'list' if ref.startswith('ls') else 'watchlist'} {ref}"
        if chart == "search":
            return f"IMDb search: {_describe_search(params['search'])}"
        if chart == "keywords":
            words = (" and " if params["match"] == "all" else ", ").join(
                word.replace("-", " ") for word in params["keywords"])
            kinds = {"movies": "movies", "shows": "shows"}.get(params["type"], "movies and shows")
            return f"IMDb {kinds} with {words}"
        name = CHARTS[chart][0]
        return f"IMDb {name[0].lower() + name[1:] if name.startswith('Most') else name}"

    def name(self, params: dict) -> str:
        """Without movies or shows: a title and a library are one or the other anyway."""
        if params["chart"] in CHARTS:
            return "IMDb Top 250" if params["chart"].startswith("top") else "IMDb Popular"
        return self.describe(params)

    async def fetch(self, params: dict) -> Fetched:
        chart, limit = params["chart"], params["limit"]
        if chart == "list":
            read = await self._list(params["list"], limit)
        elif chart in CHARTS:
            data = await _post({"query": f"{{ chartTitles(chart: {{chartType: {CHARTS[chart][1]}}}, "
                                         f"first: {min(limit, SEARCH_PAGE)}) {{ edges {{ node {{ {TITLE} }} }} }} }}"})
            read = _Read()
            read.take([_dig(edge, "node") for edge in _edges(data, "chartTitles")])
            if not read.rows:
                raise SourceError("IMDb sent an empty chart")
        else:
            if chart == "search":
                constraints, sort = parse_search(_filters(params["search"]))
            else:
                constraints, sort = self._keywords(params)
            read = await self._search(constraints, sort, limit)
        entries = []
        for position, row in enumerate(read.rows[:limit], start=1):
            entries.append(RawEntry(
                position=position,
                title=_dig(row, "titleText", "text") or "",
                year=int_or_none(_dig(row, "releaseYear", "year")),
                kind=KINDS.get(_dig(row, "titleType", "id") or ""),
                ids={"imdb": row["id"]},
                url=f"https://www.imdb.com/title/{row['id']}/",
            ))
        if not entries and chart in ("search", "keywords"):
            # Nothing found is more often a typo than the answer: a mirrored collection keeps its titles.
            return Fetched([], ["IMDb found no titles"], complete=False)
        notes = gaps(len(entries), read.unreadable, read.ended_early)
        complete = not notes
        if read.left_out:
            notes.append(f"Left out: {plural(read.left_out, 'episode, game or podcast', 'episodes, games or podcasts')}")
        return Fetched(entries, notes, complete)

    @staticmethod
    def _keywords(params: dict) -> tuple[dict, dict]:
        types = TYPES["movies"] + TYPES["shows"] if params["type"] == "both" else TYPES[params["type"]]
        constraints: dict[str, dict] = {
            "titleTypeConstraint": {"anyTitleTypeIds": types},
            "keywordConstraint": {"allKeywords" if params["match"] == "all" else "anyKeywords": params["keywords"]},
        }
        if params.get("votes"):
            constraints["userRatingsConstraint"] = {"ratingsCountRange": {"min": params["votes"]}}
        if params["sort"] == "newest":  # else announced titles come first
            today = date.today().isoformat()  # noqa: DTZ011 - the container's day
            constraints["releaseDateConstraint"] = {"releaseDateRange": {"end": today}}
        _, by, order = SORTS[params["sort"]]
        return constraints, {"sortBy": Word(by), "sortOrder": Word(order)}

    @staticmethod
    async def _search(constraints: dict, sort: dict, limit: int) -> _Read:
        read = _Read()
        after = ""
        for _ in range(MAX_PAGES):
            place = f", after: {literal(after)}" if after else ""
            data = await _post({"query": (
                f"{{ advancedTitleSearch(first: {min(SEARCH_PAGE, limit - len(read.rows))}{place}, sort: {literal(sort)}, "
                f"constraints: {literal(constraints)}) {{ pageInfo {{ hasNextPage endCursor }} "
                f"edges {{ node {{ title {{ {TITLE} }} }} }} }} }}")})
            read.take([_dig(edge, "node", "title") for edge in _edges(data, "advancedTitleSearch")])
            after = "" if len(read.rows) >= limit else read.next(data, "advancedTitleSearch")
            if not after:
                break
        return read

    @staticmethod
    async def _list(ref: str, limit: int) -> _Read:
        """A list in its own order; a watchlist with the newest titles first."""
        kind = "list" if ref.startswith("ls") else "watchlist"
        _, variable, root, _, _ = STORED[kind]
        order = {"by": "LIST_ORDER", "order": "ASC"} if kind == "list" else {"by": "DATE_ADDED", "order": "DESC"}
        variables = {"locale": "en-US", "first": LIST_PAGE, "isInPace": False, "sort": order,
                     variable: await _user_id(ref) if ref.startswith("p.") else ref}
        read = _Read()
        for _ in range(MAX_PAGES):
            try:
                data = await _list_page(kind, variables)
            except ImdbError as exc:
                if exc.code == NOT_FOUND:
                    raise SourceError(f"IMDb has no {kind} {ref}") from exc
                if exc.code == FORBIDDEN:
                    raise SourceError(f"IMDb: this {kind} is private") from exc
                raise
            if not isinstance(data.get(root), dict):
                raise SourceError(f"IMDb has no public {kind} {ref}")
            read.take([_dig(edge, "listItem") for edge in _edges(data, root, "titleListItemSearch")])
            name = " ".join(str(_dig(data, root, "name", "originalText") or "").split())
            if name and kind == "list":
                cache.put(f"imdb:name:{ref}", name[:200], NAME_DAYS * 86400)
            after = "" if len(read.rows) >= limit else read.next(data, root, "titleListItemSearch")
            if not after:
                break
            variables["after"] = after
        return read


def _edges(data: dict, *path: str) -> list[dict]:
    edges = _dig(data, *path, "edges")
    if not isinstance(edges, list):
        raise SourceError("IMDb: unexpected answer")
    return edges


@dataclass
class _Read:
    """A list as far as IMDb sent it."""
    rows: list[dict] = field(default_factory=list)  # its movies and shows
    left_out: int = 0  # episodes, games and podcasts
    unreadable: int = 0
    ended_early: bool = False

    def take(self, titles: list[Any]) -> None:
        known = [title for title in titles if isinstance(title, dict) and title.get("id")]
        usable = [title for title in known if _dig(title, "titleType", "id") not in OTHERS]
        self.rows += usable
        self.left_out += len(known) - len(usable)
        self.unreadable += len(titles) - len(known)  # a broken title comes with an error next to all the others

    def next(self, data: dict, *path: str) -> str:
        """Where the next page starts; empty after the last one, and when IMDb names none although it has more."""
        info = _dig(data, *path, "pageInfo")
        if not _dig(info, "hasNextPage"):
            return ""
        after = str(_dig(info, "endCursor") or "")
        self.ended_early = not after or not _edges(data, *path)
        return "" if self.ended_early else after
