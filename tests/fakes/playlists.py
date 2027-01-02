"""Static video playlists with a separate playlistItemID per entry."""
from __future__ import annotations

from fastapi import FastAPI, Request, Response


class Playlists:
    def __init__(self, plex):
        self.plex = plex
        self.rows: dict[str, dict] = {}
        self.entries: dict[str, list[dict]] = {}
        self.calls: list[str] = []
        self.drop: set[str] = set()
        self.next_entry = 80000

    def create(self, name: str, keys: list[str]) -> str:
        pid = self.plex._key()
        self.rows[pid] = {"ratingKey": pid, "title": name, "playlistType": "video", "smart": False}
        self.entries[pid] = []
        self.add(pid, keys)
        return pid

    def add(self, pid: str, keys: list[str]) -> None:
        for key in keys:
            self.next_entry += 1
            entry = {"ratingKey": key, "playlistItemID": self.next_entry}
            if key in self.plex.episodes:
                episode = self.plex.episodes[key]
                entry.update(type="episode", title=f"Episode {episode['index']}", grandparentRatingKey=episode["show"],
                             grandparentTitle=self.plex.items[episode["show"]]["title"])
            else:
                movie = self.plex.items[key]
                assert movie["type"] == "movie"
                entry.update(type="movie", title=movie["title"])
            self.entries[pid].append(entry)

    def keys(self, pid: str) -> list[str]:
        return [entry["ratingKey"] for entry in self.entries[pid]]

    def routes(self, app: FastAPI):
        def page(request, items):
            start = int(request.query_params.get("X-Plex-Container-Start", 0))
            size = int(request.query_params.get("X-Plex-Container-Size", 200))
            rows = items[start:start + size]
            return {"MediaContainer": {"Metadata": rows, "size": len(rows), "totalSize": len(items)}}

        def keys(uri):
            prefix = "server://abc123/com.plexapp.plugins.library/library/metadata/"
            assert uri.startswith(prefix)
            return uri[len(prefix):].split(",")

        def done(op):
            self.calls.append(op)
            if op in self.drop:
                self.drop.remove(op)
                return Response(status_code=504)
            return Response(status_code=200)

        @app.get("/myplex/account")
        async def owner(request: Request):
            if request.state.viewer:
                return Response(status_code=403)
            return {"MyPlex": {"username": self.plex.account, "signInState": "ok"}}

        @app.get("/playlists")
        async def lists(request: Request):
            return page(request, [dict(row, leafCount=len(self.entries[pid])) for pid, row in self.rows.items()])

        @app.get("/playlists/{pid}/items")
        async def read(pid: str, request: Request):
            return page(request, self.entries[pid])

        @app.post("/playlists")
        async def create(title: str, uri: str, smart: int, type: str):
            assert type == "video" and smart == 0
            self.create(title, keys(uri))
            return done("create")

        @app.put("/playlists/{pid}")
        async def rename(pid: str, title: str):
            self.rows[pid]["title"] = title
            return done("rename")

        @app.put("/playlists/{pid}/items")
        async def add(pid: str, uri: str):
            self.add(pid, keys(uri))
            return done("add")

        def at(pid: str, entry: int) -> int:
            return next(i for i, row in enumerate(self.entries[pid]) if row["playlistItemID"] == entry)

        @app.delete("/playlists/{pid}/items/{entry}")
        async def remove(pid: str, entry: int):
            self.entries[pid].pop(at(pid, entry))
            return done("remove")

        @app.put("/playlists/{pid}/items/{entry}/move")
        async def move(pid: str, entry: int, after: int | None = None):
            row = self.entries[pid].pop(at(pid, entry))
            self.entries[pid].insert(at(pid, after) + 1 if after else 0, row)
            return done("move")
