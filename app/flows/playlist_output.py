"""A static video playlist owned by one flow output on the configured owner's Plex server."""
from __future__ import annotations

import secrets
from collections import defaultdict
from dataclasses import dataclass, field

from .. import db, jobs
from ..collections.sync import _stable
from ..plex import Plex, PlexError
from ..util import KeyedLocks
from . import holds, playlist_media
from .nodes import Title, Verdict

_locks = KeyedLocks()
_BATCH = 50
_PREVIEW_LIMIT = 250
_PORTS = ("added", "removed", "present", "moved", "skipped", "failed")


@dataclass
class Result:
    counts: dict[str, int] = field(default_factory=lambda: dict.fromkeys(_PORTS, 0))
    verdicts: dict[int, Verdict] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    preview: dict = field(default_factory=lambda: {
        "items": [], "skipped": [], "removed": [], "frozen": None, "action": "No changes",
    })
    held: holds.Hold | None = None  # a mirror that would have lost most of its titles

    def freeze(self, titles: list[Title], reason: str, *, failed: bool = False) -> Result:
        self.notes.append(f"Plex playlist: {reason}")
        self.preview.update(action="Failed" if failed else "Skipped", frozen=reason)
        port = "failed" if failed else "skipped"
        self.counts = dict.fromkeys(_PORTS, 0)
        self.counts[port] = max(1, len(titles)) if failed else len(titles)
        self.verdicts = {t.media_id: Verdict(port, reason) for t in titles}
        return self


def _id(value: object) -> str:
    key = str(value)
    if not key.isascii() or not key.isdecimal() or not key.strip("0"):
        raise PlexError("Invalid Plex playlist identifier")
    return key


async def _target(plex: Plex, name: str, key: str | None, pending: str | None) -> dict | None:
    """Only a stored id or our private create marker establishes ownership, never the requested name."""
    target = None
    for row in await plex.playlists():
        title = row.get("title")
        if not isinstance(title, str) or not title.strip():
            raise PlexError("Plex omitted a playlist name")
        if _id(row["ratingKey"]) == key or (pending and title == pending):
            if target or row.get("playlistType") != "video" or row.get("smart") not in (0, "0", False):
                raise PlexError("Cannot confirm a unique, static video playlist")
            target = row
        elif name.casefold() == title.strip().casefold():
            raise PlexError("Another Plex playlist already has this name. Choose a different name.")
    if key and not target:
        raise PlexError("The managed playlist is missing from Plex. Remove the output and save before recreating it.")
    return target


async def _entries(plex: Plex, key: str, playlist: dict | None = None) -> list[dict]:
    rows = await plex.playlist_entries(key)
    if playlist and str(playlist.get("leafCount", len(rows))) != str(len(rows)):
        raise PlexError("The Plex playlist changed or returned an incomplete page")
    entries = []
    for row in rows:
        kind = row.get("type")
        if kind not in ("movie", "episode", "clip") or not row.get("title"):
            raise PlexError("Unrecognized item in the Plex playlist")
        title = str(row["title"])
        show = str(row.get("grandparentTitle") or "") if kind == "episode" else ""
        show_key = str(row.get("grandparentRatingKey") or show) if kind == "episode" else ""
        entries.append({"key": _id(row.get("ratingKey")), "entry": _id(row.get("playlistItemID")), "kind": kind,
                        "title": f"{show} – {title}" if show else title, "show": show, "show_key": show_key})
    return entries


def _keys(items: list[dict]) -> list[str]:
    return [item["key"] for item in items]


def _titles(entries: list[dict]) -> dict[str, str]:
    """The movies and shows behind playlist entries, each once, with their names. Two shows can share a name, and two
    copies of one show can share its episodes: the TMDB ID tells, or the key in Plex where the library has none."""
    names = {item["show_key"] or item["key"]: item["show"] or item["title"] for item in entries}
    rows = db.get().query_in("SELECT key, type, tmdb_id FROM items WHERE tmdb_id IS NOT NULL AND key IN ({marks})", names)
    known = {row["key"]: f"{row['type']}:{row['tmdb_id']}" for row in rows}
    return {known.get(key, key): name for key, name in names.items()}


@dataclass
class Plan:
    desired: list[dict]
    add: list[str]
    remove: list[dict]
    moves: list[tuple[str, str | None]]


