"""Runs a flow: reads the sources, sends each title through the filters and hands the rest to the outputs:
Radarr, Sonarr, MDBList and Plex collections (after Radarr and Sonarr, so titles they just added can be queued).

Every title leaves a trace per node (port and detail), so the run page can show its path.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import asdict, dataclass, field, replace

from .. import arr, db, jobs, notify, plex_values, plex_versions, services
from ..arr import library as arr_library
from ..collections import grouped as grouped_collections
from ..collections import store as collection_store
from ..collections import sync as collection_sync
from ..lists import exclusions as exclusion_sync
from ..lists import runs as list_runs
from ..lists.flixpatrol import SECTIONS
from ..media import mdblist, normalize
from ..media import store as media_store
from ..media.tmdb import TmdbError
from ..plex import MovieState, Plex, PlexError
from ..util import event
from . import graph as graphs
from . import mdblist_output, outputs, playlist_output, store
from .holds import Hold, reason
from .nodes import (
    ArrOutput,
    ArrSource,
    CollectionOutput,
    Filter,
    GroupedCollectionsOutput,
    MdblistOutput,
    PlaylistOutput,
    PlexFileFilter,
    PlexFilter,
    PlexItem,
    PlexLibraryFilter,
    PlexMetadataFilter,
    PlexMovieFilter,
    PlexSource,
    RatingFilter,
    Title,
    one_movie,
    value_name,
)

COLLECTION_TOTALS = ("added", "removed", "queued")

log = logging.getLogger("programarr.flows")

_jobs: dict[int, int] = {}  # flow id -> job id while queued or running


class FlowError(Exception):
    """A flow cannot run; the message is meant for the UI."""


def busy(flow_id: int) -> bool:
    job_id = _jobs.get(flow_id)
    if job_id is None:
        return False
    row = db.get().one("SELECT status FROM jobs WHERE id=?", (job_id,))
    if row and row["status"] in ("queued", "running"):
        return True
    _jobs.pop(flow_id, None)
    return False


def start(flow_id: int, trigger: str = "manual", dry_run: bool | None = None,
          released: dict[str, int] | None = None) -> int:
    """Queue a run in the flows lane; raises FlowError when it cannot start. `released` are the mirrors that may lose
    most of their titles in this run (store.release)."""
    flow = store.get(flow_id)
    if flow is None:
        raise FlowError("Flow not found")
    if busy(flow_id):
        raise FlowError("This flow is running")
    if trigger == "manual":
        checked = graphs.check(flow["graph"])
        if not checked.ok:
            raise FlowError(f"Fix the flow first: {checked.problems[0].message}")
    dry = bool(flow["dry_run"]) if dry_run is None else bool(dry_run)
    title = f"{'Dry run' if dry else 'Run'}: {flow['name']}"
    job_id = jobs.runner.submit("flow", title, run, flow_id, trigger, dry, released, lane="flows")
    _jobs[flow_id] = job_id
    return job_id


def start_due(now: int) -> int:
    """Called by the scheduler: queue every flow whose time has come."""
    started = 0
    for flow in store.due(now):
        store.scheduled(flow, now)
        if busy(flow["id"]):
            continue
        try:
            start(flow["id"], trigger="schedule")
            started += 1
        except FlowError as exc:
            log.warning("Flow %s: %s", flow["name"], exc)
    return started


# -- running ---------------------------------------------------------------------------------------

async def run(flow_id: int, trigger: str = "manual", dry_run: bool | None = None,
              released: dict[str, int] | None = None) -> dict:
    database = db.get()
    flow = store.get(flow_id)
    if flow is None:
        return {"run": None, "outcome": "error", "message": "Flow not found"}
    dry = bool(flow["dry_run"]) if dry_run is None else bool(dry_run)
    checked = graphs.check(flow["graph"])
    infos = graphs.summaries(checked)
    run_id = database.execute(
        "INSERT INTO flow_runs (flow_id, flow_version, trigger, dry_run, started_at, status, stats) "
        "VALUES (?,?,?,?,?, 'running', ?)",
        (flow_id, flow["version"], trigger, int(dry), db.now(), db.dumps({"nodes": infos, "order": checked.order})),
    ).lastrowid
    notes: list[str] = []
    try:
        if not checked.ok:
            raise FlowError("Fix the flow first: " + "; ".join(problem.message for problem in checked.problems[:3]))
        with arr.flow_requests():
            stats = await _execute(run_id, flow_id, checked, infos, dry, notes, released)
    except (FlowError, arr.FlowUnavailable) as exc:
        _finish(run_id, "error", None, notes, str(exc))
        await _notify(flow, run_id, dry, "error", {}, str(exc))
        return {"run": run_id, "outcome": "error", "dry_run": dry, "message": str(exc)}
    except jobs.Cancelled:
        _finish(run_id, "error", None, notes, "Cancelled")
        raise
    except Exception as exc:
        log.exception("Flow %s failed", flow["name"])
        _finish(run_id, "error", None, notes, f"Error: {exc}")
        await _notify(flow, run_id, dry, "error", {}, str(exc))
        raise
    totals = stats["totals"]
    status = "partial" if notes or totals["failed"] or stats["collection_totals"].get("failed") else "ok"
    _finish(run_id, status, stats, notes, None)
    message = _message(dry, totals, stats["collection_totals"], bool(stats["collections"]),
                       stats["mdblist"], stats["playlists"], bool(stats["held"]))
    if status == "partial":
        event("warning", "flows", f"{flow['name']}: {message}; {'; '.join(notes[:2])}" if notes else message)
    await _notify(flow, run_id, dry, status, totals, None, stats)
    return {"run": run_id, "outcome": status, "dry_run": dry, "message": message, **totals,
            "collections": stats["collection_totals"], "mdblist": stats["mdblist"], "playlists": stats["playlists"]}


def _finish(run_id: int, status: str, stats: dict | None, notes: list[str], error: str | None) -> None:
    values = {"status": status, "finished_at": db.now(), "error": error, "notes": db.dumps(notes) if notes else None}
    if stats is not None:
        values["stats"] = db.dumps(stats)
    db.get().update("flow_runs", "id", run_id, values)


def _rank(entry: dict, extra: dict) -> int | None:
    value = extra.get("rank")
    if isinstance(value, int) and value > 0:
        return value
    return entry["position"] or None


def _merge(checked: graphs.Checked, node_id: str, sent: dict[str, dict[str, dict[int, Title]]]) -> dict[int, Title]:
    """The titles on all connections into a node; a title from several lists keeps its best position."""
    merged: dict[int, Title] = {}
    for edge in checked.inputs(node_id):
        for media_id, title in sent.get(edge["source"], {}).get(edge["port"], {}).items():
            current = merged.get(media_id)
            if current is None:
                merged[media_id] = title
            else:
                if title.rank is not None and (current.rank is None or title.rank < current.rank):
                    current = replace(current, rank=title.rank)
                if not title.picked <= current.picked:  # the copies of either way in will do
                    current = replace(current, picked=current.picked | title.picked)
                merged[media_id] = current
    return merged


async def _read(run_id: int, node_id: str, source: str, config: dict, info: dict, notes: list[str],
                trace: dict[tuple[int, str], tuple[str | None, str]]) -> tuple[dict[int, Title], dict]:
    jobs.progress(message=f"Reading {info['summary'] or info['label']}")
    outcome = await list_runs.preview(source, config, flow_run_id=run_id)
    adapter = list_runs.adapter(source)
    # Read again: a source can learn its title while reading (MDBList).
    stats: dict = {"run": outcome["run"], "in": 0, "out": {"out": 0}, "name": adapter.name(config),
                   "summary": adapter.describe(config), "values": adapter.values(config)}
    if outcome["outcome"] == "error":
        notes.append(f"{info['label']}: {outcome['message']}")
        stats["error"] = stats["incomplete"] = outcome["message"]
        return {}, stats
    if outcome.get("incomplete"):
        stats["incomplete"] = outcome["incomplete"]
    if outcome.get("ratings_error"):
        stats["ratings_error"] = outcome["ratings_error"]
    entries = db.get().query(
        "SELECT position, extra, media_id, status FROM parser_entries WHERE run_id=? ORDER BY position, id",
        (outcome["run"],))
    counts = {"matched": 0, "uncertain": 0, "failed": 0, "excluded": 0}
    titles: dict[int, Title] = {}
    for entry in entries:
        counts[entry["status"]] = counts.get(entry["status"], 0) + 1
        media_id = entry["media_id"]
        if not media_id:
            continue
        extra = db.loads(entry["extra"], {}) or {}
        rank = _rank(entry, extra)
        if entry["status"] == "matched":
            current = titles.get(media_id)
            if current is None or rank is not None and (current.rank is None or rank < current.rank):
                titles[media_id] = Title(media_id, {}, rank)
                section = SECTIONS.get(extra.get("section") or "")
                trace[(media_id, node_id)] = ("out", f"#{rank} {section}" if rank and section else
                                              f"#{rank}" if rank else "")
        elif (media_id, node_id) not in trace:
            trace[(media_id, node_id)] = (None, "Excluded" if entry["status"] == "excluded"
                                          else "Uncertain match, see the match log")
    rows = {row["id"]: row for row in db.get().query_in("SELECT * FROM media_cache WHERE id IN ({marks})", titles)}
    for media_id, title in list(titles.items()):
        if media_id in rows:
            title.media = rows[media_id]
        else:
            titles.pop(media_id)
    stats.update({"entries": counts, "in": len(entries), "out": {"out": len(titles)}})
    return titles, stats


async def _media_for_item(row: dict) -> int | None:
    """The media id of a Plex title, by TMDB ID or else through TMDB's lookup of its IMDb or TVDB ID."""
    kind = "movie" if row["type"] == "movie" else "show"
    if row["tmdb_id"]:
        try:
            return await media_store.ensure(kind, int(row["tmdb_id"]))
        except ValueError:
            pass
    if row["imdb_id"]:
        found = await media_store.by_external("imdb_id", row["imdb_id"], kind)
        if found:
            return found
    if row["tvdb_id"] and kind == "show":
        try:
            return await media_store.by_external("tvdb_id", int(row["tvdb_id"]), kind)
        except ValueError:
            return None
    return None


