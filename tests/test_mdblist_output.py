"""MDBList output, with the same local API stand-in used for sources and ratings."""
import pytest

from app import db
from app.flows import engine, graph, store
from app.lists import scrape
from app.posters import library


@pytest.fixture
def lists(world):
    world.fill_lists()
    scrape.reset()
    return world


def output(**config):
    return {
        "nodes": [
            {"id": "source", "type": "tmdb", "config": {"chart": "trending-movie-week", "limit": 20}},
            {"id": "list", "type": "mdblist_output", "config": config},
        ],
        "edges": [{"source": "source", "port": "out", "target": "list"}],
    }


async def test_create_rename_mirror_and_preview(lists):
    api = lists.mdblist
    assert not graph.check(output()).ok
    assert not graph.check(output(target="../user")).ok
    flow = store.create("MDBList", output(name="Popular", description="One\nTwo"))
    dry = await engine.run(flow)
    assert dry["mdblist"] == {"added": 3, "present": 0, "removed": 0, "failed": 0}
    assert not api.static and not db.get().scalar("SELECT COUNT(*) FROM mdblist_outputs")
    store.update(flow, dry_run=False)
    live = await engine.run(flow)
    assert live["outcome"] == "ok", live
    assert live["mdblist"] == dry["mdblist"] and live["added"] == 0
    assert api.static[20]["private"] and api.static[20]["description"] == "One\nTwo"
    assert store.recent_adds() == []
    assert [row["id"] for row in api.lists["20"]["movies"]] == [1001, 1002, 360920]
    api.page = 1
    before = len(api.calls)
    again = await engine.run(flow)
    assert again["mdblist"]["present"] == 3
    assert not any(call.startswith(("POST /lists", "PUT /lists")) for call in api.calls[before:])
    lists.tmdb.charts["/trending/movie/week"] = ["movie:1001", "movie:1003"]
    store.update(flow, graph=output(name="Updated", description="New"))
    dry = await engine.run(flow, dry_run=True)
    assert dry["mdblist"] == {"added": 1, "present": 1, "removed": 2, "failed": 0}
    assert api.static[20]["name"] == "Popular" and len(api.lists["20"]["movies"]) == 3
    live = await engine.run(flow)
    assert live["mdblist"] == dry["mdblist"]
    assert api.static[20]["name"] == "Updated" and api.static[20]["description"] == "New"
    assert [row["id"] for row in api.lists["20"]["movies"]] == [1001, 1003]
    assert store.run_detail(live["run"])["mdblist"] == live["mdblist"]
    assert store.run_titles(live["run"], show="removed")["total"] == 2
    assert api.calls.count("POST /lists/user/add") == 1
    store.update(flow, graph={"nodes": [], "edges": []})
    assert not db.get().scalar("SELECT COUNT(*) FROM mdblist_outputs")
    assert 20 in api.static


@pytest.mark.parametrize("node_id", ['my "list"', "back\\slash"])
async def test_dashboard_leaves_out_other_outputs_whatever_the_node_is_called(lists, node_id):
    """Node ids come from the client: a quote or backslash must not break the lookup of the node's type."""
    graph_ = output(name="Popular")
    graph_["nodes"][1]["id"] = graph_["edges"][0]["target"] = node_id
    flow = store.create("MDBList", graph_)
    store.update(flow, dry_run=False)
    assert (await engine.run(flow))["mdblist"]["added"] == 3
    assert store.recent_adds() == []


async def test_existing_static_list_and_rejected_writes(lists):
    api = lists.mdblist
    api.static[42] = {"id": 42, "name": "My list", "dynamic": False}
    api.lists["42"] = {"movies": [], "shows": [{"id": 1001, "mediatype": "show"}]}
    flow = store.create("MDBList", output(target="42"))
    store.update(flow, dry_run=False)
    api.reject_add = True
    result = await engine.run(flow)
    assert result["outcome"] == "partial" and result["mdblist"]["failed"] == 3
    assert api.lists["42"]["shows"] and "POST /lists/42/items/remove" not in api.calls
    api.reject_add = False
    api.ignore_description = True
    store.update(flow, graph=output(target="42", sync="append", description="Saved here"))
    result = await engine.run(flow)
    assert result["outcome"] == "partial" and result["mdblist"]["added"] == 3
    assert "description" in store.run_detail(result["run"])["notes"][0]
    assert api.lists["42"]["shows"] and api.static[42]["name"] == "My list"
    api.static[42]["dynamic"] = True
    store.update(flow, graph=output(target="42"))
    result = await engine.run(flow)
    assert result["mdblist"]["failed"] and api.lists["42"]["shows"]


