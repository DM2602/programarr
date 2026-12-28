"""Tests for T04 (grouped collections preview planner) and T05 (stable child ownership & sync)."""
from __future__ import annotations

import httpx
import pytest

from app import db
from app.collections import store as collection_store
from app.collections import sync as collection_sync
from app.flows import engine as flow_engine
from app.flows import graph as graphs
from app.flows import store as flow_store
from app.plex import Plex, PlexError
from app.posters import library as poster_library
from tests.test_web import client, run  # noqa: F401 - fixtures


def _grouped_graph(dimension: str = "director", name: str = "{group}", min_titles: int = 5,
                   max_groups: int | None = 20, max_items: int | None = None,
                   sync: str = "mirror", order: str = "alpha", sort_title: str = "",
                   library: str = "1") -> dict:
    return {
        "nodes": [
            {"id": "src1", "type": "plex_library", "config": {"library": library}, "position": {"x": 0, "y": 0}},
            {"id": "grp1", "type": "grouped_collections", "config": {
                "dimension": dimension,
                "name": name,
                "min_titles": min_titles,
                "max_groups": max_groups,
                "max_items": max_items,
                "sync": sync,
                "order": order,
                "sort_title": sort_title,
            }, "position": {"x": 300, "y": 0}},
        ],
        "edges": [{"source": "src1", "port": "out", "target": "grp1"}],
    }


def _seed_director_library(world) -> dict:
    """Groups of 6 (Alpha), 5 (Beta), and 4 (Gamma), with one co-directed film in Alpha and Beta."""
    keys: dict[str, list[str]] = {"Alpha": [], "Beta": [], "Gamma": []}
    tmdb_seq = 50000

    def add(title: str, year: int, studio: str, directors: list[str]) -> str:
        nonlocal tmdb_seq
        tmdb_seq += 1
        k = world.plex.add_movie(title, year, str(tmdb_seq))
        world.tmdb.add_title("movie", tmdb_seq, title, f"{year}-01-01")
        world.plex.set_tags(k, director=directors)
        world.plex.set_movie(k, studio=studio)
        return k

    # 1 co-directed film in both Alpha and Beta
    co_key = add("Shared Horizon", 2024, "North Star", ["Alpha Director", "Beta Director"])
    keys["Alpha"].append(co_key)
    keys["Beta"].append(co_key)

    # 5 more for Alpha -> 6 distinct
    for idx in range(5):
        keys["Alpha"].append(add(f"Alpha Film {idx + 1}", 2020 + (idx % 3), "North Star", ["Alpha Director"]))

    # 4 more for Beta -> 5 distinct
    for idx in range(4):
        keys["Beta"].append(add(f"Beta Film {idx + 1}", 2010 + (idx % 3), "Studio West", ["Beta Director"]))

    # 4 for Gamma -> 4 distinct (excluded at min_titles=5)
    for idx in range(4):
        keys["Gamma"].append(add(f"Gamma Film {idx + 1}", 1995, "Indie House", ["Gamma Director"]))

    return keys


async def _sync_movies(world) -> None:
    await world.enable_libraries()
    await poster_library.sync()


