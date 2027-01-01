"""Keep a static MDBList in sync with one flow output. A dry run only reads the remote list."""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

from .. import db, jobs
from ..media import mdblist
from ..media.mdblist import MdblistError
from . import holds
from .nodes import Title, Verdict, by_rank

Item = tuple[str, int]  # media kind and TMDB id (the numbers overlap)
PORTS = ("added", "removed", "present", "failed")


@dataclass
class Result:
    counts: dict[str, int] = field(default_factory=lambda: dict.fromkeys(PORTS, 0))
    verdicts: dict[int, Verdict] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    list_id: int | None = None
    held: holds.Hold | None = None  # a mirror that would have lost most of its titles


async def _write(method: str, path: str, body: dict) -> dict:
    data = await mdblist.request(method, path, body=body)
    if not isinstance(data, dict) or data.get("error") or data.get("success") is False:
        raise MdblistError(f"MDBList did not confirm {path}")
    return data


async def _description(list_id: int, name: str, value: str, result: Result) -> None:
    # The public API only guarantees name and privacy. Some servers silently ignore description.
    path = f"/lists/{list_id}"
    try:
        data = await mdblist.request("GET", path)
        row = data[0] if isinstance(data, list) and data else data
        if isinstance(row, dict) and row.get("description") == value:
            return
        updated = await _write("PUT", path, {"name": name, "description": value})
        if updated.get("description") == value:
            return
        data = await mdblist.request("GET", path)
        row = data[0] if isinstance(data, list) and data else data
        if isinstance(row, dict) and row.get("description") == value:
            return
    except MdblistError as exc:
        result.notes.append(f"MDBList: could not confirm the description ({exc})")
        return
    result.notes.append("MDBList did not confirm the description. It is saved in the flow.")


async def _items(list_id: int) -> set[Item]:
    current: set[Item] = set()
    offset = 0
    while True:
        data, more = await mdblist.list_page(str(list_id), offset, mdblist.LIST_PAGE, unified=False)
        if isinstance(data, dict) and isinstance(data.get("items"), list):
            data = data["items"]
        if isinstance(data, list):
            groups = [("", data)]
        elif isinstance(data, dict) and not data.get("error") and ("movies" in data or "shows" in data):
            groups = [("movie", data.get("movies", [])), ("show", data.get("shows", []))]
        else:
            raise MdblistError("MDBList: could not read the static list")
        before = len(current)
        for default, rows in groups:
            if not isinstance(rows, list):
                raise MdblistError("MDBList: invalid list items")
            for row in rows:
                if not isinstance(row, dict):
                    raise MdblistError("MDBList: invalid list item")
                kind = row.get("mediatype") or default
                ids = row.get("ids") or {}
                if not isinstance(ids, dict):
                    raise MdblistError("MDBList: invalid item identifiers")
                number = ids.get("tmdb") or row.get("tmdb_id") or row.get("id")
                if kind not in ("movie", "show") or not str(number).isdigit() or int(number) <= 0:
                    raise MdblistError("MDBList: cannot identify a list item")
                current.add((kind, int(number)))
                offset += 1
        if not more:
            return current
        if len(current) == before:
            raise MdblistError("MDBList: incomplete list page")


def _known(items: Iterable[Item]) -> dict[Item, dict]:
    """The titles among these list items that are known here."""
    found = {}
    for kind in ("movie", "show"):
        for row in db.get().query_in("SELECT id, tmdb_id, title FROM media_cache WHERE kind=? AND tmdb_id IN ({marks})",
                                     [number for item_kind, number in items if item_kind == kind], before=[kind]):
            found[kind, int(row["tmdb_id"])] = row
    return found


async def _change(list_id: int, action: str, items: list[Item]) -> None:
    body: dict[str, list] = {}
    for kind, number in items:
        body.setdefault(f"{kind}s", []).append({"tmdb": number})
    data = await _write("POST", f"/lists/{list_id}/items/{action}", body)
    key = "added" if action == "add" else "removed"
    counts = data.get(key)
    unknown = data.get("not_found") or {}
    if not isinstance(counts, dict) or not isinstance(unknown, dict) or any(unknown.values()):
        raise MdblistError(f"MDBList could not {action} all titles")
    existing = (data.get("existing") or {}) if action == "add" else {}
    for kind, sent in body.items():
        changed = counts.get(kind, 0)
        already = existing.get(kind, 0) if isinstance(existing, dict) else 0
        if not isinstance(changed, int) or not isinstance(already, int) or changed + already < len(sent):
            raise MdblistError(f"MDBList did not confirm all {kind} for {action}")


