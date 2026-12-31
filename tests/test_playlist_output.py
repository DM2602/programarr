"""Owner playlist lifecycle through the flow engine and simulated Plex HTTP requests."""
import pytest

from app import db, settings
from app.flows import engine, graph, store
from app.plex import Plex, PlexError
from app.posters import library
from tests.test_collections import plex_world  # noqa: F401 - fixture


def output(**changes):
    return {
        "nodes": [
            {"id": "in", "type": "tmdb", "config": {"chart": "trending-movie-week"}},
            {"id": "out", "type": "playlist", "config": {"name": "Ranked", "library_keys": ["1"], **changes}},
        ],
        "edges": [{"source": "in", "port": "out", "target": "out"}],
    }


def preview(run):
    return store.run_detail(run["run"])["nodes"][-1]["playlist"]


@pytest.fixture
async def setup(plex_world):  # noqa: F811
    world = plex_world
    first, last, _show = world.plex.items
    extra = world.plex.add_movie("Heartland", 2026, "1003")
    await library.sync()
    flow = store.create("Movies", output())
    return flow, world.plex.playlists, first, last, extra


async def test_preview_sync_and_reorder(world, setup):
    flow, lists, a, b, c = setup
    dry = await engine.run(flow)
    plan = preview(dry)
    assert dry["outcome"] == "ok", plan
    assert dry["message"] == "Dry run: Plex playlist: 2 to add, 1 skipped"
    assert plan["action"] == "Create" and [i["title"] for i in plan["items"]] == ["Guarding Stars", "The Grinch"]
    assert plan["skipped"] == ["Steps: Not in the selected libraries"]
    assert not lists.calls and not db.get().scalar("SELECT COUNT(*) FROM playlist_outputs")
    assert not db.get().scalar("SELECT COUNT(*) FROM collections")
    store.update(flow, dry_run=False)
    live = await engine.run(flow)
    assert live["playlists"] == dry["playlists"] and live["playlists"]["added"] == 2
    assert live["added"] == 0 and not store.recent_adds()
    key, = lists.rows
    assert lists.rows[key]["title"] == "Ranked" and lists.keys(key) == [a, b]
    assert lists.calls == ["create", "rename"]
    lists.calls.clear()
    assert (await engine.run(flow))["playlists"]["present"] == 2
    assert not lists.calls

    # Only one addition and one move. The occurrence IDs are deliberately different from Plex keys.
    world.tmdb.charts["/trending/movie/week"] = ["movie:1003", "movie:1001", "movie:360920"]
    store.update(flow, graph=output(name="Another name"))
    dry = await engine.run(flow, dry_run=True)
    assert dry["playlists"]["moved"] == dry["playlists"]["added"] == 1 and not lists.calls
    assert (await engine.run(flow))["playlists"] == dry["playlists"]
    assert lists.keys(key) == [c, a, b] and lists.rows[key]["title"] == "Another name"
    assert lists.calls == ["rename", "add", "move"]

    world.tmdb.charts["/trending/movie/week"] = ["movie:360920", "movie:1003"]
    dry = await engine.run(flow, dry_run=True)
    assert preview(dry)["removed"] == ["Guarding Stars"] and lists.keys(key) == [c, a, b]
    live = await engine.run(flow)
    assert live["playlists"]["removed"] == 1 and live["playlists"]["moved"] == 1
    assert store.run_titles(live["run"], "moved")["counts"]["moved"] == 1
    assert lists.keys(key) == [b, c] and len(lists.rows) == 1
    assert store.run_detail(live["run"])["playlists"] == live["playlists"]
    assert not db.get().scalar("SELECT COUNT(*) FROM collection_items")


async def test_complete_result_without_playable_titles(world, setup):
    flow, lists, a, b, _ = setup
    store.update(flow, dry_run=False)
    # Steps is a valid source result that is not in the selected library.
    chart = "/trending/movie/week"
    original = world.tmdb.charts[chart]
    world.tmdb.charts[chart] = ["movie:1002"]
    empty = await engine.run(flow)
    assert preview(empty)["skipped"] == ["Steps: Not in the selected libraries"]
    assert not lists.calls and not lists.rows
    world.tmdb.charts[chart] = original
    await engine.run(flow)
    key, = lists.rows
    assert lists.keys(key) == [a, b]
    world.tmdb.charts[chart] = ["movie:1002"]
    dry = await engine.run(flow, dry_run=True)
    assert dry["playlists"]["removed"] == 2 and lists.keys(key) == [a, b]
    assert (await engine.run(flow))["outcome"] == "ok"
    assert lists.keys(key) == [] and key in lists.rows
    lists.calls.clear()
    assert (await engine.run(flow))["outcome"] == "ok" and not lists.calls


