"""Plex' online service with the Watchlist of one account, at the real address discover.provider.plex.tv.

Written after Plex' API description and the clients that use it (python-plexapi, @ctrl/plex), never compared with
the real service.
"""
from __future__ import annotations

import hashlib
from collections.abc import Callable

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response


class FakeWatchlist:
    def __init__(self, token: str):
        self.token = token
        self.titles: list[dict] = []  # newest first
        self.guids: dict[str, list[str]] = {}  # key -> its IDs, e.g. tmdb://1001
        self.names_ids = False  # whether the list itself has the IDs: not known of the real one
        self.max_page = 100  # bigger pages are refused
        self.gives = 100  # titles in a page at most, whatever is asked for
        self.counts = True  # whether a page names how many titles there are in all
        self.ignores_start = False  # every page is the first one
        self.answers: dict[int | str, Response] = {}  # in place of the page from this position or the details of a key
        self.on_page: Callable[[int], object] = lambda start: None  # called before each page, to change the list
        self.requests: list[dict] = []
        self.app = self._make_app()

    def add(self, kind: str, title: str, year: int | None, *guids: str, **values) -> str:
        """At the end of the list. kind as Plex has it: movie, show, but also season or episode."""
        key = hashlib.sha1(f"{kind}-{title}-{year}-{len(self.titles)}".encode()).hexdigest()[:24]
        slug = "-".join("".join(c if c.isalnum() else " " for c in title.lower()).split())
        self.titles.append({"ratingKey": key, "key": f"/library/metadata/{key}", "guid": f"plex://{kind}/{key}",
                            "type": kind, "title": title, "year": year, "slug": slug, **values})
        self.guids[key] = list(guids)
        return key

    def _guids(self, key: str) -> dict:
        return {"Guid": [{"id": guid} for guid in self.guids[key]]} if self.guids.get(key) else {}

    def _make_app(self) -> FastAPI:
        app = FastAPI()
        fake = self

        def refuse(status: int, message: str) -> JSONResponse:
            return JSONResponse({"errors": [{"code": 1000 + status, "message": message, "status": status}]}, status)

        def denied(request: Request) -> bool:
            fake.requests.append({"path": request.url.path, **request.query_params})
            return request.headers.get("x-plex-token") != fake.token

        @app.get("/library/sections/watchlist/all")
        async def watchlist(request: Request):
            if denied(request):
                return refuse(401, "Unauthorized")
            query = request.query_params
            start, size = int(query.get("X-Plex-Container-Start", 0)), int(query.get("X-Plex-Container-Size", 20))
            if size > fake.max_page:
                return refuse(400, "Invalid value provided for x-plex-container-size")
            fake.on_page(start)
            start = 0 if fake.ignores_start else start
            if start in fake.answers:
                return fake.answers[start]
            assert query.get("sort") == "watchlistedAt:desc"
            rows = [{**row, **(fake._guids(row["ratingKey"]) if fake.names_ids and "includeGuids" in query else {})}
                    for row in fake.titles[start:start + min(size, fake.gives)]]
            container = {"identifier": "tv.plex.provider.discover", "librarySectionID": "watchlist", "offset": start,
                         "size": len(rows), **({"totalSize": len(fake.titles)} if fake.counts else {})}
            return {"MediaContainer": {**container, **({"Metadata": rows} if rows else {})}}

        @app.get("/library/metadata/{key}")
        async def details(key: str, request: Request):
            if denied(request):
                return refuse(401, "Unauthorized")
            if key in fake.answers:
                return fake.answers[key]
            row = next((row for row in fake.titles if row["ratingKey"] == key), None)
            if row is None:
                return refuse(404, "Not Found")
            return {"MediaContainer": {"identifier": "tv.plex.provider.discover", "size": 1,
                                       "Metadata": [{**row, **fake._guids(key)}]}}

        return app
