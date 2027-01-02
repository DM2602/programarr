"""Services that answer, but wrongly: with nothing, with much less than before, with a list that ends early, or with
something else. Nothing that Programarr keeps or writes may lose more than it would after a correct answer, and with the
next correct answer everything is as before.

Radarr's and Sonarr's exclusions and the mirrors that lose most of their titles have their own files.
"""
import hashlib
import shutil
from collections.abc import Callable
from contextlib import nullcontext
from pathlib import Path

import pytest

from app import config, db, settings
from app.collections import franchises, home
from app.collections import store as collections
from app.flows import engine, store
from app.lists import runs, scrape, tmdb
from app.lists.base import Fetched, SourceError
from app.media import mdblist
from app.overlays import engine as overlays
from app.plex import Plex, PlexError
from app.posters import binding, catalog, library, tasks
from tests.test_collections import month, plex_world, states, trending  # noqa: F401 - fixture
from tests.test_franchises import franchise, series  # noqa: F401 - fixture
from tests.test_home import live_collection
from tests.test_overlays import titles  # noqa: F401 - fixture
from tests.test_playlist_output import output

Change = Callable  # what becomes of a service's answer


def rows_of(table: str, order: str = "1") -> list[dict]:
    return db.get().query(f"SELECT * FROM {table} ORDER BY {order}")


# -- Plex ---------------------------------------------------------------------------------------------

SECTIONS = r"GET plex\.test/library/sections"
MOVIES = r"GET plex\.test/library/sections/1/all"


def container(change: Change) -> Change:
    """Another list in Plex' answer, with the sizes that belong to it."""
    def answer(data: dict) -> dict:
        box = data["MediaContainer"]
        name = next(key for key in ("Metadata", "Directory", "Hub") if key in box)
        kept = change(box[name])
        total = {"totalSize": len(kept)} if "totalSize" in box else {}
        return {"MediaContainer": {**box, "size": len(kept), **total, name: kept}}
    return answer


def promising(data: dict) -> dict:
    """One title and a total of 50: the next page repeats it, or brings nothing."""
    return {"MediaContainer": {**data["MediaContainer"], "size": 1, "totalSize": 50,
                               "Metadata": data["MediaContainer"]["Metadata"][:1]}}


def other_list(_: dict) -> dict:
    return {"MediaContainer": {"size": 1, "Directory": [{"key": "1", "title": "Filme"}]}}


LISTINGS = {
    "empty": container(lambda rows: []),
    "one title": container(lambda rows: rows[:1]),
    "ends early": promising,
    "another list": other_list,
}


@pytest.mark.parametrize("change", [
    lambda data: {"MediaContainer": {"size": 0}},
    lambda data: {"MediaContainer": {"size": 0, "Directory": []}},
    lambda data: {"MediaContainer": {"size": 2, "Directory": data["MediaContainer"]["Directory"][:1]}},
    lambda data: {"MediaContainer": {"size": 1, "Metadata": [{"ratingKey": "1", "title": "Dune"}]}},
], ids=["nothing", "no library", "ends early", "another list"])
async def test_libraries_stay_selected(world, change):
    await world.enable_libraries()
    world.router.wrong[SECTIONS] = change
    with pytest.raises(PlexError):
        await library.refresh_libraries()
    assert [lib["title"] for lib in library.libraries(enabled_only=True)] == ["Serien", "Filme"]
    world.router.wrong.clear()
    del world.plex.sections["2"]  # a library that is really gone is off, the other one stays
    await library.refresh_libraries()
    assert [lib["title"] for lib in library.libraries(enabled_only=True)] == ["Filme"]


async def test_a_plex_without_libraries_at_the_start(world):
    world.plex.sections.clear()
    assert await library.refresh_libraries() == []


CUT = {  # of a list that comes in one answer, and that had at least two entries
    "nothing": lambda data: {"MediaContainer": {}},
    "only its size": lambda data: {"MediaContainer": {"size": 2}},
    "ends early": lambda data: {"MediaContainer": {
        name: value[:1] if isinstance(value, list) else value for name, value in data["MediaContainer"].items()}},
    "another list": lambda data: {"MediaContainer": {"size": 2, "Hub": [{}, {}]}},
    "no entries": lambda data: {"MediaContainer": {"size": 2, "Metadata": ["1", "2"], "Directory": ["1", "2"]}},
}


