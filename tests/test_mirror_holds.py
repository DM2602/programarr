"""A mirror whose result shrinks to less than half keeps its titles until the user removes them on the page of the run."""
import pytest

from app import db, settings
from app.arr import library as arr_library
from app.collections import store as collections
from app.collections import sync
from app.flows import engine, holds, store
from app.lists import scrape
from app.posters import library
from tests.test_grouped_collections import _grouped_graph, _seed_director_library, _sync_movies
from tests.test_web import client, run  # noqa: F401 - fixture and helper

TRENDING = "/trending/movie/week"
OUTPUTS = {
    "collection": {"library": "1", "name": "Trending"},
    "playlist": {"name": "Ranked", "library_keys": ["1"]},
    "mdblist_output": {"name": "Popular"},
}


@pytest.fixture
async def world_(world):
    """TMDB's trending movies, Movie 1 to 12; 1 to 10 are in Plex."""
    world.fill_lists()
    scrape.reset()
    arr_library.reset()
    settings.set("automation", False)
    for number in range(1, 13):
        world.tmdb.add_title("movie", number, f"Movie {number}", "2020-01-01")
    for number in range(1, 11):
        world.plex.add_movie(f"Movie {number}", 2020, str(number))
    await world.enable_libraries()
    await library.sync()
    return world


def trending(world, *numbers: int) -> None:
    world.tmdb.charts[TRENDING] = [f"movie:{number}" for number in numbers]


def live(*outputs: str, **config) -> int:
    """A live flow from the chart to these outputs."""
    graph = {"nodes": [{"id": "in", "type": "tmdb", "config": {"chart": "trending-movie-week", "limit": 20}}], "edges": []}
    for kind in outputs or OUTPUTS:
        graph["nodes"].append({"id": kind, "type": kind, "config": {**OUTPUTS[kind], **config}})
        graph["edges"].append({"source": "in", "port": "out", "target": kind})
    flow_id = store.create("Trending", graph)
    store.update(flow_id, dry_run=False)
    return flow_id


def numbers(titles) -> list[int]:
    return sorted(int(title.removeprefix("Movie ")) for title in titles)


def collection(world, title: str = "Trending") -> list[int]:
    found = world.plex.find_collection(title)
    return numbers(world.plex.collection_titles(found["ratingKey"])) if found else []


def playlist(world) -> list[int]:
    key, = world.plex.playlists.rows
    return numbers(world.plex.items[entry]["title"] for entry in world.plex.playlists.keys(key))


def mdblist(world) -> list[int]:
    return sorted(row["id"] for row in world.mdblist.lists["20"]["movies"])


def notes(result: dict) -> list[str]:
    return store.run_detail(result["run"])["notes"]


# -- the rule -------------------------------------------------------------------------------------------
def test_only_the_number_of_titles_counts():
    def held(before: int, after: int, **agreed) -> bool:
        return holds.too_few("a", before, after, agreed)

    assert held(10, 4) and held(3, 1) and held(1, 0) and held(1000, 0)
    assert not held(10, 5) and not held(10, 10) and not held(10, 30) and not held(0, 0) and not held(1, 1)
    # What the user agreed to is the new measure, for this output only.
    assert not held(10, 2, a=2) and not held(10, 1, a=2) and not held(10, 0, a=0)
    assert held(10, 0, a=2) and held(10, 2, b=2) and held(10, 4, a=30)
    assert holds.hold("a", "A", 3, 1, ["B"] * 101).count == 101 and len(holds.hold("a", "A", 3, 1, ["B"] * 101).leaving) == 100
    assert holds.Hold("a", "A", 3, 1, [], 2).reason == "1 title instead of 3"


