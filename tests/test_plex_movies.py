"""Plex movie filter: plays, runtime and date added of one movie library, read from the simulated Plex."""
from datetime import datetime
from itertools import pairwise, permutations

import pytest

from app import db, plex, settings
from app.flows import engine, graph, store
from app.flows.nodes import TYPES, ConfigError, Title, one_movie
from app.plex import MovieState, movie_state
from app.posters import library
from tests.test_flows import trace
from tests.test_web import client  # noqa: F401 - fixture

NOW = int(datetime(2026, 2, 10, 12).timestamp())
DAY = 86400
FILTER = TYPES.types["plex_movie"]
# Unwatched movies under 90 minutes, added in the past 30 days
EXAMPLE = ({"mode": "unwatched"}, {"mode": "runtime", "under": 90}, {"mode": "added", "days": 30})


def runtime(minutes: int, seconds: int = 0) -> int:
    """As Plex gives it, in milliseconds."""
    return (minutes * 60 + seconds) * 1000


@pytest.fixture
async def movies(world, monkeypatch):
    """Two movie libraries and one for shows; the clock stands at noon on 10 February 2026."""
    monkeypatch.setattr(db, "now", lambda: NOW)
    settings.set("automation", False)
    world.plex.add_movie_library("3", "Filme 4K", "movies-4k")
    world.plex.add_show("Lupin", 2021, "96677", "383365", seasons=[1])
    await world.enable_libraries()
    return world


def add(world, title: str, tmdb: int, section: str = "1", folder: str | None = None, **values) -> str:
    """A movie on TMDB and in Plex, added there right now unless told otherwise."""
    world.tmdb.add_title("movie", tmdb, title, "2020-01-01")
    key = world.plex.add_movie(title, 2020, str(tmdb), folder=folder, section=section)
    world.plex.set_movie(key, **{"duration": runtime(80), "addedAt": NOW, **values})
    return key


def chain(*rules: dict, library: str = "1", output: dict | None = None) -> dict:
    """A Plex library through one filter per rule, one after the other, into a collection."""
    nodes = [{"id": "lib", "type": "plex_library", "config": {"library": library}}]
    nodes += [{"id": f"f{n}", "type": "plex_movie", "config": {"rules": [{"id": "match", **rule}]}}
              for n, rule in enumerate(rules, 1)]
    nodes.append(output or {"id": "out", "type": "collection", "config": {"library": library, "name": "Tonight"}})
    return {"nodes": nodes, "edges": [
        {"source": before["id"], "port": "out" if before["id"] == "lib" else "match", "target": after["id"]}
        for before, after in pairwise(nodes)]}


def problems(flow: dict) -> list[tuple[str | None, str]]:
    return [(problem.node, problem.message) for problem in graph.check(flow).problems]


def verdict(rule: dict, movie: MovieState) -> tuple[str, str]:
    ports, detail = FILTER.route(FILTER.at(FILTER.clean(rule), NOW), Title(1, {"kind": "movie"}, movie=movie))
    return ",".join(ports), detail


# -- what Plex lists ---------------------------------------------------------------------------------

def test_never_played_and_unknown_are_not_the_same():
    assert movie_state({"duration": 5399000, "addedAt": NOW}) == MovieState(5399000, NOW, 0, None)
    assert movie_state({"viewCount": 2, "lastViewedAt": NOW}) == MovieState(None, None, 2, NOW)
    assert movie_state({"lastViewedAt": NOW}) == MovieState(None, None, 0, NOW)  # started, not finished
    assert movie_state(dict.fromkeys(("duration", "addedAt", "viewCount", "lastViewedAt"), 0)) == MovieState(
        None, None, 0, None)
    for broken in ("soon", -5, [1], 10**20):  # has a value, but none that can be used
        assert movie_state({"duration": "x", "addedAt": broken, "lastViewedAt": broken}) == MovieState(
            None, None, None, None)
        assert movie_state({"viewCount": 1, "lastViewedAt": broken}).plays == 1
    assert movie_state({"viewCount": "often"}).plays is None


