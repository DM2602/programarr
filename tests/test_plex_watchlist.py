"""Plex Watchlist as a source of lists and flows, read from a simulated discover.provider.plex.tv."""
import logging

import httpx
import pytest
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse

from app import cache, db, settings
from app.flows import engine, graph, store
from app.lists import exclusions, plex_watchlist, runs
from app.media import store as media_store
from app.posters import library
from tests.test_flows import top10, trace
from tests.test_web import client, wait_job  # noqa: F401 - fixture and helper

LIST = "/library/sections/watchlist/all"
DENIED = "Plex denies access to the Watchlist: enter a valid token of the server's owner under Settings › Plex"
LEFT_OUT = "Left out: 1 entry other than movies and shows"


@pytest.fixture
def lists(world):
    """The Watchlist has three movies, two shows and a season (World._fill_watchlist)."""
    world.fill_lists()
    return world


@pytest.fixture
def numbered(world, monkeypatch):
    """Five movies on the Watchlist, two per page."""
    monkeypatch.setitem(plex_watchlist.QUERY, "X-Plex-Container-Size", 2)
    for number in range(1, 6):
        world.tmdb.add_title("movie", number, f"Movie {number}", "2020-01-01")
        world.watchlist.add("movie", f"Movie {number}", 2020)
    return world


async def read(**params) -> tuple[dict, dict, list[dict]]:
    """A preview: its result, the stored run with its notes and the entries with the TMDB ID they matched."""
    result = await runs.preview("plex_watchlist", runs.prepare("plex_watchlist", params))
    run = db.get().one("SELECT * FROM parser_runs WHERE id=?", (result["run"],))
    rows = db.get().query("SELECT e.*, m.tmdb_id FROM parser_entries e LEFT JOIN media_cache m ON m.id=e.media_id "
                          "WHERE run_id=? ORDER BY position", (result["run"],))
    return result, {**run, "notes": db.loads(run["notes"], [])}, rows


def titles(rows: list[dict]) -> list[str]:
    return [row["raw_title"] for row in rows]


def key_of(world, title: str) -> str:
    return next(row["ratingKey"] for row in world.watchlist.titles if row["title"] == title)


def pages(world) -> list[tuple[int, int]]:
    """Position and size of the pages asked for."""
    return [(int(query["X-Plex-Container-Start"]), int(query["X-Plex-Container-Size"]))
            for query in world.watchlist.requests if query["path"] == LIST]


def answer(*rows: dict, **container) -> JSONResponse:
    return JSONResponse({"MediaContainer": {**container, **({"Metadata": list(rows)} if rows else {})}})


# -- reading and matching ----------------------------------------------------------------------------

async def test_movies_and_shows_newest_first(lists):
    result, run, rows = await read()
    assert [(row["position"], row["raw_kind"], row["raw_title"], row["raw_year"], row["tmdb_id"]) for row in rows] == [
        (1, "movie", "Guarding Stars", 2026, 1001), (2, "show", "Black Doves", 2024, 2003),
        (3, "movie", "How to Make a Killing", 2026, 1010), (4, "show", "Lupin", 2021, 96677),
        (5, "movie", "The Grinch", 2018, 360920)]
    assert run["label"] == "Plex Watchlist" and result["message"] == "Plex Watchlist: 5 of 5 matched"
    assert [row["raw_url"] for row in rows[:2]] == [
        "https://watch.plex.tv/movie/guarding-stars", "https://watch.plex.tv/show/black-doves"]
    # The season is mentioned, but it is no title that could not be read.
    assert run["status"] == "partial" and run["notes"] == [LEFT_OUT] and result["incomplete"] is None
    lists.watchlist.titles[0]["slug"] = "../guarding"  # no address of a title
    del lists.watchlist.titles[1]["slug"]
    _, _, rows = await read()
    assert [bool(row["raw_url"]) for row in rows] == [False, False, True, True, True]


