"""Poster sets for franchises: the movies of a series follow one set, also those that arrive later.

A franchise here is TMDB's movie collection, so a set can be linked as soon as the library has one of the movies, before
Plex makes a collection of them. The set is for the movies only: the franchise's own poster in Plex stays the one drawn
in franchises.py, even if the set has one.

Every movie the link reaches is bound to the set itself (posters/binding.py), so set checks, changed posters and Pending
work as for any other title. Which movies follow the set is read from there. The link keeps note of those it has reached:
what happens to them after that is up to the user, one that is unlinked or gets another poster is not taken back.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import Any

from .. import db, jobs, notify, services, settings
from ..media import tmdb
from ..plex import Plex, PlexError
from ..posters import apply, binding, catalog, library
from ..posters.sources import SET_SOURCES, mediux, tpdb
from ..posters.sources.base import PosterSet, SourceError, slot_id
from ..util import KeyedLocks, event, norm_title
from . import franchises

VOTES = 6  # movies of a Plex franchise asked for their collection
FULL_SETS = 4  # sets of preferred designers read from ThePosterDB for the picker, one page each with a pause
_locks = KeyedLocks()  # one change at a time per franchise and library


@dataclass
class Movie:
    tmdb_id: int
    title: str
    english: str  # ThePosterDB lists movies under it
    date: str | None = None
    poster: str | None = None  # TMDB's path

    @property
    def year(self) -> int | None:
        return tmdb.year_of(self.date)


@dataclass
class Series:
    tmdb_id: int
    title: str
    english: str
    poster: str | None
    movies: list[Movie]  # by release

    def ids(self) -> list[str]:
        return [str(movie.tmdb_id) for movie in self.movies]


# -- the series and its movies -----------------------------------------------------------------------

async def _ask(from_tmdb: Callable[[], Awaitable[Any]], from_mediux: Callable[[], Awaitable[Any]]) -> Any:
    """TMDB's answer, else that of MediUX, which has the same collections and needs no key."""
    error: str | None = None
    for ready, ask in ((tmdb.configured(), from_tmdb), (mediux.configured(), from_mediux)):
        if not ready:
            continue
        try:
            return await ask()
        except (tmdb.TmdbError, SourceError) as exc:
            error = error or str(exc)
    raise SourceError(error or services.missing("tmdb") or "")


async def collection_of(item: dict) -> int | None:
    """The TMDB collection a movie belongs to, None if it stands alone."""
    if str(item.get("collection_id") or "").isdigit():
        return int(item["collection_id"])
    if item["type"] != "movie" or not str(item.get("tmdb_id") or "").isdigit():
        return None

    async def from_tmdb() -> int | None:
        found = (await tmdb.cached(f"/movie/{item['tmdb_id']}")).get("belongs_to_collection") or {}
        return int(found["id"]) if found.get("id") else None

    found = await _ask(from_tmdb, lambda: mediux.movie_collection(item["tmdb_id"]))
    if found:
        db.get().update("items", "key", item["key"], {"collection_id": str(found)})
    return found


async def series(collection_id: int, member: str | None = None) -> Series:
    """The collection with its movies by release, named as Plex names them if TMDB is set up. member: a movie that is
    part of it. If it is not listed, the kept answer is from before TMDB added it."""
    found = await _series(collection_id)
    if member and str(member) not in found.ids():
        try:
            return await _series(collection_id, fresh=True)
        except SourceError:
            pass
    return found


