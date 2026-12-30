"""Whose play state a smart collection uses: the server account's or that of whoever opens it in Plex.
All against the simulated Plex, where another viewer has watched other movies than the server's account."""
from __future__ import annotations

import pytest

from app import db
from app.flows import engine, store
from app.plex import Plex
from tests.test_collections import plex_world, trending  # noqa: F401 - fixture and helper
from tests.test_smart_collections import _genre_id, _no_static_membership_calls, _setup_library
from tests.test_web import client  # noqa: F401 - fixture


@pytest.fixture
def movies(world, client):  # noqa: F811
    """Three thrillers. The server's account has watched the first, the viewer Friend the second."""
    keys = _setup_library(world, client)
    world.plex.set_movie(keys[0], viewCount=1, lastViewedAt=1_760_000_000)
    world.plex.add_viewer("friend", keys[1])
    world.plex.collection_calls.clear()
    return keys


def _rule(client, **changes) -> dict:  # noqa: F811
    return {"conditions": [{"field": "unplayed", "op": "is", "value": True},
                           {"field": "genre", "op": "is", "value": _genre_id(client, "Thriller")}],
            "sort": "title_asc", "limit": None, **changes}


def _save(client, play_state=None, collection_id=None, title="Unwatched thrillers", **changes):  # noqa: F811
    body = {"library_key": "1", "title": title, "rule": _rule(client, **changes)}
    if play_state:
        body["play_state"] = play_state
    if collection_id is None:
        return client.post("/api/collections/smart", json=body)
    return client.put(f"/api/collections/smart/{collection_id}", json=body)


def _created(client, play_state=None) -> tuple[int, str]:  # noqa: F811
    response = _save(client, play_state)
    assert response.status_code == 200, response.text
    return response.json()["collection"]["id"], response.json()["collection"]["plex_key"]


def _saved(client) -> dict:  # noqa: F811
    rows = client.get("/api/collections/smart").json()["collections"]
    assert len(rows) == 1
    return rows[0]


def _preview(client, collection_id: int) -> dict:  # noqa: F811
    response = client.get(f"/api/collections/smart/{collection_id}/preview")
    assert response.status_code == 200, response.text
    return response.json()


async def _seen(world, key: str, viewer: str | None = None) -> list[str]:
    """What an account finds when it opens the collection in Plex. Programarr never asks as another one."""
    token = next((token for token, entry in world.plex.viewers.items() if entry["name"] == viewer), world.plex.token)
    return [row["ratingKey"] for row in await Plex("https://plex.test", token).collection_items(key)]


# -- what viewers see ----------------------------------------------------------------------------------

async def test_viewers_see_their_own_titles_in_one_collection(world, client, movies):  # noqa: F811
    by_owner, by_friend, _, by_nobody = movies
    collection_id, key = _created(client, "viewer")
    assert world.plex.collection_calls == [f"smart-create {key}", f"viewer-filter {key} 1"]
    assert await _seen(world, key) == [by_nobody, by_friend]  # by title: Old Thriller, Silent Harbor
    assert await _seen(world, key, "friend") == [by_owner, by_nobody]  # Night Run, Old Thriller

    # Watching something changes the own view only, without a save or a run in Programarr.
    world.plex.viewers["friend-token"]["plays"][by_nobody] = 1
    assert await _seen(world, key, "friend") == [by_owner]
    assert await _seen(world, key) == [by_nobody, by_friend]

    # Back to the server account: the same collection, now with the same titles for both.
    changed = _save(client, "server", collection_id)
    assert changed.status_code == 200 and changed.json()["collection"]["plex_key"] == key
    assert await _seen(world, key, "friend") == await _seen(world, key) == [by_nobody, by_friend]
    assert list(world.plex.collections) == [key]
    assert _saved(client)["id"] == collection_id
    _no_static_membership_calls(world.plex.collection_calls)


