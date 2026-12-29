"""Set bindings: a title follows one poster set; new seasons and set updates come from it."""
from __future__ import annotations

from . import apply, catalog, reviews
from .. import db, notify, settings
from .apply import Assignment
from .sources.base import ImageRef, PosterSet, SourceError, parse_slot_id, slot_id
from ..util import event, season_label


def get(item_key: str) -> dict | None:
    row = db.get().one("SELECT * FROM bindings WHERE item_key=?", (item_key,))
    if row:
        row["snapshot"] = db.loads(row["snapshot"], {})
    return row


def _alive_slots(item: dict) -> list[tuple[str, str, int | None]]:
    if item["type"] == "movie":
        return [(slot_id("movie", item["key"]), "movie", None)]
    slots = [(slot_id("show", item["key"]), "show", None)]
    for number in catalog.present_seasons(item["key"]):
        slots.append((slot_id("season", item["key"], number), "season", number))
    return slots


def followable(poster_set: PosterSet) -> bool:
    """Single TPDB posters outside a set have nothing to follow."""
    return not poster_set.set_key.startswith("poster:")


def _store(item: dict, poster_set: PosterSet, origin: str, snapshot: dict) -> None:
    if not followable(poster_set):
        return
    old = get(item["key"])
    if old and old["set_key"] == poster_set.set_key and old["source"] == poster_set.source:
        merged = {**old["snapshot"], **snapshot}
    else:
        merged = snapshot
    db.get().upsert(
        "bindings",
        ("item_key",),
        {
            "item_key": item["key"],
            "source": poster_set.source,
            "set_key": poster_set.set_key,
            "set_title": poster_set.title,
            "designer": poster_set.designer,
            "set_url": poster_set.url,
            "bound_at": old["bound_at"] if old and old["set_key"] == poster_set.set_key else db.now(),
            "bound_by": origin,
            "checked_at": db.now(),
            "set_updated": poster_set.updated,
            "snapshot": db.dumps(merged),
            "state": "ok",
            "note": None,
        },
    )


def _hint(poster_set: PosterSet) -> str | None:
    """What the user can do about a pending season although the set seems to have its poster."""
    if poster_set.unnumbered():
        return "The set has a season poster without a number. Select it manually."
    return None


def _mark_waiting(item: dict, poster_set: PosterSet) -> list[int]:
    """Seasons Plex has but the set does not (yet): they stay pending."""
    if item["type"] != "show" or not followable(poster_set):
        return []
    database = db.get()
    waiting = []
    have = poster_set.seasons()
    for number in catalog.present_seasons(item["key"]):
        slot = slot_id("season", item["key"], number)
        row = database.one("SELECT * FROM slots WHERE id=?", (slot,))
        if not row:
            continue
        if number in have:
            continue
        if row["mode"] in ("manual", "extern") and row["file"]:
            continue
        if not row["waiting"]:
            database.update("slots", "id", slot, {"waiting": 1, "waiting_since": db.now(), "wait_checked_at": db.now(),
                                                  "wait_given_up": 0})
        waiting.append(number)
    if waiting and _hint(poster_set):
        database.update("bindings", "item_key", item["key"], {"note": _hint(poster_set)})
    return waiting


def _kept_from_plex(row: dict) -> bool:
    """The file is only the poster Plex shows by itself, kept as file (setting plex_poster_files)."""
    if not row["file"] or row["source"] != "plex":
        return False
    return db.get().scalar("SELECT origin FROM history WHERE slot_id=? AND action='write' ORDER BY id DESC LIMIT 1",
                           (row["id"],)) == "plex_file"


def chosen(row: dict) -> bool:
    """A poster picked by the user, a file from elsewhere, or one that was removed on purpose."""
    if row["mode"] == "manual":
        return not _kept_from_plex(row)
    return row["mode"] == "extern" and bool(row["file"])