async def _read_plex(node_id: str, config: dict, notes: list[str], trace: dict[tuple[int, str], tuple[str | None, str]],
                     ratings: bool) -> tuple[dict[int, Title], dict]:
    """Every title of one Plex library, with TMDB's details (cached for a month) for the filters."""
    database = db.get()
    lib = database.one("SELECT title, baseline_at FROM libraries WHERE key=?", (config["library"],))
    name = lib["title"] if lib else "Plex library"
    rows = database.query("SELECT key, type, title, tmdb_id, tvdb_id, imdb_id FROM items "
                          "WHERE library_key=? AND gone=0 AND type IN ('movie','show') ORDER BY sort_title, title",
                          (config["library"],))
    stats: dict = {"run": None, "in": len(rows), "out": {"out": 0}, "name": name, "summary": name}
    jobs.progress(0, len(rows), f"Reading {name}")
    done = 0
    errors: list[str] = []
    pending = iter(enumerate(rows))
    found: list[int | None] = [None] * len(rows)

    async def resolve() -> None:
        nonlocal done
        for index, row in pending:
            try:
                found[index] = await _media_for_item(row)
            except TmdbError as exc:
                errors.append(str(exc))
            done += 1
            if done % 25 == 0:
                jobs.progress(done, len(rows), f"Reading {name}")

    tasks = [asyncio.create_task(resolve()) for _ in range(min(6, len(rows)))]
    try:
        await asyncio.gather(*tasks)
    except BaseException:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise
    copies: dict[int, list[PlexItem]] = {}
    for row, media_id in zip(rows, found, strict=True):
        if media_id:
            copies.setdefault(media_id, []).append(PlexItem(config["library"], row["key"]))
    media_ids = list(copies)
    excluded_set = normalize.excluded_ids(media_ids)
    kept_ids = [media_id for media_id in media_ids if media_id not in excluded_set]
    if ratings and kept_ids:
        jobs.progress(len(rows), len(rows), "Loading ratings")
        try:
            await mdblist.refresh_ratings(kept_ids)
        except mdblist.MdblistError as exc:
            notes.append(f"Ratings: {exc}")
            stats["ratings_error"] = str(exc)
    media = {row["id"]: row for row in database.query_in("SELECT * FROM media_cache WHERE id IN ({marks})", media_ids)}
    # Count source rows, not unique titles. Several editions can resolve to the same media id.
    failed = sum(not media_id or media_id not in media for media_id in found)
    if failed:
        reason = f"{failed} title{'s' if failed != 1 else ''} without TMDB details"
        stats["incomplete"] = reason
        notes.append(f"{name}: {reason}" + (f" ({errors[0]})" if errors else ""))
    if lib is None:
        stats["incomplete"] = "library not found"
    elif lib["baseline_at"] is None:
        stats["incomplete"] = "library has not been synced"
    excluded = 0
    titles: dict[int, Title] = {}
    for media_id in media_ids:
        if media_id not in media:
            continue
        if media_id in excluded_set:
            excluded += 1
            trace[(media_id, node_id)] = (None, "Excluded")
            continue
        titles[media_id] = Title(media_id, media[media_id], None, in_plex=True,
                                 copies=tuple(sorted(copies[media_id])))
        trace[(media_id, node_id)] = ("out", "")
    stats.update({"out": {"out": len(titles)}, "entries": {"matched": len(titles), "uncertain": 0,
                                                         "failed": failed, "excluded": excluded}})
    return titles, stats


