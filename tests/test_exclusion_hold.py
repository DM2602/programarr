"""Exclusions that disappear from Radarr or Sonarr many at once: held until the user decides, never dropped."""
import pytest

from app import arr, db
from app.arr import client as arr_client
from app.arr import library
from app.flows import engine, store
from app.lists import exclusions
from app.lists.base import SourceError
from app.media import normalize
from app.media import store as media_store
from tests.test_flows import lists, top10, trace  # noqa: F401 - fixture and helpers
from tests.test_web import client, wait_job  # noqa: F401 - fixture and helper

GUARDING_STARS = 1001


def fill(lists, count: int, service: str = "radarr") -> list[int]:
    ids = [700000 + number for number in range(count)]
    for external_id in ids:
        getattr(lists, service).exclude(external_id, f"Title {external_id}", 2020)
    return ids


def mirrored(service: str = "radarr") -> dict[int, tuple[str, bool]]:
    return {row["external_id"]: (row["state"], row["missing_at"] is not None) for row in db.get().query(
        "SELECT * FROM arr_exclusions WHERE service=?", (service,))}


def shown(service: str = "radarr") -> list[int]:
    """The titles that the page marks as missing."""
    return [row["external_id"] for row in exclusions.exclusions() if row["service"] == service and row["missing"]]


async def decide(restore: bool) -> str:
    return await exclusions.resolve_missing("radarr", restore, shown())


def own() -> list[str]:
    return [row["reason"] for row in db.get().query("SELECT reason FROM exclusions ORDER BY id")]


async def exclude_here(tmdb_id: int = GUARDING_STARS, reason: str = "Not for us") -> int:
    media_id = await media_store.ensure("movie", tmdb_id)
    await exclusions.exclude(None, None, media_id, reason)
    return media_id


@pytest.mark.parametrize("write", [True, False])
async def test_an_emptied_list_removes_nothing(lists, write):
    """Radarr set up again answers with a valid, empty list. A dry run (write=False) reads it as well."""
    fill(lists, 50)
    await exclusions.sync()
    media_id = await exclude_here()
    lists.radarr.exclusions = []
    result = (await exclusions.sync(write=write))["radarr"]
    assert (result["removed"], result["missing"], result["written"]) == (0, 51, 0)
    assert exclusions.missing() == [{"service": "radarr", "missing": 51, "total": 51}]
    assert own() == ["Not for us"] and normalize.excluded(media_id)
    assert set(mirrored().values()) == {("synced", True)}
    # The next sync still waits, and says so again.
    assert (await exclusions.sync())["radarr"]["missing"] == 51
    assert lists.radarr.exclusions == []


async def test_titles_stay_out_of_a_live_flow_while_they_are_missing(lists):
    ids = fill(lists, 6)
    await exclusions.sync()
    await exclude_here()
    lists.radarr.exclusions = []
    lists.radarr.know(GUARDING_STARS, "Guarding Stars", 2026)
    lists.radarr.know(360920, "The Grinch", 2018)
    flow_id = store.create("Netflix CH", top10())
    store.update(flow_id, dry_run=False)
    result = await engine.run(flow_id)
    assert [body["tmdbId"] for body in lists.radarr.added] == [360920]
    assert trace(result["run"], "fp")["Guarding Stars"] == (None, "Excluded")
    assert f"Exclusions: Radarr: {len(ids) + 1} of 7 exclusions missing, none removed here" in \
        store.run_detail(result["run"])["notes"]


@pytest.mark.parametrize("total, gone, held", [
    (4, 4, False),  # fewer than five: tidied up in Radarr
    (5, 5, True),
    (25, 5, False),  # a fifth of the list
    (24, 5, True),
    (100, 20, False),
    (100, 21, True),
])
async def test_how_many_are_held(lists, total, gone, held):
    ids = fill(lists, total)
    await exclusions.sync()
    lists.radarr.exclusions = lists.radarr.exclusions[gone:]
    result = (await exclusions.sync())["radarr"]
    assert (result["removed"], result["missing"]) == ((0, gone) if held else (gone, 0))
    assert sorted(mirrored()) == (ids if held else ids[gone:])


