"""What was watched on your server: the lists Tautulli and Tracearr have in common, their form and names."""
from __future__ import annotations

from .. import db
from .base import Adapter, Field, SourceError

LISTS = {"popular": "Most popular", "watched": "Most watched"}  # by viewers, by plays or watch time


def form(service: str, max_days: int, *more: Field) -> list[Field]:
    return [
        Field("chart", "List", "select", options=list(LISTS.items()), default="popular"),
        Field("type", "Type", "select", options=[("movies", "Movies"), ("shows", "Shows")], default="movies"),
        Field("by", "Rank by", "select", options=[("plays", "Plays"), ("duration", "Watch time")], default="plays",
              when={"chart": ["watched"]}),
        Field("days", "Days", "number", default=30, min=1, max=max_days),
        *more,
        Field("library", "Library", "select", default="all", dynamic=f"{service}.libraries"),
        Field("limit", "Titles", "number", default=20, min=1, max=250),
    ]


class Watched(Adapter):
    """Subclasses read the ranking from their service."""

    @staticmethod
    def library(params: dict) -> dict | None:
        """The Plex library behind the choice."""
        return db.get().one("SELECT key, title, type FROM libraries WHERE key=?", (params["library"],))

    def clean(self, params: dict) -> dict:
        clean = super().clean(params)
        if clean["chart"] != "watched":
            clean["by"] = "plays"
        if clean["library"] != "all":
            library = self.library(clean)
            if library is None:
                raise SourceError("Library: select one of the libraries under Settings › Plex")
            if library["type"] != ("movie" if clean["type"] == "movies" else "show"):
                raise SourceError(f"Library: {library['title']} has no {clean['type']}")
        return clean

    def describe(self, params: dict) -> str:
        text = f"{self.label} {LISTS[params['chart']].lower()} {params['type']}"
        if params.get("server", "all") != "all":
            text += f" on {params['server']}"
        text += " – 1 day" if params["days"] == 1 else f" – {params['days']} days"
        library = self.library(params) if params["library"] != "all" else None
        return f"{text}, {library['title']}" if library else text

    def name(self, params: dict) -> str:
        return LISTS[params["chart"]]
