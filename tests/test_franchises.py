"""Franchise posters: Plex' own collections from TMDB's movie collections, with posters drawn here."""
import io

import pytest
from PIL import Image

from app import db, imaging, settings
from app.collections import franchise_poster as art
from app.collections import franchises
from app.posters import library, tasks
from tests.fakes.images import poster_for
from tests.test_web import client, run, wait_job  # noqa: F401 - fixture and helpers

# -- names, lines and drawing ------------------------------------------------------------------------

def test_names_from_plex():
    assert art.default_title("Mission: Impossible Filmreihe", "Filmreihe") == "Mission Impossible"
    assert art.default_title("Harry Potter Collection", "Filmreihe") == "Harry Potter"  # not translated on TMDB
    assert art.default_title("Der Hobbit – Filmreihe", "Filmreihe") == "Der Hobbit"
    assert art.default_title("Alien Saga", "Saga") == "Alien"
    assert art.default_title("Filmreihe", "Filmreihe") == "Filmreihe"
    assert art.detect_label(["Dune Filmreihe", "Harry Potter Filmreihe", "Kingsman Collection"]) == "Filmreihe"
    assert art.detect_label(["Alien"]) == art.detect_label([]) == "Collection"


def test_lines_and_size():
    mission = art.layout("Mission Impossible")
    assert (mission.lines, mission.size, mission.baselines) == (["MISSION", "IMPOSSIBLE"], 125, [1024, 1157])
    assert art.layout("Star Wars").lines == ["STAR WARS"]
    assert art.layout("Fluch der Karibik").lines == ["FLUCH DER", "KARIBIK"]  # as even as fits
    narnia = art.layout("Die Chroniken von Narnia")
    assert narnia.lines == ["DIE", "CHRONIKEN", "VON NARNIA"] and narnia.size == 125  # three lines before smaller
    long = art.layout("Ich – Einfach unverbesserlich")
    assert long.lines == ["ICH – EINFACH", "UNVERBESSERLICH"] and long.size < 125
    assert long.fitted and not long.overflow
    assert all(art.line_width(line, long.size) <= art.MAX_WIDTH for line in long.lines)
    # Set by hand: line breaks and size as typed; a fourth line joins the third.
    manual = art.layout("Mission\nImpossible", 110)
    assert (manual.lines, manual.size, manual.fitted) == (["MISSION", "IMPOSSIBLE"], 110, False)
    assert manual.baselines == [1157 - 117, 1157]
    assert art.layout("a\nb\nc\nd").lines == ["A", "B", "C D"]
    assert art.layout("Unverbesserlichunverbesserlichkeiten", 125).overflow


def test_drawing():
    base = art.background(poster_for("background"))
    data = art.render(base, art.layout("Mission Impossible"), "Filmreihe", stamp={"franchise": "plex://collection/x"})
    image = Image.open(io.BytesIO(data)).convert("RGB")
    assert image.size == (1000, 1500)
    assert imaging.read_stamp(data)["franchise"] == "plex://collection/x"
    red = image.getpixel((200, 1223))
    assert red[0] > 230 and red[1] < 40 and red[2] < 40
    assert image.getpixel((400, 1219))[0] < 120  # the line is 7 px high
    # Letters on the baselines: MISSION's first stem, FILMREIHE's F.
    assert min(image.getpixel((110, 990))) > 220 and min(image.getpixel((100, 1290))) > 200
    # The shade: the top as it was, the bottom dark.
    assert image.getpixel((500, 100)) == pytest.approx(base.getpixel((500, 100)), abs=6)
    bottom = sum(image.getpixel((500, 1490))) / sum(base.getpixel((500, 1490)) or (1,))
    assert bottom < 0.2


def test_background_is_filled_into_the_poster():
    wide = io.BytesIO()
    Image.new("RGB", (1920, 1080), (90, 20, 20)).save(wide, "JPEG")
    image = art.background(wide.getvalue())
    assert image.size == (1000, 1500)
    with pytest.raises(imaging.ImageError):
        art.background(b"not an image")


# -- with Plex and TMDB ------------------------------------------------------------------------------

MISSION = [(954, "Mission: Impossible", "1996-05-22"), (56292, "Mission: Impossible – Phantom Protokoll", "2011-12-07")]


