"""Overlays: the badges, the values behind them, dry run, going live, keeping them current, taking them off."""
import hashlib
import io
import json
import os
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageChops

from app import config, db, imaging
from app.overlays import draw, engine, store, values
from app.posters import apply, backup, detect, library, tasks
from app.posters.apply import Assignment
from app.web import overlays as overlay_api
from tests.fakes.images import poster_for
from tests.test_plex_files import upload_ref


def slot(slot_id):
    return db.get().one("SELECT * FROM slots WHERE id=?", (slot_id,))


def item(key):
    return db.get().one("SELECT * FROM items WHERE key=?", (key,))


def pixels(data: bytes, box: tuple[int, int, int, int]) -> list:
    img = Image.open(io.BytesIO(data)).convert("RGB")
    width = img.width
    scaled = tuple(round(v * width / 1000) for v in box)
    return list(img.crop(scaled).resize((8, 8)).get_flattened_data())


def differs(a: list, b: list, limit: int = 30) -> bool:
    return any(abs(x - y) > limit for pa, pb in zip(a, b) for x, y in zip(pa, pb))


# -- the badges ---------------------------------------------------------------------------------------
def test_badges():
    assert [draw.rating_text(v) for v in (7.84, 7, 10.0)] == ["7.8", "7.0", "10.0"]
    assert draw.rating_badge(7.0).fill == draw.GREEN and draw.rating_badge(6.9).fill == draw.AMBER
    assert draw.rating_badge(5.0).fill == draw.AMBER and draw.rating_badge(4.9).fill == draw.RED
    assert draw.rating_badge(6.0).color == draw.INK and draw.rating_badge(8.0).color == draw.WHITE
    assert draw.quality_parts("4k,hdr,dovi") == ("4K", "DV") and draw.quality_parts("hdr") == ("HDR",)
    assert draw.quality_parts("") == () and draw.quality_badge("", "tr") is None
    assert draw.quality_parts("4k,hdr,dovi", dovi=False) == ("4K", "HDR")
    assert draw.quality_parts("dovi", dovi=False) == ("HDR",)  # Dolby Vision is HDR

    clean = poster_for("dune", "DUNE")
    badges = [draw.rating_badge(7.8, "tl"), draw.quality_badge("4k,dovi", "br", "l")]
    drawn = draw.render(clean, ".jpg", badges)
    assert Image.open(io.BytesIO(drawn)).size == Image.open(io.BytesIO(clean)).size
    # The corners named carry a badge, the middle and the other corners do not change.
    assert differs(pixels(clean, (40, 40, 130, 120)), pixels(drawn, (40, 40, 130, 120)))
    assert differs(pixels(clean, (850, 1370, 960, 1460)), pixels(drawn, (850, 1370, 960, 1460)))
    assert not differs(pixels(clean, (870, 40, 960, 120)), pixels(drawn, (870, 40, 960, 120)))
    assert not differs(pixels(clean, (300, 600, 700, 900)), pixels(drawn, (300, 600, 700, 900)))
    # Two in one corner stack; PNG stays PNG; a preview is scaled down.
    stacked = draw.render(clean, ".jpg", [draw.rating_badge(7.8, "tl"), draw.quality_badge("4k", "tl")])
    assert differs(pixels(clean, (40, 160, 130, 230)), pixels(stacked, (40, 160, 130, 230)))
    png = draw.render(poster_for("dune", "DUNE", fmt="PNG"), ".png", badges)
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    assert Image.open(io.BytesIO(draw.render(clean, ".jpg", badges, width=300))).width == 300


def badge_box(width: int, height: int) -> tuple[int, int, int, int]:
    """Where an amber rating badge lands on a grey poster of that size."""
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), (90, 90, 90)).save(buffer, format="PNG")
    drawn = Image.open(io.BytesIO(draw.render(buffer.getvalue(), ".png", [draw.rating_badge(6.0)]))).convert("RGB")
    amber = Image.new("RGB", drawn.size, draw.AMBER)
    mask = ImageChops.difference(drawn, amber).convert("L").point(lambda v: 255 if v < 40 else 0)
    return mask.getbbox()