async def test_t04_preview_min_groups_codirected_ties_and_save_reopen(world, client):  # noqa: F811
    _seed_director_library(world)
    await _sync_movies(world)

    flow_id = flow_store.create("Directors", _grouped_graph(min_titles=5, max_items=4))
    # Saving and reopening preserves config and creates zero child rows
    reopened = client.get(f"/api/flows/{flow_id}").json()
    assert reopened["dry_run"] is True
    assert reopened["graph"]["nodes"][1]["config"]["min_titles"] == 5
    assert reopened["graph"]["nodes"][1]["config"]["max_items"] == 4
    assert db.get().scalar("SELECT COUNT(*) FROM collections") == 0

    world.plex.collection_calls.clear()
    world.plex.hub_calls.clear()
    res = await flow_engine.run(flow_id, "manual", dry_run=True)
    assert res["outcome"] == "ok", res
    detail = flow_store.run_detail(res["run"])
    grouped = next(node for node in detail["nodes"] if node["id"] == "grp1")["grouped"]

    assert grouped["frozen"] is None
    assert [(g["name"], g["count"], g["capped"]) for g in grouped["groups"]] == [
        ("Alpha Director", 6, 4),
        ("Beta Director", 5, 4),
    ]
    # Co-directed film is included in both eligible groups (sorted alpha)
    assert all(g["examples"] for g in grouped["groups"])
    assert [(e["name"], e["count"]) for e in grouped["excluded"]] == [("Gamma Director", 4)]
    assert "Below minimum of 5 titles (4)" in grouped["excluded"][0]["reason"]
    assert world.plex.collection_calls == []
    assert world.plex.hub_calls == []
    assert db.get().scalar("SELECT COUNT(*) FROM collections") == 0

    # Check ties & max_groups (Beta and Gamma both have 4 after removing 1 Beta film)
    flow_id_2 = flow_store.create("Studios", _grouped_graph(dimension="studio", min_titles=4, max_groups=2))
    res_s = await flow_engine.run(flow_id_2, "manual", dry_run=True)
    g_s = next(n for n in flow_store.run_detail(res_s["run"])["nodes"] if n["id"] == "grp1")["grouped"]
    assert [(g["name"], g["count"]) for g in g_s["groups"]] == [("North Star", 6), ("Indie House", 4)]
    assert [(e["name"], e["count"]) for e in g_s["excluded"]] == [("Studio West", 4)]
    assert "Over maximum of 2 groups" in g_s["excluded"][0]["reason"]

    # Check decade dimension
    flow_id_3 = flow_store.create("Decades", _grouped_graph(dimension="decade", min_titles=4))
    res_d = await flow_engine.run(flow_id_3, "manual", dry_run=True)
    g_d = next(n for n in flow_store.run_detail(res_d["run"])["nodes"] if n["id"] == "grp1")["grouped"]
    assert [(g["name"], g["count"]) for g in g_d["groups"]] == [("2020s", 6), ("1990s", 4), ("2010s", 4)]


async def test_t04_duplicate_director_names_report_conflict(world):
    id_a = world.plex.add_tag("director", "Alex Smith")
    id_b = world.plex.add_tag("director", "Alex Smith")
    assert id_a != id_b
    for idx in range(2):
        ka = world.plex.add_movie(f"Smith A {idx}", 2020 + idx, str(60000 + idx))
        world.tmdb.add_title("movie", 60000 + idx, f"Smith A {idx}", f"{2020 + idx}-01-01")
        world.plex.set_tags(ka, director=[id_a])
        kb = world.plex.add_movie(f"Smith B {idx}", 2022 + idx, str(60100 + idx))
        world.tmdb.add_title("movie", 60100 + idx, f"Smith B {idx}", f"{2022 + idx}-01-01")
        world.plex.set_tags(kb, director=[id_b])
    await _sync_movies(world)

    flow_id = flow_store.create("Dup names", _grouped_graph(dimension="director", min_titles=2))
    res = await flow_engine.run(flow_id, "manual", dry_run=False)
    detail = flow_store.run_detail(res["run"])
    grouped = next(n for n in detail["nodes"] if n["id"] == "grp1")["grouped"]
    assert len(grouped["groups"]) == 2
    assert len(grouped["conflicts"]) == 2
    assert all(g["status"] == "conflict" for g in grouped["groups"])
    assert world.plex.collection_calls == []


