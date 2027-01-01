"""Tests for Task 10: TMDB Discover as a separate list and flow source for movies and shows."""
from __future__ import annotations

import pytest

from app import cache, db, settings
from app.flows import engine, graph, store
from app.lists import runs, scrape
from app.lists import tmdb as tmdb_list
from app.lists.base import SourceError
from app.posters import library
from tests.test_web import client, run  # noqa: F401 - fixtures


@pytest.fixture
async def discover_world(world):
    world.fill_lists()
    scrape.reset()
    settings.set("automation", False)
    world.plex.add_movie("Guarding Stars", 2026, "1001")
    world.plex.add_movie("Heartland", 2026, "1003")
    world.plex.add_movie("The Grinch", 2018, "360920")
    world.plex.add_show("Black Doves", 2024, "2003", "450003", seasons=[1])
    world.plex.add_show("Lupin", 2021, "96677", "383365", seasons=[1])
    await world.enable_libraries()
    await library.sync()
    world.tmdb.discover_queries.clear()
    world.tmdb.provider_queries.clear()
    return world


def _run_tmdb_ids(run_id: int) -> list[int]:
    rows = db.get().query(
        "SELECT m.tmdb_id FROM parser_entries e JOIN media_cache m ON m.id=e.media_id "
        "WHERE e.run_id=? AND e.status='matched' ORDER BY e.position",
        (run_id,),
    )
    return [row["tmdb_id"] for row in rows]


async def test_swiss_movie_and_tv_outgoing_parameters_and_monetization_scope(discover_world):
    world = discover_world

    # 1. Swiss movie example: highly rated thrillers on Netflix in Switzerland (subscription / flatrate).
    swiss_movie = runs.prepare("tmdb_discover", {
        "type": "movies",
        "sort": "rating",
        "genre": "thriller",
        "from_year": 2024,
        "to_year": 2026,
        "min_score": 7.5,
        "min_votes": 200,
        "region": "ch",  # normalised to CH
        "provider": "8",
        "monetization": "flatrate",
        "limit": 15,
    })
    assert swiss_movie["region"] == "CH"
    res_movie = await runs.preview("tmdb_discover", swiss_movie)
    assert res_movie["outcome"] == "ok", res_movie
    assert _run_tmdb_ids(res_movie["run"]) == [1001]  # Guarding Stars (8.4, Thriller, Netflix CH flatrate)

    assert len(world.tmdb.discover_queries) == 1
    kind_m, query_m = world.tmdb.discover_queries[-1]
    assert kind_m == "movie"
    assert query_m == {
        "page": "1",
        "language": "en-US",
        "include_adult": "false",
        "sort_by": "vote_average.desc",
        "primary_release_date.gte": "2024-01-01",
        "primary_release_date.lte": "2026-12-31",
        "with_genres": "53",
        "vote_average.gte": "7.5",
        "vote_count.gte": "200",
        "watch_region": "CH",
        "with_watch_providers": "8",
        "with_watch_monetization_types": "flatrate",
    }
    label = db.get().scalar("SELECT label FROM parser_runs WHERE id=?", (res_movie["run"],))
    assert "Netflix (CH, subscription)" in label

    # Explicit rental vs subscription scope: Apple TV (provider 2) in CH with "rent" finds The Grinch (rental),
    # whereas "flatrate" on Apple TV finds nothing.
    world.tmdb.discover_queries.clear()
    rent_params = runs.prepare("tmdb_discover", {
        "type": "movies",
        "region": "CH",
        "provider": "2",
        "monetization": "rent",
        "limit": 10,
    })
    res_rent = await runs.preview("tmdb_discover", rent_params)
    assert res_rent["outcome"] == "ok"
    assert _run_tmdb_ids(res_rent["run"]) == [360920]
    assert world.tmdb.discover_queries[-1][1]["with_watch_monetization_types"] == "rent"

    sub_apple = runs.prepare("tmdb_discover", {
        "type": "movies",
        "region": "CH",
        "provider": "2",
        "monetization": "flatrate",
        "limit": 10,
    })
    res_sub_apple = await runs.preview("tmdb_discover", sub_apple)
    assert res_sub_apple["outcome"] == "ok"
    assert _run_tmdb_ids(res_sub_apple["run"]) == []

    # 2. TV show example: verifies /discover/tv, first_air_date.gte/.lte, first_air_date.desc, TV genre ID 10765.
    world.tmdb.discover_queries.clear()
    tv_params = runs.prepare("tmdb_discover", {
        "type": "shows",
        "sort": "release_desc",
        "genre": "science-fiction",
        "from_year": 2021,
        "to_year": 2026,
        "min_score": 7.8,
        "min_votes": 300,
        "region": "CH",
        "provider": "8",
        "monetization": "streaming",
        "limit": 10,
    })
    res_tv = await runs.preview("tmdb_discover", tv_params)
    assert res_tv["outcome"] == "ok", res_tv
    assert _run_tmdb_ids(res_tv["run"]) == [2003]  # Black Doves (Sci-Fi & Fantasy 10765 on Netflix CH)

    assert len(world.tmdb.discover_queries) == 1
    kind_tv, query_tv = world.tmdb.discover_queries[-1]
    assert kind_tv == "tv"
    assert query_tv == {
        "page": "1",
        "language": "en-US",
        "include_adult": "false",
        "sort_by": "first_air_date.desc",
        "first_air_date.gte": "2021-01-01",
        "first_air_date.lte": "2026-12-31",
        "with_genres": "10765",
        "vote_average.gte": "7.8",
        "vote_count.gte": "300",
        "watch_region": "CH",
        "with_watch_providers": "8",
        "with_watch_monetization_types": "flatrate|free|ads",
    }


