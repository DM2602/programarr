"""Plex' franchises: the collections Plex makes itself from TMDB's movie collections, with posters drawn here.

Each sync with Plex lists them in the selected movie libraries. A new franchise gets a proposal: a textless
poster from TMDB as background (the collection's or one of its movies'), the series' name and the label
(franchise_poster draws it). With automation on it goes to Plex right away, otherwise it waits under
Collections › Franchises for Apply. The franchises a library already has when Programarr first lists them
wait for Apply (or Apply all) even with automation on: only those Plex makes later are set by themselves.
A franchise whose poster was chosen or uploaded in Plex keeps it (Plex poster), and so does one whose poster
is changed in Plex later, until a poster from here is applied by hand.
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import shutil
import uuid
from collections import Counter, OrderedDict
from pathlib import Path

from PIL import Image

from .. import cache, config, db, imaging, jobs, notify, settings
from ..media import tmdb
from ..plex import TYPE_COLLECTION, Plex, PlexError, locked_fields, parse_guids
from ..posters import sources
from ..posters.sources.base import ImageRef, SourceError
from ..util import event
from . import franchise_poster as art

log = logging.getLogger("programarr.franchises")

FOLDER = "franchises"
PER_SYNC = 25  # franchises prepared per sync; the rest follow with the next one
PARTS = 24  # movies of a series whose posters are offered
BACKDROPS = 12
RETRY_SECONDS = 86400  # a franchise that failed is tried again by a sync after a day
TMDB_TTL = 7 * 86400
STATES = ("review", "applied", "plex", "failed")
_locks: dict[int, asyncio.Lock] = {}  # one change at a time per franchise
_draw_locks: dict[int, asyncio.Lock] = {}  # one drawing at a time per franchise (also for the pages)
_prepared: OrderedDict[str, Image.Image] = OrderedDict()  # backgrounds for previews, newest last


class FranchiseError(Exception):
    """The poster could not be made or set; the message is for the UI."""


def enabled() -> bool:
    return bool(settings.get("franchise_posters"))


def _lock(franchise_id: int) -> asyncio.Lock:
    return _locks.setdefault(franchise_id, asyncio.Lock())


# -- files ------------------------------------------------------------------------------------------

def folder(franchise_id: int) -> Path:
    return config.DATA_DIR / FOLDER / str(int(franchise_id))


def background_path(franchise_id: int) -> Path:
    return folder(franchise_id) / "background.jpg"


def poster_path(franchise_id: int) -> Path:
    return folder(franchise_id) / "poster.jpg"


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}")
    temporary.write_bytes(data)
    temporary.replace(path)


# -- rows -------------------------------------------------------------------------------------------

def get(franchise_id: int) -> dict | None:
    return db.get().one("SELECT * FROM franchises WHERE id=?", (franchise_id,))


def rows(in_plex: bool = True) -> list[dict]:
    sql = "SELECT * FROM franchises" + (" WHERE in_plex=1" if in_plex else "") + " ORDER BY title COLLATE NOCASE"
    return db.get().query(sql)


def update(franchise_id: int, values: dict) -> None:
    db.get().update("franchises", "id", franchise_id, values)


def label_for(library_key: str) -> str:
    """The word below the divider: the setting, else the one Plex appends to the library's franchise names."""
    chosen = " ".join(str(settings.get("franchise_label") or "").split())
    if chosen:
        return chosen
    names = [row["title"] for row in db.get().query(
        "SELECT title FROM franchises WHERE library_key=? AND in_plex=1", (library_key,))]
    return art.detect_label(names)


def detected_label() -> str:
    names = [row["title"] for row in db.get().query("SELECT title FROM franchises WHERE in_plex=1")]
    return art.detect_label(names)


def name_for(row: dict, label: str) -> str:
    """The name on the poster: typed by hand, else from Plex' name."""
    return row["poster_title"] or art.default_title(row["title"], label)


def stored_ref(row: dict) -> ImageRef | None:
    try:
        return ImageRef.from_dict(json.loads(row["background"])) if row.get("background") else None
    except (TypeError, ValueError):
        return None


