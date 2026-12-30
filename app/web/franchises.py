"""Plex' franchises with posters drawn here: the list, the editor (name, size, background) and Apply. And the movies
of a franchise with the poster set they follow."""
from __future__ import annotations

from dataclasses import replace

from fastapi import APIRouter, HTTPException

from .. import db, jobs, services, settings
from ..collections import franchise_poster as art
from ..collections import franchise_sets, franchises
from ..media import tmdb
from ..plex import PlexError
from ..posters import refsign, sources, views
from ..posters.sources.base import SOURCE_NAMES, SourceError
from .common import item_or_404, start_job
from .images import plex_collection_image_url
from .schemas import (
    FranchiseApply,
    FranchiseBackgrounds,
    FranchiseDetail,
    FranchiseLayout,
    FranchiseLookup,
    FranchiseSets,
    FranchisesPage,
    JobStarted,
    Ok,
    SetView,
    TokenBody,
)

router = APIRouter(prefix="/api", tags=["collections"])


def _franchise_or_404(franchise_id: int) -> dict:
    row = franchises.get(franchise_id)
    if row is None:
        raise HTTPException(404, "Franchise not found")
    return row


def _libraries() -> dict[str, str]:
    return {row["key"]: row["title"] for row in db.get().query("SELECT key, title FROM libraries")}


def _image(row: dict, status: str) -> str:
    if status != "plex" and row["render_key"]:
        return f"/img/franchise/{row['id']}?v={row['render_key']}"
    return plex_collection_image_url(row["plex_key"], row["plex_thumb"])


def _brief(row: dict, label: str, libraries: dict[str, str]) -> dict:
    status = franchises.state(row, label)
    linked = franchise_sets.get(row["library_key"], row["tmdb_id"]) if row["tmdb_id"] else None
    return {
        "id": row["id"],
        "title": row["title"],
        "name": " ".join(franchises.name_for(row, label).split()),
        "library_key": row["library_key"],
        "library": libraries.get(row["library_key"], row["library_key"]),
        "count": row["item_count"],
        "state": status,
        "error": row["error"],
        "image": _image(row, status),
        "applied_at": row["applied_at"] if row["applied_to"] == row["plex_key"] else None,
        "designer": linked["designer"] if linked else None,
        "source_label": views.source_name(linked["source"]) if linked else None,
    }


def _layout(title: str, size: int | None) -> dict:
    found = art.layout(title, size)
    return {"lines": found.lines, "size": found.size, "fitted": found.fitted, "overflow": found.overflow}


def _detail(row: dict) -> dict:
    label = franchises.label_for(row["library_key"])
    brief = _brief(row, label, _libraries())
    ref = franchises.stored_ref(row)
    has_background = franchises.background_path(row["id"]).exists()
    return {
        **brief,
        "label": label,
        "auto_title": art.default_title(row["title"], label),
        "poster_title": row["poster_title"],
        "poster_size": row["poster_size"],
        "min_size": art.MIN_SIZE,
        "max_size": art.TITLE_SIZE,
        "layout": _layout(franchises.name_for(row, label), row["poster_size"]),
        "background": f"/img/franchise/{row['id']}/background?v={ref.image_id if ref else ''}" if has_background else None,
        "background_label": ref.label if ref else None,
        "background_source": SOURCE_NAMES.get(ref.source, ref.source) if ref else None,
        "background_auto": bool(row["background_auto"]),
        "poster": f"/img/franchise/{row['id']}?size=large&v={row['render_key']}" if row["render_key"] else None,
        "plex_image": plex_collection_image_url(row["plex_key"], row["plex_thumb"]),
        "tmdb_url": f"https://www.themoviedb.org/collection/{row['tmdb_id']}" if row["tmdb_id"] else None,
        "in_plex": bool(row["in_plex"]),
    }