def test_provider_caching_changed_region_and_validation(discover_world, client):  # noqa: F811
    world = discover_world
    cache.drop("tmdb:providers:")
    world.tmdb.provider_queries.clear()

    # Provider endpoint caches per (kind, region).
    r1 = client.get("/api/lists/tmdb/providers", params={"kind": "movie", "region": "ch"})
    assert r1.status_code == 200
    ch_movies = r1.json()["providers"]
    assert [p["name"] for p in ch_movies[:3]] == ["Netflix", "Disney Plus", "Sky Show"]
    assert any(p["id"] == 621 and p["name"] == "Blue TV" for p in ch_movies)

    r1_cached = client.get("/api/lists/tmdb/providers", params={"kind": "movie", "region": "CH"})
    assert r1_cached.status_code == 200 and r1_cached.json()["providers"] == ch_movies
    assert len(world.tmdb.provider_queries) == 1  # second call came from cache

    # Different media type ("show" in CH) makes its own TMDB request and has Play Suisse (680), not Blue TV (621).
    r_tv = client.get("/api/lists/tmdb/providers", params={"kind": "show", "region": "CH"})
    assert r_tv.status_code == 200
    ch_shows = r_tv.json()["providers"]
    assert any(p["id"] == 680 for p in ch_shows) and not any(p["id"] == 621 for p in ch_shows)
    assert len(world.tmdb.provider_queries) == 2

    # Changed region (DE): separate cache entry, does not offer CH-only Sky Show (210) or Blue TV (621).
    r_de = client.get("/api/lists/tmdb/providers", params={"kind": "movie", "region": "DE"})
    assert r_de.status_code == 200
    de_ids = {p["id"] for p in r_de.json()["providers"]}
    assert 30 in de_ids and 210 not in de_ids and 621 not in de_ids
    assert len(world.tmdb.provider_queries) == 3

    # Stale provider from CH submitted with changed region DE fails server validation on fetch.
    stale_job = run(client, "POST", "/api/lists/preview", json={
        "source": "tmdb_discover",
        "params": {"type": "movies", "region": "DE", "provider": "210"},
    })
    assert stale_job["result"]["outcome"] == "error"
    assert "not available for movies in DE" in stale_job["result"]["message"]

    # Stale movie-only provider (621 Blue TV) submitted with shows in CH fails server validation on fetch.
    stale_kind_job = run(client, "POST", "/api/lists/preview", json={
        "source": "tmdb_discover",
        "params": {"type": "shows", "region": "CH", "provider": "621"},
    })
    assert stale_kind_job["result"]["outcome"] == "error"
    assert "not available for shows in CH" in stale_kind_job["result"]["message"]

    # Require region for provider and non-default monetization.
    with pytest.raises(SourceError, match="Watch provider: choose a region first"):
        runs.prepare("tmdb_discover", {"provider": "8"})
    with pytest.raises(SourceError, match="Availability: choose a region first"):
        runs.prepare("tmdb_discover", {"monetization": "rent"})

    # Invalid years & bounds.
    with pytest.raises(SourceError, match="Start year is after end year"):
        runs.prepare("tmdb_discover", {"from_year": 2026, "to_year": 2022})
    with pytest.raises(SourceError, match="From year: 1880–2100"):
        runs.prepare("tmdb_discover", {"from_year": 1800})
    with pytest.raises(SourceError, match="To year: 1880–2100"):
        runs.prepare("tmdb_discover", {"to_year": 2200})
    with pytest.raises(SourceError, match="From year: enter a number"):
        runs.prepare("tmdb_discover", {"from_year": "two-thousand"})
    with pytest.raises(SourceError, match="Minimum score: 0–10"):
        runs.prepare("tmdb_discover", {"min_score": 11})
    with pytest.raises(SourceError, match="Titles: 1–200"):
        runs.prepare("tmdb_discover", {"limit": 250})

    # Invalid (type, genre) combinations.
    with pytest.raises(SourceError, match="Thriller is only available for movies"):
        runs.prepare("tmdb_discover", {"type": "shows", "genre": "thriller"})
    with pytest.raises(SourceError, match="Kids is only available for shows"):
        runs.prepare("tmdb_discover", {"type": "movies", "genre": "kids"})

    # Reject arbitrary URLs or query-string injection across parameters.
    for bad_params in (
        {"region": "https://api.themoviedb.org/3/discover/movie?with_keywords=1"},
        {"region": "CH&with_keywords=1"},
        {"region": "ZZ"},
        {"region": "CH", "provider": "8&with_keywords=1"},
        {"region": "CH", "provider": "8|9"},
        {"region": "CH", "provider": "https://themoviedb.org"},
        {"sort": "popularity.desc&with_keywords=1"},
        {"genre": "53&with_keywords=1"},
        {"region": "CH", "monetization": "flatrate&with_keywords=1"},
    ):
        with pytest.raises(SourceError):
            runs.prepare("tmdb_discover", bad_params)

    assert client.get("/api/lists/tmdb/providers", params={"kind": "movie", "region": "CH?x=1"}).status_code == 400


