"""Tests for T06: read-only preview of native Plex smart collection rules."""
import time
from urllib.parse import quote, unquote

import pytest

from app.collections import smart
from tests.test_web import client, run  # noqa: F401 - fixtures


def _setup_movies(world, client):  # noqa: F811
    now = int(time.time())
    day = 86400
    # Matches "unwatched thrillers added in the last 30 days"
    recent_1 = world.plex.add_movie("Night Run", 2025, "1001")
    world.plex.set_genres(recent_1, "Thriller", "Drama")
    world.plex.set_movie(recent_1, addedAt=now - 2 * day)

    recent_2 = world.plex.add_movie("Silent Harbor", 2024, "1002")
    world.plex.set_genres(recent_2, "Thriller")
    world.plex.set_movie(recent_2, addedAt=now - 10 * day)

    # Watched thriller (excluded by unwatched=1)
    watched = world.plex.add_movie("Old Score", 2023, "1003")
    world.plex.set_genres(watched, "Thriller")
    world.plex.set_movie(watched, addedAt=now - 3 * day, viewCount=1)

    # Old thriller (excluded by addedAt>>=-30d)
    old = world.plex.add_movie("Cold Trail", 2020, "1004")
    world.plex.set_genres(old, "Thriller")
    world.plex.set_movie(old, addedAt=now - 60 * day)

    # Recent comedy with Unicode genre (for encoding test)
    unicode_movie = world.plex.add_movie("Lustige Nacht", 2025, "1005")
    world.plex.set_genres(unicode_movie, "Komödie")
    world.plex.set_movie(unicode_movie, addedAt=now - 1 * day)

    # Action & Adventure genre containing "&"
    adventure = world.plex.add_movie("Storm Quest", 2025, "1006")
    world.plex.set_genres(adventure, "Action & Adventure")
    world.plex.set_movie(adventure, addedAt=now - 5 * day)

    libs = client.post("/api/libraries/refresh").json()["libraries"]
    client.post("/api/libraries", json={"enabled": [lib["key"] for lib in libs]})
    job = run(client, "POST", "/api/setup/finish")
    assert job["status"] == "done", job
    return recent_1, recent_2, watched, old, unicode_movie, adventure


def _genre_option(opts: dict, label: str) -> dict:
    return next(g for g in opts["genres"] if g["label"] == label)


def test_smart_rule_options_and_canonical_preview(world, client):  # noqa: F811
    recent_1, recent_2, _, _, _, _ = _setup_movies(world, client)
    world.plex.account = "plex-owner"

    opts_res = client.get("/api/collections/smart/options")
    assert opts_res.status_code == 200, opts_res.text
    opts = opts_res.json()
    assert opts["selected_library"] == "1"
    assert [lib["key"] for lib in opts["libraries"]] == ["1"]
    assert opts["server"] == "Testserver"
    assert opts["account"] == "plex-owner"
    thriller = _genre_option(opts, "Thriller")
    komoedie = _genre_option(opts, "Komödie")
    action_adv = _genre_option(opts, "Action & Adventure")
    assert thriller["value"].isdigit() and komoedie["value"].isdigit() and action_adv["value"].isdigit()
    assert opts["unsupported"]

    world.plex.collection_calls.clear()
    world.plex.hub_calls.clear()
    world.plex.smart_queries.clear()

    res = client.post("/api/collections/smart/preview", json={
        "library_key": "1",
        "rule": {
            "conditions": [
                {"field": "unplayed", "op": "is", "value": True},
                {"field": "genre", "op": "is", "value": thriller["value"]},
                {"field": "added_at", "op": "in_last", "amount": 30, "unit": "d"},
            ],
            "sort": "added_desc",
            "limit": 25,
        },
        "page": 1,
        "page_size": 20,
    })
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["server"] == "Testserver"
    assert data["account"] == "plex-owner"
    assert data["rolling_dates"] is True
    assert data["total"] == 2 and data["capped_total"] == 2
    assert data["query"] == f"type=1&unwatched=1&genre={thriller['value']}&addedAt>>=-30d&sort=addedAt:desc"
    assert data["summary"] == "unwatched AND genre is Thriller AND added in the last 30 days"
    assert [item["title"] for item in data["items"]] == ["Night Run", "Silent Harbor"]
    assert [item["key"] for item in data["items"]] == [recent_1, recent_2]
    assert all(item["in_programarr"] and not item["watched"] for item in data["items"])
    # Plex received the rolling operator (httpx percent-encodes '>' per RFC 3986, leaving '!' and ':' unescaped)
    assert world.plex.smart_queries
    assert "addedAt>>=-30d" in unquote(world.plex.smart_queries[-1])
    assert f"genre={thriller['value']}" in world.plex.smart_queries[-1]
    # Strictly read-only: zero Plex collection or hub writes
    assert world.plex.collection_calls == []
    assert world.plex.hub_calls == []


