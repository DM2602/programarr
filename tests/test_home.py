"""Home and Recommended (phase 4b): order, rotation, where rows are shown, dates and weekdays, and the
collections that come first in the library's Collections tab."""
import random
from datetime import date, datetime

from app import db
from app.collections import home, sync
from app.collections import store as collections
from app.flows import engine, store
from tests.test_collections import month, plex_world, trending  # noqa: F401 - fixture
from tests.test_web import client  # noqa: F401 - fixture

BUILTIN = ["Recently Released Movies", "Recently Added Movies", "Top Movies in (Genre)", "Movies by Actor or Director"]


async def live_collection(name: str, **flags) -> dict:
    """A live flow with one collection, shown under Recommended and on Home unless flags say otherwise."""
    flow_id = store.create(name, trending({"name": name}))
    store.update(flow_id, dry_run=False)
    collection = collections.for_node(flow_id, "col")
    collections.update(collection["id"], {"show_recommended": 1, "show_home": 1, **flags})
    await engine.run(flow_id)
    return collections.get(collection["id"])


def row_of(collection: dict) -> str:
    return f"custom.collection.1.{collection['plex_key']}"


def at(year: int, month_: int, day: int) -> float:
    return datetime(year, month_, day, 12).timestamp()  # noqa: DTZ001 - container time, as the scheduler


# -- order ----------------------------------------------------------------------------------------------------

def moved(order: list[str], moves: list[tuple[str, str]]) -> list[str]:
    """What Plex does with the moves: each row right behind the other."""
    result = order[:]
    for identifier, after in moves:
        result.remove(identifier)
        result.insert(result.index(after) + 1, identifier)
    return result


def test_target_order_and_moves():
    current = ["first", "a", "b", "c", "d"]
    # Rows the saved order lacks stay behind the row they follow now.
    assert home.target_order(current, ["c", "first", "a"]) == ["c", "d", "first", "a", "b"]
    assert home.target_order(current, ["gone", "d", "b"]) == ["first", "a", "d", "b", "c"]
    assert home.target_order([], ["a"]) == []
    # As few moves as possible, each behind another row, never to the front: for a new first row, the rows
    # before it move behind it.
    assert home.plan_moves(current, ["first", "d", "a", "b", "c"]) == [("d", "first")]
    assert home.plan_moves(current, ["b", "first", "a", "c", "d"]) == [("first", "b"), ("a", "first")]
    assert home.plan_moves(current, ["c", "d", "first", "a", "b"]) == [("first", "d"), ("a", "first"), ("b", "a")]
    assert home.plan_moves(current, current) == []
    shuffle = random.Random(7)
    for _ in range(200):
        target = current[:]
        shuffle.shuffle(target)
        moves = home.plan_moves(current, target)
        assert moved(current, moves) == target and all(after for _, after in moves)
        assert current.index(target[0]) <= len(moves) < len(current)  # the rows before the new first one move
    # Rows on Home in a new order among themselves: the other rows keep their places.
    assert home.fill_slots(["a", "x", "b", "y", "c"], ["c", "a", "gone", "b"]) == ["c", "x", "a", "y", "b"]


