"""Poster previews for the pages: files from the folders, Plex' own posters, source previews."""
from __future__ import annotations

import asyncio
import hashlib
import re
from pathlib import Path
from typing import Literal
from urllib.parse import quote

import httpx
from fastapi import APIRouter
from fastapi.responses import FileResponse, Response

from .. import cache, config, db, http, imaging, settings
from ..collections import franchises
from ..collections import posters as collection_posters
from ..media import tmdb as tmdb_media
from ..plex import Plex, PlexError
from ..posters import refsign, sources
from ..posters.sources.base import SourceError, parse_slot_id

router = APIRouter()

PLACEHOLDER = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 300" width="200" height="300">
<rect width="200" height="300" fill="#7f8c86" fill-opacity="0.18"/>
<path d="M70 120h60v60H70z" fill="none" stroke="#7f8c86" stroke-width="4" stroke-opacity="0.55"/>
<path d="M78 170l16-18 12 12 10-8 14 14" fill="none" stroke="#7f8c86" stroke-width="4" stroke-opacity="0.55"/>
</svg>"""

HEADERS = {"Cache-Control": "private, max-age=86400"}
# Plex images the pages may ask for: posters and composites of titles and collections, nothing else.
_PLEX_IMAGE = re.compile(r"^/library/(?:metadata|collections)/\d+/(?:thumb|composite)(?:/\d+)?$")


def plex_image_url(path: str | None) -> str:
    """Our route for a Plex poster path (a collection's composite, say); the placeholder for anything else."""
    if path and _PLEX_IMAGE.match(path):
        return f"/img/plex?path={quote(path, safe='')}"
    return "/img/plex"


def plex_collection_image_url(rating_key: str | None, thumb: str | None = None) -> str:
    """What Plex shows for a collection, read there when the page asks: its poster (also one Plex' agent only
    refers to by address), else the composite. The thumb only makes the address new when the poster changes."""
    if not rating_key or not str(rating_key).isdigit():
        return "/img/plex"
    stamp = hashlib.sha1(str(thumb or "").encode("utf-8")).hexdigest()[:10]
    return f"/img/plex-collection/{rating_key}?v={stamp}"


def _kind(data: bytes) -> str:
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:4] == b"\x89PNG":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[4:8] == b"ftyp" and data[8:12] in (b"avif", b"avis"):
        return "image/avif"  # MediUX' previews
    return "application/octet-stream"


def placeholder() -> Response:
    return Response(PLACEHOLDER, media_type="image/svg+xml", headers={"Cache-Control": "no-store"})


async def _file_thumb(path: Path, sha: str | None) -> Path | None:
    target = config.DATA_DIR / "cache" / "thumbs" / f"{sha or 'x'}.jpg"
    if sha and target.exists():
        return target
    try:
        data = await asyncio.to_thread(path.read_bytes)
        thumb = await asyncio.to_thread(imaging.thumbnail, data, 420)
    except (OSError, imaging.ImageError):
        return None
    target.parent.mkdir(parents=True, exist_ok=True)
    await asyncio.to_thread(cache.write_file, target, thumb)  # a reader never sees half a file
    return target


@router.get("/img/slot/{slot_id}")
async def slot_image(slot_id: str, size: Literal["thumb", "large"] = "thumb"):
    database = db.get()
    row = database.one("SELECT * FROM slots WHERE id=?", (slot_id,))
    large = size == "large"
    if row and row.get("file") and Path(row["file"]).exists():
        if large:
            return await _file_preview(Path(row["file"]), row.get("file_sha1"))
        thumb = await _file_thumb(Path(row["file"]), row.get("file_sha1"))
        if thumb:
            return FileResponse(thumb, media_type="image/jpeg", headers=HEADERS)
    # No file: show what Plex shows (from its metadata agent).
    try:
        kind, item_key, season = parse_slot_id(slot_id)
    except ValueError:
        return placeholder()
    if kind == "season":
        season_row = database.one("SELECT thumb FROM seasons WHERE show_key=? AND number=? ORDER BY gone LIMIT 1",
                                  (item_key, season))
        path = season_row["thumb"] if season_row else None
    else:
        path = database.scalar("SELECT thumb FROM items WHERE key=?", (item_key,))
    if not path:
        return placeholder()
    key = f"plexthumb:{'large:' if large else ''}{path}"
    data = cache.image_get(key)
    if data is None:
        try:
            data, _ = await Plex.from_settings().thumb(path, *((720, 1080) if large else ()))
        except PlexError:
            return placeholder()
        if not data or _kind(data) == "application/octet-stream":
            return placeholder()
        cache.image_put(key, data)
    return Response(data, media_type=_kind(data), headers={**HEADERS, "X-Programarr-Fallback": "plex"})


