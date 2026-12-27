"""Radarr and Sonarr API v3: requests, the connection test and where a title stands there."""
from __future__ import annotations

import asyncio
import math
import time
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any
from urllib.parse import quote

import httpx

from .. import http, jobs, services, settings
from ..util import safe_http_url

SERVICES = {
    "radarr": {"label": "Radarr", "kind": "movie"},
    "sonarr": {"label": "Sonarr", "kind": "show"},
}


class ArrError(Exception):
    """Radarr or Sonarr could not answer; the message is meant for the UI."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class FlowUnavailable(Exception):
    """The service stayed offline through both retries. Stop even if a caller handles ArrError."""


_FLOW = ContextVar("arr_flow", default=False)
RETRY_DELAYS = (60, 120)  # seconds: a restart or an update of Radarr or Sonarr fits in


@contextmanager
def flow_requests():
    """Keep the retry budget local to this run, including exclusion and collection lookups."""
    token = _FLOW.set(True)
    try:
        yield
    finally:
        _FLOW.reset(token)


def for_kind(kind: str) -> str:
    return "radarr" if kind == "movie" else "sonarr"


def label(service: str) -> str:
    return SERVICES[service]["label"]


def configured(service: str) -> bool:
    return services.ready(service)


def link_base(service: str) -> str:
    """Address for links in the browser: the external one if set, else the one Programarr uses."""
    raw = safe_http_url(settings.get(f"{service}_external_url")) or safe_http_url(settings.get(f"{service}_url"))
    return raw.rstrip("/") if raw else ""


def _problem(name: str, response: httpx.Response) -> str:
    """The validation messages Radarr and Sonarr send with a 400, else the status."""
    try:
        data = response.json()
    except ValueError:
        return f"{name} returned {response.status_code}"
    rows = data if isinstance(data, list) else [data] if isinstance(data, dict) else []
    messages = []
    for row in rows:
        if isinstance(row, dict):
            text = row.get("errorMessage") or row.get("message") or row.get("error")
            if text and text not in messages:
                messages.append(str(text))
    return f"{name}: {'; '.join(messages)}" if messages else f"{name} returned {response.status_code}"


async def request(service: str, method: str, path: str, params: dict | None = None, body: Any = None,
                  url: str | None = None, key: str | None = None, timeout: float = 15.0) -> Any:
    delays = RETRY_DELAYS if _FLOW.get() else ()
    for attempt in range(len(delays) + 1):
        try:
            if attempt and method == "POST":
                # A response can be lost after the server committed an add. Check its unique key
                # before repeating the POST, including tags and import-list exclusions.
                field = "label" if path == "/tag" else "tmdbId" if service == "radarr" else "tvdbId"
                rows = await _once(service, "GET", path, None, None, url, key, timeout)
                if not isinstance(rows, list) or field not in (body or {}):
                    raise ArrError(f"{label(service)}: could not verify the previous add")
                existing = next((row for row in rows if row.get(field) == body[field]), None)
                if existing is not None:
                    return existing
            return await _once(service, method, path, params, body, url, key, timeout)
        except ArrError as exc:
            if not delays or not (isinstance(exc.__cause__, httpx.TransportError)
                                  or exc.status in (408, 502, 503, 504)):
                raise
            if attempt == len(delays):
                raise FlowUnavailable(f"{label(service)} unreachable after {attempt + 1} attempts: {exc}") from exc
            await _pause(f"{label(service)} unreachable, retry {attempt + 1} of {len(delays)}", delays[attempt])


async def _pause(message: str, seconds: float) -> None:
    """Wait for the next attempt. The job counts down and can be cancelled meanwhile."""
    until = time.monotonic() + seconds
    while (left := until - time.monotonic()) > 0:
        minutes, rest = divmod(math.ceil(left), 60)
        jobs.progress(0, 0, f"{message} in {minutes}:{rest:02d}")  # no count, the app shows that before a message
        await asyncio.sleep(min(left, 1))
    jobs.progress()


async def _once(service: str, method: str, path: str, params: dict | None, body: Any,
                url: str | None, key: str | None, timeout: float) -> Any:
    name = label(service)
    if url is None and key is None and not configured(service):
        raise ArrError(services.missing(service))
    base = (url or settings.get(f"{service}_url") or "").rstrip("/")
    key = key or settings.get(f"{service}_key")
    if not base or not key:
        raise ArrError(f"{name}: address and API key are required")
    async with http.client(timeout=timeout, headers={"X-Api-Key": key, "Accept": "application/json"},
                           origin=base) as client:  # the key goes nowhere else, not even by redirect
        try:
            response = await client.request(method, f"{base}/api/v3{path}", params=params or {},
                                            json=body if body is not None else None)
        except httpx.HTTPError as exc:
            raise ArrError(f"Cannot reach {name} ({base}): {exc.__class__.__name__}") from exc
        except http.RedirectRefused as exc:
            raise ArrError(f"{name} {exc}: use that address under Settings › Services") from exc
    if response.status_code == 401:
        raise ArrError(f"{name} rejects the API key", 401)
    if response.status_code == 404:
        raise ArrError(f"{name} cannot find {path.split('?')[0]}", 404)
    if response.status_code >= 400:
        raise ArrError(_problem(name, response), response.status_code)
    if not response.content:
        return None
    try:
        return response.json()
    except ValueError as exc:
        raise ArrError(f"{name} sent no JSON (is this the {name} address?)") from exc


async def get(service: str, path: str, params: dict | None = None, url: str | None = None, key: str | None = None):
    return await request(service, "GET", path, params, url=url, key=key)


async def test(service: str, url: str | None = None, key: str | None = None) -> str:
    data = await get(service, "/system/status", url=url, key=key)
    name = data.get("appName") or label(service)
    return f"Connected to {name} {data.get('version', '')}".strip()


async def lookup(kind: str, tmdb_id: str | int | None, tvdb_id: str | int | None, imdb_id: str | None,
                 title: str = "") -> dict | None:
    """Where the title stands in Radarr (movies) or Sonarr (shows); None when that service is not set up."""
    service = for_kind(kind)
    if not configured(service):
        return None
    result = {"service": service, "label": label(service), "present": False, "monitored": None, "downloaded": None,
              "url": None, "error": None}
    base = link_base(service)
    try:
        if service == "radarr" and tmdb_id:
            rows = await get(service, "/movie", {"tmdbId": tmdb_id})
        elif service == "sonarr" and tvdb_id:
            rows = await get(service, "/series", {"tvdbId": tvdb_id})
        else:
            rows = []
    except ArrError as exc:
        result["error"] = str(exc)
        return result
    found = next((row for row in rows if isinstance(row, dict)), None) if isinstance(rows, list) else None
    if found and found.get("titleSlug"):
        result.update(present=True, monitored=bool(found.get("monitored")),
                      url=f"{base}/{'movie' if service == 'radarr' else 'series'}/{found['titleSlug']}" if base else None)
        if service == "radarr":
            result["downloaded"] = bool(found.get("hasFile"))
        else:
            stats = found.get("statistics") or {}
            total = stats.get("episodeCount") or 0
            result["downloaded"] = bool(total) and (stats.get("episodeFileCount") or 0) >= total
        return result
    if service == "radarr":
        term = f"tmdb:{tmdb_id}" if tmdb_id else f"imdb:{imdb_id}" if imdb_id else title
    else:
        term = f"tvdb:{tvdb_id}" if tvdb_id else title
    result["url"] = f"{base}/add/new?term={quote(str(term))}" if base and term else None
    return result