def wait_for(item: dict, poster_set: PosterSet, origin: str, problem: str | None = None) -> bool:
    """Link a movie to a set that has no poster for it yet, so that it stays pending like a season. Unlike a season it
    is left out if the user chose its poster. problem: why it waits if not for the set. Returns whether it is pending."""
    database = db.get()
    slot = slot_id("movie", item["key"])
    row = database.one("SELECT * FROM slots WHERE id=?", (slot,))
    if not row or not followable(poster_set) or (row["file"] and chosen(row)):
        return False
    _store(item, poster_set, origin, {"_waits": True})
    values = {"waiting": 1, "wait_checked_at": db.now(), "wait_given_up": 0}
    if not row["waiting"]:
        values["waiting_since"] = db.now()
    database.update("slots", "id", slot, values)
    reviews.resolve_for(item["key"], ("new_item", "detect"))
    retire_slot_changes(item["key"], {slot})
    if problem:
        database.update("bindings", "item_key", item["key"], {"note": problem[:300]})
    reason = problem or f"not in the set \"{poster_set.title}\" yet"
    event("info", "set", f"{item['title']}: {reason}, pending", item["key"])
    return True


def _slot_image(poster_set: PosterSet, row: dict | None, kind: str, season: int | None) -> ImageRef | None:
    preferred = None
    if row and row["source"] == poster_set.source and row["set_key"] == poster_set.set_key:
        preferred = row["image_id"]
    return poster_set.image_for(kind, season, preferred)


def _slot_order(slot: str) -> tuple[int, int, str]:
    kind, _, season = parse_slot_id(slot)
    if kind == "season":
        return (1, int(season or 0), slot)
    return (0, 0, slot)


def _change_reason(count: int, title: str) -> str:
    return f'{count} poster(s) changed in the set "{title}"'


def retire_slot_changes(item_key: str, slots: list[str] | set[str], *, acknowledge: bool = False) -> None:
    """Drop superseded pending set-change proposals and notifications for the given slots."""
    target = set(slots)
    if not target:
        return
    database = db.get()
    review = reviews.open_for(item_key, "set_changed")
    retired: list[dict] = []
    if review:
        changes = review["data"].get("changes", [])
        retired = [change for change in changes if change.get("slot") in target]
        remaining = [change for change in changes if change.get("slot") not in target]
        if retired:
            if not remaining:
                reviews.resolve(review["id"])
            else:
                title = (review["data"].get("set") or {}).get("title") or ""
                database.update(
                    "reviews",
                    "id",
                    review["id"],
                    {
                        "data": db.dumps({**review["data"], "changes": remaining}),
                        "reason": _change_reason(len(remaining), title),
                    },
                )
    bound = get(item_key)
    if bound:
        snapshot = bound["snapshot"]
        changed = False
        if acknowledge and retired:
            review_set = (review["data"].get("set") or {}) if review else {}
            if not review_set or (review_set.get("source") == bound["source"]
                                  and review_set.get("set_key") == bound["set_key"]):
                for change in retired:
                    slot = change["slot"]
                    row = database.one("SELECT * FROM slots WHERE id=?", (slot,))
                    ref = ImageRef.from_dict(change["new"])
                    if (row and row["mode"] == "set" and row["source"] == bound["source"]
                            and row["set_key"] == bound["set_key"]
                            and ref.source == bound["source"] and ref.set_key == bound["set_key"]):
                        snapshot[slot] = ref.version()
                        changed = True
        notified = snapshot.get("_notified")
        if isinstance(notified, dict) and any(slot in notified for slot in target):
            for slot in target:
                notified.pop(slot, None)
            changed = True
        if changed:
            database.update("bindings", "item_key", item_key, {"snapshot": db.dumps(snapshot)})