async def test_order_kept_in_plex(plex_world):  # noqa: F811
    world = plex_world
    trend = await live_collection("Trending")
    popular = await live_collection("Popular")
    assert world.plex.hubs("1") == BUILTIN + ["Trending", "Popular"]  # Plex adds new rows at the end

    # Popular right behind Recently Released: one move.
    order = ["hub:movie.recentlyreleased", f"collection:{popular['id']}", "hub:movie.recentlyadded", "hub:movie.genre",
             "hub:movie.by.actor.or.director", f"collection:{trend['id']}"]
    home.save("1", order, set())
    result = await home.apply("1")
    assert result == {"ok": True, "moves": 1, "message": None}
    assert world.plex.hub_calls == [f"move {row_of(popular)} after movie.recentlyreleased"]
    assert world.plex.hubs("1") == ["Recently Released Movies", "Popular", "Recently Added Movies",
                                    "Top Movies in (Genre)", "Movies by Actor or Director", "Trending"]
    assert (await home.apply("1"))["moves"] == 0
    assert home.settings_of("1")["applied_at"] and home.settings_of("1")["error"] is None

    # Popular first: nothing goes to the front, the row before it moves behind it.
    home.save("1", [order[1], order[0], *order[2:]], set())
    assert (await home.apply("1"))["moves"] == 1
    assert world.plex.hub_calls[-1] == f"move movie.recentlyreleased after {row_of(popular)}"
    assert world.plex.hubs("1")[:3] == ["Popular", "Recently Released Movies", "Recently Added Movies"]

    # Trending second: deleted in Plex, made again under a new key by the next run, back in its place.
    home.save("1", ["hub:movie.recentlyreleased", f"collection:{trend['id']}", f"collection:{popular['id']}",
                    *order[2:5]], set())
    await home.apply("1")
    assert world.plex.hubs("1")[:3] == ["Recently Released Movies", "Trending", "Popular"]
    world.plex.collections.pop(trend["plex_key"])
    world.plex.hub_order["1"].remove(row_of(trend))
    await engine.run(trend["flow_id"])
    again = collections.get(trend["id"])
    assert again["plex_key"] != trend["plex_key"]
    assert world.plex.hubs("1")[:3] == ["Recently Released Movies", "Trending", "Popular"]
    assert not any(call.endswith(" first") for call in world.plex.hub_calls)


async def test_rotation(plex_world, monkeypatch):  # noqa: F811
    world = plex_world
    trend = await live_collection("Trending")
    popular = await live_collection("Popular")
    kids = await live_collection("Kids")
    quiet = await live_collection("Quiet", show_recommended=0, show_home=0)  # shown nowhere: stays
    assert quiet["plex_key"] and row_of(quiet) not in world.plex.hub_order["1"]
    collections.update(quiet["id"], {"show_recommended": 1})
    await sync.apply_visibility(quiet["id"])
    collections.update(quiet["id"], {"show_recommended": 0})
    await sync.apply_visibility(quiet["id"])  # listed in Plex now, but hidden
    assert world.plex.hubs("1") == BUILTIN + ["Trending", "Popular", "Kids", "Quiet"]

    monkeypatch.setattr(home.random, "shuffle", lambda rows: rows.reverse())
    # Nothing saved yet: Plex' own rows keep their place, the collections rotate.
    result = await home.rotate("1", now=at(2026, 12, 1))
    assert result["rotated"] == 3
    assert world.plex.hubs("1") == BUILTIN + ["Kids", "Popular", "Trending", "Quiet"]
    rows = home.stored("1")
    assert [row["entry"] for row in rows][4:] == [f"collection:{kids['id']}", f"collection:{popular['id']}",
                                                  f"collection:{trend['id']}", f"collection:{quiet['id']}"]
    assert [bool(row["pinned"]) for row in rows] == [True] * 4 + [False] * 4

    # Pinned rows keep their place; a reversal that changes nothing moves the rows by one instead.
    pinned = {"hub:movie.recentlyreleased", "hub:movie.recentlyadded", f"collection:{popular['id']}"}
    home.save("1", [row["entry"] for row in rows], pinned)
    monkeypatch.setattr(home.random, "shuffle", lambda rows: None)
    await home.rotate("1")
    assert world.plex.hubs("1") == ["Recently Released Movies", "Recently Added Movies",
                                    "Movies by Actor or Director", "Kids", "Trending", "Popular",
                                    "Top Movies in (Genre)", "Quiet"]

    # Nothing pinned: the first row rotates too, without a row going to the front.
    world.plex.hub_calls.clear()
    monkeypatch.setattr(home.random, "shuffle", lambda rows: rows.reverse())
    home.save("1", [row["entry"] for row in home.stored("1")], set())
    await home.rotate("1")
    assert world.plex.hubs("1") == ["Top Movies in (Genre)", "Popular", "Trending", "Kids",
                                    "Movies by Actor or Director", "Recently Added Movies", "Recently Released Movies",
                                    "Quiet"]
    assert world.plex.hub_calls and all(" after " in call for call in world.plex.hub_calls)

    # On a schedule like a flow's.
    home.set_rotation("1", "every:1d", now=at(2026, 12, 1))
    assert home.settings_of("1")["next_rotation_at"] == int(at(2026, 12, 1)) + 86400
    assert home.rotations_due(at(2026, 12, 1) + 3600) == []
    assert home.rotations_due(at(2026, 12, 2) + 1) == ["1"]
    db.get().execute("UPDATE hub_libraries SET next_rotation_at=1")
    result = await home.rotate_due()
    assert result["ok"] is True and result["message"] == "Order rotated in 1 library"
    assert home.settings_of("1")["next_rotation_at"] > at(2026, 12, 1)
    home.forget("1")
    assert home.stored("1") == [] and home.settings_of("1")["rotation"] is None