def test_several_copies_count_as_one_movie():
    old = MovieState(runtime(88), NOW - 400 * DAY, 1, NOW - 200 * DAY)
    new = MovieState(runtime(97), NOW - DAY, 3, NOW - 50 * DAY)
    empty = MovieState(None, None, None, None)
    for copies in permutations([old, new, empty]):  # in whatever order Plex lists them
        assert one_movie(list(copies)) == MovieState(runtime(97), NOW - 400 * DAY, 3, NOW - 50 * DAY)
    unwatched = MovieState(runtime(90), NOW, 0, None)
    assert one_movie([unwatched, unwatched]) == unwatched
    assert one_movie([unwatched, old]).plays == 1
    assert one_movie([unwatched, empty]).plays is None  # the other copy may have been watched


# -- conditions --------------------------------------------------------------------------------------

def test_conditions_at_their_limits(world):
    def movie(**values) -> MovieState:
        return MovieState(**{"runtime": runtime(90), "added_at": NOW, "plays": 0, "played_at": None, **values})

    under = {"mode": "runtime", "under": 90}
    assert verdict(under, movie(runtime=runtime(89, 59))) == ("match", "Runtime 89 min 59 s")
    assert verdict(under, movie(runtime=runtime(90))) == ("no_match", "Runtime 90 min")
    least = {"mode": "runtime", "min": "90"}
    assert verdict(least, movie(runtime=runtime(89, 59))) == ("no_match", "Runtime 89 min 59 s")
    assert verdict(least, movie(runtime=runtime(90))) == ("match", "Runtime 90 min")
    assert verdict({"mode": "runtime", "min": 60, "under": 90}, movie(runtime=runtime(59, 59)))[0] == "no_match"
    assert verdict(under, movie(runtime=None)) == verdict(least, movie(runtime=None)) == ("no_match", "Runtime unknown")

    # Days are 24 hours each: exactly 30 days ago is within them, a second earlier is not.
    limit = NOW - 30 * DAY
    added = {"mode": "added", "days": 30}
    assert verdict(added, movie(added_at=limit)) == ("match", "Added 2026-01-11 12:00")
    assert verdict(added, movie(added_at=limit - 1)) == ("no_match", "Added 2026-01-11 11:59")
    assert verdict(added, movie(added_at=NOW + DAY))[0] == "match"  # a date ahead, as Plex sometimes has it
    assert verdict(added, movie(added_at=None)) == ("no_match", "Date added unknown")
    played = {"mode": "played", "days": 30}
    assert verdict(played, movie(plays=1, played_at=limit)) == ("no_match", "Last played 2026-01-11 12:00")
    assert verdict(played, movie(plays=1, played_at=limit - 1)) == ("match", "Last played 2026-01-11 11:59")
    assert verdict(played, movie(plays=0, played_at=limit - 1))[0] == "match"  # started counts as played

    unwatched, watched = {"mode": "unwatched"}, {"mode": "watched"}
    for state, detail, ports in (
        ({}, "Never played", ("match", "no_match")),
        ({"played_at": NOW - DAY}, "Unwatched, last played 2026-02-09 12:00", ("match", "no_match")),
        ({"plays": 1, "played_at": NOW}, "Watched once", ("no_match", "match")),
        ({"plays": 3}, "Watched 3 times", ("no_match", "match")),
        ({"plays": None}, "Plays unknown", ("no_match", "no_match")),
    ):
        assert (verdict(unwatched, movie(**state)), verdict(watched, movie(**state))) == \
            ((ports[0], detail), (ports[1], detail))
    # Never played has no last play; the setting decides. An unknown date never matches.
    assert verdict(played, movie()) == ("no_match", "Never played")
    assert verdict({**played, "never": "match"}, movie()) == ("match", "Never played")
    for state in ({"plays": 2}, {"plays": None}):
        assert verdict({**played, "never": "match"}, movie(**state)) == ("no_match", "Last played unknown")


