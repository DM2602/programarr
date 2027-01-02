"""The Radarr and Sonarr outputs: add new titles with their tags, compare with MDBList.

Titles in Plex, Radarr or Sonarr stay as they are: no tags afterwards. New ones need room in the root folder and stay
within a limit per run and per day. A dry run reads Radarr and Sonarr but writes nothing.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .. import arr, db, jobs
from ..arr import library, limits
from ..media import mdblist
from ..media import store as media_store
from ..lists import runs
from ..lists.base import SourceError
from .nodes import ArrOutput, Title, Verdict, by_rank


@dataclass
class Sent:
    verdicts: dict[int, Verdict] = field(default_factory=dict)
    counts: dict[str, int] = field(default_factory=lambda: {key: 0 for key in
                                                             ("added", "tagged", "present", "skipped", "failed")})
    notes: list[str] = field(default_factory=list)

    def put(self, title: Title, port: str, detail: str) -> None:
        self.verdicts[title.media_id] = Verdict(port, detail)
        self.counts[port] += 1


async def send(node: ArrOutput, config: dict, titles: list[Title], dry_run: bool, day: limits.Day) -> Sent:
    """day: what the outputs of this run, and all flows before it, leave of the titles for today."""
    service = node.service
    name = arr.label(service)
    kind = "movie" if service == "radarr" else "show"
    sent = Sent()
    if not titles:
        return sent
    try:
        excluded = await library.exclusions(service)
        options = await library.options(service)
    except arr.ArrError as exc:
        for title in titles:
            sent.put(title, "failed", str(exc))
        sent.notes.append(str(exc))
        return sent
    profile = next((row["name"] for row in options["profiles"] if row["id"] == config["quality_profile"]),
                   f"profile {config['quality_profile']}")
    if not library.root_folder(options, config["root_folder"]):
        message = f"{name} has no root folder {config['root_folder']}"
        for title in titles:
            sent.put(title, "failed", message)
        sent.notes.append(message)
        return sent
    in_plex = media_store.in_plex([title.media_id for title in titles])
    known: set[int] | None = None  # what Radarr or Sonarr has, loaded once at the first eligible title
    index_error: str | None = None
    no_room: str | None = None  # why the root folder takes nothing, looked up at the first new title
    tag_ids: list[int] | None = None  # looked up (and created) with the first title added
    added = 0
    limits_reached: list[str] = []
    ordered = by_rank(titles)
    for index, title in enumerate(ordered):
        jobs.progress(index, len(ordered), f"{name}: {title.media.get('title')}")
        media = title.media
        if media["kind"] != kind:
            sent.put(title, "skipped", "Not a movie" if kind == "movie" else "Not a show")
            continue
        if title.media_id in in_plex:
            sent.put(title, "present", "In Plex")
            continue
        if service == "sonarr" and not media.get("tvdb_id"):
            media = title.media = {**media, "tvdb_id": await media_store.fill_tvdb(title.media_id)}
        external = media.get("tmdb_id") if service == "radarr" else media.get("tvdb_id")
        if not external:
            sent.put(title, "skipped", "No TVDB ID" if service == "sonarr" else "No TMDB ID")
            continue
        external_id = int(external)
        if external_id in excluded:
            sent.put(title, "skipped", f"On the {name} exclusion list")
            continue
        if known is None:
            try:
                known = set(await library.index(service, fresh=True))
            except arr.ArrError as exc:
                known = set()
                index_error = str(exc)
                sent.notes.append(index_error)
        if index_error is not None:
            sent.put(title, "failed", index_error)
            continue
        if external_id in known:  # tags only go on with a new title
            sent.put(title, "present", "")
            continue
        if no_room is None:
            no_room = await limits.no_room(service, config["root_folder"])
            if no_room:
                sent.notes.append(f"{name}: nothing added, {no_room[0].lower()}{no_room[1:]}")
            if not dry_run:
                await limits.report(service, config["root_folder"], no_room)
        if no_room:
            sent.put(title, "skipped", no_room)
            continue
        if added >= config["limit"]:
            sent.put(title, "skipped", f"Over the limit of {config['limit']} new titles per run")
            limits_reached.append(f"{name}: limit of {config['limit']} new titles reached")
            continue
        if full := day.full():
            sent.put(title, "skipped", f"Over the limit of {full} new titles per day (all flows)")
            limits_reached.append(f"{name}: limit of {full} new titles per day reached (all flows)")
            continue
        detail = f"{profile}, {config['root_folder']}"
        if dry_run:
            known.add(external_id)
            added += 1
            day.add()
            sent.put(title, "added", detail)
            continue
        try:
            if tag_ids is None:
                tag_ids = list((await library.tags(service, config["tags"], create=True))[0].values())
            if service == "radarr":
                await library.add_movie(media, config, tag_ids)
            else:
                await library.add_series(media, config, tag_ids)
        except arr.ArrError as exc:
            sent.put(title, "failed", str(exc))
            continue
        known.add(external_id)
        added += 1
        day.add()
        sent.put(title, "added", detail)
    sent.notes.extend(dict.fromkeys(limits_reached))
    return sent


async def _read_list(ref: str, flow_run_id: int) -> dict:
    """One MDBList list as matched titles: {"run", "error", "titles": [(media id, kind)]}."""
    try:
        params = runs.prepare("mdblist", {"list": ref, "limit": 1000})
    except SourceError as exc:
        return {"run": None, "error": str(exc), "titles": []}
    outcome = await runs.preview("mdblist", params, flow_run_id=flow_run_id)
    if outcome["outcome"] == "error":
        return {"run": outcome["run"], "error": outcome["message"], "titles": []}
    rows = db.get().query(
        "SELECT e.media_id, m.kind FROM parser_entries e JOIN media_cache m ON m.id=e.media_id "
        "WHERE e.run_id=? AND e.status='matched'", (outcome["run"],))
    return {"run": outcome["run"], "error": None, "titles": [(row["media_id"], row["kind"]) for row in rows]}


async def compare(node: ArrOutput, config: dict, titles: list[Title], flow_run_id: int,
                  read: dict[str, dict] | None = None) -> dict | None:
    """The titles that reached the output against MDBList lists (the import lists Radarr and Sonarr use).

    read keeps the lists already read in this run, so two outputs comparing with one list read it once.
    """
    if not config.get("compare"):
        return None
    read = read if read is not None else {}
    kind = "movie" if node.service == "radarr" else "show"
    lists = []
    listed: set[int] = set()
    for ref in config["compare"]:
        if ref not in read:
            read[ref] = await _read_list(ref, flow_run_id)
        found = read[ref]
        lists.append({"ref": ref, "name": mdblist.cached_list_name(ref), "run": found["run"], "error": found["error"]})
        listed.update(media_id for media_id, media_kind in found["titles"] if media_kind == kind)
    flow = {title.media_id for title in titles if title.media.get("kind") == kind}
    return {
        "lists": lists,
        "both": sorted(flow & listed),
        "flow_only": sorted(flow - listed),
        "list_only": sorted(listed - flow),
    }
