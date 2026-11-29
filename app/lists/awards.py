"""Awards: winners and nominees of the Oscars, Golden Globes and Emmys.

The titles come from IMDb's award pages as Kometa collects them every day into IMDb IDs
(github.com/Kometa-Team/IMDb-Awards, MIT): per ceremony, award and category the nominees and the winners.
The categories for best picture, best director and best series are the ones Kometa's award collections use.
"""
from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime
from typing import ClassVar

import httpx
import yaml

from .. import cache, http, settings
from .base import Adapter, Fetched, Field, RawEntry, SourceError

TTL = 86400  # the data is collected once a day

# key: (name, IMDb event, the name Kometa gives a ceremony's collection, e.g. «Oscars Winners 2026»)
EVENTS = {
    "oscars": ("Oscars", "ev0000003", "Oscars Winners {year}"),
    "golden": ("Golden Globes", "ev0000292", "Golden Globe {year}"),
    "emmys": ("Emmys", "ev0000223", "Emmys {year}"),
}

# The categories behind Kometa's «Best Picture Winners», «Best Director Winners» and «Best in Category Winners».
PRESETS: dict[str, tuple[str, str, dict[str, list[str]]]] = {
    "picture": ("Best picture", "Best Picture", {
        "oscars": ["best motion picture of the year", "best picture", "best picture, production",
                   "best picture, unique and artistic production"],
        "golden": ["best animated feature film", "best animated film", "best foreign film", "best foreign language film",
                   "best foreign-language foreign film", "best motion picture - animated", "best motion picture - comedy",
                   "best motion picture - comedy or musical", "best motion picture - drama",
                   "best motion picture - foreign language", "best motion picture - musical",
                   "best motion picture - musical or comedy", "best motion picture - non-english language",
                   "best motion picture, musical or comedy", "best picture"],
    }),
    "director": ("Best director", "Best Director", {
        "oscars": ["best achievement in directing", "best director", "best director, comedy picture",
                   "best director, dramatic picture"],
        "golden": ["best director", "best director - motion picture"],
    }),
    "series": ("Best series", "Best in Category", {
        "emmys": ["best comedy series", "best comedy show", "best dramatic anthology series", "best dramatic program",
                  "best dramatic series", "best dramatic series - less than one hour",
                  "best dramatic series - one hour or longer", "best series - half hour or less",
                  "best series - one hour or more", "outstanding animated program",
                  "outstanding animated program (for programming less than one hour)",
                  "outstanding animated program (for programming more than one hour)",
                  "outstanding animated program (for programming one hour or less)",
                  "outstanding animated program (for programming one hour or more)", "outstanding animated programming",
                  "outstanding comedy series", "outstanding drama series", "outstanding drama series - continuing",
                  "outstanding drama/comedy - limited episodes", "outstanding dramatic program",
                  "outstanding dramatic series", "outstanding miniseries", "outstanding series - comedy",
                  "outstanding series - drama"],
    }),
}

_parsed: dict[str, tuple[float, dict]] = {}  # event -> (when read, data), so a run does not parse twice


def _base() -> str:
    return str(settings.get("awards_url") or "").rstrip("/")


def _parse(text: str) -> dict:
    loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
    data = yaml.load(text, Loader=loader)  # a safe loader: plain data only
    if not isinstance(data, dict):
        raise SourceError("IMDb awards: unexpected data")
    return {str(year): ceremony or {} for year, ceremony in data.items()}


async def event_data(event_id: str) -> dict:
    """Ceremony (e.g. «2026», «1930-2») -> award -> category -> {nominee: [IMDb ids], winner: [...]}."""
    now = time.time()
    held = _parsed.get(event_id)
    if held and now - held[0] < TTL:
        return held[1]
    data = cache.get(f"awards:{event_id}")
    if data is None:
        url = f"{_base()}/events/{event_id}.yml"
        try:
            async with http.client(timeout=60.0) as client:
                response = await client.get(url)
        except httpx.HTTPError as exc:
            raise SourceError("IMDb awards is not responding") from exc
        if response.status_code >= 400:
            raise SourceError(f"IMDb awards returned {response.status_code}")
        data = await asyncio.to_thread(_parse, response.text)
        cache.put(f"awards:{event_id}", data, TTL)
    _parsed[event_id] = (now, data)
    return data


def ceremonies(data: dict) -> list[str]:
    """The ceremonies with results, newest first (a coming one is listed empty)."""
    held = [year for year, ceremony in data.items() if ceremony]
    return sorted(held, key=lambda year: (year[:4], year), reverse=True)


