"""Playlist media selection against simulated, synced Plex libraries."""
from __future__ import annotations

import pytest

from app import db
from app.flows import playlist_media
from app.flows.nodes import PlexItem, Title
from app.media import store
from app.plex import Plex, PlexError
from app.posters import library


def _title(rank: int, kind: str, name: str, tmdb_id: int, **extra) -> Title:
    mid = store.save_details(kind, {"id": tmdb_id, "title": name, "name": name, **extra})
    return Title(mid, store.get(mid), rank)


@pytest.fixture
async def mixed(world):
    a = world.plex.add_movie("A", 2024, "101")
    b = world.plex.add_show("B", 2025, "102", "202", seasons=[1])
    c = world.plex.add_movie("C", 2026, "103")
    await world.enable_libraries()
    await library.sync()
    titles = [_title(1, "movie", "A", 101), _title(2, "show", "B", 102, external_ids={"tvdb_id": 202}),
              _title(3, "movie", "C", 103)]
    world.router.log.clear()
    world.plex.details.clear()
    return titles, a, b, c


async def _plan(titles: list[Title], **config) -> playlist_media.Resolution:
    return await playlist_media.resolve(Plex.from_settings(), titles,
                                        {"library_keys": ["1", "2"], "show_mode": "all", **config})


async def test_mixed_playlist_expands_shows_in_rank_order_and_caps_after_expansion(world, mixed):
    titles, a, b, c = mixed
    first, second = world.plex.episodes
    world.plex.episodes = dict(reversed(world.plex.episodes.items()))
    plan = await _plan([titles[2], titles[1], titles[1], titles[0]])
    assert not plan.incomplete and not plan.skipped
    assert [row["key"] for row in plan.items] == [a, first, second, c]
    assert [row["title"] for row in plan.items] == ["A", "B S01E01", "B S01E02", "C"]
    assert [row["kind"] for row in plan.items] == ["movie", "episode", "episode", "movie"]
    assert len(world.plex.details) == 2 and world.plex.details[-1] == [second, first]
    assert world.router.log.count(f"GET plex.test/library/metadata/{b}/allLeaves") == 1
    capped = await _plan(titles, max_items=2)
    assert capped.items == plan.items[:2]
    assert "B: 1 more episode over the limit of 2" in capped.skipped
    assert capped.reasons[titles[2].media_id] == "Over the limit of 2"
    assert all(entry.startswith("GET ") for entry in world.router.log)


async def test_pilot_means_s01e01_without_substitution(world, mixed):
    titles, a, b, c = mixed
    first, second = world.plex.episodes
    world.plex.add_season(b, 0, episodes=1)
    plan = await _plan(titles, show_mode="pilot", include_specials=True)
    assert [row["key"] for row in plan.items] == [a, first, c]
    del world.plex.episodes[first]
    plan = await _plan(titles, show_mode="pilot")
    assert [row["key"] for row in plan.items] == [a, c]
    assert plan.skipped == ["B: Pilot S01E01 missing"]
    plan = await _plan(titles)
    assert [row["key"] for row in plan.items] == [a, second, c]
    world.plex.add_season(b, 10, episodes=1)
    world.plex.add_season(b, 2, episodes=1)
    plan = await _plan(titles, include_specials=True)
    assert [row["title"] for row in plan.items] == ["A", "B S00E01", "B S01E02", "B S02E01", "B S10E01", "C"]


async def test_library_priority_picks_one_copy_per_episode_and_fills_gaps(world, mixed):
    titles, a, b, c = mixed
    first, second = world.plex.episodes
    world.plex.sections["3"] = {**world.plex.sections["2"], "title": "More TV"}
    extra = world.plex.add_show("Other B", 2025, "102", seasons=[])
    world.plex.items[extra]["section"] = "3"
    world.plex.add_season(extra, 1, episodes=1)
    alternate = next(k for k, row in world.plex.episodes.items() if row["show"] == extra)
    await world.enable_libraries()
    await library.sync()
    preferred = await _plan(titles, library_keys=["1", "3", "2"])
    assert [row["key"] for row in preferred.items] == [a, alternate, second, c]
    other = await _plan(titles, library_keys=["2", "3", "1"])
    assert [row["key"] for row in other.items] == [a, first, second, c]


async def test_movie_only_uses_picked_copy_and_library_priority(world, mixed):
    titles, a, b, c = mixed
    world.plex.add_movie_library("3", "Other", "other")
    second = world.plex.add_movie("Edition", 2024, "101")
    third = world.plex.add_movie("More A", 2024, "101", section="3")
    await world.enable_libraries()
    await library.sync()
    world.router.log.clear()
    titles[0].picked = frozenset({second})
    plan = await playlist_media.resolve(Plex.from_settings(), titles, {"library_keys": ["1"]})
    assert [row["key"] for row in plan.items] == [second, c]
    assert plan.skipped == ["B: Not in the selected libraries"]
    plan = await _plan(titles, library_keys=["3", "1"])
    assert [row["key"] for row in plan.items] == [third, c]
    assert not any("allLeaves" in entry for entry in world.router.log)


