"""Webhooks from Sonarr, Radarr and Plex: start a sync soon after something new arrived.

Radarr and Sonarr name the title: the sync then also reads its folders, so a poster Radarr deleted
with the old release comes back from the backup.
"""
from __future__ import annotations

import hmac
import json
import time

from fastapi import APIRouter, HTTPException, Request

from .. import jobs, settings
from ..posters import tasks
from ..util import event

router = APIRouter(prefix="/api/hooks")

DELAY = 90  # seconds: let Plex scan the new files first
_pending_until = 0.0


def _check(token: str | None) -> None:
    expected = settings.get("hook_token")
    if not token or not hmac.compare_digest(token, expected):
        raise HTTPException(403, "Missing or invalid token")


def _object(value) -> dict:
    """A part of the payload that should be an object; anything else counts as empty."""
    return value if isinstance(value, dict) else {}


async def _json(request: Request) -> dict:
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, "Invalid JSON") from None
    if not isinstance(body, dict):
        raise HTTPException(400, "Expected a JSON object")
    return body


def _schedule(reason: str) -> bool:
    global _pending_until
    now = time.time()
    if now < _pending_until:
        return False
    _pending_until = now + DELAY

    async def submit():
        jobs.runner.submit("sync", "Sync after webhook", tasks.sync_and_process, dedupe=True)

    jobs.runner.later(DELAY, submit)
    event("info", "webhook", f"{reason}: sync in {DELAY} s")
    return True


@router.post("/sonarr")
async def sonarr(request: Request, token: str | None = None):
    _check(token)
    body = await _json(request)
    kind = body.get("eventType", "")
    if kind == "Test":
        return {"ok": True, "message": "Programarr received the test"}
    if kind in ("Download", "SeriesAdd", "Rename", "ImportComplete"):
        series = _object(body.get("series"))
        if kind != "SeriesAdd":
            tasks.name_title("show", {"tvdb_id": series.get("tvdbId"), "tmdb_id": series.get("tmdbId"),
                                      "imdb_id": series.get("imdbId")})
        _schedule(f"Sonarr {kind} ({series.get('title', 'Show')})")
        return {"ok": True}
    return {"ok": True, "message": "Nothing to do for this event"}


@router.post("/radarr")
async def radarr(request: Request, token: str | None = None):
    _check(token)
    body = await _json(request)
    kind = body.get("eventType", "")
    if kind == "Test":
        return {"ok": True, "message": "Programarr received the test"}
    if kind in ("Download", "MovieAdded", "Rename"):
        movie = _object(body.get("movie"))
        if kind != "MovieAdded":
            tasks.name_title("movie", {"tmdb_id": movie.get("tmdbId"), "imdb_id": movie.get("imdbId")})
        _schedule(f"Radarr {kind} ({movie.get('title', 'Movie')})")
        return {"ok": True}
    return {"ok": True, "message": "Nothing to do for this event"}


@router.post("/plex")
async def plex(request: Request, token: str | None = None):
    _check(token)
    form = await request.form()
    raw = form.get("payload")
    if not isinstance(raw, str):
        raise HTTPException(400, "Missing payload")
    try:
        payload = json.loads(raw)
    except ValueError:
        raise HTTPException(400, "Invalid JSON") from None
    if not isinstance(payload, dict):
        raise HTTPException(400, "Expected a JSON object")
    if payload.get("event") == "library.new":
        meta = _object(payload.get("Metadata"))
        _schedule(f"Plex: new in library ({meta.get('grandparentTitle') or meta.get('title', '')})")
        return {"ok": True}
    return {"ok": True, "message": "Nothing to do for this event"}
