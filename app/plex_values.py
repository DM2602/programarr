"""Actors, directors, studios and labels of the movies in a Plex library: the values to choose from, and the movies
that have one. Filters and their editor use them in this form, and so can anything that groups movies by a value.

Nothing is read movie by movie: Plex lists the values of its own filters and the movies behind each of them. Its list
of actors has mostly the leading cast of each movie, but an actor on it is found in every movie that credits them.
"""
from __future__ import annotations

import asyncio
import unicodedata
from collections import Counter
from typing import NamedTuple

from . import cache
from .plex import TYPE_MOVIE, MovieState, Plex, PlexError
from .util import KeyedLocks, fold

SHOWN = 30  # matches of a search that are listed
LIST_AGE = 120  # seconds the values are kept while someone searches them; a run always asks Plex

NOT_READ = "not read from Plex"
NOT_FOUND = "not found in Plex"
NOBODY = 999_999_999  # an ID that no actor, director or label has


class Kind(NamedTuple):
    label: str
    element: str | None  # where a movie's details have it
    unknown: str | None  # said of a movie without any; None: having none is an answer as well


KINDS = {
    "actor": Kind("Actor", "Role", "Cast unknown"),
    "director": Kind("Director", "Director", "Director unknown"),
    "studio": Kind("Studio", None, "Studio unknown"),
    "label": Kind("Label", "Label", None),
}


class Value(NamedTuple):
    id: str  # Plex' own for people and labels. Studios have none: their name in lower case
    name: str


class Holders(NamedTuple):
    """The movies that have a value, by item key, or why that is not known."""
    keys: frozenset[str] = frozenset()
    problem: str | None = None  # NOT_READ or NOT_FOUND
    error: str | None = None  # what Plex answered


def clean_name(text: object) -> str:
    return " ".join(unicodedata.normalize("NFC", str(text or "")).split())


def studio_id(name: str) -> str:
    return clean_name(name).casefold()


async def available(plex: Plex, library: str, kind: str) -> list[Value]:
    """Every value Plex offers, each once, by name. Two people of the same name are two values."""
    found: dict[str, Value] = {}
    for row in await plex.filter_values(library, kind):
        name = clean_name(row.get("title"))
        key = studio_id(name) if kind == "studio" else str(row.get("key") or "")
        if key and name:
            found.setdefault(key, Value(key, name))
    return sorted(found.values(), key=lambda value: (fold(value.name), value.id))


class Reader:
    """The movies behind values in one library, for one run: each value is asked for once."""

    def __init__(self, library: str, movies: dict[str, MovieState]):
        self.library = library
        self.movies = movies  # as Plex lists them (Plex.movie_states)
        self.plex = Plex.from_settings()
        self._found: dict[tuple[str, Value], Holders] = {}
        self._labels: dict[str, str] | None = None  # name -> id
        self._applied: dict[str, bool] = {}  # kind -> whether Plex applies its filter
        self._down: PlexError | None = None

    async def holders(self, kind: str, value: Value) -> Holders:
        if (kind, value) not in self._found:
            try:
                self._found[kind, value] = await self._read(kind, value)
            except PlexError as exc:
                if exc.status is None:  # no usable answer at all: the next request would only wait as long
                    self._down = exc
                self._found[kind, value] = Holders(problem=NOT_READ, error=str(exc))
        return self._found[kind, value]

    async def _read(self, kind: str, value: Value) -> Holders:
        if kind == "studio":  # in the listing already
            return Holders(frozenset(key for key, movie in self.movies.items()
                                     if value.id in map(studio_id, movie.studios)))
        if self._down:
            raise self._down
        key = value.id
        if kind == "label":  # a label is its name: off every movie and back again, it has another id
            if self._labels is None:
                self._labels = {label.name.casefold(): label.id for label in await available(self.plex, self.library, kind)}
            name = clean_name(value.name).casefold()  # spelled as the list of labels is
            if self._labels and name not in self._labels:
                return Holders()  # no movie has it any more
            key = self._labels.get(name, "")  # none at all: this account may just not see them
        rows = await self.plex.filtered(self.library, TYPE_MOVIE, {kind: key}) if key else []
        # In a library built anew an id can be someone else's, and Plex ignores filters it does not know.
        if not rows or not _shows(await self.plex.metadata(rows[0]["key"]) or {}, kind, value):
            return Holders(problem=NOT_FOUND)
        # A filter that Plex does not apply lists every movie, and the first of them may well have the value.
        if 2 * len(rows) > len(self.movies) and not await self._applies(kind):
            return Holders(problem=NOT_READ, error=f"Plex ignores the {kind} filter")
        return Holders(frozenset(row["key"] for row in rows))

    async def _applies(self, kind: str) -> bool:
        """Whether Plex lists nothing for a value that nobody has."""
        if kind not in self._applied:
            self._applied[kind] = not await self.plex.count(self.library, TYPE_MOVIE, {kind: NOBODY})
        return self._applied[kind]