async def test_nothing_of_another_viewer_reaches_programarr(world, client, movies):  # noqa: F811
    by_owner, by_friend, _, by_nobody = movies
    world.plex.asked_by.clear()
    world.router.log.clear()
    collection_id, key = _created(client, "viewer")
    preview = _preview(client, collection_id)
    draft = client.post("/api/collections/smart/preview", json={"library_key": "1", "rule": _rule(client)}).json()
    for shown in (preview, draft):  # as the configured account sees it, also what the friend has watched
        assert [(row["key"], row["watched"]) for row in shown["items"]] == [(by_nobody, False), (by_friend, False)]
        assert (shown["account"], shown["server"]) == ("owner", "Testserver")
    assert preview["play_state"] == "viewer" and draft["play_state"] is None

    assert set(world.plex.asked_by) == {"owner"}
    asked = [entry for entry in world.router.log if "plex" in entry]
    assert asked and not [entry for entry in asked if any(
        word in entry for word in ("history", "accounts", "users", "home"))]
    kept = "\n".join(db.get().conn.iterdump())
    pages = "".join(client.get(path).text for path in (
        "/api/collections/smart", f"/api/collections/{collection_id}", "/api/collections/smart/options", "/api/events"))
    for private in ("friend", world.plex.token):
        assert private not in pages
    assert "friend" not in kept.lower().replace("friends' home", "")


# -- the choice is kept --------------------------------------------------------------------------------

def test_choice_survives_edits_reloads_and_a_restart(world, client, movies):  # noqa: F811
    collection_id, key = _created(client)
    assert world.plex.collection_calls == [f"smart-create {key}"]  # the default writes nothing more to Plex
    assert _saved(client)["play_state"] == _preview(client, collection_id)["play_state"] == "server"

    assert _save(client, "viewer", collection_id).json()["collection"]["play_state"] == "viewer"
    db.init(db.get().path)
    assert _saved(client)["play_state"] == "viewer"
    assert client.get(f"/api/collections/{collection_id}").json()["play_state"] == "viewer"

    # A new title and rule, sent without the field as by an older client, keep it.
    world.plex.collection_calls.clear()
    edited = _save(client, None, collection_id, title="Thrillers to watch", limit=5)
    assert edited.status_code == 200 and edited.json()["collection"]["play_state"] == "viewer"
    assert {f"smart-update {key}", f"title {key}"} <= set(world.plex.collection_calls)
    assert not [call for call in world.plex.collection_calls if call.startswith("viewer-filter")]
    assert world.plex.collections[key]["viewer_filter"] is True

    # The same once more changes nothing in Plex.
    world.plex.collection_calls.clear()
    again = _save(client, "viewer", collection_id, title="Thrillers to watch", limit=5)
    assert again.json()["changed"] is False and world.plex.collection_calls == []


async def test_recreation_restores_viewer_filter_and_home_visibility(world, client, movies):  # noqa: F811
    collection_id, old_key = _created(client, "viewer")
    assert client.put(f"/api/collections/{collection_id}", json={"show_home": True}).status_code == 200
    world.plex.collections.pop(old_key)
    world.plex.hub_order["1"].remove(f"custom.collection.1.{old_key}")

    # An older client omits play_state when saving the missing collection.
    response = _save(client, collection_id=collection_id)
    assert response.status_code == 200, response.text
    saved = _saved(client)
    key = saved["plex_key"]
    assert key != old_key and saved["id"] == collection_id
    assert saved["play_state"] == _preview(client, collection_id)["play_state"] == "viewer"
    assert await _seen(world, key, "friend") == [movies[0], movies[3]]
    assert world.plex.hub_flags("1", saved["title"]) == (False, True, False)


def test_a_new_rule_does_not_reset_the_choice(world, client, movies):  # noqa: F811
    collection_id, key = _created(client, "viewer")
    world.plex.viewer_filter_mode = "reset"
    world.plex.collection_calls.clear()
    assert _save(client, "viewer", collection_id, limit=5).status_code == 200
    assert world.plex.collection_calls == [f"smart-update {key}", f"viewer-filter {key} 1"]
    assert _preview(client, collection_id)["play_state"] == "viewer"


def test_choice_and_visibility_do_not_touch_each_other(world, client, movies):  # noqa: F811
    collection_id, key = _created(client)
    shown = client.put(f"/api/collections/{collection_id}", json={"show_home": True}).json()
    assert (shown["show_home"], shown["show_shared"], shown["play_state"]) == (True, False, "server")
    flags = world.plex.hub_flags("1", "Unwatched thrillers")
    assert flags == (False, True, False)

    world.plex.collection_calls.clear()
    world.plex.hub_calls.clear()
    changed = _save(client, "viewer", collection_id).json()["collection"]
    assert world.plex.collection_calls == [f"viewer-filter {key} 1"] and world.plex.hub_calls == []
    assert world.plex.hub_flags("1", "Unwatched thrillers") == flags
    assert (changed["show_recommended"], changed["show_home"], changed["show_shared"]) == (False, True, False)

    world.plex.collection_calls.clear()
    shown = client.put(f"/api/collections/{collection_id}", json={"show_shared": True}).json()
    assert shown["show_shared"] is True and shown["play_state"] == "viewer"
    assert not [call for call in world.plex.collection_calls if call.startswith("viewer-filter")]
    assert world.plex.collections[key]["viewer_filter"] is True


