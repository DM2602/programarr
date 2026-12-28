"""Read-only preview of native Plex smart collection rules (T06).

Compiles an allowlisted single-AND rule into a Plex `/library/sections/{section}/all`
query with rolling relative dates and returns what Plex evaluates for the connected account.
Creates no Plex collection and writes no membership list.
"""
from __future__ import annotations

import math
import unicodedata
from typing import Any
from urllib.parse import quote

from .. import db
from ..plex import TYPE_MOVIE, Plex, PlexError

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
    "Creating, saving, or editing native Plex smart collections (read-only preview).",
    "Per-viewer personalization (preview shows the connected Plex account only).",
    "Show, season, and episode smart rules (enabled movie libraries only).",
    "Additional filter fields beyond genre, unplayed status, and relative date added.",
]

_ALWAYS_FORBIDDEN = ("://", "?", "#", "=", ";", "/", "\\", "x-plex-token")


class SmartRuleError(ValueError):
    """Raised when a smart rule payload fails strict allowlist validation."""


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


async def options(library_key: str | None = None) -> dict[str, Any]:
    """Return enabled movie libraries, genres for the selected one, sort keys, units, and Plex account info."""
    libraries = _movie_libraries()
    selected = library_key or (libraries[0]["key"] if libraries else None)
    genres: list[dict] = []
    server: str | None = None
    account: str | None = None
    error: str | None = None

    plex = Plex.from_settings()
    if libraries and selected and any(lib["key"] == selected for lib in libraries):
        try:
            ident = await plex.identity()
            server = ident.get("name") or None
            account = ident.get("account") or None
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
        "items": items,
        "unsupported": list(UNSUPPORTED_FEATURES),
    }