async def test_while_some_are_held_others_join_and_returning_ones_leave(lists):
    ids = fill(lists, 10)
    await exclusions.sync()
    lists.radarr.exclusions = lists.radarr.exclusions[6:]
    await exclusions.sync()
    # One more goes, four come back (a backup of Radarr was restored): two and the new one still wait.
    lists.radarr.exclusions = [row for row in lists.radarr.exclusions if row["external"] != ids[9]]
    for external_id in ids[:4]:
        lists.radarr.exclude(external_id)
    result = (await exclusions.sync())["radarr"]
    assert (result["removed"], result["missing"]) == (0, 3)
    assert [external_id for external_id, (_, missing) in sorted(mirrored().items()) if missing] == [ids[4], ids[5], ids[9]]
    # Everything is back: nothing left to decide, and a single one removed there is removed here again.
    for external_id in (ids[4], ids[5], ids[9]):
        lists.radarr.exclude(external_id)
    assert (await exclusions.sync())["radarr"]["missing"] == 0 and exclusions.missing() == []
    lists.radarr.exclusions = [row for row in lists.radarr.exclusions if row["external"] != ids[0]]
    assert (await exclusions.sync())["radarr"]["removed"] == 1


async def test_services_are_held_on_their_own(lists):
    fill(lists, 6)
    shows = fill(lists, 6, "sonarr")
    await exclusions.sync()
    lists.radarr.exclusions = []
    lists.sonarr.exclusions = lists.sonarr.exclusions[1:]
    results = await exclusions.sync()
    assert results["radarr"]["missing"] == 6 and results["sonarr"]["removed"] == 1
    assert sorted(mirrored("sonarr")) == shows[1:]


async def test_restore_puts_them_back(lists):
    ids = fill(lists, 6)
    await exclusions.sync()
    media_id = await exclude_here()
    lists.radarr.exclusions = []
    await exclusions.sync()
    lists.radarr.exclude(ids[0])  # back there by now, it is not added twice
    assert await decide(restore=True) == "Radarr: 7 exclusions restored"
    assert sorted(lists.radarr.excluded) == sorted([*ids, GUARDING_STARS])
    assert set(mirrored().values()) == {("synced", False)}
    numbers = {row["external_id"]: row["arr_id"] for row in db.get().query("SELECT * FROM arr_exclusions")}
    assert numbers == {row["external"]: row["id"] for row in lists.radarr.exclusions}
    assert own() == ["Not for us"] and normalize.excluded(media_id)
    with pytest.raises(SourceError, match="no longer missing in Radarr"):
        await decide(restore=True)


async def test_restore_stays_pending_while_radarr_is_down(lists):
    ids = fill(lists, 6)
    await exclusions.sync()
    lists.radarr.exclusions = []
    await exclusions.sync()
    lists.radarr.down = True
    with pytest.raises(arr.ArrError):
        await decide(restore=True)
    assert set(mirrored().values()) == {("add", False)}
    lists.radarr.down = False
    await exclusions.sync()
    assert sorted(lists.radarr.excluded) == ids


async def test_remove_takes_only_the_missing_ones_off(lists):
    ids = fill(lists, 6)
    await exclusions.sync()
    media_id = await exclude_here()
    lists.radarr.exclusions = []
    await exclusions.sync()
    lists.radarr.exclude(ids[0])  # back there by now: it stays
    assert await decide(restore=False) == "Radarr: 6 exclusions removed"
    assert mirrored() == {ids[0]: ("synced", False)}
    assert own() == [] and not normalize.excluded(media_id)
    assert lists.radarr.excluded == [ids[0]]


async def test_remove_needs_an_answer_from_radarr(lists):
    fill(lists, 6)
    await exclusions.sync()
    lists.radarr.exclusions = []
    await exclusions.sync()
    lists.radarr.down = True
    with pytest.raises(arr.ArrError):
        await decide(restore=False)
    assert exclusions.missing() == [{"service": "radarr", "missing": 6, "total": 6}]


