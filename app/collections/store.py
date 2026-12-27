"""Collections in the database: one row per collection output of a flow, its titles and the queue.

The flow's node holds what goes in (library, name, mirror or append, order); the row keeps what Plex
shows (visibility, poster) and the state in Plex. Removing the node or its flow leaves the collection in
Plex and marks the row as no longer in a flow.
"""
from __future__ import annotations

import json
import re
import time
from datetime import date, datetime

from .. import db, settings

NODE_TYPE = "collection"
SYNC_MODES = ("mirror", "append")
ORDERS = ("list", "release", "alpha")
PLACEHOLDERS = ("list", "month", "year")
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December")
_TEMPLATE = re.compile(r"\{([^{}]*)\}")


class TemplateError(ValueError):
    """A collection name with an unknown placeholder; the message is for the form."""


def check_template(template: str) -> str:
    text = " ".join(str(template or "").split())[:120]
    if not text:
        raise TemplateError("Name the collection")
    unknown = [name for name in _TEMPLATE.findall(text) if name not in PLACEHOLDERS]
    if unknown:
        raise TemplateError(f"Unknown placeholder {{{unknown[0]}}}: use {{list}}, {{month}} or {{year}}")
    return text


def resolve(template: str, list_name: str | None, now: float | None = None, values: dict | None = None) -> str:
    """The collection's title: {list} is the source's name, {month} and {year} today's date unless the
    source has its own (an award source: the year of its ceremony)."""
    when = datetime.fromtimestamp(now if now is not None else time.time())
    values = {"list": list_name or "", "month": MONTHS[when.month - 1], "year": str(when.year),
              **{key: str(value) for key, value in (values or {}).items() if value}}
    title = _TEMPLATE.sub(lambda match: values.get(match.group(1), match.group(0)), template)
    return " ".join(title.split()) or " ".join(_TEMPLATE.sub("", template).split()) or "Collection"


def queue_days() -> int:
    return max(0, int(settings.get("queue_days") or 0))


# -- definitions -------------------------------------------------------------------------------------

def sync_definitions(flow_id: int, graph: dict) -> None:
    """Rows for the flow's collection outputs. New nodes get a row, settings follow the node; a removed
    node leaves its collection in Plex."""
    with db.get().transaction() as conn:
        write_definitions(conn, flow_id, graph)


def write_definitions(conn, flow_id: int, graph: dict) -> None:
    """sync_definitions inside a transaction of the caller (the flow saved in the same one)."""
    from ..flows.nodes import ConfigError, TYPES  # the node types import this module

    node_type = TYPES.get(NODE_TYPE)
    database = db.get()
    wanted: dict[str, dict] = {}
    for node in graph.get("nodes") or []:
        if node.get("type") != NODE_TYPE or node_type is None:
            continue
        try:
            config = node_type.clean(node.get("config") or {})
        except ConfigError:
            continue  # not set up yet: no collection until it is
        wanted[str(node["id"])] = {
            "library_key": config["library"],
            "name_template": config["name"],
            "sync_mode": config["sync"],
            "item_order": config["order"],
            "max_items": int(config.get("limit") or 0),
            "in_flow": 1,
        }
    existing = {row["node_id"]: row for row in database.query("SELECT * FROM collections WHERE flow_id=?", (flow_id,))}
    now = db.now()
    for node_id, values in wanted.items():
        if node_id in existing:
            sets = ", ".join(f"{column}=?" for column in values)
            conn.execute(f"UPDATE collections SET {sets} WHERE id=?", [*values.values(), existing[node_id]["id"]])
        else:
            columns = ["flow_id", "node_id", "created_at", *values]
            conn.execute(f"INSERT INTO collections ({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)})",
                         [flow_id, node_id, now, *values.values()])
    for node_id, row in existing.items():
        if node_id not in wanted and row["in_flow"]:
            conn.execute("UPDATE collections SET in_flow=0 WHERE id=?", (row["id"],))


def conflicts(flow_id: int, graph: dict) -> list[str]:
    """Collections of this flow that a live flow keeps already: same library and name. Both would write
    the same collection in Plex, e.g. after cloning a flow."""
    from ..flows.nodes import ConfigError, TYPES

    node_type = TYPES.get(NODE_TYPE)
    others = db.get().query(
        "SELECT c.library_key, c.name_template, c.title, f.name AS flow_name FROM collections c "
        "JOIN flows f ON f.id=c.flow_id WHERE c.flow_id<>? AND c.in_flow=1 AND f.dry_run=0", (flow_id,))
    found: list[str] = []
    for node in graph.get("nodes") or []:
        if node.get("type") != NODE_TYPE or node_type is None:
            continue
        try:
            config = node_type.clean(node.get("config") or {})
        except ConfigError:
            continue
        name = config["name"]
        for other in others:
            if other["library_key"] != config["library"]:
                continue
            same = other["name_template"] == name or (
                "{" not in name and (other["title"] or "").casefold() == " ".join(name.split()).casefold())
            if same:
                title = other["title"] or resolve(other["name_template"], None)
                found.append(f"The flow «{other['flow_name']}» keeps the collection «{title}» in this library")
                break
    return found