# -- what stays -----------------------------------------------------------------------------------------
async def test_every_mirror_keeps_its_titles(world_):
    trending(world_, *range(1, 11))
    flow_id = live()
    assert (await engine.run(flow_id))["outcome"] == "ok"
    assert collection(world_) == playlist(world_) == mdblist(world_) == list(range(1, 11))

    trending(world_, 1, 2, 3, 11)  # no error, only fewer
    world_.plex.collection_calls.clear()
    world_.plex.playlists.calls.clear()
    writes = len([call for call in world_.mdblist.calls if call.startswith(("POST /lists", "PUT /lists"))])
    for dry in (True, False):
        result = await engine.run(flow_id, dry_run=dry)
        assert result["outcome"] == "partial" and result["message"].endswith("removals on hold")
        assert collection(world_) == playlist(world_) == mdblist(world_) == list(range(1, 11))
        detail = store.run_detail(result["run"])
        assert notes(result) == ["Plex playlist: Nothing removed, 3 titles instead of 10",
                                 "MDBList unchanged: 4 titles instead of 10",
                                 "Trending: nothing taken out, 4 titles instead of 10"]
        names = sorted(f"Movie {number}" for number in range(4, 11))
        assert [(row["title"], row["before"], row["after"], sorted(row["leaving"]), row["count"]) for row in detail["held"]] == [
            ("Ranked", 10, 3, names, 7), ("Popular", 10, 4, names, 7), ("Trending", 10, 4, names, 7)]
        assert detail["can_release"] is not dry  # a dry run has nothing to release
    assert not world_.plex.playlists.calls
    assert len([call for call in world_.mdblist.calls if call.startswith(("POST /lists", "PUT /lists"))]) == writes

    # The next good result settles it, without the user.
    trending(world_, *range(1, 7))
    result = await engine.run(flow_id)
    assert result["outcome"] == "ok" and collection(world_) == playlist(world_) == mdblist(world_) == list(range(1, 7))
    assert store.run_detail(result["run"])["held"] == [] and store.held_runs() == []


async def test_half_of_the_titles_or_others_instead_go_at_once(world_):
    trending(world_, *range(1, 7))
    flow_id = live()
    await engine.run(flow_id)
    trending(world_, 1, 2, 3)
    assert (await engine.run(flow_id))["outcome"] == "ok"
    assert collection(world_) == playlist(world_) == mdblist(world_) == [1, 2, 3]
    trending(world_, 7, 8, 9)  # a new week: all others, but as many
    assert (await engine.run(flow_id))["outcome"] == "ok"
    assert collection(world_) == playlist(world_) == mdblist(world_) == [7, 8, 9]


async def test_an_empty_result_is_held_as_well(world_):
    trending(world_, 1)
    flow_id = live()
    await engine.run(flow_id)
    trending(world_)
    assert "Trending: nothing taken out, 0 titles instead of 1" in notes(await engine.run(flow_id))
    assert collection(world_) == playlist(world_) == mdblist(world_) == [1]


async def test_titles_that_are_not_in_plex_yet_count(world_):
    """A chart with new titles loses nothing, although only few of them are in Plex so far."""
    trending(world_, *range(1, 7))
    flow_id = live("collection")
    await engine.run(flow_id)
    for number in range(20, 25):
        world_.tmdb.add_title("movie", number, f"Movie {number}", "2020-01-01")
    trending(world_, 1, *range(20, 25))
    assert (await engine.run(flow_id))["outcome"] == "ok" and collection(world_) == [1]
    # The other way around: the list got much shorter, but nothing of it was in Plex.
    trending(world_, 1)
    assert (await engine.run(flow_id))["outcome"] == "ok" and collection(world_) == [1]


async def test_no_question_while_half_of_the_titles_in_plex_stay(world_):
    """Titles that are not in Plex count, but losing them is no loss in Plex."""
    for number in range(20, 35):
        world_.tmdb.add_title("movie", number, f"Movie {number}", "2020-01-01")
    flow_id = live("collection")
    for before, after in (((1, 2, 3, 4, 5), (2, 3, 4, 5, 6, 7)), ((1, 2, 3, 4), (3, 4))):
        trending(world_, *before, *range(20, 35))
        assert (await engine.run(flow_id))["outcome"] == "ok" and collection(world_) == list(before)
        trending(world_, *after)
        assert (await engine.run(flow_id))["outcome"] == "ok" and collection(world_) == list(after)
    trending(world_, 1, 2, 3, *range(20, 35))
    await engine.run(flow_id)
    trending(world_, 1)
    assert notes(await engine.run(flow_id)) == ["Trending: nothing taken out, 1 title instead of 18"]
    assert collection(world_) == [1, 2, 3]


async def test_held_titles_stay_through_a_sync(world_):
    """Queued titles that arrive bring the collection up to date between runs; that must not take out the others."""
    trending(world_, *range(1, 11))
    flow_id = live("collection")
    await engine.run(flow_id)
    trending(world_, 1, 11)
    await engine.run(flow_id)
    world_.plex.add_movie("Movie 11", 2020, "11")
    await library.sync()
    assert (await sync.process_queue())["arrived"] == 1
    assert collection(world_) == list(range(1, 12))  # new titles still join, as with an incomplete source
    assert collections.for_node(flow_id, "collection")["mirror_complete"] == 0