async def test_mixed_list_keeps_movies_and_shows_separate(lists):
    flow = output(name="Mixed", private=False)
    flow["nodes"][0].update(type="mdblist", config={"list": "moviefan/netflix-ch"})
    result = await engine.run(store.create("Mixed", flow), dry_run=False)
    assert result["outcome"] == "ok", result
    assert lists.mdblist.static[20]["private"] is False
    assert len(lists.mdblist.lists["20"]["movies"]) == 2
    assert len(lists.mdblist.lists["20"]["shows"]) == 1


async def test_failed_source_never_empties_a_list(lists):
    flow = output(target="42")
    flow["nodes"][0].update(type="mdblist", config={"list": "not/found"})
    lists.mdblist.static[42] = {"id": 42, "name": "Mine", "dynamic": False}
    lists.mdblist.lists["42"] = {"movies": [{"id": 1001, "mediatype": "movie"}], "shows": []}
    result = await engine.run(store.create("Missing", flow), dry_run=False)
    assert result["outcome"] == "partial" and not result["mdblist"]["removed"]
    assert not any(call.startswith(("POST /lists", "PUT /lists")) for call in lists.mdblist.calls)


async def test_plex_mirror_distinguishes_missing_ids_from_an_empty_library(lists):
    key = lists.plex.add_movie("Movie", 2021, "1001")
    await lists.enable_libraries()
    await library.sync()
    source = output(name="Movies")
    source["nodes"][0].update(type="plex_library", config={"library": "1"})
    flow = store.create("Plex", source)
    store.update(flow, dry_run=False)
    assert (await engine.run(flow))["mdblist"]["added"] == 1

    lists.plex.items[key]["guids"] = []
    lists.plex.items[key]["updatedAt"] += 1
    await library.sync()
    before = len(lists.mdblist.calls)
    for dry in (True, False):
        result = await engine.run(flow, dry_run=dry)
        assert result["outcome"] == "partial" and not result["mdblist"]["removed"]
        detail = store.run_detail(result["run"])
        assert any("MDBList unchanged" in note and "1 title without" in note for note in detail["notes"])
    assert not any(call.startswith(("POST /lists", "PUT /lists")) for call in lists.mdblist.calls[before:])
    assert [movie["id"] for movie in lists.mdblist.lists["20"]["movies"]] == [1001]

    lists.plex.remove_item(key)
    await library.sync()
    held = await engine.run(flow)
    assert [movie["id"] for movie in lists.mdblist.lists["20"]["movies"]] == [1001]
    result = await engine.run(flow, released=store.release(flow, held["run"]))
    assert result["outcome"] == "ok" and result["mdblist"]["removed"] == 1
    assert not lists.mdblist.lists["20"]["movies"]


async def test_plex_mirror_counts_unresolved_rows_before_combining_editions(lists):
    lists.plex.add_movie("First", 2021, "1001")
    lists.plex.add_movie("Second", 2021, "1001")
    await lists.enable_libraries()
    await library.sync()
    source = output(name="Editions")
    source["nodes"][0].update(type="plex_library", config={"library": "1"})
    flow = store.create("Plex", source)
    store.update(flow, dry_run=False)
    result = await engine.run(flow)
    assert result["outcome"] == "ok" and result["mdblist"]["added"] == 1
    assert store.run_detail(result["run"])["nodes"][0]["entries"]["failed"] == 0

    lists.plex.add_movie("Missing", 2021, None)
    await library.sync()
    result = await engine.run(flow)
    assert result["outcome"] == "partial"
    assert store.run_detail(result["run"])["nodes"][0]["entries"]["failed"] == 1