@router.get("/franchises", response_model=FranchisesPage)
async def franchise_list():
    """Plex' franchises in the selected movie libraries. New ones get their proposal in the background."""
    error = None
    if franchises.enabled():
        try:
            await franchises.refresh()
        except PlexError as exc:
            error = str(exc)
    current = franchises.rows()
    labels: dict[str, str] = {}
    libraries = _libraries()
    briefs, counts = [], {name: 0 for name in franchises.STATES}
    for row in current:
        label = labels.setdefault(row["library_key"], franchises.label_for(row["library_key"]))
        brief = _brief(row, label, libraries)
        counts[brief["state"]] += 1
        briefs.append(brief)
    waiting = [row for row in current if row["mode"] == "auto" and not row["render_key"] and not row["error"]]
    preparing = False
    if franchises.enabled() and waiting and error is None:
        try:
            jobs.runner.submit("franchises", "Franchise posters", franchises.sync, lane="bg", dedupe=True)
            preparing = True
        except RuntimeError:  # jobs not running (yet)
            preparing = False
    return {"franchises": briefs, "counts": counts, "enabled": franchises.enabled(),
            "automation": bool(settings.get("automation")), "preparing": preparing, "error": error}


@router.post("/franchises/apply", response_model=JobStarted)
async def franchise_apply_all():
    """Every franchise waiting for Apply."""
    return start_job("franchises_apply", "Set franchise posters", franchises.apply_all)


@router.get("/franchises/{franchise_id}", response_model=FranchiseDetail)
async def franchise(franchise_id: int):
    return _detail(_franchise_or_404(franchise_id))


@router.get("/franchises/{franchise_id}/layout", response_model=FranchiseLayout)
async def franchise_layout(franchise_id: int, title: str = "", size: int | None = None):
    """Lines and size for a name (and a size set by hand), as the poster would have them."""
    row = _franchise_or_404(franchise_id)
    label = franchises.label_for(row["library_key"])
    text = franchises.clean_title(title) or art.default_title(row["title"], label)
    return _layout(text, max(art.MIN_SIZE, min(size, art.TITLE_SIZE)) if size else None)


@router.get("/franchises/{franchise_id}/backgrounds", response_model=FranchiseBackgrounds)
async def franchise_backgrounds(franchise_id: int):
    """Textless posters on TMDB for the series: the collection's and its movies', backdrops last."""
    row = _franchise_or_404(franchise_id)
    try:
        if not row["tmdb_id"]:
            found = await franchises.collection_id(row)
            franchises.update(franchise_id, {"tmdb_id": found})
            row = {**row, "tmdb_id": found}
        groups = await franchises.backgrounds(row)
    except (franchises.FranchiseError, tmdb.TmdbError, PlexError, SourceError) as exc:
        return {"groups": [], "proposal": None, "error": str(exc)}
    best = franchises.proposal(groups)
    views, proposal = [], None
    for group in groups:
        images = []
        for ref in group["images"]:
            image = refsign.image_dict(ref)
            if best is not None and ref.image_id == best.image_id:
                proposal = image["token"]
            images.append(image)
        views.append({"key": group["key"], "title": group["title"], "year": group["year"], "images": images})
    return {"groups": views, "proposal": proposal, "error": None}


@router.post("/franchises/{franchise_id}/apply", response_model=JobStarted)
async def franchise_apply(franchise_id: int, body: FranchiseApply):
    """Name, size and background from the editor, then the poster into Plex."""
    row = _franchise_or_404(franchise_id)
    if body.size is not None and not art.MIN_SIZE <= body.size <= art.TITLE_SIZE:
        raise HTTPException(400, f"Size between {art.MIN_SIZE} and {art.TITLE_SIZE}")
    background = None
    if body.background:
        try:
            background = refsign.ref(body.background).to_dict()
        except SourceError as exc:
            raise HTTPException(400, str(exc)) from exc
    name = " ".join(franchises.name_for(row, franchises.label_for(row["library_key"])).split())
    return start_job("franchise_poster", f"Franchise poster: {name}", franchises.save, franchise_id, body.title,
                     body.size, background, body.proposal)