@pytest.mark.parametrize("output, setting, titles", [
    ("collection", "sync", collection), ("playlist", "mode", playlist), ("mdblist_output", "sync", mdblist)])
async def test_append_takes_nothing_out_and_asks_nothing(world_, output, setting, titles):
    trending(world_, *range(1, 11))
    flow_id = live(output, **{setting: "append"})
    await engine.run(flow_id)
    trending(world_, 1)
    result = await engine.run(flow_id)
    assert result["outcome"] == "ok" and titles(world_) == list(range(1, 11)) and not store.held_runs()


async def test_a_move_to_another_library_asks_as_well(world_):
    """It deletes the collection where it is now, so the new one counts against the titles of that."""
    world_.plex.add_movie_library("3", "Filme 4K", "movies4k")
    for number in (1, 2):
        world_.plex.add_movie(f"Movie {number}", 2020, str(number), section="3")
    await world_.enable_libraries()
    await library.sync()
    trending(world_, *range(1, 11))
    flow_id = live("collection")
    await engine.run(flow_id)
    graph = store.get(flow_id)["graph"]
    graph["nodes"][1]["config"]["library"] = "3"
    store.update(flow_id, graph=graph)
    for chart in ((), range(1, 11)):  # the source answers with nothing, or the library has only two of them
        trending(world_, *chart)
        held = await engine.run(flow_id)
        assert notes(held) == [f"Trending: not moved to Filme 4K, {len(chart) and 2} titles instead of 10"]
        assert world_.plex.find_collection("Trending")["section"] == "1" and collection(world_) == list(range(1, 11))
    agreed = await engine.run(flow_id, released=store.release(flow_id, held["run"]))
    assert agreed["outcome"] == "ok" and world_.plex.find_collection("Trending")["section"] == "3"
    assert collection(world_) == [1, 2] and len(world_.plex.collections) == 1


async def test_a_show_in_a_playlist_is_one_title(world_):
    """One of three titles leaves, although it brings along most of the entries."""
    world_.plex.add_show("Lupin", 2021, "96677", "383365", seasons=[1, 2, 3])
    await library.sync()
    flow_id = live("playlist", library_keys=["1", "2"], show_mode="all")
    graph = store.get(flow_id)["graph"]
    graph["nodes"][0].update(type="plex_watchlist", config={})
    store.update(flow_id, graph=graph)

    def watchlist(*titles: str) -> None:
        world_.watchlist.titles.clear()
        for title in titles:
            world_.watchlist.add("show" if title == "Lupin" else "movie", title, 2021 if title == "Lupin" else 2020)

    watchlist("Movie 1", "Lupin", "Movie 2")
    await engine.run(flow_id)
    key, = world_.plex.playlists.rows
    assert len(world_.plex.playlists.keys(key)) == 2 + len(world_.plex.episodes) >= 8
    watchlist("Movie 2")
    held = await engine.run(flow_id)
    assert sorted(store.run_detail(held["run"])["held"][0]["leaving"]) == ["Lupin", "Movie 1"]
    watchlist("Movie 1", "Movie 2")
    assert (await engine.run(flow_id))["outcome"] == "ok" and playlist(world_) == [1, 2]


async def test_titles_with_the_same_name_count_one_by_one(world_):
    """Two shows called Ghosts and two movies called Movie 1: three of four leave."""
    for number, year in ((88236, 2019), (125988, 2021)):
        world_.plex.add_show("Ghosts", year, str(number), seasons=[1])
        world_.tmdb.add_title("tv", number, "Ghosts", f"{year}-01-01")
    world_.plex.add_movie("Movie 1", 1984, "1984")
    world_.tmdb.add_title("movie", 1984, "Movie 1", "1984-01-01")
    await library.sync()
    flow_id = live("playlist", library_keys=["1", "2"], show_mode="all")
    graph = store.get(flow_id)["graph"]
    graph["nodes"][0].update(type="plex_watchlist", config={})
    store.update(flow_id, graph=graph)
    world_.watchlist.titles.clear()
    world_.watchlist.add("show", "Ghosts", 2019, "tmdb://88236")
    world_.watchlist.add("show", "Ghosts", 2021, "tmdb://125988")
    world_.watchlist.add("movie", "Movie 1", 1984, "tmdb://1984")
    world_.watchlist.add("movie", "Movie 1", 2020, "tmdb://1")
    await engine.run(flow_id)
    key, = world_.plex.playlists.rows
    before = world_.plex.playlists.keys(key)
    del world_.watchlist.titles[:3]
    held, = store.run_detail((await engine.run(flow_id))["run"])["held"]
    assert (held["before"], held["after"]) == (4, 1) and world_.plex.playlists.keys(key) == before
    assert sorted(held["leaving"]) == ["Ghosts", "Ghosts", "Movie 1"]


