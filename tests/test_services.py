"""The switches of the optional services: what is off keeps its details and is asked for nothing."""
import pytest

from app import arr, db, notify, services, settings
from app.collections import posters as collection_posters
from app.flows import graph
from app.lists import exclusions, runs, scrape
from app.lists.base import SourceError as ListError
from app.media import mdblist
from app.media import tmdb as media_tmdb
from app.overlays import status as overlay_status
from app.overlays import values as overlay_values
from app.posters import binding, catalog, library, sources, tasks
from app.posters.sources.base import SourceError
from tests.test_flows import top10
from tests.test_web import client, setup_library  # noqa: F401 - fixture and helper

HOSTS = {"mediux": "mediux.test", "tpdb": "tpdb.test", "tmdb": "tmdb.test", "fanart": "fanart.test", "tvmaze": "tvmaze.test",
         "flaresolverr": "flaresolverr.test", "mdblist": "mdblist.test", "trakt": "trakt.test", "flixpatrol": "flixpatrol.test",
         "imdb": "imdb.test", "letterboxd": "letterboxd.test", "radarr": "radarr.test", "sonarr": "sonarr.test",
         "tautulli": "tautulli.test", "tracearr": "tracearr.test", "discord": "discord.test"}


@pytest.fixture
async def used(world):
    """A library with a movie and a show, and every service with something to answer."""
    world.fill_lists()
    scrape.reset()
    world.plex.add_movie("Der Grinch", 2018, "360920", "tt2709692")
    world.plex.add_show("Lupin", 2021, "96677", "383365")
    await world.enable_libraries()
    await library.sync()
    settings.set("flaresolverr_url", "https://flaresolverr.test")
    world.router.log.clear()
    return world


def asked(world) -> set[str]:
    """The services that got a request."""
    hosts = {line.split(" ", 1)[1].split("/", 1)[0] for line in world.router.log}
    return {name for name, host in HOSTS.items() if host in hosts}


async def a_day(world) -> list[str]:
    """What Programarr does with its services over a day; returns what it said about the lists."""
    items = {row["type"]: row for row in db.get().query("SELECT * FROM items")}
    for kind, item in items.items():
        await catalog.gather_ranked(item, fresh=True)
        await sources.online_images(item, kind, None)
    await exclusions.sync()
    await overlay_values.refresh_ratings("1")
    await overlay_status.refresh("1", "movie")
    await overlay_status.refresh("2", "show")
    await tasks.check_sets()
    await tasks.refresh_mediux()
    await notify.send("review", "Something to look at")
    world.letterboxd.challenge = True
    said = []
    for source, params in (("mdblist", {"list": "moviefan/netflix-ch"}), ("trakt", {}), ("tautulli", {}), ("tracearr", {}), ("tmdb", {}),
                           ("tmdb_discover", {}), ("imdb", {}), ("letterboxd", {}),
                           ("flixpatrol", {"platform": "netflix", "region": "switzerland", "sections": ["movies"], "limit": 10})):
        try:
            said.append((await runs.preview(source, runs.prepare(source, params)))["message"])
        except ListError as exc:
            said.append(str(exc))
    return said


async def test_every_service_is_asked_while_it_is_on(used):
    """The day of the next tests touches all of them."""
    assert {name for name in services.SERVICES if services.ready(name)} == set(HOSTS)
    await a_day(used)
    assert asked(used) == set(HOSTS)


async def test_nothing_is_asked_while_everything_is_off(used):
    settings.update({switch: False for switch in services.SWITCHES})
    said = await a_day(used)
    assert asked(used) == set()
    assert said == ["Turn on MDBList under Settings › Lists", "Turn on Trakt under Settings › Lists",
                    "Turn on Tautulli under Settings › Services", "Turn on Tracearr under Settings › Services",
                    "Turn on TMDB under Settings › Sources", "Turn on TMDB under Settings › Sources",
                    "Turn on IMDb under Settings › Lists", "Turn on Letterboxd under Settings › Lists",
                    "Turn on FlixPatrol under Settings › Lists"]
    # Nor by a way that does not look at the switch first.
    for call in (arr.get("radarr", "/movie"), arr.get("sonarr", "/series"), mdblist.account(), media_tmdb.get("/movie/1")):
        with pytest.raises(Exception, match="Turn on (Radarr|Sonarr|MDBList|TMDB) under Settings › "):
            await call
    assert asked(used) == set()


@pytest.mark.parametrize("name", list(services.SERVICES))
async def test_one_service_off_leaves_the_others_alone(used, name):
    settings.set(f"{name}_enabled", False)
    label, page, _ = services.SERVICES[name]
    assert services.missing(name) == f"Turn on {label} under Settings › {page}"
    await a_day(used)
    assert name not in asked(used)
    # Only Letterboxd shows a Cloudflare check here.
    assert asked(used) == set(HOSTS) - {name} - ({"flaresolverr"} if name == "letterboxd" else set())