async def test_t05_sync_parity_idempotent_rename_and_preserves_state(world):
    _seed_director_library(world)
    await _sync_movies(world)

    flow_id = flow_store.create("Directors live", _grouped_graph(min_titles=5, name="{group}"))
    dry = await flow_engine.run(flow_id, "manual", dry_run=True)
    dry_grouped = next(n for n in flow_store.run_detail(dry["run"])["nodes"] if n["id"] == "grp1")["grouped"]
    dry_counts = [(g["name"], g["count"], g["capped"]) for g in dry_grouped["groups"]]

    # Live run matches preview counts
    world.plex.collection_calls.clear()
    world.plex.hub_calls.clear()
    live = await flow_engine.run(flow_id, "manual", dry_run=False)
    assert live["outcome"] == "ok", live
    live_grouped = next(n for n in flow_store.run_detail(live["run"])["nodes"] if n["id"] == "grp1")["grouped"]
    assert [(g["name"], g["count"], g["capped"]) for g in live_grouped["groups"]] == dry_counts
    assert all(g["status"] == "created" for g in live_grouped["groups"])

    alpha_row = next(r for r in collection_store.grouped_for_node(flow_id, "grp1") if r["group_name"] == "Alpha Director")
    original_plex_key = alpha_row["plex_key"]
    assert original_plex_key

    # Customize poster and visibility on the owned child (keeping sort_title consistent with the node config)
    collection_store.update(alpha_row["id"], {
        "poster": "custom.jpg",
        "poster_source": "upload",
        "poster_applied": original_plex_key,
        "show_recommended": 1,
        "show_home": 1,
        "visibility_applied": "1,1,0",
    })

    # Unchanged second live run writes NOTHING
    world.plex.collection_calls.clear()
    world.plex.hub_calls.clear()
    second = await flow_engine.run(flow_id, "manual", dry_run=False)
    assert second["outcome"] == "ok", second
    assert world.plex.collection_calls == []
    assert world.plex.hub_calls == []

    # Rename template keeps the exact same Plex key and preserves metadata (poster, visibility, sort title)
    flow_store.update(flow_id, graph=_grouped_graph(min_titles=5, name="Directed by {group}", sort_title="!01 {group}"))
    renamed = await flow_engine.run(flow_id, "manual", dry_run=False)
    assert renamed["outcome"] == "ok", renamed
    alpha_after = collection_store.get(alpha_row["id"])
    assert alpha_after["plex_key"] == original_plex_key
    assert alpha_after["title"] == "Directed by Alpha Director"
    assert alpha_after["poster"] == "custom.jpg"
    assert alpha_after["show_recommended"] == 1 and alpha_after["show_home"] == 1
    assert alpha_after["sort_title"] == "!01 Alpha Director"
    assert world.plex.collections[original_plex_key]["title"] == "Directed by Alpha Director"


