"""Plex Watchlist: the movies and shows on the Watchlist of the connected Plex account.

Plex keeps it online with the account, so it is read without the media server. The address is the one of Plex' API
description (getWatchlist) and of python-plexapi. The token goes to no other, and all requests are GET.
"""
from __future__ import annotations

import re
from collections.abc import AsyncIterator
from typing import ClassVar

import httpx

from .. import cache, http, jobs, settings
from ..plex import client_headers, parse_guids
from .base import SLUG, Adapter, Fetched, Field, RawEntry, SourceError, int_or_none

SERVICE = "https://discover.provider.plex.tv"  # not a setting: the token of the account must go nowhere else
SITE = "https://watch.plex.tv"
QUERY = {"sort": "watchlistedAt:desc", "includeGuids": 1, "X-Plex-Container-Size": 50}
# After a 400: Plex has lowered its limit for a page without notice, and includeGuids is only known from servers.
PLAIN = {"sort": "watchlistedAt:desc", "X-Plex-Container-Size": 10}
IDS_DAYS = 180
NO_IDS_DAYS = 7
SETUP = "Set up Plex under Settings › Plex"
DENIED = "Plex denies access to the Watchlist: enter a valid token of the server's owner under Settings › Plex"
UNEXPECTED = "The Plex Watchlist sent an unexpected answer"

_KEY = re.compile(r"[\w-]+", re.ASCII)
_NUMBER = re.compile(r"[1-9]\d*", re.ASCII)
_IDS = {"tmdb": _NUMBER, "imdb": re.compile(r"tt\d+", re.ASCII), "tvdb": _NUMBER}


class Refused(SourceError):
    """Plex answered with an error status."""

    def __init__(self, status: int):
        if status in (401, 403):
            message = DENIED
        elif status == 429:
            message = "The Plex Watchlist asks to slow down, try again later"
        else:
            message = f"The Plex Watchlist returned {status}"
        super().__init__(message)
        self.status = status


async def _get(path: str, params: dict | None = None) -> tuple[list[dict], dict]:
    """The titles in one of Plex' answers, and what it says about them."""
    token = (settings.get("plex_token") or "").strip()
    if not token:
        raise SourceError(SETUP)
    if not token.isascii():
        raise SourceError(DENIED)  # copied with an ellipsis or the like: no header takes it
    async with http.client(timeout=30.0, headers=client_headers(token), origin=SERVICE) as client:
        try:
            response = await client.get(f"{SERVICE}{path}", params=params)
        except httpx.HTTPError as exc:
            raise SourceError(f"Cannot reach the Plex Watchlist: {exc.__class__.__name__}") from exc
        except http.RedirectRefused as exc:
            raise SourceError(f"The Plex Watchlist {exc}") from exc
    if response.status_code >= 400:
        raise Refused(response.status_code)
    try:
        container = response.json()["MediaContainer"]
        rows = container.get("Metadata") or []
        if all(_KEY.fullmatch(row["ratingKey"]) for row in rows):
            return rows, container
    except (ValueError, LookupError, TypeError, AttributeError):  # no JSON, or not what Plex describes
        pass
    raise SourceError(UNEXPECTED)


async def _pages() -> AsyncIterator[tuple[list[dict], int | None, bool]]:
    """The Watchlist page by page, newest title first: the titles, how many Plex counts in all, and whether the list
    moved since the page before. A later page starts with the last title of the one before it. A title that came,
    went or changed its place in between puts another one there. Plex need not count the titles: the list then ends
    with a page that has nothing beyond that shared one."""
    start, query, last, seen = 0, QUERY, None, set()
    while True:
        try:
            rows, container = await _get("/library/sections/watchlist/all", {**query, "X-Plex-Container-Start": start})
        except Refused as exc:
            if exc.status != 400 or query is PLAIN:
                raise
            query = PLAIN
            continue
        total = int_or_none(container.get("totalSize"))
        if total is None:
            keys = {row["ratingKey"] for row in rows}
            # Neither titles nor a number is no empty list. And a page of titles read before would never be the last.
            if int_or_none(container.get("size")) != len(rows) or (len(rows) > 1 and keys <= seen):
                raise SourceError(UNEXPECTED)
            seen |= keys
        elif total < len(rows):
            raise SourceError(UNEXPECTED)
        shared = bool(rows) and rows[0]["ratingKey"] == last
        yield rows[shared:], total, last is not None and bool(rows) and not shared
        if len(rows) <= (last is not None) or (total is not None and start + len(rows) >= total):
            return
        start, last = start + len(rows) - 1, rows[-1]["ratingKey"]