def render_key(row: dict, label: str) -> str | None:
    ref = stored_ref(row)
    if ref is None:
        return None
    payload = json.dumps([art.VERSION, name_for(row, label), row["poster_size"], label, ref.source, ref.image_id],
                         ensure_ascii=False)
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()[:16]


def state(row: dict, label: str | None = None) -> str:
    """plex: the poster Plex shows stays; applied: the poster from here is in Plex; review: waits for Apply."""
    if row["mode"] == "plex":
        return "plex"
    if row["error"]:
        return "failed"
    key = render_key(row, label if label is not None else label_for(row["library_key"]))
    if key and row["applied_key"] == key and row["applied_to"] == row["plex_key"]:
        return "applied"
    return "review"


def counts() -> dict[str, int]:
    result = {name: 0 for name in STATES}
    labels: dict[str, str] = {}
    for row in rows():
        label = labels.setdefault(row["library_key"], label_for(row["library_key"]))
        result[state(row, label)] += 1
    return result


def review_count() -> int:
    return counts()["review"] if enabled() else 0


def automatic_allowed(row: dict) -> bool:
    """Automation may set this franchise's poster: Plex made it after Programarr first listed the library, or
    a poster from here was applied to it before."""
    return bool(row["applied_at"]) or not row["existing"]


# -- Plex -------------------------------------------------------------------------------------------

async def _kept_in_plex(plex: Plex, rating_key: str) -> bool:
    """A poster chosen or uploaded in Plex: the field is locked, or the poster shown is an upload."""
    meta = await plex.collection(rating_key)
    if meta and "thumb" in locked_fields(meta):
        return True
    try:
        posters = await plex.posters(rating_key)
    except PlexError:
        return False
    return any(poster["selected"] and poster["rating_key"].startswith("upload://") for poster in posters)


async def refresh(plex: Plex | None = None) -> list[dict]:
    """Bring the rows in line with Plex: new franchises, new keys and names, gone ones. A new franchise
    whose poster was chosen in Plex keeps it."""
    from ..posters import library as poster_library
    from .sync import automatic

    plex = plex or Plex.from_settings()
    database = db.get()
    now = db.now()
    existing = {(row["guid"], row["library_key"]): row for row in database.query("SELECT * FROM franchises")}
    seen: set[tuple[str, str]] = set()
    first_listed = dict(settings.get("franchise_libraries") or {})
    for lib in poster_library.libraries(enabled_only=True):
        if lib["type"] != "movie":
            continue
        collections = await plex.collections(lib["key"])
        first = lib["key"] not in first_listed  # what is there now was there before Programarr: Apply by hand
        if first:
            first_listed[lib["key"]] = now
            settings.set("franchise_libraries", first_listed)
        for meta in collections:
            if not automatic(meta) or not meta.get("ratingKey"):
                continue
            key = (str(meta["guid"]), lib["key"])
            if key in seen:
                continue
            seen.add(key)
            values = {"plex_key": str(meta["ratingKey"]), "title": meta.get("title") or "",
                      "plex_thumb": meta.get("thumb") or None, "item_count": int(meta.get("childCount") or 0),
                      "in_plex": 1, "seen_at": now}
            row = existing.get(key)
            if row is not None:
                database.update("franchises", "id", row["id"], values)
                continue
            mode = "plex" if await _kept_in_plex(plex, values["plex_key"]) else "auto"
            database.execute(
                "INSERT INTO franchises (guid, library_key, plex_key, title, plex_thumb, item_count, in_plex, mode, "
                "existing, created_at, seen_at) VALUES (?,?,?,?,?,?,1,?,?,?,?)",
                (key[0], lib["key"], values["plex_key"], values["title"], values["plex_thumb"], values["item_count"],
                 mode, int(first), now, now))
            event("info", "collections", f"New franchise in Plex: {values['title']}"
                  + (" (poster from Plex kept)" if mode == "plex" else ""))
    for key, row in existing.items():
        if key not in seen and row["in_plex"]:
            database.update("franchises", "id", row["id"], {"in_plex": 0})
    return rows()


