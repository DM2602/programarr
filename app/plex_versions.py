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
        self.error: str | None = None  # why movies are missing in an answer
        self._read: dict[str, Versions] = {}
        self._failed: set[str] = set()

    async def read(self, keys: Collection[str], doing: str = "Reading files") -> dict[str, Versions]:
        """The versions by item key. Movies that Plex did not answer for are missing."""
        self._load([key for key in keys if key not in self._read])
        todo = [key for key in keys if key not in self._read and key not in self._failed]
        silent: dict[str, Versions] = {}  # movies without a single stream
        for start in range(0, len(todo), BATCH):
            jobs.progress(message=f"{doing}: {start} of {len(todo)}")
            batch = todo[start:start + BATCH]
            try:
                found = await self.plex.movie_versions(batch)
            except PlexError as exc:
                self.error = str(exc)
                if exc.status is None:  # no usable answer at all: the next request would only wait as long
                    break
                continue
            silent.update({key: versions for key, versions in found.items()
                           if versions and all(version.audio is None for version in versions)})
            self._keep({key: found[key] for key in batch if key in found and key not in silent})
        # Plex does not know the streams of a file it has not analyzed. If it names none for any movie, it leaves them
        # out: not every language is unknown then.
        if any((version.audio, version.subtitles) != (UNKNOWN, UNKNOWN)
               for versions in self._read.values() for version in versions):
            self._keep(silent)
        elif silent:
            self.error = self.error or NO_STREAMS
        self._failed.update(key for key in todo if key not in self._read)
        return {key: self._read[key] for key in keys if key in self._read}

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


def _name(key: str) -> str:
    return f"plex:versions:{key}"