async def test_ranked_order_deduplication_cap_rate_limiting_and_partial_pagination(discover_world, monkeypatch):
    world = discover_world

    # Multi-page deduplication + ranked order preservation + cap.
    world.tmdb.discover_pages = {
        ("movie", 1): (["movie:1001", "movie:1002", "movie:1003"], 3),
        ("movie", 2): (["movie:1003", "movie:360920", "movie:1006"], 3),  # 1003 repeated across boundary
        ("movie", 3): (["movie:1007", "movie:1008"], 3),
    }
    params = runs.prepare("tmdb_discover", {"type": "movies", "limit": 5})
    fetched = await runs.adapter("tmdb_discover").fetch(params)
    assert fetched.complete is True
    assert [(e.position, e.ids["tmdb"]) for e in fetched.entries] == [
        (1, 1001),
        (2, 1002),
        (3, 1003),
        (4, 360920),
        (5, 1006),
    ]

    # Transient 429 rate limiting succeeds via tmdb.get retry.
    world.tmdb.discover_pages = {
        ("movie", 1): (["movie:1001", "movie:1003"], 2),
        ("movie", 2): (["movie:360920"], 2),
    }
    world.tmdb.rate_limit_remaining = 2  # tmdb.get retries up to twice on 429
    transient = await runs.preview("tmdb_discover", runs.prepare("tmdb_discover", {"type": "movies", "limit": 3}))
    assert transient["outcome"] == "ok"
    assert _run_tmdb_ids(transient["run"]) == [1001, 1003, 360920]

    # Build a live mirrored Plex collection with all 3 movies first.
    flow_id = store.create("Swiss Discover Mirror", {
        "nodes": [
            {"id": "src", "type": "tmdb_discover", "config": {"type": "movies", "limit": 3}},
            {"id": "col", "type": "collection", "config": {
                "library": "1", "name": "Discover Picks", "sync": "mirror", "order": "list",
            }},
        ],
        "edges": [{"source": "src", "port": "out", "target": "col"}],
    })
    store.update(flow_id, dry_run=False)
    initial_run = await engine.run(flow_id)
    assert initial_run["outcome"] == "ok"
    made = world.plex.find_collection("Discover Picks")
    assert made is not None
    assert world.plex.collection_titles(made["ratingKey"]) == ["Guarding Stars", "Heartland", "The Grinch"]

    # Partial pagination failure on page 2 (502) marks run incomplete and protects the mirrored collection!
    world.tmdb.fail_discover_page[2] = (502, {})
    partial_flow = await engine.run(flow_id)
    assert partial_flow["outcome"] == "partial"
    assert world.plex.collection_titles(made["ratingKey"]) == ["Guarding Stars", "Heartland", "The Grinch"]
    world.tmdb.fail_discover_page.clear()

    # Early empty page 2 when total_pages=2 and limit=3 also marks incomplete and protects mirror.
    world.tmdb.discover_pages[("movie", 2)] = ([], 2)
    early_end_flow = await engine.run(flow_id)
    assert early_end_flow["outcome"] == "partial"
    assert world.plex.collection_titles(made["ratingKey"]) == ["Guarding Stars", "Heartland", "The Grinch"]
    world.tmdb.discover_pages[("movie", 2)] = (["movie:360920"], 2)

    # Persistent 429 rate limiting fails cleanly and keeps the mirrored collection intact.
    world.tmdb.rate_limit_remaining = 10
    limited_flow = await engine.run(flow_id)
    assert limited_flow["outcome"] == "partial"
    assert world.plex.collection_titles(made["ratingKey"]) == ["Guarding Stars", "Heartland", "The Grinch"]
    world.tmdb.rate_limit_remaining = 0

    # Page-cap truncation (distinct titles still cannot reach limit within MAX_DISCOVER_PAGES while TMDB
    # advertises more pages) marks the run incomplete and protects mirrored outputs.
    monkeypatch.setattr(tmdb_list, "MAX_DISCOVER_PAGES", 2)
    world.tmdb.discover_pages = {
        ("movie", 1): (["movie:1001"], 5, 5),
        ("movie", 2): (["movie:1003"], 5, 5),
    }
    capped_preview = await runs.preview("tmdb_discover", runs.prepare("tmdb_discover", {"type": "movies", "limit": 3}))
    assert capped_preview["outcome"] == "partial"
    assert capped_preview["incomplete"] and "Only 2 of 3 unique titles read after 2 pages" in capped_preview["incomplete"]
    capped_flow = await engine.run(flow_id)
    assert capped_flow["outcome"] == "partial"
    assert world.plex.collection_titles(made["ratingKey"]) == ["Guarding Stars", "Heartland", "The Grinch"]

    # When all reported TMDB pages ARE exhausted within MAX_DISCOVER_PAGES, fewer results than limit remain complete.
    world.tmdb.discover_pages = {
        ("movie", 1): (["movie:1001"], 2, 2),
        ("movie", 2): (["movie:1003"], 2, 2),
    }
    exhausted_preview = await runs.preview(
        "tmdb_discover", runs.prepare("tmdb_discover", {"type": "movies", "limit": 3})
    )
    assert exhausted_preview["outcome"] == "ok" and exhausted_preview["incomplete"] is None
    assert _run_tmdb_ids(exhausted_preview["run"]) == [1001, 1003]