async def _still_ours(plex: Plex, row: dict) -> bool:
    """Whether Plex still shows the poster from here: the same address, or the same image selected."""
    if row["plex_thumb"] and row["plex_thumb"] == row["applied_thumb"]:
        return True
    posters = await plex.posters(row["plex_key"])
    selected = next((poster for poster in posters if poster["selected"]), None)
    if selected is None or not row["applied_poster"]:
        return True  # cannot tell
    if selected["rating_key"] == row["applied_poster"]:
        update(row["id"], {"applied_thumb": row["plex_thumb"]})  # a new address for the same image
        return True
    return False


# -- TMDB -------------------------------------------------------------------------------------------

def _language() -> str:
    first = str(settings.get("tmdb_languages") or "").split(",")[0].strip()
    return first if len(first) == 2 and first.isalpha() else "en"


async def _tmdb(path: str, params: dict | None = None) -> dict:
    key = f"tmdb:{path}:{json.dumps(params or {}, sort_keys=True)}"
    data = cache.get(key)
    if data is None:
        data = await tmdb.get(path, params) or {}
        cache.put(key, data, TMDB_TTL)
    return data


async def _movie_ids(plex: Plex, row: dict) -> list[int]:
    """TMDB ids of the movies in the collection: from the synced titles, else from Plex."""
    children = await plex.collection_items(row["plex_key"], guids=True)
    keys = [str(child.get("ratingKey")) for child in children if child.get("ratingKey")]
    known = {}
    if keys:
        marks = ",".join("?" for _ in keys)
        known = {item["key"]: item["tmdb_id"] for item in db.get().query(
            f"SELECT key, tmdb_id FROM items WHERE key IN ({marks}) AND tmdb_id IS NOT NULL", keys)}
    ids = []
    for child in children:
        value = known.get(str(child.get("ratingKey"))) or parse_guids(child)["tmdb"]
        if value and str(value).isdigit() and int(value) not in ids:
            ids.append(int(value))
    return ids


async def collection_id(row: dict, plex: Plex | None = None) -> int:
    """The TMDB collection the franchise comes from, by its movies."""
    if not tmdb.configured():
        raise FranchiseError("No TMDB key set (Settings › Sources)")
    plex = plex or Plex.from_settings()
    votes: Counter[int] = Counter()
    for movie_id in (await _movie_ids(plex, row))[:6]:
        data = await _tmdb(f"/movie/{movie_id}")
        found = (data.get("belongs_to_collection") or {}).get("id")
        if found:
            votes[int(found)] += 1
    if not votes:
        raise FranchiseError("TMDB has no collection for these movies")
    return votes.most_common(1)[0][0]


def _image_ref(entry: dict, label: str, backdrop: bool = False) -> ImageRef | None:
    path = entry.get("file_path")
    if not path:
        return None
    base = (settings.get("tmdb_image") or "https://image.tmdb.org/t/p").rstrip("/")
    return ImageRef(source="tmdb", image_id=path, kind="collection", url=f"{base}/original{path}",
                    thumb_url=f"{base}/{'w780' if backdrop else 'w342'}{path}", language="textless",
                    width=entry.get("width"), height=entry.get("height"), likes=entry.get("vote_count"),
                    label=label, extra={"vote": entry.get("vote_average") or 0, "backdrop": backdrop})


def _rank(ref: ImageRef) -> tuple:
    return ((ref.width or 0) >= 1000, ref.extra.get("vote") or 0, ref.likes or 0, ref.width or 0)


def _textless(data: dict, label: str, kind: str = "posters") -> list[ImageRef]:
    found = []
    for entry in data.get(kind) or []:
        if entry.get("iso_639_1") not in (None, "", "xx"):
            continue
        ref = _image_ref(entry, label, backdrop=kind == "backdrops")
        if ref is not None:
            found.append(ref)
    return sorted(found, key=_rank, reverse=True)


