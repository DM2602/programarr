"""Radarr and Sonarr library flow sources: catalog normalization, filters, exclusions, incomplete-run safety, API."""
from __future__ import annotations

import pytest

from app import db, settings
from app.arr import client as arr_client
from app.arr import library
from app.flows import engine, graph, store
from app.flows.nodes import TYPES, ConfigError
from app.lists import exclusions
from app.media import tmdb
from app.posters import library as poster_library
from tests.test_web import client, wait_job  # noqa: F401 - fixture and helper


@pytest.fixture
def arr_world(world):
    library.reset()
    # Seed TMDB catalog entries for movies and shows (FakePlex already defines libraries "1" and "2").
    world.tmdb.add_title("movie", 101, "Alpha Movie", "2024-05-01", imdb="tt0000101", genres=(28,))
    world.tmdb.add_title("movie", 102, "Beta Movie", "2025-01-10", imdb="tt0000102", genres=(18,))
    world.tmdb.add_title("movie", 103, "Gamma Movie", "2026-03-15", imdb="tt0000103", genres=(35,))
    world.tmdb.add_title("movie", 104, "Delta Movie", "2023-07-04", imdb="tt0000104", genres=(18,))
    world.tmdb.add_title("tv", 201, "Wrapped Complete", "2019-01-01", tvdb=3001, imdb="tt0000201", genres=(18,))
    world.tmdb.add_title("tv", 202, "Wrapped Specials Only Missing", "2018-02-02", tvdb=3002, imdb="tt0000202", genres=(18,))
    world.tmdb.add_title("tv", 203, "Wrapped Incomplete", "2020-03-03", tvdb=3003, imdb="tt0000203", genres=(18,))
    world.tmdb.add_title("tv", 204, "Continuing Show", "2022-04-04", tvdb=3004, imdb="tt0000204", genres=(18,))
    world.tmdb.add_title("tv", 205, "Anime Ended", "2021-05-05", tvdb=3005, imdb="tt0000205", genres=(16,))
    world.tmdb.add_title("tv", 206, "No Files Show", "2023-06-06", tvdb=3006, imdb="tt0000206", genres=(18,))
    world.tmdb.add_title("tv", 207, "Unmonitored Complete", "2017-07-07", tvdb=3007, imdb="tt0000207", genres=(18,))
    world.tmdb.add_title("tv", 208, "No TMDB TVDB Only", "2016-08-08", tvdb=3008, imdb="tt0000208", genres=(18,))
    # Sync baseline Plex libraries with one movie and five shows.
    world.plex.add_movie("Alpha Movie", 2024, "101", imdb="tt0000101", section="1")
    world.plex.add_show("Wrapped Complete", 2019, "201", "3001", seasons=[1, 2])
    world.plex.add_show("Wrapped Specials Only Missing", 2018, "202", "3002", seasons=[1])
    world.plex.add_show("Continuing Show", 2022, "204", "3004", seasons=[1])
    world.plex.add_show("Anime Ended", 2021, "205", "3005", seasons=[1])
    world.plex.add_show("Unmonitored Complete", 2017, "207", "3007", seasons=[1])
    return world


def _trace(run_id: int, node: str) -> dict[str, tuple[str | None, str]]:
    rows = db.get().query(
        "SELECT t.port, t.detail, m.title FROM flow_trace t JOIN media_cache m ON m.id=t.media_id "
        "WHERE t.run_id=? AND t.node_id=?",
        (run_id, node),
    )
    return {row["title"]: (row["port"], row["detail"]) for row in rows}


async def _sync_plex(world):
    await world.enable_libraries()
    await poster_library.sync()


