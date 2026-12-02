"""Kometa's IMDb-Awards data: per IMDb event a YAML file with the ceremonies, awards and categories."""
from __future__ import annotations

import yaml
from fastapi import FastAPI
from fastapi.responses import PlainTextResponse, Response


class FakeAwards:
    def __init__(self) -> None:
        self.events: dict[str, dict] = {}  # event id -> ceremony -> award -> category -> nominee/winner
        self.requests: list[str] = []
        self.app = self._make_app()

    def ceremony(self, event_id: str, year: str, award: str, categories: dict[str, tuple[list[str], list[str]]]) -> None:
        """categories: name -> (nominees, winners)."""
        ceremonies = self.events.setdefault(event_id, {})
        ceremonies.setdefault(year, {})[award] = {
            name: {"nominee": nominees, "winner": winners} for name, (nominees, winners) in categories.items()}

    def _make_app(self) -> FastAPI:
        app = FastAPI()
        fake = self

        @app.get("/events/{name}")
        async def event(name: str):
            fake.requests.append(name)
            event_id = name.removesuffix(".yml")
            if event_id not in fake.events:
                return Response(status_code=404)
            # Newest first, with an empty coming ceremony on top, as in the real files.
            data = {str(int(max(fake.events[event_id])[:4]) + 1): {}}
            for year in sorted(fake.events[event_id], reverse=True):
                data[year] = fake.events[event_id][year]
            return PlainTextResponse(yaml.safe_dump(data, sort_keys=False))

        return app