async def backgrounds(row: dict) -> list[dict]:
    """Textless posters on TMDB: the collection's, then each movie's by release; the collection's backdrops
    (cut to the middle) last. Groups of {key, title, year, images}."""
    if not row["tmdb_id"]:
        raise FranchiseError("The TMDB collection is not known yet")
    collection_key = int(row["tmdb_id"])
    info = await _tmdb(f"/collection/{collection_key}", {"language": _language()})
    images = await _tmdb(f"/collection/{collection_key}/images")
    groups = [{"key": "collection", "title": "Collection", "year": None,
               "images": _textless(images, info.get("name") or row["title"])}]
    parts = sorted((part for part in info.get("parts") or [] if part.get("id")),
                   key=lambda part: part.get("release_date") or "9999")[:PARTS]
    found = await asyncio.gather(*(_tmdb(f"/movie/{int(part['id'])}/images") for part in parts),
                                 return_exceptions=True)
    for part, data in zip(parts, found):
        if isinstance(data, BaseException):
            log.info("TMDB images for movie %s: %s", part.get("id"), data)
            continue
        year = tmdb.year_of(part.get("release_date"))
        title = part.get("title") or part.get("original_title") or ""
        groups.append({"key": f"movie-{part['id']}", "title": title, "year": year,
                       "images": _textless(data, f"{title} ({year})" if year else title)})
    groups.append({"key": "backdrops", "title": "Backdrops", "year": None,
                   "images": _textless(images, "Backdrop", "backdrops")[:BACKDROPS]})
    return [group for group in groups if group["images"]]


def proposal(groups: list[dict]) -> ImageRef | None:
    """The best rated textless poster (large ones first; the collection's before its movies' on a tie);
    a backdrop only if there is no textless poster at all."""
    posters = [(index, ref) for index, group in enumerate(groups) if group["key"] != "backdrops"
               for ref in group["images"]]
    if posters:
        return max(posters, key=lambda pair: (*_rank(pair[1]), -pair[0]))[1]
    backdrops = next((group["images"] for group in groups if group["key"] == "backdrops"), [])
    return backdrops[0] if backdrops else None


# -- backgrounds and drawing ------------------------------------------------------------------------

def _prepare(data: bytes) -> bytes:
    image = art.background(data)
    out = io.BytesIO()
    image.save(out, "JPEG", quality=95, subsampling=0)
    return out.getvalue()


async def _fetch_background(ref: ImageRef) -> bytes:
    """The background filled into 1000 × 1500, as JPEG; kept a while in the image cache."""
    key = f"franchise-bg:{ref.source}:{ref.image_id}"
    data = cache.image_get(key)
    if data is None:
        try:
            raw, _ = await sources.fetch(ref)
            data = await asyncio.to_thread(_prepare, raw)
        except (SourceError, imaging.ImageError) as exc:
            raise FranchiseError(str(exc)) from exc
        cache.image_put(key, data)
    return data


def _image(data: bytes) -> Image.Image:
    image = Image.open(io.BytesIO(data))
    image.load()
    return image.convert("RGB")


async def background_image(ref: ImageRef) -> Image.Image:
    key = f"{ref.source}:{ref.image_id}"
    if key in _prepared:
        _prepared.move_to_end(key)
        return _prepared[key]
    image = await asyncio.to_thread(_image, await _fetch_background(ref))
    _prepared[key] = image
    while len(_prepared) > 6:
        _prepared.popitem(last=False)
    return image


async def _store_background(row: dict, ref: ImageRef, auto: bool) -> dict:
    data = await _fetch_background(ref)
    await asyncio.to_thread(_write, background_path(row["id"]), data)
    values = {"background": json.dumps(ref.to_dict(), ensure_ascii=False), "background_auto": int(auto)}
    update(row["id"], values)
    return {**row, **values}


async def prepare(row: dict, plex: Plex | None = None, again: bool = False) -> dict:
    """The TMDB collection and a background: the proposal, or the one chosen before if its copy is gone."""
    plex = plex or Plex.from_settings()
    try:
        if not row["tmdb_id"]:
            found = await collection_id(row, plex)
            update(row["id"], {"tmdb_id": found})
            row = {**row, "tmdb_id": found}
        chosen = stored_ref(row)
        if chosen is not None and not again and background_path(row["id"]).exists():
            return row
        if chosen is not None and not again and not row["background_auto"]:
            return await _store_background(row, chosen, auto=False)
        best = proposal(await backgrounds(row))
        if best is None:
            raise FranchiseError("No textless poster on TMDB: choose a background")
        return await _store_background(row, best, auto=True)
    except tmdb.TmdbError as exc:
        raise FranchiseError(str(exc)) from exc


