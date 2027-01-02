"""Plex Media Server client (JSON API)."""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import AsyncIterator
from datetime import datetime
from typing import NamedTuple
from urllib.parse import urlsplit

import httpx

from . import http, settings
from .config import APP_NAME, VERSION
from .languages import code_of

TYPE_MOVIE = 1
TYPE_SHOW = 2
TYPE_SEASON = 3
TYPE_EPISODE = 4
TYPE_COLLECTION = 18

MOVIE_PAGE = 500  # movies per request when reading their runtime and plays
NOT_FILES = "Genre,Country,Guid,Rating,Collection,Director,Writer,Role,Producer,Similar"  # not needed with files

# Collection order in Plex' advanced settings
COLLECTION_SORT = {"release": 0, "alpha": 1, "custom": 2}
MIN_SMART_VERSION = (1, 22, 3)
# Whose activity a smart collection filters by, in the same settings: 0 always the server's account, 1 whoever opens it.
# Plex' release notes have it since 1.25.6.
VIEWER_FILTER = "collectionFilterBasedOnUser"
MIN_VIEWER_VERSION = (1, 25, 6)

_machines: dict[str, str] = {}  # server address -> machine identifier

_LEGACY = re.compile(r"com\.plexapp\.agents\.(?P<agent>[a-z]+)://(?P<id>[^/?]+)")
_VERSION_RE = re.compile(r"^(\d+)\.(\d+)(?:\.(\d+))?")


def parse_version(version: str | None) -> tuple[int, int, int] | None:
    """Leading (major, minor, patch) tuple from a Plex server version string, or None if unparseable."""
    match = _VERSION_RE.match(str(version or "").strip())
    if not match:
        return None
    return (int(match.group(1)), int(match.group(2)), int(match.group(3) or 0))


class PlexError(Exception):
    """Plex could not be reached or refused the request; the message is for the UI."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


RESOLUTIONS = {"8k": "8K", "4k": "4K", "1440": "1440p", "1080": "1080p", "720": "720p", "sd": "SD"}
AUDIO, SUBTITLES = 2, 3  # Plex' types of streams


class Tracks(NamedTuple):
    """The audio or subtitle streams of a version."""
    languages: tuple[str, ...]  # codes of app/languages.py, each once, in the order of the streams
    unknown: bool  # there are streams without a language, or Plex does not know the streams


class Version(NamedTuple):
    """One version of a movie: a file, or several that play one after the other."""
    resolution: str | None  # a key of RESOLUTIONS
    audio: Tracks | None = None  # None as long as the streams are not read, a listing has none
    subtitles: Tracks | None = None


class MovieState(NamedTuple):
    """What Plex lists about a movie; None where it has no value. Plays are those of the token's account."""
    runtime: int | None  # milliseconds
    added_at: int | None
    plays: int | None  # finished plays, 0 for an unwatched movie
    played_at: int | None  # last play, also of a movie that was only started
    studios: frozenset[str] = frozenset()  # one, unless several copies differ
    credits: frozenset[str] = frozenset()  # "actor", "director": Plex names someone. A listing has only the first few
    versions: tuple[Version, ...] = ()
    stamp: str = ""  # another one after a file was added, replaced or removed


def client_headers(token: str) -> dict[str, str]:
    return {
        "Accept": "application/json",
        "X-Plex-Token": token,
        "X-Plex-Product": APP_NAME,
        "X-Plex-Version": VERSION,
        "X-Plex-Client-Identifier": "programarr",
    }