def test_a_change_made_in_plex_is_shown_and_corrected_on_save(world, client, movies):  # noqa: F811
    collection_id, key = _created(client, "viewer")
    for saved, value in (("viewer", 1), ("server", 0)):
        _save(client, saved, collection_id)
        world.plex.collections[key]["viewer_filter"] = not value
        world.plex.collection_calls.clear()
        assert _preview(client, collection_id)["play_state"] != saved == _saved(client)["play_state"]
        assert world.plex.collection_calls == []  # looking corrects nothing
        assert _save(client, saved, collection_id).json()["changed"] is True
        assert world.plex.collection_calls == [f"viewer-filter {key} {value}"]
        assert _preview(client, collection_id)["play_state"] == saved


# -- Plex cannot honour it -----------------------------------------------------------------------------

def test_old_server_offers_the_server_account_only(world, client, movies):  # noqa: F811
    collection_id, key = _created(client)
    options = client.get("/api/collections/smart/options").json()
    assert options["viewer_supported"] is True and options["viewer_note"] is None
    world.plex.version = "1.25.5.5492-12f6b8c83"
    options = client.get("/api/collections/smart/options").json()
    assert options["smart_supported"] is True and options["viewer_supported"] is False
    assert options["viewer_note"] == ("Plex Media Server 1.25.6 or newer is required for Current viewer "
                                      "(found 1.25.5.5492-12f6b8c83).")

    world.plex.collection_calls.clear()
    assert _save(client, "viewer", title="Other").status_code == 501
    assert _save(client, "viewer", collection_id, limit=5).status_code == 501
    assert world.plex.collection_calls == [] and _saved(client)["play_state"] == "server"
    assert _save(client, "server", collection_id, limit=5).status_code == 200


@pytest.mark.parametrize("mode, status, reason", [
    ("missing", 501, "This Plex server does not offer Current viewer for smart collections"),
    ("refused", 501, "Plex does not accept Current viewer"),
    ("ignored", 502, "Plex did not switch to Current viewer"),
])
def test_what_plex_does_not_confirm_is_not_saved(world, client, movies, mode, status, reason):  # noqa: F811
    world.plex.viewer_filter_mode = mode
    refused = _save(client, "viewer")  # a new collection: nothing stays behind
    assert refused.status_code == status and reason in refused.json()["detail"]
    assert refused.json()["detail"].endswith("; the collection was removed")
    assert world.plex.collections == {} and client.get("/api/collections/smart").json()["collections"] == []

    collection_id, key = _created(client)  # the default works with every one of them
    before, content = _saved(client), world.plex.collections[key]["content"]
    refused = _save(client, "viewer", collection_id, title="Renamed", limit=5)
    assert refused.status_code == status and reason in refused.json()["detail"]
    assert _saved(client) == before and before["play_state"] == "server" and before["error"] is None
    assert world.plex.collections[key]["title"] == "Unwatched thrillers"
    assert world.plex.collections[key]["content"] == content
    assert _preview(client, collection_id)["play_state"] == "server"


@pytest.mark.parametrize("mode, answer, reason", [
    ("missing", None, "This Plex server does not offer Current viewer"),
    ("refused", None, "Plex does not accept Current viewer"),
    ("ignored", None, "Plex did not switch to Current viewer"),
    ("ok", 500, "500"),  # no answer that says what Plex did
])
def test_a_saved_choice_that_plex_drops_is_not_claimed(world, client, movies, mode, answer, reason):  # noqa: F811
    collection_id, key = _created(client, "viewer")
    world.plex.collections[key]["viewer_filter"] = False  # changed in Plex, which now does not take it back
    world.plex.viewer_filter_mode = mode
    if answer:
        world.plex.broken[f"PUT /library/collections/{key}/prefs"] = answer
    assert _save(client, "viewer", collection_id).status_code in (501, 502)
    saved = _saved(client)
    assert saved["play_state"] == _preview(client, collection_id)["play_state"] == "server"
    assert reason in saved["error"]

    world.plex.viewer_filter_mode = "ok"
    world.plex.broken.clear()
    assert _save(client, "viewer", collection_id).status_code == 200
    assert (_saved(client)["play_state"], _saved(client)["error"]) == ("viewer", None)
    assert world.plex.collections[key]["viewer_filter"] is True


