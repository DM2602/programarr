"""Letterboxd: popular and highest rated films, public lists and watchlists, and what a member watched or liked.

Letterboxd has no open API. The lists come from its pages, which carry title and year of 28 to 100 films
each; where these leave a match open, the film's own page decides, with its links to TMDB and IMDb. What a
member watched last comes from the RSS feed, which names the TMDB IDs itself.
"""
from __future__ import annotations

import re
from email.utils import parsedate_to_datetime
from typing import ClassVar
from urllib.parse import urlsplit

import httpx
from bs4 import BeautifulSoup
from bs4.element import Tag

from .. import cache, http, jobs, settings
from ..util import safe_http_url, split_title_year
from .base import Adapter, Fetched, Field, RawEntry, SourceError, gaps, int_or_none
from .scrape import NotFound, page

SITE = "https://letterboxd.com"
CHARTS = {"popular": "Popular", "rated": "Highest rated"}
LISTS = {
    **CHARTS,
    "list": "User list",
    "watchlist": "Watchlist",
    "diary": "Recently watched",
    "films": "Watched films",
    "likes": "Liked films",
}
MEMBER = ("watchlist", "diary", "films", "likes")
PERIODS = {"week": "Week", "month": "Month", "year": "Year", "all": "All time"}
MAX_PAGES = 60
CHART_HOURS = 2
IDS_DAYS = 180
NO_IDS_DAYS = 7
NAME_DAYS = 30
# The charts' own pages load their films from here.
BROWSER = "csi/films/films-browser-list/{path}?esiAllowFilters=true"
_USER = re.compile(r"^[A-Za-z0-9_]{2,40}$")
_LIST = re.compile(r"^([A-Za-z0-9_]{2,40})/list/([\w-]+)((?:/[\w+.,-]+)*)$")
_SHORT = re.compile(r"^boxd\.it/[A-Za-z0-9]+$")
_SLUG = re.compile(r"^(?:[\w-]+|film:\d+)$")
_TMDB = re.compile(r"themoviedb\.org/(movie|tv)/(\d+)")
_IMDB = re.compile(r"imdb\.com/title/(tt\d+)")
_EMPTY = re.compile(r"\b(?:0 (?:films|titles)|no (?:films|titles)|(?:watch)?list is empty|hasn.t (?:watched|added|liked))\b",
                    re.IGNORECASE)
_ASIDE = {"sidebar", "poster-list-link", "posterlist"}  # other lists' covers next to the films


# -- pages -----------------------------------------------------------------------------------------

def _refused(status: int, text: str) -> str | None:
    """Letterboxd's own no, mostly for private lists and profiles; a Cloudflare check has no such section."""
    section = BeautifulSoup(text, "lxml").select_one("section.message") if status == 403 else None
    if section is None:
        return None
    words = section.get_text(" ", strip=True)
    if re.search(r"classified|falken|private", words, re.IGNORECASE):
        return "Letterboxd: this list or profile is private"
    return f"Letterboxd: {words[:200]}"


def _beside(item: Tag) -> bool:
    return any(parent.name in ("aside", "figure") or _ASIDE.intersection(parent.get("class") or [])
               for parent in item.parents if isinstance(parent, Tag))


def parse_films(html: str) -> tuple[list[dict], bool, str | None]:
    """The films on a page in its order (slug, title, year), whether another page follows, and the page's title."""
    soup = BeautifulSoup(html, "lxml")
    films: list[dict] = []
    seen: set[str] = set()
    for item in soup.select("[data-item-slug], [data-film-slug]"):
        slug = str(item.get("data-item-slug") or item.get("data-film-slug") or "")
        link = str(item.get("data-item-link") or item.get("data-target-link") or "/film/")
        if not _SLUG.match(slug) or slug in seen or not link.startswith("/film/") or _beside(item):
            continue
        image = item.find("img", alt=True)
        name = item.get("data-item-full-display-name") or item.get("data-item-name") or item.get("data-film-name") \
            or (image["alt"] if image else "") or slug.replace("-", " ")
        title, year = split_title_year(" ".join(str(name).split()))
        seen.add(slug)
        films.append({"slug": slug, "title": title, "year": year or int_or_none(item.get("data-film-release-year"))})
    more = soup.select_one("a.next[href]") is not None
    heading = soup.find("meta", property="og:title")
    name = " ".join(str(heading.get("content") or "").replace("\u200e", "").split()) if heading else ""
    if not films and not _EMPTY.search(soup.get_text(" ", strip=True)):
        raise SourceError("Letterboxd page without films (layout changed?)")
    return films, more, name or None