def record_choice(item_key: str, slot: str, image: ImageRef) -> None:
    """A variant picked from the linked set becomes the baseline for future checks."""
    bound = get(item_key)
    if not bound or bound["source"] != image.source or bound["set_key"] != image.set_key:
        return
    snapshot = bound["snapshot"]
    snapshot[slot] = image.version()
    snapshot.get("_notified", {}).pop(slot, None)
    db.get().update("bindings", "item_key", item_key, {"snapshot": db.dumps(snapshot), "note": None})
    retire_slot_changes(item_key, {slot})


async def bind(item_key: str, poster_set: PosterSet, origin: str = "manual", replace_all: bool = True,
               only_slots: list[str] | None = None, choice: ImageRef | None = None) -> dict:
    """Bind a title to a set and write all images the set has for it."""
    database = db.get()
    item = database.one("SELECT * FROM items WHERE key=?", (item_key,))
    if not item:
        raise SourceError("Title not found")
    if poster_set.source == "tpdb" and not poster_set.complete:
        # The movie tile already shows the exact poster to write. A full set may order variants differently.
        if item["type"] == "movie":
            choice = choice or poster_set.image_for("movie")
        poster_set = await catalog.complete_tpdb(item, poster_set)
    assignments: list[Assignment] = []
    snapshot: dict = {}
    for slot, kind, season in _alive_slots(item):
        if only_slots is not None and slot not in only_slots:
            continue
        row = database.one("SELECT * FROM slots WHERE id=?", (slot,))
        if choice and choice.kind == kind and choice.season == season:
            image = choice
        else:
            image = _slot_image(poster_set, row, kind, season)
        if image is None:
            continue
        if not replace_all and row and row["file"]:
            if row["mode"] in ("manual", "extern") or row["source"] == "extern":
                continue
        assignments.append(Assignment(slot, image))
        snapshot[slot] = image.version()
    if item["type"] == "movie" and not assignments:
        # Unlike a show waiting for future seasons, a movie needs a successful write.
        message = ("Existing poster kept. Apply the set to replace it." if poster_set.image_for("movie")
                   else "This set has no matching movie poster.")
        event("warning", "set", f"{item['title']}: {message}", item_key)
        outcome = apply.Outcome(slot_id("movie", item_key), False, message)
        return {"outcomes": [outcome.public()], "written": 0, "failed": 1, "waiting": [], "image": None}
    mode = "set" if followable(poster_set) else "manual"
    old = get(item_key)
    outcomes = await apply.apply(item_key, assignments, origin, mode) if assignments else []
    ok = [o for o in outcomes if o.ok]
    snapshot = {slot: version for slot, version in snapshot.items() if any(o.slot_id == slot and o.ok for o in outcomes)}
    if ok or not assignments:
        relink = not old or old["source"] != poster_set.source or old["set_key"] != poster_set.set_key
        _store(item, poster_set, origin, snapshot)
        waiting = _mark_waiting(item, poster_set)
        if relink and followable(poster_set):
            reviews.resolve_for(item_key, ("new_item", "new_season", "detect", "set_changed"))
        else:
            reviews.resolve_for(item_key, ("new_item", "new_season", "detect"))
            retire_slot_changes(item_key, {o.slot_id for o in ok})
    else:
        waiting = []
    if ok:
        event("info", "set", f"{item['title']}: linked to set \"{poster_set.title}\" by {poster_set.designer} "
                             f"({poster_set.source}), {len(ok)} poster(s) set", item_key)
    return {
        "outcomes": [o.public() for o in outcomes],
        "written": len(ok),
        "failed": len(outcomes) - len(ok),
        "waiting": waiting,
        "image": next((o.image for o in ok if o.image), None),
    }