def test_smart_rule_months_use_mon_suffix(world, client):  # noqa: F811
    now = int(time.time())
    day = 86400
    recent = world.plex.add_movie("Within Two Months", 2025, "3001")
    world.plex.set_genres(recent, "Thriller")
    world.plex.set_movie(recent, addedAt=now - 20 * day)

    older = world.plex.add_movie("Three Months Old", 2024, "3002")
    world.plex.set_genres(older, "Thriller")
    world.plex.set_movie(older, addedAt=now - 90 * day)

    libs = client.post("/api/libraries/refresh").json()["libraries"]
    client.post("/api/libraries", json={"enabled": [lib["key"] for lib in libs]})
    assert run(client, "POST", "/api/setup/finish")["status"] == "done"

    world.plex.smart_queries.clear()
    res_in = client.post("/api/collections/smart/preview", json={
        "library_key": "1",
        "rule": {
            "conditions": [{"field": "added_at", "op": "in_last", "amount": 2, "unit": "m"}],
            "sort": "added_desc",
        },
    })
    assert res_in.status_code == 200, res_in.text
    in_data = res_in.json()
    assert "addedAt>>=-2mon" in in_data["query"]
    assert "addedAt>>=-2m&" not in in_data["query"]
    assert "addedAt>>=-2mon" in unquote(world.plex.smart_queries[-1])
    assert [item["title"] for item in in_data["items"]] == ["Within Two Months"]

    world.plex.smart_queries.clear()
    res_out = client.post("/api/collections/smart/preview", json={
        "library_key": "1",
        "rule": {
            "conditions": [{"field": "added_at", "op": "not_in_last", "amount": 2, "unit": "m"}],
            "sort": "added_desc",
        },
    })
    assert res_out.status_code == 200, res_out.text
    out_data = res_out.json()
    assert "addedAt<<=-2mon" in out_data["query"]
    assert "addedAt<<=-2m&" not in out_data["query"]
    assert "addedAt<<=-2mon" in unquote(world.plex.smart_queries[-1])
    assert [item["title"] for item in out_data["items"]] == ["Three Months Old"]


