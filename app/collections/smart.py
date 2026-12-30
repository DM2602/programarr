"""Preview and lifecycle management for native Plex smart collections (T06/T07).

Compiles an allowlisted single-AND rule into a Plex `/library/sections/{section}/all`
query with rolling relative dates. Preview is strictly read-only; explicit save/edit
creates or updates an owned native Plex smart collection without writing membership.

Plex applies the rule to the play state of the server account or of whoever opens the
collection. Programarr only chooses which: every preview shows the matches of its own account.
"""
from __future__ import annotations

import json
import math
import unicodedata
from collections.abc import Callable
from typing import Any
from urllib.parse import quote, unquote, urlsplit

from .. import db
from ..plex import MIN_SMART_VERSION, MIN_VIEWER_VERSION, TYPE_MOVIE, Plex, PlexError, parse_version
from ..util import KeyedLocks, event

FIELDS = ("genre", "unplayed", "added_at")
GENRE_OPS = ("is", "is_not")
UNPLAYED_OPS = ("is",)
DATE_OPS = ("in_last", "not_in_last")
TIME_UNITS = {"d": "days", "w": "weeks", "m": "months", "y": "years"}
# Plex uses "m" for minutes and "mon" for months in relative date filters.
_PLEX_TIME_UNITS = {"d": "d", "w": "w", "m": "mon", "y": "y"}
MAX_RULES = 12
MAX_AMOUNT = 3650
MIN_LIMIT = 1
MAX_LIMIT = 500
DEFAULT_LIMIT = 25
MAX_GENRE_LEN = 120
MAX_TITLE_LEN = 120
MAX_PAGE_SIZE = 50

SORT_KEYS: dict[str, tuple[str, str]] = {
    "added_desc": ("Date added (newest)", "addedAt:desc"),
    "added_asc": ("Date added (oldest)", "addedAt:asc"),
    "release_desc": ("Release date (newest)", "originallyAvailableAt:desc"),
    "release_asc": ("Release date (oldest)", "originallyAvailableAt:asc"),
    "title_asc": ("Title (A–Z)", "titleSort:asc"),
    "title_desc": ("Title (Z–A)", "titleSort:desc"),
    "rating_desc": ("Rating (highest)", "rating:desc"),
    "random": ("Random", "random"),
}

UNSUPPORTED_FEATURES = [
    "OR groups and nested rule groups (one AND group only).",
    "Show, season, and episode smart rules (enabled movie libraries only).",
    "Additional filter fields beyond genre, unplayed status, and relative date added.",
]

_ALWAYS_FORBIDDEN = ("://", "?", "#", "=", ";", "/", "\\", "x-plex-token")
_IGNORED_CONTENT_KEYS = {
    "includeGuids",
    "includeExternalMedia",
    "includeAdvanced",
    "includeMeta",
    "includeCollections",
    "includeExternalMetadata",
    "X-Plex-Container-Start",
    "X-Plex-Container-Size",
}
_UNSUPPORTED_STATUSES = {400, 404, 405, 501}
SERVER, VIEWER = "server", "viewer"  # whose play state the rule uses
PLAY_STATES = {SERVER: "Server account", VIEWER: "Current viewer"}
_create_locks = KeyedLocks()


class SmartRuleError(ValueError):
    """Raised when a smart rule or title fails strict validation."""


class SmartConflictError(ValueError):
    """Raised when another collection already uses the same name in the library."""


class SmartUnsupportedError(RuntimeError):
    """Raised when Plex does not support native smart collections as requested."""


class SmartMismatchError(RuntimeError):
    """Raised when Plex stores a different smart rule or collection type than requested."""


def _flag(value: Any) -> bool:
    return value in (True, 1, "1", "true")


def _clean_title(raw: Any) -> str:
    if not isinstance(raw, str):
        raise SmartRuleError("Name must be a string")
    value = " ".join(unicodedata.normalize("NFC", raw).split())
    if not value:
        raise SmartRuleError("Name the smart collection")
    if len(value) > MAX_TITLE_LEN:
        raise SmartRuleError(f"Name must be at most {MAX_TITLE_LEN} characters")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise SmartRuleError("Name must not contain control characters")
    return value


def _clean_genre(raw: Any, *, allow_ampersand: bool = False) -> str:
    if not isinstance(raw, str):
        raise SmartRuleError("Genre must be a string")
    value = " ".join(unicodedata.normalize("NFC", raw).split())
    if not value or len(value) > MAX_GENRE_LEN:
        raise SmartRuleError(f"Genre must be between 1 and {MAX_GENRE_LEN} characters")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise SmartRuleError("Genre must not contain control characters")
    lowered = value.casefold()
    forbidden = _ALWAYS_FORBIDDEN if allow_ampersand else (*_ALWAYS_FORBIDDEN, "&")
    if any(token in lowered for token in forbidden):
        raise SmartRuleError("Genre contains disallowed characters or query syntax")
    return value


def _require_int(raw: Any, label: str, low: int, high: int) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise SmartRuleError(f"{label} must be an integer")
    if raw < low or raw > high:
        raise SmartRuleError(f"{label} must be between {low} and {high}")
    return raw