async def _file_preview(path: Path, sha1: str | None) -> Response:
    key = f"preview:file:{sha1 or path}"
    data = cache.image_get(key)
    if data is None:
        try:
            raw = await asyncio.to_thread(path.read_bytes)  # read off the event loop as well
            data = await asyncio.to_thread(imaging.thumbnail, raw, sources.PREVIEW_WIDTH)
        except (OSError, imaging.ImageError):
            return placeholder()
        cache.image_put(key, data)
    return Response(data, media_type="image/jpeg", headers=HEADERS)


@router.get("/img/ref/{token}")
async def ref_image(token: str, size: Literal["thumb", "large"] = "thumb"):
    try:
        ref = refsign.ref(token)
        if size == "large":
            return Response(await sources.fetch_preview_cached(ref), media_type="image/jpeg", headers=HEADERS)
        data = await sources.fetch_thumb_cached(ref)
    except (SourceError, imaging.ImageError):
        return placeholder()
    kind = _kind(data)
    if kind == "application/octet-stream":
        try:
            data = await asyncio.to_thread(imaging.thumbnail, data, 420)
            kind = "image/jpeg"
        except imaging.ImageError:
            return placeholder()
    return Response(data, media_type=kind, headers=HEADERS)


@router.get("/img/archive/{history_id}")
async def archive_image(history_id: int):
    row = db.get().one("SELECT archived FROM history WHERE id=?", (history_id,))
    if not row or not row["archived"]:
        return placeholder()
    path = Path(row["archived"])
    archive_root = (config.DATA_DIR / "archive").resolve()
    if not path.resolve().is_relative_to(archive_root) or not path.exists():
        return placeholder()
    thumb = await _file_thumb(path, f"archive-{history_id}")
    if not thumb:
        return placeholder()
    return FileResponse(thumb, media_type="image/jpeg", headers=HEADERS)


async def _plex_thumb_bytes(path: str) -> bytes | None:
    """A Plex poster or composite through Plex' photo transcoder, else read whole and made small here."""
    key = f"plexthumb:{path}"
    data = cache.image_get(key)
    if data is None:
        plex = Plex.from_settings()
        try:
            data, _ = await plex.thumb(path)
        except PlexError:
            data = None
        if not data or _kind(data) == "application/octet-stream":
            try:
                whole, _ = await plex.image(path)
                data = await asyncio.to_thread(imaging.thumbnail, whole, 420)
            except (PlexError, imaging.ImageError):
                return None
        cache.image_put(key, data)
    return data


async def _plex_thumb(path: str) -> Response:
    data = await _plex_thumb_bytes(path)
    return Response(data, media_type=_kind(data), headers=HEADERS) if data else placeholder()


async def _whole_thumb_bytes(path: str) -> bytes | None:
    """An image Plex refers to by address (an agent's poster) or by a file path: read whole, made small here."""
    key = f"plexwhole:{path}"
    data = cache.image_get(key)
    if data is None:
        try:
            whole, _ = await Plex.from_settings().image(path)
            data = await asyncio.to_thread(imaging.thumbnail, whole, 420)
        except (PlexError, imaging.ImageError):
            return None
        cache.image_put(key, data)
    return data


async def collection_thumb_bytes(rating_key: str, meta: dict | None = None) -> bytes | None:
    """What Plex shows for a collection: its poster, also one Plex' agent refers to by address; else the
    composite of the first titles; as a last resort the poster Plex marks as selected."""
    plex = Plex.from_settings()
    if meta is None:
        try:
            meta = await plex.collection(rating_key)
        except PlexError:
            return None
    if not meta:
        return None
    updated = meta.get("updatedAt")
    candidates = [meta.get("thumb"), meta.get("composite"),
                  f"/library/collections/{rating_key}/composite/{updated}" if updated else None]
    for path in (str(candidate or "") for candidate in candidates):
        local = path.split("?", 1)[0]
        if local and _PLEX_IMAGE.match(local):
            data = await _plex_thumb_bytes(local)
        elif path.startswith(("http://", "https://")):
            data = await _whole_thumb_bytes(path)
        else:
            continue
        if data:
            return data
    try:
        posters = await plex.posters(rating_key)
    except PlexError:
        return None
    for poster in posters:
        if poster["selected"]:
            for path in dict.fromkeys(item for item in (poster["thumb"], poster["key"]) if item):
                if path.startswith(("http://", "https://", f"/library/metadata/{rating_key}/")):
                    data = await _whole_thumb_bytes(path)
                    if data:
                        return data
    return None


