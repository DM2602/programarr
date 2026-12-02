"""The status band: dates from Sonarr and Radarr, the text as of today, the band on the posters."""
import datetime as dt

import pytest
from fastapi.testclient import TestClient

from app import config, db, imaging, settings
from app.overlays import engine, status, store
from app.posters import apply, library
from app.posters.apply import Assignment
from tests.test_overlays import settled
from tests.test_plex_files import upload_ref

WEDNESDAY = dt.date(2026, 12, 2)


def options(**changes) -> dict:
    return store.normalise({"rating": {"on": False}, "quality": {"on": False}, "status": {"on": True, **changes}})


def show(**facts) -> dict:
    return {"type": "show", "dates": {"recent": [], "premieres": {}, "next": None, **facts}}


def text(item: dict, today: dt.date = WEDNESDAY, **changes) -> str | None:
    found = status.label(item, options(**changes), today)
    return found[1] if found else None


# -- what the band says ------------------------------------------------------------------------------------
def test_new_episodes_seasons_and_finales():
    episode = show(recent=[[2, 4, "2026-11-23", None], [2, 5, "2026-11-30", None]], premieres={"2": "2026-11-02"})
    assert status.label(episode, options(), WEDNESDAY) == ("new", "NEW EPISODE")
    assert text(episode, language="de") == "NEUE FOLGE"
    assert text(episode, WEDNESDAY + dt.timedelta(days=7)) is None  # 7 days are over
    assert text(episode, WEDNESDAY + dt.timedelta(days=7), new_days=14) == "NEW EPISODE"
    assert text(episode, new=False) is None
    # More than one new episode: plural.
    several = show(recent=[[2, 4, "2026-11-27", None], [2, 5, "2026-11-30", None]], premieres={"2": "2026-11-02"})
    assert text(several) == "NEW EPISODES" and text(several, language="de") == "NEUE FOLGEN"
    assert text(several, new_days=3) == "NEW EPISODE"  # the earlier one is 5 days old
    # A season whose first episode aired within the days: new season; the first season: a new show.
    season = show(recent=[[3, 1, "2026-11-29", None], [3, 2, "2026-11-29", None]], premieres={"3": "2026-11-29"})
    assert text(season) == "NEW SEASON" and text(season, language="de") == "NEUE STAFFEL"
    dropped = show(recent=[[1, 8, "2026-11-27", "season"]], premieres={"1": "2026-11-27"})  # all at once
    assert text(dropped) == "NEW SHOW" and text(dropped, language="de") == "NEUE SERIE"
    # The latest episode is a finale.
    finale = show(recent=[[4, 9, "2026-11-24", None], [4, 10, "2026-12-01", "season"]], premieres={"4": "2026-10-06"})
    assert status.label(finale, options(), WEDNESDAY) == ("finale", "SEASON FINALE")
    assert text(finale, language="de") == "STAFFELFINALE"
    assert text(finale, finale=False) == "NEW EPISODE" and text(finale, new=False) == "SEASON FINALE"
    last = show(recent=[[6, 8, "2026-11-30", "series"]])
    assert text(last) == "SERIES FINALE" and text(last, language="de") == "SERIENFINALE"
    assert text(finale, on=False) is None


def test_countdown():
    def upcoming(season: int, number: int, day: str) -> dict:
        return show(next=[season, number, day, f"{day}T20:00:00+00:00"])

    assert status.label(upcoming(2, 6, "2026-12-04"), options(), WEDNESDAY) == ("countdown", "NEXT EPISODE FRIDAY")
    assert text(upcoming(2, 6, "2026-12-04"), language="de") == "NÄCHSTE FOLGE AM FREITAG"
    assert text(upcoming(2, 6, "2026-12-02")) == "NEXT EPISODE TODAY"
    assert text(upcoming(2, 6, "2026-12-03"), language="de") == "NÄCHSTE FOLGE MORGEN"
    # A week or more ahead: the date, in full, short or as numbers.
    assert text(upcoming(2, 6, "2026-12-09")) == "NEXT EPISODE DECEMBER 9"
    assert text(upcoming(2, 6, "2026-12-09"), dates="short") == "NEXT EPISODE DEC 9"
    assert text(upcoming(2, 6, "2026-12-09"), dates="numeric") == "NEXT EPISODE 12/9"
    assert text(upcoming(2, 6, "2026-12-09"), language="de") == "NÄCHSTE FOLGE AM 9. DEZEMBER"
    assert text(upcoming(2, 6, "2026-12-09"), language="de", dates="short") == "NÄCHSTE FOLGE AM 9. DEZ."
    assert text(upcoming(2, 6, "2026-12-09"), language="de", dates="numeric") == "NÄCHSTE FOLGE AM 9.12."
    assert text(upcoming(2, 6, "2026-12-30"), language="de", dates="short") == "NÄCHSTE FOLGE AM 30. DEZ."
    assert text(upcoming(2, 6, "2026-12-04"), dates="numeric") == "NEXT EPISODE FRIDAY"  # weekdays stay
    assert text(upcoming(3, 1, "2027-01-01")) == "RETURNS JANUARY 1"
    assert text(upcoming(3, 1, "2027-01-01"), language="de") == "NEUE STAFFEL AM 1. JANUAR"
    assert text(upcoming(1, 1, "2026-12-05")) == "PREMIERES SATURDAY"
    assert text(upcoming(3, 1, "2027-01-02")) is None  # 31 days away
    assert text(upcoming(3, 1, "2027-01-02"), countdown_days=60) == "RETURNS JANUARY 2"
    assert text(upcoming(2, 6, "2026-12-01")) is None  # passed: the next run has newer dates
    assert text(upcoming(2, 6, "2026-12-04"), countdown=False) is None
    # New wins over the countdown, as long as it is new.
    both = show(recent=[[2, 5, "2026-11-27", None]], next=[2, 6, "2026-12-04", "2026-12-04T20:00:00+00:00"])
    assert text(both) == "NEW EPISODE" and text(both, new=False) == "NEXT EPISODE FRIDAY"
    assert text(both, WEDNESDAY + dt.timedelta(days=1), new_days=3) == "NEXT EPISODE TOMORROW"