def validate_rule(rule: dict[str, Any], *, allow_ampersand: bool = False) -> dict[str, Any]:
    """Validate and normalize a smart rule definition."""
    if not isinstance(rule, dict):
        raise SmartRuleError("Rule must be an object")
    raw_conditions = rule.get("conditions")
    if not isinstance(raw_conditions, list) or not raw_conditions:
        raise SmartRuleError("Add at least one rule condition")
    if len(raw_conditions) > MAX_RULES:
        raise SmartRuleError(f"At most {MAX_RULES} conditions are allowed")

    conditions: list[dict[str, Any]] = []
    for index, entry in enumerate(raw_conditions, 1):
        if not isinstance(entry, dict):
            raise SmartRuleError(f"Condition {index} must be an object")
        field = entry.get("field")
        op = entry.get("op")
        if field not in FIELDS:
            raise SmartRuleError(f"Unsupported field: {field!r}")
        if field == "genre":
            if op not in GENRE_OPS:
                raise SmartRuleError(f"Unsupported operator for genre: {op!r}")
            value = _clean_genre(entry.get("value"), allow_ampersand=allow_ampersand)
            if entry.get("amount") is not None or entry.get("unit") is not None:
                raise SmartRuleError("Genre condition cannot set amount or unit")
            conditions.append({"field": "genre", "op": op, "value": value, "amount": None, "unit": None})
        elif field == "unplayed":
            if op not in UNPLAYED_OPS:
                raise SmartRuleError(f"Unsupported operator for unplayed: {op!r}")
            value = entry.get("value")
            if not isinstance(value, bool):
                raise SmartRuleError("Unplayed value must be true or false")
            if entry.get("amount") is not None or entry.get("unit") is not None:
                raise SmartRuleError("Unplayed condition cannot set amount or unit")
            conditions.append({"field": "unplayed", "op": op, "value": value, "amount": None, "unit": None})
        elif field == "added_at":
            if op not in DATE_OPS:
                raise SmartRuleError(f"Unsupported operator for added_at: {op!r}")
            if entry.get("value") is not None:
                raise SmartRuleError("Date condition uses amount and unit, not value")
            amount = _require_int(entry.get("amount"), "Date amount", 1, MAX_AMOUNT)
            unit = entry.get("unit")
            if unit not in TIME_UNITS:
                raise SmartRuleError(f"Unsupported time unit: {unit!r}")
            conditions.append({"field": "added_at", "op": op, "value": None, "amount": amount, "unit": unit})

    sort_key = rule.get("sort", "added_desc")
    if sort_key not in SORT_KEYS:
        raise SmartRuleError(f"Unsupported sort key: {sort_key!r}")

    limit = rule.get("limit", DEFAULT_LIMIT)
    if limit is not None:
        limit = _require_int(limit, "Cap", MIN_LIMIT, MAX_LIMIT)

    return {"conditions": conditions, "sort": sort_key, "limit": limit}


def _storage_rule(rule: dict[str, Any]) -> dict[str, Any]:
    """Strip runtime resolution keys so saved JSON strictly matches SmartRuleBody."""
    return {
        "conditions": [
            {
                "field": cond["field"],
                "op": cond["op"],
                "value": cond.get("value"),
                "amount": cond.get("amount"),
                "unit": cond.get("unit"),
            }
            for cond in rule["conditions"]
        ],
        "sort": rule["sort"],
        "limit": rule["limit"],
    }


def compile_query(rule: dict[str, Any]) -> str:
    """Compile a validated rule into a Plex filter query string."""
    parts = [f"type={TYPE_MOVIE}"]
    for cond in rule["conditions"]:
        field = cond["field"]
        op = cond["op"]
        if field == "genre":
            encoded = quote(cond.get("filter_key") or cond["value"], safe="")
            parts.append(f"genre={encoded}" if op == "is" else f"genre!={encoded}")
        elif field == "unplayed":
            parts.append("unwatched=1" if cond["value"] else "unwatched=0")
        elif field == "added_at":
            amount = cond["amount"]
            plex_unit = _PLEX_TIME_UNITS[cond["unit"]]
            parts.append(f"addedAt>>=-{amount}{plex_unit}" if op == "in_last" else f"addedAt<<=-{amount}{plex_unit}")
    parts.append(f"sort={SORT_KEYS[rule['sort']][1]}")
    return "&".join(parts)


def compile_smart_query(rule: dict[str, Any]) -> str:
    """Compile a validated rule for creating/editing a native Plex smart collection (includes limit)."""
    query = compile_query(rule)
    if rule["limit"] is not None:
        return f"{query}&limit={rule['limit']}"
    return query


def _parse_pairs(query: str) -> dict[str, list[str]]:
    grouped: dict[str, list[str]] = {}
    for part in (query or "").split("&"):
        if not part or "=" not in part:
            continue
        key, value = part.split("=", 1)
        grouped.setdefault(unquote(key), []).append(unquote(value))
    return {key: sorted(values) for key, values in grouped.items()}


def parse_content_query(content: str | None) -> tuple[str, dict[str, list[str]]] | None:
    """Extract (section_key, grouped_params) from a Plex smart collection `content` URI."""
    raw = str(content or "").strip()
    if not raw:
        return None
    target = raw
    if raw.startswith("library:///directory/"):
        target = unquote(raw[len("library:///directory/"):])
    elif raw.startswith("server://"):
        parsed = urlsplit(raw)
        marker = "/com.plexapp.plugins.library"
        if marker not in parsed.path:
            return None
        path = parsed.path.split(marker, 1)[1]
        target = f"{path}?{parsed.query}" if parsed.query else path
    parts = urlsplit(target)
    segments = [seg for seg in parts.path.split("/") if seg]
    if len(segments) != 4 or segments[0] != "library" or segments[1] != "sections" or segments[3] != "all":
        return None
    return segments[2], _parse_pairs(parts.query)


def _content_matches(meta: dict | None, library_key: str, expected_query: str) -> bool:
    if not meta or not _flag(meta.get("smart")):
        return False
    parsed = parse_content_query(meta.get("content"))
    if parsed is None:
        return False
    section_key, actual = parsed
    if section_key != str(library_key):
        return False
    expected = _parse_pairs(expected_query)
    actual_filters = {k: v for k, v in actual.items() if k not in _IGNORED_CONTENT_KEYS}
    expected_filters = {k: v for k, v in expected.items() if k not in _IGNORED_CONTENT_KEYS}
    return actual_filters == expected_filters