async def test_ids_are_asked_for_only_where_a_title_is_not_clear(lists):
    """Two movies called How to Make a Killing came out in 2026. The list names no IDs, Plex' details do."""
    killing = key_of(lists, "How to Make a Killing")
    _, _, rows = await read()
    assert [query["path"] for query in lists.watchlist.requests] == [LIST, f"/library/metadata/{killing}"]
    assert [row["method"] for row in rows] == ["exact", "exact", "id", "exact", "exact"]
    lists.watchlist.requests.clear()
    _, _, rows = await read()
    assert [query["path"] for query in lists.watchlist.requests] == [LIST]  # remembered
    assert rows[2]["tmdb_id"] == 1010 and db.loads(rows[2]["raw_ids"]) == {"tmdb": 1010}
    fetched = await runs.adapter("plex_watchlist").fetch({"limit": 3})
    assert [entry.ids for entry in fetched.entries] == [{}, {}, {"tmdb": 1010}]  # so a correction by ID stays with it


async def test_ids_in_the_list_need_no_further_request(lists):
    lists.watchlist.names_ids = True
    lists.watchlist.add("movie", "Schritte", 2026, "tmdb://none", "tvdb://0", "imdb://", "x", "imdb://tt9000002")
    _, _, rows = await read()
    assert [row["method"] for row in rows] == ["id"] * 6 and len(lists.watchlist.requests) == 1
    assert db.loads(rows[3]["raw_ids"]) == {"tmdb": 96677, "tvdb": 383365, "imdb": "tt2531336"}
    assert db.loads(rows[5]["raw_ids"]) == {"imdb": "tt9000002"} and rows[5]["tmdb_id"] == 1002


async def test_a_title_plex_has_no_ids_for_stays_uncertain(lists):
    killing = key_of(lists, "How to Make a Killing")
    lists.watchlist.guids[killing] = []
    result, _, rows = await read()
    assert rows[2]["status"] == "uncertain" and result["incomplete"] is None
    lists.watchlist.requests.clear()
    await read()
    assert len(lists.watchlist.requests) == 1  # not asked again for some days
    cache.drop(f"plex:ids:{killing}")
    lists.watchlist.answers[killing] = PlainTextResponse("", 404)  # Plex has taken the title off its pages
    result, _, rows = await read()
    assert rows[2]["status"] == "uncertain" and result["incomplete"] is None


async def test_details_that_fail_leave_the_list_incomplete(lists):
    lists.tmdb.add_title("movie", 1012, "Steps", "2026-02-02", popularity=55.0)  # a second one of this year
    lists.watchlist.add("movie", "Steps", 2026, "tmdb://1002")
    lists.watchlist.answers[key_of(lists, "How to Make a Killing")] = PlainTextResponse("", 502)
    result, run, rows = await read()
    assert {row["raw_title"]: row["status"] for row in rows if row["status"] != "matched"} == {
        "How to Make a Killing": "uncertain", "Steps": "uncertain"}
    assert result["incomplete"] == "The Plex Watchlist returned 502" and result["incomplete"] in run["notes"]
    assert len(lists.watchlist.requests) == 2  # the next title is not asked for


async def test_corrections_and_exclusions_apply(lists):
    lists.watchlist.guids[key_of(lists, "How to Make a Killing")] = []
    _, _, rows = await read()
    await runs.fix(rows[2]["id"], "movie", 1009)
    await exclusions.exclude(None, None, media_store.find("show", 96677)["id"], "Seen it")
    _, run, rows = await read()
    assert (rows[2]["status"], rows[2]["method"], rows[2]["tmdb_id"]) == ("matched", "fixed", 1009)
    assert rows[3]["status"] == "excluded" and (run["matched"], run["excluded"]) == (4, 1)


# -- pages, duplicates and the cap -------------------------------------------------------------------

async def test_a_list_in_pages_keeps_its_order(numbered):
    result, run, rows = await read()
    assert titles(rows) == [f"Movie {number}" for number in range(1, 6)]
    assert [row["position"] for row in rows] == [1, 2, 3, 4, 5]
    assert pages(numbered) == [(0, 2), (1, 2), (2, 2), (3, 2)]  # each page starts with the last title of the one before
    assert result["outcome"] == "ok" and result["incomplete"] is None and run["notes"] == []


