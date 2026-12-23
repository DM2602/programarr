"""Set links must reflect actual writes, including choices between alternatives."""
from pathlib import Path

from app import db, settings
from app.posters import binding, catalog, library, reviews, tasks
from app.posters.sources import store_upload
from app.posters.sources.base import ImageRef
from tests.fakes.images import poster_for
from tests.test_web import client, run, setup_library  # noqa: F401


async def movie_with_file(world):
    key = world.plex.add_movie("Dune", 2021, "438631")
    world.mediux.add_movie_set("438631", "Dune", 2021, "willtong93")
    await world.enable_libraries()
    await library.sync()
    old = ImageRef("upload", store_upload(poster_for("old", "OLD")), "movie")
    await tasks.apply_image(key, f"m:{key}", old.to_dict())
    item = db.get().one("SELECT * FROM items WHERE key=?", (key,))
    sets, _ = await catalog.gather_ranked(item)
    return key, sets[0].set, Path(db.get().scalar("SELECT file FROM slots WHERE item_key=?", (key,)))


async def test_skipped_movie_write_never_links_or_resolves_review(world):
    key, poster_set, path = await movie_with_file(world)
    review_id = reviews.add(key, "new_item", "Pick a poster")
    before = path.read_bytes()
    result = await tasks.bind_set(key, poster_set.to_dict(), replace_all=False, review_id=review_id)
    assert result["written"] == 0 and path.read_bytes() == before
    assert binding.get(key) is None
    assert reviews.get(review_id)["status"] == "open"
    assert result["failed"] and "kept" in result["outcomes"][0]["message"]
    assert db.get().scalar("SELECT COUNT(*) FROM events WHERE item_key=? AND level='warning'", (key,))
    result = await tasks.bind_set(key, poster_set.to_dict(), replace_all=True, review_id=review_id)
    assert result["written"] == 1 and path.read_bytes() != before
    assert world.plex.selected_is_local(key)
    assert binding.get(key)["snapshot"][f"m:{key}"] == poster_set.images[0].version()
    assert reviews.get(review_id)["status"] == "done"


async def test_check_set_repairs_an_old_empty_movie_link(world):
    key, poster_set, path = await movie_with_file(world)
    before = path.read_bytes()
    # Older Review jobs could link without writing. A scheduled check must leave this file alone.
    db.get().execute("INSERT INTO bindings (item_key, source, set_key, bound_at, bound_by, snapshot) "
                     "VALUES (?,?,?,?, 'manual', '{}')", (key, poster_set.source, poster_set.set_key, db.now()))
    assert (await binding.check_binding(key))["applied"] == 0 and path.read_bytes() == before
    result = await tasks.check_one(key)
    assert result["applied"] == 1 and path.read_bytes() != before
    assert world.plex.selected_is_local(key)
    assert binding.get(key)["snapshot"][f"m:{key}"] == poster_set.images[0].version()
    assert (await tasks.check_one(key))["applied"] == 0
    # A subsequent deliberate manual override stays in place even on an explicit check.
    override = ImageRef("upload", store_upload(poster_for("mine", "MINE")), "movie")
    await tasks.apply_image(key, f"m:{key}", override.to_dict())
    chosen = path.read_bytes()
    assert (await tasks.check_one(key))["applied"] == 0 and path.read_bytes() == chosen


def test_show_status_filters_shows_with_and_without_their_seasons(world, client):
    show, _ = setup_library(world, client)
    url = "/api/library?type=show&status=unlinked&show_status="
    for state in ("ended", "running", None):
        db.get().update("items", "key", show, {"show_status": state})
        for choice in ("ended", "running", "unknown"):
            for seasons in (None, 2):
                data = client.get(url + choice + ("&seasons=true" if seasons else "")).json()
                if choice == (state or "unknown"):
                    assert data["total"] == 1 and data["cards"][0]["show_status"] == state
                    assert len(data["cards"][0]["seasons"] or []) == (seasons or 0)
                else:
                    assert data["total"] == 0
    # Movies have no status: with them in the list it does not count.
    assert client.get("/api/library?show_status=ended").json()["total"] == 2
    assert client.get("/api/library?type=movie&show_status=ended").json()["total"] == 1