def summarize(rule: dict[str, Any]) -> str:
    """Short human-readable summary of a validated rule."""
    chunks: list[str] = []
    for cond in rule["conditions"]:
        field = cond["field"]
        op = cond["op"]
        if field == "genre":
            label = cond.get("label") or cond["value"]
            chunks.append(f"genre {'is' if op == 'is' else 'is not'} {label}")
        elif field == "unplayed":
            chunks.append("unwatched" if cond["value"] else "watched")
        elif field == "added_at":
            label = TIME_UNITS[cond["unit"]]
            if cond["amount"] == 1:
                label = label.removesuffix("s")
            verb = "added in the last" if op == "in_last" else "not added in the last"
            chunks.append(f"{verb} {cond['amount']} {label}")
    return " AND ".join(chunks)


def summary_of_row(row: dict) -> str | None:
    raw = row.get("smart_rule")
    if not raw:
        return None
    try:
        return summarize(validate_rule(json.loads(raw), allow_ampersand=True))
    except (ValueError, SmartRuleError):
        return None


def _movie_libraries() -> list[dict]:
    return db.get().query("SELECT key, title, type FROM libraries WHERE enabled=1 AND type='movie' ORDER BY title")


def _library_or_none(library_key: str) -> dict | None:
    return db.get().one("SELECT key, title, type FROM libraries WHERE key=? AND enabled=1 AND type='movie'",
                        (library_key,))


def _genre_options(rows: list[dict]) -> list[dict]:
    seen: dict[str, str] = {}
    for row in rows:
        name = " ".join(unicodedata.normalize("NFC", str(row.get("title") or "")).split())
        key = str(row.get("key") or "").strip()
        if name and key:
            seen.setdefault(key, name)
    return [{"value": key, "label": name} for key, name in sorted(seen.items(), key=lambda pair: pair[1].casefold())]


def _resolve_genres(rule: dict[str, Any], genre_rows: list[dict]) -> dict[str, Any]:
    """Map library-provided genre keys or labels to validated Plex filter keys and display labels."""
    by_key: dict[str, tuple[str, str]] = {}
    by_label: dict[str, tuple[str, str]] = {}
    for row in genre_rows:
        name = " ".join(unicodedata.normalize("NFC", str(row.get("title") or "")).split())
        key = str(row.get("key") or "").strip()
        if not name or not key:
            continue
        by_key.setdefault(key, (key, name))
        by_label.setdefault(name.casefold(), (key, name))

    resolved_conditions: list[dict[str, Any]] = []
    for cond in rule["conditions"]:
        if cond["field"] != "genre":
            resolved_conditions.append(cond)
            continue
        raw = cond["value"]
        match = by_key.get(raw) or by_label.get(raw.casefold())
        if match is not None:
            filter_key, label = match
            safe_key = _clean_genre(filter_key, allow_ampersand=False)
            resolved_conditions.append({**cond, "filter_key": safe_key, "label": label})
        else:
            # Non-library genre strings still reject "&" and query syntax strictly.
            safe_value = _clean_genre(raw, allow_ampersand=False)
            resolved_conditions.append({**cond, "value": safe_value, "filter_key": safe_value, "label": safe_value})
    return {**rule, "conditions": resolved_conditions}


def _support_status(version: str | None, minimum: tuple[int, int, int] = MIN_SMART_VERSION,
                    feature: str = "native smart collections") -> tuple[bool, str | None]:
    parsed = parse_version(version)
    if parsed is not None and parsed < minimum:
        need = ".".join(str(part) for part in minimum)
        return False, f"Plex Media Server {need} or newer is required for {feature} (found {version})."
    return True, None


def _viewer_support(version: str | None) -> tuple[bool, str | None]:
    return _support_status(version, MIN_VIEWER_VERSION, PLAY_STATES[VIEWER])


async def _check_server_support(plex: Plex, play_state: str) -> dict:
    ident = await plex.identity()
    supported, note = _support_status(ident.get("version"))
    if supported and play_state == VIEWER:
        supported, note = _viewer_support(ident.get("version"))
    if not supported:
        raise SmartUnsupportedError(note or "This Plex server does not support native smart collections")
    return ident


async def options(library_key: str | None = None) -> dict[str, Any]:
    """Return enabled movie libraries, genres for the selected one, sort keys, units, and Plex account info."""
    libraries = _movie_libraries()
    selected = library_key or (libraries[0]["key"] if libraries else None)
    genres: list[dict] = []
    server: str | None = None
    account: str | None = None
    error: str | None = None
    smart_supported = viewer_supported = True
    support_note: str | None = None
    viewer_note: str | None = None

    plex = Plex.from_settings()
    if libraries and selected and any(lib["key"] == selected for lib in libraries):
        try:
            ident = await plex.identity()
            server = ident.get("name") or None
            account = ident.get("account") or None
            smart_supported, support_note = _support_status(ident.get("version"))
            viewer_supported, viewer_note = _viewer_support(ident.get("version"))
            genres = _genre_options(await plex.filter_values(selected, "genre"))
        except PlexError as exc:
            error = str(exc)

    return {
        "libraries": libraries,
        "selected_library": selected,
        "genres": genres,
        "sorts": [{"value": key, "label": label} for key, (label, _) in SORT_KEYS.items()],
        "units": [{"value": key, "label": label} for key, label in TIME_UNITS.items()],
        "server": server,
        "account": account,
        "smart_supported": smart_supported,
        "support_note": support_note,
        "viewer_supported": viewer_supported,
        "viewer_note": viewer_note,
        "unsupported": list(UNSUPPORTED_FEATURES),
        "error": error,
    }


def _genre_names(meta: dict) -> list[str]:
    names: list[str] = []
    for entry in meta.get("Genre") or []:
        if isinstance(entry, dict):
            tag = " ".join(unicodedata.normalize("NFC", str(entry.get("tag") or "")).split())
            if tag:
                names.append(tag)
    return names