async def _media_for_arr(kind: str, row: dict) -> int | None:
    """The media id of a Radarr movie or Sonarr series, matching by TMDB, TVDB or IMDb ID."""
    media_id: int | None = None
    if row.get("tmdb_id"):
        media_id = await media_store.ensure(kind, int(row["tmdb_id"]))
    if media_id is None and kind == "show" and row.get("tvdb_id"):
        media_id = await media_store.by_external("tvdb_id", int(row["tvdb_id"]), "show")
    if media_id is None and row.get("imdb_id"):
        media_id = await media_store.by_external("imdb_id", str(row["imdb_id"]), kind)
    if media_id is not None and kind == "show" and row.get("tvdb_id"):
        media_store.note_tvdb(media_id, row["tvdb_id"])
    return media_id


async def _read_arr(node_id: str, node_type: ArrSource, config: dict, notes: list[str],
                    trace: dict[tuple[int, str], tuple[str | None, str]], ratings: bool,
                    arr_catalogs: dict[str, list[dict]], arr_tags: dict[str, dict[str, int]]) -> tuple[dict[int, Title], dict]:
    """Filtered titles from Radarr or Sonarr, resolved to media_cache via TMDB."""
    service = node_type.service
    name = node_type.source_name(config)
    stats: dict = {"run": None, "in": 0, "out": {"out": 0}, "name": name, "summary": node_type.summary(config)}
    jobs.progress(message=f"Reading {name}")
    try:
        if service not in arr_catalogs:
            arr_catalogs[service] = await arr_library.catalog(service, fresh=True)
        if config["tags_mode"] != "any" and config["tags"] and service not in arr_tags:
            opts = await arr_library.options(service, fresh=True)
            arr_tags[service] = {str(tag["label"]).lower(): int(tag["id"]) for tag in opts.get("tags") or []}
            stats["summary"] = node_type.summary(config)
    except arr.ArrError as exc:
        notes.append(f"{node_type.label}: {exc}")
        stats["error"] = stats["incomplete"] = str(exc)
        return {}, stats

    tag_ids = arr_tags.get(service, {})
    filtered = [row for row in arr_catalogs[service] if node_type.matches(config, row, tag_ids)]
    filtered.sort(key=lambda row: (row["sort_title"], row["title"].lower(), row["id"] or 0))
    stats["in"] = len(filtered)
    jobs.progress(0, len(filtered), f"Reading {name}")

    done = 0
    errors: list[str] = []
    pending = iter(enumerate(filtered))
    found: list[int | None] = [None] * len(filtered)

    async def resolve() -> None:
        nonlocal done
        for index, row in pending:
            try:
                found[index] = await _media_for_arr(node_type.kind, row)
            except TmdbError as exc:
                errors.append(str(exc))
            done += 1
            if done % 25 == 0:
                jobs.progress(done, len(filtered), f"Reading {name}")

    tasks = [asyncio.create_task(resolve()) for _ in range(min(6, len(filtered)))]
    try:
        await asyncio.gather(*tasks)
    except BaseException:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise

    chosen: dict[int, dict] = {}
    excluded = 0
    failed = 0
    for row, media_id in zip(filtered, found, strict=True):
        if media_id is None:
            failed += 1
            continue
        if media_id in chosen:
            continue
        if normalize.excluded(media_id):
            excluded += 1
            trace[(media_id, node_id)] = (None, "Excluded")
            continue
        chosen[media_id] = row

    media_ids = list(chosen)
    if ratings and media_ids:
        jobs.progress(len(filtered), len(filtered), "Loading ratings")
        try:
            await mdblist.refresh_ratings(media_ids)
        except mdblist.MdblistError as exc:
            notes.append(f"Ratings: {exc}")
            stats["ratings_error"] = str(exc)

    media = {row["id"]: row for row in db.get().query_in("SELECT * FROM media_cache WHERE id IN ({marks})", media_ids)}
    titles: dict[int, Title] = {}
    for media_id in media_ids:
        if media_id in media:
            titles[media_id] = Title(media_id, media[media_id], None)
            trace[(media_id, node_id)] = ("out", f"({node_type.detail(chosen[media_id])})")
        else:
            failed += 1
    if errors:
        word = "title" if len(errors) == 1 else "titles"
        notes.append(f"{node_type.label}: {len(errors)} {word} without TMDB details ({errors[0]})")
    unresolved = failed - len(errors)
    if unresolved > 0:
        word = "title" if unresolved == 1 else "titles"
        notes.append(f"{node_type.label}: {unresolved} {word} could not be matched on TMDB")
    if failed > 0:
        word = "title" if failed == 1 else "titles"
        if failed == len(errors):
            stats["incomplete"] = f"{len(errors)} {word} without TMDB details"
        else:
            stats["incomplete"] = f"{failed} {word} could not be matched on TMDB"
    stats.update({
        "out": {"out": len(titles)},
        "entries": {"matched": len(titles), "uncertain": 0, "failed": failed, "excluded": excluded},
    })
    return titles, stats


