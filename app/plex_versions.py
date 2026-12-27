"""The versions of movies in Plex: resolution, and the languages of their audio and subtitles.

A library's listing (Plex.movie_states) has the versions without their streams. Reader adds those, many movies per
request, and keeps them until the listing shows other files. For most of a day at the longest, since a listing need not
show that a subtitle file was put next to a movie.
"""
from __future__ import annotations

from collections.abc import Collection

from . import cache, db, jobs
from .plex import MovieState, Plex, PlexError, Tracks, Version

BATCH = 50  # movies per request
MAX_AGE = 20 * 3600  # less than a day, so a nightly run reads them again

NO_STREAMS = "Plex names no audio or subtitles"
UNKNOWN = Tracks((), True)

Versions = tuple[Version, ...]


class Reader:
    """The versions of a library's movies with their languages, for one run: each movie is asked for once."""

    def __init__(self, movies: dict[str, MovieState]):
        self.movies = movies  # as Plex lists them
        self.plex = Plex.from_settings()
        self.error: str | None = None  # why movies are missing in the last answer
        self._read: dict[str, Versions] = {}
        self._failed: dict[str, str | None] = {}  # movies that are not asked for again, with the reason if known

    async def read(self, keys: Collection[str], doing: str = "Reading files") -> dict[str, Versions]:
        """The versions by item key. Movies that Plex did not answer for are missing, and `error` says why."""
        self._load([key for key in keys if key not in self._read])
        todo = [key for key in keys if key not in self._read and key not in self._failed]
        for start in range(0, len(todo), BATCH):
            jobs.progress(message=f"{doing}: {start} of {len(todo)}")
            batch = todo[start:start + BATCH]
            try:
                found = await self._ask(batch)
            except PlexError as exc:
                if exc.status is None:  # no usable answer at all: the next request would only wait as long
                    self._failed.update(dict.fromkeys(todo[start:], str(exc)))
                    break
                self._failed.update(dict.fromkeys(batch, str(exc)))
                continue
            # Plex does not know the streams of a file it has not analyzed. An answer that names none for any movie
            # may as well leave them all out: those movies are not read.
            why = None
            if not _names_streams(found):
                why = NO_STREAMS if any(found.values()) else None
                found = {key: versions for key, versions in found.items() if not versions}
            self._keep({key: found[key] for key in batch if key in found})
            self._failed.update({key: why for key in batch if key not in self._read})
        self.error = next(filter(None, map(self._failed.get, keys)), None)
        return {key: self._read[key] for key in keys if key in self._read}

    async def _ask(self, batch: list[str]) -> dict[str, Versions]:
        """Plex' answer for these movies. Where it names no streams, it is asked again together with a movie that is
        known to have some: whether they come along now tells what the silence means."""
        found = await self.plex.movie_versions(batch)
        if not _names_streams(found) and (witness := self._witness()):
            found = await self.plex.movie_versions([witness, *batch])
        return found

    def _witness(self) -> str | None:
        """A movie that Plex has named streams of."""
        return next((key for key, versions in self._read.items()
                     if any((version.audio, version.subtitles) != (UNKNOWN, UNKNOWN) for version in versions)), None)

    def _load(self, keys: list[str]) -> None:
        """What earlier runs read, as long as the files are the same."""
        for key, entry in cache.get_many([_name(key) for key in keys]).items():
            key = key.rpartition(":")[2]
            if entry["stamp"] == self.movies[key].stamp:
                self._read[key] = tuple(
                    Version(resolution, *(Tracks(tuple(languages), unknown) for languages, unknown in tracks))
                    for resolution, *tracks in entry["versions"])

    def _keep(self, found: dict[str, Versions]) -> None:
        with db.get().transaction():
            for key, versions in found.items():
                self._read[key] = tuple(
                    version if version.audio is not None else Version(version.resolution, UNKNOWN, UNKNOWN)
                    for version in versions)
                cache.put(_name(key), {"stamp": self.movies[key].stamp, "versions": self._read[key]}, MAX_AGE)


def _names_streams(found: dict[str, Versions]) -> bool:
    return any(version.audio is not None for versions in found.values() for version in versions)


def _name(key: str) -> str:
    return f"plex:versions:{key}"