def _preview_items(raw_items: list[dict]) -> list[dict]:
    keys = [str(meta["ratingKey"]) for meta in raw_items if meta.get("ratingKey") not in (None, "")]
    local_keys = {
        str(row["key"])
        for row in db.get().query_in("SELECT key FROM items WHERE key IN ({marks})", keys)
    } if keys else set()
    items = []
    for meta in raw_items:
        key = str(meta.get("ratingKey") or "")
        year = meta.get("year")
        added_at = meta.get("addedAt")
        view_count = meta.get("viewCount")
        items.append({
            "key": key,
            "title": str(meta.get("title") or key),
            "year": int(year) if isinstance(year, int) or (isinstance(year, str) and year.isdigit()) else None,
            "added_at": int(added_at) if isinstance(added_at, int) else None,
            "watched": bool(view_count) and str(view_count) != "0",
            "genres": _genre_names(meta),
            "in_programarr": key in local_keys,
        })
    return items


async def preview(library_key: str, raw_rule: dict[str, Any], page: int = 1, page_size: int = 20) -> dict[str, Any]:
    """Evaluate a smart rule against Plex for one enabled movie library (read-only)."""
    library = _library_or_none(library_key)
    if library is None:
        raise LookupError("Plex movie library not found")
    page = _require_int(page, "Page", 1, 10000)
    page_size = _require_int(page_size, "Page size", 1, MAX_PAGE_SIZE)
    rule = validate_rule(raw_rule, allow_ampersand=True)
    is_random = rule["sort"] == "random"
    if is_random and page > 1:
        raise SmartRuleError("Random sort returns a single sample page; run Preview again to reshuffle")

    plex = Plex.from_settings()
    if any(cond["field"] == "genre" for cond in rule["conditions"]):
        genre_rows = await plex.filter_values(library_key, "genre")
        rule = _resolve_genres(rule, genre_rows)

    query = compile_query(rule)
    rolling_dates = any(cond["field"] == "added_at" for cond in rule["conditions"])

    ident = await plex.identity()
    limit = rule["limit"]

    # Determine capped total and slice safely so items past `limit` are never returned.
    start = (page - 1) * page_size
    if limit is not None and start >= limit:
        total, _ = await plex.smart_preview(library_key, query, start=0, size=0)
        raw_items: list[dict] = []
    else:
        fetch_size = page_size if limit is None else min(page_size, limit - start)
        total, raw_items = await plex.smart_preview(library_key, query, start=start, size=fetch_size)

    capped_total = min(total, limit) if limit is not None else total
    pages = 1 if is_random else (max(1, math.ceil(capped_total / page_size)) if capped_total else 1)

    return {
        "library_key": library["key"],
        "library": library["title"],
        "server": ident.get("name") or None,
        "account": ident.get("account") or None,
        "query": query,
        "summary": summarize(rule),
        "rolling_dates": rolling_dates,
        "total": total,
        "capped_total": capped_total,
        "limit": limit,
        "page": page,
        "pages": pages,
        "page_size": page_size,
        "items": _preview_items(raw_items),
        "unsupported": list(UNSUPPORTED_FEATURES),
    }


# -- saved native smart collections (Task 07) --------------------------------------------------------

def list_saved() -> list[dict]:
    return db.get().query(
        "SELECT * FROM collections WHERE smart=1 ORDER BY library_key, COALESCE(title, name_template) COLLATE NOCASE"
    )


async def _find_title_conflict(
    plex: Plex,
    library_key: str,
    title: str,
    *,
    own_collection_id: int | None = None,
    own_plex_key: str | None = None,
    ignore_keys: set[str] | None = None,
) -> str | None:
    folded = title.strip().casefold()
    local_rows = db.get().query(
        "SELECT c.id, c.title, c.name_template, c.smart, c.in_flow, f.dry_run "
        "FROM collections c LEFT JOIN flows f ON f.id=c.flow_id "
        "WHERE c.library_key=? AND (c.smart=1 OR (c.in_flow=1 AND f.dry_run=0))",
        (library_key,),
    )
    for row in local_rows:
        if own_collection_id is not None and row["id"] == own_collection_id:
            continue
        other_title = str(row.get("title") or row.get("name_template") or "").strip()
        if other_title.casefold() == folded:
            kind = "smart collection" if row.get("smart") else "flow collection"
            return f"A {kind} named «{title}» already exists in this library"
    skip = set(ignore_keys or ())
    if own_plex_key:
        skip.add(str(own_plex_key))
    for meta in await plex.collections(library_key):
        key = str(meta.get("ratingKey") or "")
        if key in skip:
            continue
        if str(meta.get("title") or "").strip().casefold() == folded:
            return f"Plex already has an unrelated collection named «{title}»"
    return None


async def recover_pending_create(plex: Plex, library_key: str, pending: dict) -> dict | None:
    """Recover a smart collection whose create request reached Plex before the response was lost."""
    from . import store, sync

    if not pending.get("smart"):
        return None
    title = str(pending.get("title") or "").strip()
    query = str(pending.get("query") or "").strip()
    if not title or not query:
        return None
    managed = store.managed_keys()
    existed_before = {str(key) for key in (pending.get("existing_keys") or [])}
    matches: list[dict] = []
    for meta in await plex.collections(library_key):
        key = str(meta.get("ratingKey") or "")
        if not key or key in managed or key in existed_before or sync.automatic(meta):
            continue
        if not _flag(meta.get("smart")):
            continue
        if str(meta.get("title") or "").strip().casefold() != title.casefold():
            continue
        full = meta if meta.get("content") else (await plex.collection(key) or meta)
        if _content_matches(full, library_key, query):
            matches.append(full)
    return matches[0] if len(matches) == 1 else None


async def _delete_quietly(plex: Plex, rating_key: str) -> bool:
    try:
        await plex.delete_collection(rating_key)
        return True
    except PlexError as exc:
        return exc.status == 404


def _pending_row_for(library_key: str, title: str) -> dict | None:
    return db.get().one(
        "SELECT * FROM collections WHERE smart=1 AND plex_key IS NULL AND pending_create IS NOT NULL "
        "AND library_key=? AND LOWER(COALESCE(title, name_template))=LOWER(?) ORDER BY id DESC LIMIT 1",
        (library_key, title),
    )


