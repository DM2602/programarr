"""Resolve ranked flow titles to playable Plex keys, without writing to Plex or requesting acquisitions."""
from __future__ import annotations

import logging
import traceback
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

from .. import db
from ..media import normalize, store
from ..plex import Plex, PlexError, parse_guids
from .nodes import Title, by_rank

log = logging.getLogger("programarr.flows")
_DETAILS = 50
_PAGE = 200
_MAX_EPISODES = 50_000


@dataclass
class Resolution:
    items: list[dict] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    reasons: dict[int, str] = field(default_factory=dict)
    incomplete: bool = False

    def skip(self, title: Title, reason: str) -> None:
        self.reasons[title.media_id] = reason
        self.skipped.append(f"{title.media['title']}: {reason}")


def _copies(titles: dict[int, Title], libraries: list[str]) -> dict[int, list[tuple[str, str]]]:
    """Library order is explicit. Within a library prefer copies selected by upstream filters."""
    ready = db.get().query_in(
        "SELECT key FROM libraries WHERE enabled=1 AND baseline_at IS NOT NULL AND key IN ({marks})", libraries)
    if not libraries or len(ready) != len(libraries):
        raise PlexError("A selected playlist library is unavailable or has not been synced")
    cached = db.get().query_in(
        "SELECT id, kind, tmdb_id, tvdb_id, imdb_id FROM media_cache WHERE id IN ({marks})", titles)
    if len(cached) != len(titles):
        raise PlexError("A playlist title disappeared from the media cache")
    for row in cached:
        media = titles[row["id"]].media
        fields = [field for field in ("tmdb_id", "tvdb_id", "imdb_id") if media.get(field)]
        if not fields or row["kind"] != media["kind"] or any(row[field] != media[field] for field in fields):
            raise PlexError("Missing or changed playlist title identifiers")
    copies: dict[int, list[tuple[str, str]]] = {}
    for library in libraries:
        for mid, keys in store.copies_in_plex(list(titles), library).items():
            keys.sort(key=lambda key: key not in titles[mid].picked)
            copies.setdefault(mid, []).extend((library, key) for key in keys)
    for mid, title in titles.items():
        if any(c.library in libraries and c not in copies.get(mid, ()) for c in title.copies):
            raise PlexError("Plex library matches changed during the run")
    return copies


def _available(meta: dict) -> bool | None:
    """A version needs all its parts. A listing without file evidence needs a details lookup."""
    if meta.get("deletedAt"):
        return False
    versions = meta.get("Media")
    if not versions:
        return None
    unknown = False
    for version in versions:
        parts = version.get("Part") or []
        if version.get("deletedAt") or any(
            part.get("deletedAt") or part.get("exists") in (0, "0", "false")
            or part.get("accessible") in (0, "0", "false") for part in parts
        ):
            continue
        if parts and all(part.get("key") or part.get("file") or part.get("id") for part in parts):
            return True
        unknown = True
    return None if unknown else False


async def _details(plex: Plex, keys: list[str]) -> AsyncIterator[dict]:
    for start in range(0, len(keys), _DETAILS):
        batch = keys[start:start + _DETAILS]
        if not all(key.isascii() and key.isdecimal() for key in batch):
            raise PlexError("Invalid Plex key for a playlist title")
        data = await plex._get(f"/library/metadata/{','.join(batch)}",
                               {"includeGuids": 1, "skipRefresh": 1, "checkFiles": 1}, shown="playlist titles")
        rows = data.get("Metadata")
        if not isinstance(rows, list) or len(rows) != len(batch) or not all(isinstance(row, dict) for row in rows):
            raise PlexError("Incomplete Plex response for playlist titles")
        if {str(row.get("ratingKey")) for row in rows} != set(batch):
            raise PlexError("Plex did not return the requested playlist titles")
        for row in rows:
            yield row


async def _verify(plex: Plex, titles: dict[int, Title], copies: dict[int, list[tuple[str, str]]]) -> dict[str, int]:
    """Confirm cached matches in batches. A Plex key may have disappeared or been reassigned since sync."""
    wanted = {key: (library, titles[mid].media) for mid, keys in copies.items() for library, key in keys}
    available: dict[str, int] = {}
    async for row in _details(plex, list(wanted)):
        key = str(row["ratingKey"])
        library, media = wanted[key]
        ids = parse_guids(row)
        matches = [str(media[f"{name}_id"]) == value for name, value in ids.items()
                   if value and media.get(f"{name}_id")]
        if (not any(matches) or row.get("type") != media["kind"]
                or str(row.get("librarySectionID", library)) != library):
            raise PlexError(f"{media['title']}: Plex playlist title identity changed since sync")
        if media["kind"] == "show":
            available[key] = int(row.get("leafCount") or 0)
        else:
            playable = _available(row)
            if playable is None:
                raise PlexError("Plex did not return movie file details")
            if playable:
                available[key] = 0
    return available


def _position(episode: dict, library: str, show: str) -> tuple[int, int] | None:
    key = str(episode["ratingKey"])
    season, number = str(episode.get("parentIndex")), str(episode.get("index"))
    if (episode.get("type") != "episode" or key == show
            or str(episode.get("grandparentRatingKey", show)) != show
            or str(episode.get("librarySectionID", library)) != library
            or not key.isascii() or not key.isdecimal()):
        raise PlexError("Unexpected Plex episode identity")
    if episode.get("parentIndex") in (None, "") or episode.get("index") in (None, ""):
        return None
    if not all(v.isascii() and v.isdecimal() for v in (season, number)):
        raise PlexError("Invalid Plex episode number")
    return int(season), int(number)


