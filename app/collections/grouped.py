"""Dynamic grouped collections (T04 preview planner + T05 stable child ownership & sync).

One terminal flow node takes a filtered Plex movie library, groups distinct titles by
director, studio, or decade, and either previews (dry run) or maintains one owned ordinary
Plex collection per eligible group.

Safety invariants:
- Dry runs reuse the exact same planner and write nothing to Plex or the database.
- Incomplete inputs (upstream errors, failed listing, failed director/collection reads)
  freeze all grouped writes on live runs.
- Ownership is keyed by (flow_id, node_id, library_key, group_dimension, group_id);
  renaming a template keeps the existing Plex key, artwork, sort title, visibility,
  Home placement, and queue entries.
- Groups that lose eligibility are retained untouched with an explanatory `group_note`.
- Naming conflicts never adopt, rename, or delete unrelated Plex collections; sibling
  groups continue syncing.
- Lost create responses recover via `pending_create` only on a unique title + member-set match.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field

from .. import db, plex_values
from ..flows import holds
from ..flows.nodes import Title, Verdict, by_rank
from ..media import store as media_store
from ..plex import Plex, PlexError
from . import store
from . import sync as collection_sync

log = logging.getLogger("programarr.collections.grouped")

_VERDICT_PRIORITY = ("added", "removed", "queued", "present", "failed", "skipped", "missing")


@dataclass
class PlannedGroup:
    group_id: str
    name: str
    title: str
    sort_title: str | None
    titles: list[Title]
    distinct_count: int
    examples: list[str]
    conflict: str | None = None
    collection_id: int | None = None
    plex_key: str | None = None
    status: str = "eligible"  # eligible | conflict | created | synced | unchanged | failed | frozen
    counts: dict[str, int] = field(default_factory=dict)


@dataclass
class GroupedPlan:
    dimension: str
    library_key: str
    eligible: list[PlannedGroup] = field(default_factory=list)
    excluded: list[dict] = field(default_factory=list)
    conflicts: list[dict] = field(default_factory=list)
    retained: list[dict] = field(default_factory=list)
    ungrouped: int = 0
    incomplete: str | None = None
    frozen: str | None = None


@dataclass
class GroupedOutcome:
    verdicts: dict[int, Verdict] = field(default_factory=dict)
    counts: dict[str, int] = field(default_factory=lambda: {port: 0 for port in collection_sync.PORTS})
    notes: list[str] = field(default_factory=list)
    summaries: list[dict] = field(default_factory=list)
    preview: dict = field(default_factory=dict)
    changed: bool = False
    held: list[holds.Hold] = field(default_factory=list)  # groups that would have lost most of their titles

    def put_verdict(self, media_id: int, port: str, detail: str = "") -> None:
        old = self.verdicts.get(media_id)
        if old is None:
            self.verdicts[media_id] = Verdict(port, detail)
            return
        if _VERDICT_PRIORITY.index(port) < _VERDICT_PRIORITY.index(old.port):
            self.verdicts[media_id] = Verdict(port, detail)


def _decade_of(title: Title) -> tuple[str, str] | None:
    raw_year = title.media.get("year")
    year: int | None = None
    if isinstance(raw_year, int) and raw_year >= 1800:
        year = raw_year
    elif isinstance(raw_year, str) and raw_year.isdigit() and int(raw_year) >= 1800:
        year = int(raw_year)
    else:
        release = str(title.media.get("release_date") or "")[:4]
        if release.isdigit() and int(release) >= 1800:
            year = int(release)
    if year is None:
        return None
    decade = f"{(year // 10) * 10}s"
    return decade, decade


async def _collect_groups(dimension: str, library_key: str, titles: list[Title], listing) -> tuple[
    dict[str, tuple[str, dict[int, Title]]], int, str | None
]:
    """Return ({group_id: (group_name, {media_id: Title})}, ungrouped_count, error)."""
    groups: dict[str, tuple[str, dict[int, Title]]] = {}
    ungrouped = 0

    def add(group_id: str, group_name: str, title: Title) -> None:
        entry = groups.get(group_id)
        if entry is None:
            groups[group_id] = (group_name, {title.media_id: title})
        else:
            entry[1].setdefault(title.media_id, title)

    if dimension == "decade":
        for title in titles:
            found = _decade_of(title)
            if found is None:
                ungrouped += 1
            else:
                add(found[0], found[1], title)
        return groups, ungrouped, None

    if dimension == "studio":
        for title in titles:
            studios = title.movie.studios if title.movie else frozenset()
            if not studios:
                ungrouped += 1
                continue
            for raw in sorted(studios):
                name = plex_values.clean_name(raw)
                sid = plex_values.studio_id(name)
                if sid and name:
                    add(sid, name, title)
        return groups, ungrouped, None

    # dimension == "director": use stable Plex tag IDs so namesakes stay distinct and co-directed films join both.
    plex = Plex.from_settings()
    try:
        directors = await plex_values.available(plex, library_key, "director")
    except PlexError as exc:
        return {}, 0, f"Cannot read directors from Plex: {exc}"

    movies = listing.movies if listing is not None else {}
    reader = (listing.values if listing is not None and listing.values is not None
              else plex_values.Reader(library_key, movies))
    if listing is not None:
        listing.values = reader

    by_copy: dict[str, list[Title]] = {}
    for title in titles:
        for copy in title.copies:
            by_copy.setdefault(copy.key, []).append(title)

    matched_media: set[int] = set()
    read_errors: list[str] = []
    for director in directors:
        holders = await reader.holders("director", director)
        if holders.problem:
            read_errors.append(holders.error or f"director {director.name} {holders.problem}")
            continue
        for item_key in holders.keys:
            for title in by_copy.get(item_key, ()):
                add(director.id, director.name, title)
                matched_media.add(title.media_id)

    ungrouped = sum(1 for title in titles if title.media_id not in matched_media)
    if read_errors:
        return groups, ungrouped, f"Incomplete director read: {read_errors[0]}"
    return groups, ungrouped, None


async def _plex_collections_by_title(plex: Plex, library_key: str) -> tuple[dict[str, list[dict]], str | None]:
    try:
        rows = await plex.collections(library_key)
    except PlexError as exc:
        return {}, f"Cannot read Plex collections: {exc}"
    by_title: dict[str, list[dict]] = {}
    for meta in rows:
        title = str(meta.get("title") or "").strip().casefold()
        if title:
            by_title.setdefault(title, []).append(meta)
    return by_title, None


async def plan(flow_id: int, node_id: str, config: dict, titles: list[Title], listing, list_name: str | None,
               values: dict | None = None, upstream_incomplete: str | None = None) -> GroupedPlan:
    """Build the deterministic preview plan reused identically by dry runs and live runs."""
    library_key = config["library"]
    dimension = config["dimension"]
    min_titles = int(config["min_titles"])
    max_groups = config.get("max_groups")
    max_items = config.get("max_items")
    template = config["name"]
    sort_template = config.get("sort_title") or ""

    result = GroupedPlan(dimension=dimension, library_key=library_key)
    incomplete_parts: list[str] = []
    if upstream_incomplete:
        incomplete_parts.append(upstream_incomplete)
    if listing is not None and listing.error:
        incomplete_parts.append(f"Plex listing incomplete: {listing.error}")

    raw_groups, ungrouped, dim_error = await _collect_groups(dimension, library_key, titles, listing)
    result.ungrouped = ungrouped
    if dim_error:
        incomplete_parts.append(dim_error)

    plex = Plex.from_settings()
    plex_by_title, col_error = await _plex_collections_by_title(plex, library_key)
    if col_error:
        incomplete_parts.append(col_error)

    if incomplete_parts:
        result.incomplete = "; ".join(incomplete_parts)

    # Sort deterministically: largest count first, then name (case-insensitive), then stable group_id.
    ordered_groups = sorted(
        raw_groups.items(),
        key=lambda item: (-len(item[1][1]), item[1][0].casefold(), item[0]),
    )

    owned_rows = {
        row["group_id"]: row
        for row in store.grouped_for_node(flow_id, node_id, library_key, dimension)
    }

    eligible_raw: list[tuple[str, str, list[Title]]] = []
    excluded_reasons: dict[str, str] = {}
    for group_id, (group_name, members_map) in ordered_groups:
        distinct = len(members_map)
        if distinct < min_titles:
            reason = f"Below minimum of {min_titles} titles ({distinct})"
            excluded_reasons[group_id] = reason
            result.excluded.append({
                "group_id": group_id,
                "name": group_name,
                "count": distinct,
                "reason": reason,
            })
            continue
        if max_groups is not None and len(eligible_raw) >= int(max_groups):
            reason = f"Over maximum of {int(max_groups)} groups"
            excluded_reasons[group_id] = reason
            result.excluded.append({
                "group_id": group_id,
                "name": group_name,
                "count": distinct,
                "reason": reason,
            })
            continue
        eligible_raw.append((group_id, group_name, by_rank(list(members_map.values()))))

    # Resolve titles & detect intra-node duplicate names (e.g. two distinct directors with identical names).
    title_owners: dict[str, list[str]] = {}
    planned: list[PlannedGroup] = []
    for group_id, group_name, ordered_titles in eligible_raw:
        distinct = len(ordered_titles)
        capped = ordered_titles[: int(max_items)] if max_items else ordered_titles
        resolved_values = {**(values or {}), "group": group_name}
        resolved_title = store.resolve(template, list_name, values=resolved_values)
        resolved_sort = store.resolve(sort_template, list_name, values=resolved_values) if sort_template else None
        owned = owned_rows.get(group_id)
        group = PlannedGroup(
            group_id=group_id,
            name=group_name,
            title=resolved_title,
            sort_title=resolved_sort,
            titles=capped,
            distinct_count=distinct,
            examples=[str(t.media.get("title") or "") for t in capped[:5] if t.media.get("title")],
            collection_id=owned["id"] if owned else None,
            plex_key=owned["plex_key"] if owned else None,
        )
        planned.append(group)
        title_owners.setdefault(resolved_title.casefold(), []).append(group_id)

    # Other managed collections in this library (from other flows, ordinary outputs, or other groups).
    other_managed = db.get().query(
        "SELECT id, flow_id, node_id, group_dimension, group_id, plex_key, in_flow, title FROM collections "
        "WHERE library_key=? AND title IS NOT NULL",
        (library_key,),
    )
    managed_by_title: dict[str, list[dict]] = {}
    for row in other_managed:
        if not row["in_flow"] and not row["plex_key"]:
            continue
        key = str(row["title"] or "").strip().casefold()
        if key:
            managed_by_title.setdefault(key, []).append(row)

    for group in planned:
        folded = group.title.casefold()
        owned = owned_rows.get(group.group_id)
        if len(title_owners.get(folded, ())) > 1:
            group.conflict = f"Multiple {dimension} groups resolve to «{group.title}»"
        else:
            # Check conflict with other managed rows in the DB.
            for row in managed_by_title.get(folded, ()):
                if owned is not None and row["id"] == owned["id"]:
                    continue
                group.conflict = f"Another managed collection already uses the name «{group.title}»"
                break
        if group.conflict is None:
            # Check conflict with unrelated Plex collections (unless this exact child has a matching pending_create).
            for meta in plex_by_title.get(folded, ()):
                rating_key = str(meta.get("ratingKey") or "")
                if owned and owned.get("plex_key") and rating_key == owned["plex_key"]:
                    continue
                if owned and not owned.get("plex_key") and owned.get("pending_create"):
                    recovered = await collection_sync.recover_pending_create(plex, library_key, owned)
                    if recovered == rating_key:
                        continue
                group.conflict = f"Plex already has an unrelated collection named «{group.title}»"
                break
        if group.conflict:
            group.status = "conflict"
            result.conflicts.append({
                "group_id": group.group_id,
                "name": group.name,
                "title": group.title,
                "reason": group.conflict,
            })

    result.eligible = planned

    # Identify previously owned children that lost eligibility this run.
    eligible_ids = {g.group_id for g in planned}
    for group_id, row in sorted(owned_rows.items(), key=lambda pair: (pair[1].get("group_name") or "").casefold()):
        if group_id in eligible_ids:
            continue
        reason = excluded_reasons.get(group_id, "No matching titles in this run")
        result.retained.append({
            "collection_id": row["id"],
            "group_id": group_id,
            "name": row.get("group_name") or row.get("title") or group_id,
            "title": row.get("title") or row.get("group_name") or group_id,
            "reason": reason,
        })

    return result


def _preview_dict(planned: GroupedPlan) -> dict:
    return {
        "dimension": planned.dimension,
        "frozen": planned.frozen,
        "ungrouped": planned.ungrouped,
        "groups": [
            {
                "group_id": g.group_id,
                "name": g.name,
                "title": g.title,
                "count": g.distinct_count,
                "capped": len(g.titles),
                "examples": g.examples,
                "status": g.status,
                "collection_id": g.collection_id,
                "conflict": g.conflict,
            }
            for g in planned.eligible
        ],
        "excluded": planned.excluded,
        "conflicts": planned.conflicts,
        "retained": planned.retained,
    }


async def _dry_run_group_counts(
    plex: Plex, library_key: str, group: PlannedGroup, owned: dict | None, *, mirror: bool
) -> tuple[dict[str, int], dict[int, Verdict], str | None]:
    counts = {port: 0 for port in collection_sync.PORTS}
    verdicts: dict[int, Verdict] = {}
    copies = media_store.copies_in_plex([t.media_id for t in group.titles], library_key)
    current = ({row["media_id"]: row for row in store.items(owned["id"])}
               if owned and owned.get("membership_library") == library_key else {})
    existing_items: set[str] = set()
    read_error: str | None = None
    if owned:
        try:
            members = await collection_sync._members(plex, owned)
            existing_items = set(members or [])
        except PlexError as exc:
            read_error = f"{group.title}: {exc}"
            if owned.get("plex_key"):
                existing_items = {
                    row["item_key"] for row in current.values()
                    if row["state"] == "in_plex" and row["item_key"]
                }
    in_library = collection_sync._member_keys(group.titles, copies, current, existing_items, swap=mirror)
    for title in group.titles:
        if title.media_id in in_library:
            if in_library[title.media_id] in existing_items:
                verdicts[title.media_id] = Verdict("present")
                counts["present"] += 1
            else:
                verdicts[title.media_id] = Verdict("added")
                counts["added"] += 1
        else:
            verdicts[title.media_id] = Verdict("missing")
            counts["missing"] += 1
    if mirror and owned and existing_items:
        wanted_keys = set(in_library.values())
        counts["removed"] = sum(1 for k in existing_items if k not in wanted_keys)
    return counts, verdicts, read_error


async def run_grouped_output(flow_id: int, node_id: str, config: dict, titles: list[Title], listing,
                             arr_titles: dict[int, str], list_name: str | None, dry_run: bool,
                             values: dict | None = None, incomplete: str | None = None,
                             released: dict[str, int] | None = None) -> GroupedOutcome:
    """Preview (dry_run=True) or sync (dry_run=False) all groups for one grouped_collections node."""
    outcome = GroupedOutcome()
    planned = await plan(flow_id, node_id, config, titles, listing, list_name, values, incomplete)
    owned_by_id = {
        row["group_id"]: row
        for row in store.grouped_for_node(flow_id, node_id, config["library"], config["dimension"])
    }

    if dry_run:
        if planned.incomplete:
            planned.frozen = planned.incomplete
            outcome.notes.append(f"Grouped collections ({config['dimension']}): {planned.incomplete}")
        for group in planned.eligible:
            if group.conflict:
                group.status = "conflict"
                outcome.notes.append(f"{group.title}: {group.conflict}")
                for title in group.titles:
                    outcome.put_verdict(title.media_id, "failed", group.conflict)
                    outcome.counts["failed"] += 1
                continue
            owned = owned_by_id.get(group.group_id)
            mirror = config["sync"] == "mirror" and not planned.incomplete
            held = (collection_sync.hold(owned, {row["media_id"]: row for row in store.items(owned["id"])},
                                         group.titles, group.title, released) if owned and mirror else None)
            if held:
                mirror = False
                outcome.held.append(held)
                outcome.notes.append(f"{group.title}: nothing taken out, {held.reason}")
            g_counts, g_verdicts, read_err = await _dry_run_group_counts(
                Plex.from_settings(), config["library"], group, owned, mirror=mirror)
            if read_err:
                outcome.notes.append(read_err)
            group.counts = g_counts
            for port, n in g_counts.items():
                outcome.counts[port] += n
            for media_id, verdict in g_verdicts.items():
                outcome.put_verdict(media_id, verdict.port, verdict.detail)
            outcome.summaries.append({
                "id": owned["id"] if owned else None,
                "title": group.title,
                "added": g_counts.get("added", 0),
                "removed": g_counts.get("removed", 0),
                "queued": g_counts.get("queued", 0),
            })
        outcome.preview = _preview_dict(planned)
        return outcome

    # Live mode: freeze ALL grouped writes if input or planner reads are incomplete.
    if planned.incomplete:
        planned.frozen = planned.incomplete
        note = f"Grouped collections ({config['dimension']}): writes frozen, {planned.incomplete}"
        outcome.notes.append(note)
        for group in planned.eligible:
            group.status = "frozen"
        outcome.preview = _preview_dict(planned)
        return outcome

    # Sync each eligible group independently; one child failing or conflicting never stops siblings.
    for group in planned.eligible:
        if group.conflict:
            group.status = "conflict"
            outcome.notes.append(f"{group.title}: {group.conflict}")
            existing = owned_by_id.get(group.group_id)
            if existing is not None:
                store.update(existing["id"], {
                    "group_note": group.conflict,
                    "error": group.conflict,
                    "push_pending": 0,
                    "pending_create": None,
                })
            for title in group.titles:
                outcome.put_verdict(title.media_id, "failed", group.conflict)
                outcome.counts["failed"] += 1
            continue

        child = store.upsert_grouped_child(
            flow_id, node_id, config["library"], config["dimension"], group.group_id, group.name, config,
        )
        group.collection_id = child["id"]
        if child.get("group_note"):
            store.update(child["id"], {"group_note": None})
        had_plex_key = bool(child.get("plex_key"))

        child_values = {**(values or {}), "group": group.name}
        try:
            child_outcome = await collection_sync.run_output(
                child["id"], group.titles, arr_titles, list_name, False, child_values,
                incomplete=None, sort_title=config.get("sort_title") or "", released=released,
            )
        except Exception as exc:  # isolate single-child failure
            log.exception("Grouped collection %s failed", group.title)
            store.update(child["id"], {"error": str(exc)})
            group.status = "failed"
            outcome.notes.append(f"{group.title}: {exc}")
            for title in group.titles:
                outcome.put_verdict(title.media_id, "failed", str(exc))
                outcome.counts["failed"] += 1
            continue

        updated_child = store.get(child["id"])
        group.plex_key = updated_child["plex_key"] if updated_child else None
        group.counts = dict(child_outcome.counts)
        if child_outcome.counts.get("failed") or (updated_child and updated_child.get("error")):
            group.status = "failed"
        elif not had_plex_key and group.plex_key:
            group.status = "created"
            outcome.changed = True
        elif child_outcome.counts.get("added") or child_outcome.counts.get("removed"):
            group.status = "synced"
            outcome.changed = True
        else:
            group.status = "unchanged"
        if child_outcome.held:
            outcome.held.append(child_outcome.held)
            if group.status in ("synced", "unchanged"):
                group.status = "frozen"

        for port, n in child_outcome.counts.items():
            outcome.counts[port] += n
        for media_id, verdict in child_outcome.verdicts.items():
            outcome.put_verdict(media_id, verdict.port, verdict.detail)
        outcome.notes.extend(child_outcome.notes)
        outcome.summaries.append({
            "id": child["id"],
            "title": child_outcome.title,
            "added": child_outcome.counts.get("added", 0),
            "removed": child_outcome.counts.get("removed", 0),
            "queued": child_outcome.counts.get("queued", 0),
        })

    # Retain children that lost eligibility; record the reason on each row without touching Plex.
    for entry in planned.retained:
        row = store.get(entry["collection_id"])
        if row is not None and row.get("group_note") != entry["reason"]:
            store.update(entry["collection_id"], {"group_note": entry["reason"]})

    outcome.preview = _preview_dict(planned)
    return outcome
