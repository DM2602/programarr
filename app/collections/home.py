"""Home and Recommended (phase 4b): the order of a library's rows, which of them rotate, where each is
shown, and which collections come first in the library's Collections tab.

Plex keeps one order per library for Home and its Recommended tab (Manage Recommendations). On Home,
Continue Watching comes first, then each library's rows on Home, library by library in the order the
libraries are pinned (favorited, in the new apps) in the app. Once an order is saved here, Programarr
keeps it: after a save, a rotation or a flow run it reads Plex' list again and moves only what is out of
place. Rows Plex lists but the saved order lacks (a new collection, a new row from Plex) stay behind the
row they follow in Plex. Rows only ever move behind another row, never to the front (reportedly that can
put a row above Continue Watching): for a new first row, the rows before it move behind it. Rotation
shuffles the rows that are not pinned and shown somewhere.

Collections kept here can have dates and weekdays: outside them Plex shows them nowhere, the collection
stays in the library. Their place in the Collections tab comes from the sort title ('!01 Name').
"""
from __future__ import annotations

import logging
import random
import time
from datetime import date, datetime, timedelta

from .. import db, jobs
from ..flows import schedule as schedules
from ..plex import Plex, PlexError
from ..util import event
from . import store, sync

log = logging.getLogger("programarr")

COLLECTION_PREFIX = "custom.collection."
CHECK_SECONDS = 15 * 60  # dates and weekdays: checked every 15 minutes


# -- rows -------------------------------------------------------------------------------------------------

def collection_entry(collection_id: int) -> str:
    return f"collection:{collection_id}"


def hub_entry(identifier: str) -> str:
    return f"hub:{identifier}"


def _rating_key(identifier: str) -> str | None:
    """The collection's key in a row like custom.collection.1.1234."""
    if not identifier.startswith(COLLECTION_PREFIX):
        return None
    return identifier.rsplit(".", 1)[-1]


def _own(library_key: str) -> dict[str, dict]:
    """Collections kept here that are in Plex, by their row in Manage Recommendations."""
    rows = db.get().query("SELECT * FROM collections WHERE plex_key IS NOT NULL "
                          "AND COALESCE(plex_library, library_key)=?", (library_key,))
    return {f"{COLLECTION_PREFIX}{library_key}.{row['plex_key']}": row for row in rows}


def _identifier(entry: str, library_key: str, own: dict[str, dict]) -> str | None:
    kind, _, value = entry.partition(":")
    if kind == "hub":
        return value or None
    if kind == "collection" and value.isdigit():
        return next((identifier for identifier, row in own.items() if row["id"] == int(value)), None)
    return None


def _entry(identifier: str, own: dict[str, dict]) -> str:
    row = own.get(identifier)
    return collection_entry(row["id"]) if row else hub_entry(identifier)


def stored(library_key: str, context: str = "home") -> list[dict]:
    return db.get().query("SELECT * FROM hub_order WHERE library_key=? AND context=? ORDER BY position",
                          (library_key, context))


def settings_of(library_key: str) -> dict:
    row = db.get().one("SELECT * FROM hub_libraries WHERE library_key=?", (library_key,))
    return row or {"library_key": library_key, "rotation": None, "next_rotation_at": None, "rotated_at": None,
                   "applied_at": None, "error": None}


def _set_library(library_key: str, values: dict) -> None:
    database = db.get()
    database.execute("INSERT OR IGNORE INTO hub_libraries (library_key) VALUES (?)", (library_key,))
    database.update("hub_libraries", "library_key", library_key, values)


# -- order ------------------------------------------------------------------------------------------------

def target_order(current: list[str], desired: list[str]) -> list[str]:
    """The order to write: the saved one, with rows it lacks behind the row they follow in Plex now."""
    if not current:
        return []
    listed = set(current)
    result = [identifier for identifier in dict.fromkeys(desired) if identifier in listed]
    placed = set(result)
    for index, identifier in enumerate(current):
        if identifier in placed:
            continue
        anchor = next((current[before] for before in range(index - 1, -1, -1) if current[before] in placed), None)
        result.insert(result.index(anchor) + 1 if anchor else 0, identifier)
        placed.add(identifier)
    return result


