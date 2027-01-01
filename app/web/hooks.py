"""Webhooks from Sonarr, Radarr and Plex: start a sync soon after something new arrived.

Radarr and Sonarr name the title: the sync then also reads its folders, so a poster Radarr deleted
with the old release comes back from the backup.
"""
from __future__ import annotations

import hmac
import json
import logging
import math
import time
from collections import deque

from fastapi import APIRouter, HTTPException, Request

from .. import jobs, settings
from ..posters import tasks
from ..util import event
from . import auth

router = APIRouter(prefix="/api/hooks")
log = logging.getLogger("programarr")

DELAY = 90  # seconds: let Plex scan the new files first
HOOK_WINDOW = 60.0  # seconds
HOOK_IP_LIMIT = 15  # invalid token attempts per client address per window
HOOK_MAX_IPS = 4096

_pending_until = 0.0
_failures_by_ip: dict[str, deque[float]] = {}


def _now() -> float:
    return time.monotonic()


def reset_rate_limit() -> None:
    """Clear recorded invalid webhook attempts (new app instance, tests)."""
    _failures_by_ip.clear()


def reset() -> None:
    """A new start: no invalid attempts counted, no sync waiting."""
    global _pending_until
    _pending_until = 0.0
    reset_rate_limit()


def _prune(timestamps: deque[float], cutoff: float) -> None:
    while timestamps and timestamps[0] <= cutoff:
        timestamps.popleft()


def _retry_after(ip: str, now: float) -> int | None:
    cutoff = now - HOOK_WINDOW
    bucket = _failures_by_ip.get(ip)
    if bucket is None:
        return None
    _prune(bucket, cutoff)
    if not bucket:
        del _failures_by_ip[ip]
        return None
    if len(bucket) < HOOK_IP_LIMIT:
        return None
    return max(1, math.ceil(bucket[0] + HOOK_WINDOW - now))


def _record_failure(ip: str, now: float) -> None:
    cutoff = now - HOOK_WINDOW
    if ip not in _failures_by_ip and len(_failures_by_ip) >= HOOK_MAX_IPS:
        for key in list(_failures_by_ip):
            _prune(_failures_by_ip[key], cutoff)
            if not _failures_by_ip[key]:
                del _failures_by_ip[key]
        while len(_failures_by_ip) >= HOOK_MAX_IPS:
            _failures_by_ip.pop(next(iter(_failures_by_ip)))
    bucket = _failures_by_ip.setdefault(ip, deque())
    _prune(bucket, cutoff)
    bucket.append(now)
    if len(bucket) == HOOK_IP_LIMIT:
        log.warning("Webhook rate limit reached for %s (%d invalid token attempts in %ds)",
                    ip, HOOK_IP_LIMIT, int(HOOK_WINDOW))


def _extract_token(request: Request, query_token: str | None) -> str:
    header = (request.headers.get("x-programarr-token") or "").strip()
    if header:
        return header
    authorization = (request.headers.get("authorization") or "").strip()
    if authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return (query_token or "").strip()


def _check(request: Request, token: str | None) -> None:
    ip = auth._client_ip(request)
    now = _now()
    wait = _retry_after(ip, now)
    if wait is not None:
        unit = "second" if wait == 1 else "seconds"
        raise HTTPException(
            429,
            f"Too many invalid webhook attempts. Try again in {wait} {unit}.",
            headers={"Retry-After": str(wait)},
        )
    expected = str(settings.get("hook_token") or "")
    supplied = _extract_token(request, token)
    if not expected or not supplied or not hmac.compare_digest(
        supplied.encode("utf-8"), expected.encode("utf-8")
    ):
        _record_failure(ip, now)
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
    _check(request, token)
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
    _check(request, token)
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
    _check(request, token)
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
