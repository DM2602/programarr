"""MediUX through its public REST API (api.mediux.io), read the way AURA 1.0 reads it.

Sets and images are public: no account is needed. Every answer is kept with its ETag; once it is older
than FRESH_FOR, or a check asks for a fresh one, MediUX is asked with If-None-Match and answers 304 when
nothing changed. A 429 or 503 pauses every MediUX request for as long as MediUX asks.

An image never changes on MediUX: a new file is a new image with a new ID.
"""
from __future__ import annotations

import asyncio
import email.utils
import time
import unicodedata
from typing import Any

import httpx
from PIL import features

from ... import cache, http, services, settings
from .base import ImageRef, PosterSet, SourceError

IMAGES = "https://img.mediux.io"  # until MediUX' config names its image host
TEMPLATES = {  # MediUX' image addresses, used until its config is read
    "original": "{host}/{area}/original/{id}.{extension}",
    "size": "{host}/{area}/{size}/{id}.avif",
    "jpg": "{host}/assets/jpg/{id}.jpg",
}
AVIF = features.check("avif")  # the 300 px previews are AVIF; without a decoder the JPEG is used
FRESH_FOR = 6 * 3600  # an answer is used this long without asking MediUX
KEEP_FOR = 7 * 86400  # and kept this long, so MediUX can answer "unchanged"
SET_READS = 6  # sets of one title read at once
MAX_WAIT = 60.0  # a pause up to this long is waited out, once
FLOOD_PAUSE = 600.0  # after a 429 that names no time
BUSY_PAUSE = 30.0  # after a 503 that names no time
SET_PATHS = {"show": "show-set", "movie": "movie-set", "collection": "collection-set"}
# MediUX takes its seasons from TMDB. One that TMDB dropped (The Terror, season 3) stays in the sets without its
# number: seasonNumber is then this plus the season's ID, for example 1506032.
NO_NUMBER = 1_000_000
NAMES_KEY = "mediux:renamed"  # old mediux.pro usernames -> today's
NAMES_FOR = 30 * 86400  # the creator index and what it says, kept this long

_paused_until = 0.0
_renamed: dict[str, str] | None = None


def _api() -> str:
    return settings.get("mediux_api").rstrip("/")


def _site() -> str:
    return settings.get("mediux_site").rstrip("/")


def configured() -> bool:
    """MediUX needs no account."""
    return services.ready("mediux")


def reset() -> None:
    """Forget what belongs to another database: renamed names, a pause."""
    global _renamed, _paused_until
    _renamed = None
    _paused_until = 0.0


# -- requests ------------------------------------------------------------------------------
def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("retry-after", "").strip()
    if value.isdigit():
        return max(float(value), 1.0)
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    return max(when.timestamp() - time.time(), 1.0)


def _slow_down(response: httpx.Response) -> float:
    """Pause every MediUX request as long as a 429 or 503 asks; returns when they start again."""
    global _paused_until
    wait = _retry_after(response)
    if wait is None:
        wait = BUSY_PAUSE if response.status_code == 503 else FLOOD_PAUSE
    _paused_until = max(_paused_until, time.time() + wait)
    return _paused_until


def _paused(until: float) -> SourceError:
    return SourceError(f"MediUX asks to slow down, next try after {time.strftime('%H:%M', time.localtime(until))}")


async def _wait_for_pause() -> None:
    remaining = _paused_until - time.time()
    if remaining <= 0:
        return
    if remaining > MAX_WAIT:
        raise _paused(_paused_until)
    await asyncio.sleep(remaining)


def _error(response: httpx.Response) -> SourceError:
    message = ""
    try:
        error = response.json().get("error")
        if isinstance(error, dict):
            message = str(error.get("message") or "")
    except (ValueError, AttributeError):
        pass
    return SourceError(f"MediUX: {message}" if message else f"MediUX returned {response.status_code}")