@dataclass
class Listing:
    """The movies of a library as Plex listed them in this run, by item key. Plays belong to one account, so
    they stay here and never go to media_cache."""
    name: str
    movies: dict[str, MovieState] = field(default_factory=dict)
    error: str | None = None  # the listing broke off; the movies are those of the pages before
    values: plex_values.Reader | None = None  # who acts in them and so on, once a filter asks
    versions: plex_versions.Reader | None = None  # the languages of their files, likewise


async def _list_movies(library: str) -> Listing:
    listing = Listing(db.get().scalar("SELECT title FROM libraries WHERE key=?", (library,)) or "Plex library")
    try:
        jobs.progress(message=f"Reading movies in {listing.name}")
        async for page in Plex.from_settings().movie_states(library):
            listing.movies.update(page)
            jobs.progress(message=f"Reading movies in {listing.name}: {len(listing.movies)}")
    except PlexError as exc:
        listing.error = str(exc)
    return listing


def _library_of(titles: dict[int, Title]) -> str:
    """The only one the titles come from, see PlexLibraryFilter.check_sources."""
    return next(iter(titles.values())).copies[0].library


async def _movie_states(node_id: str, incoming: dict[int, Title], listings: dict[str, Listing], info: dict,
                        notes: list[str], trace: dict[tuple[int, str], tuple[str | None, str]]) -> dict[int, Title]:
    """The titles with what Plex lists about them, for a filter on a Plex library. The filters of a run share one
    listing, read once titles get to the first of them. A movie that is missing in it goes to no output, not
    even No match, and leaves the node incomplete."""
    if not incoming:
        return incoming
    library = _library_of(incoming)
    if library not in listings:
        listings[library] = await _list_movies(library)
    listing = listings[library]
    titles: dict[int, Title] = {}
    unread: list[int] = []
    for media_id, title in incoming.items():
        states = [listing.movies.get(copy.key) for copy in title.copies]
        if None in states:
            unread.append(media_id)
        else:
            files = {copy.key: state.versions for copy, state in zip(title.copies, states, strict=True)}
            titles[media_id] = replace(title, movie=one_movie(states), files=files)
    if unread:
        verb = "read from" if listing.error else "found in"
        for media_id in unread:
            trace[(media_id, node_id)] = (None, f"Not {verb} Plex")
        info["entries"] = {"failed": len(unread)}
        info["incomplete"] = f"{len(unread)} movie{'s' if len(unread) != 1 else ''} not {verb} Plex"
        note = f"{listing.name}: {info['incomplete']}{f' ({listing.error})' if listing.error else ''}"
        if note not in notes:
            notes.append(note)
    return titles


async def _chosen_values(config: dict, library: str, listing: Listing, info: dict, notes: list[str]) -> dict:
    """The settings of a Plex metadata filter with the movies behind each chosen value. What Plex does not answer or
    no longer has leaves the node incomplete: the filter cannot tell who has it."""
    listing.values = listing.values or plex_values.Reader(library, listing.movies)
    rules: list[dict] = []
    failed: dict[tuple[str, str | None], list[str]] = {}  # what went wrong -> the values it concerns
    for rule in config["rules"]:
        label = plex_values.KINDS[rule["kind"]].label
        found = []
        for value in PlexMetadataFilter.chosen(rule):
            jobs.progress(message=f"Reading {label.lower()} {value['name']} in {listing.name}")
            holders = await listing.values.holders(rule["kind"], plex_values.Value(value["id"], value["name"]))
            found.append((value, holders))
            if holders.problem:
                failed.setdefault((holders.problem, holders.error), []).append(f"{label} {value_name(value)}")
        rules.append({**rule, "found": found})
    for (problem, error), names in failed.items():
        text = f"{', '.join(dict.fromkeys(names))} {problem}"
        info["incomplete"] = "; ".join(filter(None, [info.get("incomplete"), text]))
        note = f"{listing.name}: {text}{f' ({error})' if error else ''}"
        if note not in notes:
            notes.append(note)
    return {**config, "rules": rules}