def test_badges_sit_in_what_plex_shows():
    """Plex crops other shapes to the middle 2:3 area: the badge keeps its size and distance there."""
    assert draw.visible(1000, 1500) == (0, 0, 1000, 1500)
    assert draw.visible(1000, 1497) == (0, 0, 1000, 1497)  # close enough to 2:3
    assert draw.visible(1200, 1500) == (100, 0, 1000, 1500)
    assert draw.visible(1000, 1700) == (0, 100, 1000, 1500)
    normal, wide, tall = badge_box(1000, 1500), badge_box(1200, 1500), badge_box(1000, 1700)
    assert normal[:2] == (35, 35)
    assert wide[:2] == (135, 35) and tall[:2] == (35, 135)
    assert normal[2] - normal[0] == wide[2] - wide[0] == tall[2] - tall[0]
    assert normal[3] - normal[1] == wide[3] - wide[1] == tall[3] - tall[1]


def test_options():
    # Off until switched on: a library without saved options draws nothing.
    assert store.normalise(None)["rating"] == {"on": False, "source": "mdblist", "corner": "tl", "size": "m"}
    assert not any(options["on"] for options in store.normalise(None).values())
    assert store.normalise({"quality": {"on": False}})["quality"] == {"on": False, "dovi": True, "corner": "tr",
                                                                       "size": "m"}
    assert store.normalise({"quality": {"dovi": 0}})["quality"]["dovi"] is False
    for bad in ({"rating": {"source": "netflix"}}, {"quality": {"corner": "middle"}}, {"rating": {"size": "xl"}}):
        with pytest.raises(store.ConfigError):
            store.normalise(bad)


# -- values ---------------------------------------------------------------------------------------------
@pytest.fixture
async def titles(world):
    """Dune with a poster file and every rating, Arrival without file, Blank without rating; a show."""
    world.mdblist.ratings.update({
        "movie:438631": {"imdb": (8.0, 900000), "score": 79, "tomatoes": 83, "popcorn": 90, "tmdb": 77, "trakt": 81,
                         "letterboxd": 78},
        "movie:329865": {"imdb": (7.9, 800000), "score": 48},
        "show:95396": {"imdb": (8.7, 300000), "score": 66},
    })
    world.dune = world.plex.add_movie("Dune", 2021, "438631")
    world.arrival = world.plex.add_movie("Arrival", 2016, "329865")
    world.blank = world.plex.add_movie("Blank", 2020, "999999")
    world.show = world.plex.add_show("Severance", 2022, "95396", "371980", seasons=[1, 2])
    world.plex.set_video(world.dune, resolution="4k", hdr=True, dovi=True)
    world.plex.set_video(world.blank, resolution="4k")
    await world.enable_libraries()
    await library.sync()
    await apply.apply(world.dune, [Assignment(f"m:{world.dune}", upload_ref("movie", name="dune-set"))],
                      "manual", "manual")
    world.dune_file = world.media / "movies" / "Dune (2021)" / "poster.jpg"
    for key in ("1", "2"):  # switched on, as on the Overlays page
        store.save(key, {"rating": {"on": True}, "quality": {"on": True}})
    return world