async def _series(collection_id: int, fresh: bool = False) -> Series:
    async def from_tmdb() -> Series | None:
        path = f"/collection/{collection_id}"
        english = await tmdb.cached(path, {"language": "en-US"}, fresh=fresh)
        if not english.get("id"):
            return None
        local = (english if tmdb.language() == "en"
                 else await tmdb.cached(path, {"language": tmdb.language()}, fresh=fresh))
        titles = {part.get("id"): part.get("title") for part in local.get("parts") or []}
        movies = [Movie(int(part["id"]), titles.get(part["id"]) or part.get("title") or "", part.get("title") or "",
                        part.get("release_date") or None, part.get("poster_path"))
                  for part in english.get("parts") or [] if part.get("id")]
        return Series(collection_id, local.get("name") or english.get("name") or "", english.get("name") or "",
                      local.get("poster_path") or english.get("poster_path"), movies)

    async def from_mediux() -> Series | None:
        info = await mediux.collection(collection_id, fresh)
        if info is None:
            return None
        movies = [Movie(int(movie["id"]), movie.get("title") or "", movie.get("title") or "",
                        movie.get("releaseDate") or (f"{movie['year']}-01-01" if movie.get("year") else None))
                  for movie in info.get("movies") or [] if isinstance(movie, dict) and movie.get("id")]
        return Series(collection_id, info.get("title") or "", info.get("title") or "", None, movies)

    found = await _ask(from_tmdb, from_mediux)
    if found is None or not found.movies:
        raise SourceError("TMDB has no such collection")
    found.movies.sort(key=lambda movie: movie.date or "9999")
    return found


def owned(library_key: str, current: Series) -> list[dict]:
    """The library's movies of the series, by release (a movie can be there twice)."""
    rows = db.get().query_in(
        "SELECT * FROM items WHERE type='movie' AND gone=0 AND library_key=? AND tmdb_id IN ({marks})",
        current.ids(), before=(library_key,))
    place = {key: index for index, key in enumerate(current.ids())}
    return sorted(rows, key=lambda item: (place[str(item["tmdb_id"])], item["key"]))


async def of_franchise(row: dict) -> int | None:
    """The TMDB collection of a franchise in Plex, by its movies; kept with the franchise."""
    if row["tmdb_id"]:
        return int(row["tmdb_id"])
    votes: Counter[int] = Counter()
    for movie_id in (await franchises.movie_ids(Plex.from_settings(), row))[:VOTES]:
        item = db.get().one("SELECT * FROM items WHERE type='movie' AND tmdb_id=? AND gone=0 LIMIT 1", (str(movie_id),))
        found = await collection_of(item or {"type": "movie", "tmdb_id": str(movie_id), "key": ""})
        if found:
            votes[found] += 1
    if not votes:
        return None
    found = votes.most_common(1)[0][0]
    franchises.update(row["id"], {"tmdb_id": found})
    return found


async def in_plex(library_key: str, current: Series) -> dict | None:
    """The franchise Plex made of the series. One not looked up yet is found by its name, then by its movies."""
    names = {norm_title(current.title), norm_title(current.english)}
    unknown = []
    for row in franchises.rows():
        if row["library_key"] != library_key:
            continue
        if row["tmdb_id"] == current.tmdb_id:
            return row
        if not row["tmdb_id"] and norm_title(row["title"]) in names:
            unknown.append(row)
    for row in unknown:
        try:
            if await of_franchise(row) == current.tmdb_id:
                return franchises.get(row["id"])
        except (PlexError, SourceError):
            continue
    return None


# -- links -------------------------------------------------------------------------------------------

def _row(row: dict | None) -> dict | None:
    return {**row, "movies": db.loads(row["movies"], []), "items": db.loads(row["items"], [])} if row else None


def get(library_key: str, collection_id: int) -> dict | None:
    return _row(db.get().one("SELECT * FROM franchise_sets WHERE library_key=? AND tmdb_id=?",
                             (library_key, collection_id)))


def links(library_key: str | None = None) -> list[dict]:
    where, params = ("WHERE library_key=?", (library_key,)) if library_key is not None else ("", ())
    rows = db.get().query(f"SELECT * FROM franchise_sets {where} ORDER BY title COLLATE NOCASE", params)
    return [_row(row) for row in rows]