@router.post("/franchises/{franchise_id}/keep", response_model=FranchiseDetail)
async def franchise_keep(franchise_id: int):
    """Leave the poster Plex shows."""
    _franchise_or_404(franchise_id)
    franchises.keep_plex(franchise_id)
    return _detail(franchises.get(franchise_id))


# -- the movies and their poster set ----------------------------------------------------------------
def _movie_view(movie: franchise_sets.Movie, item: dict | None, slot: dict | None, linked: set[str]) -> dict:
    if item is None or slot is None:
        return {"tmdb_id": movie.tmdb_id, "title": movie.title, "year": movie.year, "date": movie.date,
                "thumb": tmdb.poster_url(movie.poster)}
    source = views.source_name(slot["source"]) if slot["file"] and slot["source"] else None
    return {
        "tmdb_id": movie.tmdb_id,
        "title": item["title"],
        "year": item["year"] or movie.year,
        "date": movie.date,
        "item_key": item["key"],
        "thumb": views.slot_thumb(slot["id"], slot["file_sha1"]),
        "has_file": bool(slot["file"]),
        "origin": ", ".join(filter(None, (source, slot["designer"]))) or None,
        "linked": item["key"] in linked,
        "pending": bool(slot["waiting"]),
    }


async def _series_view(library_key: str, collection_id: int, member: str | None = None) -> dict:
    current = await franchise_sets.series(collection_id, member)
    link = franchise_sets.get(library_key, collection_id)
    linked = set(franchise_sets.followers(link)) if link else set()
    items: dict[str, list[dict]] = {}
    for item in franchise_sets.owned(library_key, current):
        items.setdefault(str(item["tmdb_id"]), []).append(item)
    keys = [f"m:{item['key']}" for group in items.values() for item in group]
    slots = {row["item_key"]: row for row in db.get().query_in("SELECT * FROM slots WHERE id IN ({marks})", keys)}
    row = await franchise_sets.in_plex(library_key, current)
    links = [{"label": "TMDB", "url": f"https://www.themoviedb.org/collection/{collection_id}"}]
    if site := views.safe_http_url(settings.get("mediux_site")):
        links.append({"label": "MediUX", "url": f"{site.rstrip('/')}/collections/{collection_id}"})
    return {
        "library_key": library_key,
        "library": _libraries().get(library_key, library_key),
        "tmdb_id": collection_id,
        "title": row["title"] if row else current.title,
        "count": len(keys),
        "franchise_id": row["id"] if row else None,
        "image": _image(row, franchises.state(row)) if row else tmdb.poster_url(current.poster),
        "movies": [_movie_view(movie, item, slots.get(item["key"]) if item else None, linked)
                   for movie in current.movies for item in items.get(str(movie.tmdb_id)) or [None]],
        "binding": views.link_view({**link, "bound_at": link["linked_at"]}) if link else None,
        "links": links,
    }


async def _lookup(library_key: str, find, member: str | None = None) -> dict:
    """The series behind a movie or a franchise in Plex, or why it could not be read."""
    if not (services.ready("tmdb") or services.ready("mediux")):
        return {"error": services.missing("tmdb")}
    try:
        collection_id = await find()
        return {"franchise": await _series_view(library_key, collection_id, member) if collection_id else None}
    except (SourceError, PlexError) as exc:
        return {"error": str(exc)}


@router.get("/items/{key}/franchise", response_model=FranchiseLookup)
async def item_franchise(key: str):
    """The film series a movie belongs to, None if it stands alone."""
    item = item_or_404(key)
    if item["type"] != "movie":
        return {}
    return await _lookup(item["library_key"], lambda: franchise_sets.collection_of(item), item["tmdb_id"])