async def _get(path: str, fresh: bool = False) -> Any:
    """What MediUX sends as data for a path; None when it has nothing there (404, 410, or 422 for a
    title MediUX does not know)."""
    key = f"mediux:{path}"
    kept = cache.get(key)
    now = time.time()
    if isinstance(kept, dict) and not fresh and now - float(kept.get("at") or 0) < FRESH_FOR:
        return kept.get("data")
    headers = {"Accept": "application/json"}
    if isinstance(kept, dict) and kept.get("etag"):
        headers["If-None-Match"] = kept["etag"]
    async with http.client(timeout=60.0) as client:
        for attempt in range(2):
            await _wait_for_pause()
            try:
                response = await client.get(f"{_api()}{path}", headers=headers)
            except httpx.HTTPError as exc:
                raise SourceError(f"Cannot reach MediUX: {exc.__class__.__name__}") from exc
            if response.status_code not in (429, 503):
                break
            until = _slow_down(response)
            if attempt or until - time.time() > MAX_WAIT:
                raise _paused(until)
    if response.status_code == 304 and isinstance(kept, dict):
        kept["at"] = now
        cache.put(key, kept, KEEP_FOR)
        return kept.get("data")
    if response.status_code in (404, 410, 422):
        cache.put(key, {"etag": None, "data": None, "at": now}, FRESH_FOR)
        return None
    if response.status_code >= 400:
        raise _error(response)
    try:
        payload = response.json()
    except ValueError as exc:
        raise SourceError("Unexpected response from MediUX") from exc
    if not isinstance(payload, dict) or "data" not in payload:
        raise SourceError("Unexpected response from MediUX")
    data = payload["data"]
    cache.put(key, {"etag": response.headers.get("etag"), "data": data, "at": now}, KEEP_FOR)
    return data


async def test() -> str:
    """Whether MediUX answers."""
    data = await _get("/config", fresh=True)
    if not isinstance(data, dict):
        raise SourceError("Unexpected response from MediUX")
    return "MediUX is reachable"


# -- creators renamed at the move to mediux.io ------------------------------------------------
def normal_name(name: str | None) -> str:
    """How MediUX compares usernames: NFC, trimmed, lower case."""
    return unicodedata.normalize("NFC", name or "").strip().lower()


def current_name(name: str | None) -> str:
    """A designer's name on MediUX today, compared as normal_name. MediUX renamed some accounts when it moved
    to mediux.io (2026-12-07); names stored before then count as the new ones."""
    global _renamed
    if _renamed is None:
        kept = cache.get(NAMES_KEY)
        _renamed = dict(kept.get("renamed") or {}) if isinstance(kept, dict) else {}
    name = normal_name(name)
    return _renamed.get(name, name)


async def refresh_names() -> int:
    """Read MediUX' creator index for the accounts it renamed (its legacyUsername). Chunks whose date and size
    have not changed are not asked for again. Returns how many old names are known."""
    global _renamed
    manifest = await _get("/users", fresh=True)
    if not isinstance(manifest, list):
        raise SourceError("Unexpected response from MediUX")
    gate = asyncio.Semaphore(SET_READS)

    async def chunk(entry: dict) -> list:
        path = str(entry.get("path") or "")
        if not path.startswith("/users/"):
            return []
        version = f"{entry.get('updatedAt')}|{entry.get('itemCount')}"
        key = f"mediux:chunk:{path}"
        kept = cache.get(key)
        if isinstance(kept, dict) and kept.get("version") == version:
            return kept.get("data") or []
        async with gate:
            data = await _get(path, fresh=True)
        data = data if isinstance(data, list) else []
        cache.put(key, {"version": version, "data": data}, NAMES_FOR)
        return data

    chunks = await asyncio.gather(*(chunk(entry) for entry in manifest if isinstance(entry, dict)))
    creators = [creator for part in chunks for creator in part if isinstance(creator, dict) and creator.get("username")]
    taken = {normal_name(creator["username"]) for creator in creators}
    renamed = {}
    for creator in creators:
        old = normal_name(creator.get("legacyUsername"))
        if old and old not in taken:  # an old name that is someone's name now stays theirs
            renamed[old] = normal_name(creator["username"])
    cache.put(NAMES_KEY, {"renamed": renamed, "at": int(time.time())}, NAMES_FOR)
    _renamed = renamed
    return len(renamed)