@pytest.fixture
async def series(world):
    """Two Mission: Impossible movies and Dune in Plex; TMDB knows both series. Plex made the franchises."""
    settings.set("automation", False)
    for tmdb_id, title, date in MISSION:
        world.plex.add_movie(title, int(date[:4]), str(tmdb_id))
    world.plex.add_movie("Dune", 2021, "438631")
    world.tmdb.add_collection(87359, "Mission: Impossible Filmreihe", MISSION)
    world.tmdb.add_collection(726871, "Dune Filmreihe", [(438631, "Dune", "2021-09-15")], textless=False)
    await world.enable_libraries()
    await library.sync()
    keys = {item["title"]: key for key, item in world.plex.items.items()}
    world.keys = keys
    world.mission = world.plex.add_collection(
        "1", "Mission: Impossible Filmreihe", [keys[title] for _, title, _ in MISSION], automatic=True)
    return world


def franchise(title: str) -> dict:
    return db.get().one("SELECT * FROM franchises WHERE title=?", (title,))


async def test_new_franchise_waits_for_apply(series):
    world = series
    agent = world.plex.collections[world.mission]["poster"]
    result = await franchises.sync()
    assert result["prepared"] == 1 and result["applied"] == 0
    row = franchise("Mission: Impossible Filmreihe")
    assert franchises.state(row) == "review" and row["tmdb_id"] == 87359 and row["mode"] == "auto"
    # The proposal: the best rated textless poster, the collection's here.
    assert franchises.stored_ref(row).image_id == "/collection-87359-xx-a.jpg" and row["background_auto"] == 1
    assert franchises.poster_path(row["id"]).exists() and row["render_key"]
    assert world.plex.collections[world.mission]["poster"] == agent  # nothing written without automation
    assert franchises.review_count() == 1

    await franchises.apply(row["id"])
    made = world.plex.collections[world.mission]
    assert made["poster"] == franchises.poster_path(row["id"]).read_bytes()
    assert "thumb" in made["locked"]  # Plex' agent leaves it alone
    row = franchise("Mission: Impossible Filmreihe")
    assert franchises.state(row) == "applied" and row["applied_to"] == world.mission
    assert row["applied_poster"].startswith("upload://posters/")
    calls = len(world.plex.collection_calls)
    await franchises.sync()
    assert world.plex.collection_calls[calls:] == []  # nothing to do


async def test_automation_kept_posters_and_changes_in_plex(series):
    world = series
    settings.set("automation", True)
    agent = world.plex.collections[world.mission]["poster"]
    # What a library has when Programarr first lists it waits for Apply, even with automation on.
    result = await tasks.sync_and_process()
    assert result["franchises"]["applied"] == 0 and result["franchises"]["prepared"] == 1
    assert franchises.state(franchise("Mission: Impossible Filmreihe")) == "review"
    assert world.plex.collections[world.mission]["poster"] == agent
    assert world.discord.titles() == []
    assert franchise("Mission: Impossible Filmreihe")["existing"] == 1

    # Franchises Plex makes later get their poster right away; one with a poster uploaded in Plex keeps it.
    dune = world.plex.add_collection("1", "Dune Filmreihe", [world.keys["Dune"]], automatic=True)
    own = world.plex.add_collection("1", "Alien Filmreihe", [world.keys["Dune"]], automatic=True)
    world.plex.upload_collection_poster(own, poster_for("own alien"))
    result = await franchises.sync()
    assert result["applied"] == 1
    assert franchises.state(franchise("Dune Filmreihe")) == "applied"
    assert world.plex.collections[dune]["poster"] == franchises.poster_path(franchise("Dune Filmreihe")["id"]).read_bytes()
    assert franchise("Alien Filmreihe")["mode"] == "plex"
    assert world.plex.collections[own]["poster"] == poster_for("own alien")
    assert world.discord.titles() == ["Poster for Dune"]
    assert franchises.state(franchise("Mission: Impossible Filmreihe")) == "review"  # still waiting

    # Applied by hand once, it follows along from then on.
    await franchises.apply(franchise("Mission: Impossible Filmreihe")["id"])
    # Plex makes the collection again (new key, same guid): the poster goes to the new one.
    del world.plex.collections[world.mission]
    again = world.plex.add_collection("1", "Mission: Impossible Filmreihe",
                                      [world.keys[title] for _, title, _ in MISSION], automatic=True)
    await franchises.sync()
    row = franchise("Mission: Impossible Filmreihe")
    assert row["plex_key"] == again and franchises.state(row) == "applied"
    assert world.plex.collections[again]["poster"] == franchises.poster_path(row["id"]).read_bytes()

    # Another label: drawn again and applied again.
    settings.set("franchise_label", "Saga")
    assert franchises.state(franchise("Mission: Impossible Filmreihe")) == "review"
    await franchises.sync()
    assert franchises.state(franchise("Mission: Impossible Filmreihe")) == "applied"
    settings.set("franchise_label", "")

    # Someone picks TMDB's poster in Plex: Programarr leaves it from then on.
    world.plex.choose_collection_poster(again, "agent")
    result = await franchises.sync()
    assert result["kept"] == 1 and franchise("Mission: Impossible Filmreihe")["mode"] == "plex"
    calls = len(world.plex.collection_calls)
    await franchises.sync()
    assert world.plex.collection_calls[calls:] == []

    # Gone from Plex: hidden, the settings stay.
    del world.plex.collections[again]
    await franchises.refresh()
    assert franchise("Mission: Impossible Filmreihe")["in_plex"] == 0
    assert [row["title"] for row in franchises.rows()] == ["Alien Filmreihe", "Dune Filmreihe"]


