"""Tests for Task 07: creating, editing, verifying, and safely managing native Plex smart collections."""
from __future__ import annotations

import time
from urllib.parse import unquote

from app import db
from app.collections import store, sync
from app.flows import engine as flow_engine
from tests.test_web import client, run  # noqa: F401 - fixtures


def _setup_library(world, client):  # noqa: F811
    now = int(time.time())
    day = 86400
    m1 = world.plex.add_movie("Night Run", 2025, "5101")
    world.plex.set_genres(m1, "Thriller", "Drama")
    world.plex.set_movie(m1, addedAt=now - 2 * day)

    m2 = world.plex.add_movie("Silent Harbor", 2024, "5102")
    world.plex.set_genres(m2, "Thriller")
    world.plex.set_movie(m2, addedAt=now - 5 * day)

    m3 = world.plex.add_movie("Warm Laugh", 2025, "5103")
    world.plex.set_genres(m3, "Comedy")
    world.plex.set_movie(m3, addedAt=now - 1 * day)

    m4 = world.plex.add_movie("Old Thriller", 2020, "5104")
    world.plex.set_genres(m4, "Thriller")
    world.plex.set_movie(m4, addedAt=now - 60 * day)

    libs = client.post("/api/libraries/refresh").json()["libraries"]
    client.post("/api/libraries", json={"enabled": [lib["key"] for lib in libs]})
    job = run(client, "POST", "/api/setup/finish")
    assert job["status"] == "done", job
    return m1, m2, m3, m4


def _genre_id(client, label: str) -> str:  # noqa: F811
    opts = client.get("/api/collections/smart/options").json()
    return next(item["value"] for item in opts["genres"] if item["label"] == label)


def _no_static_membership_calls(calls: list[str]) -> None:
    forbidden = ("add ", "remove ", "move ", "sort ")
    assert not [c for c in calls if c.startswith(forbidden)], f"Unexpected membership mutations: {calls}"


async def test_save_edit_identical_and_watch_state_without_flow(world, client):  # noqa: F811
    m1, m2, m3, _ = _setup_library(world, client)
    thriller = _genre_id(client, "Thriller")
    comedy = _genre_id(client, "Comedy")

    rule = {
        "conditions": [
            {"field": "unplayed", "op": "is", "value": True},
            {"field": "genre", "op": "is", "value": thriller},
            {"field": "added_at", "op": "in_last", "amount": 30, "unit": "d"},
        ],
        "sort": "added_desc",
        "limit": 10,
    }

    world.plex.collection_calls.clear()
    created = client.post("/api/collections/smart", json={
        "library_key": "1",
        "title": "Fresh Thrillers",
        "rule": rule,
    })
    assert created.status_code == 200, created.text
    payload = created.json()
    assert payload["changed"] is True
    assert payload["recovered"] is False
    col = payload["collection"]
    col_id = col["id"]
    plex_key = col["plex_key"]
    assert col["smart"] is True
    assert col["live"] is True
    assert plex_key and world.plex.collections[plex_key]["smart"] is True
    assert "addedAt>>=-30d" in unquote(col["smart_query"])
    assert "limit=10" in col["smart_query"]
    assert [c for c in world.plex.collection_calls if c.startswith("smart-create ")] == [f"smart-create {plex_key}"]
    _no_static_membership_calls(world.plex.collection_calls)

    # Listed under Managed and Smart, excluded from Other, refused by bulk delete_others.
    managed = client.get("/api/collections").json()["collections"]
    assert any(row["id"] == col_id and row["smart"] is True for row in managed)
    smart_list = client.get("/api/collections/smart").json()["collections"]
    assert [row["id"] for row in smart_list] == [col_id]
    others = client.get("/api/collections/other").json()["collections"]
    assert all(row["key"] != plex_key for row in others)
    delete_res = await sync.delete_others([plex_key])
    assert delete_res["deleted"] == 0
    assert plex_key in world.plex.collections

    # Change play state in Plex and query live preview WITHOUT running any flow.
    world.plex.collection_calls.clear()
    before_preview = client.get(f"/api/collections/smart/{col_id}/preview").json()
    assert [item["key"] for item in before_preview["items"]] == [m1, m2]
    world.plex.set_movie(m1, viewCount=1)
    after_preview = client.get(f"/api/collections/smart/{col_id}/preview").json()
    assert [item["key"] for item in after_preview["items"]] == [m2]
    assert world.plex.collection_calls == []

    # Identical save performs zero write calls to Plex.
    identical = client.put(f"/api/collections/smart/{col_id}", json={
        "library_key": "1",
        "title": "Fresh Thrillers",
        "rule": rule,
    })
    assert identical.status_code == 200, identical.text
    assert identical.json()["changed"] is False
    assert world.plex.collection_calls == []

    # Edit rule & title in place: same plex_key, zero duplicate create, zero static writes.
    edited_rule = {
        "conditions": [
            {"field": "genre", "op": "is", "value": comedy},
            {"field": "added_at", "op": "in_last", "amount": 14, "unit": "d"},
        ],
        "sort": "title_asc",
        "limit": 5,
    }
    edited = client.put(f"/api/collections/smart/{col_id}", json={
        "library_key": "1",
        "title": "Recent Comedies",
        "rule": edited_rule,
    })
    assert edited.status_code == 200, edited.text
    assert edited.json()["changed"] is True
    assert edited.json()["collection"]["plex_key"] == plex_key
    assert edited.json()["collection"]["title"] == "Recent Comedies"
    assert not [c for c in world.plex.collection_calls if c.startswith("smart-create ")]
    assert f"smart-update {plex_key}" in world.plex.collection_calls
    assert f"title {plex_key}" in world.plex.collection_calls
    _no_static_membership_calls(world.plex.collection_calls)
    comedy_preview = client.get(f"/api/collections/smart/{col_id}/preview").json()
    assert [item["key"] for item in comedy_preview["items"]] == [m3]

    # Stop managing leaves the smart collection intact in Plex and moves it to Other.
    stopped = client.delete(f"/api/collections/smart/{col_id}")
    assert stopped.status_code == 200, stopped.text
    assert plex_key in world.plex.collections
    assert client.get("/api/collections/smart").json()["collections"] == []
    others_after = client.get("/api/collections/other").json()["collections"]
    assert any(row["key"] == plex_key and row["smart"] is True for row in others_after)