async def _file_languages(node_type: PlexFileFilter, config: dict, incoming: dict[int, Title], listing: Listing,
                          info: dict, notes: list[str]) -> dict[int, Title]:
    """The titles of a Plex file filter with the languages of their files, where an output depends on them. What Plex
    does not answer leaves the node incomplete."""
    asking = [title for title in incoming.values() if node_type.needs_languages(config, title)]
    if not asking:
        return incoming
    listing.versions = listing.versions or plex_versions.Reader(listing.movies)
    read = await listing.versions.read([copy.key for title in asking for copy in title.copies],
                                       f"Reading files in {listing.name}")
    titles = dict(incoming)
    unread = 0
    for title in asking:
        files = {copy.key: read.get(copy.key, listing.movies[copy.key].versions) for copy in title.copies}
        versions = tuple(version for copy in title.copies for version in files[copy.key])
        titles[title.media_id] = replace(title, movie=title.movie._replace(versions=versions), files=files)
        unread += any(copy.key not in read for copy in title.copies)
    if unread:
        text = f"audio and subtitles of {unread} movie{'s' if unread != 1 else ''} not read from Plex"
        info["incomplete"] = "; ".join(filter(None, [info.get("incomplete"), text]))
        note = f"{listing.name}: {text}{f' ({listing.versions.error})' if listing.versions.error else ''}"
        if note not in notes:
            notes.append(note)
    return titles


def _upstream(checked: graphs.Checked, node_id: str) -> set[str]:
    """Every node whose titles can reach this one."""
    reaching: set[str] = set()
    todo = [node_id]
    while todo:
        for edge in checked.inputs(todo.pop()):
            upstream = edge["source"]
            if upstream not in reaching:
                reaching.add(upstream)
                todo.append(upstream)
    return reaching


def _source_of(checked: graphs.Checked, nodes: dict[str, dict], node_id: str) -> str | None:
    """The source behind {list} of an output: the first one (in the flow's order) whose titles can reach it.
    A flow with several chains (one per collection) names each collection after its own source."""
    reaching = _upstream(checked, node_id)
    return next((upstream for upstream in checked.order
                 if upstream in reaching and nodes.get(upstream, {}).get("category") == "source"
                 and nodes[upstream].get("name")), None)


def _incomplete(checked: graphs.Checked, nodes: dict, node_id: str) -> str | None:
    upstream = _upstream(checked, node_id)
    return "; ".join(f"{nodes[key]['label']}: {nodes[key]['incomplete']}" for key in checked.order
                     if key in upstream and nodes[key].get("incomplete")) or None