# -- reading -----------------------------------------------------------------------------------------

def get(collection_id: int) -> dict | None:
    return db.get().one("SELECT * FROM collections WHERE id=?", (collection_id,))


def for_node(flow_id: int, node_id: str) -> dict | None:
    return db.get().one("SELECT * FROM collections WHERE flow_id=? AND node_id=?", (flow_id, node_id))


def all_rows() -> list[dict]:
    return db.get().query(
        "SELECT c.*, f.name AS flow_name, f.dry_run AS flow_dry_run FROM collections c "
        "LEFT JOIN flows f ON f.id=c.flow_id ORDER BY c.library_key, COALESCE(c.title, c.name_template) COLLATE NOCASE")


def library(key: str) -> dict | None:
    return db.get().one("SELECT key, title, type FROM libraries WHERE key=?", (key,))


def items(collection_id: int) -> list[dict]:
    return db.get().query("SELECT * FROM collection_items WHERE collection_id=? ORDER BY position, first_at, media_id",
                          (collection_id,))


def counts(collection_id: int | None = None) -> dict:
    """Titles per state, for one collection or all."""
    where, params = ("WHERE collection_id=?", (collection_id,)) if collection_id else ("", ())
    result = {"in_plex": 0, "queued": 0, "missing": 0}
    for row in db.get().query(f"SELECT state, COUNT(*) AS n FROM collection_items {where} GROUP BY state", params):
        result[row["state"]] = row["n"]
    return result


def update(collection_id: int, values: dict) -> None:
    db.get().update("collections", "id", collection_id, values)


def managed_keys() -> set[str]:
    return {row["plex_key"] for row in db.get().query("SELECT plex_key FROM collections WHERE plex_key IS NOT NULL")}


# -- dates and weekdays (phase 4b) ----------------------------------------------------------------------

_DAY = re.compile(r"^(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])$")


class ScheduleError(ValueError):
    """Dates or weekdays that make no sense; the message is for the form."""


def check_day(value: str) -> str:
    """'MM-DD' of a day that exists in some year (29 February included)."""
    text = str(value or "").strip()
    if not _DAY.match(text):
        raise ScheduleError(f"Not a day: {text or 'empty'}")
    try:
        date(2024, int(text[:2]), int(text[3:]))
    except ValueError as exc:
        raise ScheduleError(f"Not a day: {text}") from exc
    return text


def dates_of(collection: dict) -> list[tuple[str, str]]:
    """Date ranges ('MM-DD', both days included) in which a collection is shown; empty = all year."""
    try:
        rows = json.loads(collection.get("active_dates") or "[]")
    except ValueError:
        return []
    return [(str(start), str(end)) for start, end in rows]


def days_of(collection: dict) -> list[int]:
    """ISO weekdays (1 = Monday) on which a collection is shown; empty = every day."""
    return sorted({int(day) for day in str(collection.get("active_days") or "").split(",") if day.strip().isdigit()})


def active_on(dates: list[tuple[str, str]], days: list[int], today: date) -> bool:
    if days and today.isoweekday() not in days:
        return False
    if not dates:
        return True
    day = today.strftime("%m-%d")
    # A range like 12-15 to 01-06 runs over the turn of the year.
    return any(start <= day <= end if start <= end else (day >= start or day <= end) for start, end in dates)


def scheduled(collection: dict) -> bool:
    return bool(dates_of(collection) or days_of(collection))


def visibility(collection: dict) -> tuple[bool, bool, bool]:
    """Where Plex shows the collection: its flags, nowhere while it is out of its dates or weekdays."""
    shown = bool(collection.get("active", 1))
    return (shown and bool(collection["show_recommended"]), shown and bool(collection["show_home"]),
            shown and bool(collection["show_shared"]))


def visibility_text(collection: dict) -> str:
    return ",".join(str(int(flag)) for flag in visibility(collection))


# -- the library's Collections tab (phase 4b) -------------------------------------------------------------

def featured(library_key: str) -> list[int]:
    """Collections kept here that come first in the library's Collections tab, in order."""
    rows = db.get().query("SELECT entry FROM hub_order WHERE library_key=? AND context='library' ORDER BY position",
                          (library_key,))
    return [int(row["entry"].split(":", 1)[1]) for row in rows if row["entry"].startswith("collection:")]


def wanted_sort_title(collection: dict, title: str) -> str | None:
    """The sort title Plex should have: '!01 Name' for the first featured collection and so on (the
    exclamation mark sorts before letters and digits), None = Plex' own."""
    if collection.get("custom_sort_title"):
        return collection["custom_sort_title"]
    order = featured(collection.get("plex_library") or collection["library_key"])
    if collection["id"] not in order:
        return None
    return f"!{order.index(collection['id']) + 1:02d} {title}"
