"""Home and Recommended: the order of a library's rows, rotation, where each row is shown, and which
collections come first in the library's Collections tab."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException

from .. import db
from ..collections import home, store
from ..flows import schedule as schedules
from ..plex import Plex, PlexError
from .collections import schedule_view
from .images import plex_collection_image_url
from .schemas import (
    FeaturedSave,
    HomeLibraries,
    HomeReorder,
    HomeSave,
    HomeView,
    HubVisibility,
)

router = APIRouter(prefix="/api")

MAX_ROWS = 500


def _libraries() -> list[dict]:
    return db.get().query("SELECT key, title, type FROM libraries WHERE enabled=1 AND type IN ('movie','show') "
                          "ORDER BY title COLLATE NOCASE")


def _library_or_404(library_key: str) -> dict:
    lib = next((row for row in _libraries() if row["key"] == library_key), None)
    if lib is None:
        raise HTTPException(404, "Library not found")
    return lib


def _base(lib: dict) -> dict:
    values = home.settings_of(lib["key"])
    return {
        "key": lib["key"], "title": lib["title"], "type": lib["type"],
        "saved": bool(home.stored(lib["key"])),
        "rotation": values["rotation"],
        "rotation_label": schedules.describe(values["rotation"]) if values["rotation"] else None,
        "next_rotation_at": values["next_rotation_at"], "rotated_at": values["rotated_at"],
        "applied_at": values["applied_at"], "error": values["error"],
    }


def _collection_image(row: dict) -> str:
    version = row["poster_applied"] if row["poster"] else row["synced_at"]
    return f"/img/collection/{row['id']}?v={row['poster'] or ''}{version or 0}"


def _flags(hub: dict | None) -> dict:
    hub = hub or {}
    return {"recommended": home.flag(hub.get("promotedToRecommended")), "home": home.flag(hub.get("promotedToOwnHome")),
            "shared": home.flag(hub.get("promotedToSharedHome"))}


async def _view(lib: dict) -> dict:
    library_key = lib["key"]
    base = _base(lib)
    try:
        plex = Plex.from_settings()
        hubs = await plex.managed_hubs(library_key)
        listing = await plex.collections(library_key)
    except PlexError as exc:
        return {**base, "rows": [], "hidden": [], "featured": [], "others": [], "error": str(exc)}
    own = home._own(library_key)
    own_by_key = {row["plex_key"]: row for row in own.values()}
    franchises = {row["plex_key"]: row["id"] for row in db.get().query(
        "SELECT id, plex_key FROM franchises WHERE library_key=? AND plex_key IS NOT NULL", (library_key,))}
    metas = {str(meta.get("ratingKey")): meta for meta in listing}
    rows = home.stored(library_key)
    pins = {row["entry"]: bool(row["pinned"]) for row in rows}
    order = home._order(library_key, hubs, own, rows)
    current = [hub["identifier"] for hub in hubs]
    by_identifier = {hub["identifier"]: hub for hub in hubs}

    def make(identifier: str, hub: dict | None) -> dict:
        rating_key = home._rating_key(identifier)
        collection = own.get(identifier) or (own_by_key.get(rating_key) if rating_key else None)
        entry = home.collection_entry(collection["id"]) if collection else home.hub_entry(identifier)
        meta = metas.get(rating_key or "") or {}
        result = {"entry": entry, "identifier": identifier, "listed": hub is not None,
                  "pinned": pins.get(entry, home.default_pinned(entry)), "collection_id": None,
                  "franchise_id": None, "image": None, "active": True, "schedule": None}
        if collection:
            flags = {"recommended": bool(collection["show_recommended"]), "home": bool(collection["show_home"]),
                     "shared": bool(collection["show_shared"])}
            return {**result, **flags, "kind": "managed", "title": collection["title"] or collection["name_template"],
                    "collection_id": collection["id"], "image": _collection_image(collection),
                    "active": bool(collection["active"]), "schedule": schedule_view(collection)}
        if rating_key:
            franchise = franchises.get(rating_key)
            automatic = str(meta.get("guid") or "").startswith("plex://collection/")
            return {**result, **_flags(hub), "kind": "franchise" if franchise or automatic else "other",
                    "title": meta.get("title") or (hub or {}).get("title") or identifier, "franchise_id": franchise,
                    "image": plex_collection_image_url(rating_key, meta.get("thumb"))}
        return {**result, **_flags(hub), "kind": "builtin", "title": (hub or {}).get("title") or identifier}

    shown = [make(identifier, by_identifier[identifier]) for identifier in order]
    listed_keys = {home._rating_key(identifier) for identifier in current}
    hidden = [make(f"{home.COLLECTION_PREFIX}{library_key}.{key}", None)
              for key, meta in sorted(metas.items(), key=lambda pair: str(pair[1].get("title") or "").casefold())
              if key not in listed_keys]
    featured_ids = store.featured(library_key)
    collections = {row["id"]: row for row in own.values()}

    def entry_of(row: dict) -> dict:
        return {"collection_id": row["id"], "title": row["title"] or row["name_template"],
                "image": _collection_image(row), "sort_title": row["sort_title"]}

    featured = [entry_of(collections[collection_id]) for collection_id in featured_ids if collection_id in collections]
    others = sorted((entry_of(row) for row in collections.values() if row["id"] not in featured_ids),
                    key=lambda item: item["title"].casefold())
    return {**base, "rows": shown, "hidden": hidden, "featured": featured, "others": others}


def _entries(values: list[str]) -> list[str]:
    result = []
    for value in values[:MAX_ROWS]:
        kind, _, rest = str(value).partition(":")
        if kind == "collection" and rest.isdigit() or kind == "hub" and rest:
            result.append(f"{kind}:{rest}")
        else:
            raise HTTPException(400, f"Unknown row: {value}")
    return result


@router.get("/home", response_model=HomeLibraries)
async def libraries():
    return {"libraries": [_base(lib) for lib in _libraries()]}


@router.get("/home/{library_key}", response_model=HomeView)
async def view(library_key: str):
    return await _view(_library_or_404(library_key))


@router.put("/home/{library_key}", response_model=HomeView)
async def save(library_key: str, body: HomeSave):
    """A new order for Home and Recommended, the rows that keep their place, and the rotation."""
    lib = _library_or_404(library_key)
    order = _entries(body.order)
    pinned = set(_entries(body.pinned))
    try:
        home.set_rotation(library_key, body.rotation)
    except schedules.ScheduleError as exc:
        raise HTTPException(400, str(exc)) from exc
    home.save(library_key, order, pinned)
    try:
        await home.apply(library_key)
    except PlexError as exc:
        raise HTTPException(502, f"Saved, but Plex did not take it: {exc}") from exc
    return await _view(lib)


@router.put("/home/{library_key}/order", response_model=HomeView)
async def reorder(library_key: str, body: HomeReorder):
    """New places for some rows among themselves (those on Home, say); the other rows keep theirs. The
    order is kept from then on, the rotation and the pinned rows stay."""
    lib = _library_or_404(library_key)
    order = _entries(body.order)
    try:
        await home.reorder(library_key, order)
    except PlexError as exc:
        raise HTTPException(502, str(exc)) from exc
    return await _view(lib)


@router.delete("/home/{library_key}", response_model=HomeView)
async def forget(library_key: str):
    """Plex keeps its order as it is; Programarr no longer keeps nor rotates it."""
    lib = _library_or_404(library_key)
    home.forget(library_key)
    return await _view(lib)


@router.post("/home/{library_key}/rotate", response_model=HomeView)
async def rotate(library_key: str):
    lib = _library_or_404(library_key)
    try:
        await home.rotate(library_key)
    except PlexError as exc:
        raise HTTPException(502, str(exc)) from exc
    return await _view(lib)


@router.put("/home/{library_key}/visibility", response_model=HomeView)
async def visibility(library_key: str, body: HubVisibility):
    """Where Plex shows a row: under Recommended, on the own Home, on friends' Home."""
    lib = _library_or_404(library_key)
    entry = _entries([body.entry])[0]
    try:
        await home.set_visibility(library_key, entry, body.recommended, body.home, body.shared)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except PlexError as exc:
        raise HTTPException(502, str(exc)) from exc
    return await _view(lib)


@router.put("/home/{library_key}/library", response_model=HomeView)
async def featured(library_key: str, body: FeaturedSave):
    """The collections kept here that come first in the library's Collections tab, in this order."""
    lib = _library_or_404(library_key)
    known = {row["id"] for row in db.get().query(
        "SELECT id FROM collections WHERE COALESCE(plex_library, library_key)=?", (library_key,))}
    unknown = [collection_id for collection_id in body.featured if collection_id not in known]
    if unknown:
        raise HTTPException(400, f"Collection {unknown[0]} is not in this library")
    home.save_featured(library_key, body.featured[:MAX_ROWS])
    try:
        await home.apply_featured(library_key)
    except PlexError as exc:
        raise HTTPException(502, f"Saved, but Plex did not take it: {exc}") from exc
    return await _view(lib)
