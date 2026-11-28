"""Plex' franchises with posters drawn here: the list, the editor (name, size, background) and Apply."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException

from .. import db, jobs, settings
from ..collections import franchise_poster as art
from ..collections import franchises
from ..media import tmdb
from ..plex import PlexError
from ..posters import refsign
from ..posters.sources.base import SOURCE_NAMES, SourceError
from .common import start_job
from .images import plex_collection_image_url
from .schemas import (
    FranchiseApply,
    FranchiseBackgrounds,
    FranchiseDetail,
    FranchiseLayout,
    FranchisesPage,
    JobStarted,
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