def test_smart_rule_genre_round_trip_ampersand_unicode_and_negation(world, client):  # noqa: F811
    _setup_movies(world, client)
    opts = client.get("/api/collections/smart/options").json()
    action_adv = _genre_option(opts, "Action & Adventure")
    komoedie = _genre_option(opts, "Komödie")
    thriller = _genre_option(opts, "Thriller")

    # Round-trip the exact option value for "Action & Adventure"
    res_amp = client.post("/api/collections/smart/preview", json={
        "library_key": "1",
        "rule": {"conditions": [{"field": "genre", "op": "is", "value": action_adv["value"]}]},
    })
    assert res_amp.status_code == 200, res_amp.text
    assert [item["title"] for item in res_amp.json()["items"]] == ["Storm Quest"]
    assert f"genre={action_adv['value']}" in res_amp.json()["query"]
    assert res_amp.json()["summary"] == "genre is Action & Adventure"

    # Display label with "&" matching a library genre also resolves to its Plex filter key
    res_label = client.post("/api/collections/smart/preview", json={
        "library_key": "1",
        "rule": {"conditions": [{"field": "genre", "op": "is", "value": "Action & Adventure"}]},
    })
    assert res_label.status_code == 200, res_label.text
    assert [item["title"] for item in res_label.json()["items"]] == ["Storm Quest"]
    assert f"genre={action_adv['value']}" in res_label.json()["query"]

    # Round-trip Unicode genre option
    world.plex.smart_queries.clear()
    res_uni = client.post("/api/collections/smart/preview", json={
        "library_key": "1",
        "rule": {
            "conditions": [{"field": "genre", "op": "is", "value": komoedie["value"]}],
            "sort": "title_asc",
            "limit": 10,
        },
    })
    assert res_uni.status_code == 200, res_uni.text
    assert [item["title"] for item in res_uni.json()["items"]] == ["Lustige Nacht"]
    assert res_uni.json()["summary"] == "genre is Komödie"

    # Direct Unicode genre encoding still percent-encodes cleanly in compile_query
    encoded = quote("Komödie", safe="")
    q = smart.compile_query(smart.validate_rule({
        "conditions": [{"field": "genre", "op": "is", "value": "Komödie"}],
    }))
    assert f"genre={encoded}" in q

    # Negation with Thriller + rolling weeks
    res_not = client.post("/api/collections/smart/preview", json={
        "library_key": "1",
        "rule": {
            "conditions": [
                {"field": "genre", "op": "is_not", "value": thriller["value"]},
                {"field": "added_at", "op": "in_last", "amount": 2, "unit": "w"},
            ],
            "sort": "title_asc",
        },
    })
    assert res_not.status_code == 200, res_not.text
    assert f"genre!={thriller['value']}" in res_not.json()["query"]
    assert "addedAt>>=-2w" in res_not.json()["query"]
    assert [item["title"] for item in res_not.json()["items"]] == ["Lustige Nacht", "Storm Quest"]

    # Non-library genre strings containing "&" are still rejected
    for bad in ("Thriller&unwatched=0", "Action & Unknown"):
        res_bad = client.post("/api/collections/smart/preview", json={
            "library_key": "1",
            "rule": {"conditions": [{"field": "genre", "op": "is", "value": bad}]},
        })
        assert res_bad.status_code == 400, (bad, res_bad.text)