@pytest.mark.parametrize("synced", [False, True], ids=["at once", "after another sync"])
@pytest.mark.parametrize("more", [1, 20])
@pytest.mark.parametrize("restore", [False, True], ids=["remove", "restore"])
async def test_the_decision_does_not_cover_titles_that_go_missing_later(lists, restore, more, synced):
    """Between the look at the page and the click. Without a hold, one title alone would be removed right away."""
    ids = fill(lists, 30)
    await exclusions.sync()
    lists.radarr.exclusions = lists.radarr.exclusions[10:]
    await exclusions.sync()
    sent, page = len(lists.discord.messages), shown()
    lists.radarr.exclusions = lists.radarr.exclusions[more:]
    if synced:
        assert (await exclusions.sync())["radarr"]["missing"] == 10 + more
    done = "restored" if restore else "removed"
    assert await exclusions.resolve_missing("radarr", restore, page) == f"Radarr: 10 exclusions {done}"
    left = ids if restore else ids[10:]
    later = ids[10:10 + more]
    assert mirrored() == {external_id: ("synced", external_id in later) for external_id in left}
    text = f"Radarr: {more} of {len(left)} exclusions missing, none removed here"
    assert [message["embeds"][0]["description"] for message in lists.discord.messages[sent:]] == [text]
    events = db.get().query("SELECT message FROM events WHERE level='warning' ORDER BY id")
    assert [row["message"] for row in events] == ["Radarr: 10 of 30 exclusions missing, none removed here", text]
    # They wait for a decision of their own.
    assert (await exclusions.sync())["radarr"]["missing"] == more
    assert await decide(restore=False) == \
        f"Radarr: {more} {'exclusion' if more == 1 else 'exclusions'} removed"
    assert mirrored() == {external_id: ("synced", False) for external_id in left if external_id not in later}


async def test_one_missing_title_can_be_changed_on_its_own(lists):
    """Its entry's old number belongs to another title in the new Radarr, which has to stay."""
    fill(lists, 6)
    await exclusions.sync()
    first = await exclude_here()
    second = await exclude_here(360920, "Seen it")
    lists.radarr.exclusions = []
    for number in range(8):
        lists.radarr.exclude(800000 + number)
    await exclusions.sync()
    assert exclusions.missing()[0]["missing"] == 8
    await exclusions.unexclude_media(first)
    assert len(lists.radarr.exclusions) == 8 and not normalize.excluded(first)
    await exclusions.exclude(None, None, second, "Seen it twice")  # excluded again: written there at once
    assert 360920 in lists.radarr.excluded and exclusions.missing()[0]["missing"] == 6


@pytest.mark.parametrize("answer", [
    {"error": "starting"},
    [],
    {"records": None, "totalRecords": 6},
    {"records": []},  # without Radarr's own count nobody knows whether the list is empty or cut
    {"records": [], "totalRecords": None},
    {"records": [], "totalRecords": "many"},
    {"records": [], "totalRecords": -1},
    {"records": [{"id": 1, "tmdbId": 9001, "movieTitle": "Excluded 1"}], "totalRecords": 0},
    {"records": [{"id": 1, "movieTitle": "Excluded 1"}, None], "totalRecords": 2},  # titles, but not which ones
])
async def test_an_answer_that_is_no_list_is_an_error(lists, answer):
    fill(lists, 6)
    await exclusions.sync()
    lists.radarr.exclusions_answer = answer
    assert (await exclusions.sync())["radarr"] == {"error": "Radarr sent no list of exclusions"}
    assert set(mirrored().values()) == {("synced", False)}


async def test_an_empty_list_with_its_count_is_an_answer(lists):
    fill(lists, 2)
    await exclusions.sync()
    lists.radarr.exclusions_answer = {"page": 1, "pageSize": 1000, "totalRecords": 0, "records": []}
    assert (await exclusions.sync())["radarr"]["count"] == 0  # two at once: tidied up there, not held
    assert mirrored() == {}


async def test_an_older_radarr_has_to_send_a_list_too(lists):
    fill(lists, 6)
    await exclusions.sync()
    lists.radarr.paged = False
    lists.radarr.exclusions_answer = {"message": "starting"}
    assert (await exclusions.sync())["radarr"] == {"error": "Radarr sent no list of exclusions"}
    assert len(mirrored()) == 6