def test_movies_and_options():
    movie = {"type": "movie", "dates": {"released": "2026-11-28"}}
    assert status.label(movie, options(), WEDNESDAY) == ("new", "NEW RELEASE")
    assert text(movie, language="de") == "NEU ERSCHIENEN"
    assert text(movie, new=False) is None and text({"type": "movie", "dates": {}}) is None
    assert text({"type": "movie", "dates": {"released": "2026-11-05"}}) is None
    assert text({"type": "movie", "dates": {"released": "2026-11-05"}}, new_days=30) == "NEW RELEASE"
    assert text({"type": "movie", "dates": {"released": "2026-12-10"}}) is None  # not out yet
    assert text({"type": "movie", "dates": '{"released": "2026-11-28"}'}) == "NEW RELEASE"  # as stored
    assert store.normalise(None)["status"] == {"on": False, "new": True, "finale": True, "countdown": True,
                                               "new_days": 7, "countdown_days": 30, "language": "en",
                                               "dates": "full", "size": "m"}
    for bad in ({"new_days": 5}, {"countdown_days": 90}, {"language": "fr"}, {"dates": "long"}, {"size": "xl"}):
        with pytest.raises(store.ConfigError):
            store.normalise({"status": bad})


def test_show_dates_from_the_calendar():
    now = dt.datetime(2026, 12, 2, 12, 0, tzinfo=dt.UTC)

    def episode(season, number, moment, **extra):
        return {"seriesId": 7, "seasonNumber": season, "episodeNumber": number, "monitored": True,
                "airDateUtc": moment.strftime("%Y-%m-%dT%H:%M:%SZ"), **extra}

    rows = [
        episode(3, 1, now - dt.timedelta(days=10), hasFile=True),
        episode(3, 2, now - dt.timedelta(days=3), hasFile=True, finaleType="midseason"),
        episode(3, 3, now - dt.timedelta(hours=2), hasFile=False),  # aired, not there yet
        episode(0, 4, now - dt.timedelta(days=1), hasFile=True),  # a special
        episode(3, 5, now + dt.timedelta(days=9), hasFile=False),
        episode(3, 4, now + dt.timedelta(days=2), hasFile=False, monitored=False),
        episode(3, 6, now + dt.timedelta(days=4), hasFile=False),
        {**episode(3, 9, now), "airDateUtc": None},
        {**episode(3, 9, now - dt.timedelta(days=1), hasFile=True), "seriesId": 99},  # not in the list
    ]
    facts = status.show_dates({371980: {"id": 7}, 1234: {"id": 8}}, rows, now)
    def day(moment: dt.datetime) -> str:
        return moment.astimezone().date().isoformat()

    assert facts[371980]["recent"] == [[3, 1, day(now - dt.timedelta(days=10)), None],
                                       [3, 2, day(now - dt.timedelta(days=3)), None]]
    assert facts[371980]["premieres"] == {"3": day(now - dt.timedelta(days=10))}
    upcoming = now + dt.timedelta(days=4)
    assert facts[371980]["next"] == [3, 6, day(upcoming), upcoming.isoformat()]
    assert facts[1234] == {"recent": [], "premieres": {}, "next": None}