def _update(link: dict, values: dict) -> None:
    db.get().update_where("franchise_sets", {"library_key": link["library_key"], "tmdb_id": link["tmdb_id"]}, values)


def _reached(link: dict, item_key: str) -> None:
    if item_key not in link["items"]:
        link["items"].append(item_key)
        _update(link, {"items": db.dumps(link["items"])})


def followers(link: dict) -> list[str]:
    """The movies bound to the franchise's set, also if the link has not reached them itself: one that came back from the
    backup, or one the set was picked for on its own page. The set may belong to other franchises as well."""
    rows = db.get().query_in(
        "SELECT i.key FROM bindings b JOIN items i ON i.key=b.item_key WHERE b.source=? AND b.set_key=? "
        "AND i.type='movie' AND i.library_key=? AND i.tmdb_id IN ({marks})", link["movies"],
        before=(link["source"], link["set_key"], link["library_key"]))
    return [row["key"] for row in rows]


def following() -> set[str]:
    """Every movie that follows the set of its franchise."""
    return {key for link in links() for key in followers(link)}


# -- sets --------------------------------------------------------------------------------------------

def _lookup(current: Series, movies: list[dict]) -> list[dict]:
    """The series' movies with all their names, to find them among a set's posters on ThePosterDB."""
    names: dict[str, list[str]] = {}
    for item in movies:
        names.setdefault(str(item["tmdb_id"]), []).extend(
            title for title in (item.get("search_title"), item.get("title")) if title)
    return [{"tmdb_id": movie.tmdb_id, "year": movie.year,
             "titles": [movie.english, movie.title, *names.get(str(movie.tmdb_id), [])]} for movie in current.movies]


async def load(current: Series, movies: list[dict], source: str, set_key: str, fresh: bool = False) -> PosterSet | None:
    """A set with its posters for all movies of the series; None when it is gone."""
    if source not in SET_SOURCES:
        raise SourceError(f"Unknown source: {source}")
    if not services.ready(source):
        raise SourceError(services.missing(source))
    if source == "mediux":
        return await mediux.get_set(set_key, None, fresh)
    return await tpdb.movie_set(set_key, _lookup(current, movies), fresh)


def covered(poster_set: PosterSet) -> set[str]:
    """TMDB ids of the movies the set has a poster for."""
    return {str(image.extra["tmdb"]) for image in poster_set.images if image.kind == "movie" and image.extra.get("tmdb")}


def for_movie(poster_set: PosterSet, tmdb_id: str) -> PosterSet:
    return replace(poster_set, images=[image for image in poster_set.images
                                       if image.kind == "movie" and str(image.extra.get("tmdb")) == str(tmdb_id)])


def rank(movies: list[dict], sets: list[PosterSet]) -> list[catalog.Ranked]:
    """Preferred designers first, then the sets that have the most of the library's movies. covers and missing are
    TMDB ids here."""
    ids = list(dict.fromkeys(str(item["tmdb_id"]) for item in movies))
    order = settings.get("source_order") or ["mediux", "tpdb"]
    ranked = []
    for poster_set in sets:
        have = covered(poster_set)
        missing = [int(key) for key in ids if key not in have]
        ranked.append(catalog.Ranked(
            set=poster_set, rank=catalog.designer_rank(poster_set.source, poster_set.designer),
            covers=[int(key) for key in ids if key in have], missing=missing, has_main=True,
            complete=poster_set.complete and not missing, hidden=catalog.hidden(poster_set.source, poster_set.designer)))

    def key(entry: catalog.Ranked) -> tuple:
        return (entry.hidden, entry.rank is None, entry.rank or 0, not entry.complete, -len(entry.covers),
                order.index(entry.set.source) if entry.set.source in order else 9, -(entry.set.popularity or 0))

    return sorted(ranked, key=key)