def test_until_the_switch_is_used_the_details_decide(world):
    """An installation from before there were switches keeps everything it had set up."""
    assert db.get().scalar("SELECT COUNT(*) FROM settings WHERE key LIKE '%_enabled'") == 0
    for name in services.SERVICES:
        if name != "flaresolverr":
            assert services.ready(name) and services.missing(name) is None
    assert not services.enabled("flaresolverr")  # never filled in
    assert services.missing("flaresolverr") == "Set up FlareSolverr under Settings › Sources"
    settings.set("radarr_key", "")
    assert services.enabled("radarr") and not services.ready("radarr")  # half filled in: open, so it shows what is missing
    assert services.missing("radarr") == "Set up Radarr under Settings › Services"
    settings.update({"radarr_url": ""})
    assert not services.enabled("radarr")
    # Switched on without details, and off with them.
    settings.set("radarr_enabled", True)
    assert services.enabled("radarr") and services.missing("radarr") == "Set up Radarr under Settings › Services"
    settings.set("sonarr_enabled", False)
    assert services.missing("sonarr") == "Turn on Sonarr under Settings › Services" and settings.get("sonarr_key")
    assert ("sonarr", "Turn on Sonarr under Settings › Services") in {(p.node, p.message) for p in graph.check(top10()).problems}


async def test_theposterdb_off_rests_its_sets(world, client):  # noqa: F811
    show, movie = setup_library(world, client)
    page = world.tpdb.add_item("Dune", 2021, "movie")
    world.tpdb.add_movie_set(page, "DIIIVOY")
    found = client.get(f"/api/items/{movie}/sets").json()
    assert [entry["source"] for entry in found["sets"]] == ["tpdb"] and found["missing"] == {}
    poster_set = (await catalog.gather_ranked(db.get().one("SELECT * FROM items WHERE key=?", (movie,))))[0][0].set
    binding.bind_existing(movie, poster_set, {}, origin="test")
    settings.set("tpdb_enabled", False)
    world.router.log.clear()
    found = client.get(f"/api/items/{movie}/sets?fresh=true").json()
    assert found["sets"] == [] and found["missing"] == {"tpdb": "Turn on ThePosterDB under Settings › Sources"}
    assert found["errors"] == {"ThePosterDB": "Turn on ThePosterDB under Settings › Sources"}  # its linked set cannot be read
    assert client.get(f"/api/items/{show}/sets").json()["errors"] == {}
    assert (await tasks.check_sets())["checked"] == 0  # the check waits until it is on again
    assert (await tasks.check_sets([movie]))["failed"] == 1 and binding.get(movie)["note"].startswith("Turn on ThePosterDB")
    with pytest.raises(SourceError, match="Turn on ThePosterDB"):
        await collection_posters.tpdb_search("Dune")
    assert "tpdb" not in asked(world)
    settings.set("tpdb_enabled", True)
    assert (await tasks.check_sets())["checked"] == 1 and not (binding.get(movie)["note"] or "").startswith("Turn on")


def test_switches_in_the_settings(world, client):  # noqa: F811
    values = client.get("/api/settings").json()["values"]
    assert {name: values[f"{name}_enabled"] for name in services.SERVICES} == {
        name: name != "flaresolverr" for name in services.SERVICES}
    saved = client.post("/api/settings", json={"radarr_enabled": False, "flaresolverr_enabled": True, "trakt_enabled": True})
    assert saved.json()["saved"] == ["flaresolverr_enabled", "radarr_enabled", "trakt_enabled"]
    values = client.get("/api/settings").json()["values"]
    assert values["radarr_enabled"] is False and values["radarr_key"] is True  # still stored
    assert values["radarr_url"] == "http://radarr.test:7878" and values["flaresolverr_enabled"] is True
    assert client.get("/api/overview").json()["steps"]["sources"]
    client.post("/api/settings", json={"mediux_enabled": False, "tpdb_enabled": False})
    assert not client.get("/api/overview").json()["steps"]["sources"]  # nowhere to get posters from
    log = {row["message"] for row in db.get().query("SELECT message FROM events WHERE area='settings'")}
    assert log == {"Radarr off", "FlareSolverr on", "MediUX off", "ThePosterDB off"}  # Trakt was on already
    for wrong in (None, "false", 2, 1.0, []):
        assert client.post("/api/settings", json={"radarr_enabled": wrong}).status_code == 400, wrong


def test_online_images_say_what_is_missing(world, client):  # noqa: F811
    _, movie = setup_library(world, client)
    settings.update({"tmdb_enabled": False, "fanart_key": ""})
    online = client.get(f"/api/items/{movie}/online?slot=m:{movie}").json()["sources"]
    assert [(row["key"], row["missing"]) for row in online] == [
        ("tmdb", "Turn on TMDB under Settings › Sources"), ("fanart", "Set up fanart.tv under Settings › Sources"), ("tvmaze", None)]


def test_followed_designers_are_not_read_while_mediux_is_off(world, client):  # noqa: F811
    settings.set("mediux_enabled", False)
    response = client.post("/api/mediux/follows/refresh")
    assert response.status_code == 409 and response.json()["detail"] == "Turn on MediUX under Settings › Sources"
    assert not world.router.log


def test_connections_can_be_tested_before_the_switch_is_saved(world, client):  # noqa: F811
    settings.update({switch: False for switch in services.SWITCHES})
    for name in ("mediux", "tpdb", "tmdb", "fanart", "mdblist", "trakt", "radarr", "sonarr", "tautulli", "tracearr", "discord"):
        assert client.post(f"/api/test/{name}", json={}).json()["ok"], name
    settings.update({key: "" for service in services.SERVICES.values() for key in service.needs})
    for name in ("tmdb", "fanart", "mdblist", "trakt", "flaresolverr", "discord"):
        assert client.post(f"/api/test/{name}", json={}).json() == {"ok": False, "message": "Nothing entered yet"}
    for name in ("radarr", "sonarr", "tautulli", "tracearr"):
        assert client.post(f"/api/test/{name}", json={}).json()["message"].endswith("address and API key are required")