def _bind_recovered(row_id: int, plex_key: str, library_key: str, title: str,
                    clean_rule: dict, smart_query: str, play_state: str) -> dict:
    from . import store

    store.update(row_id, {
        "title": title,
        "name_template": title,
        "max_items": int(clean_rule["limit"] or 0),
        "plex_key": plex_key,
        "plex_library": library_key,
        "smart_rule": json.dumps(clean_rule),
        "smart_query": smart_query,
        "play_state": play_state,
        "pending_create": None,
        "synced_at": db.now(),
        "error": None,
    })
    return store.get(row_id)


async def _viewer_filter(plex: Plex, plex_key: str) -> bool | None:
    """Plex.viewer_filter, where a server without settings to list also counts as one that does not offer it."""
    try:
        return await plex.viewer_filter(plex_key)
    except PlexError as exc:
        if exc.status in _UNSUPPORTED_STATUSES:
            return None
        raise


async def _live_play_state(plex: Plex, plex_key: str) -> str:
    """Whose play state Plex uses right now. Without the setting it is always the server account's."""
    return VIEWER if await _viewer_filter(plex, plex_key) else SERVER


async def _switch_play_state(plex: Plex, plex_key: str, play_state: str,
                             confirmed: Callable[[str], None] = lambda live: None) -> None:
    """Have Plex use this play state and read back that it does. Written only if Plex uses the other one.
    `confirmed` gets each play state that Plex reports, also when it is not the wanted one."""
    label = PLAY_STATES[play_state]
    listed = await _viewer_filter(plex, plex_key)
    live = VIEWER if listed else SERVER
    confirmed(live)
    if live == play_state:
        return
    if listed is None:
        raise SmartUnsupportedError(f"This Plex server does not offer {label} for smart collections")
    try:
        await plex.set_viewer_filter(plex_key, play_state == VIEWER)
    except PlexError as exc:
        if exc.status in _UNSUPPORTED_STATUSES:
            raise SmartUnsupportedError(f"Plex does not accept {label}: {exc}") from exc
        raise
    live = await _live_play_state(plex, plex_key)
    confirmed(live)
    if live != play_state:
        raise SmartMismatchError(f"Plex did not switch to {label}")


async def _switch_kept(plex: Plex, row_id: int, plex_key: str, play_state: str) -> None:
    """The switch for a collection that exists already. The entry always holds what Plex confirmed last: whatever
    fails here or in the rest of the same save, it never claims a play state that Plex does not use."""
    from . import store

    before = store.get(row_id)["play_state"]
    try:
        await _switch_play_state(plex, plex_key, play_state, lambda live: store.update(row_id, {"play_state": live}))
    except (PlexError, SmartUnsupportedError, SmartMismatchError) as exc:
        if isinstance(exc, PlexError) or before == play_state:  # else the entry is as before, and right
            store.update(row_id, {"error": str(exc)})
        raise


async def _switch_created(plex: Plex, row_id: int, plex_key: str, play_state: str, is_new_row: bool) -> None:
    """The switch for a collection Plex has just created. If Plex cannot honour it, the collection is removed.
    After a failed request the entry stays pending: saving again finds the collection and goes on from there."""
    from . import store

    if play_state == SERVER:
        return  # what Plex creates
    try:
        await _switch_play_state(plex, plex_key, play_state)
    except PlexError as exc:
        store.update(row_id, {"error": str(exc)})
        raise
    except (SmartUnsupportedError, SmartMismatchError) as exc:
        try:
            await plex.delete_collection(plex_key)
        except PlexError as failed:
            message = f"{exc}; the collection could not be removed: {failed}"
            store.update(row_id, {"error": message})
            raise type(exc)(message) from failed
        message = f"{exc}; the collection was removed"
        if is_new_row:
            db.get().execute("DELETE FROM collections WHERE id=?", (row_id,))
        else:
            store.update(row_id, {"error": message})
        raise type(exc)(message) from exc


def _has_deferred_settings(row: dict, title: str) -> bool:
    from . import store

    if not row.get("plex_key"):
        return False
    plex_key = row["plex_key"]
    flags = store.visibility_text(row)
    if (any(store.visibility(row)) or row.get("visibility_applied") is not None) and row.get("visibility_applied") != flags:
        return True
    wanted_sort = store.wanted_sort_title(row, title)
    if wanted_sort and row.get("sort_title") != wanted_sort:
        return True
    if row.get("poster") and row.get("poster_applied") != plex_key:
        return True
    return False


async def _apply_deferred_settings(plex: Plex, row_id: int) -> list[str]:
    from . import posters, store

    row = store.get(row_id)
    if not row or not row.get("plex_key"):
        return []
    plex_key = row["plex_key"]
    library_key = row.get("plex_library") or row["library_key"]
    title = row.get("title") or row.get("name_template") or ""
    failures: list[str] = []

    flags = store.visibility_text(row)
    if (any(store.visibility(row)) or row.get("visibility_applied") is not None) and row.get("visibility_applied") != flags:
        try:
            await plex.set_visibility(library_key, plex_key, *store.visibility(row))
            store.update(row_id, {"visibility_applied": flags})
        except PlexError as exc:
            if exc.status == 501:
                store.update(row_id, {
                    "show_recommended": 0,
                    "show_home": 0,
                    "show_shared": 0,
                    "visibility_applied": None,
                })
                failures.append(f"Plex does not support Home or Recommended controls for this collection: {exc}")
            else:
                failures.append(f"Visibility could not be applied: {exc}")

    wanted_sort = store.wanted_sort_title(row, title)
    if wanted_sort and row.get("sort_title") != wanted_sort:
        try:
            await plex.edit_sort_title(library_key, plex_key, wanted_sort, locked=True)
            store.update(row_id, {"sort_title": wanted_sort})
        except PlexError as exc:
            failures.append(f"Sort title could not be applied: {exc}")

    if row.get("poster") and row.get("poster_applied") != plex_key:
        data = posters.read(row)
        if data:
            try:
                await plex.upload_poster(plex_key, data, posters.content_type(row["poster"]))
                store.update(row_id, {"poster_applied": plex_key})
            except PlexError as exc:
                failures.append(f"Poster could not be uploaded: {exc}")

    if failures:
        store.update(row_id, {"error": "; ".join(failures)})
    return failures