async def test_t05_manual_conflict_isolation_retention_and_freeze(world, monkeypatch):
    keys = _seed_director_library(world)
    await _sync_movies(world)

    # Pre-existing manual collection collides with Beta Director ONLY
    manual_key = world.plex.add_collection("1", "Beta Director", [keys["Beta"][0]], smart=False)
    flow_id = flow_store.create("Directors safe", _grouped_graph(min_titles=5, name="{group}"))

    res = await flow_engine.run(flow_id, "manual", dry_run=False)
    assert res["outcome"] == "partial", res
    grouped = next(n for n in flow_store.run_detail(res["run"])["nodes"] if n["id"] == "grp1")["grouped"]
    assert {g["name"]: g["status"] for g in grouped["groups"]} == {
        "Alpha Director": "created",
        "Beta Director": "conflict",
    }
    # Manual collection was never adopted or deleted
    assert manual_key in world.plex.collections
    assert manual_key not in collection_store.managed_keys()
    assert world.plex.collections[manual_key]["items"] == [keys["Beta"][0]]

    # Remove the manual collection and let Beta sync, then simulate Beta dropping below min_titles
    world.plex.collections.pop(manual_key)
    assert (await flow_engine.run(flow_id, "manual", dry_run=False))["outcome"] == "ok"
    beta_row = next(r for r in collection_store.grouped_for_node(flow_id, "grp1") if r["group_name"] == "Beta Director")
    assert beta_row["plex_key"]

    # Raise min_titles to 6 -> Beta loses eligibility, MUST be retained in Plex & DB with group_note
    flow_store.update(flow_id, graph=_grouped_graph(min_titles=6, name="{group}"))
    world.plex.collection_calls.clear()
    ret = await flow_engine.run(flow_id, "manual", dry_run=False)
    assert ret["outcome"] == "ok", ret
    ret_grouped = next(n for n in flow_store.run_detail(ret["run"])["nodes"] if n["id"] == "grp1")["grouped"]
    assert [r["name"] for r in ret_grouped["retained"]] == ["Beta Director"]
    assert "Below minimum of 6 titles (5)" in ret_grouped["retained"][0]["reason"]
    assert beta_row["plex_key"] in world.plex.collections
    assert "Below minimum of 6 titles (5)" in collection_store.get(beta_row["id"])["group_note"]
    assert world.plex.collection_calls == []

    # Incomplete input (Plex error on collections listing) freezes ALL writes
    world.plex.broken["GET /library/sections/1/collections"] = 500
    world.plex.collection_calls.clear()
    frozen_res = await flow_engine.run(flow_id, "manual", dry_run=False)
    assert frozen_res["outcome"] == "partial"
    frozen_grouped = next(n for n in flow_store.run_detail(frozen_res["run"])["nodes"] if n["id"] == "grp1")["grouped"]
    assert frozen_grouped["frozen"] is not None
    assert world.plex.collection_calls == []
    world.plex.broken.clear()

    # Single-child failure isolates cleanly: fail edits on Alpha while Beta recovers
    flow_store.update(flow_id, graph=_grouped_graph(min_titles=5, name="Renamed {group}"))
    orig_edit_title = Plex.edit_title

    async def fail_one(self, section_key, rating_key, title, plex_type=18):
        if "Alpha" in title:
            raise PlexError("Plex returned 500 for Alpha", 500)
        return await orig_edit_title(self, section_key, rating_key, title, plex_type)

    monkeypatch.setattr(Plex, "edit_title", fail_one)
    partial = await flow_engine.run(flow_id, "manual", dry_run=False)
    assert partial["outcome"] == "partial"
    p_grouped = next(n for n in flow_store.run_detail(partial["run"])["nodes"] if n["id"] == "grp1")["grouped"]
    statuses = {g["name"]: g["status"] for g in p_grouped["groups"]}
    assert statuses == {"Alpha Director": "failed", "Beta Director": "unchanged"} or (
        statuses["Alpha Director"] == "failed" and statuses["Beta Director"] in ("synced", "unchanged"))
    assert world.plex.collections[beta_row["plex_key"]]["title"] == "Renamed Beta Director"


async def test_t05_lost_create_response_recovery(world, monkeypatch):
    _seed_director_library(world)
    await _sync_movies(world)

    flow_id = flow_store.create("Recover test", _grouped_graph(dimension="studio", min_titles=6))
    orig_create = Plex.create_collection
    calls = {"n": 0}

    async def create_then_lose_response(self, section_key, plex_type, title, item_keys):
        calls["n"] += 1
        # Plex actually creates the collection, but response is lost before Programarr saves plex_key
        await orig_create(self, section_key, plex_type, title, item_keys)
        raise PlexError("Plex is not responding (lost create response)")

    monkeypatch.setattr(Plex, "create_collection", create_then_lose_response)
    first = await flow_engine.run(flow_id, "manual", dry_run=False)
    assert first["outcome"] == "partial"
    created_in_plex = [c for c in world.plex.collections.values() if c["title"] == "North Star"]
    assert len(created_in_plex) == 1
    row = collection_store.grouped_for_node(flow_id, "grp1")[0]
    assert row["plex_key"] is None and row["pending_create"]

    # Next run recovers the exact created collection without making a duplicate
    monkeypatch.setattr(Plex, "create_collection", orig_create)
    second = await flow_engine.run(flow_id, "manual", dry_run=False)
    assert second["outcome"] == "ok", second
    assert len([c for c in world.plex.collections.values() if c["title"] == "North Star"]) == 1
    recovered = collection_store.get(row["id"])
    assert recovered["plex_key"] == created_in_plex[0]["ratingKey"]
    assert recovered["pending_create"] is None