# -- on the posters --------------------------------------------------------------------------------------
@pytest.fixture
async def shows(world):
    """Severance in Plex and Sonarr, a new episode yesterday and the next one in two days; Dune in Radarr,
    out at home five days ago."""
    world.show = world.plex.add_show("Severance", 2022, "95396", "371980", seasons=[1, 2])
    world.dune = world.plex.add_movie("Dune", 2021, "438631")
    world.sonarr.add_series(371980, "Severance", "severance")
    now = dt.datetime.now(dt.UTC).replace(microsecond=0)
    world.sonarr.add_episode(371980, 2, 1, now - dt.timedelta(days=40))
    world.sonarr.add_episode(371980, 2, 8, now - dt.timedelta(days=1))
    world.sonarr.add_episode(371980, 2, 9, now + dt.timedelta(days=2), has_file=False)
    world.radarr.add_movie(438631, "Dune", "dune", digital=(status.current_day() - dt.timedelta(days=5)).isoformat())
    await world.enable_libraries()
    await library.sync()
    await apply.apply(world.show, [Assignment(f"s:{world.show}", upload_ref("show", name="severance"))],
                      "manual", "manual")
    return world


async def test_band_on_the_posters(shows):
    world = shows
    store.save("2", options())
    summary = await engine.run("2")
    assert summary["with_overlays"] == 1 and summary["pending"] == 1
    asked = world.sonarr.calendar_asks[-1]
    assert asked["unmonitored"] == "true" and asked["start"] < asked["end"]
    show_item = db.get().one("SELECT * FROM items WHERE key=?", (world.show,))
    assert status.facts_of(show_item)["recent"][-1][:2] == [2, 8]
    assert engine.badges_for(show_item, store.library("2")["config"])[1]["status"] == "NEW EPISODE"
    assert [sample["status"] for sample in engine.samples("2", store.library("2")["config"])] == ["NEW EPISODE"]

    await engine.go_live("2")
    show_file = db.get().scalar("SELECT file FROM slots WHERE id=?", (f"s:{world.show}",))
    assert imaging.read_stamp_file(show_file)["ov"] == "NEW EPISODE"
    # Two days on: the new episode is no longer new, the next one airs today.
    later = status.current_day() + dt.timedelta(days=2)
    store.save("2", options(new_days=3))
    assert engine.badges_for(show_item, store.library("2")["config"], later)[1]["status"] == "NEXT EPISODE TODAY"
    # Sonarr down: the dates from before stay, the band too; the page says why.
    world.sonarr.down = True
    summary = await engine.run("2")
    assert summary["written"] == 0 and imaging.read_stamp_file(show_file)["ov"] == "NEW EPISODE"
    assert status.error("2") == "Sonarr: Unavailable"
    world.sonarr.down = False
    await engine.remove("2")
    assert "ov" not in (imaging.read_stamp_file(show_file) or {})

    # Movies: Radarr's release day.
    store.save("1", options(language="de"))
    await engine.go_live("1")
    dune_file = db.get().scalar("SELECT file FROM slots WHERE id=?", (f"m:{world.dune}",))
    assert imaging.read_stamp_file(dune_file)["ov"] == "NEU ERSCHIENEN"


@pytest.fixture
def client(shows):
    config.SCHEDULER = False
    from app.main import create_app

    with TestClient(create_app(), headers={"X-Programarr": "1"}) as test_client:
        yield test_client


def test_page_and_new_day(shows, client, monkeypatch):
    world = shows
    view = client.get("/api/overlays/2").json()
    assert view["arr"] is True and view["arr_error"] is None and view["config"]["status"]["on"] is False
    assert db.get().scalar("SELECT dates FROM items WHERE key=?", (world.show,))  # asked for the previews
    asks = len(world.sonarr.calendar_asks)
    client.get("/api/overlays/2")
    assert len(world.sonarr.calendar_asks) == asks  # again after 15 minutes
    body = {**view["config"], "status": {**view["config"]["status"], "on": True, "language": "de"}}
    saved = client.put("/api/overlays/2", json=body).json()
    assert saved["config"]["status"]["language"] == "de" and saved["running"]
    assert [sample["status"] for sample in saved["samples"]] == ["NEUE FOLGE"]
    assert settled(client, "2")["summary"]["with_overlays"] == 1
    bad = {**body, "status": {**body["status"], "new_days": 5}}
    assert client.put("/api/overlays/2", json=bad).status_code == 422
    settings.set("sonarr_key", "")
    assert client.get("/api/overlays/2").json()["arr"] is False

    # The scheduler on a new day: live libraries with a band are drawn again.
    submitted = []
    monkeypatch.setattr(engine.jobs.runner, "submit", lambda kind, *args, **kwargs: submitted.append(kind))
    noon = dt.datetime.combine(status.current_day(), dt.time(12)).timestamp()
    settings.set("overlay_day", "")
    engine.tick(noon)
    assert settings.get("overlay_day") == status.current_day().isoformat() and submitted == []  # first start
    engine.tick(noon + 86400)
    assert submitted == []  # no live library with a band
    store.set_mode("2", "live")
    engine.tick(noon + 2 * 86400)
    engine.tick(noon + 2 * 86400 + 60)
    assert submitted == ["overlays_day"]