def plan_moves(current: list[str], target: list[str]) -> list[tuple[str, str]]:
    """As few moves as possible, each one behind another row, never to the front: the new first row stays
    where it is, the rows before it move behind it, and of the rows after it the longest run already in
    order stays."""
    if not target or current == target:
        return []
    where = {identifier: index for index, identifier in enumerate(current)}
    first = where.get(target[0], -1)
    later = [identifier for identifier in target[1:] if where.get(identifier, -1) > first]
    stable = sync._stable(later, current) | {target[0]}
    return [(identifier, target[index - 1]) for index, identifier in enumerate(target)
            if index and identifier not in stable]


def _order(library_key: str, hubs: list[dict], own: dict[str, dict], rows: list[dict]) -> list[str]:
    """Plex' rows in the order Programarr keeps (Plex' own order if none is saved)."""
    current = [hub["identifier"] for hub in hubs]
    if not rows:
        return current
    desired = [_identifier(row["entry"], library_key, own) for row in rows]
    return target_order(current, [identifier for identifier in desired if identifier])


async def apply(library_key: str, plex: Plex | None = None) -> dict:
    """Bring Plex' order in line with the saved one. Nothing is saved: Plex' order stays as it is."""
    rows = stored(library_key)
    if not rows:
        return {"ok": True, "moves": 0}
    plex = plex or Plex.from_settings()
    try:
        hubs = await plex.managed_hubs(library_key)
        current = [hub["identifier"] for hub in hubs]
        target = _order(library_key, hubs, _own(library_key), rows)
        moves = plan_moves(current, target)
        for identifier, after in moves:
            await plex.move_hub(library_key, identifier, after)
        error = None
        if moves and [hub["identifier"] for hub in await plex.managed_hubs(library_key)] != target:
            error = "Plex kept a different order"
    except PlexError as exc:
        _set_library(library_key, {"error": str(exc)})
        raise
    _set_library(library_key, {"applied_at": db.now(), "error": error})
    if error:
        log.warning("Home order of library %s: %s", library_key, error)
    return {"ok": error is None, "moves": len(moves), "message": error}


def save(library_key: str, entries: list[str], pinned: set[str]) -> None:
    """A new order for Home and Recommended; the rows' pins come with it. Saved rows that are not among the entries
    were not listed by Plex this time: they keep their place and their pin."""
    database = db.get()
    before = {row["entry"]: bool(row["pinned"]) for row in stored(library_key)}
    listed = set(entries)
    order = target_order([*before, *(entry for entry in entries if entry not in before)], entries)
    pinned = pinned | {entry for entry, pin in before.items() if pin and entry not in listed}
    with database.transaction() as conn:
        conn.execute("DELETE FROM hub_order WHERE library_key=? AND context='home'", (library_key,))
        conn.executemany(
            "INSERT INTO hub_order (library_key, context, entry, position, pinned) VALUES (?, 'home', ?, ?, ?)",
            [(library_key, entry, index, int(entry in pinned)) for index, entry in enumerate(order)])


def fill_slots(order: list[str], entries: list[str]) -> list[str]:
    """Some rows in a new order among themselves (the rows on Home, say): they take the places they had
    between them, every other row keeps its place."""
    listed = set(order)
    wanted = [entry for entry in dict.fromkeys(entries) if entry in listed]
    chosen = set(wanted)
    result = order[:]
    slots = [index for index, entry in enumerate(order) if entry in chosen]
    for index, entry in zip(slots, wanted, strict=True):
        result[index] = entry
    return result


async def reorder(library_key: str, entries: list[str]) -> dict:
    """A new order for some of the library's rows; the others keep their places, the pins stay. The order
    is kept from then on, as after a save."""
    plex = Plex.from_settings()
    hubs = await plex.managed_hubs(library_key)
    own = _own(library_key)
    rows = stored(library_key)
    order = [_entry(identifier, own) for identifier in _order(library_key, hubs, own, rows)]
    pins = _pins(rows)
    result = fill_slots(order, entries)
    save(library_key, result, {entry for entry in result if pins.get(entry, default_pinned(entry))})
    return await apply(library_key, plex)


def set_rotation(library_key: str, rotation: str | None, now: float | None = None) -> None:
    """How often the order rotates (like a flow's schedule); None = never. Raises ScheduleError."""
    value = schedules.normalise(rotation)
    current = settings_of(library_key)
    if value == current["rotation"] and (value is None or current["next_rotation_at"]):
        return
    when = now if now is not None else time.time()
    _set_library(library_key, {"rotation": value, "next_rotation_at": schedules.next_run(value, when)})