class Plex:
    def __init__(self, url: str, token: str):
        self.url = (url or "").strip().rstrip("/")
        self.token = (token or "").strip()

    @classmethod
    def from_settings(cls) -> "Plex":
        return cls(settings.get("plex_url"), settings.get("plex_token"))

    @property
    def configured(self) -> bool:
        return bool(self.url and self.token)

    def _client(self, timeout: float = 60.0) -> httpx.AsyncClient:
        # origin: the token goes nowhere else, not even by redirect
        return http.client(timeout=timeout, origin=self.url, headers=client_headers(self.token))

    async def _request(self, method: str, path: str, params: dict | None = None, timeout: float = 60.0,
                       content: bytes | None = None, content_type: str | None = None,
                       shown: str | None = None) -> httpx.Response:
        if not self.configured:
            raise PlexError("Plex is not set up yet (Settings › Plex)")
        headers = {"Content-Type": content_type} if content_type else None
        try:
            async with self._client(timeout) as client:
                response = await client.request(method, f"{self.url}{path}", params=params, content=content,
                                                headers=headers)
        except httpx.TimeoutException as exc:
            raise PlexError(f"Plex is not responding ({self.url})") from exc
        except httpx.HTTPError as exc:
            raise PlexError(f"Cannot reach Plex ({self.url}): {exc.__class__.__name__}") from exc
        except http.RedirectRefused as exc:
            raise PlexError(f"Plex {exc}: use that address under Settings › Plex") from exc
        if response.status_code == 401:
            raise PlexError("Plex rejects the token (401)")
        if response.status_code == 404:
            raise PlexError(f"Plex cannot find {shown or path} (404)", 404)
        if response.status_code >= 400:
            raise PlexError(f"Plex returned {response.status_code} for {shown or path}", response.status_code)
        return response

    async def _get(self, path: str, params: dict | None = None, timeout: float = 60.0, shown: str | None = None) -> dict:
        """shown: what error messages say in place of the path."""
        response = await self._request("GET", path, params, timeout, shown=shown)
        try:
            data = response.json()
        except ValueError as exc:
            raise PlexError(f"Unexpected response from Plex for {shown or path}") from exc
        # Plex wraps every answer in a MediaContainer: anything else (a proxy's page) is no empty library.
        container = data.get("MediaContainer") if isinstance(data, dict) else None
        if not isinstance(container, dict):
            raise PlexError(f"Unexpected response from Plex for {shown or path}")
        return container

    async def _pages(self, path: str, params: dict, size: int, *,
                     id_field: str = "ratingKey", strict: bool = False) -> AsyncIterator[list[dict]]:
        """A listing page by page, to its end: a page that breaks off before Plex' total is an error,
        so a sync never takes part of a library for all of it."""
        start = 0
        expected_total = None
        seen: set[str] = set()
        while True:
            data = await self._get(path, {**params, "X-Plex-Container-Start": start, "X-Plex-Container-Size": size},
                                   timeout=120.0)
            batch = data.get("Metadata")
            total = data.get("totalSize")
            if batch is None and (total is not None or data.get("size") in (0, "0")):
                batch = []
            if not isinstance(batch, list) or any(
                not isinstance(row, dict) or row.get(id_field) in (None, "") for row in batch
            ):
                raise PlexError(f"Unexpected response from Plex for {path}")
            keys = {str(row[id_field]) for row in batch}
            if len(keys) != len(batch) or seen.intersection(keys):
                raise PlexError(f"Plex repeated entries while listing {path}")
            if strict:
                # A changed total or truncated response could make Mirror remove valid entries.
                if not start:
                    expected_total = total
                if (total != expected_total or len(batch) > size
                        or str(data.get("size", len(batch))) != str(len(batch))
                        or str(data.get("offset", start)) != str(start)):
                    raise PlexError(f"Plex returned an inconsistent page for {path}")
            seen.update(keys)
            yield batch
            start += len(batch)
            if total is None:  # no total: a short page is the last one
                if len(batch) < size:
                    return
                continue
            try:
                total = int(total)
            except (TypeError, ValueError, OverflowError) as exc:
                raise PlexError(f"Unexpected total from Plex for {path}") from exc
            if total < 0 or (strict and start > total):
                raise PlexError(f"Unexpected total from Plex for {path}")
            if start >= total:
                return
            if not batch:
                raise PlexError(f"Plex listed {start} of {total} entries of {path}")

    # -- reading ---------------------------------------------------------
    async def identity(self) -> dict:
        data = await self._get("/", timeout=15.0)
        return {
            "name": data.get("friendlyName", ""),
            "version": data.get("version", ""),
            "machine": data.get("machineIdentifier", ""),
            "account": data.get("myPlexUsername") or None,
        }

    async def sections(self) -> list[dict]:
        path = "/library/sections"
        result = []
        for entry in _listed(await self._get(path), path, "Directory"):
            if entry.get("type") not in ("movie", "show"):
                continue
            result.append(
                {
                    "key": str(entry.get("key")),
                    "title": entry.get("title", ""),
                    "type": entry.get("type"),
                    "agent": entry.get("agent", ""),
                    "locations": [loc.get("path", "") for loc in entry.get("Location", [])],
                }
            )
        return result

    async def section_items(self, section_key: str, plex_type: int) -> list[dict]:
        items: list[dict] = []
        async for batch in self._pages(f"/library/sections/{section_key}/all",
                                       {"type": plex_type, "includeGuids": 1}, 500):
            items.extend(batch)
        return items

    async def movie_states(self, section_key: str) -> AsyncIterator[dict[str, MovieState]]:
        """Runtime, date added and plays of all movies in a library by rating key, page by page. When the
        listing breaks off (PlexError), the pages before stay usable."""
        async for batch in self._pages(f"/library/sections/{section_key}/all", {"type": TYPE_MOVIE}, MOVIE_PAGE):
            yield {str(meta["ratingKey"]): movie_state(meta) for meta in batch}

    async def filter_values(self, section_key: str, field: str) -> list[dict]:
        """What Plex offers for one of its own filters (actor, director, studio, label), with key and title."""
        path = f"/library/sections/{section_key}/{field}"
        return _listed(await self._get(path, timeout=120.0), path, "Directory")

    async def examples(self, section_key: str, plex_type: int, filters: dict, size: int) -> tuple[int, list[str]]:
        """How many titles Plex lists with its own filters, and the names of the first."""
        data = await self._get(f"/library/sections/{section_key}/all", {
            "type": plex_type, **filters, "X-Plex-Container-Start": 0, "X-Plex-Container-Size": size})
        titles = [str(meta["title"]) for meta in data.get("Metadata") or [] if meta.get("title")][:size]
        return _count(data.get("totalSize", data.get("size"))) or len(titles), titles

    async def filtered(self, section_key: str, plex_type: int, filters: dict) -> list[dict]:
        """What Plex lists with its own filters (resolution=4k, hdr=1, dovi=1, actor=<id>): rating keys, for
        episodes with their show's key."""
        rows: list[dict] = []
        async for batch in self._pages(f"/library/sections/{section_key}/all", {"type": plex_type, **filters}, 1000):
            rows.extend({"key": str(meta.get("ratingKey")),
                         "show": str(meta["grandparentRatingKey"]) if meta.get("grandparentRatingKey") else None}
                        for meta in batch)
        return rows

    async def count(self, section_key: str, plex_type: int, filters: dict | None = None) -> int:
        data = await self._get(
            f"/library/sections/{section_key}/all",
            {"type": plex_type, **(filters or {}), "X-Plex-Container-Start": 0, "X-Plex-Container-Size": 0},
        )
        return int(data.get("totalSize", data.get("size", 0)) or 0)

    async def smart_preview(self, section_key: str, query_string: str, start: int = 0,
                            size: int = 20) -> tuple[int, list[dict]]:
        """Evaluate a compiled smart-rule filter query in Plex (read-only)."""
        full_path = (f"/library/sections/{section_key}/all?{query_string}"
                     f"&X-Plex-Container-Start={start}&X-Plex-Container-Size={size}")
        data = await self._get(full_path, None, timeout=60.0, shown="smart rule preview")
        rows = data.get("Metadata")
        total_raw = data.get("totalSize")
        if rows is None and (total_raw in (0, "0") or (total_raw is None and data.get("size") in (0, "0"))):
            rows = []
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise PlexError("Unexpected response from Plex for smart rule preview")
        if total_raw is not None:
            total = _count(total_raw)
            if total is None or (rows and total < start + len(rows)):
                raise PlexError("Unexpected total from Plex for smart rule preview")
            return total, rows
        if size == 0 or len(rows) >= size or (start > 0 and not rows):
            raise PlexError("Plex returned an incomplete total count for smart rule preview (missing totalSize)")
        return start + len(rows), rows

    async def metadata(self, rating_key: str) -> dict | None:
        data = await self._get(f"/library/metadata/{rating_key}", {"includeGuids": 1})
        meta = data.get("Metadata", [])
        return meta[0] if meta else None

    async def movie_versions(self, rating_keys: list[str]) -> dict[str, tuple[Version, ...]]:
        """The versions of several movies with their streams, by rating key. A movie Plex does not return is missing.
        Without skipRefresh Plex would look at every file again first."""
        shown = f"the files of {len(rating_keys)} movie{'s' if len(rating_keys) != 1 else ''}"
        data = await self._get(f"/library/metadata/{','.join(rating_keys)}", {
            "skipRefresh": 1, "excludeElements": NOT_FILES, "excludeFields": "summary,tagline"}, 120.0, shown)
        rows = data.get("Metadata")
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise PlexError(f"Unexpected response from Plex for {shown}")
        return {str(meta.get("ratingKey")): versions_of(meta) for meta in rows}

    async def all_leaves(self, show_key: str) -> list[dict]:
        data = await self._get(f"/library/metadata/{show_key}/allLeaves", timeout=120.0)
        return data.get("Metadata", [])

    async def children(self, rating_key: str) -> list[dict]:
        data = await self._get(f"/library/metadata/{rating_key}/children")
        return data.get("Metadata", [])

    async def posters(self, rating_key: str) -> list[dict]:
        data = await self._get(f"/library/metadata/{rating_key}/posters")
        result = []
        for entry in data.get("Metadata", []) or data.get("Photo", []):
            selected = entry.get("selected")
            result.append(
                {
                    "key": entry.get("key", ""),
                    "rating_key": entry.get("ratingKey", ""),
                    "thumb": entry.get("thumb", "") or entry.get("key", ""),
                    "provider": entry.get("provider", ""),
                    "selected": selected in (True, 1, "1", "true"),
                }
            )
        return result

    async def image(self, path: str) -> tuple[bytes, str]:
        """Download an image Plex refers to (server path or remote agent URL)."""
        if path.startswith("/"):
            if not self.configured:
                raise PlexError("Plex is not set up yet (Settings › Plex)")
            try:
                async with self._client(60.0) as client:
                    status, headers, data = await http.download(client, f"{self.url}{path}")
            except httpx.HTTPError as exc:
                raise PlexError(f"Cannot reach Plex ({self.url}): {exc.__class__.__name__}") from exc
            except (http.RedirectRefused, http.FetchError) as exc:
                raise PlexError(f"Plex image: {exc}") from exc
            if status == 401:
                raise PlexError("Plex rejects the token (401)")
            if status >= 400:
                raise PlexError(f"Plex returned {status} for {path}", status)
            return data, headers.get("content-type", "")
        parts = urlsplit(path)
        if parts.scheme not in ("http", "https"):
            raise PlexError("Unknown image address from Plex")
        # An agent's poster on another server: the same limits as a pasted address (size, redirects, network).
        try:
            return await http.fetch_public(path, allow_private=bool(settings.get("allow_private_urls")))
        except http.FetchError as exc:
            raise PlexError(str(exc)) from exc

    async def thumb(self, path: str, width: int = 360, height: int = 540) -> tuple[bytes, str]:
        """A small version through Plex' photo transcoder."""
        response = await self._request(
            "GET",
            "/photo/:/transcode",
            {"url": path, "width": width, "height": height, "minSize": 1, "upscale": 0},
            timeout=40.0,
        )
        return response.content, response.headers.get("content-type", "")

    # -- writing ---------------------------------------------------------
    async def refresh(self, rating_key: str) -> None:
        await self._request("PUT", f"/library/metadata/{rating_key}/refresh", {"force": 0})

    async def unlock(self, section_key: str, plex_type: int, rating_key: str, field: str = "thumb") -> None:
        await self._request(
            "PUT",
            f"/library/sections/{section_key}/all",
            {"type": plex_type, "id": rating_key, f"{field}.locked": 0},
        )

    async def lock(self, section_key: str, plex_type: int, rating_key: str, field: str = "thumb") -> None:
        """Keep a field as it is: Plex' agent leaves a locked poster alone when it refreshes."""
        await self._request(
            "PUT",
            f"/library/sections/{section_key}/all",
            {"type": plex_type, "id": rating_key, f"{field}.locked": 1},
        )

    async def select_poster(self, rating_key: str, poster_key: str) -> None:
        await self._request("PUT", f"/library/metadata/{rating_key}/poster", {"url": poster_key})

    async def upload_poster(self, rating_key: str, data: bytes, content_type: str = "image/jpeg") -> None:
        """Upload an image as the poster; Plex selects it."""
        await self._request("POST", f"/library/metadata/{rating_key}/posters", content=data,
                            content_type=content_type, timeout=120.0)

    # -- owner playlists -------------------------------------------------
    async def playlist_owner(self) -> tuple[str, str]:
        """Read the current machine and verify the configured token has owner access.
        The server name or URL alone may point to another server after a settings change."""
        machine = (await self.identity())["machine"]
        response = await self._request("GET", "/myplex/account", shown="playlist owner")
        try:
            account = response.json()["MyPlex"]
            name = account["username"]
            if (not isinstance(machine, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", machine)
                    or not isinstance(name, str) or not name.strip() or account.get("signInState") != "ok"):
                raise ValueError
        except (ValueError, KeyError, TypeError) as exc:
            raise PlexError("Could not verify the Plex server owner") from exc
        return machine, hashlib.sha256(name.strip().casefold().encode()).hexdigest()

    async def playlists(self) -> list[dict]:
        return [row async for batch in self._pages("/playlists", {}, 200, strict=True) for row in batch]

    async def playlist_entries(self, key: str) -> list[dict]:
        # A user can add the same movie twice. Each occurrence has its own playlistItemID.
        path = f"/playlists/{key}/items"
        pages = self._pages(path, {}, 200, id_field="playlistItemID", strict=True)
        return [row async for batch in pages for row in batch]

    async def write_playlist_items(self, machine: str, keys: list[str], *, create: str | None = None,
                                   playlist_id: str | None = None) -> None:
        uri = f"server://{machine}/com.plexapp.plugins.library/library/metadata/{','.join(keys)}"
        if create is not None:
            await self._request("POST", "/playlists", {"type": "video", "smart": 0, "title": create, "uri": uri})
        else:
            assert playlist_id is not None
            await self._request("PUT", f"/playlists/{playlist_id}/items", {"uri": uri})

    async def rename_playlist(self, key: str, name: str) -> None:
        await self._request("PUT", f"/playlists/{key}", {"title": name})

    async def remove_playlist_entry(self, key: str, entry: str) -> None:
        await self._request("DELETE", f"/playlists/{key}/items/{entry}")

    async def move_playlist_entry(self, key: str, entry: str, after: str | None) -> None:
        await self._request("PUT", f"/playlists/{key}/items/{entry}/move", {"after": after} if after else {})

    # -- collections -------------------------------------------------------
    async def machine(self) -> str:
        """The server's machine identifier, needed to name items in collection requests."""
        if self.url not in _machines:
            _machines[self.url] = (await self.identity())["machine"]
        return _machines[self.url]

    async def _uri(self, item_keys: list[str]) -> str:
        return f"server://{await self.machine()}/com.plexapp.plugins.library/library/metadata/{','.join(item_keys)}"

    async def _smart_uri(self, section_key: str, query_string: str) -> str:
        return (f"server://{await self.machine()}/com.plexapp.plugins.library"
                f"/library/sections/{section_key}/all?{query_string}")

    async def create_smart_collection(self, section_key: str, plex_type: int, title: str, query_string: str) -> dict:
        """Create a native Plex smart collection and return its returned Metadata entry."""
        response = await self._request("POST", "/library/collections", {
            "type": plex_type, "title": title, "smart": 1, "sectionId": section_key,
            "uri": await self._smart_uri(section_key, query_string),
        })
        try:
            meta = response.json().get("MediaContainer", {}).get("Metadata", [])
        except ValueError as exc:
            raise PlexError("Unexpected response from Plex when creating a smart collection") from exc
        if not meta or not meta[0].get("ratingKey"):
            raise PlexError("Plex did not create the smart collection")
        return meta[0]

    async def update_smart_collection(self, rating_key: str, section_key: str, query_string: str) -> None:
        """Replace the filter URI of an existing native Plex smart collection."""
        await self._request("PUT", f"/library/collections/{rating_key}/items", {
            "uri": await self._smart_uri(section_key, query_string),
        })

    async def collections(self, section_key: str) -> list[dict]:
        path = f"/library/sections/{section_key}/collections"
        return _listed(await self._get(path, {"includeExternalMedia": 0}), path)

    async def collection(self, rating_key: str) -> dict | None:
        """A collection's metadata, or None if Plex no longer has it."""
        path = f"/library/metadata/{rating_key}"
        try:
            meta = _listed(await self._get(path), path)
        except PlexError as exc:
            if exc.status == 404:
                return None
            raise
        if not meta:  # Plex says 404 when it is gone
            raise PlexError(f"Unexpected response from Plex for {path}")
        return meta[0] if meta[0].get("type") == "collection" else None

    async def collection_items(self, rating_key: str, guids: bool = False) -> list[dict]:
        """The items in their collection order (with their TMDB, TVDB and IMDb ids if asked)."""
        path = f"/library/collections/{rating_key}/children"
        return _listed(await self._get(path, {"includeGuids": 1} if guids else None, timeout=120.0), path)

    async def create_collection(self, section_key: str, plex_type: int, title: str, item_keys: list[str]) -> str:
        """A regular collection with these items (Plex needs at least one); returns its rating key."""
        response = await self._request("POST", "/library/collections", {
            "type": plex_type, "title": title, "smart": 0, "sectionId": section_key,
            "uri": await self._uri(item_keys),
        })
        try:
            meta = response.json().get("MediaContainer", {}).get("Metadata", [])
        except ValueError as exc:
            raise PlexError("Unexpected response from Plex when creating a collection") from exc
        if not meta or not meta[0].get("ratingKey"):
            raise PlexError("Plex did not create the collection")
        return str(meta[0]["ratingKey"])

    async def add_to_collection(self, rating_key: str, item_keys: list[str]) -> None:
        for start in range(0, len(item_keys), 100):
            await self._request("PUT", f"/library/collections/{rating_key}/items",
                                {"uri": await self._uri(item_keys[start:start + 100])})

    async def remove_from_collection(self, rating_key: str, item_key: str) -> None:
        await self._request("DELETE", f"/library/collections/{rating_key}/items/{item_key}")

    async def move_in_collection(self, rating_key: str, item_key: str, after: str | None) -> None:
        """Move an item behind another one, or to the front."""
        await self._request("PUT", f"/library/collections/{rating_key}/items/{item_key}/move",
                            {"after": after} if after else None)

    async def collection_settings(self, rating_key: str, **values: int) -> None:
        """Advanced settings such as collectionSort (see COLLECTION_SORT)."""
        await self._request("PUT", f"/library/collections/{rating_key}/prefs", values)

    async def viewer_filter(self, rating_key: str) -> bool | None:
        """Whether a smart collection filters by whoever opens it (True) or always by the server's account (False).
        None if Plex does not list the setting with both values for this collection."""
        data = await self._get(f"/library/collections/{rating_key}", {"includePreferences": 1})
        preferences = next(iter(data.get("Metadata") or []), {}).get("Preferences")
        listed = _rows(preferences, "Setting") if isinstance(preferences, dict) else []
        setting = next((entry for entry in listed if entry.get("id") == VIEWER_FILTER), None)
        if setting is None:
            return None
        values = {entry.split(":", 1)[0] for entry in str(setting.get("enumValues") or "0|1").split("|")}
        return str(setting.get("value")).lower() in ("1", "true") if {"0", "1"} <= values else None

    async def set_viewer_filter(self, rating_key: str, viewer: bool) -> None:
        await self.collection_settings(rating_key, **{VIEWER_FILTER: int(viewer)})

    async def edit_title(self, section_key: str, rating_key: str, title: str, plex_type: int = TYPE_COLLECTION) -> None:
        await self._request("PUT", f"/library/sections/{section_key}/all", {
            "type": plex_type, "id": rating_key, "title.value": title, "title.locked": 1,
        })

    async def delete_collection(self, rating_key: str) -> None:
        await self._request("DELETE", f"/library/collections/{rating_key}")

    async def hub(self, section_key: str, rating_key: str) -> dict | None:
        """The collection's entry in Manage Recommendations (visibility), or None if it has none yet."""
        data = await self._get(f"/hubs/sections/{section_key}/manage", {"metadataItemId": rating_key})
        hubs = data.get("Hub", []) or []
        return hubs[0] if hubs else None

    async def set_visibility(self, section_key: str, rating_key: str, recommended: bool, home: bool,
                             shared: bool) -> None:
        """Show the collection in Recommended, on the own Home and on friends' Home."""
        flags = {"promotedToRecommended": int(recommended), "promotedToOwnHome": int(home),
                 "promotedToSharedHome": int(shared)}
        hub = await self.hub(section_key, rating_key)
        if hub is None:
            if not any(flags.values()):
                return
            await self._request("POST", f"/hubs/sections/{section_key}/manage",
                                {"metadataItemId": rating_key, **flags})
            return
        identifier = hub.get("identifier") or f"custom.collection.{section_key}.{rating_key}"
        await self._request("PUT", f"/hubs/sections/{section_key}/manage/{identifier}", flags)

    # -- Home and Recommended (Manage Recommendations) -------------------------------------------------
    async def managed_hubs(self, section_key: str) -> list[dict]:
        """The library's rows in Manage Recommendations, in the order Plex shows them on Home and under
        Recommended: Plex' own (Recently Added …) and the collections shown somewhere."""
        data = await self._get(f"/hubs/sections/{section_key}/manage")
        return [hub for hub in data.get("Hub", []) or [] if hub.get("identifier")]

    async def move_hub(self, section_key: str, identifier: str, after: str) -> None:
        """Move a row behind another one (the parameter is `after`, unlike Plex' API docs). Without it Plex
        moves the row to the front, reportedly even above Continue Watching: Programarr never does that."""
        await self._request("PUT", f"/hubs/sections/{section_key}/manage/{identifier}/move", {"after": after})

    async def update_hub(self, section_key: str, identifier: str, recommended: bool, home: bool,
                         shared: bool) -> None:
        """Visibility of a row that is in Manage Recommendations already (Plex' own rows too)."""
        await self._request("PUT", f"/hubs/sections/{section_key}/manage/{identifier}", {
            "promotedToRecommended": int(recommended), "promotedToOwnHome": int(home),
            "promotedToSharedHome": int(shared)})

    async def edit_sort_title(self, section_key: str, rating_key: str, value: str, locked: bool = True,
                              plex_type: int = TYPE_COLLECTION) -> None:
        """The sort title, e.g. to put a collection first in the library's Collections tab."""
        await self._request("PUT", f"/library/sections/{section_key}/all", {
            "type": plex_type, "id": rating_key, "titleSort.value": value, "titleSort.locked": int(locked)})


def _listed(data: dict, path: str, name: str = "Metadata") -> list[dict]:
    """The entries of a list that Plex sends in one answer. Fewer than it announces are an error: what is not listed
    would count as gone, so a library would be switched off or a collection deleted."""
    rows, size = data.get(name), _count(data.get("size"))
    if rows is None and size == 0:
        return []
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows) or len(rows) < (size or 0):
        raise PlexError(f"Unexpected response from Plex for {path}")
    return rows