def test_settings_name_the_account(world):
    def summary(**rule) -> str:
        return FILTER.summary(FILTER.clean(rule))

    assert FILTER.clean({}) == {"each": False, "rules": [  # flat settings are one rule, as in the other filters
        {"id": "match", "label": "", "mode": "unwatched", "min": None, "under": None, "days": 30, "never": "no_match"}]}
    assert summary() == "Unwatched (Plex account)" and summary(mode="watched") == "Watched (Plex account)"
    assert summary(mode="played", days=365) == "Last played over 365 days ago (Plex account)"
    assert summary(mode="played", days=1, never="match") == "Last played over 1 day ago or never (Plex account)"
    assert summary(mode="added", days=30) == "Added in the last 30 days"
    assert summary(mode="added", days=1) == "Added in the last day"
    assert summary(mode="runtime", under=90) == "Runtime under 90 min"
    assert summary(mode="runtime", min=60, under=90) == "Runtime 60 to under 90 min"
    assert summary(mode="runtime", min=120) == "Runtime 120 min or longer"
    split = FILTER.clean({"rules": [{"id": "match", "mode": "watched"}, {"id": "r2", "mode": "runtime", "under": 90}]})
    assert [port.label for port in FILTER.ports_for(split)] == ["Watched", "Runtime under 90 min", "No match"]
    for rule, message in (({"mode": "runtime"}, "Set a minimum or maximum runtime"),
                          ({"mode": "runtime", "min": 90, "under": 90}, "Minimum runtime is not below the maximum"),
                          ({"mode": "added", "days": 0}, "Days"),
                          ({"mode": "played", "days": ""}, "Days: enter a number"),
                          ({"mode": "rewatched"}, "Condition: select one")):
        with pytest.raises(ConfigError, match=message):
            FILTER.clean(rule)


def test_needs_exactly_one_movie_library(world, client):  # noqa: F811
    db.get().executemany("INSERT INTO libraries (key, title, type, enabled) VALUES (?,?,?,1)", [
        ("1", "Filme", "movie"), ("2", "Serien", "show"), ("3", "Filme 4K", "movie")])
    needs = "Needs exactly one Plex movie library as source, connected: "
    assert problems(chain(*EXAMPLE)) == []

    def fed_by(*sources: tuple[str, dict]) -> list[tuple[str | None, str]]:
        """The sources join before a filter of another kind; the Plex movie filter comes after it."""
        nodes = [{"id": f"s{n}", "type": kind, "config": config} for n, (kind, config) in enumerate(sources)]
        edges = [{"source": node["id"], "port": "out", "target": "year"} for node in nodes]
        nodes += [{"id": "year", "type": "year", "config": {"mode": "range", "from": 2000}},
                  {"id": "plays", "type": "plex_movie", "config": {}},
                  {"id": "out", "type": "collection", "config": {"library": "1", "name": "All"}}]
        edges += [{"source": "year", "port": "match", "target": "plays"},
                  {"source": "plays", "port": "match", "target": "out"}]
        return problems({"nodes": nodes, "edges": edges})

    filme, serien, filme_4k = (("plex_library", {"library": key}) for key in ("1", "2", "3"))
    trakt = ("trakt", {"chart": "trending", "type": "movies", "limit": 20})
    assert fed_by(filme) == fed_by(filme, filme) == []
    assert fed_by(filme, filme_4k) == [("plays", f"{needs}Filme, Filme 4K")]
    assert fed_by(serien) == [("plays", f"{needs}Serien (shows)")]
    assert fed_by(trakt) == fed_by(trakt, trakt) == [("plays", f"{needs}Trakt")]
    assert fed_by(filme, trakt) == [("plays", f"{needs}Filme, Trakt")]
    # Problems elsewhere are reported once, where they are.
    assert fed_by(("plex_library", {})) == [("s0", "Library: select one")]
    assert fed_by() == [("year", "Connect an input"), (None, "Add a source")]
    loop = chain(*EXAMPLE)
    loop["edges"][0] = {"source": "f3", "port": "match", "target": "f1"}
    assert [message for _, message in problems(loop)] == [
        "Connect an output", "These nodes form a loop: Plex movie, Plex movie, Plex movie"]
    # A source that does not reach the filter is no matter.
    beside = chain(*EXAMPLE)
    beside["nodes"].append({"id": "trakt", "type": trakt[0], "config": trakt[1]})
    beside["edges"].append({"source": "trakt", "port": "out", "target": "out"})
    assert problems(beside) == []

    # The server explains it to the editor and refuses to run such a flow.
    types = {node["type"]: node for node in client.get("/api/flows/nodes").json()["types"]}
    assert "one Plex movie library" in types["plex_movie"]["hint"] and "Plex token" in types["plex_movie"]["hint"]
    assert types["plex_movie"]["rules"] is True and types["year"]["hint"] is None
    wrong = chain({"mode": "unwatched"}, library="2")
    message = f"{needs}Serien (shows)"
    checked = client.post("/api/flows/check", json={"graph": wrong}).json()
    assert checked["problems"] == [{"node": "f1", "message": message}]
    flow = client.post("/api/flows", json={"name": "Shows", "graph": wrong}).json()
    refused = client.post(f"/api/flows/{flow['id']}/run", json={})
    assert refused.status_code == 400 and refused.json()["detail"] == f"Fix the flow first: {message}"
    settings.set("plex_token", "")
    assert ("f1", "Set up Plex under Settings › Plex") in problems(chain({"mode": "unwatched"}))