def test_linked_tpdb_set_is_first_complete_and_preserves_variants(world, client):
    item_id = world.tpdb.add_item("Severance", 2022, "show")
    set_id = world.tpdb.add_show_set(item_id, "Another", [1, 2])
    alt_show = world.tpdb.add_poster(item_id, "Severance (2022)", "Another", set_id)
    alt_one = world.tpdb.add_poster(item_id, "Severance (2022) - Season 1", "Another", set_id)
    # Only the first cover makes the title page. The rest are on the set page.
    world.tpdb.items[item_id]["posters"] = world.tpdb.items[item_id]["posters"][:1]
    show, _ = setup_library(world, client)
    url = f"/api/items/{show}"
    sets = client.get(url + "/sets").json()["sets"]
    assert sets[0]["source"] == "mediux"
    partial = next(s for s in sets if s["source"] == "tpdb")
    assert not partial["loaded"] and len(partial["images"]) == 1
    assert run(client, "POST", url + "/bind", json={"token": partial["token"]})["result"]["written"] == 3
    sets = client.get(url + "/sets").json()["sets"]
    linked = sets[0]
    assert linked["set_key"] == set_id and linked["bound"] and linked["loaded"]
    assert len(sets) == 2 and len(linked["images"]) == 5
    settings.set("set_changes", "apply")
    for slot, index, image_id in [(f"s:{show}", 1, alt_show), (f"S:{show}:1", 3, alt_one)]:
        body = {"slot": slot, "token": linked["images"][index]["token"]}
        assert run(client, "POST", url + "/apply", json=body)["result"]["outcomes"][0]["ok"]
        assert binding.get(show)["snapshot"][slot] == f"{image_id}@"
    assert run(client, "POST", url + "/check")["result"]["applied"] == 0
    assert run(client, "POST", url + "/bind", json={"token": linked["token"]})["result"]["written"] == 3
    for slot, expected in [(f"s:{show}", alt_show), (f"S:{show}:1", alt_one)]:
        assert db.get().scalar("SELECT image_id FROM slots WHERE id=?", (slot,)) == expected
    world.tpdb.items[item_id]["posters"] = []
    db.get().execute("DELETE FROM cache WHERE key LIKE 'tpdb:item:%'")
    first = client.get(url + "/sets").json()["sets"][0]
    assert first["bound"] and first["loaded"] and len(first["images"]) == 5
    # An explicit choice while applying the whole set replaces just that variant.
    assert client.post(url + "/bind", json={"token": first["token"], "image_index": -1}).status_code == 400
    body = {"token": first["token"], "image_index": 0}
    assert run(client, "POST", url + "/bind", json=body)["result"]["written"] == 3
    assert db.get().scalar("SELECT image_id FROM slots WHERE id=?", (f"s:{show}",)) != alt_show
    assert db.get().scalar("SELECT image_id FROM slots WHERE id=?", (f"S:{show}:1",)) == alt_one


async def test_manual_check_keeps_newer_file_on_legacy_link(world):
    key, poster_set, path = await movie_with_file(world)
    db.get().execute("INSERT INTO bindings (item_key, source, set_key, bound_at, snapshot) "
                     "VALUES (?,?,?,?, '{}')", (key, poster_set.source, poster_set.set_key, db.now() - 60))
    newer = poster_for("other", "NEWER")
    path.write_bytes(newer)
    result = await tasks.check_one(key)
    assert result["failed"] == 1 and "newer" in result["message"]
    assert path.read_bytes() == newer and binding.get(key)["note"] == result["message"]


async def test_failed_change_stays_in_review_and_does_not_advance_snapshot(world, monkeypatch):
    from app.posters import sources
    from app.posters.sources.base import SourceError

    key, poster_set, path = await movie_with_file(world)
    await binding.bind(key, poster_set)
    slot = f"m:{key}"
    old_version = binding.get(key)["snapshot"][slot]
    before = path.read_bytes()
    changed = {**poster_set.images[0].to_dict(), "image_id": "changed"}
    review_id = reviews.add(key, "set_changed", "New poster", data={"changes": [{"slot": slot, "new": changed}]})

    async def unavailable(ref):
        raise SourceError("Poster unavailable")

    monkeypatch.setattr(sources, "fetch", unavailable)
    result = await binding.accept_changes(review_id, take=True)
    assert result["failed"] == 1 and result["message"] == "Poster unavailable"
    assert reviews.get(review_id)["status"] == "open"
    assert binding.get(key)["snapshot"][slot] == old_version and path.read_bytes() == before