def test_validation_and_api_nodes(arr_world, client):  # noqa: F811
    db.get().execute("INSERT OR REPLACE INTO libraries (key, title, type, enabled) VALUES ('2', 'TV Shows', 'show', 1)")
    nodes = {item["type"]: item for item in client.get("/api/flows/nodes").json()["types"]}
    assert "radarr_library" in nodes and "sonarr_library" in nodes
    assert nodes["radarr_library"]["category"] == "source" and nodes["radarr_library"]["inputs"] is False
    assert nodes["sonarr_library"]["category"] == "source" and nodes["sonarr_library"]["inputs"] is False

    radarr_node = TYPES.types["radarr_library"]
    sonarr_node = TYPES.types["sonarr_library"]
    assert radarr_node.clean({})["quality_profile"] is None
    assert sonarr_node.clean({})["tags"] == []
    assert radarr_node.clean({"tags_mode": "any", "tags": ["ignored"]})["tags"] == []
    assert sonarr_node.clean({"tags_mode": "has_all", "tags": ["Anime", "4K", "anime"]})["tags"] == ["anime", "4k"]

    with pytest.raises(ConfigError, match="Quality profile"):
        radarr_node.clean({"quality_profile": "bad"})
    with pytest.raises(ConfigError, match="Quality profile"):
        radarr_node.clean({"quality_profile": 0})
    with pytest.raises(ConfigError, match="Tag names: add at least one"):
        sonarr_node.clean({"tags_mode": "has_any", "tags": []})
    with pytest.raises(ConfigError, match="Tags: use"):
        radarr_node.clean({"tags_mode": "none", "tags": ["bad!tag"]})

    # PlexMovieFilter and GroupedCollectionsOutput reject Arr sources.
    for target_type in ("plex_movie", "grouped_collections"):
        cfg = {"mode": "unwatched"} if target_type == "plex_movie" else {"dimension": "decade", "name": "{group}"}
        checked = graph.check({
            "nodes": [
                {"id": "src", "type": "radarr_library", "config": {}},
                {"id": "dst", "type": target_type, "config": cfg},
            ],
            "edges": [{"source": "src", "port": "out", "target": "dst"}],
        })
        assert not checked.ok
        assert any("Needs exactly one Plex movie library as source" in p.message for p in checked.problems)

    # /api/flows/check loads quality profile names for radarr_library / sonarr_library summaries.
    check_res = client.post("/api/flows/check", json={
        "graph": {
            "nodes": [
                {"id": "s1", "type": "sonarr_library", "config": {
                    "status": ["ended"], "files": "complete", "quality_profile": 4, "series_type": ["anime"],
                }},
                {"id": "c1", "type": "collection", "config": {"library": "2", "name": "Complete"}},
            ],
            "edges": [{"source": "s1", "port": "out", "target": "c1"}],
        },
    })
    assert check_res.status_code == 200
    summary = check_res.json()["summaries"]["s1"]
    assert "Ended" in summary and "All episodes" in summary and "Anime" in summary and "Ultra-HD" in summary

    # Missing service/TMDB messages.
    saved_url = settings.get("sonarr_url")
    settings.set("sonarr_url", "")
    assert "Sonarr" in (sonarr_node.missing() or "")
    settings.set("sonarr_url", saved_url)
    saved_tmdb = settings.get("tmdb_enabled")
    settings.set("tmdb_enabled", False)
    assert "TMDB" in (radarr_node.missing() or "")
    settings.set("tmdb_enabled", saved_tmdb)


@pytest.mark.asyncio
async def test_catalog_normalization_and_index_compat(arr_world, monkeypatch):
    arr_world.sonarr.add_series(
        3001, "Regular Only", "regular-only",
        seasons=[
            {"seasonNumber": 0, "monitored": False, "statistics": {
                "episodeFileCount": 0, "episodeCount": 0, "totalEpisodeCount": 4}},
            {"seasonNumber": 1, "monitored": True, "statistics": {
                "episodeFileCount": 10, "episodeCount": 10, "totalEpisodeCount": 10}},
        ],
        episodes=10, files=10, total_episodes=14, status="ended",
    )
    arr_world.sonarr.add_series(
        3002, "Unmonitored Missing", "unmonitored-missing",
        seasons=[
            {"seasonNumber": 1, "monitored": False, "statistics": {
                "episodeFileCount": 8, "episodeCount": 0, "totalEpisodeCount": 10}},
        ],
        episodes=0, files=8, total_episodes=10, status="ended", monitored=False,
    )
    arr_world.sonarr.add_series(
        3003, "Simple Fallback", "simple-fallback",
        episodes=12, files=12, status="", ended=True,
    )
    arr_world.radarr.add_movie(101, "Alpha", "alpha", has_file=True, status="inCinemas", digital="2024-06-01")

    cat = {row["tvdb_id"]: row for row in await library.catalog("sonarr", fresh=True)}
    assert cat[3001]["episode_files"] == 10 and cat[3001]["expected_episodes"] == 10 and cat[3001]["complete"] is True
    assert cat[3002]["episode_files"] == 8 and cat[3002]["expected_episodes"] == 10 and cat[3002]["complete"] is False
    assert cat[3003]["status"] == "ended" and cat[3003]["ended"] is True and cat[3003]["complete"] is True

    idx = await library.index("sonarr", fresh=True)
    assert set(idx) == {3001, 3002, 3003}
    assert idx[3001]["has_file"] is True
    assert (await library.index("radarr", fresh=True))[101]["released"] == "2024-06-01"

    # Malformed non-list response raises ArrError.
    async def bad_request(*args, **kwargs):
        return {"error": "not a list"}

    monkeypatch.setattr(library, "request", bad_request)
    with pytest.raises(arr_client.ArrError, match="unexpected response"):
        await library.catalog("sonarr", fresh=True)