async def test_two_copies_of_a_show_are_one_title(world_):
    """The second copy fills the gaps of the first. When the movie leaves, one of two titles stays."""
    for folder, seasons in (("Lupin", [1]), ("Lupin 4K", [1, 2])):
        world_.plex.add_show("Lupin", 2021, "96677", "383365", seasons=seasons, folder=folder)
    await library.sync()
    flow_id = live("playlist", library_keys=["1", "2"], show_mode="all")
    graph = store.get(flow_id)["graph"]
    graph["nodes"][0].update(type="plex_watchlist", config={})
    store.update(flow_id, graph=graph)
    world_.watchlist.titles.clear()
    world_.watchlist.add("movie", "Movie 1", 2020, "tmdb://1")
    world_.watchlist.add("show", "Lupin", 2021, "tmdb://96677")
    await engine.run(flow_id)
    key, = world_.plex.playlists.rows
    shows = {world_.plex.episodes[entry]["show"] for entry in world_.plex.playlists.keys(key)[1:]}
    assert len(shows) == 2
    del world_.watchlist.titles[0]
    assert (await engine.run(flow_id))["outcome"] == "ok" and len(world_.plex.playlists.keys(key)) == 4
    world_.watchlist.titles.clear()
    held, = store.run_detail((await engine.run(flow_id))["run"])["held"]
    assert (held["before"], held["after"], held["leaving"]) == (1, 0, ["Lupin"])


async def test_a_list_of_the_user_survives_the_first_run(world_):
    """An existing list chosen as target holds titles nobody put there through the flow."""
    world_.mdblist.static[30] = {"id": 30, "name": "Mine", "dynamic": False, "private": True}
    world_.mdblist.lists["30"] = {"movies": [{"id": number, "title": f"Movie {number}", "mediatype": "movie",
                                              "ids": {"tmdb": number}} for number in (5, 6, 7, 8, 777)], "shows": []}
    trending(world_, 1)
    flow_id = live("mdblist_output", target="30", name="")
    held = await engine.run(flow_id)
    assert [row["id"] for row in world_.mdblist.lists["30"]["movies"]] == [5, 6, 7, 8, 777]
    assert store.run_detail(held["run"])["held"][0]["leaving"] == ["TMDB movie 5", "TMDB movie 6", "TMDB movie 7",
                                                                  "TMDB movie 777", "TMDB movie 8"]


async def test_groups_are_held_one_by_one(world, client):  # noqa: F811
    keys = _seed_director_library(world)
    await _sync_movies(world)
    flow_id = store.create("Directors", _grouped_graph(min_titles=2))
    store.update(flow_id, dry_run=False)
    assert (await engine.run(flow_id))["outcome"] == "ok"
    for key in keys["Alpha"][2:]:  # two of six stay, those of the others do too
        world.plex.remove_item(key)
    await library.sync()
    for dry in (True, False):
        result = await engine.run(flow_id, dry_run=dry)
        detail = store.run_detail(result["run"])
        assert [(row["title"], row["before"], row["after"], row["count"]) for row in detail["held"]] == [
            ("Alpha Director", 6, 2, 4)] and not result["collections"]["removed"]
        assert detail["notes"] == ["Alpha Director: nothing taken out, 2 titles instead of 6"]
    grouped = next(node for node in detail["nodes"] if node["id"] == "grp1")["grouped"]
    assert {group["name"]: group["status"] for group in grouped["groups"]} == {
        "Alpha Director": "frozen", "Beta Director": "unchanged", "Gamma Director": "unchanged"}
    assert (await engine.run(flow_id, released=store.release(flow_id, result["run"])))["outcome"] == "ok"