@pytest.mark.parametrize("wrong", CUT)
async def test_a_list_that_plex_sends_in_part_is_an_error(plex_world, wrong):  # noqa: F811
    world = plex_world
    keys = [(await live_collection(title))["plex_key"] for title in ("Trending", "Popular")]
    world.plex.set_tags(next(iter(world.plex.items)), director=["Ada Quill", "Ben Frost"])
    plex = Plex.from_settings()
    for ask, request in ((lambda: plex.collections("1"), "library/sections/1/collections"),
                         (lambda: plex.collection_items(keys[0]), f"library/collections/{keys[0]}/children"),
                         (lambda: plex.filter_values("1", "director"), "library/sections/1/director")):
        assert len(await ask()) == 2, request
        world.router.wrong[rf"GET plex\.test/{request}"] = CUT[wrong]
        with pytest.raises(PlexError, match="Unexpected response from Plex"):
            await ask()
        world.router.wrong[rf"GET plex\.test/{request}"] = lambda data: {"MediaContainer": {"size": 0}}
        assert await ask() == []  # as Plex sends a list without entries


@pytest.mark.parametrize("change", [*CUT.values(), lambda data: {"MediaContainer": {"size": 0}}],
                         ids=[*CUT, "empty"])
async def test_a_collection_stays_when_plex_does_not_say_what_is_in_it(plex_world, change):  # noqa: F811
    """Its titles left the list for others that are not in Plex, so with the right answer it goes."""
    world = plex_world
    flow_id = store.create("Trending", trending())
    store.update(flow_id, dry_run=False)
    await engine.run(flow_id)
    key = collections.for_node(flow_id, "col")["plex_key"]
    world.tmdb.charts["/trending/movie/week"] = ["movie:1002", "movie:1003"]
    world.router.wrong[rf"GET plex\.test/library/collections/{key}/children"] = change
    await engine.run(flow_id)
    assert world.plex.collection_titles(key) == ["Guarding Stars", "The Grinch"]
    assert collections.for_node(flow_id, "col")["plex_key"] == key
    world.router.wrong.clear()
    await engine.run(flow_id)
    assert not world.plex.collections and collections.for_node(flow_id, "col")["plex_key"] is None


@pytest.mark.parametrize("change", [*CUT.values(), lambda data: {"MediaContainer": {"size": 0}}], ids=[*CUT, "empty"])
async def test_a_collection_is_not_made_twice(plex_world, change):  # noqa: F811
    """Only a 404 says that Plex no longer has it."""
    world = plex_world
    flow_id = store.create("Trending", trending())
    store.update(flow_id, dry_run=False)
    await engine.run(flow_id)
    key = collections.for_node(flow_id, "col")["plex_key"]
    world.router.wrong[rf"GET plex\.test/library/metadata/{key}"] = change
    await engine.run(flow_id)
    assert list(world.plex.collections) == [key] and collections.for_node(flow_id, "col")["plex_key"] == key
    world.router.wrong.clear()
    assert (await engine.run(flow_id))["outcome"] == "ok" and list(world.plex.collections) == [key]
    await Plex.from_settings().delete_collection(key)
    await engine.run(flow_id)
    assert len(world.plex.collections) == 1 and collections.for_node(flow_id, "col")["plex_key"] != key