async def test_disabled_service_compatibility_and_lists_flows_parity(discover_world, client):  # noqa: F811
    world = discover_world

    # Existing TMDB charts and public lists remain 100% compatible.
    world.tmdb.charts["/movie/top_rated"] = ["movie:1001", "movie:1003"]
    world.tmdb.lists["9001"] = ["movie:360920", "tv:96677"]
    chart_res = await runs.preview("tmdb", runs.prepare("tmdb", {"chart": "top-rated-movie", "limit": 5}))
    assert chart_res["outcome"] == "ok" and _run_tmdb_ids(chart_res["run"]) == [1001, 1003]
    list_res = await runs.preview("tmdb", runs.prepare("tmdb", {"chart": "list", "list": "9001", "limit": 5}))
    assert list_res["outcome"] == "ok" and _run_tmdb_ids(list_res["run"]) == [360920, 96677]

    # Lists and Flows produce the exact same preview for the same saved Swiss query (zero dry-run mutations).
    world.tmdb.discover_pages.clear()
    saved_query = {
        "type": "movies",
        "sort": "rating",
        "min_score": 7.5,
        "min_votes": 200,
        "region": "CH",
        "provider": "8",
        "monetization": "flatrate",
        "limit": 10,
    }
    list_job = run(client, "POST", "/api/lists/preview", json={"source": "tmdb_discover", "params": saved_query})
    assert list_job["status"] == "done" and list_job["result"]["outcome"] == "ok"
    list_ids = _run_tmdb_ids(list_job["result"]["run"])
    assert list_ids == [1001, 1003]

    radarr_writes_before = world.radarr.writes
    plex_calls_before = list(world.plex.collection_calls)
    flow_id = store.create("Swiss Netflix Dry Run", {
        "nodes": [
            {"id": "src", "type": "tmdb_discover", "config": saved_query},
            {"id": "rad", "type": "radarr", "config": {"quality_profile": 1, "root_folder": "/data/movies"}},
            {"id": "col", "type": "collection", "config": {"library": "1", "name": "Swiss Dry"}},
        ],
        "edges": [
            {"source": "src", "port": "out", "target": "rad"},
            {"source": "src", "port": "out", "target": "col"},
        ],
    })
    dry = await engine.run(flow_id, dry_run=True)
    assert dry["outcome"] == "ok" and dry["dry_run"] is True
    flow_parser_run = db.get().scalar("SELECT id FROM parser_runs WHERE flow_run_id=?", (dry["run"],))
    assert _run_tmdb_ids(flow_parser_run) == list_ids
    assert world.radarr.writes == radarr_writes_before
    assert world.plex.collection_calls == plex_calls_before
    assert world.plex.find_collection("Swiss Dry") is None

    # Disabling TMDB blocks prepare, fetch, watch_providers (even if cached!), and flow graph check.
    await tmdb_list.watch_providers("movie", "CH")  # prime cache
    settings.set("tmdb_enabled", False)
    world.router.log.clear()
    expected_msg = "Turn on TMDB under Settings › Sources"
    assert runs.adapter("tmdb_discover").info()["missing"] == expected_msg
    with pytest.raises(SourceError, match=expected_msg):
        runs.prepare("tmdb_discover", saved_query)
    with pytest.raises(SourceError, match=expected_msg):
        await runs.adapter("tmdb_discover").fetch(runs.adapter("tmdb_discover").clean(saved_query))
    prov_off = client.get("/api/lists/tmdb/providers", params={"kind": "movie", "region": "CH"})
    assert prov_off.status_code == 502 and expected_msg in prov_off.json()["detail"]
    checked = graph.check(store.get(flow_id)["graph"])
    assert ("src", expected_msg) in [(p.node, p.message) for p in checked.problems]
    assert not [line for line in world.router.log if "tmdb.test" in line]