async def test_values(titles):
    world = titles
    result = await values.refresh_ratings("1")
    assert result["asked"] == 3 and result["configured"]
    dune = item(world.dune)
    assert [values.rating(dune, source) for source in store.SOURCES] == [7.9, 8.0, 7.7, 8.1, 7.8, 8.3]
    assert values.rating(item(world.arrival), "mdblist") == 4.8 and values.rating(item(world.arrival), "tmdb") is None
    assert values.rating(item(world.blank), "imdb") is None
    assert (await values.refresh_ratings("1"))["asked"] == 0  # fresh for a week
    await values.refresh_ratings("2")
    assert values.rating(item(world.show), "imdb") == 8.7

    await values.refresh_video("1")
    assert [item(key)["video"] for key in (world.dune, world.arrival, world.blank)] == ["4k,hdr,dovi", "", "4k"]
    # A show counts when most of its episodes do: three of four in 4K, two of four in HDR.
    episodes = [e["ratingKey"] for e in world.plex.episodes.values() if e["show"] == world.show]
    for key in episodes[:3]:
        world.plex.set_video(key, resolution="4k")
    for key in episodes[:2]:
        world.plex.set_video(key, hdr=True)
    await values.refresh_video("2")
    assert item(world.show)["video"] == "4k" and item(world.show)["episodes"] == 4
    # A Plex that does not know the Dolby Vision filter lists everything for it: left out.
    world.plex.video_filters.discard("dovi")
    world.plex.episode_prefix = True  # and filters episodes only with "episode."
    await values.refresh_video("1", force=True)
    await values.refresh_video("2", force=True)
    assert item(world.dune)["video"] == "4k,hdr" and values.unsupported("1") == ["dovi"]
    assert item(world.show)["video"] == "4k"


# -- dry run, live, and back ----------------------------------------------------------------------------
async def test_dry_run_live_and_back(titles):
    world = titles
    clean = world.dune_file.read_bytes()
    summary = await engine.run("1")
    assert (summary["titles"], summary["with_overlays"], summary["pending"], summary["plex_posters"],
            summary["no_values"], summary["drawn"], summary["live"]) == (3, 3, 3, 2, 0, 0, False)
    assert world.dune_file.read_bytes() == clean and not db.get().scalar("SELECT COUNT(*) FROM overlay_state")

    world.plex.refreshes.clear()
    summary = await engine.go_live("1")
    assert summary["written"] == 3 and summary["drawn"] == 3 and store.library("1")["mode"] == "live"
    drawn = world.dune_file.read_bytes()
    stamp = imaging.read_stamp(drawn)
    assert stamp["ov"] == "7.9 MDBList, 4K DV" and stamp["src"] == "upload"
    state = store.state(f"m:{world.dune}")
    original = config.DATA_DIR / "originals" / "1" / "movie-tmdb-438631" / f"poster-{hashlib.sha1(clean).hexdigest()[:12]}.jpg"
    assert state["original"] == str(original) and original.read_bytes() == clean
    assert slot(f"m:{world.dune}")["written_sha1"] == hashlib.sha1(drawn).hexdigest()
    assert world.dune in world.plex.refreshes
    # Arrival had no file: Plex' poster became the file, with the badge. Blank: 4K only.
    arrival = slot(f"m:{world.arrival}")
    assert imaging.read_stamp_file(arrival["file"])["ov"] == "4.8 MDBList"
    assert db.get().scalar("SELECT origin FROM history WHERE slot_id=? AND action='write'", (arrival["id"],)) == "plex_file"
    assert imaging.read_stamp_file(slot(f"m:{world.blank}")["file"])["ov"] == "4K"
    # The folder scan knows the files; the backup and Match existing see the clean poster.
    library.scan_files()
    assert slot(f"m:{world.dune}")["mode"] == "manual"
    copy = backup.find(item(world.dune), "movie", None)
    assert copy and copy.read_bytes() == clean
    assert (await detect._local_hashes(item(world.dune)))[f"m:{world.dune}"]["p"] == imaging.hashes(clean)["p"]
    assert (await engine.run("1"))["written"] == 0  # nothing changed

    # A new value, new options: drawn again from the original.
    world.mdblist.ratings["movie:438631"]["score"] = 64
    db.get().execute("UPDATE media_cache SET ratings_at=0 WHERE tmdb_id=438631")
    assert (await engine.run("1"))["written"] == 1
    assert imaging.read_stamp_file(world.dune_file)["ov"] == "6.4 MDBList, 4K DV"
    store.save("1", {"rating": {"on": True, "source": "imdb", "corner": "br"}, "quality": {"on": False}})
    summary = await engine.run("1")
    assert summary["written"] == 3  # Dune and Arrival with IMDb, Blank back to its original (4K only)
    assert imaging.read_stamp_file(world.dune_file)["ov"] == "8.0 IMDb"
    blank = slot(f"m:{world.blank}")
    assert "ov" not in (imaging.read_stamp_file(blank["file"]) or {}) and store.state(blank["id"]) is None

    # Off again: every poster gets its original back, byte for byte.
    result = await engine.remove("1")
    assert result["restored"] == 2 and store.library("1")["mode"] == "dry_run"
    assert world.dune_file.read_bytes() == clean
    assert not db.get().scalar("SELECT COUNT(*) FROM overlay_state") and not original.exists()
    library.scan_files()
    assert slot(f"m:{world.dune}")["mode"] == "manual"