@pytest.mark.parametrize("wrong", LISTINGS)
async def test_mirrors_keep_titles_that_plex_did_not_list(plex_world, wrong):  # noqa: F811
    """A mirrored collection and playlist while Plex lists too little of their library."""
    world = plex_world
    collection_flow, playlist_flow = store.create("Trending", trending()), store.create("Movies", output())
    for flow_id in (collection_flow, playlist_flow):
        store.update(flow_id, dry_run=False)
        await engine.run(flow_id)
    collection = collections.for_node(collection_flow, "col")
    playlist, = world.plex.playlists.rows
    members = world.plex.playlists.keys(playlist)
    assert world.plex.collection_titles(collection["plex_key"]) == ["Guarding Stars", "The Grinch"] and len(members) == 2
    known = rows_of("slots", "id")
    world.plex.collection_calls.clear()

    world.router.wrong[MOVIES] = LISTINGS[wrong]
    await library.sync()  # the shows are read, so it goes on
    for flow_id in (collection_flow, playlist_flow):
        await engine.run(flow_id)
    assert world.plex.collection_calls == []
    assert world.plex.collection_titles(collection["plex_key"]) == ["Guarding Stars", "The Grinch"]
    assert world.plex.playlists.keys(playlist) == members

    world.router.wrong.clear()
    await tasks.sync_and_process()
    await engine.run(collection_flow)
    assert states(collection["id"]) == {"Guarding Stars": "in_plex", "Steps": "queued", "The Grinch": "in_plex"}
    assert collections.get(collection["id"])["plex_key"] == collection["plex_key"]
    assert not db.get().scalar("SELECT COUNT(*) FROM items WHERE gone=1") and rows_of("slots", "id") == known
    assert not [call for call in world.plex.collection_calls if not call.startswith("title")]


@pytest.mark.parametrize("listed", [0, 1])
async def test_a_title_leaves_its_mirror_once_plex_lists_it_again(plex_world, listed):  # noqa: F811
    """It left the list while Plex did not list its library: then it looks like one that only was not listed."""
    world = plex_world
    flow_id = store.create("Trending", trending())
    store.update(flow_id, dry_run=False)
    await engine.run(flow_id)
    key = collections.for_node(flow_id, "col")["plex_key"]
    world.tmdb.charts["/trending/movie/week"] = ["movie:1001", "movie:1002"]  # without The Grinch
    world.router.wrong[MOVIES] = container(lambda rows: rows[:listed])
    await library.sync()
    await engine.run(flow_id)
    assert world.plex.collection_titles(key) == ["Guarding Stars", "The Grinch"]
    world.router.wrong.clear()
    await library.sync()
    await engine.run(flow_id)
    assert world.plex.collection_titles(key) == ["Guarding Stars"]


async def test_a_mirror_still_takes_out_what_left_the_list(plex_world):  # noqa: F811
    """Of two titles Plex lists one; the one it lists left the list and goes, the other one stays."""
    world = plex_world
    flow_id = store.create("Trending", trending())
    store.update(flow_id, dry_run=False)
    await engine.run(flow_id)
    key = collections.for_node(flow_id, "col")["plex_key"]
    world.tmdb.charts["/trending/movie/week"] = ["movie:360920", "movie:1002"]  # without Guarding Stars
    world.router.wrong[MOVIES] = container(lambda rows: rows[:1])
    await library.sync()
    await engine.run(flow_id)
    assert world.plex.collection_titles(key) == ["The Grinch"]


async def test_a_playlist_goes_on_around_titles_that_plex_did_not_list(plex_world):  # noqa: F811
    """One title stays although Plex did not list it, one moves, one is new and one left the list."""
    world = plex_world
    guarding, grinch, _ = world.plex.items
    steps, heartland = world.plex.add_movie("Steps", 2026, "1002"), world.plex.add_movie("Heartland", 2026, "1003")
    await library.sync()
    world.tmdb.charts["/trending/movie/week"] = ["movie:1001", "movie:360920", "movie:1002"]
    flow_id = store.create("Movies", output())
    store.update(flow_id, dry_run=False)
    await engine.run(flow_id)
    playlist, = world.plex.playlists.rows
    assert world.plex.playlists.keys(playlist) == [guarding, grinch, steps]
    world.router.wrong[MOVIES] = container(lambda rows: [row for row in rows if row["ratingKey"] != guarding])
    await library.sync()
    world.tmdb.charts["/trending/movie/week"] = ["movie:1003", "movie:1002", "movie:1001"]
    result = await engine.run(flow_id)
    assert result["outcome"] == "ok", result
    assert sorted(world.plex.playlists.keys(playlist)) == sorted([heartland, steps, guarding])
    world.router.wrong.clear()
    await library.sync()
    await engine.run(flow_id)
    assert world.plex.playlists.keys(playlist) == [heartland, steps, guarding]


