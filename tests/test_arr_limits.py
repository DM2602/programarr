"""Limits for what flows add to Radarr and Sonarr: free space in the root folder, and titles a day over all flows."""
from datetime import date, datetime

import pytest

from app import arr, settings
from app.arr import client as arr_client
from app.arr import library, limits
from app.flows import engine, store
from app.lists import scrape
from tests.test_flows import trace
from tests.test_web import client, run  # noqa: F401 - fixture and helper

GB = 1024 ** 3


@pytest.fixture
def charts(world):
    """TMDB's trending movies and shows, 1 to 9 each. Radarr and Sonarr know them and have none."""
    world.fill_lists()
    scrape.reset()
    library.reset()
    for number in range(1, 10):
        world.tmdb.add_title("movie", number, f"Movie {number}", "2020-01-01")
        world.tmdb.add_title("tv", 100 + number, f"Show {number}", "2020-01-01", tvdb=200 + number)
        world.radarr.know(number, f"Movie {number}", 2020)
        world.sonarr.know(200 + number, f"Show {number}", 2020)
    return world


def flow(movies=(), shows=(), dry_run: bool = False, **config) -> int:
    """A flow with these titles from TMDB, movies to Radarr and shows to Sonarr. Each has its own chart."""
    graph = {"nodes": [], "edges": []}
    for service, titles, chart, folder in (("radarr", movies, "trending-movie-week", "/data/movies"),
                                           ("sonarr", shows, "trending-show-week", "/data/tv")):
        if titles:
            graph["nodes"] += [
                {"id": f"from-{service}", "type": "tmdb", "config": {"chart": chart, "limit": len(titles)}},
                {"id": service, "type": service, "config": {"quality_profile": 1, "root_folder": folder, **config}}]
            graph["edges"].append({"source": f"from-{service}", "port": "out", "target": service})
    flow_id = store.create("Charts", graph)
    store.update(flow_id, dry_run=dry_run)
    return flow_id


def trending(world, movies=(), shows=()) -> None:
    world.tmdb.charts["/trending/movie/week"] = [f"movie:{number}" for number in movies]
    world.tmdb.charts["/trending/tv/week"] = [f"tv:{100 + number}" for number in shows]


async def run_with(world, movies=(), shows=(), dry_run: bool = False, **config) -> tuple[dict, list[str]]:
    trending(world, movies, shows)
    result = await engine.run(flow(movies, shows, dry_run, **config))
    return result, store.run_detail(result["run"])["notes"]


def added(world) -> tuple[list[int], list[int]]:
    return [body["tmdbId"] for body in world.radarr.added], [body["tvdbId"] - 200 for body in world.sonarr.added]


# -- free space -------------------------------------------------------------------------------------------
async def test_nothing_is_added_below_the_minimum(charts):
    assert settings.get("arr_min_free_gb") == 200  # for everyone, unless changed
    charts.radarr.add_movie(1, "Movie 1", "movie-1")
    charts.radarr.root_folders[0]["freeSpace"] = 200 * GB - 1
    result, notes = await run_with(charts, movies=(1, 2, 3), shows=(1,))
    reason = "199 GB free in /data/movies, minimum 200 GB"
    assert result["outcome"] == "partial" and notes == [f"Radarr: nothing added, {reason}"]
    assert trace(result["run"], "radarr") == {"Movie 1": ("present", ""), "Movie 2": ("skipped", reason),
                                              "Movie 3": ("skipped", reason)}
    assert added(charts) == ([], [1])  # Sonarr has room

    charts.radarr.root_folders[0]["freeSpace"] = 200 * GB
    result, notes = await run_with(charts, movies=(1, 2, 3))
    assert result["outcome"] == "ok" and notes == [] and added(charts)[0] == [2, 3]


async def test_the_space_counts_as_it_is_now(charts):
    """Radarr's options are kept for a minute while a flow is edited. Downloads can fill the disk in that time."""
    await library.options("radarr")
    charts.radarr.root_folders[0]["freeSpace"] = 20 * GB
    _, notes = await run_with(charts, movies=(1,))
    assert notes == ["Radarr: nothing added, 20 GB free in /data/movies, minimum 200 GB"] and added(charts)[0] == []