def parse_guids(meta: dict) -> dict:
    ids = {"tmdb": None, "tvdb": None, "imdb": None}
    for guid in meta.get("Guid", []) or []:
        value = str(guid.get("id", ""))
        if "://" not in value:
            continue
        scheme, ident = value.split("://", 1)
        if scheme in ids and ident and not ids[scheme]:
            ids[scheme] = ident
    legacy = _LEGACY.search(str(meta.get("guid", "")))
    if legacy:
        agent, ident = legacy.group("agent"), legacy.group("id")
        if agent == "themoviedb" and not ids["tmdb"]:
            ids["tmdb"] = ident
        elif agent == "thetvdb" and not ids["tvdb"]:
            ids["tvdb"] = ident
        elif agent == "imdb" and not ids["imdb"]:
            ids["imdb"] = ident
    return ids


def _count(value) -> int | None:
    try:
        count = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return count if count >= 0 else None


def _moment(value) -> int | None:
    """Epoch seconds, as long as they make a date that can be shown."""
    seconds = _count(value) or None
    try:
        datetime.fromtimestamp(seconds or 0)
    except (ValueError, OverflowError, OSError):
        return None
    return seconds


def movie_state(meta: dict) -> MovieState:
    """Plex leaves out viewCount and lastViewedAt as long as the account has not played the movie."""
    plays, played_at = _count(meta.get("viewCount") or 0), _moment(meta.get("lastViewedAt"))
    if meta.get("lastViewedAt") and played_at is None:
        plays = plays or None  # played at a time that cannot be read, which is not the same as never
    return MovieState(
        _count(meta.get("duration")) or None, _moment(meta.get("addedAt")), plays, played_at,
        studios=frozenset(filter(None, [str(meta.get("studio") or "").strip()])),
        credits=frozenset(field for field, element in (("actor", "Role"), ("director", "Director")) if meta.get(element)),
        versions=versions_of(meta), stamp=_stamp(meta))