def test_a_choice_lost_with_a_new_rule_is_not_claimed(world, client, movies):  # noqa: F811
    collection_id, key = _created(client, "viewer")
    content = world.plex.collections[key]["content"]
    world.plex.viewer_filter_mode = "reset"
    world.plex.broken[f"PUT /library/collections/{key}/prefs"] = 400
    assert _save(client, "viewer", collection_id, limit=5).status_code == 501
    saved = _saved(client)
    assert saved["play_state"] == _preview(client, collection_id)["play_state"] == "server"
    assert "does not accept Current viewer" in saved["error"] and saved["smart_rule"]["limit"] is None

    # Plex has the new rule already. Saving the one shown here puts both right.
    world.plex.broken.clear()
    assert world.plex.collections[key]["content"] != content
    assert _save(client, "viewer", collection_id).status_code == 200
    assert world.plex.collections[key]["content"] == content and world.plex.collections[key]["viewer_filter"] is True
    assert (_saved(client)["play_state"], _saved(client)["error"]) == ("viewer", None)


def test_choice_is_saved_as_confirmed_when_the_rule_fails(world, client, movies):  # noqa: F811
    collection_id, key = _created(client)
    world.plex.smart_update_mode = "unsupported"
    assert _save(client, "viewer", collection_id, limit=5).status_code == 501
    saved = _saved(client)
    assert (saved["play_state"], saved["smart_rule"]["limit"]) == ("viewer", None)
    assert world.plex.collections[key]["viewer_filter"] is True


def test_an_unread_setting_is_neither_shown_nor_saved(world, client, movies):  # noqa: F811
    collection_id, key = _created(client, "viewer")
    world.plex.viewer_filter_mode = "unreadable"
    preview = _preview(client, collection_id)
    assert preview["total"] == 2 and preview["play_state"] is None
    world.plex.collection_calls.clear()
    for play_state in ("server", "viewer"):
        assert _save(client, play_state, collection_id, limit=5).status_code == 502
    assert world.plex.collection_calls == [] and _saved(client)["play_state"] == "viewer"


# -- lost answers --------------------------------------------------------------------------------------

@pytest.mark.parametrize("second, method", [("viewer", "POST"), ("server", "POST"), (None, "POST"), ("server", "PUT")])
def test_lost_answer_is_picked_up_without_a_second_collection(world, client, movies, second, method):  # noqa: F811
    world.plex.viewer_filter_mode = "drop_response"
    assert _save(client, "viewer").status_code == 502
    pending = _saved(client)
    assert pending["pending_create"] is True and pending["plex_key"] is None and "502" in pending["error"]

    db.init(db.get().path)
    # Plex has switched already. As long as it does not say so, the entry stays as it is and claims nothing.
    world.plex.viewer_filter_mode = "unreadable"
    target = pending["id"] if method == "PUT" else None
    assert _save(client, second, target).status_code == 502
    assert _saved(client) == pending

    world.plex.viewer_filter_mode = "ok"
    done = _save(client, second, target)
    assert done.status_code == 200 and done.json()["recovered"] is True, done.text
    saved, (key,) = _saved(client), world.plex.collections
    assert (saved["id"], saved["plex_key"], saved["error"]) == (pending["id"], key, None)
    wanted = second or "viewer"  # without the field, what the first try asked for
    assert saved["play_state"] == _preview(client, saved["id"])["play_state"] == wanted
    corrected = [f"viewer-filter {key} 0"] if wanted == "server" else []
    assert world.plex.collection_calls == [f"smart-create {key}", f"viewer-filter {key} 1", *corrected]


def test_picked_up_collection_claims_nothing_before_the_switch(world, client, movies):  # noqa: F811
    world.plex.add_collection("1", "Taken", [movies[0]])
    world.plex.smart_create_mode = "drop_create_response"
    assert _save(client, "viewer").status_code == 502
    pending = _saved(client)
    assert _save(client, "viewer", pending["id"], title="Taken").status_code == 409  # stops before the switch
    bound = _saved(client)
    key = bound["plex_key"]
    assert (bound["id"], bound["title"], bound["play_state"]) == (pending["id"], "Unwatched thrillers", "server")
    assert bound["error"] and world.plex.collections[key]["viewer_filter"] is False

    assert _save(client, "viewer", bound["id"]).status_code == 200
    assert (_saved(client)["play_state"], _saved(client)["error"]) == ("viewer", None)
    assert world.plex.collection_calls == [f"smart-create {key}", f"viewer-filter {key} 1"]