class Awards(Adapter):
    key = "awards"
    label = "Awards"
    fields: ClassVar[list[Field]] = [
        Field("event", "Award", "select", options=[(key, value[0]) for key, value in EVENTS.items()], default="oscars"),
        Field("editions", "Ceremonies", "select", default="latest",
              options=[("latest", "Latest"), ("before", "Before the latest"), ("year", "Year"), ("all", "All")]),
        Field("back", "Ceremonies back", "number", default=1, min=1, max=60, when={"editions": ["before"]},
              hint="1 = the one before the latest"),
        Field("year", "Year", "number", default=datetime.now(UTC).year, min=1929, max=2100, when={"editions": ["year"]}),
        Field("categories", "Categories", "select", default="all",
              options=[("all", "All"), *((key, value[0]) for key, value in PRESETS.items()), ("words", "Containing")]),
        Field("words", "Words", "tokens", default=[], when={"categories": ["words"]}, placeholder="screenplay",
              hint="Categories whose name contains one of them"),
        Field("result", "Titles", "select", default="winners", options=[("winners", "Winners"), ("nominees", "Nominees")]),
    ]

    def clean(self, params: dict) -> dict:
        clean = super().clean(params)
        preset = PRESETS.get(clean["categories"])
        if preset and clean["event"] not in preset[2]:
            events = ", ".join(EVENTS[event][0] for event in preset[2])
            raise SourceError(f"{preset[0]}: only for {events}")
        if clean["categories"] != "words":
            clean["words"] = []
        if clean["editions"] != "before":
            clean["back"] = None
        if clean["editions"] != "year":
            clean["year"] = None
        return clean

    def _which(self, params: dict) -> str:
        editions = params["editions"]
        if editions == "latest":
            return "latest ceremony"
        if editions == "before":
            back = int(params.get("back") or 1)
            return "ceremony before the latest" if back == 1 else f"{back} ceremonies before the latest"
        if editions == "year":
            return str(params.get("year"))
        return "all ceremonies"

    def _what(self, params: dict) -> str:
        result = "winners" if params["result"] == "winners" else "nominees"
        preset = PRESETS.get(params["categories"])
        if preset:
            return f"{preset[0].lower()} {result}"
        if params["categories"] == "words":
            return f"{result} ({', '.join(params.get('words') or [])})"
        return result

    def describe(self, params: dict) -> str:
        return f"{EVENTS[params['event']][0]}, {self._which(params)}: {self._what(params)}"

    def name(self, params: dict) -> str:
        """As Kometa names the collections: «Oscars Best Picture Winners», «Oscars Winners 2026»."""
        event, _, ceremony_name = EVENTS[params["event"]]
        winners = params["result"] == "winners"
        preset = PRESETS.get(params["categories"])
        if params["editions"] == "all":
            if preset:
                return f"{event} {preset[1]} {'Winners' if winners else 'Nominees'}"
            return f"{event} {'Winners' if winners else 'Nominees'}"
        ceremony = self._known_ceremony(params)
        if not ceremony:
            return self.describe(params)
        if params["categories"] == "all" and winners:
            return ceremony_name.format(year=ceremony)
        label = f"{preset[1]} " if preset else ""
        return f"{event} {ceremony} {label}{'Winners' if winners else 'Nominees'}"

    def values(self, params: dict) -> dict[str, str]:
        ceremony = self._known_ceremony(params)
        return {"year": ceremony} if ceremony else {}

    def _categories(self, params: dict):
        preset = PRESETS.get(params["categories"])
        if preset:
            wanted = set(preset[2][params["event"]])
            return lambda name: name in wanted
        if params["categories"] == "words":
            words = [word.lower() for word in params.get("words") or []]
            return lambda name: any(word in name for word in words)
        return lambda name: True

    @staticmethod
    def _chosen(params: dict, held: list[str]) -> list[str]:
        editions = params["editions"]
        if editions == "latest":
            return held[:1]
        if editions == "before":
            back = int(params.get("back") or 1)
            return held[back:back + 1]
        if editions == "year":
            return [year for year in held if year[:4] == str(params.get("year"))]
        return held

    def _known_ceremony(self, params: dict) -> str:
        """The year of the one ceremony a source reads, from the data read last (none read yet: empty)."""
        if params["editions"] == "all":
            return ""
        if params["editions"] == "year":
            return str(params.get("year") or "")
        event_id = EVENTS[params["event"]][1]
        held = _parsed.get(event_id)
        data = held[1] if held else cache.get(f"awards:{event_id}")
        chosen = self._chosen(params, ceremonies(data)) if data else []
        return chosen[0][:4] if len(chosen) == 1 else ""

    async def fetch(self, params: dict) -> Fetched:
        event, event_id, _ = EVENTS[params["event"]]
        data = await event_data(event_id)
        held = ceremonies(data)
        if not held:
            raise SourceError(f"IMDb awards has no {event} results")
        chosen = self._chosen(params, held)
        if not chosen:
            if params["editions"] == "year":
                raise SourceError(f"{event}: no ceremony in {params.get('year')}")
            raise SourceError(f"{event}: only {len(held)} ceremonies")
        wanted = self._categories(params)
        side = "winner" if params["result"] == "winners" else "nominee"
        entries: list[RawEntry] = []
        seen: set[str] = set()
        for ceremony in chosen:
            for award, categories in (data.get(ceremony) or {}).items():
                for category, people in (categories or {}).items():
                    name = str(category or award).lower()
                    if not wanted(name):
                        continue
                    for imdb_id in (people or {}).get(side) or []:
                        imdb_id = str(imdb_id)
                        if not imdb_id.startswith("tt") or imdb_id in seen:
                            continue
                        seen.add(imdb_id)
                        entries.append(RawEntry(
                            position=len(entries) + 1, title=imdb_id, ids={"imdb": imdb_id},
                            url=f"https://www.imdb.com/title/{imdb_id}/",
                            extra={"award": f"{event} {ceremony[:4]}: {name}"}))
        notes = [] if entries else [f"No {side}s in these categories"]
        return Fetched(entries, notes)