async def test_the_cap_counts_titles_and_ends_the_reading(numbered):
    numbered.watchlist.titles[1]["type"] = "episode"
    result, _, rows = await read(limit=2)
    assert titles(rows) == ["Movie 1", "Movie 3"] and pages(numbered) == [(0, 2), (1, 2)]
    assert result["incomplete"] is None  # what was asked for is there
    assert runs.prepare("plex_watchlist", {}) == {"limit": 100}
    for wrong in (0, 1001):
        with pytest.raises(plex_watchlist.SourceError, match="Titles: 1–1000"):
            runs.prepare("plex_watchlist", {"limit": wrong})


async def test_the_same_title_counts_once(lists):
    """Plex has some titles twice. Equal IDs tell that, equal names alone do not."""
    watchlist = lists.watchlist
    watchlist.names_ids = True
    watchlist.titles.clear()
    watchlist.add("movie", "Guarding Stars", 2026, "tmdb://1001", "imdb://tt9000001")
    watchlist.add("movie", "Guarding Stars", 2026, "imdb://tt9000001")
    watchlist.add("show", "Guarding Stars", 2026, "tmdb://1001")  # shows have numbers of their own
    watchlist.add("movie", "How to Make a Killing", 2026, "tmdb://1009")
    watchlist.add("movie", "How to Make a Killing", 2026, "tmdb://1010", "imdb://tt1")
    watchlist.add("movie", "How to Make a Killing", 2026, "tmdb://1010")
    watchlist.add("movie", "How to Make a Killing", 2026, "tmdb://1010", "imdb://tt2")  # the IDs contradict each other
    result, run, rows = await read()
    assert [(row["position"], row["raw_kind"], db.loads(row["raw_ids"])["tmdb"]) for row in rows] == [
        (1, "movie", 1001), (2, "show", 1001), (3, "movie", 1009), (4, "movie", 1010), (5, "movie", 1010)]
    assert result["incomplete"] is None and run["notes"] == []  # a title left out as a duplicate is not missing


async def test_a_list_that_changes_while_it_is_read_is_incomplete(numbered):
    watchlist = numbered.watchlist
    before = list(watchlist.titles)

    def added(start: int) -> None:
        if start == 2:  # the titles move on by one: Movie 2 is on the second page as well
            watchlist.titles.insert(0, {**before[0], "ratingKey": "new", "title": "Movie 0"})

    watchlist.on_page = added
    result, run, rows = await read()
    assert titles(rows) == [f"Movie {number}" for number in range(1, 6)]
    assert run["notes"] == ["Only 5 of 6 titles read: Plex listed no more", "The Watchlist changed while it was read"]
    assert result["incomplete"] == "; ".join(run["notes"])

    def removed(start: int) -> None:
        if start == 2:  # everything moves up by one
            del watchlist.titles[0]

    watchlist.titles[:], watchlist.on_page = before, removed
    result, run, rows = await read()
    assert titles(rows) == [f"Movie {number}" for number in range(1, 6)]
    assert result["incomplete"] == "The Watchlist changed while it was read"

    def replaced(start: int) -> None:
        if start == 1:  # the same number of titles, one of them new and one gone
            watchlist.titles[:] = [{**before[0], "ratingKey": "new", "title": "Movie 0"}, *before[:2], *before[3:]]

    watchlist.titles[:], watchlist.on_page = before, replaced
    result, run, rows = await read()
    assert titles(rows) == ["Movie 1", "Movie 2", "Movie 4", "Movie 5"]
    assert run["notes"] == ["Only 4 of 5 titles read: Plex listed no more", "The Watchlist changed while it was read"]