async def test_where_rows_are_shown(plex_world):  # noqa: F811
    world = plex_world
    trend = await live_collection("Trending")
    await home.set_visibility("1", "hub:movie.genre", False, True, False)
    assert world.plex.hub_flags("1", "Top Movies in (Genre)") == (False, True, False)
    await home.set_visibility("1", f"collection:{trend['id']}", True, True, True)
    assert world.plex.hub_flags("1", "Trending") == (True, True, True)
    assert collections.get(trend["id"])["show_shared"] == 1
    # Another collection Plex shows nowhere yet: added to Manage Recommendations, then where the order says.
    grinch = next(key for key, item in world.plex.items.items() if item["title"] == "The Grinch")
    kometa = world.plex.add_collection("1", "Kometa Christmas", [grinch])
    home.save("1", ["hub:movie.recentlyreleased", f"hub:custom.collection.1.{kometa}", "hub:movie.recentlyadded",
                    "hub:movie.genre", "hub:movie.by.actor.or.director", f"collection:{trend['id']}"], set())
    await home.set_visibility("1", f"hub:custom.collection.1.{kometa}", False, True, False)
    assert world.plex.hubs("1")[:2] == ["Recently Released Movies", "Kometa Christmas"]
    assert world.plex.hub_flags("1", "Kometa Christmas") == (False, True, False)


# -- dates and weekdays --------------------------------------------------------------------------------------

def test_dates_and_weekdays():
    christmas = [("12-15", "01-06")]  # over the turn of the year
    assert collections.active_on(christmas, [], date(2026, 12, 20))
    assert collections.active_on(christmas, [], date(2027, 1, 6))
    assert not collections.active_on(christmas, [], date(2027, 1, 7))
    weekend = [6, 7]
    assert collections.active_on([], weekend, date(2026, 12, 5))  # a Saturday
    assert not collections.active_on([], weekend, date(2026, 12, 7))
    assert not collections.active_on([("10-01", "10-31")], weekend, date(2026, 10, 7))
    assert collections.active_on([("10-01", "10-31")], weekend, date(2026, 10, 10))
    assert collections.active_on([], [], date(2026, 6, 1))
    row = {"active_dates": '[["12-01", "12-26"]]', "active_days": None}
    assert home.next_change(row, date(2026, 11, 15)) == date(2026, 12, 1)
    assert home.next_change(row, date(2026, 12, 3)) == date(2026, 12, 27)
    assert home.next_change({"active_dates": None, "active_days": None}, date(2026, 12, 3)) is None