@pytest.mark.asyncio
async def test_complete_tv_shows_flow_and_sonarr_filters(arr_world):
    await _sync_plex(arr_world)
    arr_world.sonarr.tags = [{"id": 1, "label": "kids"}, {"id": 2, "label": "anime"}, {"id": 3, "label": "fav"}]
    arr_world.sonarr.root_folders.append({"id": 2, "path": "/data/anime", "freeSpace": 1_000_000})

    arr_world.sonarr.add_series(3001, "Wrapped Complete", "wrapped-complete",
                                episodes=20, files=20, total_episodes=20, status="ended", tags=[3])
    arr_world.sonarr.add_series(3002, "Wrapped Specials Only Missing", "wrapped-specials",
                                seasons=[
                                    {"seasonNumber": 0, "monitored": False, "statistics": {
                                        "episodeFileCount": 0, "episodeCount": 0, "totalEpisodeCount": 3}},
                                    {"seasonNumber": 1, "monitored": True, "statistics": {
                                        "episodeFileCount": 10, "episodeCount": 10, "totalEpisodeCount": 10}},
                                ],
                                episodes=10, files=10, total_episodes=13, status="ended", tags=[3])
    arr_world.sonarr.add_series(3003, "Wrapped Incomplete", "wrapped-incomplete",
                                episodes=10, files=8, total_episodes=10, status="ended", tags=[])
    arr_world.sonarr.add_series(3004, "Continuing Show", "continuing-show",
                                episodes=10, files=10, total_episodes=10, status="continuing", tags=[3])
    arr_world.sonarr.add_series(3005, "Anime Ended", "anime-ended",
                                episodes=12, files=12, total_episodes=12, status="ended",
                                series_type="anime", quality_profile=4, root_folder="/data/anime/", tags=[2, 3])
    arr_world.sonarr.add_series(3006, "No Files Show", "no-files-show",
                                episodes=6, files=0, total_episodes=6, status="ended", tags=[1])
    arr_world.sonarr.add_series(3007, "Unmonitored Complete", "unmonitored-complete",
                                episodes=8, files=8, total_episodes=8, status="ended", monitored=False, tags=[])

    async def execute(cfg: dict) -> tuple[int, dict[str, tuple[str | None, str]], dict]:
        flow_id = store.create("Sonarr test", {
            "nodes": [
                {"id": "src", "type": "sonarr_library", "config": cfg},
                {"id": "col", "type": "collection", "config": {
                    "library": "2", "name": "Complete TV Shows", "sync": "mirror", "order": "alpha"}},
            ],
            "edges": [{"source": "src", "port": "out", "target": "col"}],
        })
        outcome = await engine.run(flow_id, dry_run=True)
        detail = store.run_detail(outcome["run"])
        src_node = next(n for n in detail["nodes"] if n["id"] == "src")
        return outcome["run"], _trace(outcome["run"], "src"), src_node

    # Complete TV Shows: ended + all regular episodes downloaded (specials ignored).
    _, tr, node = await execute({"status": ["ended"], "files": "complete"})
    assert sorted(tr) == [
        "Anime Ended", "Unmonitored Complete", "Wrapped Complete", "Wrapped Specials Only Missing",
    ]
    assert tr["Wrapped Specials Only Missing"] == ("out", "(Ended · 10/10 episodes)")
    assert tr["Unmonitored Complete"] == ("out", "(Ended · 8/8 episodes · Unmonitored)")
    assert node["entries"]["matched"] == 4 and node["count_in"] == 4

    # Episode state filters.
    _, tr, _ = await execute({"files": "incomplete"})
    assert sorted(tr) == ["No Files Show", "Wrapped Incomplete"]
    _, tr, _ = await execute({"files": "no_files"})
    assert list(tr) == ["No Files Show"]
    _, tr, _ = await execute({"files": "has_files", "status": ["continuing"]})
    assert list(tr) == ["Continuing Show"]

    # Monitored, series type, quality profile, root folder (trailing slash normalized).
    _, tr, _ = await execute({"monitored": "no"})
    assert list(tr) == ["Unmonitored Complete"]
    _, tr, _ = await execute({"series_type": ["anime"], "quality_profile": 4, "root_folder": "/data/anime"})
    assert list(tr) == ["Anime Ended"]

    # Tag modes: has_any, has_all, none, and unknown tag.
    _, tr, _ = await execute({"tags_mode": "has_any", "tags": ["anime", "kids"]})
    assert sorted(tr) == ["Anime Ended", "No Files Show"]
    _, tr, _ = await execute({"tags_mode": "has_all", "tags": ["anime", "fav"]})
    assert list(tr) == ["Anime Ended"]
    _, tr, _ = await execute({"tags_mode": "none", "tags": ["fav"]})
    assert sorted(tr) == ["No Files Show", "Unmonitored Complete", "Wrapped Incomplete"]
    _, tr, _ = await execute({"tags_mode": "has_any", "tags": ["does-not-exist"]})
    assert tr == {}
    _, tr, _ = await execute({"tags_mode": "none", "tags": ["does-not-exist"]})
    assert len(tr) == 7