def test_smart_rule_rolling_units_cap_paging_and_missing_total(world, client):  # noqa: F811
    now = int(time.time())
    for i in range(5):
        key = world.plex.add_movie(f"Thriller {i}", 2024, f"200{i}")
        world.plex.set_genres(key, "Thriller")
        world.plex.set_movie(key, addedAt=now - i * 3600)
    libs = client.post("/api/libraries/refresh").json()["libraries"]
    client.post("/api/libraries", json={"enabled": [lib["key"] for lib in libs]})
    assert run(client, "POST", "/api/setup/finish")["status"] == "done"

    opts = client.get("/api/collections/smart/options").json()
    thriller_key = _genre_option(opts, "Thriller")["value"]

    # Cap 3 over 5 matches, page size 2 -> page 1 has 2 items, page 2 has 1 item, page 3 has 0 items
    page1 = client.post("/api/collections/smart/preview", json={
        "library_key": "1",
        "rule": {"conditions": [{"field": "genre", "op": "is", "value": thriller_key}], "sort": "added_desc", "limit": 3},
        "page": 1,
        "page_size": 2,
    }).json()
    assert page1["total"] == 5 and page1["capped_total"] == 3 and page1["pages"] == 2
    assert len(page1["items"]) == 2

    page2 = client.post("/api/collections/smart/preview", json={
        "library_key": "1",
        "rule": {"conditions": [{"field": "genre", "op": "is", "value": thriller_key}], "sort": "added_desc", "limit": 3},
        "page": 2,
        "page_size": 2,
    }).json()
    assert len(page2["items"]) == 1

    page3 = client.post("/api/collections/smart/preview", json={
        "library_key": "1",
        "rule": {"conditions": [{"field": "genre", "op": "is", "value": thriller_key}], "sort": "added_desc", "limit": 3},
        "page": 3,
        "page_size": 2,
    }).json()
    assert page3["items"] == []

    # Empty result
    empty = client.post("/api/collections/smart/preview", json={
        "library_key": "1",
        "rule": {"conditions": [{"field": "genre", "op": "is", "value": "Western"}]},
    }).json()
    assert empty["total"] == 0 and empty["capped_total"] == 0 and empty["pages"] == 1 and empty["items"] == []

    # Missing totalSize on a full page raises an explicit incomplete-result error (502)
    world.plex.omit_total_size = True
    full_no_total = client.post("/api/collections/smart/preview", json={
        "library_key": "1",
        "rule": {"conditions": [{"field": "genre", "op": "is", "value": thriller_key}], "limit": 20},
        "page": 1,
        "page_size": 2,
    })
    assert full_no_total.status_code == 502
    assert "total" in full_no_total.json()["detail"].lower()

    # Short page without totalSize still knows its exact total
    short_no_total = client.post("/api/collections/smart/preview", json={
        "library_key": "1",
        "rule": {"conditions": [{"field": "genre", "op": "is", "value": thriller_key}], "limit": 20},
        "page": 1,
        "page_size": 10,
    })
    assert short_no_total.status_code == 200, short_no_total.text
    assert short_no_total.json()["total"] == 5
    world.plex.omit_total_size = False

    # All rolling units compile with Plex suffixes (m -> mon)
    expected_suffix = {"d": "d", "w": "w", "m": "mon", "y": "y"}
    for unit, suffix in expected_suffix.items():
        q = smart.compile_query(smart.validate_rule({
            "conditions": [{"field": "added_at", "op": "not_in_last", "amount": 2, "unit": unit}],
            "sort": "added_asc",
        }))
        assert f"addedAt<<=-2{suffix}" in q


