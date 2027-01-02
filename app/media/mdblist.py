"""MDBList: ratings for the media cache, and the user's lists. Free accounts allow 1000 requests a day."""
from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx

from .. import cache, db, http, services, settings

log = logging.getLogger("programarr.mdblist")

BATCH = 100
SINGLE_PER_CALL = 150  # titles per call asked one by one, when MDBList refuses batches (free: 1000 requests a day)
_limit = asyncio.Semaphore(2)


class MdblistError(Exception):
    """MDBList could not answer; the message is meant for the UI."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def configured() -> bool:
    return services.ready("mdblist")


async def request(method: str, path: str, params: dict | None = None, body: dict | None = None,
                  key: str | None = None):
    data, _ = await _request(method, path, params, body, key)
    return data


async def _request(method: str, path: str, params: dict | None = None, body: dict | None = None,
                   key: str | None = None) -> tuple[Any, httpx.Headers | None]:
    """The answer and its headers; (None, None) when MDBList does not know the address."""
    if not key and not configured():
        raise MdblistError(services.missing("mdblist"))
    key = key or settings.get("mdblist_key")
    base = (settings.get("mdblist_api") or "https://api.mdblist.com").rstrip("/")
    query = {"apikey": key, **{k: v for k, v in (params or {}).items() if v not in (None, "")}}
    async with _limit, http.client(timeout=40.0, headers={"Accept": "application/json"}, origin=base) as client:
        try:
            response = await client.request(method, f"{base}{path}", params=query, json=body)
        except httpx.HTTPError as exc:
            raise MdblistError(f"Cannot reach MDBList: {exc.__class__.__name__}") from exc
        except http.RedirectRefused as exc:
            raise MdblistError(f"MDBList {exc}") from exc
    if response.status_code in (401, 403):
        message = _message(response) or "MDBList rejects the key"
        raise MdblistError(message, response.status_code)
    if response.status_code == 429:
        raise MdblistError("MDBList request limit reached for today", 429)
    if response.status_code == 404:
        return None, None
    if response.status_code >= 400:
        raise MdblistError(_message(response) or f"MDBList returned {response.status_code}", response.status_code)
    try:
        return response.json(), response.headers
    except ValueError as exc:
        raise MdblistError("MDBList sent no JSON") from exc


LIST_PAGE = 1000  # MDBList answers at most 1000 list items per request


async def list_page(ref: str, offset: int, limit: int, unified: bool) -> tuple[Any, bool]:
    """One page of a list's items (None if MDBList does not know the list) and whether more follow.
    Unified: movies and shows in one array in the list's order, else one array for each."""
    params = {"limit": min(limit, LIST_PAGE), "offset": offset, "unified": "true" if unified else None}
    data, headers = await _request("GET", f"/lists/{ref}/items", params)
    more = headers is not None and headers.get("x-has-more", "").lower() == "true"
    return data, more


def _message(response: httpx.Response) -> str | None:
    try:
        data = response.json()
    except ValueError:
        return None
    if isinstance(data, dict):
        text = data.get("error") or data.get("message") or data.get("detail")
        return str(text)[:200] if text else None
    return None


async def account(key: str | None = None) -> dict:
    """User name and today's request count."""
    data = await request("GET", "/user", key=key) or {}
    return {
        "user": data.get("username") or data.get("name") or data.get("user_name"),
        "limit": data.get("api_requests"),
        "used": data.get("api_requests_count"),
        "patron": data.get("patron_status") or data.get("patreon_status"),
    }


LIST_NAME_SECONDS = 7 * 86400


def cached_list_name(ref: str) -> str | None:
    """The list's title on MDBList, by 'user/slug' or number, if it was read before."""
    return cache.get(f"mdblist:list:{ref}")


def remember_list_name(row: dict, *refs: str) -> None:
    name = " ".join(str(row.get("name") or "").split())
    if not name:
        return
    user = row.get("user_name") or row.get("username")
    keys = {ref for ref in refs if ref}
    if user and row.get("slug"):
        keys.add(f"{user}/{row['slug']}")
    if row.get("id"):
        keys.add(str(row["id"]))
    for key in keys:
        cache.put(f"mdblist:list:{key}", name, LIST_NAME_SECONDS)