async def test_t05_removed_node_detached_and_unbound_clone(world):
    _seed_director_library(world)
    await _sync_movies(world)

    flow_id = flow_store.create("Live grouped", _grouped_graph(dimension="decade", min_titles=5))
    flow_store.update(flow_id, dry_run=False)
    assert (await flow_engine.run(flow_id, "manual", dry_run=False))["outcome"] == "ok"
    owned = collection_store.grouped_for_node(flow_id, "grp1")
    assert len(owned) == 1 and owned[0]["plex_key"] in world.plex.collections

    # Clone starts dry-run and unbound (no child rows copied)
    clone_id = flow_store.clone(flow_id)
    assert flow_store.get(clone_id)["dry_run"] == 1
    assert collection_store.grouped_for_node(clone_id, "grp1") == []
    # Conflicts prevent going live with an identical grouped node in the same library
    clashes = collection_store.conflicts(clone_id, flow_store.get(clone_id)["graph"])
    assert clashes

    # Removing the grouped node detaches owned rows (in_flow=0) while leaving Plex intact
    empty_graph = {
        "nodes": [{"id": "src1", "type": "plex_library", "config": {"library": "1"}, "position": {"x": 0, "y": 0}}],
        "edges": [],
    }
    flow_store.update(flow_id, graph=empty_graph)
    detached = collection_store.get(owned[0]["id"])
    assert detached["in_flow"] == 0
    assert detached["plex_key"] in world.plex.collections
    assert graphs.check(_grouped_graph(dimension="director", name="No placeholder")).ok is False


async def test_t05_missing_source_movie_freezes_grouped_writes(world):
    keys = _seed_director_library(world)
    await _sync_movies(world)

    flow_id = flow_store.create("Studio mirror", _grouped_graph(dimension="studio", min_titles=5))
    first = await flow_engine.run(flow_id, "manual", dry_run=False)
    assert first["outcome"] == "ok", first
    north_row = next(r for r in collection_store.grouped_for_node(flow_id, "grp1") if r["group_name"] == "North Star")
    plex_key = north_row["plex_key"]
    original_members = set(world.plex.collections[plex_key]["items"])
    assert len(original_members) == 6

    # Remove one movie from Plex WITHOUT resyncing local items table so listing.movies misses it.
    missing_key = keys["Alpha"][-1]
    world.plex.items.pop(missing_key)
    world.plex.collection_calls.clear()

    res = await flow_engine.run(flow_id, "manual", dry_run=False)
    assert res["outcome"] == "partial", res
    grouped = next(n for n in flow_store.run_detail(res["run"])["nodes"] if n["id"] == "grp1")["grouped"]
    assert grouped["frozen"] is not None
    assert "not found in Plex" in grouped["frozen"]
    assert world.plex.collection_calls == []
    assert set(world.plex.collections[plex_key]["items"]) == original_members


async def test_t05_append_dry_run_reports_no_removals(world):
    _seed_director_library(world)
    await _sync_movies(world)

    # Sync live with Append and 6 movies in North Star
    flow_id = flow_store.create("Studio append", _grouped_graph(dimension="studio", min_titles=5, sync="append"))
    assert (await flow_engine.run(flow_id, "manual", dry_run=False))["outcome"] == "ok"

    # Cap to 5 matching movies while keeping North Star eligible: Append dry run must show 0 removals
    flow_store.update(flow_id, graph=_grouped_graph(dimension="studio", min_titles=5, max_items=5, sync="append"))
    dry_append = await flow_engine.run(flow_id, "manual", dry_run=True)
    assert dry_append["collections"]["removed"] == 0

    # Mirror dry run with the exact same cap reports 1 removal
    flow_store.update(flow_id, graph=_grouped_graph(dimension="studio", min_titles=5, max_items=5, sync="mirror"))
    dry_mirror = await flow_engine.run(flow_id, "manual", dry_run=True)
    assert dry_mirror["collections"]["removed"] == 1