async def _seed_paired_mirror(world, limit: int = 3):
    world.tmdb.discover_raw.clear()
    world.tmdb.fail_discover_page.clear()
    world.tmdb.rate_limit_remaining = 0
    world.tmdb.discover_pages = {
        ("movie", 1): (["movie:1001", "movie:1003", "movie:360920"], 1, 3),
    }
    flow_id = store.create("Paired Mirror Safeguards", {
        "nodes": [
            {"id": "src", "type": "tmdb_discover", "config": {"type": "movies", "limit": limit}},
            {"id": "col", "type": "collection", "config": {
                "library": "1", "name": "Paired Discover", "sync": "mirror", "order": "list",
            }},
            {"id": "pl", "type": "playlist", "config": {
                "name": "Paired Discover", "library_keys": ["1"], "mode": "mirror",
            }},
        ],
        "edges": [
            {"source": "src", "port": "out", "target": "col"},
            {"source": "src", "port": "out", "target": "pl"},
        ],
    })
    store.update(flow_id, dry_run=False)
    seeded = await engine.run(flow_id)
    assert seeded["outcome"] == "ok", seeded
    collection = world.plex.find_collection("Paired Discover")
    assert collection is not None
    playlist_key, = world.plex.playlists.rows
    initial_movies = ["Guarding Stars", "Heartland", "The Grinch"]
    assert world.plex.collection_titles(collection["ratingKey"]) == initial_movies
    assert len(world.plex.playlists.keys(playlist_key)) == 3
    return flow_id, collection["ratingKey"], playlist_key, list(world.plex.playlists.keys(playlist_key))