def _draw(row: dict, label: str) -> bytes:
    base = _image(background_path(row["id"]).read_bytes())
    layout = art.layout(name_for(row, label), row["poster_size"])
    return art.render(base, layout, label, stamp={"franchise": row["guid"], "at": db.now()})


async def render(row: dict) -> bytes:
    """The poster from the stored background, drawn again when something changed."""
    async with _draw_locks.setdefault(row["id"], asyncio.Lock()):
        row = get(row["id"]) or row  # the settings as they are now
        label = label_for(row["library_key"])
        key = render_key(row, label)
        path = poster_path(row["id"])
        if key and row["render_key"] == key and path.exists():
            return path.read_bytes()
        if not background_path(row["id"]).exists():
            raise FranchiseError("No background yet")
        data = await asyncio.to_thread(_draw, row, label)
        await asyncio.to_thread(_write, path, data)
        update(row["id"], {"render_key": key})
        return data


async def preview(row: dict, title: str | None, size: int | None, ref: ImageRef | None) -> bytes:
    """A poster with other settings, not kept: for the editor."""
    label = label_for(row["library_key"])
    stored = stored_ref(row)
    if ref is None or (stored and (ref.source, ref.image_id) == (stored.source, stored.image_id)
                       and background_path(row["id"]).exists()):
        if not background_path(row["id"]).exists():
            raise FranchiseError("No background yet")
        base = await asyncio.to_thread(_image, background_path(row["id"]).read_bytes())
    else:
        base = await background_image(ref)
    if size:
        size = max(art.MIN_SIZE, min(int(size), art.TITLE_SIZE))
    layout = art.layout(title or art.default_title(row["title"], label), size)
    return await asyncio.to_thread(art.render, base, layout, label)


# -- applying ---------------------------------------------------------------------------------------

async def _upload(row: dict, plex: Plex, automatic: bool) -> dict:
    if not row["in_plex"] or not row["plex_key"]:
        raise FranchiseError("Not in Plex")
    if row["mode"] != "auto":
        update(row["id"], {"mode": "auto"})
        row = {**row, "mode": "auto"}
    row = await prepare(row, plex)
    data = await render(row)  # with the settings as they are now
    row = get(row["id"]) or row
    try:
        await plex.upload_poster(row["plex_key"], data, "image/jpeg")
        await plex.lock(row["library_key"], TYPE_COLLECTION, row["plex_key"], "thumb")
        meta = await plex.collection(row["plex_key"]) or {}
        posters = await plex.posters(row["plex_key"])
    except PlexError as exc:
        raise FranchiseError(str(exc)) from exc
    selected = next((poster["rating_key"] for poster in posters if poster["selected"]), None)
    values = {"applied_key": row["render_key"], "applied_to": row["plex_key"], "applied_poster": selected,
              "applied_thumb": meta.get("thumb"), "plex_thumb": meta.get("thumb"), "applied_at": db.now(),
              "error": None}
    update(row["id"], values)
    name = art.default_title(row["title"], label_for(row["library_key"]))
    event("info", "collections", f"Franchise poster set: {name}")
    if automatic:
        await notify.send("franchise", f"Poster for {name}", row["title"], image=data,
                          path=f"/collections/franchises/{row['id']}")
    return {**row, **values}


async def apply(franchise_id: int) -> dict:
    """The poster from here into Plex (also for a franchise that kept Plex' poster so far)."""
    async with _lock(franchise_id):
        row = get(franchise_id)
        if row is None:
            return {"ok": False, "message": "Franchise not found"}
        try:
            await _upload(row, Plex.from_settings(), automatic=False)
        except FranchiseError as exc:
            update(franchise_id, {"error": str(exc)})
            raise
    return {"ok": True, "message": "Poster set"}


def clean_title(text: str | None) -> str | None:
    lines = [" ".join(line.split()) for line in str(text or "").replace("\r", "").split("\n")]
    while lines and not lines[-1]:
        lines.pop()
    while lines and not lines[0]:
        lines.pop(0)
    cleaned = "\n".join(line for line in lines if line)[:200]
    return cleaned or None