async def test_t05_ordinary_output_conflicts_with_live_grouped_child(world, client):  # noqa: F811
    _seed_director_library(world)
    await _sync_movies(world)

    grouped_id = flow_store.create("Live directors", _grouped_graph(dimension="director", min_titles=5, name="{group}"))
    flow_store.update(grouped_id, dry_run=False)
    assert (await flow_engine.run(grouped_id, "manual", dry_run=False))["outcome"] == "ok"

    ordinary_graph = {
        "nodes": [
            {"id": "src1", "type": "plex_library", "config": {"library": "1"}, "position": {"x": 0, "y": 0}},
            {"id": "col1", "type": "collection", "config": {
                "library": "1", "name": "Alpha Director", "sync": "mirror", "order": "alpha",
                "limit": None, "sort_title": "",
            }, "position": {"x": 300, "y": 0}},
        ],
        "edges": [{"source": "src1", "port": "out", "target": "col1"}],
    }
    ordinary_id = flow_store.create("Ordinary clash", ordinary_graph)
    clashes = collection_store.conflicts(ordinary_id, ordinary_graph)
    assert clashes and "Alpha Director" in clashes[0]

    res = client.put(f"/api/flows/{ordinary_id}", json={"dry_run": False})
    assert res.status_code == 400 and "Alpha Director" in res.json()["detail"]


async def test_t05_background_retry_honors_grouped_conflicts(world, monkeypatch):
    _seed_director_library(world)
    await _sync_movies(world)

    flow_id = flow_store.create("Retry conflict", _grouped_graph(dimension="studio", min_titles=6))
    flow_store.update(flow_id, dry_run=False)
    orig_create = Plex.create_collection

    async def create_then_lose_response(self, section_key, plex_type, title, item_keys):
        await orig_create(self, section_key, plex_type, title, item_keys)
        raise PlexError("Plex is not responding (lost create response)")

    monkeypatch.setattr(Plex, "create_collection", create_then_lose_response)
    assert (await flow_engine.run(flow_id, "manual", dry_run=False))["outcome"] == "partial"
    monkeypatch.setattr(Plex, "create_collection", orig_create)

    created = [c for c in world.plex.collections.values() if c["title"] == "North Star"]
    assert len(created) == 1
    row = collection_store.grouped_for_node(flow_id, "grp1")[0]
    assert row["plex_key"] is None and row["pending_create"] and row["push_pending"] == 1

    # Change members in Plex so recover_pending_create() finds no exact match
    created[0]["items"].pop()

    # 1. Background retry must NOT create a duplicate same-named collection
    world.plex.collection_calls.clear()
    await collection_sync.process_queue()
    assert len([c for c in world.plex.collections.values() if c["title"] == "North Star"]) == 1
    after_retry = collection_store.get(row["id"])
    assert after_retry["push_pending"] == 0
    assert after_retry["pending_create"] is None
    assert after_retry["group_note"] and "North Star" in after_retry["group_note"]

    # 2. Re-arming push_pending and running flow again clears pending state & process_queue does nothing
    collection_store.update(row["id"], {"push_pending": 1, "group_note": None})
    run_res = await flow_engine.run(flow_id, "manual", dry_run=False)
    assert run_res["outcome"] == "partial"
    after_run = collection_store.get(row["id"])
    assert after_run["push_pending"] == 0 and after_run["pending_create"] is None
    assert after_run["group_note"]

    world.plex.collection_calls.clear()
    await collection_sync.process_queue()
    assert world.plex.collection_calls == []
    assert len([c for c in world.plex.collections.values() if c["title"] == "North Star"]) == 1


async def test_t05_dry_run_reads_actual_plex_membership(world):
    _seed_director_library(world)
    await _sync_movies(world)

    flow_id = flow_store.create("Studio drift", _grouped_graph(dimension="studio", min_titles=5))
    assert (await flow_engine.run(flow_id, "manual", dry_run=False))["outcome"] == "ok"
    north = next(r for r in collection_store.grouped_for_node(flow_id, "grp1") if r["group_name"] == "North Star")
    plex_key = north["plex_key"]
    assert len(world.plex.collections[plex_key]["items"]) == 6

    # Remove 1 member directly in Plex -> dry run must report 1 to add, 5 present
    world.plex.collections[plex_key]["items"].pop()
    dry_one = await flow_engine.run(flow_id, "manual", dry_run=True)
    assert dry_one["collections"]["added"] == 1
    assert dry_one["collections"]["removed"] == 0
    g_one = next(n for n in flow_store.run_detail(dry_one["run"])["nodes"] if n["id"] == "grp1")["grouped"]
    assert g_one["groups"][0]["status"] == "eligible"

    # Delete the entire collection directly in Plex -> dry run must report 6 to add
    world.plex.collections.pop(plex_key)
    dry_gone = await flow_engine.run(flow_id, "manual", dry_run=True)
    assert dry_gone["collections"]["added"] == 6