# -- the user agrees ------------------------------------------------------------------------------------
def test_removed_on_the_page_of_the_run(world_, client):  # noqa: F811
    def latest() -> dict:
        return client.get(f"/api/flows/runs/{client.get('/api/flows/runs').json()['runs'][0]['id']}").json()

    def held_runs() -> list[int]:
        return client.get("/api/overview").json()["todo"]["flows_held"]

    trending(world_, *range(1, 11))
    flow_id = live()
    run(client, "POST", f"/api/flows/{flow_id}/run")
    assert held_runs() == [] and latest()["can_release"] is False
    trending(world_, 1, 2, 3)
    run(client, "POST", f"/api/flows/{flow_id}/run")
    first = latest()
    assert held_runs() == [first["id"]] and first["can_release"] and len(first["held"]) == 3
    assert world_.discord.titles() == ["Trending", "Nothing removed: Trending"]
    assert world_.discord.messages[-1]["embeds"][0]["description"].splitlines() == [
        "**Ranked**: 3 titles instead of 10", "**Popular**: 3 titles instead of 10", "**Trending**: 3 titles instead of 10"]

    # Later runs keep asking, on their own page. The message comes once.
    run(client, "POST", f"/api/flows/{flow_id}/run")
    run(client, "POST", f"/api/flows/{flow_id}/run", json={"dry_run": True})
    second = client.get(f"/api/flows/runs/{held_runs()[0]}").json()
    assert second["id"] > first["id"] and second["can_release"] and len(world_.discord.messages) == 2
    assert client.get(f"/api/flows/runs/{first['id']}").json()["can_release"] is False
    refused = client.post(f"/api/flows/{flow_id}/run", json={"release": first["id"]})
    assert refused.status_code == 409 and refused.json()["detail"] == "There is a newer run, or the flow has changed"

    job = run(client, "POST", f"/api/flows/{flow_id}/run", json={"release": second["id"]})
    assert job["result"]["outcome"] == "ok" and job["result"]["dry_run"] is False
    assert collection(world_) == playlist(world_) == mdblist(world_) == [1, 2, 3]
    assert held_runs() == [] and latest()["held"] == []
    assert client.post(f"/api/flows/{flow_id}/run", json={"release": latest()["id"]}).status_code == 409
    # It held for that one time.
    trending(world_, 1)
    run(client, "POST", f"/api/flows/{flow_id}/run")
    assert collection(world_) == [1, 2, 3] and len(held_runs()) == 1
    # A flow back in dry run has nothing to decide, and a changed one has to run first.
    store.update(flow_id, dry_run=True)
    assert held_runs() == []
    store.update(flow_id, dry_run=False)
    assert len(held_runs()) == 1 and latest()["can_release"]
    graph = store.get(flow_id)["graph"]
    graph["nodes"][0]["config"]["limit"] = 10
    store.update(flow_id, graph=graph)
    assert held_runs() == [] and latest()["can_release"] is False and latest()["held"]
    # Agreeing on the page of a live run removes the titles, whatever the flow is set to.
    run(client, "POST", f"/api/flows/{flow_id}/run")
    store.update(flow_id, dry_run=True)
    job = run(client, "POST", f"/api/flows/{flow_id}/run", json={"release": latest()["id"]})
    assert job["result"]["dry_run"] is False and collection(world_) == playlist(world_) == mdblist(world_) == [1]


async def test_agreed_to_three_titles_not_to_one(world_):
    trending(world_, *range(1, 11))
    flow_id = live()
    await engine.run(flow_id)
    trending(world_, 1, 2, 3)
    held = await engine.run(flow_id)
    trending(world_, 1)  # even fewer by the time the user decides
    again = await engine.run(flow_id, released=store.release(flow_id, held["run"]))
    assert again["outcome"] == "partial" and collection(world_) == playlist(world_) == mdblist(world_) == list(range(1, 11))
    trending(world_, 1, 2)
    await engine.run(flow_id, released=store.release(flow_id, again["run"]))
    assert collection(world_) == playlist(world_) == mdblist(world_) == [1, 2]


async def test_a_run_that_fails_decides_nothing(world_, monkeypatch):
    """The held removals of the run before are still open, and the user can still agree to them."""
    trending(world_, *range(1, 11))
    flow_id = live("collection")
    await engine.run(flow_id)
    trending(world_, 1, 2, 3)
    held = await engine.run(flow_id)

    async def broken(*args, **kwargs):
        raise RuntimeError("Broken")

    with monkeypatch.context() as patch:
        patch.setattr(engine, "_execute", broken)
        with pytest.raises(RuntimeError):
            await engine.run(flow_id)
    assert store.held_runs() == [held["run"]] and store.release(flow_id, held["run"]) == {
        f"collection:{collections.for_node(flow_id, 'collection')['id']}": 3}
    assert db.get().scalar("SELECT status FROM flow_runs ORDER BY id DESC LIMIT 1") == "error"