@router.get("/franchises/{franchise_id}/movies", response_model=FranchiseLookup)
async def franchise_movies(franchise_id: int):
    row = _franchise_or_404(franchise_id)
    return await _lookup(row["library_key"], lambda: franchise_sets.of_franchise(row))


async def _series_or_error(library_key: str, collection_id: int) -> tuple[franchise_sets.Series, list[dict]]:
    if not db.get().one("SELECT 1 FROM libraries WHERE key=? AND type='movie'", (library_key,)):
        raise HTTPException(404, "Library not found")
    try:
        current = await franchise_sets.series(collection_id)
    except SourceError as exc:
        raise HTTPException(502, str(exc)) from exc
    return current, franchise_sets.owned(library_key, current)


def _franchise_set_view(entry, link: dict | None) -> dict:
    """The token names the set only: its posters are read again when it is applied."""
    return views.set_view(entry, link, token=refsign.sign_set(replace(entry.set, images=[])))


@router.get("/libraries/{library_key}/franchises/{tmdb_id}/sets", response_model=FranchiseSets)
async def franchise_set_list(library_key: str, tmdb_id: int, fresh: bool = False):
    current, movies = await _series_or_error(library_key, tmdb_id)
    link = franchise_sets.get(library_key, tmdb_id)
    ranked, errors, page = await franchise_sets.find_sets(current, movies, link, fresh)
    return {
        "sets": [_franchise_set_view(entry, link) for entry in ranked],
        "errors": {views.source_name(name): message for name, message in errors.items()},
        "tpdb_url": page,
        "missing": {name: services.missing(name) for name in sources.SET_SOURCES if not sources.source_enabled(name)},
    }


@router.post("/libraries/{library_key}/franchises/{tmdb_id}/sets/full", response_model=SetView)
async def franchise_set_full(library_key: str, tmdb_id: int, body: TokenBody):
    """Read the movies of a ThePosterDB set (the collection's page only shows one poster of it)."""
    current, movies = await _series_or_error(library_key, tmdb_id)
    try:
        chosen = refsign.poster_set(body.token)
        full = await franchise_sets.load(current, movies, chosen.source, chosen.set_key)
    except SourceError as exc:
        raise HTTPException(400, str(exc)) from exc
    if full is None:
        raise HTTPException(404, "Set no longer available")
    return _franchise_set_view(franchise_sets.rank(movies, [full])[0], franchise_sets.get(library_key, tmdb_id))


@router.post("/libraries/{library_key}/franchises/{tmdb_id}/bind", response_model=JobStarted)
async def franchise_bind(library_key: str, tmdb_id: int, body: TokenBody):
    """Write the set's posters for all movies of the series in the library. Movies that arrive later follow the set."""
    current, _ = await _series_or_error(library_key, tmdb_id)
    try:
        chosen = refsign.poster_set(body.token)
    except SourceError as exc:
        raise HTTPException(400, str(exc)) from exc
    return start_job("franchise_bind", f"Apply set: {current.title}", franchise_sets.link, library_key, tmdb_id,
                     chosen.source, chosen.set_key)


def _link_or_404(library_key: str, tmdb_id: int) -> dict:
    link = franchise_sets.get(library_key, tmdb_id)
    if link is None:
        raise HTTPException(404, "This franchise is not linked to a set")
    return link


@router.post("/libraries/{library_key}/franchises/{tmdb_id}/check", response_model=JobStarted)
async def franchise_check(library_key: str, tmdb_id: int):
    link = _link_or_404(library_key, tmdb_id)
    return start_job("setcheck_one", f"Check set: {link['title']}", franchise_sets.check_now, library_key, tmdb_id)


@router.post("/libraries/{library_key}/franchises/{tmdb_id}/unbind", response_model=Ok)
async def franchise_unbind(library_key: str, tmdb_id: int):
    _link_or_404(library_key, tmdb_id)
    await franchise_sets.unlink(library_key, tmdb_id)
    return {"ok": True, "message": "Unlinked. Files are kept, new movies are no longer set automatically."}