def test_unsupported_server_static_fallback_and_content_mismatch(world, client):  # noqa: F811
    _setup_library(world, client)
    thriller = _genre_id(client, "Thriller")
    rule = {
        "conditions": [
            {"field": "genre", "op": "is", "value": thriller},
            {"field": "unplayed", "op": "is", "value": True},
        ],
        "sort": "added_desc",
        "limit": 10,
    }

    # 1. Server older than 1.22.3 reports unsupported and refuses save with 501.
    world.plex.version = "1.21.0.3711"
    opts = client.get("/api/collections/smart/options").json()
    assert opts["smart_supported"] is False and "1.22.3" in (opts["support_note"] or "")
    res_old = client.post("/api/collections/smart", json={"library_key": "1", "title": "Old", "rule": rule})
    assert res_old.status_code == 501
    assert world.plex.collections == {}
    assert db.get().scalar("SELECT COUNT(*) FROM collections WHERE smart=1") == 0
    world.plex.version = "1.42.0"

    # 2. HTTP 501 from Plex on smart create returns 501 and leaves no DB row or collection.
    world.plex.smart_create_mode = "unsupported"
    res_501 = client.post("/api/collections/smart", json={"library_key": "1", "title": "No501", "rule": rule})
    assert res_501.status_code == 501
    assert world.plex.collections == {}
    assert db.get().scalar("SELECT COUNT(*) FROM collections WHERE smart=1") == 0

    # 3. Static fallback (smart=0) is deleted immediately and rejected with 501.
    world.plex.smart_create_mode = "static_fallback"
    res_static = client.post("/api/collections/smart", json={"library_key": "1", "title": "StaticBad", "rule": rule})
    assert res_static.status_code == 501
    assert "static" in res_static.json()["detail"].lower()
    assert world.plex.collections == {}
    assert db.get().scalar("SELECT COUNT(*) FROM collections WHERE smart=1") == 0

    # 4. Content mismatch on create is deleted immediately and rejected with 502.
    world.plex.smart_create_mode = "content_mismatch"
    res_mismatch = client.post("/api/collections/smart", json={"library_key": "1", "title": "Mismatch", "rule": rule})
    assert res_mismatch.status_code == 502
    assert "different" in res_mismatch.json()["detail"].lower()
    assert world.plex.collections == {}
    assert db.get().scalar("SELECT COUNT(*) FROM collections WHERE smart=1") == 0

    # 5. Content mismatch on edit preserves previous stored query and reports 502.
    world.plex.smart_create_mode = "ok"
    ok = client.post("/api/collections/smart", json={"library_key": "1", "title": "Good", "rule": rule})
    assert ok.status_code == 200
    col_id = ok.json()["collection"]["id"]
    original_query = ok.json()["collection"]["smart_query"]
    world.plex.smart_update_mode = "content_mismatch"
    bad_edit = client.put(f"/api/collections/smart/{col_id}", json={
        "library_key": "1",
        "title": "Good",
        "rule": {**rule, "limit": 3},
    })
    assert bad_edit.status_code == 502
    saved_after = db.get().one("SELECT smart_query, error FROM collections WHERE id=?", (col_id,))
    assert saved_after["smart_query"] == original_query
    assert saved_after["error"]


