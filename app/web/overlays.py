"""Overlays: the libraries, each library's options with previews, dry run, going live and taking them off."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response

from .. import db, imaging
from ..media import mdblist
from ..overlays import engine, store, values
from ..plex import PlexError
from ..posters.sources.base import SourceError
from ..util import plural
from .common import start_job
from .images import placeholder
from .schemas import JobStarted, OverlayConfig, OverlayLibraries, OverlayView

router = APIRouter(tags=["overlays"])


def _library_or_404(library_key: str) -> dict:
    lib = db.get().one("SELECT * FROM libraries WHERE key=? AND enabled=1 AND type IN ('movie','show')",
                       (library_key,))
    if not lib:
        raise HTTPException(404, "Library not found")
    return lib


def _kind(library_key: str) -> str:
    return f"overlays-{library_key}"


def _running(library_key: str) -> bool:
    return bool(db.get().scalar("SELECT 1 FROM jobs WHERE kind=? AND status IN ('queued','running') LIMIT 1",
                                (_kind(library_key),), 0))


def _view(lib: dict, seed: int = 0) -> dict:
    current = store.library(lib["key"])
    summary = current["summary"] or None
    return {
        "key": lib["key"], "title": lib["title"], "type": lib["type"], "mode": current["mode"],
        "config": current["config"], "saved": current["saved"], "summary": summary,
        "run_at": current["run_at"], "live_at": current["live_at"], "error": current["error"],
        "running": _running(lib["key"]), "samples": engine.samples(lib["key"], current["config"], seed=seed),
        "unsupported": values.unsupported(lib["key"]), "mdblist": mdblist.configured(),
    }


def _message(summary: dict) -> str:
    if summary.get("live"):
        text = f"{plural(summary.get('written', 0), 'poster', 'posters')} written"
        if summary.get("failed"):
            text += f", {summary['failed']} failed"
        return text
    return f"Dry run: {plural(summary.get('pending', 0), 'poster', 'posters')} would change"


async def _run(library_key: str) -> dict:
    summary = await engine.run(library_key)
    return {**summary, "message": _message(summary)}


async def _go_live(library_key: str) -> dict:
    summary = await engine.go_live(library_key)
    return {**summary, "message": _message(summary)}


async def _remove(library_key: str) -> dict:
    result = await engine.remove(library_key)
    return {**result, "message": f"{plural(result['restored'], 'poster', 'posters')} back to the original"}


@router.get("/api/overlays", response_model=OverlayLibraries)
async def overlay_libraries():
    rows = db.get().query("SELECT * FROM libraries WHERE enabled=1 AND type IN ('movie','show') ORDER BY title")
    return {
        "libraries": [{"key": row["key"], "title": row["title"], "type": row["type"],
                       "mode": store.library(row["key"])["mode"], "drawn": engine.drawn_count(row["key"])}
                      for row in rows],
        "sources": [{"value": key, "label": label} for key, label in store.SOURCES.items()],
        "mdblist": mdblist.configured(),
    }


@router.get("/api/overlays/{library_key}", response_model=OverlayView)
async def overlay_view(library_key: str, seed: int = 0):
    return _view(_library_or_404(library_key), seed)


@router.put("/api/overlays/{library_key}", response_model=OverlayView)
async def overlay_save(library_key: str, body: OverlayConfig):
    """New options; live, the posters are drawn again where they change."""
    lib = _library_or_404(library_key)
    try:
        current = store.save(library_key, body.model_dump())
    except store.ConfigError as exc:
        raise HTTPException(400, str(exc)) from exc
    if current["mode"] == "live":
        start_job(_kind(library_key), f"Overlays, {lib['title']}", _run, library_key, lane="bg", dedupe=True)
    return _view(lib)


@router.post("/api/overlays/{library_key}/run", response_model=JobStarted)
async def overlay_run(library_key: str):
    lib = _library_or_404(library_key)
    return start_job(_kind(library_key), f"Overlays, {lib['title']}", _run, library_key, lane="bg", dedupe=True)


@router.post("/api/overlays/{library_key}/live", response_model=JobStarted)
async def overlay_go_live(library_key: str):
    """Write the overlays onto the posters; the clean posters are kept as originals."""
    lib = _library_or_404(library_key)
    return start_job(_kind(library_key), f"Overlays live, {lib['title']}", _go_live, library_key, lane="bg")


@router.post("/api/overlays/{library_key}/remove", response_model=JobStarted)
async def overlay_remove(library_key: str):
    """Every poster back to its original; the library goes back to dry run."""
    lib = _library_or_404(library_key)
    return start_job(_kind(library_key), f"Remove overlays, {lib['title']}", _remove, library_key, lane="bg")


def _options(rating: str, quality: str) -> dict:
    """Options from the preview address: rating=<source>.<corner>.<size>, quality=<corner>.<size>; empty = off."""
    options = store.normalise(None)
    parts = rating.split(".") if rating else []
    options["rating"]["on"] = len(parts) == 3
    if len(parts) == 3:
        options["rating"].update(source=parts[0], corner=parts[1], size=parts[2])
    parts = quality.split(".") if quality else []
    options["quality"]["on"] = len(parts) == 2
    if len(parts) == 2:
        options["quality"].update(corner=parts[0], size=parts[1])
    return store.normalise(options)


@router.get("/img/overlay/{item_key}")
async def overlay_preview(item_key: str, rating: str = "", quality: str = "", w: int = 400):
    """A title's poster with overlays drawn as the options say, not kept."""
    try:
        options = _options(rating, quality)
        data = await engine.preview(item_key, options, max(120, min(w, 900)))
    except (store.ConfigError, SourceError, PlexError, OSError, imaging.ImageError):
        return placeholder()
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=600"})