async def test_t05_unverified_director_freezes_grouped_writes(world, monkeypatch):
    from app import plex_values

    _seed_director_library(world)
    await _sync_movies(world)

    flow_id = flow_store.create("Directors verify", _grouped_graph(dimension="director", min_titles=5))
    assert (await flow_engine.run(flow_id, "manual", dry_run=False))["outcome"] == "ok"

    # Simulate Plex returning NOT_FOUND for one advertised director
    orig_holders = plex_values.Reader.holders

    async def unverified(self, kind, value):
        if kind == "director" and value.name == "Beta Director":
            return plex_values.Holders(problem=plex_values.NOT_FOUND)
        return await orig_holders(self, kind, value)

    monkeypatch.setattr(plex_values.Reader, "holders", unverified)
    world.plex.collection_calls.clear()
    res = await flow_engine.run(flow_id, "manual", dry_run=False)
    assert res["outcome"] == "partial"
    grouped = next(n for n in flow_store.run_detail(res["run"])["nodes"] if n["id"] == "grp1")["grouped"]
    assert grouped["frozen"] is not None and "not found in Plex" in grouped["frozen"]
    assert world.plex.collection_calls == []


async def test_t05_dry_run_reuses_picked_copy_selection(world):
    from app.collections import grouped as grouped_collections
    from app.flows.nodes import Title
    from app.media import store as media_store

    copy_a = world.plex.add_movie("Dual Copy", 2024, "77777")
    copy_b = world.plex.add_movie("Dual Copy", 2024, "77777", folder="Dual Copy (2024) 4K")
    world.tmdb.add_title("movie", 77777, "Dual Copy", "2024-01-01")
    world.plex.set_movie(copy_a, studio="Twin Studio")
    world.plex.set_movie(copy_b, studio="Twin Studio")
    await _sync_movies(world)

    media_id = await media_store.ensure("movie", 77777)
    assert media_id is not None

    # Create owned grouped child holding copy_a in Plex
    flow_id = flow_store.create("Dual test", _grouped_graph(dimension="studio", min_titles=1))
    child = collection_store.upsert_grouped_child(
        flow_id, "grp1", "1", "studio", "twin studio", "Twin Studio",
        {"name": "{group}", "sync": "mirror", "order": "alpha", "max_items": None},
    )
    plex_key = world.plex.add_collection("1", "Twin Studio", [copy_a])
    collection_store.update(child["id"], {"plex_key": plex_key, "plex_library": "1", "membership_library": "1"})
    db.get().execute(
        "INSERT INTO collection_items (collection_id, media_id, position, state, item_key) VALUES (?,?,1,'in_plex',?)",
        (child["id"], media_id, copy_a),
    )

    title = Title(media_id, {"title": "Dual Copy", "kind": "movie"}, picked=frozenset({copy_b}))
    group = grouped_collections.PlannedGroup(
        group_id="twin studio", name="Twin Studio", title="Twin Studio", sort_title=None,
        titles=[title], distinct_count=1, examples=["Dual Copy"], collection_id=child["id"], plex_key=plex_key,
    )

    # Mirror dry run detects the swap: add copy_b, remove copy_a
    mirror_counts, _, _ = await grouped_collections._dry_run_group_counts(
        Plex.from_settings(), "1", group, collection_store.get(child["id"]), mirror=True)
    assert mirror_counts["added"] == 1 and mirror_counts["removed"] == 1 and mirror_counts["present"] == 0

    # Append dry run keeps existing copy_a
    append_counts, _, _ = await grouped_collections._dry_run_group_counts(
        Plex.from_settings(), "1", group, collection_store.get(child["id"]), mirror=False)
    assert append_counts["present"] == 1 and append_counts["added"] == 0 and append_counts["removed"] == 0