async def test_each_root_folder_counts_for_itself(charts):
    charts.radarr.root_folders += [{"id": 2, "path": "/data/4k/", "freeSpace": 5 * GB}]
    await run_with(charts, movies=(1,))
    result, notes = await run_with(charts, movies=(2,), root_folder="/data/4k")
    assert notes == ["Radarr: nothing added, 5 GB free in /data/4k, minimum 200 GB"] and added(charts)[0] == [1]
    settings.set("arr_min_free_gb", 5)
    assert (await run_with(charts, movies=(2,), root_folder="/data/4k"))[1] == [] and added(charts)[0] == [1, 2]


async def test_unknown_free_space_is_no_room(charts):
    """Radarr leaves it out when the folder does not answer within five seconds."""
    folder = charts.radarr.root_folders[0]
    del folder["freeSpace"]
    result, notes = await run_with(charts, movies=(1,))
    assert notes == ["Radarr: nothing added, free space in /data/movies unknown, minimum 200 GB"] and added(charts)[0] == []
    settings.set("arr_min_free_gb", 0)
    assert (await run_with(charts, movies=(1,)))[1] == [] and added(charts)[0] == [1]


async def test_a_disk_that_wakes_up_is_asked_twice(charts, monkeypatch):
    folder = charts.radarr.root_folders[0]
    del folder["freeSpace"]
    options, asked = library.options, []

    async def waking(service, fresh=False):
        asked.append(await options(service, fresh))
        if len(asked) == 2:  # the output looks up the name of the profile first
            folder["freeSpace"] = 900 * GB
        return asked[-1]

    monkeypatch.setattr(library, "options", waking)
    _, notes = await run_with(charts, movies=(1,))
    assert notes == [] and added(charts)[0] == [1]


async def test_discord_hears_once_that_there_is_no_room(charts):
    async def messages(gigabytes: int, movie: int, **options) -> int:
        """How many there are after a run with this much space."""
        charts.radarr.root_folders[0]["freeSpace"] = gigabytes * GB
        await run_with(charts, movies=(movie,), **options)
        return charts.discord.titles().count("Radarr: no new titles")

    assert await messages(20, 1, dry_run=True) == 0
    assert await messages(20, 1) == await messages(19, 2) == 1
    assert await messages(900, 1) == 1 and added(charts)[0] == [1]
    assert await messages(20, 2) == 2


@pytest.mark.parametrize("silent", ["not set up", "errors are off", "does not answer"])
async def test_discord_hears_of_it_as_soon_as_it_can(charts, silent):
    """What did not arrive is no message. Otherwise flows could add nothing for weeks, and nobody hears of it."""
    webhook, hosts = settings.get("discord_webhook"), charts.router.transports
    discord = hosts["discord.test"]
    if silent == "not set up":
        settings.set("discord_webhook", "")
    elif silent == "errors are off":
        settings.set("discord_events", {"error": False})
    else:
        del hosts["discord.test"]
    charts.radarr.root_folders[0]["freeSpace"] = 20 * GB
    await run_with(charts, movies=(1,))
    assert "Radarr: no new titles" not in charts.discord.titles()

    settings.update({"discord_webhook": webhook, "discord_events": {"error": True}})
    hosts["discord.test"] = discord
    for _ in range(2):
        await run_with(charts, movies=(1,))
    assert charts.discord.titles().count("Radarr: no new titles") == 1


# -- a day ------------------------------------------------------------------------------------------------
async def test_the_daily_limit_counts_over_all_flows_and_both_services(charts):
    assert settings.get("arr_daily_limit") == 40
    settings.set("arr_daily_limit", 5)
    await run_with(charts, movies=(1, 2))
    await run_with(charts, shows=(1,))
    result, notes = await run_with(charts, movies=(3, 4, 5), shows=(2,))
    assert added(charts) == ([1, 2, 3, 4], [1])
    assert trace(result["run"], "radarr")["Movie 5"] == ("skipped", "Over the limit of 5 new titles per day (all flows)")
    assert trace(result["run"], "sonarr")["Show 2"] == ("skipped", "Over the limit of 5 new titles per day (all flows)")
    assert result["outcome"] == "partial" and notes == [
        "Radarr: limit of 5 new titles per day reached (all flows)",
        "Sonarr: limit of 5 new titles per day reached (all flows)"]