async def list_name(ref: str) -> str | None:
    """The list's title; one request, then a week from the cache. None if MDBList does not say."""
    cached = cached_list_name(ref)
    if cached:
        return cached
    try:
        data = await request("GET", f"/lists/{ref}")
    except MdblistError:
        return None
    row = data[0] if isinstance(data, list) and data else data if isinstance(data, dict) else None
    if not isinstance(row, dict):
        return None
    remember_list_name(row, ref)
    return cached_list_name(ref)


async def my_lists() -> list[dict]:
    data = await request("GET", "/lists/user") or []
    rows = data if isinstance(data, list) else data.get("lists") or []
    for row in rows:
        if isinstance(row, dict):
            remember_list_name(row)
    return [
        {
            "id": row.get("id"),
            "name": row.get("name") or "",
            "slug": row.get("slug") or "",
            "user": row.get("user_name") or row.get("username") or "",
            "items": row.get("items"),
            "dynamic": bool(row.get("dynamic")),
            "mediatype": row.get("mediatype") or "",
        }
        for row in rows
        if isinstance(row, dict) and row.get("id")
    ]


# -- ratings ---------------------------------------------------------------------------------------

def _number(value, cast=float):
    try:
        return cast(value) if value not in (None, "", 0, "0") else None
    except (TypeError, ValueError):
        return None


# Sources whose score (0-100, as MDBList puts them side by side) is kept besides MDBList's own.
SCORE_SOURCES = ("imdb", "tmdb", "trakt", "letterboxd", "tomatoes", "popcorn", "metacritic")


def parse_ratings(item: dict) -> dict:
    """IMDb rating and votes, Rotten Tomatoes critics and audience from one MDBList media answer, and
    the scores of MDBList and each source on its 0-100 scale (for the rating overlay)."""
    values = {"imdb_rating": None, "imdb_votes": None, "rt_critics": None, "rt_audience": None}
    scores: dict[str, int] = {}
    if overall := _number(item.get("score"), lambda v: round(float(v))):
        scores["mdblist"] = overall
    for rating in item.get("ratings") or []:
        if not isinstance(rating, dict):
            continue
        source = str(rating.get("source") or "").lower()
        value = rating.get("value")
        score = _number(rating.get("score"), lambda v: round(float(v)))
        if source in SCORE_SOURCES and score:
            scores[source] = score
        if source == "imdb":
            values["imdb_rating"] = _number(value)
            values["imdb_votes"] = _number(rating.get("votes"), int)
        elif source == "tomatoes":
            values["rt_critics"] = _number(value if value is not None else rating.get("score"), lambda v: round(float(v)))
        elif source in ("popcorn", "tomatoesaudience"):
            values["rt_audience"] = _number(value if value is not None else rating.get("score"), lambda v: round(float(v)))
    values["scores"] = db.dumps(scores) if scores else None
    return values


def _tvdb_id(item: dict) -> int | None:
    ids = item.get("ids") if isinstance(item.get("ids"), dict) else {}
    for value in (ids.get("tvdb"), ids.get("tvdbid"), item.get("tvdbid"), item.get("tvdb_id")):
        try:
            if value and int(value) > 0:
                return int(value)
        except (TypeError, ValueError):
            continue
    return None


def _tmdb_id(item: dict) -> int | None:
    ids = item.get("ids") if isinstance(item.get("ids"), dict) else {}
    for value in (ids.get("tmdb"), ids.get("tmdbid"), item.get("tmdbid"), item.get("tmdb_id")):
        try:
            if value:
                return int(value)
        except (TypeError, ValueError):
            continue
    return None