# -- runs --------------------------------------------------------------------------------------------

async def test_unwatched_short_and_new_movies_in_a_dry_run(movies, monkeypatch):
    month_ago = NOW - 30 * DAY
    add(movies, "Just right", 1, duration=runtime(89, 59), addedAt=month_ago)
    add(movies, "Started", 2, lastViewedAt=NOW - DAY)
    watched = add(movies, "Watched", 3, viewCount=2, lastViewedAt=NOW - DAY)
    add(movies, "Too long", 4, duration=runtime(90))
    add(movies, "No runtime", 5, duration=None)
    add(movies, "Too old", 6, addedAt=month_ago - 1)
    await library.sync()
    flow_id = store.create("Tonight", chain(*EXAMPLE))
    assert store.get(flow_id)["dry_run"]
    movies.router.log.clear()
    movies.plex.pages.clear()
    # Plex takes an hour to answer; the 30 days still count back from the start of the run.
    monkeypatch.setattr(db, "now", lambda: NOW + 3600 * bool(movies.plex.pages))
    result = await engine.run(flow_id)
    assert result["outcome"] == "ok" and result["message"] == "Dry run: collections: 2 to add", result
    assert trace(result["run"], "f1") == {
        "Just right": ("match", "Never played"), "Started": ("match", "Unwatched, last played 2026-02-09 12:00"),
        "Watched": ("no_match", "Watched 2 times"), "Too long": ("match", "Never played"),
        "No runtime": ("match", "Never played"), "Too old": ("match", "Never played")}
    assert trace(result["run"], "f2") == {
        "Just right": ("match", "Runtime 89 min 59 s"), "Started": ("match", "Runtime 80 min"),
        "Too long": ("no_match", "Runtime 90 min"), "No runtime": ("no_match", "Runtime unknown"),
        "Too old": ("match", "Runtime 80 min")}
    assert trace(result["run"], "f3") == {
        "Just right": ("match", "Added 2026-01-11 12:00"), "Started": ("match", "Added 2026-02-10 12:00"),
        "Too old": ("no_match", "Added 2026-01-11 11:59")}
    assert trace(result["run"], "out") == {"Just right": ("added", ""), "Started": ("added", "")}
    path = store.run_titles(result["run"], q="just")["rows"][0]["steps"]
    assert [(step["label"], step["port_label"], step["detail"]) for step in path[1:3]] == [
        ("Plex movie", "Match", "Never played"), ("Plex movie", "Match", "Runtime 89 min 59 s")]
    nodes = store.run_detail(result["run"])["nodes"]
    assert [node["summary"] for node in nodes[1:4]] == [
        "Unwatched (Plex account)", "Runtime under 90 min", "Added in the last 30 days"]
    # Nothing was sent to a service, only read.
    assert movies.router.log and all(entry.startswith("GET ") for entry in movies.router.log)
    assert movies.plex.collections == {} and movies.plex.collection_calls == []

    # The next run asks Plex again. Plays belong to one account, so the shared tables know nothing about them.
    def shared() -> list[list[dict]]:
        return [db.get().query(f"SELECT * FROM {table} ORDER BY 1") for table in ("media_cache", "items")]

    before = shared()
    movies.plex.set_movie(watched, viewCount=None, lastViewedAt=None)
    again = await engine.run(flow_id)
    assert trace(again["run"], "f1")["Watched"] == ("match", "Never played")
    assert shared() == before


async def test_one_listing_in_pages_serves_all_filters_of_a_run(movies, monkeypatch):
    monkeypatch.setattr(plex, "MOVIE_PAGE", 2)
    for number in range(1, 6):
        add(movies, f"Movie {number}", number)
    await library.sync()
    flow = chain(*EXAMPLE)
    flow["nodes"].append({"id": "beside", "type": "plex_movie", "config": {"mode": "played", "never": "match"}})
    flow["edges"] += [{"source": "lib", "port": "out", "target": "beside"},
                      {"source": "beside", "port": "match", "target": "out"}]
    movies.plex.pages.clear()
    movies.router.log.clear()
    result = await engine.run(store.create("Tonight", flow))
    assert result["message"] == "Dry run: collections: 5 to add"
    assert movies.plex.pages == [("1", 0, 2), ("1", 2, 2), ("1", 4, 2)]
    asked = [entry for entry in movies.router.log if "plex.test" in entry]
    assert asked == ["GET plex.test/library/sections/1/all"] * 3  # none per movie