def _save_message(base: str, setting_errors: list[str]) -> str:
    if not setting_errors:
        return base
    return f"{base}, but some settings could not be applied: {setting_errors[0]}"


async def _create_smart_in_plex(
    plex: Plex,
    row_id: int,
    library_key: str,
    title: str,
    clean_rule: dict,
    smart_query: str,
    play_state: str,
    *,
    is_new_row: bool,
    recreated: bool = False,
) -> dict:
    from . import store

    existing_keys = [
        str(meta.get("ratingKey"))
        for meta in await plex.collections(library_key)
        if meta.get("ratingKey")
    ]
    pending_payload = json.dumps({
        "smart": True,
        "library_key": library_key,
        "title": title,
        "query": smart_query,
        "existing_keys": existing_keys,
    })
    store.update(row_id, {
        "title": title,
        "name_template": title,
        "max_items": int(clean_rule["limit"] or 0),
        "smart_rule": json.dumps(clean_rule),
        "smart_query": smart_query,
        "play_state": play_state,
        "pending_create": pending_payload,
        "error": None,
    })
    try:
        meta = await plex.create_smart_collection(library_key, TYPE_MOVIE, title, smart_query)
    except PlexError as exc:
        if exc.status in _UNSUPPORTED_STATUSES:
            if is_new_row:
                db.get().execute("DELETE FROM collections WHERE id=?", (row_id,))
            else:
                store.update(row_id, {"error": str(exc)})
            raise SmartUnsupportedError(
                f"Plex does not support native smart collections here: {exc}"
            ) from exc
        store.update(row_id, {"error": str(exc)})
        raise

    rating_key = str(meta["ratingKey"])
    if meta.get("smart") is None or meta.get("content") is None:
        meta = await plex.collection(rating_key) or meta
    if not _flag(meta.get("smart")):
        removed = await _delete_quietly(plex, rating_key)
        msg = (
            "Plex created a static collection instead of a smart collection; it was removed"
            if removed
            else "Plex created a static collection instead of a smart collection, "
                 "and removing it in Plex failed; delete it in Plex manually"
        )
        if is_new_row:
            db.get().execute("DELETE FROM collections WHERE id=?", (row_id,))
        else:
            store.update(row_id, {"error": msg})
        raise SmartUnsupportedError(msg)
    if not _content_matches(meta, library_key, smart_query):
        removed = await _delete_quietly(plex, rating_key)
        msg = (
            "Plex stored a different smart rule than requested; the collection was removed"
            if removed
            else "Plex stored a different smart rule than requested, "
                 "and removing it in Plex failed; delete it in Plex manually"
        )
        if is_new_row:
            db.get().execute("DELETE FROM collections WHERE id=?", (row_id,))
        else:
            store.update(row_id, {"error": msg})
        raise SmartMismatchError(msg)

    await _switch_created(plex, row_id, rating_key, play_state, is_new_row)
    _bind_recovered(row_id, rating_key, library_key, title, clean_rule, smart_query, play_state)
    setting_errors = await _apply_deferred_settings(plex, row_id)
    saved = store.get(row_id)
    action = "recreated" if recreated else "created"
    event("info", "collections", f"Smart collection {action} in Plex: {title}")
    return {
        "collection": saved,
        "changed": True,
        "recovered": False,
        "message": _save_message(f"Smart collection {action} in Plex", setting_errors),
    }


async def _verify_and_update_smart(plex: Plex, row_id: int, plex_key: str, library_key: str,
                                   smart_query: str, play_state: str) -> dict:
    from . import store

    try:
        await plex.update_smart_collection(plex_key, library_key, smart_query)
    except PlexError as exc:
        if exc.status in _UNSUPPORTED_STATUSES:
            raise SmartUnsupportedError(f"Plex does not support editing native smart collections: {exc}") from exc
        store.update(row_id, {"error": str(exc)})
        raise
    after = await plex.collection(plex_key)
    if after is None:
        raise LookupError("Smart collection no longer exists in Plex")
    if not _content_matches(after, library_key, smart_query):
        msg = "Plex stored a different smart rule than requested"
        store.update(row_id, {"error": msg})
        raise SmartMismatchError(msg)
    await _switch_kept(plex, row_id, plex_key, play_state)  # a new rule must not reset it
    return after


async def _finalize_recovered(
    plex: Plex,
    row_id: int,
    recovered: dict,
    library_key: str,
    title: str,
    clean_rule: dict,
    smart_query: str,
    play_state: str,
) -> dict:
    """Bind a recovered Plex smart collection first, then safely reconcile play state, title and filter."""
    from . import store

    plex_key = str(recovered["ratingKey"])
    recovered_title = str(recovered.get("title") or "").strip()
    live = await _live_play_state(plex, plex_key)  # the lost answer may be that of the switch
    store.update(row_id, {
        "plex_key": plex_key,
        "plex_library": library_key,
        "title": recovered_title or title,
        "name_template": recovered_title or title,
        "play_state": live,
        "pending_create": None,
        "error": None,
    })
    if title != recovered_title and title.casefold() != recovered_title.casefold():
        conflict = await _find_title_conflict(
            plex, library_key, title, own_collection_id=row_id, own_plex_key=plex_key
        )
        if conflict:
            store.update(row_id, {"error": conflict})
            raise SmartConflictError(conflict)
    if play_state != live:
        try:
            await _switch_kept(plex, row_id, plex_key, play_state)
        except (SmartUnsupportedError, SmartMismatchError) as exc:
            store.update(row_id, {"error": str(exc)})  # it exists, but not as the user wants it
            raise
    if not _content_matches(recovered, library_key, smart_query):
        await _verify_and_update_smart(plex, row_id, plex_key, library_key, smart_query, play_state)
        store.update(row_id, {
            "max_items": int(clean_rule["limit"] or 0),
            "smart_rule": json.dumps(clean_rule),
            "smart_query": smart_query,
            "synced_at": db.now(),
        })
    if title != recovered_title:
        try:
            await plex.edit_title(library_key, plex_key, title)
        except PlexError as exc:
            store.update(row_id, {"error": str(exc)})
            raise
    _bind_recovered(row_id, plex_key, library_key, title, clean_rule, smart_query, play_state)
    setting_errors = await _apply_deferred_settings(plex, row_id)
    saved = store.get(row_id)
    event("info", "collections", f"Smart collection recovered in Plex: {title}")
    return {
        "collection": saved,
        "changed": True,
        "recovered": True,
        "message": _save_message("Recovered smart collection in Plex", setting_errors),
    }