@pytest.mark.asyncio
async def test_radarr_filters_rating_plex_and_exclusions(arr_world):
    await _sync_plex(arr_world)
    arr_world.radarr.tags = [{"id": 1, "label": "4k"}, {"id": 2, "label": "classic"}]
    arr_world.radarr.root_folders.append({"id": 2, "path": "/data/movies-4k", "freeSpace": 1_000_000})
    arr_world.radarr.add_movie(101, "Alpha Movie", "alpha", has_file=True, status="released",
                               monitored=True, quality_profile=4, root_folder="/data/movies-4k", tags=[1], imdb="tt0000101")
    arr_world.radarr.add_movie(102, "Beta Movie", "beta", has_file=False, status="inCinemas",
                               monitored=True, quality_profile=1, root_folder="/data/movies", tags=[1, 2], imdb="tt0000102")
    arr_world.radarr.add_movie(103, "Gamma Movie", "gamma", has_file=False, status="announced",
                               monitored=False, quality_profile=1, root_folder="/data/movies", tags=[], imdb="tt0000103")
    arr_world.radarr.add_movie(104, "Delta Movie", "delta", has_file=True, status="released",
                               monitored=True, quality_profile=4, root_folder="/data/movies-4k", tags=[2], imdb="tt0000104")

    # Seed MDBList ratings so RatingFilter refreshes and filters downstream.
    arr_world.mdblist.ratings.update({
        "movie:101": {"imdb": (8.2, 100000)},
        "movie:104": {"imdb": (6.1, 100000)},
    })
    # Exclude Delta Movie via Radarr import list exclusion.
    arr_world.radarr.exclude(104, "Delta Movie", 2023)
    await exclusions.sync(write=False)

    flow_id = store.create("Radarr filtered", {
        "nodes": [
            {"id": "src", "type": "radarr_library", "config": {
                "status": ["released"], "files": "has_file", "quality_profile": 4, "root_folder": "/data/movies-4k/",
            }},
            {"id": "rate", "type": "rating", "config": {"metric": "imdb", "min": 7.0, "missing": "no_match"}},
            {"id": "plex", "type": "plex", "config": {}},
            {"id": "col", "type": "collection", "config": {"library": "1", "name": "Top 4K", "sync": "mirror"}},
        ],
        "edges": [
            {"source": "src", "port": "out", "target": "rate"},
            {"source": "rate", "port": "match", "target": "plex"},
            {"source": "plex", "port": "match", "target": "col"},
        ],
    })
    outcome = await engine.run(flow_id, dry_run=True)
    tr = _trace(outcome["run"], "src")
    assert tr == {
        "Alpha Movie": ("out", "(Released · Downloaded)"),
        "Delta Movie": (None, "Excluded"),
    }
    assert _trace(outcome["run"], "rate") == {"Alpha Movie": ("match", "IMDb 8.2")}
    assert _trace(outcome["run"], "plex") == {"Alpha Movie": ("match", "In Plex")}
    detail = store.run_detail(outcome["run"])
    src_node = next(n for n in detail["nodes"] if n["id"] == "src")
    assert src_node["entries"] == {"matched": 1, "uncertain": 0, "failed": 0, "excluded": 1}

    # Check missing & unmonitored filters.
    flow_missing = store.create("Radarr missing", {
        "nodes": [
            {"id": "src", "type": "radarr_library", "config": {
                "files": "missing", "monitored": "no", "tags_mode": "none", "tags": ["4k"],
            }},
            {"id": "col", "type": "collection", "config": {"library": "1", "name": "Unmonitored"}},
        ],
        "edges": [{"source": "src", "port": "out", "target": "col"}],
    })
    outcome2 = await engine.run(flow_missing, dry_run=True)
    assert _trace(outcome2["run"], "src") == {"Gamma Movie": ("out", "(Announced · Missing · Unmonitored)")}