async def find_sets(current: Series, movies: list[dict], link: dict | None = None,
                    fresh: bool = False) -> tuple[list[catalog.Ranked], dict[str, str], str | None]:
    """The sets for a franchise, the linked one first, with what went wrong per source and the page on ThePosterDB.
    ThePosterDB lists only a poster for the collection. The movies of a set are read here for the linked one and for
    some of preferred designers."""
    sets: list[PosterSet] = []
    errors: dict[str, str] = {}
    page = None

    async def full(poster_set: PosterSet) -> PosterSet:
        loaded = await load(current, movies, poster_set.source, poster_set.set_key, fresh)
        return loaded if loaded and loaded.images else poster_set

    if mediux.configured():
        try:
            sets += await mediux.collection_sets(current.tmdb_id, fresh)
        except SourceError as exc:
            errors["mediux"] = str(exc)
    if tpdb.configured():
        try:
            listed, page = await tpdb.collection_sets(current.english or current.title, fresh)
            sets += listed
            ranks = [(catalog.designer_rank("tpdb", entry.designer), entry) for entry in listed]
            preferred = sorted((pair for pair in ranks if pair[0] is not None), key=lambda pair: pair[0])
            for _, entry in preferred[:FULL_SETS]:
                sets[sets.index(entry)] = await full(entry)
        except SourceError as exc:
            errors["tpdb"] = str(exc)
    pinned: list[PosterSet] = []
    if link:
        key = (link["source"], link["set_key"])
        linked = next((entry for entry in sets if (entry.source, entry.set_key) == key), None)
        sets = [entry for entry in sets if entry is not linked]
        if linked is None or not linked.complete:
            try:
                linked = await load(current, movies, link["source"], link["set_key"], fresh) or linked
            except SourceError as exc:
                errors.setdefault(link["source"], str(exc))
        pinned = [linked] if linked else []
    return [*rank(movies, pinned), *rank(movies, sets)], errors, page


# -- following a set ---------------------------------------------------------------------------------

def _english_title(item: dict, current: Series) -> None:
    """Later checks look a movie up on ThePosterDB by its English title."""
    movie = next((movie for movie in current.movies if str(movie.tmdb_id) == str(item["tmdb_id"])), None)
    if movie and movie.english and not item.get("search_title"):
        db.get().update("items", "key", item["key"], {"search_title": movie.english, "search_year": movie.year})


def _has_poster(item_key: str) -> bool:
    """A poster of its own: more than the one Plex shows by itself, which may be there as file."""
    row = db.get().one("SELECT * FROM slots WHERE id=?", (slot_id("movie", item_key),))
    return bool(row and row["file"]) and not apply.kept_from_plex(row)


async def _follow(item: dict, poster_set: PosterSet, origin: str) -> dict:
    """Bind one movie to the franchise's set: its poster is written, or the movie waits for one. reached: False after a
    failed write that left the movie as it was."""
    own = for_movie(poster_set, item["tmdb_id"])
    if not own.images:
        waits = binding.wait_for(item, own, origin)
        return {"written": 0, "failed": 0, "waiting": int(waits), "message": None, "image": None, "reached": True}
    result = await binding.bind(item["key"], own, origin=origin, replace_all=True)
    message = next((outcome["message"] for outcome in result["outcomes"] if not outcome["ok"]), None)
    # Without a poster of its own the movie waits, and the next set check tries to write it again.
    reached = not result["failed"] or not _has_poster(item["key"]) and binding.wait_for(item, own, origin, message)
    return {"written": result["written"], "failed": result["failed"], "waiting": 0, "message": message,
            "image": result["image"], "reached": reached}