@pytest.mark.parametrize(("origin", "target"), [
    (2, 0),  # an unread title moves to the front: one that was read shows up again
    (0, 4),  # a read title moves to the end: the next one slips past unread, and nothing shows up twice
])
async def test_a_reorder_takes_nothing_out_even_at_the_limit(numbered, origin, target):
    flow = mirror(numbered, *(f"Movie {number}" for number in range(1, 6)))
    flow["nodes"][0]["config"] = {"limit": 3}
    await numbered.enable_libraries()
    await library.sync()
    flow_id = store.create("Watchlist", flow)
    store.update(flow_id, dry_run=False)

    def members() -> list[str]:
        return numbered.plex.collection_titles(numbered.plex.find_collection("Watchlist")["ratingKey"])

    await engine.run(flow_id)
    assert members() == ["Movie 1", "Movie 2", "Movie 3"]

    def reorder(start: int) -> None:
        if start == 1:  # before the second page
            rows = numbered.watchlist.titles
            rows.insert(target, rows.pop(origin))

    numbered.watchlist.on_page = reorder
    result = await engine.run(flow_id)
    assert set(members()) >= {"Movie 1", "Movie 2", "Movie 3"} and result["outcome"] == "partial"
    assert "The Watchlist changed while it was read" in " ".join(store.run_detail(result["run"])["notes"])


async def test_a_refused_page_size_is_lowered(lists):
    for number in range(1, 20):
        lists.watchlist.add("movie", f"Movie {number}", 2020)
    lists.watchlist.max_page = 20
    result, _, rows = await read()
    assert pages(lists) == [(0, 50), (0, 10), (9, 10), (18, 10)] and len(rows) == 24 and result["incomplete"] is None
    assert ["includeGuids" in query for query in lists.watchlist.requests[:4]] == [True, False, False, False]
    lists.watchlist.max_page = 100
    lists.watchlist.requests.clear()
    lists.watchlist.answers[0] = answer(*lists.watchlist.titles[:20], size=20, totalSize=25)  # or Plex just sends fewer
    result, _, rows = await read()
    assert pages(lists) == [(0, 50), (19, 50)] and len(rows) == 24 and result["incomplete"] is None
    lists.watchlist.answers.clear()
    lists.watchlist.max_page = 5
    lists.watchlist.requests.clear()
    result, _, _ = await read()
    assert result["message"] == "The Plex Watchlist returned 400" and pages(lists) == [(0, 50), (0, 10)]


# -- empty, denied, interrupted ----------------------------------------------------------------------

@pytest.mark.parametrize("container", [{"size": 0, "totalSize": 0}, {"size": 0}])
async def test_an_empty_list_is_a_complete_one(lists, container):
    lists.watchlist.answers[0] = answer(**container)
    result, run, rows = await read()
    assert rows == [] and run["status"] == "ok" and result["incomplete"] is None
    assert result["message"] == "Plex Watchlist: 0 of 0 matched"


@pytest.mark.parametrize(("sent", "message"), [
    (PlainTextResponse("", 401), DENIED),
    (PlainTextResponse("", 403), DENIED),
    (PlainTextResponse("", 429), "The Plex Watchlist asks to slow down, try again later"),
    (PlainTextResponse("", 504), "The Plex Watchlist returned 504"),
    (PlainTextResponse("<html>"), plex_watchlist.UNEXPECTED),
    (JSONResponse([]), plex_watchlist.UNEXPECTED),
    (JSONResponse({"MediaContainer": None}), plex_watchlist.UNEXPECTED),
    (answer(), plex_watchlist.UNEXPECTED),
    (answer({"title": "No key", "type": "movie"}, size=1, totalSize=1), plex_watchlist.UNEXPECTED),
    (answer({"ratingKey": "../../actions", "type": "movie"}, size=1, totalSize=1), plex_watchlist.UNEXPECTED),
    (answer({"ratingKey": "a", "type": "movie"}), plex_watchlist.UNEXPECTED),
    (answer({"ratingKey": "a"}, {"ratingKey": "b"}, size=2, totalSize=1), plex_watchlist.UNEXPECTED),
])
async def test_no_list_is_not_an_empty_one(lists, sent, message):
    lists.watchlist.answers[0] = sent
    result, run, rows = await read()
    assert result == {"run": run["id"], "outcome": "error", "message": message} and rows == []
    assert run["status"] == "error" and run["error"] == message
    assert pages(lists) == [(0, 50)]  # not asked for again