@router.get("/img/plex")
async def plex_image(path: str = ""):
    if not _PLEX_IMAGE.match(path):
        return placeholder()
    return await _plex_thumb(path)


@router.get("/img/plex-collection/{rating_key}")
async def plex_collection_image(rating_key: str):
    """What Plex shows for a collection (franchises, others): read from Plex, not from the page."""
    if not rating_key.isdigit():
        return placeholder()
    data = await collection_thumb_bytes(rating_key)
    return Response(data, media_type=_kind(data), headers=HEADERS) if data else placeholder()


@router.get("/img/collection/{collection_id}")
async def collection_image(collection_id: int):
    """The collection's own poster, else what Plex shows (its composite of the first titles)."""
    row = db.get().one("SELECT * FROM collections WHERE id=?", (collection_id,))
    if not row:
        return placeholder()
    data = collection_posters.read(row)
    if data:
        sha = f"collection-{collection_id}-{row['poster']}-{len(data)}"
        key = f"thumb:{sha}"
        thumb = cache.image_get(key)
        if thumb is None:
            try:
                thumb = await asyncio.to_thread(imaging.thumbnail, data, 420)
            except imaging.ImageError:
                return placeholder()
            cache.image_put(key, thumb)
        return Response(thumb, media_type="image/jpeg", headers=HEADERS)
    if not row["plex_key"]:
        return placeholder()
    data = await collection_thumb_bytes(str(row["plex_key"]))
    return Response(data, media_type=_kind(data), headers=HEADERS) if data else placeholder()


@router.get("/img/tmdb/{name}")
async def tmdb_image(name: str):
    """TMDB posters for list entries and search results, cached like the other previews."""
    path = f"/{name}"
    if not tmdb_media.poster_url(path):
        return placeholder()
    key = f"tmdb:w342{path}"
    data = cache.image_get(key)
    if data is None:
        base = (settings.get("tmdb_image") or "https://image.tmdb.org/t/p").rstrip("/")
        try:
            async with http.client(timeout=30.0) as client:
                status, _, data = await http.download(client, f"{base}/w342{path}")
        except (httpx.HTTPError, http.FetchError):
            return placeholder()
        if status != 200 or _kind(data) == "application/octet-stream":
            return placeholder()
        cache.image_put(key, data)
    return Response(data, media_type=_kind(data), headers=HEADERS)


# -- franchises -------------------------------------------------------------------------------------

@router.get("/img/franchise/{franchise_id}")
async def franchise_image(franchise_id: int, size: Literal["thumb", "large"] = "thumb"):
    """The poster drawn here (drawn again if something changed since)."""
    row = franchises.get(franchise_id)
    if row is None:
        return placeholder()
    try:
        data = await franchises.render(row)
    except (franchises.FranchiseError, OSError, imaging.ImageError):
        return placeholder()
    if size == "large":
        return Response(data, media_type="image/jpeg", headers=HEADERS)
    key = f"franchise:{franchise_id}:{hashlib.sha1(data).hexdigest()}"
    thumb = cache.image_get(key)
    if thumb is None:
        try:
            thumb = await asyncio.to_thread(imaging.thumbnail, data, 420)
        except imaging.ImageError:
            return placeholder()
        cache.image_put(key, thumb)
    return Response(thumb, media_type="image/jpeg", headers=HEADERS)


@router.get("/img/franchise/{franchise_id}/background")
async def franchise_background(franchise_id: int):
    path = franchises.background_path(franchise_id)
    try:
        stamp = int(path.stat().st_mtime_ns)
    except OSError:
        return placeholder()
    thumb = await _file_thumb(path, f"franchise-{franchise_id}-{stamp}")
    return FileResponse(thumb, media_type="image/jpeg", headers=HEADERS) if thumb else placeholder()


@router.get("/img/franchise/{franchise_id}/preview")
async def franchise_preview(franchise_id: int, title: str = "", size: int | None = None, bg: str = ""):
    """The poster with a name, size or background from the editor, not kept."""
    row = franchises.get(franchise_id)
    if row is None or len(title) > 400:
        return placeholder()
    try:
        ref = refsign.ref(bg) if bg else None
        data = await franchises.preview(row, franchises.clean_title(title), size, ref)
    except (SourceError, franchises.FranchiseError, OSError, imaging.ImageError):
        return placeholder()
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})