@pytest.mark.parametrize("case", [
    "http_404",
    "missing_results",
    "row_without_id",
    "short_total_results",
    "conflicting_total_pages_shrink",
    "conflicting_total_pages_same_bound",
    "repeated_page",
    "duplicate_ids_single_page",
    "duplicate_ids_across_pages",
    "wrong_page_first",
    "wrong_page_second",
    "all_files_inaccessible",
    "http_502",
    "persistent_429",
])
async def test_paired_mirror_preserves_collection_and_playlist_on_faults(discover_world, case):
    world = discover_world
    flow_id, col_key, pl_key, pl_items = await _seed_paired_mirror(world)
    expected_titles = ["Guarding Stars", "Heartland", "The Grinch"]
    row_a = world.tmdb._result(world.tmdb.catalog["movie:1001"])
    row_b = world.tmdb._result(world.tmdb.catalog["movie:1003"])
    row_c = world.tmdb._result(world.tmdb.catalog["movie:360920"])
    world.tmdb.discover_pages.clear()
    world.plex.playlists.calls.clear()

    if case == "http_404":
        world.tmdb.discover_raw[("movie", 1)] = (404, {"status_message": "not found"})
    elif case == "missing_results":
        world.tmdb.discover_raw[("movie", 1)] = {"page": 1, "total_pages": 1, "total_results": 0}
    elif case == "row_without_id":
        no_id = {k: v for k, v in row_c.items() if k != "id"}
        world.tmdb.discover_raw[("movie", 1)] = {
            "page": 1, "results": [row_a, row_b, no_id], "total_pages": 1, "total_results": 3,
        }
    elif case == "short_total_results":
        world.tmdb.discover_raw[("movie", 1)] = {
            "page": 1, "results": [row_a, row_b], "total_pages": 1, "total_results": 3,
        }
    elif case == "conflicting_total_pages_shrink":
        world.tmdb.discover_raw[("movie", 1)] = {
            "page": 1, "results": [row_a, row_b], "total_pages": 3, "total_results": 3,
        }
        world.tmdb.discover_raw[("movie", 2)] = {
            "page": 2, "results": [row_c], "total_pages": 1, "total_results": 3,
        }
    elif case == "conflicting_total_pages_same_bound":
        world.tmdb.discover_raw[("movie", 1)] = {
            "page": 1, "results": [row_a, row_b], "total_pages": 3, "total_results": 3,
        }
        world.tmdb.discover_raw[("movie", 2)] = {
            "page": 2, "results": [row_c], "total_pages": 2, "total_results": 3,
        }
    elif case == "repeated_page":
        world.tmdb.discover_raw[("movie", 1)] = {
            "page": 1, "results": [row_a, row_b], "total_pages": 2, "total_results": 3,
        }
        world.tmdb.discover_raw[("movie", 2)] = {
            "page": 2, "results": [row_a, row_b], "total_pages": 2, "total_results": 3,
        }
    elif case == "duplicate_ids_single_page":
        world.tmdb.discover_raw[("movie", 1)] = {
            "page": 1, "results": [row_a, row_b, row_b], "total_pages": 1, "total_results": 3,
        }
    elif case == "duplicate_ids_across_pages":
        world.tmdb.discover_raw[("movie", 1)] = {
            "page": 1, "results": [row_a], "total_pages": 2, "total_results": 3,
        }
        world.tmdb.discover_raw[("movie", 2)] = {
            "page": 2, "results": [row_a, row_b], "total_pages": 2, "total_results": 3,
        }
    elif case == "wrong_page_first":
        world.tmdb.discover_raw[("movie", 1)] = {
            "page": 2, "results": [row_a, row_b, row_c], "total_pages": 2, "total_results": 3,
        }
    elif case == "wrong_page_second":
        world.tmdb.discover_raw[("movie", 1)] = {
            "page": 1, "results": [row_a, row_b], "total_pages": 2, "total_results": 3,
        }
        world.tmdb.discover_raw[("movie", 2)] = {
            "page": 1, "results": [row_c], "total_pages": 2, "total_results": 3,
        }
    elif case == "all_files_inaccessible":
        world.tmdb.discover_raw[("movie", 1)] = {
            "page": 1, "results": [row_a, row_b, row_c], "total_pages": 1, "total_results": 3,
        }
        for key in pl_items:
            world.plex.items[key]["exists"] = False
            world.plex.items[key]["accessible"] = False
    elif case == "http_502":
        world.tmdb.fail_discover_page[1] = (502, {})
    elif case == "persistent_429":
        world.tmdb.rate_limit_remaining = 10

    res = await engine.run(flow_id)
    assert res["outcome"] == "partial", (case, res)
    assert world.plex.collection_titles(col_key) == expected_titles, case
    assert world.plex.playlists.keys(pl_key) == pl_items, case
    assert not world.plex.playlists.calls, case