async def test_shows_in_a_playlist_stay_with_their_episodes(plex_world):  # noqa: F811
    world = plex_world
    world.tmdb.charts["/trending/movie/week"] = ["movie:1001"]
    graph = output(library_keys=["1", "2"], show_mode="all")
    graph["nodes"].append({"id": "shows", "type": "tmdb", "config": {"chart": "popular-show"}})
    graph["edges"].append({"source": "shows", "port": "out", "target": "out"})
    world.tmdb.charts["/tv/popular"] = ["tv:96677"]
    flow_id = store.create("Mixed", graph)
    store.update(flow_id, dry_run=False)
    await engine.run(flow_id)
    playlist, = world.plex.playlists.rows
    before = world.plex.playlists.keys(playlist)
    assert len(before) == 3  # a movie and two episodes
    world.router.wrong[r"GET plex\.test/library/sections/2/all"] = LISTINGS["empty"]
    await library.sync()
    await engine.run(flow_id)
    assert world.plex.playlists.keys(playlist) == before


@pytest.mark.parametrize("shown", [0, 1])
@pytest.mark.parametrize("action", ["rotate", "reorder"])
async def test_the_home_order_survives_a_short_answer(plex_world, action, shown):  # noqa: F811
    world = plex_world
    trend, popular = await live_collection("Trending"), await live_collection("Popular")
    order = [f"collection:{popular['id']}", "hub:movie.recentlyadded", f"collection:{trend['id']}", "hub:movie.genre"]
    pinned = {f"collection:{popular['id']}", "hub:movie.genre"}
    home.save("1", order, pinned)
    world.router.wrong[r"GET plex\.test/hubs/sections/1/manage"] = container(lambda rows: rows[:shown])
    await (home.rotate("1") if action == "rotate" else home.reorder("1", ["hub:movie.recentlyreleased"]))
    saved = [(row["entry"], bool(row["pinned"])) for row in home.stored("1") if row["entry"] in order]
    assert saved == [(entry, entry in pinned) for entry in order]


async def test_a_row_that_plex_lists_again_is_back_in_its_place(plex_world):  # noqa: F811
    world = plex_world
    await live_collection("Trending")
    await home.reorder("1", ["hub:movie.genre", "hub:movie.recentlyreleased"])  # these two change places
    before = world.plex.hubs("1")
    world.router.wrong[r"GET plex\.test/hubs/sections/1/manage"] = container(lambda rows: rows[2:])
    await home.reorder("1", [])
    world.router.wrong.clear()
    await home.apply("1")
    assert world.plex.hubs("1") == before


@pytest.mark.parametrize("change, error", [(container(lambda rows: []), nullcontext()),
                                           (other_list, pytest.raises(PlexError))], ids=["empty", "another list"])
async def test_franchises_keep_their_posters(series, change, error):  # noqa: F811
    world = series
    await franchises.sync()
    await franchises.apply(franchise("Mission: Impossible Filmreihe")["id"])
    before, poster = franchise("Mission: Impossible Filmreihe"), world.plex.collections[world.mission]["poster"]
    world.plex.collection_calls.clear()
    world.router.wrong[r"GET plex\.test/library/sections/1/collections"] = change
    with error:  # a sync with Plex reports it and goes on
        await franchises.sync()
    assert franchises.poster_path(before["id"]).exists()
    world.router.wrong.clear()
    await franchises.sync()
    after = franchise("Mission: Impossible Filmreihe")
    assert {**after, "seen_at": 0} == {**before, "seen_at": 0} and franchises.state(after) == "applied"
    assert world.plex.collections[world.mission]["poster"] == poster and world.plex.collection_calls == []


# -- poster files ---------------------------------------------------------------------------------------

def files(root: Path) -> dict[str, str]:
    return {str(path.relative_to(root)): hashlib.sha1(path.read_bytes()).hexdigest()
            for path in sorted(root.rglob("*")) if path.is_file()}


def posters() -> list[list[dict]]:
    slots = db.get().query("SELECT id, file, file_sha1, source, set_key, image_id, mode, written_sha1, waiting "
                           "FROM slots ORDER BY id")
    links = db.get().query("SELECT item_key, source, set_key, state FROM bindings ORDER BY item_key")
    return [slots, links, rows_of("overlay_state", "slot_id")]