async def test_an_expired_token(lists):
    settings.set("plex_token", "expired")
    result, _, _ = await read()
    assert result["message"] == DENIED
    settings.set("plex_token", "abc…xyz")  # copied from a shortened text: no header takes it
    lists.watchlist.requests.clear()
    result, _, _ = await read()
    assert result["message"] == DENIED and lists.watchlist.requests == []


async def test_a_short_list_need_not_name_its_total(numbered):
    rows = numbered.watchlist.titles
    numbered.watchlist.answers[0] = answer(rows[0], size=1)
    result, _, found = await read()
    assert titles(found) == ["Movie 1"] and result["incomplete"] is None


@pytest.mark.parametrize("gives", [100, 3])  # full pages, and fewer titles than asked for
async def test_a_list_whose_pages_name_no_total_is_read_to_its_end(numbered, monkeypatch, gives):
    monkeypatch.setitem(plex_watchlist.QUERY, "X-Plex-Container-Size", 4)
    numbered.watchlist.counts, numbered.watchlist.gives = False, gives
    result, _, rows = await read()
    assert titles(rows) == [f"Movie {number}" for number in range(1, 6)] and result["incomplete"] is None


async def test_the_same_page_again_and_again_does_not_go_on_for_ever(numbered):
    numbered.watchlist.counts, numbered.watchlist.ignores_start = False, True
    result, _, rows = await read()
    assert titles(rows) == ["Movie 1", "Movie 2"] and pages(numbered) == [(0, 2), (1, 2)]
    assert result["incomplete"].startswith(f"Only 2 titles read: {plex_watchlist.UNEXPECTED}")


@pytest.mark.parametrize("sent", [
    answer(),  # neither the title nor that there is none
    answer({"ratingKey": "a", "type": "movie", "title": "A", "Guid": ["tmdb://1002"]}, size=1),
])
async def test_details_that_make_no_sense_are_no_answer(lists, sent):
    key = key_of(lists, "How to Make a Killing")
    lists.watchlist.answers[key] = sent
    result, _, _ = await read()
    assert result["incomplete"] == plex_watchlist.UNEXPECTED
    assert cache.get(f"plex:ids:{key}") is None  # asked again next time


async def test_a_row_with_something_else_for_its_ids_ends_the_read(lists):
    lists.watchlist.add("movie", "Odd", 2020, Guid=["tmdb://5"])
    result, _, rows = await read()
    assert "Odd" not in titles(rows) and f"titles read: {plex_watchlist.UNEXPECTED}" in result["incomplete"]


@pytest.mark.parametrize(("sent", "reason"), [
    (PlainTextResponse("", 502), "The Plex Watchlist returned 502"),
    (PlainTextResponse("", 401), DENIED),
    (PlainTextResponse('{"MediaContainer": {"size": 2, "Meta'), plex_watchlist.UNEXPECTED),
    (answer(size=0, totalSize=5), "Plex listed no more"),
])
async def test_a_failure_on_page_two(numbered, sent, reason):
    numbered.watchlist.answers[1] = sent
    result, run, rows = await read()
    assert titles(rows) == ["Movie 1", "Movie 2"] and result["outcome"] == "partial"
    assert run["notes"] == [f"Only 2 of 5 titles read: {reason}"] and result["incomplete"] == run["notes"][0]
    result, run, _ = await read(limit=3)
    assert run["notes"] == [f"Only 2 of 3 titles read: {reason}"]