def parse_ids(html: str) -> dict:
    """The TMDB and IMDb IDs a film's page links to; kind says which of TMDB's two kinds it is there."""
    soup = BeautifulSoup(html, "lxml")
    found: dict = {}
    for link in soup.find_all("a", href=True):
        if "tmdb" not in found and (tmdb := _TMDB.search(link["href"])):
            found.update({"tmdb": int(tmdb.group(2)), "kind": "movie" if tmdb.group(1) == "movie" else "show"})
        elif "imdb" not in found and (imdb := _IMDB.search(link["href"])):
            found["imdb"] = imdb.group(1)
    body = soup.body
    if "tmdb" not in found and body and body.get("data-tmdb-type") in ("movie", "tv"):
        number = int_or_none(body.get("data-tmdb-id"))
        if number:
            found.update({"tmdb": number, "kind": "movie" if body["data-tmdb-type"] == "movie" else "show"})
    return found


def _text(item: Tag, name: str) -> str:
    tag = item.find(name)
    return " ".join(tag.get_text().split()) if tag else ""


def parse_feed(xml: str) -> list[dict]:
    """The films in a member's feed, the last watched first; reviews and diary entries of one film are one."""
    films: list[dict] = []
    for item in BeautifulSoup(xml, "xml").find_all("item"):
        title = _text(item, "letterboxd:filmTitle")
        if not title:
            continue  # a list the member made
        watched = _text(item, "letterboxd:watchedDate")
        if not watched:
            try:
                watched = parsedate_to_datetime(_text(item, "pubDate")).date().isoformat()
            except (TypeError, ValueError):
                watched = ""
        movie, show = int_or_none(_text(item, "tmdb:movieId")), int_or_none(_text(item, "tmdb:tvId"))
        films.append({"title": title, "year": int_or_none(_text(item, "letterboxd:filmYear")), "tmdb": movie or show,
                      "kind": "movie" if movie else "show" if show else None, "watched": watched,
                      "url": safe_http_url(_text(item, "link")) or ""})
    films.sort(key=lambda film: film["watched"], reverse=True)
    once: dict[tuple, dict] = {}
    for film in films:
        once.setdefault((film["kind"], film["tmdb"]) if film["tmdb"] else (film["title"], film["year"]), film)
    return list(once.values())


# -- addresses -------------------------------------------------------------------------------------

def _path_of(value: str) -> str:
    """What follows letterboxd.com/ in an address, or the text itself."""
    text = (value or "").strip()
    parts = urlsplit(text if "://" in text else f"https://{text}")
    if (parts.hostname or "").lower().removeprefix("www.") == "letterboxd.com":
        text = parts.path
    return text.strip("/")


def list_ref(value: str) -> str:
    """'name/list/list-name', with a sort order or filter that belongs to the address, or a short 'boxd.it/…'."""
    text = re.sub(r"^https?://", "", (value or "").strip()).strip("/")
    if _SHORT.match(text):
        return text
    found = _LIST.match(_path_of(value))
    if not found:
        raise SourceError("List: paste the address, e.g. https://letterboxd.com/name/list/list-name/")
    order = re.sub(r"/(?:page/\d+|detail|grid)(?=/|$)", "", found.group(3))
    return f"{found.group(1).lower()}/list/{found.group(2)}{order}"


def member(value: str) -> str:
    """The member's name from a profile address or as it is."""
    name = _path_of(value).split("/")[0].lstrip("@")
    if not _USER.match(name):
        raise SourceError("Member: enter the name from the profile's address")
    return name.lower()


async def _long_address(ref: str) -> str:
    """The list behind a short address (boxd.it), as Letterboxd's Share button gives it."""
    if not _SHORT.match(ref):
        return ref
    key = f"lb:short:{ref}"
    known = cache.get(key)
    if known:
        return known
    async with http.client(timeout=20.0, headers={"User-Agent": http.BROWSER_UA}, follow_redirects=False) as client:
        try:
            response = await client.get(f"https://{ref}")
        except httpx.HTTPError as exc:
            raise SourceError(f"Cannot reach boxd.it: {exc.__class__.__name__}") from exc
    try:
        found = list_ref(response.headers.get("location") or "")
    except SourceError:
        raise SourceError(f"https://{ref} leads to no list, paste the list's full address") from None
    cache.put(key, found, NAME_DAYS * 86400)
    return found


# -- the source ------------------------------------------------------------------------------------