def test_manual_collision_and_lost_create_recovery_after_restart(world, client):  # noqa: F811
    m1, _, _, _ = _setup_library(world, client)
    thriller = _genre_id(client, "Thriller")
    rule = {
        "conditions": [{"field": "genre", "op": "is", "value": thriller}],
        "sort": "added_desc",
        "limit": 10,
    }

    # Unrelated manual collection with the same name blocks create and stays untouched.
    manual_key = world.plex.add_collection("1", "My Picks", [m1], smart=False)
    world.plex.collection_calls.clear()
    collided = client.post("/api/collections/smart", json={"library_key": "1", "title": "My Picks", "rule": rule})
    assert collided.status_code == 409
    assert world.plex.collection_calls == []
    assert world.plex.collections[manual_key]["smart"] is False
    assert world.plex.collections[manual_key]["items"] == [m1]

    # Lost create response followed by DB re-init (restart) recovers without duplicate POST.
    world.plex.smart_create_mode = "drop_create_response"
    world.plex.collection_calls.clear()
    first = client.post("/api/collections/smart", json={"library_key": "1", "title": "Recovered Picks", "rule": rule})
    assert first.status_code == 502
    assert len([c for c in world.plex.collection_calls if c.startswith("smart-create ")]) == 1
    pending_row = db.get().one("SELECT id, plex_key, pending_create FROM collections WHERE smart=1")
    assert pending_row["plex_key"] is None and pending_row["pending_create"]

    # Simulate process restart by reopening SQLite database file.
    db_path = db.get().path
    db.init(db_path)

    retry = client.post("/api/collections/smart", json={"library_key": "1", "title": "Recovered Picks", "rule": rule})
    assert retry.status_code == 200, retry.text
    assert retry.json()["recovered"] is True
    assert retry.json()["collection"]["id"] == pending_row["id"]
    assert retry.json()["collection"]["pending_create"] is False
    assert len([c for c in world.plex.collection_calls if c.startswith("smart-create ")]) == 1

    # Renaming onto the manual collection is also blocked with 409.
    col_id = retry.json()["collection"]["id"]
    world.plex.collection_calls.clear()
    rename_hit = client.put(f"/api/collections/smart/{col_id}", json={
        "library_key": "1",
        "title": "My Picks",
        "rule": rule,
    })
    assert rename_hit.status_code == 409
    assert world.plex.collection_calls == []