def _plan(current: list[dict], media: playlist_media.Resolution, config: dict, result: Result) -> Plan:
    """Plan against occurrences. Append preserves even repeated entries added by hand."""
    mirror = config["mode"] == "mirror"
    limit = config["max_items"]
    existing = set(_keys(current))
    incoming = set(_keys(media.items))
    removed = []
    seen: set[str] = set()
    kept = []
    for item in current:
        key = item["key"]
        if mirror and (key in seen or key not in incoming):
            removed.append(item)
        else:
            seen.add(key)
            kept.append(key)
    desired = []
    add = []
    for item in media.items:
        if item["key"] not in existing:
            if not mirror and limit and len(current) + len(add) >= limit:
                media.skipped.append(f"{item['title']}: Playlist limit reached")
                media.reasons[item["media_id"]] = "Playlist limit reached"
                continue
            add.append(item["key"])
        desired.append(item)
    if not mirror:
        desired = current + [item for item in desired if item["key"] not in existing]
    order = _keys(desired)
    moves: list[tuple[str, str | None]] = []
    if mirror:
        stable = _stable(order, kept + add)
        moves = [(key, order[i - 1] if i else None) for i, key in enumerate(order) if key not in stable]
    result.preview.update(
        items=[{"title": item["title"], "kind": item["kind"]} for item in desired[:_PREVIEW_LIMIT]],
        skipped=media.skipped[:_PREVIEW_LIMIT], removed=[item["title"] for item in removed[:_PREVIEW_LIMIT]],
        item_count=len(desired), skipped_count=len(media.skipped), removed_count=len(removed),
    )
    result.counts.update(added=len(add), removed=len(removed), moved=len(moves),
                         present=len(existing & incoming), skipped=len(media.skipped))
    added = set(add)
    moved = {key for key, _ in moves}
    ports: dict[int, set[str]] = defaultdict(set)
    for item in media.items:
        key = item["key"]
        if key in added or key in existing:
            ports[item["media_id"]].add("added" if key in added else "moved" if key in moved else "present")
    for mid, outcomes in ports.items():
        result.verdicts[mid] = Verdict(next(p for p in ("added", "moved", "present") if p in outcomes), config["name"])
    for mid, reason in media.reasons.items():
        result.verdicts.setdefault(mid, Verdict("skipped", reason))
    return Plan(desired, add, removed, moves)


async def _create(plex: Plex, owner: tuple[str, str], output: tuple[int, str], name: str,
                  marker: str | None, keys: list[str]) -> dict:
    # Persist a unique working name before POST. A timeout or restart between POST and binding
    # can then be reconciled without taking over a user's same-named playlist.
    if not marker:
        marker = f"Programarr pending {secrets.token_hex(16)}"
        db.get().execute("INSERT INTO playlist_outputs (flow_id, node_id, machine, account, pending_title) "
                         "VALUES (?, ?, ?, ?, ?)", (*output, *owner, marker))
    try:
        await plex.write_playlist_items(owner[0], keys, create=marker)
    except PlexError:
        found = await _target(plex, name, None, marker)
        if not found:
            raise
        return found
    found = await _target(plex, name, None, marker)
    if not found:
        raise PlexError("Plex did not confirm the new playlist")
    return found


async def _write(plex: Plex, owner: tuple[str, str], output: tuple[int, str], name: str,
                 target: dict | None, marker: str | None, current: list[dict], plan: Plan) -> None:
    """Add and verify before any removals. Always use fresh playlist entry IDs for moves."""
    pending = plan.add
    if target is None:
        target = await _create(plex, owner, output, name, marker, pending[:_BATCH])
        current = await _entries(plex, _id(target["ratingKey"]), target)
        if _keys(current) != pending[:_BATCH]:
            raise PlexError("Plex did not confirm the initial playlist entries")
        pending = pending[_BATCH:]
        marker = target["title"]
    key = _id(target["ratingKey"])
    if marker:
        bound = db.get().execute("UPDATE playlist_outputs SET playlist_id=?, pending_title=NULL "
                                 "WHERE flow_id=? AND node_id=? AND pending_title=?", (key, *output, marker))
        if not bound.rowcount:
            raise PlexError("Playlist output changed during creation")
    if target["title"] != name:
        try:
            await plex.rename_playlist(key, name)
        except PlexError:
            if (await _target(plex, name, key, None))["title"] != name:
                raise
        else:
            if (await _target(plex, name, key, None))["title"] != name:
                raise PlexError("Plex did not confirm the playlist name")
    if not (pending or plan.remove or plan.moves):
        return
    expected = _keys(current) + pending
    before = [(i["key"], i["entry"]) for i in current]
    for start in range(0, len(pending), _BATCH):
        jobs.progress(message="Adding to the Plex playlist")
        batch = pending[start:start + _BATCH]
        try:
            await plex.write_playlist_items(owner[0], batch, playlist_id=key)
        except PlexError:
            if _keys(await _entries(plex, key)) != expected[:len(current) + start + len(batch)]:
                raise
    actual = await _entries(plex, key)
    if _keys(actual) != expected or [(i["key"], i["entry"]) for i in actual[:len(current)]] != before:
        raise PlexError("Playlist changed or additions were incomplete. No entries removed.")
    for item in plan.remove:
        jobs.progress(message="Removing from the Plex playlist")
        try:
            await plex.remove_playlist_entry(key, item["entry"])
        except PlexError:
            if any(i["entry"] == item["entry"] for i in await _entries(plex, key)):
                raise
    removed = {i["entry"] for i in plan.remove}
    ids = {i["key"]: i["entry"] for i in actual if i["entry"] not in removed}
    for item_key, after_key in plan.moves:
        jobs.progress(message="Ordering the Plex playlist")
        try:
            await plex.move_playlist_entry(key, ids[item_key], ids[after_key] if after_key else None)
        except PlexError:
            entries = [i["entry"] for i in await _entries(plex, key)]
            after = ids[after_key] if after_key else None
            if after and after not in entries:
                raise
            position = entries.index(after) + 1 if after else 0
            if position >= len(entries) or entries[position] != ids[item_key]:
                raise
    if (plan.moves or plan.remove) and _keys(await _entries(plex, key)) != _keys(plan.desired):
        raise PlexError("Plex did not confirm the final playlist order. Run again to reconcile.")