@pytest.fixture
async def decorated(titles):  # noqa: F811
    """Posters of all kinds: uploaded, from a linked set, from Plex, and with overlays."""
    world = titles
    world.mediux.add_show_set("95396", "Severance", 2022, "willtong93", [1, 2])
    ranked, _ = await catalog.gather_ranked(db.get().one("SELECT * FROM items WHERE key=?", (world.show,)))
    await binding.bind(world.show, ranked[0].set)
    await overlays.go_live("1")
    settings.set("plex_poster_files", "all")
    await everything()
    return world


async def everything() -> None:
    """What the scheduler does over a day."""
    await tasks.sync_and_process(full_scan=True)
    await tasks.check_folders()
    await tasks.check_sets()
    await tasks.maintenance()


@pytest.mark.parametrize("mount", ["missing", "empty"])
async def test_posters_while_the_media_folder_is_not_mounted(decorated, mount):
    world = decorated
    before, media = posters(), files(world.media)
    kept = [files(config.DATA_DIR / name) for name in ("originals", "backup")]
    assert len(before[0]) == 6 and all(slot["file"] for slot in before[0]) and len(before[2]) == 3
    away = world.root / "away"
    world.media.rename(away)
    if mount == "empty":  # as Docker leaves it when the share behind the folder is missing
        for name in ("movies", "tv"):
            (world.media / name).mkdir(parents=True)
    await everything()
    assert [files(config.DATA_DIR / name) for name in ("originals", "backup")] == kept
    assert not world.media.exists() or not files(world.media)  # nothing written beside the share
    shutil.rmtree(world.media, ignore_errors=True)
    away.rename(world.media)
    await everything()
    assert posters() == before and files(world.media) == media


@pytest.mark.parametrize("wrong", LISTINGS)
@pytest.mark.parametrize("section", ["1", "2"])
async def test_posters_while_plex_lists_too_little(decorated, section, wrong):
    """Movies, shows and seasons that Plex does not list: posters, links and overlays stay and go on afterwards."""
    world = decorated
    before, media = posters(), files(world.media)
    kept = [files(config.DATA_DIR / name) for name in ("originals", "backup")]
    world.router.wrong[rf"GET plex\.test/library/sections/{section}/all"] = LISTINGS[wrong]
    await everything()
    assert files(world.media) == media and [files(config.DATA_DIR / name) for name in ("originals", "backup")] == kept
    world.router.wrong.clear()
    await everything()
    assert posters() == before and files(world.media) == media
    assert not db.get().scalar("SELECT COUNT(*) FROM items WHERE gone=1")
    assert not db.get().scalar("SELECT COUNT(*) FROM seasons WHERE gone=1")


@pytest.mark.parametrize("change", ["gone", "no posters", "one poster"])
async def test_posters_stay_when_their_set_answers_wrongly(decorated, change):
    world = decorated
    before, media = posters(), files(world.media)
    sets = world.mediux.shows["95396"]["show_sets"]
    real = sets.pop()
    if change != "gone":
        left = real["season_posters"][:1] if change == "one poster" else []
        sets.append({**real, "show_poster": [], "season_posters": left})
    await everything()
    assert files(world.media) == media
    sets[:] = [real]
    await everything()
    assert posters() == before and files(world.media) == media


# -- ratings ----------------------------------------------------------------------------------------------

def fewer_ratings(left: int) -> Change:
    return lambda data: [{**row, "ratings": row["ratings"][:left], "score": None} for row in data]


@pytest.mark.parametrize("change", [
    lambda data: [], lambda data: {}, lambda data: data[:1], fewer_ratings(0), fewer_ratings(1),
], ids=["empty", "another answer", "one title", "without ratings", "one rating"])
async def test_ratings_stay(titles, change):  # noqa: F811
    world = titles
    await overlays.go_live("1")
    before, media = rows_of("media_cache", "id"), files(world.media)
    db.get().execute("UPDATE media_cache SET ratings_at=1")
    world.router.wrong[r"(POST|GET) mdblist\.test/tmdb/.*"] = change
    await overlays.refresh_live()
    after = rows_of("media_cache", "id")
    assert [{**row, "ratings_at": 0} for row in after] == [{**row, "ratings_at": 0} for row in before]
    assert files(world.media) == media  # no overlay drawn again without its rating