async def create_saved(library_key: str, raw_title: str, raw_rule: dict[str, Any],
                       play_state: str | None = None) -> dict:
    """Explicitly create an owned native Plex smart collection with collision & lost-create protection.
    Without a play state it uses the server account's, or the one of the pending entry it completes."""
    library = _library_or_none(library_key)
    if library is None:
        raise LookupError("Plex movie library not found")
    title = _clean_title(raw_title)
    rule = validate_rule(raw_rule, allow_ampersand=True)

    async with _create_locks.hold((library_key, title.casefold())):
        if play_state is None:
            unfinished = _pending_row_for(library_key, title)
            play_state = unfinished["play_state"] if unfinished else SERVER
        plex = Plex.from_settings()
        await _check_server_support(plex, play_state)
        if any(cond["field"] == "genre" for cond in rule["conditions"]):
            rule = _resolve_genres(rule, await plex.filter_values(library_key, "genre"))
        clean_rule = _storage_rule(rule)
        smart_query = compile_smart_query(rule)

        pending_row = _pending_row_for(library_key, title)
        is_new_row = pending_row is None
        row_id: int | None = pending_row["id"] if pending_row else None

        if pending_row is not None:
            try:
                pending = json.loads(pending_row["pending_create"] or "{}")
            except ValueError:
                pending = {}
            recovered = await recover_pending_create(plex, library_key, pending)
            if recovered is not None:
                return await _finalize_recovered(
                    plex, pending_row["id"], recovered, library_key, title, clean_rule, smart_query, play_state
                )

        conflict = await _find_title_conflict(plex, library_key, title, own_collection_id=row_id)
        if conflict:
            raise SmartConflictError(conflict)

        if row_id is None:
            now = db.now()
            row_id = db.get().execute(
                "INSERT INTO collections (flow_id, node_id, in_flow, library_key, name_template, title, "
                "sync_mode, item_order, max_items, smart, smart_rule, smart_query, play_state, pending_create, created_at) "
                "VALUES (NULL, NULL, 0, ?, ?, ?, 'mirror', 'list', ?, 1, ?, ?, ?, NULL, ?)",
                (library_key, title, title, int(clean_rule["limit"] or 0),
                 json.dumps(clean_rule), smart_query, play_state, now),
            ).lastrowid

        return await _create_smart_in_plex(
            plex, row_id, library_key, title, clean_rule, smart_query, play_state, is_new_row=is_new_row
        )