def test_collection_that_cannot_be_removed_is_not_lost(world, client, movies):  # noqa: F811
    world.plex.viewer_filter_mode = "refused"
    world.plex.broken["DELETE /library/collections/"] = 500
    refused = _save(client, "viewer")
    assert refused.status_code == 501 and "could not be removed" in refused.json()["detail"]
    (key,) = world.plex.collections
    pending = _saved(client)
    assert pending["pending_create"] is True and "could not be removed" in pending["error"]

    # Still refused: now in Programarr, with the server account and the reason.
    assert _save(client, "viewer").status_code == 501
    bound = _saved(client)
    assert (bound["id"], bound["plex_key"], bound["play_state"]) == (pending["id"], key, "server")
    assert "does not accept Current viewer" in bound["error"]

    assert _save(client, "server", bound["id"]).status_code == 200
    assert _saved(client)["error"] is None and list(world.plex.collections) == [key]


# -- everything else stays as it was -------------------------------------------------------------------

async def test_ordinary_collections_and_dry_runs_know_nothing_of_it(plex_world, client):  # noqa: F811
    plex, log = plex_world.plex, plex_world.router.log
    flow_id = store.create("Trending", trending())
    log.clear()
    await engine.run(flow_id)
    assert log and not [entry for entry in log if "plex.test" in entry and not entry.startswith("GET ")]
    store.update(flow_id, dry_run=False)
    await engine.run(flow_id)
    (row,) = client.get("/api/collections").json()["collections"]
    assert row["smart"] is False and row["play_state"] is None
    assert plex.collections[row["plex_key"]]["items"] and plex.collections[row["plex_key"]]["viewer_filter"] is False
    assert not [call for call in plex.collection_calls if call.startswith("viewer-filter")]
    assert not [entry for entry in log if entry == f"GET plex.test/library/collections/{row['plex_key']}"]


def test_previews_and_refused_input_write_nothing(world, client, movies):  # noqa: F811
    collection_id, _ = _created(client, "viewer")
    rule = _rule(client)
    world.router.log.clear()
    _preview(client, collection_id)
    client.post("/api/collections/smart/preview", json={"library_key": "1", "rule": rule})
    client.get("/api/collections/smart/options")
    assert world.router.log and not [entry for entry in world.router.log if not entry.startswith("GET ")]
    assert _save(client, "friend").status_code == 422
    assert _save(client, "friend", collection_id).status_code == 422


@pytest.mark.parametrize("setting, expected", [
    ({"value": "1", "enumValues": "0:Admin|1:Viewer"}, True),
    ({"value": 1, "enumValues": "0:Admin|1:Viewer"}, True),
    ({"value": True}, True),  # a plain switch
    ({"value": "false"}, False),
    ({"value": "0", "enumValues": "0:Admin|1:Viewer"}, False),
    ({"enumValues": "0|1"}, False),  # nothing chosen yet
    ({"value": "0", "enumValues": "0:Admin"}, None),  # there is no other value to choose
    (None, None),
])
async def test_reading_the_setting(world, monkeypatch, setting, expected):
    asked = []

    async def answer(_self, path, params=None, **_):
        asked.append((path, params))
        rows = [{"id": "collectionSort", "value": "1"}]
        rows += [{"id": "collectionFilterBasedOnUser", **setting}] if setting is not None else []
        return {"Metadata": [{"ratingKey": "9", "Preferences": {"Setting": rows}}]}

    monkeypatch.setattr(Plex, "_get", answer)
    assert await Plex.from_settings().viewer_filter("9") is expected
    assert asked == [("/library/collections/9", {"includePreferences": 1})]


async def test_answers_without_settings_offer_nothing(world, monkeypatch):
    for data in ({}, {"Metadata": []}, {"Metadata": [{"ratingKey": "9"}]}, {"Metadata": [{"Preferences": []}]},
                 {"Metadata": [{"Preferences": {"Setting": None}}]}):
        async def answer(*_args, _data=data, **_kwargs):
            return _data

        monkeypatch.setattr(Plex, "_get", answer)
        assert await Plex.from_settings().viewer_filter("9") is None
