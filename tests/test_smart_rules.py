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

    libs = client.post("/api/libraries/refresh").json()["libraries"]
    client.post("/api/libraries", json={"enabled": [lib["key"] for lib in libs]})
    job = run(client, "POST", "/api/setup/finish")
    assert job["status"] == "done", job
    return recent_1, recent_2, watched, old, unicode_movie


def test_smart_rule_options_and_canonical_preview(world, client):  # noqa: F811
    recent_1, recent_2, _, _, _ = _setup_movies(world, client)
    world.plex.account = "plex-owner"

    opts_res = client.get("/api/collections/smart/options")
    assert opts_res.status_code == 200, opts_res.text
    opts = opts_res.json()
    assert opts["selected_library"] == "1"
    assert [lib["key"] for lib in opts["libraries"]] == ["1"]
    assert opts["server"] == "Testserver"
    assert opts["account"] == "plex-owner"
    genre_values = [g["value"] for g in opts["genres"]]
    assert "Thriller" in genre_values and "Komödie" in genre_values
    assert opts["unsupported"]

    world.plex.collection_calls.clear()
    world.plex.hub_calls.clear()
    world.plex.smart_queries.clear()

    res = client.post("/api/collections/smart/preview", json={
        "library_key": "1",
        "rule": {
            "conditions": [
                {"field": "unplayed", "op": "is", "value": True},
                {"field": "genre", "op": "is", "value": "Thriller"},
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
    assert data["query"] == "type=1&unwatched=1&genre=Thriller&addedAt>>=-30d&sort=addedAt:desc"
    assert [item["title"] for item in data["items"]] == ["Night Run", "Silent Harbor"]
    assert [item["key"] for item in data["items"]] == [recent_1, recent_2]
    assert all(item["in_programarr"] and not item["watched"] for item in data["items"])
    # Plex received the rolling operator (httpx percent-encodes '>' per RFC 3986, leaving '!' and ':' unescaped)
    assert world.plex.smart_queries
    assert "addedAt>>=-30d" in unquote(world.plex.smart_queries[-1])
    assert "genre=Thriller" in world.plex.smart_queries[-1]
    # Strictly read-only: zero Plex collection or hub writes
    assert world.plex.collection_calls == []
    assert world.plex.hub_calls == []


def test_smart_rule_unicode_encoding_and_negation(world, client):  # noqa: F811
    _setup_movies(world, client)
    world.plex.smart_queries.clear()

    res = client.post("/api/collections/smart/preview", json={
        "library_key": "1",
        "rule": {
            "conditions": [
                {"field": "genre", "op": "is", "value": "Komödie"},
            ],
            "sort": "title_asc",
            "limit": 10,
        },
    })
    assert res.status_code == 200, res.text
    data = res.json()
    encoded = quote("Komödie", safe="")
    assert f"genre={encoded}" in data["query"]
    assert f"genre={encoded}" in world.plex.smart_queries[-1]
    assert [item["title"] for item in data["items"]] == ["Lustige Nacht"]

    res_not = client.post("/api/collections/smart/preview", json={
        "library_key": "1",
        "rule": {
            "conditions": [
                {"field": "genre", "op": "is_not", "value": "Thriller"},
                {"field": "added_at", "op": "in_last", "amount": 2, "unit": "w"},
            ],
            "sort": "title_asc",
        },
    })
    assert res_not.status_code == 200, res_not.text
    assert "genre!=Thriller" in res_not.json()["query"]
    assert "addedAt>>=-2w" in res_not.json()["query"]
    assert [item["title"] for item in res_not.json()["items"]] == ["Lustige Nacht"]


def test_smart_rule_rolling_units_and_cap_paging(world, client):  # noqa: F811
    now = int(time.time())
    for i in range(5):
        key = world.plex.add_movie(f"Thriller {i}", 2024, f"200{i}")
        world.plex.set_genres(key, "Thriller")
        world.plex.set_movie(key, addedAt=now - i * 3600)
    libs = client.post("/api/libraries/refresh").json()["libraries"]
    client.post("/api/libraries", json={"enabled": [lib["key"] for lib in libs]})
    assert run(client, "POST", "/api/setup/finish")["status"] == "done"

    # Cap 3 over 5 matches, page size 2 -> page 1 has 2 items, page 2 has 1 item, page 3 has 0 items
    page1 = client.post("/api/collections/smart/preview", json={
        "library_key": "1",
        "rule": {"conditions": [{"field": "genre", "op": "is", "value": "Thriller"}], "sort": "added_desc", "limit": 3},
        "page": 1,
        "page_size": 2,
    }).json()
    assert page1["total"] == 5 and page1["capped_total"] == 3 and page1["pages"] == 2
    assert len(page1["items"]) == 2

    page2 = client.post("/api/collections/smart/preview", json={
        "library_key": "1",
        "rule": {"conditions": [{"field": "genre", "op": "is", "value": "Thriller"}], "sort": "added_desc", "limit": 3},
        "page": 2,
        "page_size": 2,
    }).json()
    assert len(page2["items"]) == 1

    page3 = client.post("/api/collections/smart/preview", json={
        "library_key": "1",
        "rule": {"conditions": [{"field": "genre", "op": "is", "value": "Thriller"}], "sort": "added_desc", "limit": 3},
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

    # All rolling units compile cleanly
    for unit in ("d", "w", "m", "y"):
        q = smart.compile_query(smart.validate_rule({
            "conditions": [{"field": "added_at", "op": "not_in_last", "amount": 2, "unit": unit}],
            "sort": "added_asc",
        }))
        assert f"addedAt<<=-2{unit}" in q


def test_smart_rule_validation_and_library_checks(world, client):  # noqa: F811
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

    # Extra/arbitrary keys (raw query, url, token) are forbidden (422)
    for bad_payload in (
        {"library_key": "1", "query": "type=1", "rule": {"conditions": [{"field": "unplayed", "op": "is", "value": True}]}},
        {"library_key": "1", "url": "https://evil.test", "rule": {"conditions": [{"field": "unplayed", "op": "is", "value": True}]}},
        {"library_key": "1", "token": "secret", "rule": {"conditions": [{"field": "unplayed", "op": "is", "value": True}]}},
        {"library_key": "1", "rule": {"conditions": [{"field": "unplayed", "op": "is", "value": True, "extra": 1}]}},
        {"library_key": "1", "rule": {"conditions": [{"field": "director", "op": "is", "value": "Someone"}]}},
        {"library_key": "1", "rule": {"conditions": [{"field": "added_at", "op": "in_last", "amount": 30, "unit": "h"}]}},
    ):
        assert client.post("/api/collections/smart/preview", json=bad_payload).status_code == 422, bad_payload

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