async def link(library_key: str, collection_id: int, source: str, set_key: str) -> dict:
    """Link a franchise to a set and write the set's posters for all its movies in the library."""
    async with _locks.hold((library_key, collection_id)):
        current = await series(collection_id)
        movies = owned(library_key, current)
        poster_set = await load(current, movies, source, set_key)
        if poster_set is None:
            raise SourceError("Set no longer available")
        if not covered(poster_set):
            raise SourceError("This set has no posters for the movies")
        before = get(library_key, collection_id)
        reached: list[str] = []
        totals = {"written": 0, "failed": 0, "waiting": 0, "message": None}
        for index, item in enumerate(movies):
            jobs.progress(index, len(movies), "Setting posters…")
            _english_title(item, current)
            result = await _follow(item, poster_set, "manual")
            if result["reached"]:
                reached.append(item["key"])
            for name in ("written", "failed", "waiting"):
                totals[name] += result[name]
            if result["message"] and not totals["message"]:
                totals["message"] = f"{item['title']}: {result['message']}"
        if totals["failed"] and not reached:  # not one movie follows the set: the franchise stays as it was
            return totals
        if before and (before["source"], before["set_key"]) != (source, set_key):
            for key in followers(before):
                binding.unbind(key)  # the new set did not take it over
        # Only stored now: if the job ends early, the franchise and its other movies still follow the set before.
        now = db.now()
        db.get().upsert("franchise_sets", ("library_key", "tmdb_id"), {
            "library_key": library_key, "tmdb_id": collection_id, "title": current.title, "source": source,
            "set_key": set_key, "set_title": poster_set.title, "designer": poster_set.designer,
            "set_url": poster_set.url, "linked_at": now, "checked_at": now, "movies": db.dumps(current.ids()),
            "items": db.dumps(reached), "state": "ok", "note": None})
        event("info", "set", f"{current.title}: linked to set \"{poster_set.title}\" by {poster_set.designer} "
                             f"({source}), {totals['written']} poster(s) set, {totals['waiting']} pending")
        return totals


async def unlink(library_key: str, collection_id: int) -> bool:
    """The franchise and the movies that follow its set let go of it. Files stay."""
    async with _locks.hold((library_key, collection_id)):
        found = get(library_key, collection_id)
        if found is None:
            return False
        for key in followers(found):
            binding.unbind(key)
        db.get().execute("DELETE FROM franchise_sets WHERE library_key=? AND tmdb_id=?", (library_key, collection_id))
        event("info", "set", f"{found['title']}: unlinked from set")
        return True


async def _gone(link: dict) -> None:
    if link["state"] != "gone":
        await notify.send("error", f"Set gone: {link['title']}",
                          f"The linked set \"{link['set_title']}\" is no longer available at {link['source']}.")
    _update(link, {"state": "gone", "note": "Set no longer available", "checked_at": db.now()})


async def new_movie(item: dict) -> str | None:
    """A movie appeared in Plex. If its franchise is linked to a set, it gets the set's poster or waits for one, also
    while the set cannot be read. Returns what happened, or None if this is not such a movie. An unanswered question
    about its franchise is an error: the sync asks again next time."""
    if item["type"] != "movie" or not links(item["library_key"]) or not (tmdb.configured() or mediux.configured()):
        return None
    if _has_poster(item["key"]):
        return None  # it came with the movie or from the backup
    collection_id = await collection_of(item)
    if collection_id is None:
        return None
    async with _locks.hold((item["library_key"], collection_id)):
        found = get(item["library_key"], collection_id)
        if found is None or _has_poster(item["key"]):
            return None
        if str(item["tmdb_id"]) not in found["movies"]:
            _update(found, {"movies": db.dumps([*found["movies"], str(item["tmdb_id"])])})
        try:
            current = await series(collection_id, item["tmdb_id"])
            _english_title(item, current)
            poster_set = await load(current, [item], found["source"], found["set_key"], fresh=True)
        except SourceError as exc:
            linked = PosterSet(found["source"], found["set_key"], found["set_title"] or "", found["designer"] or "",
                               found["set_url"] or "")
            binding.wait_for(item, linked, "auto", str(exc))
            _reached(found, item["key"])
            return "waiting"
        if poster_set is None:
            await _gone(found)
            return "set_gone"
        result = await _follow(item, poster_set, "auto")
        if result["reached"]:
            _reached(found, item["key"])
    name = f"The set \"{poster_set.title}\" by {poster_set.designer}, linked to {found['title']},"
    if result["written"]:
        await notify.send("auto", f"New: {catalog.title_of(item)}", f"{name} has its poster.", image=result["image"],
                          item_key=item["key"])
        return "applied"
    if result["waiting"]:
        await notify.send("waiting", f"Pending: {catalog.title_of(item)}",
                          f"{name} has no poster for it yet. Checked again with every set check.", item_key=item["key"])
    return "waiting"  # a poster that could not be written: the next set check tries again