async def _partial(plex: Plex, output: tuple[int, str], name: str, plan: Plan, media: playlist_media.Resolution,
                   result: Result, reason: str) -> Result:
    """A failed write may have reached Plex. Only credit changes visible on a fresh read."""
    saved = db.get().one("SELECT playlist_id, pending_title FROM playlist_outputs WHERE flow_id=? AND node_id=?", output)
    try:
        target = await _target(plex, name, saved["playlist_id"], saved["pending_title"]) if saved else None
        actual = await _entries(plex, _id(target["ratingKey"]), target) if target else []
    except PlexError:
        target = None
        actual = []
        reason += " Could not verify the final state. Some changes may already be saved."
    keys = set(_keys(actual))
    entries = {item["entry"] for item in actual}
    added = set(plan.add) & keys
    removed = sum(item["entry"] not in entries for item in plan.remove) if target else 0
    predecessors = {item["key"]: actual[i - 1]["key"] if i else None for i, item in enumerate(actual)}
    moved = {key for key, after in plan.moves if key in keys and predecessors[key] == after}
    pending_moves = {key for key, _ in plan.moves} - moved
    missing = set(plan.add) - added
    failed = len(missing | pending_moves) + len(plan.remove) - removed
    if added or removed or moved:
        reason += " Plex saved some changes. Run again to reconcile."
    result.notes.append(f"Plex playlist: {reason}")
    result.preview.update(action="Partial" if added or removed or moved else "Failed", frozen=reason)
    result.counts.update(added=len(added), removed=removed, moved=len(moved), failed=max(1, failed))
    # A title can have several episodes, or its addition can succeed before a move fails.
    # Keep confirmed additions in the title trace and flag the remaining work in the detail.
    confirmed = {item["media_id"] for item in media.items if item["key"] in added}
    for item in media.items:
        mid = item["media_id"]
        if item["key"] in missing or item["key"] in pending_moves:
            result.verdicts[mid] = Verdict("added" if mid in confirmed else "failed", reason)
    return result


async def send(flow_id: int, node_id: str, config: dict, titles: list[Title], dry: bool,
               incomplete: str | None, released: dict[str, int] | None = None) -> Result:
    result = Result()
    if incomplete:
        return result.freeze(titles, f"Incomplete input. {incomplete}")
    plex = Plex.from_settings()
    output = flow_id, node_id
    async with _locks.hold(plex.url):
        try:
            owner = await plex.playlist_owner()
            saved = db.get().one("SELECT * FROM playlist_outputs WHERE flow_id=? AND node_id=?", output)
            if saved and (saved["machine"], saved["account"]) != owner:
                raise PlexError("This playlist belongs to a different Plex server or owner")
            marker = saved["pending_title"] if saved else None
            name = config["name"]
            media = await playlist_media.resolve(plex, titles, config if config["mode"] == "mirror"
                                                 else {**config, "max_items": 0})
            if media.incomplete:
                return result.freeze(titles, f"Incomplete playlist input. {media.skipped[-1]}")
            # Resolving large shows may take time. Plan against the latest edits immediately before writing.
            target = await _target(plex, name, saved["playlist_id"] if saved else None, marker)
            current = await _entries(plex, _id(target["ratingKey"]), target) if target else []
            plan = _plan(current, media, config, result)
            if config["mode"] == "mirror" and plan.remove:
                # Titles, not entries: a show that leaves can take hundreds of episodes along.
                held, wanted = _titles(current), set(_keys(media.items))
                key, after = f"playlist:{node_id}", len({item["media_id"] for item in media.items})
                if holds.too_few(key, len(held), after, released):
                    stay = _titles([item for item in current if item["key"] in wanted])
                    result.held = holds.hold(key, name, len(held), after,
                                             [title for title_key, title in held.items() if title_key not in stay])
                    return result.freeze(titles, f"Nothing removed, {result.held.reason}")
            if not target and not plan.desired:
                return result
            if not target:
                result.preview["action"] = "Create"
            elif plan.add or plan.remove or plan.moves or target["title"] != name or marker:
                result.preview["action"] = "Update"
            else:
                return result
            if not dry:
                try:
                    await _write(plex, owner, output, name, target, marker, current, plan)
                except PlexError as exc:
                    return await _partial(plex, output, name, plan, media, result, str(exc))
        except PlexError as exc:
            return result.freeze(titles, str(exc), failed=True)
    return result