def forget(library_key: str) -> None:
    """Plex' order stays as it is now; Programarr no longer keeps it nor rotates it."""
    db.get().execute("DELETE FROM hub_order WHERE library_key=? AND context='home'", (library_key,))
    _set_library(library_key, {"rotation": None, "next_rotation_at": None, "error": None})


def _shown(hub: dict, own: dict[str, dict]) -> bool:
    row = own.get(hub["identifier"])
    if row:
        return any(store.visibility(row))
    return any(flag(hub.get(name)) for name in ("promotedToRecommended", "promotedToOwnHome", "promotedToSharedHome"))


def flag(value) -> bool:
    """Plex' flags come as true/false in JSON, as 1/0 in older answers."""
    return value is True or str(value).strip().lower() in ("1", "true")


def _pins(rows: list[dict]) -> dict[str, bool]:
    return {row["entry"]: bool(row["pinned"]) for row in rows}


def default_pinned(entry: str) -> bool:
    """Before an order is saved here: Plex' own rows stay in their place, collections rotate."""
    return entry.startswith("hub:") and _rating_key(entry[4:]) is None


async def rotate(library_key: str, now: float | None = None) -> dict:
    """Shuffle the rows that are shown somewhere and not pinned; the others keep their place."""
    plex = Plex.from_settings()
    hubs = await plex.managed_hubs(library_key)
    own = _own(library_key)
    rows = stored(library_key)
    order = _order(library_key, hubs, own, rows)
    pins = _pins(rows)
    by_identifier = {hub["identifier"]: hub for hub in hubs}
    entries = [_entry(identifier, own) for identifier in order]
    slots = [index for index, identifier in enumerate(order)
             if not pins.get(entries[index], default_pinned(entries[index])) and _shown(by_identifier[identifier], own)]
    moving = [entries[index] for index in slots]
    shuffled = moving[:]
    random.shuffle(shuffled)
    if len(moving) > 1 and shuffled == moving:
        shuffled = moving[1:] + moving[:1]
    for index, entry in zip(slots, shuffled, strict=True):
        entries[index] = entry
    pinned = {entry for entry in entries if pins.get(entry, default_pinned(entry))}
    save(library_key, entries, pinned)
    result = await apply(library_key, plex)
    when = now if now is not None else time.time()
    rotation = settings_of(library_key)["rotation"]
    _set_library(library_key, {"rotated_at": int(when), "next_rotation_at": schedules.next_run(rotation, when)})
    return {**result, "rotated": len(moving)}


def rotations_due(now: float) -> list[str]:
    return [row["library_key"] for row in db.get().query(
        "SELECT library_key FROM hub_libraries WHERE rotation IS NOT NULL AND next_rotation_at<=?", (int(now),))]


async def rotate_due() -> dict:
    """The scheduled rotations: each library whose time has come."""
    now = time.time()
    done, failed = 0, []
    for library_key in rotations_due(now):
        try:
            await rotate(library_key, now)
            done += 1
        except PlexError as exc:
            # Next try at the next scheduled time, not every 30 seconds.
            rotation = settings_of(library_key)["rotation"]
            _set_library(library_key, {"error": str(exc), "next_rotation_at": schedules.next_run(rotation, now)})
            failed.append(str(exc))
    message = f"Order rotated in {done} {'library' if done == 1 else 'libraries'}"
    return {"ok": not failed, "message": message if not failed else f"{message}, failed: {failed[0]}"}


async def after_run(library_keys: set[str]) -> None:
    """After a flow run: new collections are in Plex' list now, recreated ones under a new key."""
    for library_key in library_keys:
        if stored(library_key):
            try:
                await apply(library_key)
            except PlexError as exc:
                log.warning("Home order of library %s: %s", library_key, exc)


# -- where rows are shown -----------------------------------------------------------------------------------