async def test_visibility_hub_guards_sync_queue_and_dry_run_safety(world, client):  # noqa: F811
    m1, _, _, _ = _setup_library(world, client)
    thriller = _genre_id(client, "Thriller")
    rule = {
        "conditions": [{"field": "genre", "op": "is", "value": thriller}],
        "sort": "added_desc",
        "limit": 10,
    }

    created = client.post("/api/collections/smart", json={
        "library_key": "1",
        "title": "Home Smart",
        "rule": rule,
    })
    assert created.status_code == 200
    col_id = created.json()["collection"]["id"]
    plex_key = created.json()["collection"]["plex_key"]

    # Visibility controls work when supported.
    vis = client.put(f"/api/collections/{col_id}", json={"show_recommended": True, "show_home": True})
    assert vis.status_code == 200, vis.text
    assert vis.json()["show_recommended"] is True and vis.json()["show_home"] is True
    assert world.plex.hub_flags("1", "Home Smart") == (True, True, False)

    # Unsupported hub update rolls back DB flags and returns 501.
    world.plex.smart_hub_supported = False
    bad_vis = client.put(f"/api/collections/{col_id}", json={"show_shared": True})
    assert bad_vis.status_code == 501
    assert db.get().scalar("SELECT show_shared FROM collections WHERE id=?", (col_id,)) == 0
    world.plex.smart_hub_supported = True

    # Sync, push, run_output, and queue never emit ordinary membership mutations for smart rows.
    db.get().execute("INSERT INTO media_cache (id, kind, tmdb_id, title) VALUES (999, 'movie', 99999, 'Queued')")
    db.get().execute(
        "INSERT INTO collection_items (collection_id, media_id, position, state, item_key) "
        "VALUES (?, 999, 1, 'in_plex', ?)",
        (col_id, m1),
    )
    db.get().execute("UPDATE collections SET push_pending=1 WHERE id=?", (col_id,))
    world.plex.collection_calls.clear()
    await sync.process_queue()
    push_res = await sync.push(col_id)
    assert push_res == {"ok": False, "smart": True}
    out_res = await sync.run_output(col_id, [], {}, None, dry_run=False)
    assert out_res.notes
    _no_static_membership_calls(world.plex.collection_calls)
    assert world.plex.collection_calls == []

    # Flow conflict check blocks a live flow from reusing the smart collection's name.
    flow_graph = {
        "nodes": [{
            "id": "col1",
            "type": "collection",
            "config": {"library": "1", "name": "Home Smart", "sync": "mirror", "order": "list"},
        }],
        "edges": [],
    }
    conflicts = store.conflicts(flow_id=999, graph=flow_graph)
    assert any("Home Smart" in msg for msg in conflicts)

    # Dry-run flow execution creates zero Plex collections/writes.
    world.plex.collection_calls.clear()
    world.plex.hub_calls.clear()
    flow_id = db.get().execute(
        "INSERT INTO flows (name, graph, version, enabled, dry_run) VALUES ('Dry Flow', ?, 1, 1, 1)",
        (db.dumps({"nodes": [{"id": "s1", "type": "plex_library", "config": {"library": "1"}}], "edges": []}),),
    ).lastrowid
    await flow_engine.run(flow_id)
    assert world.plex.collection_calls == []
    assert world.plex.hub_calls == []

    # Deleting stops managing and removes hub_order entries while keeping the Plex collection.
    db.get().execute(
        "INSERT INTO hub_order (library_key, context, entry, position, pinned) VALUES ('1', 'home', ?, 0, 0)",
        (f"collection:{col_id}",),
    )
    assert client.delete(f"/api/collections/smart/{col_id}").status_code == 200
    assert plex_key in world.plex.collections
    assert db.get().scalar("SELECT COUNT(*) FROM hub_order WHERE entry=?", (f"collection:{col_id}",)) == 0