@pytest.mark.parametrize("batch", [True, False], ids=["batch", "one by one"])
async def test_a_title_the_answer_lacks_is_due_the_next_day(titles, monkeypatch, batch):  # noqa: F811
    world, now = titles, db.now()
    dune, arrival, unknown = [db.get().execute(
        "INSERT INTO media_cache (kind, tmdb_id, title) VALUES ('movie', ?, 'x')", (number,)).lastrowid
        for number in (438631, 329865, 77)]

    async def asked(hours: int) -> list[int]:
        """The titles that are due by then, one request for each."""
        monkeypatch.setattr(db, "now", lambda: now + hours * 3600)
        return [key for key in (dune, arrival, unknown) if await mdblist.refresh_ratings([key])]

    world.mdblist.batch = batch
    world.router.wrong = {r"POST mdblist\.test/tmdb/movie": lambda data: data[:1]} if batch else {
        r"GET mdblist\.test/tmdb/movie/329865": lambda data: {"status": "busy"}}
    assert await mdblist.refresh_ratings([dune, arrival, unknown]) == 3
    world.router.wrong.clear()
    assert await asked(0) == await asked(23) == []
    # Asked for one title, MDBList says when it does not know it. A batch only lacks it.
    assert await asked(25) == ([arrival, unknown] if batch else [arrival])
    assert await asked(26) == []
    assert await asked(7 * 24 + 1) == [dune, unknown]


async def test_a_new_rating_replaces_the_one_before(titles):  # noqa: F811
    world = titles
    await overlays.go_live("1")
    world.mdblist.ratings["movie:438631"]["imdb"] = (8.1, 950000)
    world.mdblist.ratings["movie:438631"]["trakt"] = 82
    db.get().execute("UPDATE media_cache SET ratings_at=1")
    ids = [row["id"] for row in rows_of("media_cache")]
    assert await mdblist.refresh_ratings(ids) == 3
    row = db.get().one("SELECT imdb_rating, imdb_votes, scores FROM media_cache WHERE tmdb_id=438631")
    assert (row["imdb_rating"], row["imdb_votes"]) == (8.1, 950000)
    scores = db.loads(row["scores"], {})
    assert (scores["imdb"], scores["trakt"], scores["tomatoes"]) == (81, 82, 83)


# -- Radarr and Sonarr --------------------------------------------------------------------------------------

async def test_the_queue_waits_through_a_radarr_that_was_set_up_again(plex_world):  # noqa: F811
    world = plex_world
    flow_id = store.create("Trending", trending())
    store.update(flow_id, dry_run=False)
    await engine.run(flow_id)
    collection = collections.for_node(flow_id, "col")
    assert states(collection["id"])["Steps"] == "queued"
    world.router.wrong[r"GET radarr\.test/api/v3/movie"] = lambda data: []
    engine.arr_library.reset()
    await engine.run(flow_id)
    assert states(collection["id"]) == {"Guarding Stars": "in_plex", "Steps": "missing", "The Grinch": "in_plex"}
    world.plex.add_movie("Steps", 2026, "1002")  # it came all the same
    await tasks.sync_and_process()
    assert world.plex.collection_titles(collection["plex_key"]) == ["Guarding Stars", "Steps", "The Grinch"]


# -- lists ------------------------------------------------------------------------------------------------

@pytest.fixture
def lists(world):
    world.fill_lists()
    scrape.reset()
    return world


async def fetch(source: str, params: dict) -> Fetched:
    return await runs.adapter(source).fetch(runs.prepare(source, params))