def _shows(details: dict, kind: str, value: Value) -> bool:
    """Whether a movie's details name the value. A person only with their ID: two can have the same name."""
    return any(isinstance(tag, dict) and fold(tag.get("tag")) == fold(value.name)
               and (kind == "label" or str(tag.get("id")) == value.id)
               for tag in details.get(KINDS[kind].element) or [])


# -- searching them in the editor --------------------------------------------------------------------

_loading = KeyedLocks()
_LETTERS = str.maketrans({"ø": "o", "ł": "l", "đ": "d", "ð": "d", "þ": "th", "æ": "ae", "œ": "oe", "ı": "i"})


def _words(text: str) -> str:
    """Lower case, without accents and punctuation."""
    plain = fold(text).translate(_LETTERS)
    return " ".join("".join(char if char.isalnum() else " " for char in plain).split())


async def _recent(plex: Plex, library: str, kind: str) -> list[tuple[Value, str]]:
    """The values, each with the words it is found by."""
    key = f"plex:values:{plex.url}:{library}:{kind}"
    async with _loading.hold(key):
        rows = cache.get(key)
        if rows is None:
            rows = [(*value, _words(value.name)) for value in await available(plex, library, kind)]
            cache.put(key, rows, LIST_AGE)
    return [(Value(ident, name), words) for ident, name, words in rows]


def _match(rows: list[tuple[Value, str]], text: str) -> list[Value]:
    """The values with every word of the text somewhere in their name. First those that start with it, then those
    with a word that does."""
    wanted = _words(text).split()
    if not wanted:
        return [value for value, _ in rows]
    ranked = []
    for value, words in rows:
        name = words.replace(" ", "")
        if all(word in name for word in wanted):
            starts = 0 if name.startswith("".join(wanted)) else 1 if f" {wanted[0]}" in f" {words}" else 2
            ranked.append((starts, value))
    return [value for _, value in sorted(ranked, key=lambda row: row[0])]


async def _movies_of(plex: Plex, library: str, kind: str, value: Value) -> str:
    """A few of their movies, to tell people of the same name apart."""
    key = f"plex:values:{plex.url}:{library}:{kind}:{value.id}"
    note = cache.get(key)
    if note is None:
        try:
            total, titles = await plex.examples(library, TYPE_MOVIE, {kind: value.id}, 2)
        except PlexError:
            return ""
        note = ", ".join([*titles, *([f"{total - len(titles)} more"] if total > len(titles) else [])])
        cache.put(key, note, LIST_AGE)
    return note


async def _notes(plex: Plex, library: str, kind: str, rows: list[tuple[Value, str]], shown: list[Value]) -> dict[str, str]:
    """What tells the shown values apart from others that read the same, by id."""
    if kind == "studio":  # no two are the same
        return {}
    names = Counter(words for _, words in rows)
    listed = {value.id for value in shown}
    alike = {words for value, words in rows if value.id in listed and names[words] > 1}
    namesakes = [(value, words) for value, words in rows if words in alike]
    slots = asyncio.Semaphore(6)

    async def ask(value: Value) -> str:
        async with slots:
            return await _movies_of(plex, library, kind, value)

    movies = await asyncio.gather(*(ask(value) for value, _ in namesakes))
    said = Counter((words, text) for (_, words), text in zip(namesakes, movies, strict=True))
    return {value.id: text if text and said[words, text] == 1 else ", ".join(filter(None, [text, f"ID {value.id}"]))
            for (value, words), text in zip(namesakes, movies, strict=True)}


async def search(library: str, kind: str, text: str) -> dict:
    """The values that fit the text, for the editor. Raises PlexError."""
    plex = Plex.from_settings()
    rows = await _recent(plex, library, kind)
    found = _match(rows, text)
    notes = await _notes(plex, library, kind, rows, found[:SHOWN])
    return {"total": len(found),
            "values": [{"id": value.id, "name": value.name, "note": notes.get(value.id)} for value in found[:SHOWN]]}