# -- config: image addresses and language names ----------------------------------------------
class _Context:
    """MediUX' image addresses and language names, as its config says."""

    def __init__(self, config: dict):
        found = (config.get("images") or {}).get("templates") or {}
        self.host = str(found.get("host") or IMAGES).rstrip("/")
        self.templates = {name: str(found.get(name) or default).replace("{host}", self.host)
                          for name, default in TEMPLATES.items()}
        self.languages = {str(entry.get("code")): str(entry.get("name"))
                          for entry in config.get("languages") or [] if isinstance(entry, dict) and entry.get("code")}

    def url(self, name: str, image_id: str, extension: str = "") -> str:
        return (self.templates[name].replace("{area}", "assets").replace("{size}", "w300")
                .replace("{id}", image_id).replace("{extension}", extension))

    def image(self, image_id: str, extension: str | None) -> str:
        """The file to write: the designer's original, or MediUX' JPEG (Optimized, or no file type known)."""
        if extension and settings.get("mediux_quality") != "optimized":
            return self.url("original", image_id, extension.lstrip("."))
        return self.url("jpg", image_id)

    def thumb(self, image_id: str) -> str:
        return self.url("size", image_id) if AVIF else self.url("jpg", image_id)

    def language(self, code: str | None) -> str | None:
        return self.languages.get(code, code) if code else None


async def _context() -> _Context:
    try:
        config = await _get("/config")
    except SourceError:
        config = None
    return _Context(config if isinstance(config, dict) else {})


# -- sets ------------------------------------------------------------------------------------
def _set_title(raw: dict, entity: dict) -> str:
    """A set without its own title is named after its show, movie or collection, as MediUX did before."""
    title = str(raw.get("title") or "")
    if title != f"Set #{raw.get('id')}" or not entity.get("title"):
        return title
    if raw.get("kind") == "collectionSet" or not entity.get("year"):
        return f"{entity['title']} Set"
    return f"{entity['title']} ({entity['year']}) Set"


def _meta(raw: dict, entity: dict) -> dict:
    creator = raw.get("creator") or {}
    return {
        "title": _set_title(raw, entity),
        "designer": (creator.get("username") if isinstance(creator, dict) else "") or "",
        "updated": raw.get("updatedAt") or raw.get("createdAt"),
        "popularity": raw.get("downloadCount"),
    }


def _ref(image: Any, kind: str, set_key: str, meta: dict, context: _Context, season: int | None = None,
         label: str = "") -> ImageRef | None:
    if not isinstance(image, dict) or not image.get("id"):
        return None
    image_id = str(image["id"])
    extension = str(image.get("extension") or "").lstrip(".")
    return ImageRef(
        source="mediux",
        image_id=image_id,
        kind=kind,
        season=season,
        url=context.image(image_id, extension),
        thumb_url=context.thumb(image_id),
        modified=image.get("updatedAt") or image.get("createdAt"),
        language=context.language(image.get("language")),
        designer=meta["designer"],
        set_key=set_key,
        set_title=meta["title"],
        label=label,
        width=image.get("width"),
        height=image.get("height"),
        extra={"ext": extension} if extension else {},
    )


def _poster_set(raw: dict, kind: str, entity: dict, images: list[ImageRef | None], extra: dict | None = None,
                meta: dict | None = None) -> PosterSet:
    meta = meta or _meta(raw, entity)
    return PosterSet(
        source="mediux",
        set_key=f"{kind}:{raw.get('id')}",
        title=meta["title"],
        designer=meta["designer"],
        url=f"{_site()}/sets/{raw.get('id')}",
        updated=meta["updated"],
        popularity=meta["popularity"],
        images=[image for image in images if image is not None],
        extra=extra or {},
    )


def _show_set(raw: dict, context: _Context) -> PosterSet:
    show = raw.get("show") or {}
    set_key = f"show:{raw.get('id')}"
    meta = _meta(raw, show)
    images = [_ref(show.get("poster"), "show", set_key, meta, context, label="Show")]
    for season in show.get("seasons") or []:
        number = season.get("seasonNumber") if isinstance(season, dict) else None
        if number is not None:
            images.append(_ref(season.get("poster"), "season", set_key, meta, context,
                               int(number) if int(number) < NO_NUMBER else None))
    poster_set = _poster_set(raw, "show", show, images, meta=meta)
    poster_set.images.sort(key=lambda ref: (ref.kind != "show", ref.season is None, ref.season or 0))
    return poster_set