class Letterboxd(Adapter):
    key = "letterboxd"
    label = "Letterboxd"
    fields: ClassVar[list[Field]] = [
        Field("chart", "List", "select", options=list(LISTS.items()), default="popular"),
        Field("period", "Period", "select", options=list(PERIODS.items()), default="week", when={"chart": ["popular"]}),
        Field("list", "List address", "text", default="", placeholder="https://letterboxd.com/name/list/list-name/",
              when={"chart": ["list"]}),
        Field("user", "Member", "text", default="", placeholder="name", when={"chart": list(MEMBER)}),
        Field("limit", "Titles", "number", default=100, min=1, max=1000),
    ]

    def clean(self, params: dict) -> dict:
        clean = super().clean(params)
        chart = clean["chart"]
        clean["period"] = clean["period"] if chart == "popular" else "week"
        clean["list"] = list_ref(clean["list"]) if chart == "list" else ""
        clean["user"] = member(clean["user"]) if chart in MEMBER else ""
        return clean

    def describe(self, params: dict) -> str:
        chart = params["chart"]
        if chart == "popular":
            return f"Letterboxd popular films – {PERIODS[params['period']].lower()}"
        if chart == "rated":
            return "Letterboxd highest rated films"
        if chart == "list":
            return cache.get(f"lb:name:{params['list']}") or f"Letterboxd list {params['list'].replace('/list/', '/')}"
        return f"Letterboxd {LISTS[chart].lower()} – {params['user']}"

    def name(self, params: dict) -> str:
        return {"popular": "Letterboxd Popular", "rated": "Letterboxd Highest rated"}.get(params["chart"]) \
            or self.describe(params)

    @staticmethod
    def _delay() -> float:
        try:
            return max(0.0, float(settings.get("letterboxd_delay")))
        except (TypeError, ValueError):
            return 1.0

    async def _page(self, path: str) -> str:
        base = (settings.get("letterboxd_base") or SITE).rstrip("/")
        return await page(f"{base}/{path}", self._delay(), "Letterboxd", _refused)

    async def _chart_page(self, path: str) -> dict:
        """One page of a chart, kept for two hours."""
        key = f"lb:page:{path}"
        found = cache.get(key)
        if found is None:
            films, more, _ = parse_films(await self._page(BROWSER.format(path=path)))
            found = {"films": films, "more": more}
            cache.put(key, found, CHART_HOURS * 3600)
        return found

    async def _films(self, path: str, limit: int, chart: bool = False,
                     name_key: str | None = None) -> tuple[list[dict], bool]:
        """The first films of a list, page by page, and whether it ended before the last page it announced."""
        films: list[dict] = []
        ended_early = False
        for number in range(1, MAX_PAGES + 1):
            address = path if number == 1 else f"{path}page/{number}/"
            jobs.progress(message=f"Reading page {number}" if number > 1 else None)
            if chart:
                found = await self._chart_page(address)
                rows, more = found["films"], found["more"]
            else:
                rows, more, name = parse_films(await self._page(address))
                if name and name_key:
                    cache.put(name_key, name[:200], NAME_DAYS * 86400)
                    name_key = None
            films += rows
            ended_early = not rows and number > 1
            if not more or not rows or len(films) >= limit:
                break
        return films[:limit], ended_early

    async def _diary(self, user: str, limit: int) -> Fetched:
        films = parse_feed(await self._page(f"{user}/rss/"))
        return Fetched([
            RawEntry(position=position, title=film["title"], year=film["year"], kind=film["kind"],
                     ids={"tmdb": film["tmdb"]} if film["tmdb"] else {}, url=film["url"] or None,
                     extra={"watched": film["watched"]} if film["watched"] else {})
            for position, film in enumerate(films[:limit], start=1)
        ])

    async def fetch(self, params: dict) -> Fetched:
        chart, user, limit = params["chart"], params["user"], params["limit"]
        try:
            if chart == "diary":
                return await self._diary(user, limit)
            if chart == "popular":
                period = "" if params["period"] == "all" else f"this/{params['period']}/"
                films, ended_early = await self._films(f"popular/{period}", limit, chart=True)
            elif chart == "rated":
                films, ended_early = await self._films("by/rating/", limit, chart=True)
            elif chart == "list":
                address = f"{await _long_address(params['list'])}/"
                films, ended_early = await self._films(address, limit, name_key=f"lb:name:{params['list']}")
            else:
                address = {"watchlist": f"{user}/watchlist/", "films": f"{user}/films/by/date/",
                           "likes": f"{user}/likes/films/"}[chart]
                films, ended_early = await self._films(address, limit)
        except NotFound:
            if chart in CHARTS:
                raise
            raise SourceError(f"Letterboxd has no list {params['list']}" if chart == "list"
                              else f"Letterboxd has no member {user}") from None
        entries = []
        for position, film in enumerate(films, start=1):
            entry = RawEntry(position=position, title=film["title"], year=film["year"],
                             url=f"{SITE}/film/{film['slug']}/", extra={"slug": film["slug"]})
            _take(entry, cache.get(f"lb:film:{film['slug']}"))
            entries.append(entry)
        notes = gaps(len(entries), ended_early=ended_early)
        return Fetched(entries, notes, complete=not notes)

    async def identify(self, entry: RawEntry) -> bool:
        slug = entry.extra.get("slug")
        if not slug or entry.ids:
            return False
        key = f"lb:film:{slug}"
        ids = cache.get(key)
        if ids is None:
            try:
                ids = parse_ids(await self._page(f"film/{slug}/"))
            except NotFound:
                ids = {}
            cache.put(key, ids, (IDS_DAYS if ids else NO_IDS_DAYS) * 86400)
        return _take(entry, ids)


def _take(entry: RawEntry, ids: dict | None) -> bool:
    """IDs from a film's page for an entry; True if there were any."""
    if not ids:
        return False
    entry.kind = ids.get("kind")
    entry.ids = {name: ids[name] for name in ("tmdb", "imdb") if ids.get(name)}
    return True