NETFLIX = {"platform": "netflix", "region": "switzerland", "sections": ["movies", "shows"], "limit": 10}
SOURCES = {  # source and parameters, the request behind it
    "FlixPatrol": ("flixpatrol", NETFLIX, r"GET flixpatrol\.test/top10/netflix/switzerland/"),
    "MDBList": ("mdblist", {"list": "moviefan/netflix-ch"}, r"GET mdblist\.test/lists/moviefan/netflix-ch/items"),
    "Trakt": ("trakt", {"chart": "trending", "type": "movies"}, r"GET trakt\.test/movies/trending"),
    "Trakt list": ("trakt", {"chart": "list", "list": "moviefan/christmas", "type": "both"}, r"GET trakt\.test/users/.*"),
    "TMDB": ("tmdb", {"chart": "trending-movie-week"}, r"GET tmdb\.test/3/trending/movie/week"),
    "TMDB list": ("tmdb", {"chart": "list", "list": "8001"}, r"GET tmdb\.test/3/list/8001"),
    "TMDB Discover": ("tmdb_discover", {"type": "movies"}, r"GET tmdb\.test/3/discover/movie"),
    "IMDb": ("imdb", {"chart": "top-movies"}, r"POST imdb\.test/.*"),
    "IMDb list": ("imdb", {"chart": "list", "list": "ls000000001"}, r"POST imdb\.test/.*"),
    "IMDb keywords": ("imdb", {"chart": "keywords", "keywords": ["christmas"]}, r"POST imdb\.test/.*"),
    "Letterboxd": ("letterboxd", {"chart": "popular"}, r"GET letterboxd\.test/.*"),
    "Plex Watchlist": ("plex_watchlist", {}, r"GET discover\.provider\.plex\.tv/library/sections/watchlist/all"),
    "Tautulli": ("tautulli", {}, r"GET tautulli\.test/api/v2"),
    "Tracearr": ("tracearr", {}, r"GET tracearr\.test/api/v2/public/top-media"),
    "Awards": ("awards", {"event": "oscars"}, r"GET awards\.test/events/.*"),
}


@pytest.mark.parametrize("name", SOURCES)
async def test_another_answer_is_no_list(lists, name):
    """A page or an object that is no list at all is an error: a flow never takes it for a list without titles."""
    source, params, request = SOURCES[name]
    for answer in ({}, {"error": "busy"}, {"status": "ok"}, "<html><body><h1>Welcome</h1></body></html>"):
        scrape.reset()
        lists.router.wrong[request] = lambda data, answer=answer: answer
        with pytest.raises(SourceError):
            await fetch(source, params)


def without_title(rows: list) -> list:
    """The first entry as a source sends it when it is broken."""
    return [None, *rows[1:]]


def with_first(data: dict, name: str, **values: object) -> dict:
    """TMDB's answer with other values in its first entry."""
    return {**data, name: [{**data[name][0], **values}, *data[name][1:]]}


def pages(value: object, change: Change) -> object:
    """IMDb's answer with another list on its page, wherever the query puts it."""
    if isinstance(value, dict):
        page = {name: pages(entry, change) for name, entry in value.items()}
        return change(page) if isinstance(value.get("edges"), list) else page
    return [pages(entry, change) for entry in value] if isinstance(value, list) else value


def more_without_an_end(page: dict) -> dict:
    return {**page, "pageInfo": {"hasNextPage": True, "endCursor": None}}


def titles_gone_from_imdb(page: dict) -> dict:
    return {**page, "edges": [{name: None for name in page["edges"][0]}, *page["edges"][1:]]}


SHORT = {  # source, what is wrong, the titles that are left
    "FlixPatrol, a row without its title": (
        "FlixPatrol", lambda html: html.replace('href="/title/guarding-stars/"', 'href="#"'), 19),
    "MDBList, a broken entry": ("MDBList", without_title, 2),
    "Trakt, a broken entry": ("Trakt", without_title, 2),
    "Trakt, an entry without a title": ("Trakt", lambda rows: [{"watchers": 50}, *rows[1:]], 2),
    "Trakt list, something else": ("Trakt list", lambda rows: [{"foo": "bar"}, *rows[1:]], 1),
    "Trakt list, a title of no kind": ("Trakt list", lambda rows: [{"title": "Dune"}, *rows[1:]], 1),
    "Trakt list, IDs of another form": ("Trakt list", lambda rows: [{"movie": {"ids": ["tmdb"]}}, *rows[1:]], 1),
    "TMDB, a broken entry": ("TMDB", lambda data: {**data, "results": without_title(data["results"])}, 2),
    "TMDB, an ID that is no number": ("TMDB", lambda data: with_first(data, "results", id="abc"), 2),
    "TMDB, an ID that is no ID": ("TMDB", lambda data: with_first(data, "results", id=True), 2),
    "TMDB list, a broken entry": ("TMDB list", lambda data: {**data, "items": without_title(data["items"])}, 1),
    "TMDB list, a title of no kind": ("TMDB list", lambda data: with_first(data, "items", media_type=None), 1),
    "TMDB list, a kind of another form": ("TMDB list", lambda data: with_first(data, "items", media_type=["tv"]), 1),
    "IMDb, a broken entry": ("IMDb", lambda data: pages(data, titles_gone_from_imdb), 3),
    "IMDb list, a broken entry": ("IMDb list", lambda data: pages(data, titles_gone_from_imdb), 2),
    "IMDb list, no next page": ("IMDb list", lambda data: pages(data, more_without_an_end), 3),
    "IMDb keywords, no next page": ("IMDb keywords", lambda data: pages(data, more_without_an_end), 2),
}