async def set_visibility(library_key: str, entry: str, recommended: bool, home: bool, shared: bool) -> None:
    """Recommended, own Home and friends' Home for a row. A collection kept here keeps the flags (dates and
    weekdays still apply); other rows are changed in Plex only."""
    kind, _, value = entry.partition(":")
    if kind == "collection":
        collection = store.get(int(value)) if value.isdigit() else None
        if collection is None:
            raise LookupError("Collection not found")
        rollback = {
            "show_recommended": collection.get("show_recommended"),
            "show_home": collection.get("show_home"),
            "show_shared": collection.get("show_shared"),
        }
        store.update(collection["id"], {"show_recommended": int(recommended), "show_home": int(home),
                                        "show_shared": int(shared)})
        try:
            await sync.apply_visibility(collection["id"])
        except PlexError as exc:
            if exc.status == 501:
                store.update(collection["id"], rollback)
            raise
        if stored(library_key) and (recommended or home or shared):
            await apply(library_key)
        return
    if kind != "hub" or not value:
        raise LookupError("Unknown row")
    plex = Plex.from_settings()
    rating_key = _rating_key(value)
    if rating_key:
        await plex.set_visibility(library_key, rating_key, recommended, home, shared)  # adds it if not listed
    else:
        await plex.update_hub(library_key, value, recommended, home, shared)
    if stored(library_key) and (recommended or home or shared):
        await apply(library_key, plex)  # a row Plex just added goes where the saved order wants it


# -- dates and weekdays ---------------------------------------------------------------------------------------

def next_change(collection: dict, today: date) -> date | None:
    """The next day the collection is shown or hidden again, within a year."""
    dates, days = store.dates_of(collection), store.days_of(collection)
    if not dates and not days:
        return None
    state = store.active_on(dates, days, today)
    for offset in range(1, 367):
        day = today + timedelta(days=offset)
        if store.active_on(dates, days, day) != state:
            return day
    return None


def check_schedules(now: float | None = None) -> list[int]:
    """Collections whose dates or weekdays switched them on or off since the last check, plus those whose
    flags did not reach Plex last time. Updates their state."""
    today = datetime.fromtimestamp(now if now is not None else time.time()).date()  # noqa: DTZ006 - container time
    database = db.get()
    changed = []
    for row in database.query("SELECT * FROM collections"):
        active = int(store.active_on(store.dates_of(row), store.days_of(row), today))
        if active != row["active"]:
            database.execute("UPDATE collections SET active=? WHERE id=?", (active, row["id"]))
            row["active"] = active
            changed.append(row["id"])
        elif row["plex_key"] and row["visibility_applied"] and row["visibility_applied"] != store.visibility_text(row):
            changed.append(row["id"])
    return changed


async def apply_schedules(collection_ids: list[int]) -> dict:
    """Plex follows the dates; a collection Plex refuses is tried again with the next check."""
    shown, hidden, failed = 0, 0, []
    for collection_id in collection_ids:
        collection = store.get(collection_id)
        if collection is None:
            continue
        try:
            await sync.apply_visibility(collection_id)
        except PlexError as exc:
            name = collection["title"] or collection["name_template"]
            failed.append(f"{name}: {exc}")
            event("error", "collections", f"Show or hide by date: {name}: {exc}")
            continue
        if collection["active"]:
            shown += 1
        else:
            hidden += 1
    message = f"{shown} shown, {hidden} hidden by their dates"
    if failed:
        message += f", {len(failed)} failed: {failed[0]}"
    return {"ok": not failed, "failed": len(failed), "message": message}


def tick(now: float) -> None:
    """From the scheduler (every 30 seconds): rotations that are due, dates and weekdays every 15 minutes."""
    from .. import settings

    if rotations_due(now):
        jobs.runner.submit("home_rotate", "Rotate Home order", rotate_due, dedupe=True)
    if now - (settings.get("last_schedule_check") or 0) < CHECK_SECONDS:
        return
    settings.set("last_schedule_check", int(now))
    changed = check_schedules(now)
    if changed:
        jobs.runner.submit("collection_schedules", "Show and hide collections by date", apply_schedules, changed,
                           dedupe=True)


# -- the library's Collections tab -------------------------------------------------------------------------

def save_featured(library_key: str, collection_ids: list[int]) -> None:
    database = db.get()
    with database.transaction() as conn:
        conn.execute("DELETE FROM hub_order WHERE library_key=? AND context='library'", (library_key,))
        conn.executemany(
            "INSERT INTO hub_order (library_key, context, entry, position) VALUES (?, 'library', ?, ?)",
            [(library_key, collection_entry(collection_id), index)
             for index, collection_id in enumerate(dict.fromkeys(collection_ids))])


async def apply_featured(library_key: str) -> int:
    """Sort titles for the library's collections kept here: featured ones first, the others Plex' own."""
    rows = db.get().query("SELECT id FROM collections WHERE plex_key IS NOT NULL "
                          "AND COALESCE(plex_library, library_key)=?", (library_key,))
    written = 0
    for row in rows:
        written += await sync.apply_sort_title(row["id"])
    return written