# -- checks ------------------------------------------------------------------------------------------

def _left_alone(item_key: str) -> bool:
    """A movie with a set of its own, a poster chosen for it or found in its folder, or one that was removed on
    purpose."""
    row = db.get().one("SELECT * FROM slots WHERE id=?", (slot_id("movie", item_key),))
    if row is None or binding.get(item_key):
        return True
    return binding.chosen(row) or bool(row["file"]) and row["source"] == "extern"


async def check(library_key: str, collection_id: int, fresh: bool = True) -> dict:
    """Movies the link has not reached yet, such as those that arrived while automation was off, get their poster or
    wait for one. The movies that follow the set already have their own check."""
    result = {"applied": 0, "waiting": 0, "failed": 0}
    async with _locks.hold((library_key, collection_id)):
        found = get(library_key, collection_id)
        if found is None:
            return result
        try:
            current = await series(collection_id)
            movies = owned(library_key, current)
            if not movies:
                return result  # none left in the library: the link stays for later ones
            poster_set = await load(current, movies, found["source"], found["set_key"], fresh)
        except SourceError as exc:
            _update(found, {"note": str(exc)[:300], "checked_at": db.now()})
            return {**result, "failed": 1, "message": str(exc)}
        if poster_set is None:
            await _gone(found)
            return {**result, "failed": 1, "message": "Set no longer available"}
        message = None
        for item in movies:
            if item["key"] in found["items"]:
                continue
            if _left_alone(item["key"]):
                _reached(found, item["key"])
                continue
            _english_title(item, current)
            done = await _follow(item, poster_set, "auto")
            if done["reached"]:
                _reached(found, item["key"])
            if done["written"]:
                await notify.send("season", f"Poster set: {item['title']}",
                                  f"The set \"{poster_set.title}\", linked to {found['title']}, has a poster for it.",
                                  image=done["image"], item_key=item["key"])
            result["applied"] += done["written"]
            result["waiting"] += done["waiting"]
            result["failed"] += done["failed"]
            message = message or done["message"]
        _update(found, {"set_title": poster_set.title, "designer": poster_set.designer or found["designer"],
                        "set_url": poster_set.url or found["set_url"], "title": current.title,
                        "movies": db.dumps(current.ids()), "state": "ok", "note": message, "checked_at": db.now()})
    return {**result, "message": message} if message else result


async def check_now(library_key: str, collection_id: int) -> dict:
    """Check set for a franchise: the movies that follow the set, then the ones it has not reached yet."""
    found = get(library_key, collection_id)
    if found is None:
        raise SourceError("Not linked to a set")
    keys = followers(found)
    await library.scan_files_async(set(keys))
    totals = {"checked": 1, "applied": 0, "changed": 0, "waiting": 0, "failed": 0}
    message = None
    for index, key in enumerate(keys):
        jobs.progress(index, len(keys), "Checking set…")
        done = await binding.check_binding(key, manual=True, fresh=index == 0, announce=False)
        for name in ("applied", "changed", "waiting", "failed"):
            totals[name] += done.get(name, 0)
        message = message or done.get("message")
    done = await check(library_key, collection_id, fresh=not keys)
    for name in ("applied", "waiting", "failed"):
        totals[name] += done[name]
    message = message or done.get("message")
    return {**totals, "message": message} if message else totals