async def _collections(flow_id: int, checked: graphs.Checked, nodes: dict[str, dict], waiting: list[tuple[str, list[Title]]],
                       waiting_grouped: list[tuple[str, list[Title]]], listings: dict[str, Listing],
                       arr_titles: dict[int, str], dry: bool, notes: list[str],
                       trace: dict[tuple[int, str], tuple[str | None, str]], held: list[Hold],
                       released: dict[str, int] | None) -> tuple[list[dict], dict]:
    """The collection outputs (ordinary and grouped), after Radarr and Sonarr."""
    summaries: list[dict] = []
    totals = {port: 0 for port in collection_sync.PORTS}
    if not waiting and not waiting_grouped:
        return summaries, totals
    first = next((node_id for node_id in checked.order
                  if nodes[node_id].get("category") == "source" and nodes[node_id].get("name")), None)
    if any(collection_store.for_node(flow_id, node_id) is None for node_id, _ in waiting):
        collection_store.sync_definitions(flow_id, checked.graph)
    libraries: set[str] = set()
    changed_libraries: set[str] = set()
    for node_id, titles in waiting:
        node_type = checked.type_of(node_id)
        config = checked.configs[node_id]
        info = nodes[node_id]
        collection = collection_store.for_node(flow_id, node_id)
        jobs.progress(message=f"Collection {config['name']}")
        if collection is None:
            notes.append(f"{info['label']}: not set up")
            continue
        source = _source_of(checked, nodes, node_id) or first
        list_name = nodes[source]["name"] if source else None
        values = dict(nodes[source].get("values") or {}) if source else {}
        # A source that failed or answered only in part must not empty the collection.
        outcome = await collection_sync.run_output(
            collection["id"], titles, arr_titles, list_name, dry, values,
            incomplete=_incomplete(checked, nodes, node_id), sort_title=config["sort_title"], released=released)
        held += [outcome.held] if outcome.held else []
        for media_id, verdict in outcome.verdicts.items():
            trace[(media_id, node_id)] = (verdict.port, verdict.detail)
        notes.extend(outcome.notes)
        info["summary"] = info["name"] = outcome.title  # a title's path names the collection
        info["facts"] = [fact for fact in node_type.facts(config) if fact["label"] != "Name"]
        info["out"] = {port: count for port, count in outcome.counts.items() if count}
        info["collection"] = {"id": collection["id"], "title": outcome.title}
        for port, count in outcome.counts.items():
            totals[port] += count
        summaries.append({"id": collection["id"], "title": outcome.title,
                          **{port: outcome.counts[port] for port in COLLECTION_TOTALS}})
        libraries.add(config["library"])
        changed_libraries.add(config["library"])

    for node_id, titles in waiting_grouped:
        node_type = checked.type_of(node_id)
        config = checked.configs[node_id]
        info = nodes[node_id]
        source = _source_of(checked, nodes, node_id) or first
        lib_key = collection_store._grouped_library_of(checked.graph, node_id)
        if not lib_key:
            notes.append(f"{info['label']}: connect one Plex movie library")
            continue
        node_incomplete = _incomplete(checked, nodes, node_id)
        if titles and lib_key not in listings:
            listings[lib_key] = await _list_movies(lib_key)
        listing = listings.get(lib_key)
        # Ensure every incoming movie (and every copy) is present in the fresh Plex listing;
        # missing movies or copies mark the input incomplete so mirrored grouped writes freeze.
        if listing is not None and titles:
            enriched: list[Title] = []
            unread: list[Title] = []
            for title in titles:
                states = [listing.movies.get(copy.key) for copy in title.copies]
                if not states or None in states:
                    unread.append(title)
                elif title.movie is None:
                    enriched.append(replace(title, movie=one_movie(states)))
                else:
                    enriched.append(title)
            titles = enriched
            if unread:
                verb = "read from" if listing.error else "found in"
                for title in unread:
                    trace[(title.media_id, node_id)] = (None, f"Not {verb} Plex")
                info["entries"] = {"failed": len(unread)}
                text = f"{len(unread)} movie{'s' if len(unread) != 1 else ''} not {verb} Plex"
                info["incomplete"] = "; ".join(filter(None, [info.get("incomplete"), text]))
                node_incomplete = "; ".join(filter(None, [node_incomplete, text]))
                note = f"{listing.name}: {text}{f' ({listing.error})' if listing.error else ''}"
                if note not in notes:
                    notes.append(note)
        list_name = nodes[source]["name"] if source else None
        values = dict(nodes[source].get("values") or {}) if source else {}
        jobs.progress(message=f"Grouped collections ({config['dimension']})")
        g_outcome = await grouped_collections.run_grouped_output(
            flow_id, node_id, {**config, "library": lib_key}, titles, listing, arr_titles,
            list_name, dry, values, incomplete=node_incomplete, released=released,
        )
        held += g_outcome.held
        for media_id, verdict in g_outcome.verdicts.items():
            trace[(media_id, node_id)] = (verdict.port, verdict.detail)
        notes.extend(g_outcome.notes)
        info["out"] = {port: count for port, count in g_outcome.counts.items() if count}
        info["grouped"] = g_outcome.preview
        info["facts"] = node_type.facts(config)
        for port, count in g_outcome.counts.items():
            totals[port] += count
        summaries.extend(g_outcome.summaries)
        libraries.add(lib_key)
        if g_outcome.changed:
            changed_libraries.add(lib_key)

    if not dry and changed_libraries:
        # Home order: new collections are in Plex' list now, recreated ones under a new key.
        from ..collections import home

        await home.after_run(changed_libraries)
    return summaries, totals