async def test_failures(series):
    world = series
    settings.set("franchise_posters", False)
    assert await franchises.sync() == {"franchises": 0, "prepared": 0, "applied": 0, "kept": 0, "failed": 0}
    settings.set("franchise_posters", True)
    # No textless poster for Dune at all: a backdrop of the series, cut to the middle.
    world.tmdb.no_textless.add("movie:438631")
    world.plex.add_collection("1", "Dune Filmreihe", [world.keys["Dune"]], automatic=True)
    # A movie TMDB knows no series for.
    world.plex.add_movie("Alien", 1979, "348")
    await library.sync()
    alien_key = next(key for key, item in world.plex.items.items() if item["title"] == "Alien")
    world.plex.add_collection("1", "Alien Filmreihe", [alien_key], automatic=True)
    result = await franchises.sync()
    assert result["prepared"] == 2 and result["failed"] == 1
    assert franchises.stored_ref(franchise("Dune Filmreihe")).image_id == "/collection-726871-xx-backdrop.jpg"
    alien = franchise("Alien Filmreihe")
    assert franchises.state(alien) == "failed" and alien["error"] == "TMDB has no collection for these movies"
    tried = alien["tried_at"]
    await franchises.sync()
    assert franchise("Alien Filmreihe")["tried_at"] == tried  # tried again after a day
    settings.set("tmdb_key", "")
    with pytest.raises(franchises.FranchiseError, match="Set up TMDB under Settings › Sources"):
        await franchises.collection_id(alien)


# -- API ---------------------------------------------------------------------------------------------