@pytest.mark.parametrize("case", SHORT)
async def test_what_a_list_lacks_makes_it_incomplete(lists, case):
    """Then no output removes a title (test_collections.py has the mirror)."""
    name, change, left = SHORT[case]
    source, params, request = SOURCES[name]
    right = await fetch(source, params)
    assert right.complete
    db.get().execute("DELETE FROM cache")
    scrape.reset()
    lists.router.wrong[request] = change
    short = await fetch(source, params)
    assert len(short.entries) == left < len(right.entries) + (case.endswith("no next page")) and not short.complete
    assert any("without a title" in note or "ended early" in note for note in short.notes)


@pytest.mark.parametrize("name, change", [
    ("Trakt list", lambda rows: [{"type": "person", "person": {"name": "Ada Quill"}},
                                 {"type": "season", "season": {"number": 1}, "show": {"title": "Dark"}}, *rows]),
    ("TMDB list", lambda data: {**data, "items": [{"id": 7, "media_type": "person"}, *data["items"]]}),
])
async def test_what_is_no_movie_or_show_is_not_missing(lists, name, change):
    source, params, request = SOURCES[name]
    right = await fetch(source, params)
    db.get().execute("DELETE FROM cache")
    lists.router.wrong[request] = change
    fetched = await fetch(source, params)
    assert fetched.complete and [entry.ids for entry in fetched.entries] == [entry.ids for entry in right.entries]


class Pages:
    """The first page as it is, with the promise of another one; what follows brings nothing."""

    def __init__(self, first: Change, later: Change):
        self.answers = [first, later]

    def __call__(self, data: object) -> object:
        return (self.answers.pop(0) if len(self.answers) > 1 else self.answers[0])(data)


@pytest.mark.parametrize("name, answers", [
    ("TMDB", (lambda data: {**data, "total_pages": 3}, lambda data: {**data, "total_pages": 3, "results": []})),
    ("Letterboxd", (lambda html: html, lambda html: "<html><body><p>No films yet</p></body></html>")),
])
async def test_a_list_that_ends_early_is_incomplete(lists, name, answers):
    source, params, request = SOURCES[name]
    lists.letterboxd.per_page = 2  # of three films
    lists.router.wrong[request] = Pages(*answers)
    fetched = await fetch(source, params)
    assert not fetched.complete and fetched.notes == [f"Only {len(fetched.entries)} titles read: the list ended early"]


@pytest.mark.parametrize("later", ["empty", "another answer"])
async def test_an_mdblist_list_that_ends_early_is_incomplete(lists, later):
    lists.mdblist.page = 1  # one title per page
    lists.mdblist.lists["moviefan/netflix-ch"] = {"items": [
        {"id": 360920, "title": "The Grinch", "mediatype": "movie"},
        {"id": 1001, "title": "Guarding Stars", "mediatype": "movie"}]}
    second = [] if later == "empty" else {"status": "ok"}
    lists.router.wrong[SOURCES["MDBList"][2]] = Pages(lambda rows: rows, lambda rows: second)
    fetched = await fetch("mdblist", {"list": "moviefan/netflix-ch"})
    assert [entry.title for entry in fetched.entries] == ["The Grinch"] and not fetched.complete


async def test_a_chart_that_tmdb_no_longer_has(lists, monkeypatch):
    monkeypatch.setitem(tmdb.CHARTS, "trending-movie-week", ("Trending movies this week", "/trending/movies/week", "movie"))
    with pytest.raises(SourceError, match="TMDB returned 404"):
        await fetch("tmdb", {"chart": "trending-movie-week"})