async def test_collections_hidden_out_of_their_dates(plex_world):  # noqa: F811
    world = plex_world
    trend = await live_collection("Trending")
    assert world.plex.hub_flags("1", "Trending") == (True, True, False)
    collections.update(trend["id"], {"active_dates": '[["12-01", "12-26"]]'})
    assert home.check_schedules(at(2026, 11, 15)) == [trend["id"]]
    result = await home.apply_schedules([trend["id"]])
    assert result == {"ok": True, "failed": 0, "message": "0 shown, 1 hidden by their dates"}
    assert world.plex.hub_flags("1", "Trending") == (False, False, False)
    assert collections.get(trend["id"])["show_home"] == 1  # the flags stay for when its dates come
    assert home.check_schedules(at(2026, 11, 16)) == []
    await sync.push(trend["id"])  # a run in between keeps it hidden
    assert world.plex.hub_flags("1", "Trending") == (False, False, False)
    assert home.check_schedules(at(2026, 12, 1)) == [trend["id"]]
    world.plex.broken["GET /hubs/sections/"] = 500  # Plex refuses: the result and the log say so
    result = await home.apply_schedules([trend["id"]])
    assert not result["ok"] and result["failed"] == 1 and "Trending" in result["message"]
    assert db.get().scalar("SELECT COUNT(*) FROM events WHERE level='error' AND message LIKE 'Show or hide by date: Trending%'") == 1
    world.plex.broken.clear()
    assert home.check_schedules(at(2026, 12, 1)) == [trend["id"]]  # tried again with the next check
    await home.apply_schedules([trend["id"]])
    assert world.plex.hub_flags("1", "Trending") == (True, True, False)
    # Flags that did not reach Plex are sent again at the next check.
    db.get().execute("UPDATE collections SET visibility_applied='0,0,0' WHERE id=?", (trend["id"],))
    assert home.check_schedules(at(2026, 12, 2)) == [trend["id"]]


# -- the Collections tab ---------------------------------------------------------------------------------------

async def test_featured_collections_first(plex_world):  # noqa: F811
    world = plex_world
    trend = await live_collection("Trending")
    popular = await live_collection("Popular")
    home.save_featured("1", [popular["id"], trend["id"]])
    assert await home.apply_featured("1") == 2
    assert world.plex.collections[popular["plex_key"]]["titleSort"] == "!01 Popular"
    assert world.plex.collections[trend["plex_key"]]["titleSort"] == "!02 Trending"
    assert "titleSort" in world.plex.collections[trend["plex_key"]]["locked"]
    home.save_featured("1", [trend["id"]])
    assert await home.apply_featured("1") == 2
    assert world.plex.collections[trend["plex_key"]]["titleSort"] == "!01 Trending"
    assert world.plex.collections[popular["plex_key"]]["titleSort"] == "Popular"  # Plex' own again
    assert "titleSort" not in world.plex.collections[popular["plex_key"]]["locked"]
    assert collections.get(popular["id"])["sort_title"] is None
    calls = len(world.plex.collection_calls)
    await sync.push(trend["id"])
    assert not any(call.startswith("sort-title") for call in world.plex.collection_calls[calls:])


# -- API -------------------------------------------------------------------------------------------------------