def test_api(series, client):  # noqa: F811
    world = series
    page = client.get("/api/franchises").json()
    assert page["preparing"] and page["enabled"] and not page["automation"]
    proposals_made(client)
    page = client.get("/api/franchises").json()
    assert not page["preparing"] and page["counts"] == {"review": 1, "applied": 0, "plex": 0, "failed": 0}
    (brief,) = page["franchises"]
    assert brief["name"] == "Mission Impossible" and brief["state"] == "review" and brief["count"] == 2
    assert brief["library"] == "Filme" and brief["image"].startswith(f"/img/franchise/{brief['id']}?v=")
    assert client.get(brief["image"]).headers["content-type"] == "image/jpeg"
    assert client.get("/api/overview").json()["todo"]["franchises_review"] == 1

    fid = brief["id"]
    detail = client.get(f"/api/franchises/{fid}").json()
    assert detail["auto_title"] == "Mission Impossible" and detail["label"] == "Filmreihe"
    assert detail["poster_title"] is None and detail["poster_size"] is None and detail["background_auto"]
    assert detail["layout"] == {"lines": ["MISSION", "IMPOSSIBLE"], "size": 125, "fitted": True, "overflow": False}
    assert detail["tmdb_url"] == "https://www.themoviedb.org/collection/87359"
    assert detail["background_source"] == "TMDB" and client.get(detail["background"]).status_code == 200
    assert Image.open(io.BytesIO(client.get(detail["poster"]).content)).size == (1000, 1500)

    layout = client.get(f"/api/franchises/{fid}/layout", params={"title": "Mission\nImpossible\nForever", "size": 100})
    assert layout.json() == {"lines": ["MISSION", "IMPOSSIBLE", "FOREVER"], "size": 100, "fitted": False,
                             "overflow": False}

    backgrounds = client.get(f"/api/franchises/{fid}/backgrounds").json()
    assert [group["key"] for group in backgrounds["groups"]] == ["collection", "movie-954", "movie-56292", "backdrops"]
    assert backgrounds["groups"][1]["title"] == "Mission: Impossible" and backgrounds["groups"][1]["year"] == 1996
    assert backgrounds["proposal"] == backgrounds["groups"][0]["images"][0]["token"]
    chosen = backgrounds["groups"][2]["images"][0]

    preview = client.get(f"/img/franchise/{fid}/preview", params={"title": "Mission\nImpossible", "size": 90,
                                                                   "bg": chosen["token"]})
    assert preview.headers["content-type"] == "image/jpeg"
    assert Image.open(io.BytesIO(preview.content)).size == (1000, 1500)
    assert client.get(f"/img/franchise/{fid}/preview", params={"bg": "forged"}).headers["content-type"].startswith(
        "image/svg")

    assert client.post(f"/api/franchises/{fid}/apply", json={"size": 20}).status_code == 400
    job = run(client, "POST", f"/api/franchises/{fid}/apply",
              json={"title": "Mission\nImpossible", "size": 110, "background": chosen["token"]})
    assert job["status"] == "done", job
    row = franchises.get(fid)
    assert row["poster_title"] == "Mission\nImpossible" and row["poster_size"] == 110 and not row["background_auto"]
    assert franchises.stored_ref(row).image_id == "/movie-56292-xx.jpg"
    assert world.plex.collections[world.mission]["poster"] == franchises.poster_path(fid).read_bytes()
    detail = client.get(f"/api/franchises/{fid}").json()
    assert detail["state"] == "applied" and detail["layout"]["size"] == 110

    # The name from Plex again (typed as it is): follows a rename there. Back to the proposal.
    job = run(client, "POST", f"/api/franchises/{fid}/apply", json={"title": "mission impossible", "proposal": True})
    assert job["status"] == "done"
    row = franchises.get(fid)
    assert row["poster_title"] is None and row["poster_size"] is None and row["background_auto"] == 1
    assert franchises.stored_ref(row).image_id == "/collection-87359-xx-a.jpg"

    kept = client.post(f"/api/franchises/{fid}/keep").json()
    assert kept["state"] == "plex" and kept["image"].startswith(f"/img/plex-collection/{world.mission}?v=")
    assert client.get(kept["image"]).headers["content-type"] == "image/jpeg"
    assert client.get("/api/franchises/999").status_code == 404

    # Apply all: every franchise waiting for it.
    world.plex.add_collection("1", "Dune Filmreihe", [world.keys["Dune"]], automatic=True)
    client.get("/api/franchises")
    proposals_made(client)
    job = run(client, "POST", "/api/franchises/apply")
    assert job["status"] == "done" and job["result"]["applied"] == 1
    assert franchises.state(franchise("Dune Filmreihe")) == "applied"

    settings_view = client.get("/api/settings").json()
    assert settings_view["franchise_label"] == "Filmreihe" and settings_view["values"]["franchise_posters"] is True
    client.post("/api/settings", json={"franchise_label": "  Die   Saga  "})
    assert settings.get("franchise_label") == "Die Saga"


def proposals_made(client) -> None:  # noqa: F811
    """Until the background job that makes the proposals is done."""
    job = db.get().one("SELECT id FROM jobs WHERE kind='franchises' ORDER BY id DESC LIMIT 1")
    assert job, "no job for the proposals"
    assert wait_job(client, job["id"])["status"] == "done"