def bind_existing(item_key: str, poster_set: PosterSet, matched: dict[str, ImageRef], origin: str = "detect") -> None:
    """Bind without writing: the files in the folder already are this set's images."""
    database = db.get()
    item = database.one("SELECT * FROM items WHERE key=?", (item_key,))
    if not item:
        return
    snapshot = {}
    for slot, image in matched.items():
        snapshot[slot] = image.version()
        row = database.one("SELECT * FROM slots WHERE id=?", (slot,))
        values = {"mode": "set" if followable(poster_set) else "detected", "source": image.source,
                  "set_key": poster_set.set_key if followable(poster_set) else None, "image_id": image.image_id,
                  "image_modified": image.modified, "designer": image.designer or poster_set.designer,
                  "source_url": image.url}
        if row and row["file_sha1"]:
            values["written_sha1"] = row["file_sha1"]
        database.update("slots", "id", slot, values)
    _store(item, poster_set, origin, snapshot)
    waiting = _mark_waiting(item, poster_set)
    reviews.resolve_for(item_key, ("new_item", "new_season", "detect", "set_changed"))
    event("info", "set", f"{item['title']}: linked to set \"{poster_set.title}\" by {poster_set.designer} "
                         f"({len(matched)} file(s) matched{', ' + str(len(waiting)) + ' pending' if waiting else ''})",
          item_key)


def unbind(item_key: str) -> None:
    database = db.get()
    database.execute("DELETE FROM bindings WHERE item_key=?", (item_key,))
    reviews.resolve_for(item_key, ("set_changed",))
    database.execute(
        "UPDATE slots SET waiting=0, wait_given_up=0, mode=CASE WHEN mode='set' THEN 'manual' ELSE mode END "
        "WHERE item_key=?",
        (item_key,),
    )
    event("info", "set", "Unlinked from set", item_key)


async def handle_new_season(item_key: str, number: int) -> str:
    """A season appeared in Plex. Returns what happened (for logs and tests)."""
    database = db.get()
    item = database.one("SELECT * FROM items WHERE key=?", (item_key,))
    if not item:
        return "missing"
    slot = slot_id("season", item_key, number)
    row = database.one("SELECT * FROM slots WHERE id=?", (slot,))
    if row and row["file"]:
        return "has_file"
    bound = get(item_key)
    label = f"{item['title']} – {season_label(number)}"
    if bound:
        try:
            poster_set = await catalog.load_set(bound["source"], bound["set_key"], item, fresh=True)
        except SourceError as exc:
            event("warning", "set", f"{label}: cannot load set ({exc}), retrying at the next set check", item_key)
            database.update("slots", "id", slot, {"waiting": 1, "waiting_since": db.now(), "wait_checked_at": db.now()})
            return "error"
        if poster_set is None:
            database.update("bindings", "item_key", item_key, {"state": "gone", "note": "Set no longer available"})
            reviews.add(item_key, "new_season", "Linked set is no longer available", season=number)
            await notify.send("review", f"Review: {label}", "The linked set is no longer available.",
                              item_key=item_key)
            return "set_gone"
        image = poster_set.image_for("season", number)
        if image:
            outcomes = await apply.apply(item_key, [Assignment(slot, image)], "season", "set")
            if outcomes and outcomes[0].ok:
                snapshot = bound["snapshot"]
                snapshot[slot] = image.version()
                database.update("bindings", "item_key", item_key, {"snapshot": db.dumps(snapshot),
                                                                   "checked_at": db.now()})
                event("info", "season", f"{label}: poster set from \"{bound['set_title']}\"", item_key)
                await notify.send("season", f"New season: {label}",
                                  f"Poster from the set \"{bound['set_title']}\" by {bound['designer']}.",
                                  image=outcomes[0].image, item_key=item_key)
                return "applied"
            return "failed"
        database.update("slots", "id", slot, {"waiting": 1, "waiting_since": db.now(), "wait_checked_at": db.now(),
                                              "wait_given_up": 0})
        if _hint(poster_set):
            database.update("bindings", "item_key", item_key, {"note": _hint(poster_set)})
        event("info", "season", f"{label}: not in the set yet, pending", item_key)
        await notify.send("waiting", f"Pending: {label}",
                          f"The set \"{bound['set_title']}\" by {bound['designer']} has no poster for "
                          f"{season_label(number)} yet. Checked again with every set check.", item_key=item_key)
        return "waiting"
    # No binding: offer sets that have this season.
    candidates = []
    try:
        ranked, _ = await catalog.gather_ranked(item, complete_top=3)
        candidates = [r.public() for r in ranked if r.set.image_for("season", number)][:6]
    except SourceError:
        candidates = []
    reviews.add(item_key, "new_season", "New season, the show is not linked to a set", season=number,
                data={"candidates": candidates})
    await notify.send("review", f"Review: {label}", "New season, the show is not linked to a set.",
                      item_key=item_key)
    return "review"