def _rows(entry: dict, name: str) -> list[dict]:
    rows = entry.get(name)
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def versions_of(meta: dict) -> tuple[Version, ...]:
    """The versions of a movie, in Plex' order. Streams are only in the details of a movie, not in a listing."""
    versions = []
    for media in _rows(meta, "Media"):
        parts = [_rows(part, "Stream") for part in _rows(media, "Part")]
        audio, subtitles = (_tracks(parts, kind) if any(parts) else None for kind in (AUDIO, SUBTITLES))
        versions.append(Version(_resolution(media), audio, subtitles))
    return tuple(versions)


def _tracks(parts: list[list[dict]], kind: int) -> Tracks:
    """A language counts for a version if each of its parts has it."""
    found = [[code_of(stream.get("languageTag")) or code_of(stream.get("languageCode")) or code_of(stream.get("language"))
              for stream in streams if _count(stream.get("streamType")) == kind] for streams in parts]
    languages = tuple(code for code in dict.fromkeys(found[0]) if code and all(code in codes for codes in found))
    return Tracks(languages, any(None in codes for codes in found) or not all(parts))


# Resolution, its least number of lines, and the width and height it has to be above. One of the two is enough, since
# most movies are cropped at the top and bottom, and some at the sides.
_SIZES = (("8k", 4320, 4096, 2304), ("4k", 2160, 2560, 1440), ("1440", 1440, 2048, 1088),
          ("1080", 1080, 1280, 720), ("720", 720, 1024, 576), ("sd", 1, 0, 0))