async def _batch(kind: str, tmdb_ids: list[int]) -> list[dict]:
    """Media answers for many TMDB IDs; falls back to one request per title when batches are refused."""
    mediatype = "movie" if kind == "movie" else "show"
    if not cache.get("mdblist:single"):
        data = None
        try:
            data = await request("POST", f"/tmdb/{mediatype}", body={"ids": tmdb_ids})
        except MdblistError as exc:
            if exc.status not in (400, 403, 405, 413):
                raise
            if len(tmdb_ids) > 1 and exc.status in (400, 413):
                half = len(tmdb_ids) // 2
                return await _batch(kind, tmdb_ids[:half]) + await _batch(kind, tmdb_ids[half:])
            log.info("MDBList batch refused (%s), asking per title", exc)
        if isinstance(data, dict):
            data = data.get("items") or data.get("results") or data.get("data") or []
        if isinstance(data, list):
            rows = [row for row in data if isinstance(row, dict)]
            if not rows or any(_tmdb_id(row) for row in rows):
                return rows  # none of these titles on MDBList, or answers we can read
        cache.put("mdblist:single", True, 86400)
    rows = []
    for tmdb_id in tmdb_ids:
        data = await request("GET", f"/tmdb/{mediatype}/{tmdb_id}")
        if data is None:  # not on MDBList
            rows.append({"ids": {"tmdb": tmdb_id}})
        elif isinstance(data, dict) and (data.get("title") or data.get("ratings")):
            ids = data.get("ids") if isinstance(data.get("ids"), dict) else {}
            rows.append({**data, "ids": {**ids, "tmdb": ids.get("tmdb") or tmdb_id}})
    return rows


async def refresh_ratings(media_ids: list[int], max_age_days: int | None = None) -> int:
    """Ratings for these titles where missing or older than the setting; returns how many were asked for."""
    if not media_ids or not configured():
        return 0
    keep = int(settings.get("ratings_days") or 7)
    limit = db.now() - (keep if max_age_days is None else max_age_days) * 86400
    rows = db.get().query_in(
        "SELECT id, kind, tmdb_id, tvdb_id, scores FROM media_cache WHERE id IN ({marks}) AND tmdb_id IS NOT NULL "
        "AND (ratings_at IS NULL OR ratings_at < ?)",
        media_ids, after=[limit],
    )
    asked = single = 0
    for kind in ("movie", "show"):
        wanted = [row for row in rows if row["kind"] == kind]
        start = 0
        while start < len(wanted):
            size = BATCH
            if cache.get("mdblist:single"):  # one request per title: a few each time, the rest later
                size = min(BATCH, SINGLE_PER_CALL - single)
                if size <= 0:
                    log.info("MDBList ratings: %d titles left for later", len(rows) - asked)
                    return asked
            chunk = wanted[start:start + size]
            start += size
            answers = await _batch(kind, [row["tmdb_id"] for row in chunk])
            if cache.get("mdblist:single"):  # also when this batch was just refused
                single += len(chunk)
            by_tmdb = {tmdb_id: item for item in answers if (tmdb_id := _tmdb_id(item))}
            database = db.get()
            with database.transaction():
                for row in chunk:
                    item = by_tmdb.get(row["tmdb_id"])
                    if item is None:
                        # Maybe MDBList does not know it, which a batch does not say. Due again after a day: asked for
                        # each time, such titles would use up the requests of the others.
                        database.update("media_cache", "id", row["id"], {"ratings_at": db.now() - (keep - 1) * 86400})
                        continue
                    # A rating that the answer leaves out stays as it was.
                    values = {name: value for name, value in parse_ratings(item).items() if value is not None}
                    if "scores" in values:
                        values["scores"] = db.dumps({**db.loads(row["scores"], {}), **db.loads(values["scores"], {})})
                    values["ratings_at"] = db.now()
                    if kind == "show" and not row["tvdb_id"] and (tvdb := _tvdb_id(item)):
                        values["tvdb_id"] = tvdb  # TMDB has no TVDB link for it, MDBList does
                    database.update("media_cache", "id", row["id"], values)
            asked += len(chunk)
    return asked