def test_smart_rule_validation_strict_types_and_library_checks(world, client):  # noqa: F811
    _setup_movies(world, client)

    # Non-movie or missing library -> 404
    assert client.post("/api/collections/smart/preview", json={
        "library_key": "2",
        "rule": {"conditions": [{"field": "unplayed", "op": "is", "value": True}]},
    }).status_code == 404
    assert client.post("/api/collections/smart/preview", json={
        "library_key": "999",
        "rule": {"conditions": [{"field": "unplayed", "op": "is", "value": True}]},
    }).status_code == 404

    # Strict type checks & extra keys are rejected before calling Plex (422)
    world.router.log.clear()
    world.plex.pages.clear()
    for bad_payload in (
        {"library_key": "1", "query": "type=1", "rule": {"conditions": [{"field": "unplayed", "op": "is", "value": True}]}},
        {"library_key": "1", "url": "https://evil.test", "rule": {"conditions": [{"field": "unplayed", "op": "is", "value": True}]}},
        {"library_key": "1", "token": "secret", "rule": {"conditions": [{"field": "unplayed", "op": "is", "value": True}]}},
        {"library_key": "1", "rule": {"conditions": [{"field": "unplayed", "op": "is", "value": True, "extra": 1}]}},
        {"library_key": "1", "rule": {"conditions": [{"field": "director", "op": "is", "value": "Someone"}]}},
        {"library_key": "1", "rule": {"conditions": [{"field": "added_at", "op": "in_last", "amount": 30, "unit": "h"}]}},
        # Boolean coerced to int / int coerced to bool must be rejected with 422 before Plex
        {"library_key": "1", "rule": {"conditions": [{"field": "added_at", "op": "in_last", "amount": True, "unit": "d"}]}},
        {"library_key": "1", "rule": {"conditions": [{"field": "unplayed", "op": "is", "value": True}], "limit": True}},
        {"library_key": "1", "page": True, "rule": {"conditions": [{"field": "unplayed", "op": "is", "value": True}]}},
        {"library_key": "1", "page_size": True, "rule": {"conditions": [{"field": "unplayed", "op": "is", "value": True}]}},
        {"library_key": "1", "rule": {"conditions": [{"field": "unplayed", "op": "is", "value": 1}]}},
    ):
        assert client.post("/api/collections/smart/preview", json=bad_payload).status_code == 422, bad_payload
    assert world.router.log == []
    assert world.plex.pages == []

    # Semantic rejections -> 400
    for bad_rule in (
        {"conditions": []},
        {"conditions": [{"field": "genre", "op": "in_last", "value": "Thriller"}]},
        {"conditions": [{"field": "genre", "op": "is", "value": "Thriller&unwatched=0"}]},
        {"conditions": [{"field": "genre", "op": "is", "value": "https://evil.test/x"}]},
        {"conditions": [{"field": "genre", "op": "is", "value": "foo?X-Plex-Token=abc"}]},
        {"conditions": [{"field": "genre", "op": "is", "value": "   "}]},
        {"conditions": [{"field": "unplayed", "op": "is_not", "value": True}]},
        {"conditions": [{"field": "unplayed", "op": "is", "value": "yes"}]},
        {"conditions": [{"field": "unplayed", "op": "is", "value": "true"}]},
        {"conditions": [{"field": "added_at", "op": "in_last", "amount": 0, "unit": "d"}]},
        {"conditions": [{"field": "added_at", "op": "in_last", "amount": 4000, "unit": "d"}]},
        {"conditions": [{"field": "unplayed", "op": "is", "value": True}], "limit": 0},
        {"conditions": [{"field": "unplayed", "op": "is", "value": True}], "limit": 501},
    ):
        res = client.post("/api/collections/smart/preview", json={"library_key": "1", "rule": bad_rule})
        assert res.status_code == 400, (bad_rule, res.text)

    # Reject unknown sort and arbitrary query strings in validator directly
    with pytest.raises(smart.SmartRuleError):
        smart.validate_rule({"conditions": [{"field": "unplayed", "op": "is", "value": True}], "sort": "evil"})


def test_smart_rule_random_sort_returns_single_sample_page(world, client):  # noqa: F811
    now = int(time.time())
    for i in range(25):
        key = world.plex.add_movie(f"Random Movie {i:02d}", 2024, f"40{i:02d}")
        world.plex.set_genres(key, "Thriller")
        world.plex.set_movie(key, addedAt=now - i * 3600)
    libs = client.post("/api/libraries/refresh").json()["libraries"]
    client.post("/api/libraries", json={"enabled": [lib["key"] for lib in libs]})
    assert run(client, "POST", "/api/setup/finish")["status"] == "done"

    payload = {
        "library_key": "1",
        "rule": {"conditions": [{"field": "unplayed", "op": "is", "value": True}], "sort": "random", "limit": 25},
        "page": 1,
        "page_size": 20,
    }
    first = client.post("/api/collections/smart/preview", json=payload)
    assert first.status_code == 200, first.text
    first_data = first.json()
    assert first_data["total"] == 25 and first_data["capped_total"] == 25
    assert first_data["pages"] == 1 and len(first_data["items"]) == 20

    # A second random preview genuinely reshuffles instead of repeating a fixed seed.
    second = client.post("/api/collections/smart/preview", json=payload)
    assert second.status_code == 200, second.text
    assert [i["key"] for i in second.json()["items"]] != [i["key"] for i in first_data["items"]]

    # Requesting page 2 with random sort is rejected before contacting Plex.
    world.router.log.clear()
    world.plex.pages.clear()
    page2 = client.post("/api/collections/smart/preview", json={**payload, "page": 2})
    assert page2.status_code == 400 and "random" in page2.json()["detail"].lower()
    assert world.router.log == []
    assert world.plex.pages == []