async def test_the_next_day_starts_at_zero(charts, monkeypatch):
    class Day(date):
        current = datetime(2027, 1, 2)

        @classmethod
        def today(cls):
            return cls.current.date()

    monkeypatch.setattr(limits, "date", Day)
    settings.set("arr_daily_limit", 2)
    await run_with(charts, movies=(1, 2, 3))
    assert added(charts)[0] == [1, 2]
    Day.current = datetime(2027, 1, 3)
    await run_with(charts, movies=(1, 2, 3))
    assert added(charts)[0] == [1, 2, 3] and settings.get("arr_added") == {"day": "2027-01-03", "count": 1}
    settings.set("arr_added", {"day": "2027-01-03"})  # edited by hand
    await run_with(charts, movies=(1, 2, 3, 4))
    assert added(charts)[0] == [1, 2, 3, 4] and settings.get("arr_added") == {"day": "2027-01-03", "count": 1}


async def test_a_dry_run_shows_the_limit_and_uses_nothing(charts):
    settings.set("arr_daily_limit", 3)
    await run_with(charts, movies=(1,))
    for _ in range(2):
        result, notes = await run_with(charts, movies=(1, 2, 3, 4), shows=(1,), dry_run=True)
        assert result["added"] == 2 and [note[:6] for note in notes] == ["Radarr", "Sonarr"]
    assert settings.get("arr_added")["count"] == 1 and added(charts) == ([1], [])


async def test_only_titles_that_were_added_count(charts):
    settings.set("arr_daily_limit", 2)
    charts.radarr.fail_add = "Path is already configured"
    await run_with(charts, movies=(1, 2, 3))
    charts.radarr.fail_add = None
    await run_with(charts, movies=(1, 2, 3))
    assert added(charts)[0] == [1, 2]


async def test_titles_count_when_the_run_breaks_off_afterwards(charts, monkeypatch):
    """Radarr got its titles, then Sonarr was gone for good: the run fails, and its titles still count."""
    monkeypatch.setattr(arr_client, "RETRY_DELAYS", ())
    settings.set("arr_daily_limit", 3)
    add_series = library.add_series

    async def gone(*args):
        raise arr.FlowUnavailable("Sonarr unreachable after 3 attempts")

    monkeypatch.setattr(library, "add_series", gone)
    result, _ = await run_with(charts, movies=(1, 2), shows=(1,))
    assert result["outcome"] == "error" and added(charts) == ([1, 2], [])
    monkeypatch.setattr(library, "add_series", add_series)
    await run_with(charts, shows=(1, 2, 3))
    assert added(charts) == ([1, 2], [1])


async def test_the_limit_per_run_comes_first(charts):
    settings.set("arr_daily_limit", 3)
    result, notes = await run_with(charts, movies=(1, 2, 3, 4), limit=2)
    assert notes == ["Radarr: limit of 2 new titles reached"]
    settings.set("arr_daily_limit", 0)
    await run_with(charts, movies=(1, 2, 3, 4, 5, 6))
    assert added(charts)[0] == [1, 2, 3, 4, 5, 6]


def test_settings(world, client):  # noqa: F811
    values = client.get("/api/settings").json()["values"]
    assert (values["arr_min_free_gb"], values["arr_daily_limit"]) == (200, 40)
    assert "arr_added" not in values and "arr_no_room" not in values
    client.post("/api/settings", json={"arr_min_free_gb": "500", "arr_daily_limit": 0, "arr_added": {"day": "x"}})
    assert (settings.get("arr_min_free_gb"), settings.get("arr_daily_limit"), settings.get("arr_added")) == (500, 0, {})
    for key, value in (("arr_min_free_gb", -1), ("arr_min_free_gb", 100_001), ("arr_daily_limit", 2.5), ("arr_daily_limit", 10_001)):
        assert client.post("/api/settings", json={key: value}).status_code == 400