async def test_append_preserves_manual_duplicates_and_limits_total(world, setup):
    flow, lists, a, b, c = setup
    store.update(flow, graph=output(max_items=1), dry_run=False)
    await engine.run(flow)
    key, = lists.rows
    lists.add(key, [c, c])
    store.update(flow, graph=output(mode="append", max_items=2))
    lists.calls.clear()
    assert (await engine.run(flow))["playlists"]["added"] == 0
    assert lists.keys(key) == [a, c, c] and not lists.calls
    store.update(flow, graph=output(mode="append", max_items=4))
    assert (await engine.run(flow))["playlists"]["added"] == 1
    assert lists.keys(key) == [a, c, c, b] and lists.calls == ["add"]
    store.update(flow, graph=output())
    assert (await engine.run(flow))["playlists"]["removed"] == 2
    assert lists.keys(key) == [a, b]


async def test_collision_clone_detach_and_delete(setup):
    flow, lists, a, b, c = setup
    await engine.run(flow, dry_run=False)
    key, = lists.rows
    other = lists.create("Someone else's", [c])
    cloned = store.clone(flow)
    lists.calls.clear()
    assert (await engine.run(cloned, dry_run=False))["outcome"] == "partial"
    store.update(flow, graph=output(name="Someone else's"))
    assert (await engine.run(flow, dry_run=False))["outcome"] == "partial"
    assert lists.keys(other) == [c] and lists.keys(key) == [a, b] and not lists.calls
    store.update(flow, graph={"nodes": [], "edges": []})
    assert not db.get().scalar("SELECT COUNT(*) FROM playlist_outputs")
    store.update(flow, graph=output())
    assert (await engine.run(flow, dry_run=False))["outcome"] == "partial"
    assert not lists.calls
    store.update(cloned, graph=output(name="Copy"))
    assert (await engine.run(cloned, dry_run=False))["outcome"] == "ok"
    assert store.delete(cloned) and len(lists.rows) == 3
    assert not db.get().scalar("SELECT COUNT(*) FROM playlist_outputs")


async def test_lost_responses_reconcile_without_duplicate_writes(world, setup):
    flow, lists, a, b, c = setup
    lists.drop.update(["create", "rename", "add", "remove", "move"])
    store.update(flow, dry_run=False)
    assert (await engine.run(flow))["outcome"] == "ok"
    key, = lists.rows
    world.tmdb.charts["/trending/movie/week"] = ["movie:1003", "movie:360920"]
    assert (await engine.run(flow))["outcome"] == "ok"
    assert lists.keys(key) == [c, b]
    assert not lists.drop
    assert (await engine.run(flow))["outcome"] == "ok"
    assert lists.calls == ["create", "rename", "add", "remove", "move"]


async def test_lost_create_survives_restart_and_never_adopts_namesake(world, setup, monkeypatch):
    flow, lists, a, b, c = setup
    store.update(flow, dry_run=False)
    original = Plex.playlists

    async def offline_after_post(plex):
        if lists.rows:
            raise PlexError("Disconnected")
        return await original(plex)

    with monkeypatch.context() as scoped:
        scoped.setattr(Plex, "playlists", offline_after_post)
        assert (await engine.run(flow))["outcome"] == "partial"
    pending, = lists.rows
    assert db.get().scalar("SELECT pending_title FROM playlist_outputs") == lists.rows[pending]["title"]
    db.init(db.get().path)
    manual = lists.create("ranked", [c])
    assert (await engine.run(flow))["outcome"] == "partial" and lists.calls == ["create"]
    lists.rows[manual]["title"] = "Mine"
    assert (await engine.run(flow, dry_run=True))["outcome"] == "ok" and lists.calls == ["create"]
    assert (await engine.run(flow))["outcome"] == "ok" and lists.calls == ["create", "rename"]
    assert lists.keys(manual) == [c] and lists.keys(pending) == [a, b]
    assert db.get().scalar("SELECT playlist_id FROM playlist_outputs") == pending


