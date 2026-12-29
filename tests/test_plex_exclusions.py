"""Plex library sources respect global and synchronized Radarr/Sonarr exclusions (BUG-08)."""
from __future__ import annotations

import pytest

from app import db
from app.flows import engine, store
from app.lists import exclusions, scrape
from app.media import mdblist, normalize
from app.media import store as media_store
from app.posters import library


@pytest.fixture
def plex_world(world):
    world.fill_lists()
    scrape.reset()
    return world


def _plex_to_mdblist(library_key: str, target_id: int) -> dict:
    return {
        "nodes": [
            {"id": "plex", "type": "plex_library", "config": {"library": library_key}},
            {"id": "out", "type": "mdblist_output", "config": {"target": str(target_id), "sync": "mirror"}},
        ],
        "edges": [{"source": "plex", "port": "out", "target": "out"}],
    }


def _trace(run_id: int, node: str) -> dict[str, tuple[str | None, str]]:
    rows = db.get().query(
        "SELECT t.port, t.detail, m.title FROM flow_trace t JOIN media_cache m ON m.id=t.media_id "
        "WHERE t.run_id=? AND t.node_id=?",
        (run_id, node),
    )
    return {row["title"]: (row["port"], row["detail"]) for row in rows}


async def test_excluded_ids_batch_helper(plex_world):
    assert normalize.excluded_ids([]) == set()

    plex_world.tmdb.add_title("tv", 5011, "Show A", "2024-01-01", tvdb=9001)
    plex_world.tmdb.add_title("tv", 5012, "Show B", "2024-02-01", tvdb=9002)
    movie_a = await media_store.ensure("movie", 1001)
    movie_b = await media_store.ensure("movie", 1002)
    movie_c = await media_store.ensure("movie", 1003)
    show_a = await media_store.ensure("show", 5011)
    show_b = await media_store.ensure("show", 5012)

    database = db.get()
    database.execute("INSERT INTO exclusions (media_id, scope) VALUES (?, 'global')", (movie_a,))
    database.execute("INSERT INTO exclusions (media_id, scope) VALUES (?, 'other')", (movie_c,))
    database.execute(
        "INSERT INTO arr_exclusions (service, external_id, title, state) VALUES ('radarr', 1002, 'Steps', 'synced')"
    )
    database.execute(
        "INSERT INTO arr_exclusions (service, external_id, title, state) VALUES ('sonarr', 9001, 'Show A', 'synced')"
    )
    database.execute(
        "INSERT INTO arr_exclusions (service, external_id, title, state) VALUES ('sonarr', 9002, 'Show B', 'remove')"
    )

    assert normalize.excluded_ids([movie_a, movie_b, movie_c, show_a, show_b]) == {movie_a, movie_b, show_a}
    assert normalize.excluded_ids([movie_a, movie_c], scope="other") == {movie_c}