def _label(item: dict, season: int | None) -> str:
    return item["title"] if season is None else f"{item['title']}, {season_label(season)}"


async def check_binding(item_key: str, *, manual: bool = False, fresh: bool = True, announce: bool = True) -> dict:
    """Look at a bound set again: fill pending seasons and movies, report changed images. fresh=False for a set that was
    just read for another title, announce=False if someone else reports that it is gone."""
    database = db.get()
    item = database.one("SELECT * FROM items WHERE key=?", (item_key,))
    bound = get(item_key)
    result = {"applied": 0, "changed": 0, "waiting": 0, "gave_up": 0}
    if not item or not bound or item.get("gone"):
        return result

    def problem(message: str) -> dict:
        if bound["note"] != message:
            event("warning", "set", f"{item['title']}: {message}", item_key)
        database.update("bindings", "item_key", item_key, {"checked_at": db.now(), "note": message})
        return {**result, "failed": 1, "message": message}

    try:
        poster_set = await catalog.load_set(bound["source"], bound["set_key"], item, fresh=fresh)
    except SourceError as exc:
        return problem(str(exc)[:300])
    if poster_set is None:
        if bound["state"] != "gone":
            database.update("bindings", "item_key", item_key, {"state": "gone", "note": "Set no longer available",
                                                               "checked_at": db.now()})
            if announce:
                await notify.send("error", f"Set gone: {item['title']}",
                                  f"The linked set \"{bound['set_title']}\" is no longer available at {bound['source']}.",
                                  item_key=item_key)
        return problem("Set no longer available")
    snapshot = bound["snapshot"]
    notified = snapshot.get("_notified", {})
    to_apply: list[Assignment] = []
    filled: set[str] = set()  # slots that had no poster of the set yet
    changes = []
    max_wait = int(settings.get("wait_max_days") or 0) * 86400
    for slot, kind, season in _alive_slots(item):
        row = database.one("SELECT * FROM slots WHERE id=?", (slot,))
        if not row:
            continue
        image = _slot_image(poster_set, row, kind, season)
        previous = snapshot.get(slot)
        if kind == "movie" and not previous and not snapshot.get("_waits"):
            # Older versions could store a link after skipping a protected poster in Review.
            if not image:
                return problem("The linked set has no matching movie poster.")
            last_change = max(row["applied_at"] or 0, int(row["file_mtime"] or 0))
            if last_change > (bound["bound_at"] or 0):
                return problem("A newer poster was kept. Use Change set to replace it.")
            if row["file"] and not manual:
                return problem("Set linked without applying a poster. Use Check set to apply it.")
            to_apply.append(Assignment(slot, image))
            continue
        if chosen(row) and not (row["waiting"] and not row["file"]):  # pending: there is no poster of either kind
            continue
        if image is None:
            if row["waiting"]:
                result["waiting"] += 1
                if max_wait and row["waiting_since"] and row["waiting_since"] < db.now() - max_wait:
                    database.update("slots", "id", slot, {"waiting": 0, "wait_given_up": 1})
                    result["gave_up"] += 1
                    await notify.send("waiting", f"No longer pending: {_label(item, season)}",
                                      f"The set still has no poster after {settings.get('wait_max_days')} days. "
                                      "Select one manually.", item_key=item_key)
                else:
                    database.update("slots", "id", slot, {"wait_checked_at": db.now()})
            continue
        if row["waiting"] or not row["file"]:
            to_apply.append(Assignment(slot, image))
            filled.add(slot)
        elif previous and not image.same_version(previous) and row["set_key"] == poster_set.set_key:
            if settings.get("set_changes") == "apply":
                to_apply.append(Assignment(slot, image))
            elif not image.same_version(notified.get(slot)):
                changes.append({"slot": slot, "season": season, "kind": kind, "new": image.to_dict(),
                                "old_image": row["image_id"], "old_version": previous})
    if to_apply:
        outcomes = await apply.apply(item_key, to_apply, "set_update", "set")
        failures = [o for o in outcomes if not o.ok]
        if failures:
            result.update(failed=len(failures), message=failures[0].message)
        for outcome, assignment in zip(outcomes, to_apply):
            if outcome.ok:
                snapshot[assignment.slot_id] = assignment.ref.version()
                result["applied"] += 1
                if assignment.ref.kind == "season" or assignment.slot_id in filled and assignment.ref.kind == "movie":
                    await notify.send("season", f"Poster set: {_label(item, assignment.ref.season)}",
                                      f"The set \"{poster_set.title}\" now has a poster for it.",
                                      image=outcome.image, item_key=item_key)
    existing = reviews.open_for(item_key, "set_changed")
    merged_by_slot: dict[str, dict] = {}
    dropped_slots: set[str] = set()
    if existing:
        existing_set = existing["data"].get("set") or {}
        if existing_set.get("source") == poster_set.source and existing_set.get("set_key") == poster_set.set_key:
            for prior in existing["data"].get("changes", []):
                prior_slot = prior.get("slot")
                if not prior_slot:
                    continue
                slot_row = database.one("SELECT * FROM slots WHERE id=?", (prior_slot,))
                prior_kind, _, prior_season = parse_slot_id(prior_slot)
                current_image = _slot_image(poster_set, slot_row, prior_kind, prior_season)
                prior_ref = ImageRef.from_dict(prior["new"])
                if (slot_row and slot_row["mode"] == "set" and slot_row["source"] == poster_set.source
                        and slot_row["set_key"] == poster_set.set_key
                        and current_image is not None and current_image.same_version(prior_ref.version())
                        and not prior_ref.same_version(snapshot.get(prior_slot))):
                    merged_by_slot[prior_slot] = prior
                else:
                    dropped_slots.add(prior_slot)
    for slot in dropped_slots:
        notified.pop(slot, None)
    if changes:
        result["changed"] = len(changes)
        for change in changes:
            merged_by_slot[change["slot"]] = change
        merged = [merged_by_slot[slot] for slot in sorted(merged_by_slot, key=_slot_order)]
        reviews.add(item_key, "set_changed", _change_reason(len(merged), poster_set.title),
                    data={"changes": merged, "set": {"source": poster_set.source, "set_key": poster_set.set_key,
                                                     "title": poster_set.title}})
        for change in changes:
            notified[change["slot"]] = ImageRef.from_dict(change["new"]).version()
        await notify.send("set_changed", f"Set changed: {item['title']}",
                          f"{len(changes)} poster(s) changed in the set \"{poster_set.title}\" by {poster_set.designer}. "
                          "Apply or keep them under Review.", item_key=item_key)
    elif dropped_slots and existing:
        if not merged_by_slot:
            reviews.resolve(existing["id"])
        else:
            merged = [merged_by_slot[slot] for slot in sorted(merged_by_slot, key=_slot_order)]
            database.update(
                "reviews",
                "id",
                existing["id"],
                {
                    "data": db.dumps({**existing["data"], "changes": merged}),
                    "reason": _change_reason(len(merged), poster_set.title),
                },
            )
    snapshot["_notified"] = notified
    database.update("bindings", "item_key", item_key, {
        "snapshot": db.dumps(snapshot), "checked_at": db.now(), "set_updated": poster_set.updated,
        "set_title": poster_set.title, "set_url": poster_set.url or bound.get("set_url"), "state": "ok",
        "note": result.get("message") or (_hint(poster_set) if result["waiting"] else None),
    })
    return result