def _with_seasons(poster_set: PosterSet, show: Any) -> PosterSet:
    """A set with a poster that lost its number also names the seasons MediUX lists for the show, to find it again."""
    if poster_set.unnumbered():
        poster_set.extra["listed"] = [int(season["seasonNumber"]) for season in (show or {}).get("seasons") or []
                                      if isinstance(season, dict) and season.get("seasonNumber") is not None]
    return poster_set


def _movie_set(raw: dict, context: _Context) -> PosterSet:
    movie = raw.get("movie") or {}
    meta = _meta(raw, movie)
    return _poster_set(raw, "movie", movie, [_ref(movie.get("poster"), "movie", f"movie:{raw.get('id')}", meta,
                                                  context, label="Movie")], meta=meta)


def _collection_set(raw: dict, context: _Context, tmdb_id: str | None) -> PosterSet:
    """A collection set with the posters of one of its movies, or of all of them without tmdb_id."""
    collection = raw.get("collection") or {}
    set_key = f"collection:{raw.get('id')}"
    meta = _meta(raw, collection)
    movies = [movie for movie in collection.get("movies") or [] if isinstance(movie, dict)]
    images = []
    for movie in movies:
        if tmdb_id is not None and str(movie.get("id")) != str(tmdb_id):
            continue
        ref = _ref(movie.get("poster"), "movie", set_key, meta, context, label=movie.get("title") or "Movie")
        if ref is not None:
            ref.extra["tmdb"] = str(movie.get("id"))
            images.append(ref)
    extra = {"collection": collection.get("title"), "collection_id": str(collection.get("id") or "") or None,
             "movies": [str(movie.get("id")) for movie in movies if isinstance(movie.get("poster"), dict)]}
    return _poster_set(raw, "collection", collection, images, extra, meta)


async def _title_sets(family: str, title_id: str, set_path: str, fresh: bool) -> list[dict]:
    """The sets of a show, movie or collection, in MediUX' order; family is shows, movies or collections."""
    summaries = await _get(f"/{family}/{title_id}/sets", fresh)
    ids = [str(entry["id"]) for entry in summaries or [] if isinstance(entry, dict) and entry.get("id")]
    gate = asyncio.Semaphore(SET_READS)

    async def body(set_id: str) -> Any:
        async with gate:
            return await _get(f"/{set_path}/{set_id}", fresh)

    bodies = await asyncio.gather(*(body(set_id) for set_id in ids))
    return [raw for raw in bodies if isinstance(raw, dict)]


async def show_sets(tmdb_id: str, fresh: bool = False) -> tuple[dict, list[PosterSet]]:
    info = await _get(f"/shows/{tmdb_id}", fresh) or {}
    bodies = await _title_sets("shows", str(tmdb_id), "show-set", fresh)
    context = await _context()
    sets = [_with_seasons(_show_set(raw, context), info) for raw in bodies]
    return ({"title": info.get("title"), "date": info.get("firstAirDate"),
             "tvdb": (info.get("externalIds") or {}).get("tvdb")},
            [poster_set for poster_set in sets if poster_set.images])


async def movie_sets(tmdb_id: str, fresh: bool = False) -> tuple[dict, list[PosterSet]]:
    """A movie's sets, and the sets of its collection that have a poster for it."""
    info = await _get(f"/movies/{tmdb_id}", fresh) or {}
    context = await _context()
    sets = [_movie_set(raw, context) for raw in await _title_sets("movies", str(tmdb_id), "movie-set", fresh)]
    collection = info.get("collection") if isinstance(info.get("collection"), dict) else {}
    collection_id = str(collection.get("id") or "") or None
    if collection_id:
        sets += [_collection_set(raw, context, str(tmdb_id))
                 for raw in await _title_sets("collections", collection_id, "collection-set", fresh)]
    return ({"title": info.get("title"), "date": info.get("releaseDate"), "collection": collection.get("title"),
             "collection_id": collection_id},
            [poster_set for poster_set in sets if poster_set.images])