def _ids(item: dict) -> dict:
    """The IDs Plex names for a title; a malformed one counts as missing. Anything but a list of them is no answer."""
    guids = item.get("Guid") or []
    if not (isinstance(guids, list) and all(isinstance(guid, dict) for guid in guids)):
        raise SourceError(UNEXPECTED)
    return {name: value if name == "imdb" else int(value) for name, value in parse_guids(item).items()
            if value and _IDS[name].fullmatch(value)}


def _cached(key: str) -> str:
    return f"plex:ids:{key}"


def _readable(row: dict) -> bool:
    """Whether a row says what it is. Without that nobody knows whether it belongs on the list."""
    return all(isinstance(row.get(name), str) and row[name] for name in ("type", "title"))


def _entry(row: dict, position: int, known: dict) -> RawEntry | None:
    """A movie or show on the Watchlist, None for anything else."""
    kind, key, slug = row.get("type"), row["ratingKey"], str(row.get("slug") or "")
    if kind not in ("movie", "show"):
        return None
    return RawEntry(
        position=position,
        title=row["title"],
        year=int_or_none(row.get("year")),
        kind=kind,
        ids=_ids(row) or known.get(_cached(key)) or {},
        url=f"{SITE}/{kind}/{slug}" if SLUG.fullmatch(slug) else None,
        extra={"plex": key},
    )


def _repeated(entry: RawEntry, by_id: dict[tuple, RawEntry]) -> bool:
    """Plex can have a title twice, with keys of their own: they share an ID, and no other ID differs."""
    ids = [(entry.kind, *pair) for pair in entry.ids.items()]
    twin = next((by_id[found] for found in ids if found in by_id), None)
    if twin and all(twin.ids.get(name, value) == value for _, name, value in ids):
        return True
    by_id.update((found, entry) for found in ids)
    return False


class PlexWatchlist(Adapter):
    key = "plex_watchlist"
    label = "Plex Watchlist"
    fields: ClassVar[list[Field]] = [
        Field("limit", "Titles", "number", default=100, min=1, max=1000,
              hint="Newest first. Watchlist: account of the Plex token under Settings › Plex."),
    ]

    def missing(self) -> str | None:
        return None if settings.get("plex_token") else SETUP

    def describe(self, params: dict) -> str:
        return self.label

    async def fetch(self, params: dict) -> Fetched:
        limit = params["limit"]
        entries: list[RawEntry] = []
        listed: set[str] = set()  # Plex' keys
        by_id: dict[tuple, RawEntry] = {}
        total, others, unreadable, changed, trouble, started = None, 0, 0, False, None, False
        try:
            async for rows, count, moved in _pages():
                started = True
                jobs.progress(len(entries), limit if count is None else min(count, limit))
                # A title again, other than the one two pages share, has moved past one that was not read.
                again = any(row["ratingKey"] in listed for row in rows)
                changed = changed or moved or again or (None not in (total, count) and total != count)
                total = total if count is None else count
                known = cache.get_many([_cached(row["ratingKey"]) for row in rows])
                for row in rows:
                    if len(entries) == limit:
                        break
                    if row["ratingKey"] in listed:
                        continue
                    listed.add(row["ratingKey"])
                    if not _readable(row):
                        unreadable += 1
                        continue
                    entry = _entry(row, len(entries) + 1, known)
                    if entry is None:
                        others += 1
                    elif not _repeated(entry, by_id):
                        entries.append(entry)
                if len(entries) == limit:
                    break
        except SourceError as exc:
            if not started:
                raise
            trouble = str(exc)
        if not trouble and total is not None and len(entries) < limit and len(listed) < total:
            trouble = "Plex listed no more"
        wanted = "" if total is None else f" of {min(total, limit)}"
        notes = [f"Only {len(entries)}{wanted} titles read: {trouble}"] if trouble else []
        if changed:
            notes.append("The Watchlist changed while it was read")
        if unreadable:
            notes.append(f"{unreadable} {'entry' if unreadable == 1 else 'entries'} without a type or title")
        complete = not notes
        if others:
            notes.append(f"Left out: {others} {'entry' if others == 1 else 'entries'} other than movies and shows")
        return Fetched(entries, notes, complete)

    async def identify(self, entry: RawEntry) -> bool:
        """The list may leave the IDs out: Plex' details of a title have them."""
        key = entry.extra.get("plex")
        if not key or entry.ids:
            return False
        ids = cache.get(_cached(key))
        if ids is None:
            try:
                rows, container = await _get(f"/library/metadata/{key}")
                if not rows and int_or_none(container.get("size")) != 0:
                    raise SourceError(UNEXPECTED)  # not kept as a title without IDs
            except Refused as exc:
                if exc.status != 404:
                    raise
                rows = []
            ids = _ids(rows[0]) if rows else {}
            cache.put(_cached(key), ids, (IDS_DAYS if ids else NO_IDS_DAYS) * 86400)
        entry.ids = ids
        return bool(ids)