@pytest.mark.asyncio
async def test_incomplete_source_preserves_mirror_collection(arr_world, monkeypatch):
    await _sync_plex(arr_world)
    monkeypatch.setattr(arr_client, "RETRY_DELAYS", ())
    arr_world.sonarr.add_series(3001, "Wrapped Complete", "wrapped-complete",
                                episodes=10, files=10, total_episodes=10, status="ended")
    flow_id = store.create("Complete TV Shows", {
        "nodes": [
            {"id": "src", "type": "sonarr_library", "config": {"status": ["ended"], "files": "complete"}},
            {"id": "col", "type": "collection", "config": {"library": "2", "name": "Complete TV Shows", "sync": "mirror"}},
        ],
        "edges": [{"source": "src", "port": "out", "target": "col"}],
    })

    first = await engine.run(flow_id, dry_run=False)
    assert first["outcome"] == "ok"
    created = arr_world.plex.find_collection("Complete TV Shows")
    assert created is not None and len(created["items"]) == 1

    # Sonarr 503 outage marks the source incomplete and Mirror removes nothing.
    arr_world.sonarr.down = True
    second = await engine.run(flow_id, dry_run=False)
    assert second["outcome"] == "partial"
    assert arr_world.plex.find_collection("Complete TV Shows")["items"] == created["items"]
    arr_world.sonarr.down = False

    # Unmapped TVDB ID returning None (no TmdbError) marks a partially unresolved source incomplete.
    arr_world.sonarr.add_series(999999, "Unknown To TMDB", "unknown-to-tmdb",
                                episodes=6, files=6, total_episodes=6, status="ended")
    # Also add another show already in the collection to prove Mirror does not drop resolved/missing items.
    partial_unresolved = await engine.run(flow_id, dry_run=False)
    assert partial_unresolved["outcome"] == "partial"
    partial_detail = store.run_detail(partial_unresolved["run"])
    partial_src = next(n for n in partial_detail["nodes"] if n["id"] == "src")
    assert partial_src["entries"]["failed"] == 1
    assert any("could not be matched on TMDB" in note for note in partial_detail["notes"])
    assert arr_world.plex.find_collection("Complete TV Shows")["items"] == created["items"]

    # When every selected title is unresolved (0 matched), Mirror still preserves existing items.
    arr_world.sonarr.tags = [{"id": 9, "label": "unmapped"}]
    arr_world.sonarr.titles[-1]["tags"] = [9]
    store.update(flow_id, graph={
        "nodes": [
            {"id": "src", "type": "sonarr_library", "config": {
                "status": ["ended"], "files": "complete", "tags_mode": "has_any", "tags": ["unmapped"],
            }},
            {"id": "col", "type": "collection", "config": {"library": "2", "name": "Complete TV Shows", "sync": "mirror"}},
        ],
        "edges": [{"source": "src", "port": "out", "target": "col"}],
    })
    all_unresolved = await engine.run(flow_id, dry_run=False)
    assert all_unresolved["outcome"] == "partial"
    all_detail = store.run_detail(all_unresolved["run"])
    all_src = next(n for n in all_detail["nodes"] if n["id"] == "src")
    assert all_src["entries"]["matched"] == 0 and all_src["entries"]["failed"] == 1
    assert arr_world.plex.find_collection("Complete TV Shows")["items"] == created["items"]

    # Restore filter without the unmapped tag for the TmdbError check.
    arr_world.sonarr.titles.pop()
    store.update(flow_id, graph={
        "nodes": [
            {"id": "src", "type": "sonarr_library", "config": {"status": ["ended"], "files": "complete"}},
            {"id": "col", "type": "collection", "config": {"library": "2", "name": "Complete TV Shows", "sync": "mirror"}},
        ],
        "edges": [{"source": "src", "port": "out", "target": "col"}],
    })

    # TMDB failure during resolution marks the source incomplete and Mirror removes nothing.
    async def fail_details(*args, **kwargs):
        raise tmdb.TmdbError("TMDB is not responding")

    monkeypatch.setattr(tmdb, "details", fail_details)
    arr_world.sonarr.add_series(3008, "No TMDB TVDB Only", "no-tmdb",
                                episodes=5, files=5, total_episodes=5, status="ended")
    third = await engine.run(flow_id, dry_run=False)
    assert third["outcome"] == "partial"
    assert arr_world.plex.find_collection("Complete TV Shows")["items"] == created["items"]