async def test_plex_is_only_read_when_titles_reach_the_filter(movies):
    add(movies, "Movie", 1)
    await library.sync()
    movies.plex.pages.clear()
    other = chain()
    other["nodes"].insert(1, {"id": "genre", "type": "genre", "config": {"mode": "any", "genres": ["drama"]}})
    other["edges"] = [{"source": "lib", "port": "out", "target": "genre"},
                      {"source": "genre", "port": "match", "target": "out"}]
    result = await engine.run(store.create("By genre", other))
    assert result["outcome"] == "ok" and trace(result["run"], "out") == {"Movie": ("added", "")}
    assert movies.plex.pages == []  # flows without the filter read what they did before
    unreached = chain(*EXAMPLE)
    unreached["nodes"].insert(1, {"id": "genre", "type": "genre", "config": {"mode": "any", "genres": ["horror"]}})
    unreached["edges"][0]["target"] = "genre"
    unreached["edges"].append({"source": "genre", "port": "match", "target": "f1"})
    result = await engine.run(store.create("Horror", unreached))
    assert result["outcome"] == "ok" and trace(result["run"], "genre") == {"Movie": ("no_match", "Drama")}
    assert movies.plex.pages == []


async def test_a_copy_in_another_library_does_not_count(movies):
    add(movies, "Twice", 1, duration=runtime(88))
    add(movies, "Twice", 1, section="3", duration=runtime(95), viewCount=1, lastViewedAt=NOW - DAY)
    await library.sync()
    movies.plex.pages.clear()
    for key, plays, length in (("1", ("match", "Never played"), "Runtime 88 min"),
                               ("3", ("no_match", "Watched once"), "Runtime 95 min")):
        flow = chain({"mode": "unwatched"}, library=key)
        flow["nodes"].append({"id": "length", "type": "plex_movie", "config": {"mode": "runtime", "min": 1}})
        flow["edges"] += [{"source": "lib", "port": "out", "target": "length"},
                          {"source": "length", "port": "match", "target": "out"}]
        result = await engine.run(store.create(f"Library {key}", flow))
        assert result["outcome"] == "ok", result
        assert trace(result["run"], "f1") == {"Twice": plays}
        assert trace(result["run"], "length") == {"Twice": ("match", length)}
    assert [section for section, _, _ in movies.plex.pages] == ["1", "3"]


@pytest.mark.parametrize("watched_first", [True, False])
async def test_copies_in_one_library_are_one_movie(movies, watched_first):
    """The same policy whichever copy Plex lists first, see docs/lists-and-flows.md."""
    copies = [{"duration": runtime(88), "addedAt": NOW - 90 * DAY, "viewCount": 1, "lastViewedAt": NOW - 40 * DAY},
              {"duration": runtime(95), "addedAt": NOW - DAY}]
    for values in copies if watched_first else reversed(copies):
        add(movies, "Twice", 1, folder=f"Twice {values['duration']}", **values)
    await library.sync()
    rules = (*EXAMPLE, {"mode": "played", "days": 30})
    flow = chain()
    flow["nodes"] += [{"id": rule["mode"], "type": "plex_movie", "config": rule} for rule in rules]
    flow["edges"] = [{"source": "lib", "port": "out", "target": rule["mode"]} for rule in rules]
    flow["edges"] += [{"source": rule["mode"], "port": "match", "target": "out"} for rule in rules]
    result = await engine.run(store.create("Copies", flow))
    assert {rule["mode"]: trace(result["run"], rule["mode"])["Twice"] for rule in rules} == {
        "unwatched": ("no_match", "Watched once"), "runtime": ("no_match", "Runtime 95 min"),
        "added": ("no_match", "Added 2025-11-12 12:00"), "played": ("match", "Last played 2026-01-01 12:00")}