async def test_exclusions_and_missing_titles_do_not_consume_limit(world, mixed):
    titles, a, b, c = mixed
    db.get().execute("INSERT INTO exclusions(media_id,scope) VALUES (?, 'global')", (titles[0].media_id,))
    db.get().execute("INSERT INTO arr_exclusions(service,external_id,state) VALUES ('sonarr',202,'synced')")
    absent = _title(1, "movie", "Missing", 104)
    plan = await _plan([*titles, absent], max_items=1)
    assert not plan.incomplete
    assert [row["key"] for row in plan.items] == [c]
    assert plan.reasons == {titles[0].media_id: "Excluded", titles[1].media_id: "Excluded",
                            absent.media_id: "Not in the selected libraries"}
    assert world.plex.details == [[c]]


@pytest.mark.parametrize("details", ["playable", "unavailable", "no media", "wrong episode", "wrong guid"])
async def test_missing_file_evidence_uses_batched_episode_details(world, mixed, monkeypatch, details):
    titles, a, b, c = mixed
    first, second = world.plex.episodes
    get = Plex._get
    batches = []

    async def without_media(self, path, params=None, **kwargs):
        if path == f"/library/metadata/{first},{second}":
            batches.append(path)
            rows = (await get(self, f"/library/metadata/{b}/allLeaves"))["Metadata"]
            if details == "unavailable":
                rows[0]["Media"][0]["Part"][0]["exists"] = False
            if details == "no media":
                rows[0].pop("Media")
            if details == "wrong episode":
                rows[0]["index"] = 5
            if details == "wrong guid":
                rows[0]["guid"] = "plex://episode/changed"
            return {"Metadata": rows}
        data = await get(self, path, params, **kwargs)
        if path.endswith("/allLeaves"):
            data["Metadata"][0].pop("Media")
            data["Metadata"][0]["guid"] = "plex://episode/first"
            data["Metadata"][1]["Media"] = [{"videoResolution": "1080"}]
        return data

    monkeypatch.setattr(Plex, "_get", without_media)
    plan = await _plan(titles)
    assert len(batches) == 1
    if details in ("no media", "wrong episode", "wrong guid"):
        assert plan.incomplete and not plan.items and plan.skipped
    else:
        assert not plan.incomplete
        expected = [a, first, second, c] if details == "playable" else [a, second, c]
        assert [row["key"] for row in plan.items] == expected
    assert "file" not in str(plan.items)


async def test_episode_guid_dedup_across_pages_and_multiple_file_versions(world, mixed, monkeypatch):
    titles, a, b, c = mixed
    first, second = world.plex.episodes
    get = Plex._get

    async def paged(self, path, params=None, **kwargs):
        data = await get(self, path, params, **kwargs)
        if not path.endswith("/allLeaves"):
            return data
        position = params["X-Plex-Container-Start"]
        row = data["Metadata"][position]
        row["guid"] = "plex://episode/same"
        row["Media"].insert(0, {"Part": [{"id": 1}, {"id": 2, "accessible": "0"}]})
        return {"Metadata": [row], "totalSize": 2}

    monkeypatch.setattr(Plex, "_get", paged)
    plan = await _plan(titles)
    assert not plan.incomplete
    assert [row["key"] for row in plan.items] == [a, first, c]


@pytest.mark.parametrize("fault", ["server", "missing", "duplicate", "wrong type", "wrong show", "bad number", "movie"])
async def test_bad_episode_page_freezes_the_entire_playlist(world, mixed, monkeypatch, fault):
    titles, a, b, c = mixed
    get = Plex._get
    requests = []

    async def paged(self, path, params=None, **kwargs):
        data = await get(self, path, params, **kwargs)
        if not path.endswith("/allLeaves"):
            return data
        start = params["X-Plex-Container-Start"]
        requests.append((start, params["X-Plex-Container-Size"]))
        rows = data["Metadata"]
        if start == 0:
            return {"Metadata": rows[:1], "totalSize": 2}
        if fault == "server":
            raise PlexError("Plex returned 502")
        if fault == "missing":
            return {"Metadata": [], "totalSize": 2}
        changed = {"duplicate": rows[0], "wrong type": {"type": "show", "ratingKey": b}, "movie": {"ratingKey": c},
                   "wrong show": {"grandparentRatingKey": "999"}, "bad number": {"parentIndex": "bad"}}[fault]
        return {"Metadata": [{**rows[1], **changed}], "totalSize": 2}

    monkeypatch.setattr(Plex, "_get", paged)
    plan = await _plan(titles)
    assert requests == [(0, playlist_media._PAGE), (1, playlist_media._PAGE)]
    assert plan.incomplete and plan.skipped and not plan.items
    assert plan.skipped[-1].startswith("B: ")


@pytest.mark.parametrize("field", ["parentIndex", "index"])
@pytest.mark.parametrize("mode", ["pilot", "all"])
async def test_missing_episode_number_only_skips_that_episode(world, mixed, field, mode):
    titles, a, b, c = mixed
    first, second = world.plex.episodes
    world.plex.episodes[second][field] = None
    plan = await _plan(titles, show_mode=mode)
    assert not plan.incomplete and [row["key"] for row in plan.items] == [a, first, c]
    assert plan.skipped == ["B: 1 episode without a number"]


