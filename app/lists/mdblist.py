"""MDBList lists, by address, "user/list" or number."""
from __future__ import annotations

import re
from typing import ClassVar

from ..media import mdblist
from .base import Adapter, Fetched, Field, RawEntry, SourceError, int_or_none

_URL = re.compile(r"mdblist\.com/lists/([^/?#]+)/([^/?#]+)", re.IGNORECASE)


def list_ref(value: str) -> str:
    """'user/slug' or the list number."""
    text = (value or "").strip()
    found = _URL.search(text)
    if found:
        return f"{found.group(1)}/{found.group(2)}"
    text = text.strip("/")
    if text.isdigit():
        return text
    parts = [part for part in text.split("/") if part]
    if len(parts) == 2:
        return f"{parts[0]}/{parts[1]}"
    raise SourceError("List: paste the address, e.g. https://mdblist.com/lists/name/list-name")


class Mdblist(Adapter):
    key = "mdblist"
    label = "MDBList"
    fields: ClassVar[list[Field]] = [
        Field("list", "List address", "text", default="", placeholder="https://mdblist.com/lists/name/list-name"),
        Field("limit", "Titles", "number", default=100, min=1, max=1000),
    ]

    def missing(self) -> str | None:
        return None if mdblist.configured() else "Set an MDBList API key under Settings › Lists"

    def clean(self, params: dict) -> dict:
        clean = super().clean(params)
        clean["list"] = list_ref(clean["list"])
        return clean

    def describe(self, params: dict) -> str:
        """The list's title on MDBList once it was read, else its address."""
        return mdblist.cached_list_name(params["list"]) or f"MDBList {params['list']}"

    async def fetch(self, params: dict) -> Fetched:
        try:
            # One array in the list's order; some lists answer nothing that way, then one array per kind.
            rows = await _rows(params["list"], params["limit"], unified=True)
            if not rows:
                rows = await _rows(params["list"], params["limit"], unified=False)
        except mdblist.MdblistError as exc:
            raise SourceError(str(exc)) from exc
        # The list's own order counts. MDBList's "rank" is its own popularity rank, not the place in the list.
        entries = []
        places = {"movie": 0, "show": 0}
        for row in rows:
            kind = row["_kind"]
            places[kind] += 1
            ids = {"tmdb": int_or_none(row.get("tmdb_id") or row.get("id")), "imdb": row.get("imdb_id"),
                   "tvdb": int_or_none(row.get("tvdb_id"))}
            entries.append(RawEntry(
                position=len(entries) + 1,
                title=row.get("title") or "",
                year=int_or_none(row.get("release_year") or row.get("year")),
                kind=kind,
                ids={name: value for name, value in ids.items() if value},
                extra={"rank": places[kind]},  # place among the list's movies or shows
            ))
        await mdblist.list_name(params["list"])
        return Fetched(entries)


def _kind(row: dict, default: str) -> str:
    return "show" if (row.get("mediatype") or default) == "show" else "movie"


async def _rows(ref: str, limit: int, unified: bool) -> list[dict]:
    """The list's first titles, each with "_kind", page by page. Answered as one array per kind, the
    order holds within each kind (movies first) and the limit counts for each, as MDBList does not say
    how the two interleave."""
    ordered: list[dict] = []
    split: dict[str, list[dict]] = {"movie": [], "show": []}
    received = 0
    while received < limit:
        data, more = await mdblist.list_page(ref, received, limit - received, unified)
        if data is None:
            raise SourceError("MDBList: list not found")
        before = received
        if isinstance(data, dict) and isinstance(data.get("items"), list):
            data = data["items"]
        if isinstance(data, list):
            ordered += [{**row, "_kind": _kind(row, "movie")} for row in data if isinstance(row, dict)]
        elif isinstance(data, dict):
            for name, kind in (("movies", "movie"), ("shows", "show")):
                split[kind] += [{**row, "_kind": _kind(row, kind)} for row in data.get(name) or []
                                if isinstance(row, dict)]
            if not received and not any(split.values()) and data.get("error"):
                raise SourceError(f"MDBList: {str(data['error'])[:200]}")
        received = len(ordered) + len(split["movie"]) + len(split["show"])
        if received == before or not more:
            break
    if ordered:
        return ordered[:limit]
    return split["movie"][:limit] + split["show"][:limit]