async def save(franchise_id: int, title: str | None, size: int | None, background: dict | None,
               proposed: bool) -> dict:
    """Name, size and background from the editor, then the poster into Plex."""
    async with _lock(franchise_id):
        row = get(franchise_id)
        if row is None:
            return {"ok": False, "message": "Franchise not found"}
        label = label_for(row["library_key"])
        typed = clean_title(title)
        if typed and "\n" not in typed and typed.casefold() == art.default_title(row["title"], label).casefold():
            typed = None  # the name from Plex: follows a rename there
        values = {"poster_title": typed, "poster_size": int(size) if size else None, "mode": "auto", "error": None}
        update(franchise_id, values)
        row = {**row, **values}
        try:
            if background:
                row = await _store_background(row, ImageRef.from_dict(background), auto=False)
            elif proposed:
                row = await prepare(row, again=True)
            await _upload(row, Plex.from_settings(), automatic=False)
        except FranchiseError as exc:
            update(franchise_id, {"error": str(exc)})
            raise
    return {"ok": True, "message": "Poster set"}


def keep_plex(franchise_id: int) -> bool:
    """Leave the poster Plex shows; a poster from here comes only with Apply."""
    if get(franchise_id) is None:
        return False
    update(franchise_id, {"mode": "plex", "error": None})
    return True


async def apply_all() -> dict:
    """Every franchise waiting for Apply."""
    waiting = [row for row in rows() if state(row) == "review"]
    plex = Plex.from_settings()
    done, failed = 0, []
    for index, row in enumerate(waiting):
        jobs.progress(index, len(waiting), "Setting posters…")
        async with _lock(row["id"]):
            try:
                await _upload(get(row["id"]) or row, plex, automatic=False)
                done += 1
            except FranchiseError as exc:
                update(row["id"], {"error": str(exc)})
                failed.append(f"{row['title']}: {exc}")
    return {"ok": not failed, "applied": done, "failed": len(failed), "message": failed[0] if failed else None}


# -- after a sync -----------------------------------------------------------------------------------

async def sync() -> dict:
    """New franchises get a proposal; with automation on it goes to Plex. A poster changed in Plex stays."""
    result = {"franchises": 0, "prepared": 0, "applied": 0, "kept": 0, "failed": 0}
    plex = Plex.from_settings()
    if not enabled() or not plex.configured:
        return result
    current = await refresh(plex)
    result["franchises"] = len(current)
    automation = bool(settings.get("automation"))
    now = db.now()
    budget = PER_SYNC
    labels: dict[str, str] = {}
    for row in current:
        if row["mode"] != "auto":
            continue
        label = labels.setdefault(row["library_key"], label_for(row["library_key"]))
        if row["applied_to"] == row["plex_key"] and row["applied_key"]:
            try:
                if not await _still_ours(plex, row):
                    update(row["id"], {"mode": "plex"})
                    event("info", "collections", f"{row['title']}: poster changed in Plex, kept")
                    result["kept"] += 1
                    continue
            except PlexError:
                continue
        status = state(row, label)
        if status == "applied":
            continue
        if status == "failed" and (row["tried_at"] or 0) > now - RETRY_SECONDS:
            continue
        automatic = automation and automatic_allowed(row)
        drawn = row["render_key"] and row["render_key"] == render_key(row, label) and poster_path(row["id"]).exists()
        if drawn and not automatic:
            continue
        if budget <= 0:
            break
        budget -= 1
        update(row["id"], {"tried_at": now})
        async with _lock(row["id"]):
            fresh = get(row["id"]) or row
            try:
                if automatic:
                    await _upload(fresh, plex, automatic=True)
                    result["applied"] += 1
                else:
                    fresh = await prepare(fresh, plex)
                    await render(fresh)
                    update(row["id"], {"error": None})
                    result["prepared"] += 1
            except FranchiseError as exc:
                update(row["id"], {"error": str(exc)})
                event("warning", "collections", f"{row['title']}: {exc}")
                result["failed"] += 1
    return result


def remove_files(franchise_id: int) -> None:
    shutil.rmtree(folder(franchise_id), ignore_errors=True)