def test_recovery_applies_title_rename_and_rejects_conflicting_rename(world, client):  # noqa: F811
    m1, _, _, _ = _setup_library(world, client)
    thriller = _genre_id(client, "Thriller")
    comedy = _genre_id(client, "Comedy")
    rule = {
        "conditions": [{"field": "genre", "op": "is", "value": thriller}],
        "sort": "added_desc",
        "limit": 10,
    }
    edited_rule = {
        "conditions": [{"field": "genre", "op": "is", "value": comedy}],
        "sort": "title_asc",
        "limit": 5,
    }

    # Case 1: rename + rule edit during recovery after a lost create response and restart.
    world.plex.smart_create_mode = "drop_create_response"
    world.plex.collection_calls.clear()
    first = client.post("/api/collections/smart", json={"library_key": "1", "title": "Original Smart", "rule": rule})
    assert first.status_code == 502
    pending_id = db.get().scalar("SELECT id FROM collections WHERE smart=1 AND title='Original Smart'")
    assert pending_id is not None

    db.init(db.get().path)
    world.plex.collection_calls.clear()
    recovered = client.put(f"/api/collections/smart/{pending_id}", json={
        "library_key": "1",
        "title": "Renamed On Recovery",
        "rule": edited_rule,
    })
    assert recovered.status_code == 200, recovered.text
    data = recovered.json()
    assert data["recovered"] is True
    plex_key = data["collection"]["plex_key"]
    assert data["collection"]["title"] == "Renamed On Recovery"
    assert world.plex.collections[plex_key]["title"] == "Renamed On Recovery"
    assert f"title {plex_key}" in world.plex.collection_calls
    assert f"smart-update {plex_key}" in world.plex.collection_calls
    assert not [c for c in world.plex.collection_calls if c.startswith("smart-create ")]

    # Subsequent identical save makes zero Plex writes.
    world.plex.collection_calls.clear()
    noop = client.put(f"/api/collections/smart/{pending_id}", json={
        "library_key": "1",
        "title": "Renamed On Recovery",
        "rule": edited_rule,
    })
    assert noop.status_code == 200 and noop.json()["changed"] is False
    assert world.plex.collection_calls == []

    # Case 2: conflicting rename during recovery binds under original title and leaves manual collection intact.
    manual_key = world.plex.add_collection("1", "My Picks", [m1], smart=False)
    world.plex.smart_create_mode = "drop_create_response"
    second = client.post("/api/collections/smart", json={"library_key": "1", "title": "Pending Conflict", "rule": rule})
    assert second.status_code == 502
    pending_id_2 = db.get().scalar("SELECT id FROM collections WHERE smart=1 AND title='Pending Conflict'")
    assert pending_id_2 is not None

    db.init(db.get().path)
    world.plex.collection_calls.clear()
    conflict_resp = client.put(f"/api/collections/smart/{pending_id_2}", json={
        "library_key": "1",
        "title": "My Picks",
        "rule": rule,
    })
    assert conflict_resp.status_code == 409
    assert world.plex.collections[manual_key]["smart"] is False
    assert world.plex.collections[manual_key]["items"] == [m1]
    assert world.plex.collection_calls == []
    bound = db.get().one("SELECT plex_key, title, pending_create FROM collections WHERE id=?", (pending_id_2,))
    assert bound["plex_key"] and bound["title"] == "Pending Conflict" and bound["pending_create"] is None


async def test_plex_client_smart_collection_round_trip_on_fake(world, client):  # noqa: F811
    from app.collections import smart
    from app.plex import TYPE_MOVIE, Plex

    _setup_library(world, client)
    plex = Plex.from_settings()
    ident = await plex.identity()
    supported, note = smart._support_status(ident.get("version"))
    assert supported, note

    rule_1 = smart.validate_rule({
        "conditions": [{"field": "unplayed", "op": "is", "value": True}],
        "sort": "added_desc",
        "limit": 5,
    })
    query_1 = smart.compile_smart_query(rule_1)
    created = await plex.create_smart_collection("1", TYPE_MOVIE, "Fake Round Trip", query_1)
    rating_key = str(created["ratingKey"])
    try:
        meta_1 = await plex.collection(rating_key)
        assert meta_1 is not None and smart._content_matches(meta_1, "1", query_1)
        items_1 = await plex.collection_items(rating_key)
        assert len(items_1) == 4

        rule_2 = smart.validate_rule({
            "conditions": [{"field": "unplayed", "op": "is", "value": True}],
            "sort": "title_asc",
            "limit": 2,
        })
        query_2 = smart.compile_smart_query(rule_2)
        await plex.update_smart_collection(rating_key, "1", query_2)
        meta_2 = await plex.collection(rating_key)
        assert meta_2 is not None and smart._content_matches(meta_2, "1", query_2)
        items_2 = await plex.collection_items(rating_key)
        assert len(items_2) == 2
    finally:
        await plex.delete_collection(rating_key)
    assert rating_key not in world.plex.collections