async def test_rejected_add_and_incomplete_source_freeze_mirror(world, setup):
    flow, lists, a, b, c = setup
    store.update(flow, dry_run=False)
    await engine.run(flow)
    key, = lists.rows
    world.tmdb.charts["/trending/movie/week"] = ["movie:1003"]
    world.plex.broken[f"PUT /playlists/{key}/items"] = 502
    lists.calls.clear()
    result = await engine.run(flow)
    assert result["outcome"] == "partial" and result["playlists"]["failed"]
    assert lists.keys(key) == [a, b] and not lists.calls
    world.plex.broken.clear()
    broken = output()
    broken["nodes"][0].update(type="mdblist", config={"list": "not/found"})
    store.update(flow, graph=broken)
    result = await engine.run(flow)
    assert result["outcome"] == "partial" and "Incomplete" in preview(result)["frozen"]
    assert not lists.calls and lists.keys(key) == [a, b]


async def test_owner_and_machine_are_required(world, setup, monkeypatch):
    flow, lists, a, b, c = setup
    store.update(flow, dry_run=False)
    await engine.run(flow)
    store.update(flow, graph=output(max_items=1))
    lists.calls.clear()
    world.plex.account = "different"
    assert (await engine.run(flow))["outcome"] == "partial"
    world.plex.account = "owner"
    with monkeypatch.context() as scoped:
        async def changed(_self):
            return {"machine": "different"}
        scoped.setattr(Plex, "identity", changed)
        assert (await engine.run(flow))["outcome"] == "partial"
    settings.set("plex_token", world.plex.add_viewer("guest"))
    assert (await engine.run(flow))["outcome"] == "partial"
    assert not lists.calls and not store.recent_adds()


async def test_mixed_dry_and_live_and_failed_episode_page(world, setup):
    flow, lists, a, b, c = setup
    spec = output(library_keys=["1", "2"], show_mode="all")
    spec["nodes"][0].update(type="plex_watchlist", config={"limit": 20})
    store.update(flow, graph=spec)
    dry = await engine.run(flow)
    assert [i["title"] for i in preview(dry)["items"]] == [
        "Guarding Stars", "Lupin S01E01", "Lupin S01E02", "The Grinch"]
    assert not lists.calls
    live = await engine.run(flow, dry_run=False)
    assert live["playlists"]["added"] == 4
    key, = lists.rows
    assert lists.keys(key) == [a, *world.plex.episodes, b]
    show = next(k for k, item in world.plex.items.items() if item["type"] == "show")
    world.plex.broken[f"GET /library/metadata/{show}/allLeaves"] = 503
    lists.calls.clear()
    result = await engine.run(flow, dry_run=False)
    assert result["outcome"] == "partial" and "Incomplete" in preview(result)["frozen"]
    assert not lists.calls and lists.keys(key) == [a, *world.plex.episodes, b]


async def test_large_playlist_batched_create_and_changed_last_page(world, setup, monkeypatch):
    flow, lists, a, b, _ = setup
    show = next(k for k, item in world.plex.items.items() if item["type"] == "show")
    world.plex.add_season(show, 2, episodes=197)
    spec = output(library_keys=["1", "2"], show_mode="all")
    spec["nodes"][0].update(type="plex_watchlist", config={"limit": 20})
    store.update(flow, graph=spec, dry_run=False)
    assert (await engine.run(flow))["playlists"]["added"] == 201
    key, = lists.rows
    assert lists.keys(key) == [a, *world.plex.episodes, b]
    assert lists.calls == ["create", "rename", "add", "add", "add", "add"]
    lists.calls.clear()
    assert (await engine.run(flow))["playlists"]["present"] == 201 and not lists.calls

    get = Plex._get

    async def changed(self, path, params=None, **kwargs):
        data = await get(self, path, params, **kwargs)
        if path == f"/playlists/{key}/items" and params["X-Plex-Container-Start"]:
            data["totalSize"] = 200
        return data

    monkeypatch.setattr(Plex, "_get", changed)
    store.update(flow, graph=output(max_items=1))
    failed = await engine.run(flow)
    assert failed["outcome"] == "partial" and "inconsistent page" in preview(failed)["frozen"]
    assert not lists.calls and lists.keys(key) == [a, *world.plex.episodes, b]


@pytest.mark.parametrize("bad", [
    {"name": ""}, {"name": "Bad\nname"}, {"library_keys": []}, {"library_keys": ["1", "1"]},
    {"library_keys": ["unknown"]}, {"mode": "merge"}, {"max_items": -1}, {"show_mode": "random"},
    {"max_items": 0.5}, {"max_items": False},
    {"recipients": ["guest"]}, {"recipient_ids": ["guest"]},
])
async def test_invalid_playlist_settings(setup, bad):
    assert not graph.check(output(**bad)).ok