async def test_plex_does_not_answer(numbered, monkeypatch):
    forward = numbered.router.handle_async_request

    async def cut(request: httpx.Request) -> httpx.Response:  # the second page, at position 1
        if request.url.host == "discover.provider.plex.tv" and request.url.params["X-Plex-Container-Start"] == "1":
            raise httpx.ReadTimeout("", request=request)
        return await forward(request)

    monkeypatch.setattr(numbered.router, "handle_async_request", cut)
    result, _, rows = await read()
    assert titles(rows) == ["Movie 1", "Movie 2"]
    assert result["incomplete"] == "Only 2 of 5 titles read: Cannot reach the Plex Watchlist: ReadTimeout"


# -- the token ---------------------------------------------------------------------------------------

async def test_a_redirect_does_not_get_the_token(lists):
    lists.watchlist.answers[0] = RedirectResponse("https://plex.test/library/sections/watchlist/all")
    result, _, _ = await read()
    assert result["message"] == "The Plex Watchlist redirects to https://plex.test"
    assert lists.router.log == [f"GET discover.provider.plex.tv{LIST}"]


async def test_the_token_goes_only_to_plex(lists, client, monkeypatch, caplog):  # noqa: F811
    """And stays out of logs, the database and what the browser gets."""
    token = "token-of-the-owner"
    lists.plex.token = lists.watchlist.token = token
    settings.set("plex_token", f" {token}\n")
    caplog.set_level(logging.DEBUG)
    sent: list[httpx.Request] = []
    forward = lists.router.handle_async_request

    async def record(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return await forward(request)

    monkeypatch.setattr(lists.router, "handle_async_request", record)
    shown = []
    for broken in ({}, {0: PlainTextResponse("", 401)}, {0: RedirectResponse("https://elsewhere.test/")}):
        lists.watchlist.answers = broken
        job = client.post("/api/lists/preview", json={"source": "plex_watchlist", "params": {}}).json()
        done = wait_job(client, job["job"])
        shown += [str(done), client.get(f"/api/lists/runs/{done['result']['run']}").text]
    shown += [client.get(path).text for path in ("/api/lists/sources", "/api/lists/runs", "/api/lists/matches",
                                                 "/api/events", "/api/settings")]
    assert "Guarding Stars" in shown[1] and DENIED in shown[2] and "https://elsewhere.test" in shown[4]
    holders = [request for request in sent if token in f"{request.url} {request.headers.raw} {request.content}"]
    assert {request.url.host for request in holders} == {"discover.provider.plex.tv"}
    assert {str(request.headers["x-plex-token"]) for request in holders} == {token}
    assert not any(token in str(request.url) for request in holders)  # addresses end up in the logs of others
    assert not any(token in text for text in [*shown, caplog.text])
    tables = [row["name"] for row in db.get().query("SELECT name FROM sqlite_master WHERE type='table'")]
    assert [name for name in tables if token in str(db.get().query(f"SELECT * FROM {name}"))] == ["settings"]


async def test_the_watchlist_is_only_read(lists):
    await library.sync()
    flow_id = store.create("Watchlist", split())
    store.update(flow_id, dry_run=False)
    await engine.run(flow_id)
    asked = {entry.rsplit("/", 1)[0] for entry in lists.router.log if "discover.provider.plex.tv" in entry}
    assert asked == {"GET discover.provider.plex.tv/library/sections/watchlist",
                     "GET discover.provider.plex.tv/library/metadata"}


async def test_it_needs_a_token_but_not_the_server(lists):
    settings.set("plex_url", "http://down.test:32400")
    _, run, rows = await read()
    assert len(rows) == 5 and run["notes"] == [LEFT_OUT]
    settings.set("plex_token", "")
    assert runs.adapter("plex_watchlist").info()["missing"] == "Set up Plex under Settings › Plex"
    with pytest.raises(plex_watchlist.SourceError, match="Set up Plex under Settings › Plex"):
        runs.prepare("plex_watchlist", {})
    lists.watchlist.requests.clear()
    with pytest.raises(plex_watchlist.SourceError, match="Set up Plex under Settings › Plex"):
        await runs.adapter("plex_watchlist").fetch({"limit": 5})  # removed after the run began
    assert lists.watchlist.requests == []
    assert ("list", "Set up Plex under Settings › Plex") in [
        (problem.node, problem.message) for problem in graph.check(split()).problems]


# -- flows -------------------------------------------------------------------------------------------

def split() -> dict:
    """Movies on the Watchlist to Radarr, shows to Sonarr."""
    flow = top10()
    flow["nodes"][0] = {"id": "list", "type": "plex_watchlist", "config": {}}
    flow["edges"][0]["source"] = "list"
    return flow


def mirror(world, *titles_: str) -> dict:
    """The Watchlist into a collection; the movies are in Plex."""
    for number, title in enumerate(titles_, 1):
        world.plex.add_movie(title, 2020, str(number))
    return {"nodes": [{"id": "list", "type": "plex_watchlist", "config": {}},
                      {"id": "out", "type": "collection", "config": {"library": "1", "name": "Watchlist"}}],
            "edges": [{"source": "list", "port": "out", "target": "out"}]}


async def test_a_dry_run_sends_movies_to_radarr_and_shows_to_sonarr(lists):
    lists.plex.add_movie("The Grinch", 2018, "360920")  # the only one in the library
    await lists.enable_libraries()
    await library.sync()
    lists.router.log.clear()
    result = await engine.run(store.create("Watchlist", split()))
    assert result["dry_run"] and trace(result["run"], "radarr") == {
        "Guarding Stars": ("added", "HD-1080p, /data/movies"), "The Grinch": ("present", "In Plex"),
        "How to Make a Killing": ("added", "HD-1080p, /data/movies")}
    assert trace(result["run"], "sonarr") == {
        title: ("added", "Ultra-HD, /data/tv") for title in ("Black Doves", "Lupin")}
    assert result["message"] == "Dry run: 4 to add, 1 existing"
    assert {entry for entry in lists.router.log if not entry.startswith("GET ")} == {
        "POST mdblist.test/tmdb/movie", "POST mdblist.test/tmdb/show"}  # reads ratings
    assert lists.radarr.writes == lists.sonarr.writes == 0


async def test_a_partial_list_takes_nothing_out_of_a_collection(numbered):
    flow = mirror(numbered, *(f"Movie {number}" for number in range(1, 6)))
    await numbered.enable_libraries()
    await library.sync()
    flow_id = store.create("Watchlist", flow)
    store.update(flow_id, dry_run=False)

    def members() -> int:
        found = numbered.plex.find_collection("Watchlist")
        return len(numbered.plex.collection_titles(found["ratingKey"])) if found else 0

    await engine.run(flow_id)
    assert members() == 5
    watchlist, everything = numbered.watchlist, list(numbered.watchlist.titles)
    for broken, note in (({1: PlainTextResponse("", 502)}, "Only 2 of 5 titles read: The Plex Watchlist returned 502"),
                         ({0: PlainTextResponse("", 401)}, DENIED), ({0: answer()}, plex_watchlist.UNEXPECTED)):
        watchlist.answers = broken
        result = await engine.run(flow_id)
        assert members() == 5 and f"Watchlist: nothing taken out, Plex Watchlist: {note}" in \
            store.run_detail(result["run"])["notes"]
    watchlist.answers = {}
    for row in watchlist.titles:
        del row["type"]  # rows that do not say what they are: not the same as a list of other things
    result = await engine.run(flow_id)
    assert members() == 5 and "Watchlist: nothing taken out, Plex Watchlist: 5 entries without a type or title" in \
        store.run_detail(result["run"])["notes"]
    for row in watchlist.titles:
        row["type"] = "movie"
    del watchlist.titles[1:3]
    result = await engine.run(flow_id)
    assert result["outcome"] == "ok" and members() == 3
    watchlist.titles[:] = []  # everything watched
    held = await engine.run(flow_id)
    assert members() == 3  # most titles at once: only once the user agrees
    await engine.run(flow_id, released=store.release(flow_id, held["run"]))
    assert members() == 0
    watchlist.titles[:] = everything
    await engine.run(flow_id)
    assert members() == 5