async def test_plex_movie_source_skips_global_and_radarr_exclusions(plex_world, monkeypatch):
    plex_world.plex.add_movie("Guarding Stars", 2026, "1001")
    plex_world.plex.add_movie("Steps", 2026, "1002")
    plex_world.plex.add_movie("Heartland", 2026, "1003")
    await plex_world.enable_libraries()
    await library.sync()

    kept_id = await media_store.ensure("movie", 1001)
    global_id = await media_store.ensure("movie", 1002)
    await media_store.ensure("movie", 1003)

    # One global exclusion and one synchronized Radarr exclusion.
    await exclusions.exclude(None, None, global_id, None)
    plex_world.radarr.exclude(1003, "Heartland", 2026)
    await exclusions.sync(write=False)

    plex_world.mdblist.static[42] = {"id": 42, "name": "Movies", "dynamic": False}
    plex_world.mdblist.lists["42"] = {"movies": [], "shows": []}
    flow_graph = _plex_to_mdblist("1", 42)
    # Include a rating filter to confirm ratings are not requested for excluded titles.
    flow_graph["nodes"].insert(1, {"id": "rate", "type": "rating", "config": {"metric": "imdb", "min": 0, "missing": "match"}})
    flow_graph["edges"] = [
        {"source": "plex", "port": "out", "target": "rate"},
        {"source": "rate", "port": "match", "target": "out"},
    ]
    refreshed: list[int] = []

    async def spy_refresh(ids: list[int]) -> int:
        refreshed.extend(ids)
        return 0

    monkeypatch.setattr(mdblist, "refresh_ratings", spy_refresh)
    flow_id = store.create("Plex movies", flow_graph)

    dry = await engine.run(flow_id, dry_run=True)
    assert dry["outcome"] == "ok"
    assert dry["mdblist"] == {"added": 1, "present": 0, "removed": 0, "failed": 0}
    assert refreshed == [kept_id]
    dry_node = store.run_detail(dry["run"])["nodes"][0]
    assert dry_node["entries"] == {"matched": 1, "uncertain": 0, "failed": 0, "excluded": 2}
    assert _trace(dry["run"], "plex") == {
        "Guarding Stars": ("out", ""),
        "Steps": (None, "Excluded"),
        "Heartland": (None, "Excluded"),
    }
    assert plex_world.mdblist.lists["42"]["movies"] == []

    store.update(flow_id, dry_run=False)
    live = await engine.run(flow_id)
    assert live["outcome"] == "ok"
    assert live["mdblist"] == {"added": 1, "present": 0, "removed": 0, "failed": 0}
    assert [row["id"] for row in plex_world.mdblist.lists["42"]["movies"]] == [1001]
    live_node = store.run_detail(live["run"])["nodes"][0]
    assert live_node["entries"] == {"matched": 1, "uncertain": 0, "failed": 0, "excluded": 2}

    # Remove both exclusions and re-run: all three movies now reach MDBList.
    await exclusions.unexclude_media(global_id)
    plex_world.radarr.exclusions = []
    await exclusions.sync(write=False)

    after = await engine.run(flow_id)
    assert after["outcome"] == "ok"
    assert after["mdblist"] == {"added": 2, "present": 1, "removed": 0, "failed": 0}
    assert sorted(row["id"] for row in plex_world.mdblist.lists["42"]["movies"]) == [1001, 1002, 1003]
    after_node = store.run_detail(after["run"])["nodes"][0]
    assert after_node["entries"] == {"matched": 3, "uncertain": 0, "failed": 0, "excluded": 0}


async def test_plex_show_source_skips_sonarr_exclusions(plex_world):
    plex_world.tmdb.add_title("tv", 5001, "Keep Show", "2024-01-01", tvdb=8001)
    plex_world.tmdb.add_title("tv", 5002, "Drop Show", "2024-02-01", tvdb=8002)
    plex_world.plex.add_show("Keep Show", 2024, "5001", "8001")
    plex_world.plex.add_show("Drop Show", 2024, "5002", "8002")
    await plex_world.enable_libraries()
    await library.sync()

    plex_world.sonarr.exclude(8002, "Drop Show", 2024)
    await exclusions.sync(write=False)

    plex_world.mdblist.static[43] = {"id": 43, "name": "Shows", "dynamic": False}
    plex_world.mdblist.lists["43"] = {"movies": [], "shows": []}
    flow_id = store.create("Plex shows", _plex_to_mdblist("2", 43))

    dry = await engine.run(flow_id, dry_run=True)
    assert dry["mdblist"] == {"added": 1, "present": 0, "removed": 0, "failed": 0}
    assert store.run_detail(dry["run"])["nodes"][0]["entries"] == {
        "matched": 1, "uncertain": 0, "failed": 0, "excluded": 1,
    }
    assert _trace(dry["run"], "plex") == {
        "Keep Show": ("out", ""),
        "Drop Show": (None, "Excluded"),
    }

    store.update(flow_id, dry_run=False)
    live = await engine.run(flow_id)
    assert [row["id"] for row in plex_world.mdblist.lists["43"]["shows"]] == [5001]
    assert live["mdblist"] == {"added": 1, "present": 0, "removed": 0, "failed": 0}

    plex_world.sonarr.exclusions = []
    await exclusions.sync(write=False)
    after = await engine.run(flow_id)
    assert sorted(row["id"] for row in plex_world.mdblist.lists["43"]["shows"]) == [5001, 5002]
    assert after["mdblist"] == {"added": 1, "present": 1, "removed": 0, "failed": 0}