async def send(flow_id: int, node_id: str, config: dict, titles: list[Title], dry: bool,
               incomplete: str | None, released: dict[str, int] | None = None) -> Result:
    result = Result()
    if incomplete:
        result.notes.append(f"MDBList unchanged: {incomplete}")
        for title in titles:
            result.verdicts[title.media_id] = Verdict("skipped", "Incomplete source")
        return result
    database = db.get()
    managed = config["target"] == "managed"
    list_id = database.scalar("SELECT list_id FROM mdblist_outputs WHERE flow_id=? AND node_id=?",
                              (flow_id, node_id)) if managed else int(config["target"])
    name = config["name"]
    jobs.progress(message=f"MDBList: {name or list_id}")
    try:
        wanted = {}
        for title in by_rank(titles):
            number = title.media.get("tmdb_id")
            if not number or title.media["kind"] not in ("movie", "show"):
                raise MdblistError("MDBList: cannot identify an incoming title")
            wanted[(title.media["kind"], int(number))] = title.media_id
        if list_id:
            owned = await mdblist.my_lists()
            row = next((item for item in owned if item["id"] == list_id and not item["dynamic"]), None)
            if row is None:
                raise MdblistError("MDBList: select a static list owned by this account")
            current = await _items(list_id)
            leaving = current - wanted.keys() if config["sync"] == "mirror" else set()
            if leaving and holds.too_few(f"mdblist:{node_id}", len(current), len(wanted), released):
                known = _known(leaving)
                names = sorted(known.get(item, {}).get("title") or f"TMDB {item[0]} {item[1]}" for item in leaving)
                result.list_id = list_id
                result.held = holds.hold(f"mdblist:{node_id}", name or row["name"], len(current), len(wanted), names)
                result.notes.append(f"MDBList unchanged: {result.held.reason}")
                for title in titles:
                    result.verdicts[title.media_id] = Verdict("skipped", result.held.reason)
                return result
            if not dry and name and name != row["name"]:
                await _write("PUT", f"/lists/{list_id}", {"name": name})
            name = name or row["name"]
        else:
            current = set()
            if not dry:
                created = await _write("POST", "/lists/user/add", {"name": name, "private": config["private"]})
                list_id = created.get("id")
                if not isinstance(list_id, int) or list_id <= 0:
                    raise MdblistError("MDBList did not return a new list ID")
                database.execute("INSERT INTO mdblist_outputs (flow_id, node_id, list_id) VALUES (?,?,?)",
                                 (flow_id, node_id, list_id))
        result.list_id = list_id
        if not dry and config["description"]:
            await _description(list_id, name, config["description"], result)
        add = [item for item in wanted if item not in current]
        remove = sorted(current - wanted.keys()) if config["sync"] == "mirror" else []
        for item, media_id in wanted.items():
            if item in current:
                result.verdicts[media_id] = Verdict("present", name)
                result.counts["present"] += 1
        # Add before removing so an unsuccessful add never empties the list.
        # List members outside the flow may have a local title to show in the removal trace.
        media_ids = {**wanted, **{item: row["id"] for item, row in _known(remove).items()}}
        for action, items, port in (("add", add, "added"), ("remove", remove, "removed")):
            for start in range(0, len(items), mdblist.BATCH):
                batch = items[start:start + mdblist.BATCH]
                jobs.progress(message=f"MDBList: {action} {len(batch)} titles")
                if not dry:
                    await _change(list_id, action, batch)
                result.counts[port] += len(batch)
                for kind, number in batch:
                    media_id = media_ids.get((kind, number))
                    if media_id:
                        result.verdicts[media_id] = Verdict(port, name)
    except MdblistError as exc:
        result.notes.append(f"MDBList: {exc}")
        for title in titles:
            if title.media_id not in result.verdicts:
                result.verdicts[title.media_id] = Verdict("failed", str(exc))
                result.counts["failed"] += 1
        result.counts["failed"] = max(1, result.counts["failed"])
    return result