async def _execute(run_id: int, flow_id: int, checked: graphs.Checked, infos: dict, dry: bool,
                   notes: list[str], released: dict[str, int] | None) -> dict:
    now = db.now()  # "within 30 days" counts back from here in every filter, however long the run takes
    # Exclusions first, so titles excluded in Radarr or Sonarr since the last run never get through.
    # A dry run only reads them: what waits to be written there stays for the next sync.
    jobs.progress(message="Syncing exclusions with Radarr and Sonarr")
    for result in (await exclusion_sync.sync(write=not dry)).values():
        if result.get("error"):
            notes.append(f"Exclusions: {result['error']}")
    sent: dict[str, dict[str, dict[int, Title]]] = {}
    trace: dict[tuple[int, str], tuple[str | None, str]] = {}
    nodes: dict[str, dict] = {node_id: dict(info) for node_id, info in infos.items()}
    totals = {port: 0 for port in store.ARR_PORTS}
    list_totals: dict[str, int] = {}
    playlist_totals: dict[str, int] = {}
    held: list[Hold] = []  # mirrors that would have lost most of their titles
    compared_lists: dict[str, dict] = {}
    waiting: list[tuple[str, list[Title]]] = []  # collection outputs, after Radarr and Sonarr
    waiting_grouped: list[tuple[str, list[Title]]] = []  # grouped collection outputs, after Radarr and Sonarr
    arr_titles: dict[int, str] = {}  # titles a Radarr or Sonarr output (would have) added in this run
    listings: dict[str, Listing] = {}  # by library, for the filters on a Plex library
    arr_catalogs: dict[str, list[dict]] = {}
    arr_tags: dict[str, dict[str, int]] = {}
    ratings = any(isinstance(checked.type_of(node_id), RatingFilter) for node_id in checked.order)
    for node_id in checked.order:
        node_type = checked.type_of(node_id)
        config = checked.configs[node_id]
        info = nodes[node_id]
        if isinstance(node_type, PlexSource):
            titles, stats = await _read_plex(node_id, config, notes, trace, ratings)
            sent[node_id] = {"out": titles}
            info.update(stats)
            continue
        if isinstance(node_type, ArrSource):
            titles, stats = await _read_arr(node_id, node_type, config, notes, trace, ratings, arr_catalogs, arr_tags)
            sent[node_id] = {"out": titles}
            info.update(stats)
            continue
        if node_type.category == "source":
            titles, stats = await _read(run_id, node_id, node_type.key, config, info, notes, trace)
            sent[node_id] = {"out": titles}
            info.update(stats)
            continue
        incoming = _merge(checked, node_id, sent)
        info["in"] = len(incoming)
        if isinstance(node_type, Filter):
            if isinstance(node_type, RatingFilter):
                upstream = _upstream(checked, node_id)
                if any(nodes[source].get("ratings_error") for source in upstream):
                    info["incomplete"] = "ratings could not be refreshed"
            if isinstance(node_type, PlexFilter):
                plex = media_store.in_plex(list(incoming))
                incoming = {media_id: replace(title, in_plex=media_id in plex) for media_id, title in incoming.items()}
            if isinstance(node_type, PlexLibraryFilter):
                incoming = await _movie_states(node_id, incoming, listings, info, notes, trace)
            if isinstance(node_type, PlexMovieFilter):
                config = node_type.at(config, now)
            if isinstance(node_type, PlexMetadataFilter) and incoming:
                library = _library_of(incoming)
                config = await _chosen_values(config, library, listings[library], info, notes)
            if isinstance(node_type, PlexFileFilter) and incoming:
                incoming = await _file_languages(node_type, config, incoming, listings[_library_of(incoming)], info, notes)
            ports: dict[str, dict[int, Title]] = {port.key: {} for port in node_type.ports_for(config)}
            undecided = 0
            for title in incoming.values():
                keys, detail = node_type.route(config, title)
                for key in keys:
                    met = node_type.met_by(config, title, key)
                    # Where no copy met this filter and the earlier ones alike, this filter's copies count.
                    ports.setdefault(key, {})[title.media_id] = \
                        replace(title, picked=met & title.picked or met) if met else title
                undecided += not keys
                # Several ports when each fitting rule counts, none when Plex did not say enough.
                trace[(title.media_id, node_id)] = (",".join(keys) or None, detail)
            if undecided:
                info["entries"] = {"failed": undecided + info.get("entries", {}).get("failed", 0)}
            sent[node_id] = ports
            info["out"] = {port: len(titles) for port, titles in ports.items()}
            continue
        if isinstance(node_type, CollectionOutput):
            waiting.append((node_id, list(incoming.values())))
            continue
        if isinstance(node_type, GroupedCollectionsOutput):
            waiting_grouped.append((node_id, list(incoming.values())))
            continue
        if isinstance(node_type, PlaylistOutput):
            jobs.progress(message="Reading the Plex playlist")
            playlist = await playlist_output.send(flow_id, node_id, config, list(incoming.values()), dry,
                                                  _incomplete(checked, nodes, node_id), released)
            held += [playlist.held] if playlist.held else []
            info["playlist"] = playlist.preview
            info["out"] = {port: count for port, count in playlist.counts.items() if count}
            notes.extend(playlist.notes)
            for media_id, verdict in playlist.verdicts.items():
                trace[(media_id, node_id)] = (verdict.port, verdict.detail)
            for port, count in playlist.counts.items():
                playlist_totals[port] = playlist_totals.get(port, 0) + count
            continue
        if isinstance(node_type, MdblistOutput):
            result = await mdblist_output.send(flow_id, node_id, config, list(incoming.values()), dry,
                                               _incomplete(checked, nodes, node_id), released)
            held += [result.held] if result.held else []
            notes.extend(result.notes)
            if result.list_id:
                info["facts"].append({"label": "List ID", "value": str(result.list_id)})
            for media_id, verdict in result.verdicts.items():
                trace[(media_id, node_id)] = (verdict.port, verdict.detail)
            info["out"] = {port: count for port, count in result.counts.items() if count}
            for port, count in result.counts.items():
                list_totals[port] = list_totals.get(port, 0) + count
            continue
        assert isinstance(node_type, ArrOutput)
        titles = list(incoming.values())
        result = await outputs.send(node_type, config, titles, dry)
        info["summary"], info["facts"] = node_type.summary(config), node_type.facts(config)  # profile name as read now
        for media_id, verdict in result.verdicts.items():
            trace[(media_id, node_id)] = (verdict.port, verdict.detail)
            if verdict.port == "added":
                arr_titles[media_id] = node_type.service
        notes.extend(result.notes)
        info["out"] = {port: count for port, count in result.counts.items() if count}
        for port, count in result.counts.items():
            totals[port] += count
        compared = await outputs.compare(node_type, config, titles, run_id, compared_lists)
        if compared is not None:
            info["compare"] = compared
            failed = [entry["ref"] for entry in compared["lists"] if entry["error"]]
            if failed:
                notes.append(f"Compare with MDBList failed for {', '.join(failed)}")
    collections, collection_totals = await _collections(
        flow_id, checked, nodes, waiting, waiting_grouped, listings, arr_titles, dry, notes, trace, held, released)
    rows = [(run_id, media_id, node_id, port, detail[:500]) for (media_id, node_id), (port, detail) in trace.items()]
    database = db.get()
    with database.transaction() as conn:
        conn.executemany("INSERT OR REPLACE INTO flow_trace (run_id, media_id, node_id, port, detail) "
                         "VALUES (?,?,?,?,?)", rows)
    return {
        "nodes": nodes,
        "order": checked.order,
        "totals": totals,
        "collections": collections,
        "collection_totals": collection_totals,
        "mdblist": list_totals or None,
        "playlists": playlist_totals or None,
        "held": [asdict(entry) for entry in held],
        "titles": len({media_id for media_id, _ in trace}),
    }