async def test_a_list_that_ends_early_is_an_error(lists, monkeypatch):
    """One of ten missing would count as tidied up; Radarr's own count says the answer is not complete."""
    monkeypatch.setattr(library, "PAGE_SIZE", 4)
    fill(lists, 10)
    assert (await exclusions.sync())["radarr"]["count"] == 10  # three pages
    lists.radarr.exclusions_cut = 1
    assert (await exclusions.sync())["radarr"] == {"error": "Radarr sent 9 of 10 exclusions"}
    assert len(mirrored()) == 10


async def test_one_message_when_it_starts(lists):
    fill(lists, 6)
    await exclusions.sync()
    before = len(lists.discord.messages)
    lists.radarr.exclusions = []
    for _ in range(3):
        await exclusions.sync()
    sent = [message["embeds"][0] for message in lists.discord.messages[before:]]
    assert [(embed["title"], embed["description"]) for embed in sent] == [
        ("Exclusions missing in Radarr", "Radarr: 6 of 6 exclusions missing, none removed here")]
    assert db.get().scalar("SELECT COUNT(*) FROM events WHERE level='warning' AND message LIKE '%missing, none removed%'") == 1


async def test_the_message_goes_out_when_sonarr_makes_the_flow_give_up(lists, monkeypatch):
    fill(lists, 6)
    await exclusions.sync()
    before = len(lists.discord.messages)
    lists.radarr.exclusions = []
    lists.sonarr.down = True
    monkeypatch.setattr(arr_client, "RETRY_DELAYS", (0,))
    with arr_client.flow_requests(), pytest.raises(arr.FlowUnavailable):
        await exclusions.sync()
    assert [message["embeds"][0]["title"] for message in lists.discord.messages[before:]] == ["Exclusions missing in Radarr"]
    assert exclusions.missing()[0]["missing"] == 6


async def test_switched_off_radarr_asks_nothing(lists):
    from app import settings

    fill(lists, 6)
    await exclusions.sync()
    lists.radarr.exclusions = []
    await exclusions.sync()
    settings.set("radarr_enabled", False)
    assert exclusions.missing() == [] and "radarr" not in await exclusions.sync()
    with pytest.raises(SourceError, match="Turn on Radarr"):
        await decide(restore=False)
    assert len(mirrored()) == 6


def test_api(lists, client):  # noqa: F811
    fill(lists, 6)
    wait_job(client, client.post("/api/exclusions/sync").json()["job"])
    assert client.get("/api/exclusions").json()["missing"] == []
    lists.radarr.exclusions = []
    job = wait_job(client, client.post("/api/exclusions/sync").json()["job"])
    assert job["result"]["outcome"] == "error"
    assert job["result"]["message"] == "Radarr: 6 of 6 exclusions missing, none removed here"
    page = client.get("/api/exclusions").json()
    assert page["missing"] == [{"service": "radarr", "missing": 6, "total": 6}]
    assert len(page["rows"]) == 6 and all(row["missing"] and not row["pending"] for row in page["rows"])
    assert client.get("/api/overview").json()["todo"]["exclusions_missing"] == 6

    ids = [row["external_id"] for row in page["rows"]]

    def decision(action: str, external_ids: list[int] = ids, service: str = "radarr"):
        return client.post(f"/api/exclusions/missing/{service}", json={"action": action, "external_ids": external_ids})

    assert decision("drop").status_code == decision("remove", service="plex").status_code == 422
    assert client.post("/api/exclusions/missing/radarr", json={"action": "remove"}).status_code == 422
    job = wait_job(client, decision("restore").json()["job"])
    assert job["result"] | {"outcome": "ok", "message": "Radarr: 6 exclusions restored"} == job["result"]
    assert len(lists.radarr.exclusions) == 6
    assert client.get("/api/overview").json()["todo"]["exclusions_missing"] == 0
    for external_ids in (ids, []):
        job = wait_job(client, decision("remove", external_ids).json()["job"])
        assert job["result"]["outcome"] == "error"
        assert job["result"]["message"] == "These exclusions are no longer missing in Radarr"
    assert len(client.get("/api/exclusions").json()["rows"]) == 6