async def update_saved(collection_id: int, library_key: str, raw_title: str, raw_rule: dict[str, Any],
                       play_state: str | None = None) -> dict:
    """Edit an owned native Plex smart collection in place without duplicate creates or static writes.
    Without a play state it keeps the saved one."""
    from . import store, sync

    async with sync._lock(collection_id):
        row = store.get(collection_id)
        if row is None or not row.get("smart"):
            raise LookupError("Smart collection not found")
        if library_key != row["library_key"]:
            raise SmartRuleError("Cannot move a saved smart collection to another library")
        title = _clean_title(raw_title)
        rule = validate_rule(raw_rule, allow_ampersand=True)
        play_state = play_state or row["play_state"]

        plex = Plex.from_settings()
        await _check_server_support(plex, play_state)
        if any(cond["field"] == "genre" for cond in rule["conditions"]):
            rule = _resolve_genres(rule, await plex.filter_values(library_key, "genre"))
        clean_rule = _storage_rule(rule)
        smart_query = compile_smart_query(rule)

        if not row.get("plex_key") and row.get("pending_create"):
            try:
                pending = json.loads(row["pending_create"] or "{}")
            except ValueError:
                pending = {}
            recovered = await recover_pending_create(plex, library_key, pending)
            if recovered is not None:
                return await _finalize_recovered(
                    plex, collection_id, recovered, library_key, title, clean_rule, smart_query, play_state
                )
            conflict = await _find_title_conflict(plex, library_key, title, own_collection_id=collection_id)
            if conflict:
                raise SmartConflictError(conflict)
            return await _create_smart_in_plex(
                plex, collection_id, library_key, title, clean_rule, smart_query, play_state, is_new_row=False
            )

        plex_key = row.get("plex_key")
        if not plex_key:
            raise LookupError("Smart collection has not been created in Plex yet")
        meta = await plex.collection(plex_key)
        if meta is None:
            conflict = await _find_title_conflict(plex, library_key, title, own_collection_id=collection_id)
            if conflict:
                raise SmartConflictError(conflict)
            store.update(collection_id, {
                "plex_key": None,
                "plex_library": None,
                "visibility_applied": None,
                "poster_applied": None,
                "sort_title": None,
                "pending_create": None,
                "error": None,
            })
            return await _create_smart_in_plex(
                plex, collection_id, library_key, title, clean_rule, smart_query, play_state,
                is_new_row=False, recreated=True,
            )
        if not _flag(meta.get("smart")):
            raise SmartMismatchError("This Plex collection is no longer a smart collection")

        plex_title = str(meta.get("title") or "").strip()
        title_changed = title != (row.get("title") or "") or title != plex_title
        query_changed = (
            smart_query != (row.get("smart_query") or "")
            or not _content_matches(meta, library_key, smart_query)
        )
        play_state_changed = not (play_state == row["play_state"] == await _live_play_state(plex, plex_key))
        deferred = _has_deferred_settings(row, title)
        if not title_changed and not query_changed and not play_state_changed and not row.get("error") and not deferred:
            encoded_rule = json.dumps(clean_rule)
            if encoded_rule != row.get("smart_rule"):
                store.update(collection_id, {"smart_rule": encoded_rule})
            return {
                "collection": store.get(collection_id),
                "changed": False,
                "recovered": False,
                "message": "No changes to save",
            }

        if title_changed and (
            title.casefold() != (row.get("title") or "").casefold()
            or title.casefold() != plex_title.casefold()
        ):
            conflict = await _find_title_conflict(
                plex, library_key, title, own_collection_id=collection_id, own_plex_key=plex_key
            )
            if conflict:
                raise SmartConflictError(conflict)

        if play_state_changed:  # first, since Plex may refuse it: then nothing else has changed
            await _switch_kept(plex, collection_id, plex_key, play_state)
        if query_changed:
            await _verify_and_update_smart(plex, collection_id, plex_key, library_key, smart_query, play_state)
            store.update(collection_id, {
                "max_items": int(clean_rule["limit"] or 0),
                "smart_rule": json.dumps(clean_rule),
                "smart_query": smart_query,
                "synced_at": db.now(),
            })

        updates: dict[str, Any] = {
            "title": title,
            "name_template": title,
            "max_items": int(clean_rule["limit"] or 0),
            "smart_rule": json.dumps(clean_rule),
            "smart_query": smart_query,
            "pending_create": None,
            "synced_at": db.now(),
            "error": None,
        }
        if title != plex_title:
            try:
                await plex.edit_title(library_key, plex_key, title)
            except PlexError as exc:
                store.update(collection_id, {"error": str(exc)})
                raise
        if title_changed:
            sort_title = store.wanted_sort_title(row, title)
            if sort_title is not None and row.get("sort_title") != sort_title:
                try:
                    await plex.edit_sort_title(library_key, plex_key, sort_title, locked=True)
                except PlexError as exc:
                    store.update(collection_id, {
                        "title": title,
                        "name_template": title,
                        "error": str(exc),
                    })
                    raise
                updates["sort_title"] = sort_title

        store.update(collection_id, updates)
        setting_errors = await _apply_deferred_settings(plex, collection_id)
        event("info", "collections", f"Smart collection updated in Plex: {title}")
        return {
            "collection": store.get(collection_id),
            "changed": True,
            "recovered": False,
            "message": _save_message("Smart collection updated in Plex", setting_errors),
        }


async def saved_preview(collection_id: int, page: int = 1, page_size: int = 20) -> dict[str, Any]:
    """Read live membership directly from Plex for an owned native smart collection (read-only)."""
    from . import store

    row = store.get(collection_id)
    if row is None or not row.get("smart"):
        raise LookupError("Smart collection not found")
    library = store.library(row["library_key"])
    if library is None:
        raise LookupError("Plex movie library not found")
    page = _require_int(page, "Page", 1, 10000)
    page_size = _require_int(page_size, "Page size", 1, MAX_PAGE_SIZE)
    plex_key = row.get("plex_key")
    if not plex_key:
        raise LookupError("Smart collection has not been created in Plex yet")

    rule = validate_rule(json.loads(row["smart_rule"]), allow_ampersand=True) if row.get("smart_rule") else {
        "conditions": [], "sort": "added_desc", "limit": None,
    }
    is_random = rule.get("sort") == "random"
    if is_random and page > 1:
        raise SmartRuleError("Random sort returns a single sample page; refresh preview to reshuffle")
    plex = Plex.from_settings()
    ident = await plex.identity()
    meta = await plex.collection(plex_key)
    if meta is None:
        raise LookupError("Smart collection no longer exists in Plex")
    if not _flag(meta.get("smart")):
        raise SmartMismatchError("This Plex collection is no longer a smart collection")

    raw_items = await plex.collection_items(plex_key)
    try:
        play_state = await _live_play_state(plex, plex_key)
    except PlexError:
        play_state = None  # not known, which the page must not show as the saved choice
    total = len(raw_items)
    limit = rule.get("limit")
    capped_total = min(total, limit) if limit is not None else total
    pages = 1 if is_random else (max(1, math.ceil(total / page_size)) if total else 1)
    page = min(page, pages)
    start = (page - 1) * page_size
    page_items = raw_items[start:start + page_size]

    return {
        "library_key": library["key"],
        "library": library["title"],
        "server": ident.get("name") or None,
        "account": ident.get("account") or None,
        "query": row.get("smart_query") or compile_smart_query(rule),
        "summary": summarize(rule) if rule.get("conditions") else "",
        "rolling_dates": any(cond.get("field") == "added_at" for cond in rule.get("conditions", ())),
        "total": total,
        "capped_total": capped_total,
        "limit": limit,
        "page": page,
        "pages": pages,
        "page_size": page_size,
        "items": _preview_items(page_items),
        "play_state": play_state,
        "unsupported": list(UNSUPPORTED_FEATURES),
    }


async def stop_managing(collection_id: int) -> dict:
    """Stop managing an owned smart collection while keeping it intact in Plex."""
    from . import store, sync

    row = store.get(collection_id)
    if row is None or not row.get("smart"):
        raise LookupError("Smart collection not found")
    title = row.get("title") or row.get("name_template")
    await sync.delete(collection_id, keep_in_plex=True)
    event("info", "collections", f"Stopped managing smart collection (kept in Plex): {title}")
    return {"ok": True, "message": "Stopped managing; collection kept in Plex"}
