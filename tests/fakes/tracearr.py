"""Tracearr's public API v2 with the two endpoints Programarr uses, as in Tracearr 3.4.0."""
from __future__ import annotations

import base64
import json
import uuid
from collections import defaultdict

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse


class FakeTracearr:
    def __init__(self, key: str = "trr_pub_0123456789"):
        self.key = key
        self.version = "3.4.0"
        self.top_media = True  # False: a version before 3.1.4
        self.failure: tuple[int, dict] | None = None  # answers everything, e.g. while Tracearr starts
        self.servers: list[dict] = []
        self.plays: list[dict] = []
        self.queries: list[dict] = []
        self.add_server("Attic", "plex")
        self.app = self._make_app()

    def add_server(self, name: str, kind: str) -> str:
        server = {"server_id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"{name}-{len(self.servers)}")), "server_name": name,
                  "status": "up", "reason": None, "server_type": kind, "historical": False, "active_streams": 0,
                  "version": "1.43.0"}
        self.servers.append(server)
        return server["server_id"]

    def watched(self, kind: str, title: str, year: int | None, viewers: str, plays: int, hours: float, *,
                server: str = "Attic", day: str = "2026-12-20", **ids) -> None:
        """kind: movie or show. viewers: a letter for each person, so the same one counts once over all servers."""
        self.plays.append({
            "media_id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"{kind}-{title}")), "media_type": kind, "title": title, "year": year,
            "ids": {f"{name}_id": ids.get(name) for name in ("imdb", "tmdb", "tvdb")}, "viewers": set(viewers), "plays": plays,
            "ms": int(hours * 3_600_000), "day": day,
            "server_id": next(row["server_id"] for row in self.servers if row["server_name"] == server)})

    def _top(self, kind: str, sort: str, server_id: str | None) -> list[dict]:
        """One row per title; titles with the same number come in the order of their internal IDs."""
        grouped: dict[str, list[dict]] = defaultdict(list)
        for play in self.plays:
            if play["media_type"] == kind and server_id in (None, play["server_id"]):
                grouped[play["media_id"]].append(play)
        rows = [{
            "media_id": media_id, "media_type": kind, "title": plays[0]["title"], "year": plays[0]["year"], **plays[0]["ids"],
            "plays": sum(play["plays"] for play in plays), "watch_time_ms": sum(play["ms"] for play in plays),
            "unique_users": len(set().union(*(play["viewers"] for play in plays))),
            "last_watched_day": max(play["day"] for play in plays),
        } for media_id, plays in grouped.items()]
        column = {"plays": "plays", "watch_time": "watch_time_ms", "viewers": "unique_users"}[sort]
        return sorted(rows, key=lambda row: (row[column], row["media_id"]), reverse=True)

    def _make_app(self) -> FastAPI:
        app = FastAPI()
        fake = self

        def refuse(status: int, error: str, message: str | None = None) -> JSONResponse:
            body = {"error": error} if message is None else {"statusCode": status, "error": error, "message": message}
            return JSONResponse(body, status_code=status)

        @app.get("/{path:path}")
        async def api(path: str, request: Request):
            query = dict(request.query_params)
            if fake.failure:
                return JSONResponse(fake.failure[1], status_code=fake.failure[0])
            endpoint = path.removeprefix("api/v2/public/")
            if endpoint not in ("servers", "top-media") or endpoint == "top-media" and not fake.top_media:
                return refuse(404, "Not Found")
            if request.headers.get("authorization") != f"Bearer {fake.key}":
                return refuse(401, "Unauthorized", "Invalid API key")
            fake.queries.append({"path": endpoint, **query})
            if endpoint == "servers":
                return {"data": fake.servers, "tracearr_version": fake.version}
            size, days, sort = int(query.get("pageSize", 100)), int(query.get("days", 30)), query.get("sort", "plays")
            server_id = query.get("server_id")
            try:
                if server_id is not None:
                    uuid.UUID(server_id)
                if (query["media_type"] not in ("movie", "show") or not 1 <= size <= 1000 or not 1 <= days <= 365
                        or sort not in ("plays", "watch_time", "viewers")):
                    raise ValueError
                start = json.loads(base64.b64decode(query["cursor"])) if "cursor" in query else 0
            except (KeyError, ValueError):
                return refuse(400, "Bad Request", "Invalid query parameters")
            rows = fake._top(query["media_type"], sort, server_id)
            following = base64.b64encode(json.dumps(start + size).encode()).decode() if len(rows) > start + size else None
            return {"data": rows[start:start + size], "meta": {"nextCursor": following, "pageSize": size}}

        return app