async def test_an_interrupted_page_takes_nothing_out_of_a_collection(movies, monkeypatch):
    monkeypatch.setattr(plex, "MOVIE_PAGE", 2)
    keys = {title: add(movies, title, number) for number, title in enumerate(("Anna", "Bert", "Cora", "Dora"), 1)}
    await library.sync()
    flow = chain({"mode": "unwatched"})
    flow["nodes"].append({"id": "seen", "type": "collection", "config": {"library": "1", "name": "Seen"}})
    flow["edges"].append({"source": "f1", "port": "no_match", "target": "seen"})
    flow_id = store.create("Tonight", flow)
    store.update(flow_id, dry_run=False)
    await engine.run(flow_id)

    def members(title: str) -> set[str]:
        return set(movies.plex.collection_titles(movies.plex.find_collection(title)["ratingKey"]))

    assert members("Tonight") == set(keys)
    movies.plex.set_movie(keys["Anna"], viewCount=1, lastViewedAt=NOW)
    movies.plex.set_movie(keys["Cora"], viewCount=1, lastViewedAt=NOW)
    movies.plex.cut_off["1"] = 2  # the second page fails
    movies.plex.pages.clear()
    result = await engine.run(flow_id)
    assert result["outcome"] == "partial" and movies.plex.pages == [("1", 0, 2), ("1", 2, 2)]
    # Movies on the page before are judged. The others go nowhere: they are neither a match nor a No match.
    assert trace(result["run"], "f1") == {
        "Anna": ("no_match", "Watched once"), "Bert": ("match", "Never played"),
        "Cora": (None, "Not read from Plex"), "Dora": (None, "Not read from Plex")}
    detail = store.run_detail(result["run"])
    node = next(node for node in detail["nodes"] if node["id"] == "f1")
    assert node["count_in"] == 4 and node["entries"] == {"failed": 2}
    assert {port["key"]: port["count"] for port in node["ports"]} == {"match": 1, "no_match": 1}
    assert detail["notes"] == [
        "Filme: 2 movies not read from Plex (Plex returned 502 for /library/sections/1/all)",
        "Tonight: nothing taken out, Plex movie: 2 movies not read from Plex",
        "Seen: nothing taken out, Plex movie: 2 movies not read from Plex"]
    assert members("Tonight") == set(keys) and members("Seen") == {"Anna"}

    movies.plex.cut_off.clear()
    result = await engine.run(flow_id)
    assert result["outcome"] == "ok" and members("Tonight") == {"Bert", "Dora"} and members("Seen") == {"Anna", "Cora"}


async def test_an_interrupted_page_leaves_an_mdblist_list_alone(movies):
    add(movies, "Movie", 1)
    await library.sync()
    movies.mdblist.static[42] = {"id": 42, "name": "Mine", "dynamic": False}
    movies.mdblist.lists["42"] = {"movies": [{"id": n, "mediatype": "movie"} for n in (1, 2)], "shows": []}
    # A second filter behind the first one: the list is protected all the same.
    output = {"id": "out", "type": "mdblist_output", "config": {"target": "42"}}
    flow_id = store.create("List", chain(*EXAMPLE, output=output))
    store.update(flow_id, dry_run=False)
    movies.plex.cut_off["1"] = 0
    result = await engine.run(flow_id)
    assert result["outcome"] == "partial" and not result["mdblist"]["removed"], result
    assert trace(result["run"], "f1") == {"Movie": (None, "Not read from Plex")} and trace(result["run"], "f2") == {}
    assert not any(call.startswith(("POST /lists", "PUT /lists")) for call in movies.mdblist.calls)
    movies.plex.cut_off.clear()
    result = await engine.run(flow_id)
    assert result["outcome"] == "ok" and result["mdblist"] == {"added": 0, "present": 1, "removed": 1, "failed": 0}


async def test_a_movie_missing_in_plex_is_a_failed_read(movies):
    keys = [add(movies, title, number) for number, title in enumerate(("Kept", "Deleted"), 1)]
    await library.sync()
    flow_id = store.create("Tonight", chain({"mode": "unwatched"}))
    del movies.plex.items[keys[1]]  # after the last sync
    result = await engine.run(flow_id)
    assert result["outcome"] == "partial"
    assert trace(result["run"], "f1") == {"Kept": ("match", "Never played"), "Deleted": (None, "Not found in Plex")}
    assert store.run_detail(result["run"])["notes"] == [
        "Filme: 1 movie not found in Plex", "Tonight: nothing taken out, Plex movie: 1 movie not found in Plex"]
    await library.sync()
    assert (await engine.run(flow_id))["outcome"] == "ok"