def _change_is_current(change: dict, bound: dict) -> bool:
    slot = change.get("slot")
    if not slot:
        return False
    ref = ImageRef.from_dict(change["new"])
    if ref.source != bound["source"] or ref.set_key != bound["set_key"]:
        return False
    row = db.get().one("SELECT * FROM slots WHERE id=?", (slot,))
    if not row or row["mode"] != "set" or row["source"] != bound["source"] or row["set_key"] != bound["set_key"]:
        return False
    if change.get("old_version") is not None:
        return bound["snapshot"].get(slot) == change["old_version"]
    if change.get("old_image") is not None:
        return row["image_id"] == change["old_image"]
    return True


async def accept_changes(review_id: int, take: bool) -> dict:
    review = reviews.get(review_id)
    if not review or review["kind"] != "set_changed":
        raise SourceError("Entry not found")
    item_key = review["item_key"]
    result: dict = {"written": 0}
    to_refresh: list[str] = []
    async with apply.item_lock(item_key):
        review = reviews.get(review_id)
        if not review or review["status"] != "open":
            return {"written": 0, "stale": True, "message": "This review is already closed"}
        bound = get(item_key)
        review_set = review["data"].get("set") or {}
        changes = review["data"].get("changes", [])
        if not bound or (review_set and (review_set.get("source") != bound["source"]
                                         or review_set.get("set_key") != bound["set_key"])):
            reviews.resolve(review_id)
            return {"written": 0, "stale": True, "message": "The linked set changed since this review was created"}
        valid = [change for change in changes if _change_is_current(change, bound)]
        stale_changes = [change for change in changes if change not in valid]
        snapshot = bound["snapshot"]
        notified = snapshot.get("_notified", {})
        if not valid:
            changed_notified = False
            for change in stale_changes:
                version = ImageRef.from_dict(change["new"]).version()
                if notified.get(change["slot"]) == version:
                    notified.pop(change["slot"], None)
                    changed_notified = True
            if changed_notified:
                snapshot["_notified"] = notified
                db.get().update("bindings", "item_key", item_key, {"snapshot": db.dumps(snapshot)})
            reviews.resolve(review_id)
            return {"written": 0, "stale": True, "message": "These poster changes are no longer current"}
        failed: set[str] = set()
        if take:
            assignments = [Assignment(change["slot"], ImageRef.from_dict(change["new"])) for change in valid]
            outcomes = await apply.apply(item_key, assignments, "set_update", "set", refresh=False, _locked=True)
            result["written"] = sum(1 for o in outcomes if o.ok)
            to_refresh = [o.slot_id for o in outcomes if o.ok]
            failed = {o.slot_id for o in outcomes if not o.ok}
            if failed:
                result.update(failed=len(failed), message=next(o.message for o in outcomes if not o.ok))
        for change in valid:
            if change["slot"] not in failed:
                snapshot[change["slot"]] = ImageRef.from_dict(change["new"]).version()
                notified.pop(change["slot"], None)
        for change in stale_changes:
            version = ImageRef.from_dict(change["new"]).version()
            if notified.get(change["slot"]) == version:
                notified.pop(change["slot"], None)
        snapshot["_notified"] = notified
        db.get().update("bindings", "item_key", item_key, {"snapshot": db.dumps(snapshot)})
        if failed:
            remaining = [change for change in valid if change["slot"] in failed]
            db.get().update("reviews", "id", review_id, {"data": db.dumps({**review["data"], "changes": remaining}),
                                                         "reason": result["message"]})
        else:
            reviews.resolve(review_id)
    if to_refresh:
        item = db.get().one("SELECT * FROM items WHERE key=?", (item_key,))
        if item:
            await apply.refresh_in_plex(item, to_refresh)
    return result