def _playlist_message(dry: bool, counts: dict) -> str:
    parts = [f"{counts[port]} {label}" for port, label in
             (("added", "to add" if dry else "added"), ("removed", "to remove" if dry else "removed"),
              ("moved", "to move" if dry else "moved"), ("skipped", "skipped"), ("failed", "failed"))
             if counts.get(port)]
    return "Plex playlist: " + (", ".join(parts) or "no changes")


def _list_message(dry: bool, counts: dict) -> str:
    parts = [f"{counts[port]} {label}" for port, label in
             (("added", "to add" if dry else "added"), ("removed", "to remove" if dry else "removed"),
              ("present", "existing"), ("failed", "failed")) if counts.get(port)]
    return "MDBList: " + (", ".join(parts) or "no changes")


def _message(dry: bool, totals: dict, collection_totals: dict | None = None,
             has_collections: bool = False, list_totals: dict | None = None,
             playlist_totals: dict | None = None, held: bool = False) -> str:
    parts = []
    if totals["added"]:
        parts.append(f"{totals['added']} to add" if dry else f"{totals['added']} added")
    if totals["present"]:
        parts.append(f"{totals['present']} existing")
    if totals["failed"]:
        parts.append(f"{totals['failed']} failed")
    if list_totals:
        parts.append(_list_message(dry, list_totals))
    if playlist_totals:
        parts.append(_playlist_message(dry, playlist_totals))
    changes = collection_totals or {}
    collected = []
    if changes.get("added"):
        collected.append(f"{changes['added']} to add" if dry else f"{changes['added']} added")
    if changes.get("removed"):
        collected.append(f"{changes['removed']} to remove" if dry else f"{changes['removed']} removed")
    if changes.get("queued"):
        collected.append(f"{changes['queued']} queued")
    if collected:
        parts.append("collections: " + ", ".join(collected))
    if held:
        parts.append("removals on hold")
    text = ", ".join(parts) if parts else ("No changes" if has_collections else "Nothing to add")
    return f"Dry run: {text}" if dry else text[:1].upper() + text[1:]


async def _notify(flow: dict, run_id: int, dry: bool, status: str, totals: dict, error: str | None,
                  stats: dict | None = None) -> None:
    """Discord summary: what was added, and errors and held removals (once each, not every schedule)."""
    if not services.ready("discord"):
        return
    path = f"/flows/runs/{run_id}"
    title = f"{flow['name']}{' (dry run)' if dry else ''}"
    if stats and stats["held"] and not dry:
        known = {entry["key"] for entry in store.held(store.last_live(flow["id"], before=run_id))}
        lines = [f"**{entry['title']}**: {reason(entry['before'], entry['after'])}" for entry in stats["held"]
                 if entry["key"] not in known]
        if lines:
            await notify.send("error", f"Nothing removed: {title}", "\n".join(lines), path=path)
    if status == "error":
        previous = db.get().one("SELECT status, error FROM flow_runs WHERE flow_id=? AND id<? ORDER BY id DESC LIMIT 1",
                                (flow["id"], run_id))
        if previous and previous["status"] == "error" and previous["error"] == error:
            return
        await notify.send("error", f"Flow failed: {title}", error or "", path=path)
        return
    changed = [entry for entry in (stats or {}).get("collections") or []
               if any(entry.get(port) for port in COLLECTION_TOTALS)]
    list_totals = (stats or {}).get("mdblist") or {}
    list_changed = any(list_totals.get(key) for key in ("added", "removed", "failed"))
    playlists = (stats or {}).get("playlists") or {}
    playlist_changed = any(playlists.get(key) for key in ("added", "removed", "moved", "failed"))
    if not (totals.get("added") or totals.get("failed") or changed or list_changed or playlist_changed):
        return
    lines = []
    count = totals.get("added") or 0
    if count:
        names = _added_names(run_id, stats or {})
        more = f" and {count - 8} more" if count > 8 else ""
        lines.append(f"**{count} {'to add' if dry else 'added'}**: {', '.join(names[:8])}{more}")
    if totals.get("failed"):
        lines.append(f"**{totals['failed']} failed**")
    if list_changed:
        lines.append(_list_message(dry, list_totals))
    if playlist_changed:
        lines.append(_playlist_message(dry, playlists))
    for entry in changed:
        parts = [f"{entry[port]} {label}" for port, label in
                 (("added", "to add" if dry else "added"), ("removed", "to remove" if dry else "removed"),
                  ("queued", "queued")) if entry.get(port)]
        lines.append(f"**{entry['title']}**: {', '.join(parts)}")
    await notify.send("flow_dry" if dry else "flow", title, "\n".join(lines), path=path)


def _added_names(run_id: int, stats: dict) -> list[str]:
    outputs_ids = [node_id for node_id, info in (stats.get("nodes") or {}).items()
                   if info.get("type") in arr.SERVICES]
    if not outputs_ids:
        return []
    marks = ",".join("?" for _ in outputs_ids)
    rows = db.get().query(
        f"SELECT m.title, m.year FROM flow_trace t JOIN media_cache m ON m.id=t.media_id "
        f"WHERE t.run_id=? AND t.node_id IN ({marks}) AND t.port='added' ORDER BY m.title",
        (run_id, *outputs_ids))
    return [f"{row['title']} ({row['year']})" if row["year"] else row["title"] for row in rows]