@pytest.mark.parametrize("change", ["replace", "delete"])
async def test_remove_checks_the_current_file_even_before_a_scan(titles, change):
    await engine.go_live("1")
    poster = titles.dune_file
    stat = poster.stat()
    replacement = poster_for("new-artwork")
    if change == "replace":
        # Some sync tools preserve timestamps and the file size.
        replacement = replacement.ljust(stat.st_size, b"\0")
        poster.write_bytes(replacement)
        os.utime(poster, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    else:
        poster.unlink()
    result = await engine.remove("1")
    assert result["restored"] == 2
    current = slot(f"m:{titles.dune}")
    if change == "replace":
        assert poster.read_bytes() == replacement
        assert current["mode"] == "extern" and current["file_sha1"] == hashlib.sha1(replacement).hexdigest()
    else:
        assert not poster.exists() and current["file"] is None


async def test_redraw_does_not_clobber_a_replacement_during_render(titles, monkeypatch):
    await engine.go_live("1")
    store.save("1", {"rating": {"on": True, "corner": "bl"}})
    replacement = poster_for("new-artwork")
    compose = engine.compose

    def replace_during_render(*args):
        titles.dune_file.write_bytes(replacement)
        return compose(*args)

    monkeypatch.setattr(engine, "compose", replace_during_render)
    await engine.run("1")
    assert titles.dune_file.read_bytes() == replacement
    assert slot(f"m:{titles.dune}")["mode"] == "extern"


@pytest.mark.parametrize("same", [True, False])
async def test_editions_recover_their_own_originals(titles, same):
    first = titles.dune_file.read_bytes()
    second = first if same else poster_for("other-edition")
    key = titles.plex.add_movie("Dune", 2021, "438631", folder="Other edition")
    other = titles.media / "movies" / "Other edition" / "poster.jpg"
    other.write_bytes(second)
    await library.sync()
    assert (await engine.go_live("1"))["written"] == 4
    for movie, expected in [(titles.dune, first), (key, second)]:
        assert Path(store.state(f"m:{movie}")["original"]).read_bytes() == expected
    assert (await engine.remove("1"))["restored"] == 4
    assert titles.dune_file.read_bytes() == first and other.read_bytes() == second
    assert store.stats()["files"] == 0


async def test_missing_original_warns_and_keeps_recovery_state(titles):
    await engine.go_live("1")
    slot_id = f"m:{titles.dune}"
    original = Path(store.state(slot_id)["original"])
    clean = original.read_bytes()
    original.unlink()
    result = await overlay_api._remove("1")
    assert "1 original missing" in result["message"]
    assert result["lost"] == 1 and result["restored"] == 2
    assert store.state(slot_id) and imaging.read_stamp_file(titles.dune_file)["ov"]
    # Maintenance must not replace the last clean backup with the still-drawn poster.
    await backup.run()
    assert backup.find(item(titles.dune), "movie", None).read_bytes() == clean
    original.parent.mkdir(parents=True, exist_ok=True)
    original.write_bytes(clean)
    assert (await engine.remove("1"))["restored"] == 1
    assert titles.dune_file.read_bytes() == clean


async def test_unreadable_poster_keeps_the_original_for_retry(titles, monkeypatch):
    clean = titles.dune_file.read_bytes()
    await engine.go_live("1")
    drawn = titles.dune_file.read_bytes()
    path_open = Path.open

    def deny_read(path, *args, **kwargs):
        if path == titles.dune_file:
            raise PermissionError("Temporary read failure")
        return path_open(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", deny_read)
        result = await overlay_api._remove("1")
    assert "1 failed" in result["message"]
    assert result["failed"] == 1 and result["restored"] == 2
    assert titles.dune_file.read_bytes() == drawn
    assert Path(store.state(f"m:{titles.dune}")["original"]).read_bytes() == clean
    assert (await engine.remove("1"))["restored"] == 1
    assert titles.dune_file.read_bytes() == clean


async def test_posters_written_while_live(titles):
    world = titles
    await engine.go_live("1")
    slot_id = f"m:{world.dune}"
    first = store.state(slot_id)["original"]
    # A new poster: drawn on at once, the clean one kept, the one before archived without overlays.
    await apply.apply(world.dune, [Assignment(slot_id, upload_ref("movie", name="dune-new"))], "manual", "manual")
    state = store.state(slot_id)
    assert state["original"] != first and imaging.read_stamp_file(world.dune_file)["ov"] == "7.9 MDBList, 4K DV"
    assert imaging.strip_stamp(Path(state["original"]).read_bytes()) == poster_for("dune-new", "UP")
    entry = db.get().one("SELECT * FROM history WHERE slot_id=? AND action='write' ORDER BY id DESC LIMIT 1", (slot_id,))
    assert "ov" not in (imaging.read_stamp_file(entry["archived"]) or {})
    # Restoring the archived poster draws on it once.
    await apply.restore(entry["id"])
    assert imaging.read_stamp_file(world.dune_file)["ov"] == "7.9 MDBList, 4K DV"
    assert "ov" not in (imaging.read_stamp_file(store.state(slot_id)["original"]) or {})

    # Replaced in the folder by someone else: that file is the new original.
    world.dune_file.write_bytes(poster_for("dune-hand", "HAND"))
    library.scan_files()
    assert slot(slot_id)["mode"] == "extern"
    assert (await engine.run("1"))["written"] == 1
    assert imaging.strip_stamp(Path(store.state(slot_id)["original"]).read_bytes()) == poster_for("dune-hand", "HAND")
    library.scan_files()
    assert slot(slot_id)["source"] == "extern"  # still the hand-made file, now with overlays

    # Removed on purpose: no file comes back for the overlays.
    await apply.remove_file(world.dune, slot_id)
    assert store.state(slot_id) is None and not world.dune_file.exists()
    summary = await engine.run("1")
    assert summary["removed"] == 1 and not world.dune_file.exists()

    # Gone from the folder (Radarr's upgrade): the backup brings the clean poster, drawn on again.
    arrival = slot(f"m:{world.arrival}")
    clean = Path(store.state(arrival["id"])["original"]).read_bytes()
    Path(arrival["file"]).unlink()
    summary = await tasks.check_folders()
    assert summary.get("restored") == 1
    assert imaging.read_stamp_file(arrival["file"])["ov"] == "4.8 MDBList"
    restored = Path(store.state(arrival["id"])["original"]).read_bytes()
    assert imaging.strip_stamp(restored) == imaging.strip_stamp(clean)  # stamped anew when written


# -- the API -----------------------------------------------------------------------------------------
@pytest.fixture
def client(titles):
    config.SCHEDULER = False
    from app.main import create_app

    with TestClient(create_app(), headers={"X-Programarr": "1"}) as test_client:
        yield test_client


def wait_job(client, job_id, timeout=20):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] not in ("queued", "running"):
            return job
        time.sleep(0.05)
    raise AssertionError("Job runs too long")


def settled(client, key: str, timeout=20) -> dict:
    """The library's view once the run started by saving is over."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        view = client.get(f"/api/overlays/{key}").json()
        if not view["running"]:
            return view
        time.sleep(0.05)
    raise AssertionError("Run takes too long")


def test_api(titles, client):
    world = titles
    db.get().execute("DELETE FROM overlay_libraries")  # as after installing
    page = client.get("/api/overlays").json()
    assert [(lib["key"], lib["mode"], lib["drawn"]) for lib in page["libraries"]] == [("1", "dry_run", 0),
                                                                                      ("2", "dry_run", 0)]
    assert page["mdblist"] and page["sources"][0] == {"value": "mdblist", "label": "MDBList score"}
    view = client.get("/api/overlays/1").json()
    assert view["saved"] is False and not view["running"] and view["config"]["rating"]["source"] == "mdblist"
    assert not view["config"]["rating"]["on"] and not view["config"]["quality"]["on"]  # off until switched on
    assert view["loaded"] == {"rating": False, "quality": False, "status": True}  # Radarr asked by the page
    assert {sample["title"] for sample in view["samples"]} == {"Dune", "Arrival", "Blank"}
    assert client.get("/api/overlays/9").status_code == 404

    # Saving runs: the values the badges need, then the counts.
    switched = {**view["config"], "rating": {**view["config"]["rating"], "on": True},
                "quality": {**view["config"]["quality"], "on": True}}
    saved = client.put("/api/overlays/1", json=switched).json()
    assert saved["saved"] and saved["running"]
    view = settled(client, "1")
    assert view["loaded"] == {"rating": True, "quality": True, "status": True}
    dune = next(sample for sample in view["samples"] if sample["title"] == "Dune")
    assert (dune["rating"], dune["quality"], dune["has_file"], dune["drawn"]) == (7.9, "4K DV", True, None)
    assert view["summary"]["pending"] == 3 and view["mode"] == "dry_run"
    job = wait_job(client, client.post("/api/overlays/1/run").json()["job"])
    assert job["status"] == "done" and job["result"]["message"] == "Dry run: 3 posters would change"

    config_ = {**view["config"], "rating": {**view["config"]["rating"], "source": "imdb"}}
    saved = client.put("/api/overlays/1", json=config_).json()
    assert saved["saved"] and saved["config"]["rating"]["source"] == "imdb"
    assert client.put("/api/overlays/1", json={**config_, "rating": {**config_["rating"], "corner": "x"}}).status_code == 422
    settled(client, "1")

    image = client.get(f"/img/overlay/{world.dune}", params={"o": json.dumps(config_), "w": 300})
    assert image.status_code == 200 and image.headers["content-type"] == "image/jpeg"
    assert Image.open(io.BytesIO(image.content)).width == 300
    broken = client.get(f"/img/overlay/{world.dune}", params={"o": "{not json", "w": 300})
    assert broken.status_code == 200 and broken.content != image.content  # the placeholder

    job = wait_job(client, client.post("/api/overlays/1/live").json()["job"])
    assert job["result"]["message"] == "3 posters written"
    view = client.get("/api/overlays/1").json()
    assert view["mode"] == "live" and view["summary"]["drawn"] == 3
    assert next(s for s in view["samples"] if s["title"] == "Dune")["drawn"] == "8.0 IMDb, 4K DV"
    job = wait_job(client, client.post("/api/overlays/1/remove").json()["job"])
    assert job["result"]["message"] == "3 posters back to the original"  # Arrival's and Blank's: Plex' posters
    assert client.get("/api/overlays/1").json()["mode"] == "dry_run"