async def test_api(plex_world, client):  # noqa: F811
    world = plex_world
    trend = await live_collection("Trending")
    grinch = next(key for key, item in world.plex.items.items() if item["title"] == "The Grinch")
    world.plex.add_collection("1", "Der Grinch Filmreihe", [grinch], automatic=True)
    assert [(lib["key"], lib["title"], lib["saved"]) for lib in client.get("/api/home").json()["libraries"]] == [
        ("1", "Filme", False), ("2", "Serien", False)]
    view = client.get("/api/home/1").json()
    assert [(row["title"], row["kind"], row["pinned"]) for row in view["rows"]] == [
        ("Recently Released Movies", "builtin", True), ("Recently Added Movies", "builtin", True),
        ("Top Movies in (Genre)", "builtin", True), ("Movies by Actor or Director", "builtin", True),
        ("Trending", "managed", False)]
    managed = view["rows"][4]
    assert managed["collection_id"] == trend["id"] and managed["image"].startswith(f"/img/collection/{trend['id']}")
    assert (managed["recommended"], managed["home"], managed["shared"], managed["active"]) == (True, True, False, True)
    assert [(row["title"], row["kind"], row["listed"]) for row in view["hidden"]] == [
        ("Der Grinch Filmreihe", "franchise", False)]
    assert view["others"] == [{"collection_id": trend["id"], "title": "Trending", "image": managed["image"],
                               "sort_title": None}]
    assert client.get("/api/home/9").status_code == 404

    order = [row["entry"] for row in view["rows"]]
    body = {"order": [order[0], order[4], *order[1:4]], "pinned": order[:4], "rotation": "every:1d"}
    saved = client.put("/api/home/1", json=body).json()
    assert saved["saved"] is True and saved["rotation_label"] == "Every day" and saved["next_rotation_at"]
    assert [row["title"] for row in saved["rows"]][:2] == ["Recently Released Movies", "Trending"]
    assert world.plex.hubs("1")[:2] == ["Recently Released Movies", "Trending"]
    assert client.put("/api/home/1", json={**body, "rotation": "every:5m"}).status_code == 400
    assert client.put("/api/home/1", json={**body, "order": ["nope"]}).status_code == 400
    assert client.post("/api/home/1/rotate").status_code == 200

    shown = client.put("/api/home/1/visibility", json={"entry": "hub:movie.genre", "recommended": False,
                                                        "home": True, "shared": True}).json()
    genre = next(row for row in shown["rows"] if row["identifier"] == "movie.genre")
    assert (genre["recommended"], genre["home"], genre["shared"]) == (False, True, True)
    franchise = client.put("/api/home/1/visibility", json={"entry": shown["hidden"][0]["entry"], "recommended": True,
                                                            "home": False, "shared": False}).json()
    assert franchise["hidden"] == [] and franchise["rows"][-1]["title"] == "Der Grinch Filmreihe"
    assert client.put("/api/home/1/visibility", json={"entry": "collection:999", "recommended": True,
                                                       "home": False, "shared": False}).status_code == 404

    # The rows on Home in a new order among themselves: the others keep their places, so do pins and rotation.
    on_home = [row for row in franchise["rows"] if row["home"]]
    assert [row["title"] for row in on_home] == ["Trending", "Recently Added Movies", "Top Movies in (Genre)"]
    reordered = client.put("/api/home/1/order", json={"order": [on_home[2]["entry"], on_home[0]["entry"],
                                                                 on_home[1]["entry"]]}).json()
    assert world.plex.hubs("1") == ["Recently Released Movies", "Top Movies in (Genre)", "Trending",
                                    "Recently Added Movies", "Movies by Actor or Director", "Der Grinch Filmreihe"]
    assert [row["title"] for row in reordered["rows"]] == world.plex.hubs("1")
    assert [row["pinned"] for row in reordered["rows"]] == [True, True, False, True, True, False]
    assert reordered["rotation"] == "every:1d"
    assert client.put("/api/home/1/order", json={"order": ["nope"]}).status_code == 400
    assert client.put("/api/home/9/order", json={"order": []}).status_code == 404

    featured = client.put("/api/home/1/library", json={"featured": [trend["id"]]}).json()
    assert featured["featured"][0]["sort_title"] == "!01 Trending" and featured["others"] == []
    assert client.put("/api/home/1/library", json={"featured": [999]}).status_code == 400
    assert client.delete("/api/home/1").json()["saved"] is False

    # Dates and weekdays on the collection's page.
    detail = client.put(f"/api/collections/{trend['id']}", json={"schedule": {
        "dates": [{"start": "12-01", "end": "12-26"}], "days": [5, 6, 7]}}).json()
    assert detail["schedule"]["dates"] == [{"start": "12-01", "end": "12-26"}] and detail["schedule"]["days"] == [5, 6, 7]
    assert client.put(f"/api/collections/{trend['id']}", json={"schedule": {
        "dates": [{"start": "02-30", "end": "03-01"}]}}).status_code == 400
    every_day = client.put(f"/api/collections/{trend['id']}", json={"schedule": {
        "dates": [], "days": [1, 2, 3, 4, 5, 6, 7]}}).json()
    assert every_day["schedule"] is None and collections.get(trend["id"])["active"] == 1