async def test_matching_tmdb_id_and_conflicting_secondary_ids(world, mixed):
    titles, a, b, c = mixed
    titles[0] = _title(1, "movie", "A", 101, external_ids={"imdb_id": "tt1111111"})
    world.plex.items[a]["guids"].append({"id": "imdb://tt2222222"})
    world.plex.items[b]["guids"] = [{"id": "tmdb://102"}, {"id": "tvdb://222"}]
    plan = await _plan(titles)
    assert not plan.incomplete and [row["key"] for row in plan.items] == [a, *world.plex.episodes, c]
    world.plex.items[a]["guids"] = [{"id": "tmdb://999"}]
    plan = await _plan(titles)
    assert plan.incomplete and "A: Plex playlist title identity changed" in plan.skipped[-1]


async def test_shared_key_goes_to_the_better_ranked_match(world, mixed):
    titles, a, b, c = mixed
    alternate = _title(4, "show", "Other", 999, external_ids={"tvdb_id": 202})
    plan = await _plan([alternate, *titles])
    assert [row["title"] for row in plan.items] == ["A", "B S01E01", "B S01E02", "C"]
    assert plan.skipped == ["Other: Same Plex item as a higher-ranked title"]


async def test_checks_movie_and_episode_files_even_when_listing_has_paths(world, mixed):
    titles, a, b, c = mixed
    first, second = world.plex.episodes
    world.plex.items[a]["exists"] = False
    world.plex.episodes[first]["accessible"] = False
    plan = await _plan(titles)
    assert [row["key"] for row in plan.items] == [second, c]
    assert plan.skipped == ["A: No available movie file"]


async def test_unexpected_media_error_logs_trace_without_response_data(world, mixed, monkeypatch, caplog):
    def fail(_row):
        raise TypeError("private response data")

    monkeypatch.setattr(playlist_media, "_available", fail)
    plan = await _plan(mixed[0])
    assert plan.incomplete and not plan.items
    assert "Invalid Plex playlist media details" in caplog.text and "TypeError" in caplog.text
    assert "private response data" not in str(plan.skipped)
    assert "resolve:" in caplog.text and "fail:" in caplog.text and "private response data" not in caplog.text


@pytest.mark.parametrize("fault", ["disabled", "unsynced", "lost key", "changed identity", "missing id", "lost match",
                                   "deleted cache", "changed cache"])
async def test_stale_matches_do_not_turn_into_a_complete_empty_playlist(world, mixed, fault):
    titles, a, b, c = mixed
    if fault == "disabled":
        db.get().execute("UPDATE libraries SET enabled=0 WHERE key='1'")
    elif fault == "unsynced":
        db.get().execute("UPDATE libraries SET baseline_at=NULL WHERE key='1'")
    elif fault == "lost key":
        del world.plex.items[a]
    elif fault == "changed identity":
        world.plex.items[a]["guids"] = [{"id": "tmdb://555"}]
    elif fault == "missing id":
        titles[0].media["tmdb_id"] = None
    elif fault == "deleted cache":
        db.get().execute("DELETE FROM media_cache WHERE id=?", (titles[0].media_id,))
    elif fault == "changed cache":
        db.get().execute("UPDATE media_cache SET tmdb_id=555 WHERE id=?", (titles[0].media_id,))
    else:
        titles[0].copies = (PlexItem("1", a),)
        db.get().execute("UPDATE items SET tmdb_id=NULL WHERE key=?", (a,))
    plan = await _plan(titles[:1])
    assert plan.incomplete and plan.skipped and not plan.items


async def test_all_matched_files_inaccessible_marks_resolution_incomplete(world, mixed):
    titles, a, b, c = mixed
    first, second = world.plex.episodes

    # Single movie whose file is inaccessible freezes the playlist.
    world.plex.items[a]["exists"] = False
    single_movie = await _plan(titles[:1])
    assert single_movie.incomplete and not single_movie.items
    assert single_movie.skipped[-1] == "All matched playlist files are inaccessible in Plex"

    # Show where all matched episodes are inaccessible freezes the playlist.
    world.plex.episodes[first]["accessible"] = False
    world.plex.episodes[second]["accessible"] = False
    all_show = await _plan([titles[1]])
    assert all_show.incomplete and not all_show.items
    assert all_show.skipped[-1] == "All matched playlist files are inaccessible in Plex"

    # All three matched titles inaccessible freezes the playlist.
    world.plex.items[c]["exists"] = False
    all_three = await _plan(titles)
    assert all_three.incomplete and not all_three.items
    assert all_three.skipped[-1] == "All matched playlist files are inaccessible in Plex"

    # Missing pilot S01E01 (deleted, not inaccessible) stays a complete skip.
    del world.plex.episodes[first]
    world.plex.episodes[second]["accessible"] = True
    missing_pilot = await _plan([titles[1]], show_mode="pilot")
    assert not missing_pilot.incomplete and not missing_pilot.items
    assert missing_pilot.skipped == ["B: Pilot S01E01 missing"]