async def test_paired_mirror_limit_individual_unavailable_exclusions_and_valid_zero(discover_world):
    world = discover_world
    flow_id, col_key, pl_key, pl_items = await _seed_paired_mirror(world)
    row_a = world.tmdb._result(world.tmdb.catalog["movie:1001"])
    row_b = world.tmdb._result(world.tmdb.catalog["movie:1003"])
    row_c = world.tmdb._result(world.tmdb.catalog["movie:360920"])

    # Stopping cleanly at configured limit across single and multiple pages remains complete.
    spec = store.get(flow_id)["graph"]
    spec["nodes"][0]["config"]["limit"] = 2
    store.update(flow_id, graph=spec)
    world.tmdb.discover_pages.clear()
    world.tmdb.discover_raw[("movie", 1)] = {
        "page": 1, "results": [row_a, row_b], "total_pages": 2, "total_results": 3,
    }
    res_limit_multi = await engine.run(flow_id)
    assert res_limit_multi["outcome"] == "ok", res_limit_multi
    assert world.plex.collection_titles(col_key) == ["Guarding Stars", "Heartland"]
    assert world.plex.playlists.keys(pl_key) == pl_items[:2]

    world.tmdb.discover_raw[("movie", 1)] = {
        "page": 1, "results": [row_a, row_b, row_c], "total_pages": 1, "total_results": 3,
    }
    res_limit_single = await engine.run(flow_id)
    assert res_limit_single["outcome"] == "ok", res_limit_single
    assert world.plex.collection_titles(col_key) == ["Guarding Stars", "Heartland"]
    assert world.plex.playlists.keys(pl_key) == pl_items[:2]

    # Duplicate IDs still complete cleanly when the configured limit is already satisfied.
    world.tmdb.discover_raw[("movie", 1)] = {
        "page": 1, "results": [row_a, row_b, row_b], "total_pages": 1, "total_results": 3,
    }
    res_dup_limit_single = await engine.run(flow_id)
    assert res_dup_limit_single["outcome"] == "ok", res_dup_limit_single
    assert world.plex.collection_titles(col_key) == ["Guarding Stars", "Heartland"]
    assert world.plex.playlists.keys(pl_key) == pl_items[:2]

    world.tmdb.discover_raw[("movie", 1)] = {
        "page": 1, "results": [row_a], "total_pages": 2, "total_results": 3,
    }
    world.tmdb.discover_raw[("movie", 2)] = {
        "page": 2, "results": [row_a, row_b], "total_pages": 2, "total_results": 3,
    }
    res_dup_limit_multi = await engine.run(flow_id)
    assert res_dup_limit_multi["outcome"] == "ok", res_dup_limit_multi
    assert world.plex.collection_titles(col_key) == ["Guarding Stars", "Heartland"]
    assert world.plex.playlists.keys(pl_key) == pl_items[:2]
    world.tmdb.discover_raw.pop(("movie", 2), None)

    # Restore limit=3 and all 3 entries.
    world.tmdb.discover_raw[("movie", 1)] = {
        "page": 1, "results": [row_a, row_b, row_c], "total_pages": 1, "total_results": 3,
    }
    spec["nodes"][0]["config"]["limit"] = 3
    store.update(flow_id, graph=spec)
    assert (await engine.run(flow_id))["outcome"] == "ok"
    assert len(world.plex.playlists.keys(pl_key)) == 3

    # Individual unavailable movie: playlist skips it normally while collection keeps all 3.
    world.plex.items[pl_items[1]]["exists"] = False
    res_single = await engine.run(flow_id)
    assert res_single["outcome"] == "ok", res_single
    assert world.plex.collection_titles(col_key) == ["Guarding Stars", "Heartland", "The Grinch"]
    assert world.plex.playlists.keys(pl_key) == [pl_items[0], pl_items[2]]
    world.plex.items[pl_items[1]]["exists"] = True
    assert (await engine.run(flow_id))["outcome"] == "ok"

    async def emptied() -> dict:
        """Nothing leaves at once. Once the user agrees, the playlist is empty and the collection gone."""
        held = await engine.run(flow_id)
        assert held["outcome"] == "partial" and len(world.plex.playlists.keys(pl_key)) == 3
        assert len(world.plex.collection_titles(world.plex.find_collection("Paired Discover")["ratingKey"])) == 3
        result = await engine.run(flow_id, released=store.release(flow_id, held["run"]))
        assert world.plex.playlists.keys(pl_key) == [] and world.plex.find_collection("Paired Discover") is None
        return result

    # Deliberate exclusion of all 3 movies.
    from app.lists import exclusions as exclusion_sync

    mids = [row["id"] for row in db.get().query(
        "SELECT id FROM media_cache WHERE tmdb_id IN (1001, 1003, 360920)"
    )]
    assert len(mids) == 3
    for mid in mids:
        await exclusion_sync.exclude(None, None, mid, "test exclusion")
    res_excl = await emptied()
    assert res_excl["outcome"] == "ok", res_excl

    # Clear exclusions and re-seed, then verify valid zero-result responses with total_pages=0 and 1.
    for mid in mids:
        await exclusion_sync.unexclude_media(mid)
    assert (await engine.run(flow_id))["outcome"] == "ok"
    col_key = world.plex.find_collection("Paired Discover")["ratingKey"]
    assert len(world.plex.playlists.keys(pl_key)) == 3

    world.tmdb.discover_raw[("movie", 1)] = {
        "page": 1, "results": [], "total_pages": 0, "total_results": 0,
    }
    res_zero_0 = await emptied()
    assert res_zero_0["outcome"] == "ok", res_zero_0

    world.tmdb.discover_raw[("movie", 1)] = {
        "page": 1, "results": [row_a, row_b, row_c], "total_pages": 1, "total_results": 3,
    }
    assert (await engine.run(flow_id))["outcome"] == "ok"
    assert world.plex.find_collection("Paired Discover") is not None
    assert len(world.plex.playlists.keys(pl_key)) == 3

    world.tmdb.discover_raw[("movie", 1)] = {
        "page": 1, "results": [], "total_pages": 1, "total_results": 0,
    }
    res_zero_1 = await emptied()
    assert res_zero_1["outcome"] == "ok", res_zero_1


async def test_watch_providers_rejects_404_or_malformed_without_caching(discover_world):
    world = discover_world
    cache.drop("tmdb:providers:")
    world.tmdb.watch_providers.pop(("movie", "DE"), None)
    original_routes = list(world.tmdb.app.routes)

    # Simulate malformed response missing results list on watch providers.
    from fastapi.responses import JSONResponse

    @world.tmdb.app.get("/3/watch/providers/movie")
    async def broken_providers():
        return JSONResponse({"page": 1}, status_code=200)

    # Put the override route first so FastAPI matches it before the default handler.
    world.tmdb.app.router.routes.insert(0, world.tmdb.app.router.routes.pop())
    try:
        with pytest.raises(SourceError, match="unexpected watch provider data"):
            await tmdb_list.watch_providers("movie", "DE")
        assert cache.get("tmdb:providers:movie:DE") is None
    finally:
        world.tmdb.app.router.routes[:] = original_routes