async def _episodes(plex: Plex, copies: list[tuple[str, str]], available: dict[str, int],
                    title: Title, config: dict, result: Resolution) -> tuple[list[dict], int]:
    """Use the first playable copy of each numbered episode. Fill gaps from lower priority libraries."""
    chosen: dict[tuple[int, int], dict] = {}
    guids: set[str] = set()
    unnumbered = 0
    unavailable = 0
    for library, show in copies:
        count = 0
        async for page in plex._pages(f"/library/metadata/{show}/allLeaves", {}, _PAGE, strict=True):
            count += len(page)
            if count > _MAX_EPISODES:
                raise PlexError("Plex episode listing exceeded its limit")
            positions = {}
            playable = {}
            for episode in page:
                key = str(episode["ratingKey"])
                if key in available:
                    raise PlexError("Plex returned a whole title as a playlist episode")
                position = _position(episode, library, show)
                if position is None:
                    unnumbered += 1
                    continue
                if config.get("show_mode", "pilot") == "pilot" and position != (1, 1):
                    continue
                if position[0] == 0 and not config.get("include_specials"):
                    continue
                if _available(episode) is False:
                    unavailable += 1
                    continue
                positions[key] = position, episode.get("guid")
            # allLeaves does not guarantee a file check. Verify candidate episodes in bounded detail requests.
            async for detail in _details(plex, list(positions)):
                key = str(detail["ratingKey"])
                position, guid = positions[key]
                if (_position(detail, library, show) != position
                        or (guid and detail.get("guid") and guid != detail["guid"])):
                    raise PlexError("Plex episode changed during the playlist run")
                positions[key] = position, guid or detail.get("guid")
                playable[key] = _available(detail)
                if playable[key] is None:
                    raise PlexError("Plex did not return episode file details")
            for key, (position, guid) in positions.items():
                if not playable[key]:
                    unavailable += 1
                    continue
                if position in chosen or guid in guids:
                    continue
                if guid:
                    guids.add(guid)
                label = f"{title.media['title']} S{position[0]:02d}E{position[1]:02d}"
                chosen[position] = {"key": key, "kind": "episode", "title": label, "media_id": title.media_id}
        if count < available[show]:
            raise PlexError("Plex returned fewer episodes than listed")
    if unnumbered:
        noun = "episode" if unnumbered == 1 else "episodes"
        result.skipped.append(f"{title.media['title']}: {unnumbered} {noun} without a number")
    return [chosen[position] for position in sorted(chosen)], unavailable


async def resolve(plex: Plex, titles: list[Title], config: dict) -> Resolution:
    """Keep source rank. Expand each show in place before applying the playlist limit."""
    result = Resolution()
    ranked: dict[int, Title] = {}
    for title in by_rank(titles):
        ranked.setdefault(title.media_id, title)
    for mid in normalize.excluded_ids(ranked):
        result.skip(ranked.pop(mid), "Excluded")
    limit = int(config.get("max_items") or 0)
    seen: set[str] = set()
    inaccessible_titles = 0
    try:
        copies = _copies(ranked, config["library_keys"])
        # A shared external ID can match multiple titles. Give each Plex key to its best-ranked match.
        claimed: set[str] = set()
        for mid in ranked:
            if mid in copies:
                copies[mid] = [(lib, key) for lib, key in copies[mid] if key not in claimed]
                claimed.update(key for _, key in copies[mid])
        available = await _verify(plex, ranked, copies)
        for mid, title in ranked.items():
            if limit and len(result.items) >= limit:
                result.skip(title, f"Over the limit of {limit}")
                continue
            if mid not in copies:
                result.skip(title, "Not in the selected libraries")
                continue
            if not copies[mid]:
                result.skip(title, "Same Plex item as a higher-ranked title")
                continue
            name = title.media["title"]
            if title.media["kind"] == "show":
                try:
                    entries, unavailable = await _episodes(plex, copies[mid], available, title, config, result)
                except PlexError as exc:
                    raise PlexError(f"{name}: {exc}") from exc
                if not entries:
                    if unavailable:
                        inaccessible_titles += 1
                        result.skip(title, "No available episode files")
                    else:
                        pilot = config.get("show_mode", "pilot") == "pilot"
                        result.skip(title, "Pilot S01E01 missing" if pilot else "No available episodes")
                    continue
            else:
                key = next((key for _, key in copies[mid] if key in available), None)
                if key is None:
                    inaccessible_titles += 1
                    result.skip(title, "No available movie file")
                    continue
                entries = [{"key": key, "kind": "movie", "title": name, "media_id": mid}]
            for index, entry in enumerate(entries):
                if entry["key"] not in seen:
                    seen.add(entry["key"])
                    result.items.append(entry)
                    if limit and len(result.items) == limit:
                        remaining = len(entries) - index - 1
                        if remaining:
                            noun = "episode" if remaining == 1 else "episodes"
                            result.skipped.append(f"{name}: {remaining} more {noun} over the limit of {limit}")
                        break
        if not result.items and inaccessible_titles:
            result.incomplete = True
            result.skipped.append("All matched playlist files are inaccessible in Plex")
    except (PlexError, AttributeError, TypeError, ValueError, OverflowError) as exc:
        if not isinstance(exc, PlexError):
            # Keep the traceback for debugging without logging exception text containing Plex data.
            frames = traceback.extract_tb(exc.__traceback__)
            trace = " -> ".join(f"{frame.name}:{frame.lineno}" for frame in frames)
            log.error("Invalid Plex playlist media details (%s) in %s", type(exc).__name__, trace)
        result.items.clear()
        result.incomplete = True
        result.skipped.append(str(exc) if isinstance(exc, PlexError) else "Invalid Plex playlist media details")
    return result