def _resolution(media: dict) -> str | None:
    """Plex names it "4k", "1080", "720", "576", "480" or "sd". Without a name the size decides."""
    name = str(media.get("videoResolution") or "").strip().lower().removesuffix("p")
    if name in RESOLUTIONS:
        return name
    lines, width, height = (_count(value) or 0 for value in (name, media.get("width"), media.get("height")))
    return next((key for key, least, wide, high in _SIZES
                 if (lines >= least if lines else width > wide or height > high)), None)


def _stamp(meta: dict) -> str:
    files = [[media.get("id"), media.get("videoResolution"),
              [[part.get(name) for name in ("id", "key", "size", "file")] for part in _rows(media, "Part")]]
             for media in _rows(meta, "Media")]
    return hashlib.sha1(json.dumps([meta.get("updatedAt"), files]).encode()).hexdigest() if files else ""


def locked_fields(meta: dict) -> list[str]:
    return sorted(
        str(field.get("name"))
        for field in meta.get("Field", []) or []
        if field.get("locked") in (True, 1, "1", "true")
    )


def media_files(meta: dict) -> list[str]:
    files = []
    for media in meta.get("Media", []) or []:
        for part in media.get("Part", []) or []:
            if part.get("file"):
                files.append(part["file"])
    return files


def year_of(meta: dict) -> int | None:
    if meta.get("year"):
        try:
            return int(meta["year"])
        except (TypeError, ValueError):
            return None
    date = str(meta.get("originallyAvailableAt", ""))
    return int(date[:4]) if date[:4].isdigit() else None