async def movie_collection(tmdb_id: str) -> int | None:
    """The movie collection (TMDB's id) a movie belongs to."""
    info = await _get(f"/movies/{tmdb_id}") or {}
    found = info.get("collection") if isinstance(info.get("collection"), dict) else {}
    return int(found["id"]) if str(found.get("id") or "").isdigit() else None


async def collection(collection_id: int, fresh: bool = False) -> dict | None:
    """A movie collection with its title and movies, or None if MediUX does not know it."""
    info = await _get(f"/collections/{collection_id}", fresh)
    return info if isinstance(info, dict) else None


async def collection_sets(collection_id: int, fresh: bool = False) -> list[PosterSet]:
    """The sets of a movie collection with the posters of all its movies. The designer's poster for the collection
    itself is left out, and with it the sets that have nothing else."""
    context = await _context()
    sets = [_collection_set(raw, context, None)
            for raw in await _title_sets("collections", str(collection_id), "collection-set", fresh)]
    return [poster_set for poster_set in sets if poster_set.images]


async def get_set(set_key: str, tmdb_id: str | None = None, fresh: bool = True) -> PosterSet | None:
    """One set as MediUX has it now (for links and update checks); None when it is gone. fresh=False takes the answer
    of the last hours, for the next title of a set that was just read."""
    kind, _, set_id = set_key.partition(":")
    if kind not in SET_PATHS:
        raise SourceError(f"Unknown MediUX set type: {set_key}")
    if not set_id.isdigit():
        return None
    raw = await _get(f"/{SET_PATHS[kind]}/{set_id}", fresh=fresh)
    if not isinstance(raw, dict):
        return None
    context = await _context()
    if kind == "show":
        poster_set = _show_set(raw, context)
        if poster_set.unnumbered():
            _with_seasons(poster_set, await _get(f"/shows/{(raw.get('show') or {}).get('id')}"))
        return poster_set
    if kind == "movie":
        return _movie_set(raw, context)
    return _collection_set(raw, context, tmdb_id)


# -- images ----------------------------------------------------------------------------------
async def _extension(image_id: str) -> str | None:
    """An image's file type, for a reference that does not carry it (written before the new MediUX)."""
    try:
        asset = await _get(f"/assets/{image_id}")
    except SourceError:
        return None
    extension = asset.get("extension") if isinstance(asset, dict) else None
    return str(extension).lstrip(".") if extension else None


async def _image_url(ref: ImageRef, thumb: bool) -> str:
    context = await _context()
    url = ref.thumb_url if thumb else ref.url
    if url and url.startswith(f"{context.host}/"):
        return url
    # A reference from before the new MediUX (images.mediux.io): built again from the image's ID.
    if thumb:
        return context.thumb(ref.image_id)
    return context.image(ref.image_id, ref.extra.get("ext") or await _extension(ref.image_id))


async def fetch(ref: ImageRef, thumb: bool = False) -> tuple[bytes, str]:
    url = await _image_url(ref, thumb)
    async with http.client(timeout=90.0, headers={"Accept": "image/*"}) as client:
        for attempt in range(3):
            await _wait_for_pause()
            try:
                async with client.stream("GET", url) as response:
                    if response.status_code in (429, 503):
                        until = _slow_down(response)
                        if attempt < 2 and until - time.time() <= MAX_WAIT:
                            continue
                        raise _paused(until)
                    if response.status_code >= 400:
                        raise SourceError(f"Cannot load MediUX image ({response.status_code})")
                    data = await http.read_limited(response)
                    return data, response.headers.get("content-type", "")
            except http.FetchError as exc:
                raise SourceError(f"MediUX image: {exc}") from exc
            except httpx.HTTPError as exc:
                if attempt == 2:
                    raise SourceError(f"Cannot load MediUX image: {exc.__class__.__name__}") from exc
                await asyncio.sleep(2.0)
    raise SourceError("Cannot load MediUX image")
