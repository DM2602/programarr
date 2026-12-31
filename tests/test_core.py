"""Sync from Plex, file names, writing, archive, locks and Plex verification."""
import io
import os
import sqlite3
import stat
from pathlib import Path

import pytest

from app import config, db, imaging, settings
from app.posters import apply, library, paths
from app.posters.apply import Assignment
from app.posters.sources.base import ImageRef, SourceError
from tests.fakes.images import poster_for


def upload_ref(kind, season=None, name="upload-1"):
    from app.posters import sources

    image_id = sources.store_upload(poster_for(name, "UP"))
    return ImageRef("upload", image_id, kind, season)


# -- secrets and uploads ------------------------------------------------------
@pytest.mark.parametrize("before", [None, ""])  # no key yet, or an empty file left behind
def test_secret_key_is_private_from_the_first_byte(tmp_path, monkeypatch, before):
    """Also with an open umask and where chmod does nothing: the file is never readable by others."""
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    path = tmp_path / "secret.key"
    if before is not None:
        path.write_text(before)
        path.chmod(0o666)
    monkeypatch.setattr(Path, "chmod", lambda self, mode, **kwargs: None)
    previous = os.umask(0)
    try:
        key = config.secret_key()
    finally:
        os.umask(previous)
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert key and key == path.read_text() == config.secret_key()
    assert list(tmp_path.glob("secret.key*")) == [path]  # nothing left beside it


@pytest.mark.parametrize("image_id", ["", ".", "..", "../secret.key", "a/b.bin", "/etc/hostname", "a\x00b"])
def test_upload_path_stays_in_the_uploads_folder(tmp_path, monkeypatch, image_id):
    from app.posters import sources

    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    (tmp_path / "uploads").mkdir()
    with pytest.raises(SourceError, match="Not a valid upload"):
        sources.upload_path(image_id)


def test_upload_path_rejects_symlink_outside_uploads_folder(tmp_path, monkeypatch):
    from app.posters import sources

    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    (tmp_path / "uploads").mkdir()
    try:
        (tmp_path / "uploads" / "outside").symlink_to(tmp_path / "secret.key")
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"Symlink creation unavailable on this platform: {exc}")
    with pytest.raises(SourceError, match="Not a valid upload"):
        sources.upload_path("outside")


# -- path mapping and names ---------------------------------------------------
def test_path_mapper_longest_prefix():
    mapper = paths.PathMapper([{"plex": "/data", "local": "/a"}, {"plex": "/data/media/tv", "local": "/tv"}])
    assert mapper.to_local("/data/media/tv/Show (2020)") == Path("/tv/Show (2020)")
    assert mapper.to_local("/data/media/movies/X") == Path("/a/media/movies/X")
    assert mapper.to_local("/other/path") == Path("/other/path")
    assert mapper.to_plex("/tv/Show (2020)") == "/data/media/tv/Show (2020)"
    assert mapper.to_local("D:\\Media\\x") == Path("D:/Media/x")


def test_existing_and_target_names(tmp_path):
    show = tmp_path / "Show (2020)"
    season_dir = show / "Season 01"
    season_dir.mkdir(parents=True)
    naming = {"movie": "poster", "show": "poster", "season": "root"}
    place = paths.Place("season", show, season=1, season_folder=season_dir)
    assert paths.target(place, ".jpg", naming) == show / "season01-poster.jpg"
    assert paths.target(place, ".jpg", {**naming, "season": "folder"}) == season_dir / "Season01.jpg"
    assert paths.target(place, ".jpg", {**naming, "season": "root_plain"}) == show / "Season01.jpg"
    specials = paths.Place("season", show, season=0)
    assert paths.target(specials, ".png", naming) == show / "season-specials-poster.png"
    # Specials are season-specials-poster in every mode; with season folders in "Season 00"
    # (preferred over a "Specials" folder).
    assert paths.target(specials, ".png", {**naming, "season": "root_plain"}) == show / "season-specials-poster.png"
    no_folder = paths.target(specials, ".png", {**naming, "season": "folder"})
    assert no_folder == show / "season-specials-poster.png"
    (show / "Specials").mkdir()
    (show / "Season 00").mkdir()
    in_folder = paths.target(specials, ".jpg", {**naming, "season": "folder"})
    assert in_folder == show / "Season 00" / "season-specials-poster.jpg"
    from_plex = paths.Place("season", show, season=0, season_folder=show / "Specials")
    in_specials = paths.target(from_plex, ".jpg", {**naming, "season": "folder"})
    assert in_specials == show / "Specials" / "season-specials-poster.jpg"
    assert paths.renamed_specials(show / "Season 00" / "Season00.JPG") == show / "Season 00" / "season-specials-poster.jpg"
    assert paths.renamed_specials(show / "Season 01" / "Season01.jpg") is None
    # An existing file keeps its name and place
    (season_dir / "Season01.jpg").write_bytes(b"x")
    assert paths.existing(place) == [season_dir / "Season01.jpg"]
    assert paths.target(place, ".jpg", naming) == season_dir / "Season01.jpg"
    assert paths.target(place, ".png", naming) == season_dir / "Season01.png"
    # Show posters and their variants
    (show / "folder.jpg").write_bytes(b"x")
    (show / "poster-2.png").write_bytes(b"x")
    show_place = paths.Place("show", show)
    assert [p.name for p in paths.existing(show_place)] == ["poster-2.png", "folder.jpg"]
    assert [p.name for p in paths.conflicts(show_place, show / "poster-2.jpg")] == ["poster-2.png", "folder.jpg"]


def test_movie_names_shared_folder(tmp_path):
    folder = tmp_path / "movies"
    folder.mkdir()
    naming = {"movie": "poster", "show": "poster", "season": "root"}
    own = paths.Place("movie", folder, video_stem="Film (2020)", shared=False)
    shared = paths.Place("movie", folder, video_stem="Film (2020)", shared=True)
    assert paths.target(own, ".jpg", naming) == folder / "poster.jpg"
    assert paths.target(shared, ".jpg", naming) == folder / "Film (2020).jpg"
    (folder / "poster.jpg").write_bytes(b"x")
    assert paths.existing(shared) == []
    assert paths.video_stem("Film (2020) - cd1.mkv") == "Film (2020)"


# -- sync ---------------------------------------------------------------------
async def test_first_sync_is_baseline_then_new_items(world):
    movie = world.plex.add_movie("Dune", 2021, "438631")
    show = world.plex.add_show("Severance", 2022, "95396", "371980", seasons=[1, 2])
    await world.enable_libraries()
    result = await library.sync()
    assert result.first_sync and not result.new_items and not result.new_seasons
    item = db.get().one("SELECT * FROM items WHERE key=?", (show,))
    assert item["folder"] == "/data/media/tv/Severance (2022)" and item["tmdb_id"] == "95396" and item["tvdb_id"] == "371980"
    assert db.get().scalar("SELECT COUNT(*) FROM slots WHERE item_key=?", (show,)) == 3
    seasons = db.get().query("SELECT number, folder FROM seasons WHERE show_key=? ORDER BY number", (show,))
    assert seasons[0]["folder"].endswith("Severance (2022)/Season 01")
    # Second sync: a new movie and a new season count as new
    new_movie = world.plex.add_movie("Arrival", 2016, "329865")
    world.plex.add_season(show, 3)
    result = await library.sync()
    assert result.new_items == [new_movie]
    assert result.new_seasons == [(show, 3)]
    # A removed item is marked gone
    world.plex.remove_item(movie)
    result = await library.sync()
    assert result.gone == 1
    assert db.get().scalar("SELECT gone FROM items WHERE key=?", (movie,)) == 1


async def test_scan_files_and_naming_detection(world):
    show = world.plex.add_show("Severance", 2022, "95396", seasons=[1])
    root = world.media / "tv" / "Severance (2022)"
    (root / "poster.jpg").write_bytes(poster_for("a"))
    (root / "Season 01" / "Season01.jpg").write_bytes(poster_for("b"))
    await world.enable_libraries()
    await library.sync()
    slot = db.get().one("SELECT * FROM slots WHERE id=?", (f"S:{show}:1",))
    assert Path(slot["file"]).as_posix().endswith("Season 01/Season01.jpg") and slot["source"] == "extern"
    detected = settings.get("naming_detected")
    assert detected["season"] == "folder" and detected["show"] == "poster"
    assert library.naming()["season"] == "folder"


# -- writing --------------------------------------------------------------------
async def test_apply_writes_file_plex_reads_it_and_archive(world):
    show = world.plex.add_show("Severance", 2022, "95396", seasons=[1, 2])
    root = world.media / "tv" / "Severance (2022)"
    (root / "folder.jpg").write_bytes(poster_for("old-folder"))
    (root / "show.png").write_bytes(poster_for("old-show", fmt="PNG"))
    await world.enable_libraries()
    await library.sync()
    world.plex.items[show]["locked"].add("thumb")  # chosen by hand in Plex long ago
    outcomes = await apply.apply(show, [Assignment(f"s:{show}", upload_ref("show"))], "manual", "manual")
    assert outcomes[0].ok, outcomes[0].message
    written = Path(outcomes[0].path)
    assert written == root / "show.jpg"  # keeps the first existing name, extension follows the content
    assert not (root / "folder.jpg").exists() and not (root / "show.png").exists()
    stamp = imaging.read_stamp_file(written)
    assert stamp["src"] == "upload" and stamp["mode"] == "manual"
    # Plex: lock released, refreshed, file selected
    assert show in world.plex.unlocks and show in world.plex.refreshes
    assert world.plex.selected_is_local(show)
    states = await apply.verify(show, [f"s:{show}"])
    assert states[f"s:{show}"] == "ok"
    # Archive and history
    history = db.get().query("SELECT * FROM history WHERE item_key=? AND action='write'", (show,))
    assert len(history) == 1 and history[0]["archived"]
    archived = list(paths.archive_dir(f"s:{show}").iterdir())
    assert {paths.original_name(p) for p in archived} == {"folder.jpg", "show.png"}


async def test_a_failed_write_leaves_the_old_posters(world, monkeypatch):
    show = world.plex.add_show("Severance", 2022, "95396", seasons=[1])
    root = world.media / "tv" / "Severance (2022)"
    (root / "folder.jpg").write_bytes(poster_for("old-folder"))
    (root / "show.png").write_bytes(poster_for("old-show", fmt="PNG"))
    await world.enable_libraries()
    await library.sync()

    def full(path, data):
        raise paths.PathError(f"Write failed (write file): {path}: No space left on device")

    monkeypatch.setattr(paths, "write_atomic", full)
    outcomes = await apply.apply(show, [Assignment(f"s:{show}", upload_ref("show"))], "manual", "manual")
    assert not outcomes[0].ok and "No space left" in outcomes[0].message
    assert (root / "folder.jpg").exists() and (root / "show.png").exists()  # nothing moved away before
    assert not db.get().query("SELECT * FROM history WHERE item_key=? AND action='write'", (show,))


async def test_season_posters_use_plex_names(world):
    show = world.plex.add_show("Andor", 2022, "83867", seasons=[0, 1, 2])
    await world.enable_libraries()
    await library.sync()
    assignments = [Assignment(f"S:{show}:{n}", upload_ref("season", n, f"s{n}")) for n in (0, 1, 2)]
    outcomes = await apply.apply(show, assignments, "manual", "manual")
    assert all(o.ok for o in outcomes)
    names = sorted(Path(o.path).name for o in outcomes)
    assert names == ["Season01.jpg", "Season02.jpg", "season-specials-poster.jpg"]
    root = world.media / "tv" / "Andor (2022)"
    assert (root / "Season 01" / "Season01.jpg").exists()
    assert (root / "Season 00" / "season-specials-poster.jpg").exists()
    for n in (0, 1, 2):
        assert world.plex.selected_is_local(world.plex.season_key(show, n))


async def test_specials_named_season00_are_renamed(world):
    show = world.plex.add_show("Andor", 2022, "83867", seasons=[0, 1])
    other = world.plex.add_show("Severance", 2022, "95396", seasons=[0, 1])
    await world.enable_libraries()
    await library.sync()
    outcomes = await apply.apply(show, [Assignment(f"S:{show}:0", upload_ref("season", 0, "s0"))], "manual", "manual")
    written = Path(outcomes[0].path)
    old = written.with_name("Season00.jpg")
    written.rename(old)  # the name Programarr used until 0.1.1; Plex does not read it
    foreign = world.media / "tv" / "Severance (2022)" / "Season 00" / "Season00.jpg"
    foreign.write_bytes(poster_for("foreign"))  # not written by Programarr: stays
    notes: dict = {"vanished": [], "appeared": []}
    library.scan_files({show, other}, notes)
    assert written.exists() and not old.exists() and foreign.exists()
    slot = db.get().one("SELECT * FROM slots WHERE id=?", (f"S:{show}:0",))
    assert slot["file"] == str(written) and slot["written_sha1"] == slot["file_sha1"]
    assert f"S:{show}:0" in notes["appeared"]
    assert db.get().scalar("SELECT file FROM slots WHERE id=?", (f"S:{other}:0",)) == str(foreign)
    assert db.get().one("SELECT 1 FROM events WHERE message='Renamed Season00.jpg to season-specials-poster.jpg'")


async def test_movie_in_shared_folder_gets_file_name(world):
    world.plex.add_movie("Alien", 1979, "348", folder="Sammlung", file_name="Alien (1979).mkv")
    aliens = world.plex.add_movie("Aliens", 1986, "679", folder="Sammlung", file_name="Aliens (1986).mkv")
    await world.enable_libraries()
    await library.sync()
    outcomes = await apply.apply(aliens, [Assignment(f"m:{aliens}", upload_ref("movie"))], "manual", "manual")
    assert outcomes[0].ok
    assert Path(outcomes[0].path).name == "Aliens (1986).jpg"
    assert world.plex.selected_is_local(aliens)


async def test_restore_and_remove(world):
    movie = world.plex.add_movie("Dune", 2021, "438631")
    folder = world.media / "movies" / "Dune (2021)"
    original = poster_for("original-dune")
    (folder / "poster.jpg").write_bytes(original)
    await world.enable_libraries()
    await library.sync()
    await apply.apply(movie, [Assignment(f"m:{movie}", upload_ref("movie"))], "manual", "manual")
    entry = db.get().one("SELECT id FROM history WHERE item_key=? AND action='write'", (movie,))
    outcomes = await apply.restore(entry["id"])
    assert outcomes[0].ok
    restored = (folder / "poster.jpg").read_bytes()
    assert imaging.strip_stamp(restored) == original
    message = await apply.remove_file(movie, f"m:{movie}")
    assert "archive" in message and not (folder / "poster.jpg").exists()
    world.plex.refresh(movie)
    assert not world.plex.selected_is_local(movie)


async def test_external_change_is_respected(world):
    movie = world.plex.add_movie("Dune", 2021, "438631")
    await world.enable_libraries()
    await library.sync()
    outcomes = await apply.apply(movie, [Assignment(f"m:{movie}", upload_ref("movie"))], "set", "set")
    Path(outcomes[0].path).write_bytes(poster_for("by-hand"))
    library.scan_item(movie)
    slot = db.get().one("SELECT * FROM slots WHERE id=?", (f"m:{movie}",))
    assert slot["mode"] == "extern" and slot["source"] == "extern"


async def test_plex_not_picking_file_is_reported(world):
    movie = world.plex.add_movie("Dune", 2021, "438631")
    await world.enable_libraries()
    await library.sync()
    world.plex.read_local_on_refresh = False
    await apply.apply(movie, [Assignment(f"m:{movie}", upload_ref("movie"))], "manual", "manual")
    states = await apply.verify(movie, [f"m:{movie}"], final=True)
    assert states[f"m:{movie}"] == "pending"
    # Plex may still be busy: no alarm within the first hour
    assert db.get().one("SELECT * FROM reviews WHERE item_key=? AND kind='plex'", (movie,)) is None
    db.get().execute("UPDATE slots SET applied_at=applied_at-7200 WHERE id=?", (f"m:{movie}",))
    assert await apply.recheck_pending() == 1
    review = db.get().one("SELECT * FROM reviews WHERE item_key=? AND kind='plex'", (movie,))
    assert review is not None
    world.plex.read_local_on_refresh = True
    message = await apply.force_local(movie, f"m:{movie}")
    assert "file from the folder" in message
    assert world.plex.selected_is_local(movie) and "thumb" not in world.plex.items[movie]["locked"]


async def test_missing_folder_gives_clear_error(world):
    movie = world.plex.add_movie("Dune", 2021, "438631")
    await world.enable_libraries()
    await library.sync()
    settings.set("path_maps", [{"plex": "/data/media", "local": "/nowhere"}])
    outcomes = await apply.apply(movie, [Assignment(f"m:{movie}", upload_ref("movie"))], "manual", "manual")
    assert not outcomes[0].ok and "Folder not found" in outcomes[0].message
    status = library.folder_status()
    assert status["missing"] == 1


def test_scheduler_due(world):
    import time

    from app import jobs

    now = time.time()
    settings.update({"last_sync": now - 60, "last_set_check": now - 3600, "last_folder_check": now - 3600,
                     "poll_minutes": 15, "set_check_hours": 24})
    assert jobs.due(now) == []
    settings.set("last_sync", now - 16 * 60)
    assert jobs.due(now) == ["sync"]
    settings.set("last_set_check", now - 25 * 3600)
    assert jobs.due(now) == ["sync", "setcheck"]
    settings.set("poll_minutes", 1)  # at least every 5 minutes
    settings.set("last_sync", now - 120)
    assert "sync" not in jobs.due(now)
    settings.set("setup_done", False)
    assert jobs.due(now) == []


def test_fresh_database_and_backup_before_upgrade(tmp_path, monkeypatch):
    database = db.Database(tmp_path / "programarr.db")
    assert database.scalar("PRAGMA user_version") == db.SCHEMA_VERSION == 23
    database.close()
    # A file from version 1: copied before the migration, data kept, the list and flow tables added.
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript(db.SCHEMA_V1 + "\nPRAGMA user_version=1;")
    conn.execute("INSERT INTO items (key, type, title, show_status) VALUES ('1', 'show', 'Old', 'ended')")
    conn.commit()
    conn.close()
    database = db.Database(path)
    assert database.scalar("PRAGMA user_version") == db.SCHEMA_VERSION
    assert database.one("SELECT title, show_status FROM items WHERE key='1'") == {"title": "Old", "show_status": "ended"}
    assert (tmp_path / "programarr-pre-v1.db").exists()
    tables = {row["name"] for row in database.query("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"media_cache", "parser_runs", "parser_entries", "parser_overrides", "exclusions",
            "flows", "flow_runs", "flow_trace", "arr_exclusions", "collections", "collection_items",
            "franchises"} <= tables
    database.close()
    # A file from version 2 (match log in use): only the flow tables come in, the runs stay.
    path = tmp_path / "v2.db"
    conn = sqlite3.connect(path)
    conn.executescript(db.SCHEMA_V1 + db.SCHEMA_V2 + "\nPRAGMA user_version=2;")
    conn.execute("INSERT INTO parser_runs (source, source_ref, status) VALUES ('mdblist', 'mdblist:x', 'ok')")
    conn.commit()
    conn.close()
    database = db.Database(path)
    assert database.scalar("PRAGMA user_version") == db.SCHEMA_VERSION
    assert database.scalar("SELECT COUNT(*) FROM parser_runs") == 1
    assert (tmp_path / "programarr-pre-v2.db").exists()
    database.close()
    # A file from version 5 (collections in use): only the franchise table comes in.
    path = tmp_path / "v5.db"
    conn = sqlite3.connect(path)
    conn.executescript(db.SCHEMA_V1 + db.SCHEMA_V2 + db.SCHEMA_V3 + db.SCHEMA_V4 + db.SCHEMA_V5
                       + "\nPRAGMA user_version=5;")
    conn.execute("INSERT INTO collections (library_key, name_template) VALUES ('1', 'Trending')")
    conn.commit()
    conn.close()
    database = db.Database(path)
    assert database.scalar("PRAGMA user_version") == db.SCHEMA_VERSION
    assert database.scalar("SELECT name_template FROM collections") == "Trending"
    assert database.scalar("SELECT COUNT(*) FROM franchises") == 0
    assert (tmp_path / "programarr-pre-v5.db").exists()
    database.close()
    # A file from version 6 (franchise posters in use): the rows stay and may be set by automation.
    path = tmp_path / "v6.db"
    conn = sqlite3.connect(path)
    conn.executescript(db.SCHEMA_V1 + db.SCHEMA_V2 + db.SCHEMA_V3 + db.SCHEMA_V4 + db.SCHEMA_V5 + db.SCHEMA_V6
                       + "\nPRAGMA user_version=6;")
    conn.execute("INSERT INTO franchises (guid, library_key, title) VALUES ('plex://collection/a', '1', 'Dune Filmreihe')")
    conn.commit()
    conn.close()
    database = db.Database(path)
    assert database.scalar("PRAGMA user_version") == db.SCHEMA_VERSION
    assert database.one("SELECT title, existing FROM franchises") == {"title": "Dune Filmreihe", "existing": 0}
    database.close()
    # A file from version 7 (collections in use): shown as before, all year, Plex' sort titles, no saved order.
    path = tmp_path / "v7.db"
    conn = sqlite3.connect(path)
    conn.executescript(db.SCHEMA_V1 + db.SCHEMA_V2 + db.SCHEMA_V3 + db.SCHEMA_V4 + db.SCHEMA_V5 + db.SCHEMA_V6
                       + db.SCHEMA_V7 + "\nPRAGMA user_version=7;")
    conn.execute("INSERT INTO collections (library_key, name_template, show_home) VALUES ('1', 'Trending', 1)")
    conn.commit()
    conn.close()
    database = db.Database(path)
    assert database.scalar("PRAGMA user_version") == db.SCHEMA_VERSION
    assert database.one("SELECT show_home, active, active_dates, active_days, sort_title FROM collections") == {
        "show_home": 1, "active": 1, "active_dates": None, "active_days": None, "sort_title": None}
    assert database.scalar("SELECT COUNT(*) FROM hub_order") == 0
    assert (tmp_path / "programarr-pre-v7.db").exists()
    database.close()
    # A file from version 8 (Home screen in use): no overlays yet, ratings and video asked for again.
    path = tmp_path / "v8.db"
    conn = sqlite3.connect(path)
    conn.executescript(db.SCHEMA_V1 + db.SCHEMA_V2 + db.SCHEMA_V3 + db.SCHEMA_V4 + db.SCHEMA_V5 + db.SCHEMA_V6
                       + db.SCHEMA_V7 + db.SCHEMA_V8 + "\nPRAGMA user_version=8;")
    conn.execute("INSERT INTO hub_libraries (library_key, rotation) VALUES ('1', 'every:1d')")
    conn.execute("INSERT INTO items (key, type, title) VALUES ('5', 'movie', 'Dune')")
    conn.commit()
    conn.close()
    database = db.Database(path)
    assert database.scalar("PRAGMA user_version") == db.SCHEMA_VERSION
    assert database.scalar("SELECT rotation FROM hub_libraries") == "every:1d"
    assert database.one("SELECT video, video_at, episodes FROM items") == {"video": None, "video_at": None,
                                                                          "episodes": None}
    assert database.scalar("SELECT COUNT(*) FROM overlay_libraries") == 0
    assert (tmp_path / "programarr-pre-v8.db").exists()
    database.close()
    # A file from version 9 (overlays in use): the options stay, dates from Radarr and Sonarr come later.
    path = tmp_path / "v9.db"
    conn = sqlite3.connect(path)
    conn.executescript(db.SCHEMA_V1 + db.SCHEMA_V2 + db.SCHEMA_V3 + db.SCHEMA_V4 + db.SCHEMA_V5 + db.SCHEMA_V6
                       + db.SCHEMA_V7 + db.SCHEMA_V8 + db.SCHEMA_V9 + "\nPRAGMA user_version=9;")
    conn.execute("INSERT INTO overlay_libraries (library_key, mode, config) VALUES ('1', 'live', '{}')")
    conn.execute("INSERT INTO items (key, type, title, video) VALUES ('5', 'movie', 'Dune', '4k')")
    conn.commit()
    conn.close()
    database = db.Database(path)
    assert database.scalar("PRAGMA user_version") == db.SCHEMA_VERSION
    assert database.scalar("SELECT mode FROM overlay_libraries") == "live"
    assert database.one("SELECT video, dates, dates_at FROM items") == {"video": "4k", "dates": None, "dates_at": None}
    assert (tmp_path / "programarr-pre-v9.db").exists()
    database.close()
    # A file from version 10: titles and seasons found before wait for no automation.
    path = tmp_path / "v10.db"
    conn = sqlite3.connect(path)
    conn.executescript(db.SCHEMA_V1 + db.SCHEMA_V2 + db.SCHEMA_V3 + db.SCHEMA_V4 + db.SCHEMA_V5 + db.SCHEMA_V6
                       + db.SCHEMA_V7 + db.SCHEMA_V8 + db.SCHEMA_V9 + db.SCHEMA_V10 + "\nPRAGMA user_version=10;")
    conn.execute("INSERT INTO items (key, type, title, is_new) VALUES ('5', 'movie', 'Dune', 1)")
    conn.execute("INSERT INTO seasons (key, show_key, number) VALUES ('7', '6', 1)")
    conn.execute("INSERT INTO collections (library_key, name_template, error) VALUES ('1', 'Trending', 'Plex down')")
    conn.commit()
    conn.close()
    database = db.Database(path)
    assert database.scalar("PRAGMA user_version") == db.SCHEMA_VERSION
    assert database.scalar("SELECT auto_pending FROM items") == 0 and database.scalar("SELECT auto_pending FROM seasons") == 0
    assert database.one("SELECT membership_library, mirror_complete, push_pending FROM collections") == {
        "membership_library": "1", "mirror_complete": 0, "push_pending": 1}
    assert (tmp_path / "programarr-pre-v10.db").exists()
    database.close()
    # A file from version 12: MediUX' token and its old addresses go, an address set by hand stays.
    path = tmp_path / "v12.db"
    conn = sqlite3.connect(path)
    conn.executescript("".join(getattr(db, f"SCHEMA_V{n}") for n in range(1, 13)) + "\nPRAGMA user_version=12;")
    conn.executemany("INSERT INTO settings (key, value) VALUES (?, ?)",
                     [("mediux_token", '"abc"'), ("mediux_api", '"https://images.mediux.io"'),
                      ("mediux_site", '"https://mediux.example"')])
    conn.execute("INSERT INTO items (key, type, title) VALUES ('5', 'movie', 'Dune')")
    conn.execute("INSERT INTO bindings (item_key, source, set_key, set_url) "
                 "VALUES ('5', 'mediux', 'movie:41627', 'https://mediux.pro/sets/41627')")
    conn.commit()
    conn.close()
    database = db.Database(path)
    # v16 clears legacy overrides for fixed upstream URLs (including mediux_site).
    assert database.query("SELECT key, value FROM settings WHERE key LIKE 'mediux%'") == []
    assert database.scalar("SELECT set_url FROM bindings") == "https://mediux.io/sets/41627"
    database.close()
    # A file from version 15: legacy overrides for fixed upstream URLs are removed on upgrade.
    path = tmp_path / "v15.db"
    conn = sqlite3.connect(path)
    conn.executescript("".join(getattr(db, f"SCHEMA_V{n}") for n in range(1, 16)) + "\nPRAGMA user_version=15;")
    conn.executemany("INSERT INTO settings (key, value) VALUES (?, ?)",
                     [("mediux_api", '"https://evil.test"'), ("mediux_site", '"https://evil-site.test"'),
                      ("tmdb_api", '"https://evil-tmdb.test"'), ("flixpatrol_base", '"https://evil-fp.test"'),
                      ("plex_url", '"http://plex.local:32400"')])
    conn.commit()
    conn.close()
    from app.posters.sources import mediux

    database = db.init(path)
    settings.reset_cache()
    assert database.scalar("PRAGMA user_version") == db.SCHEMA_VERSION == 23
    assert (tmp_path / "programarr-pre-v15.db").exists()
    for key in settings.FIXED_URLS:
        assert settings.get(key) == settings.DEFAULTS[key]
    assert mediux._api() == "https://api.mediux.io"
    assert mediux._site() == "https://mediux.io"
    assert settings.get("plex_url") == "http://plex.local:32400"
    database.close()
    # A file from version 16: collections and collection_items survive table rebuild, partial unique indexes apply.
    path = tmp_path / "v16.db"
    conn = sqlite3.connect(path)
    conn.executescript("".join(getattr(db, f"SCHEMA_V{n}") for n in range(1, 17)) + "\nPRAGMA user_version=16;")
    conn.execute("INSERT INTO flows (id, name, graph, version, enabled, dry_run) VALUES (1, 'F', '{}', 1, 1, 1)")
    conn.execute("INSERT INTO media_cache (id, kind, tmdb_id, title) VALUES (10, 'movie', 100, 'Dune')")
    conn.execute("INSERT INTO collections (id, flow_id, node_id, library_key, name_template, title, plex_key) "
                 "VALUES (5, 1, 'col1', '1', 'Top', 'Top', '500')")
    conn.execute("INSERT INTO collection_items (collection_id, media_id, position, state, item_key) "
                 "VALUES (5, 10, 1, 'in_plex', '700')")
    conn.commit()
    conn.close()
    database = db.Database(path)
    assert database.scalar("PRAGMA user_version") == db.SCHEMA_VERSION
    assert (tmp_path / "programarr-pre-v16.db").exists()
    row = database.one("SELECT id, title, plex_key, group_dimension, group_id, pending_create FROM collections WHERE id=5")
    assert row == {"id": 5, "title": "Top", "plex_key": "500", "group_dimension": None,
                   "group_id": None, "pending_create": None}
    items = database.query("SELECT collection_id, media_id, item_key FROM collection_items")
    assert items == [{"collection_id": 5, "media_id": 10, "item_key": "700"}]
    # Ordinary uniqueness still enforced
    with pytest.raises(sqlite3.IntegrityError):
        database.execute("INSERT INTO collections (flow_id, node_id, library_key, name_template) "
                         "VALUES (1, 'col1', '1', 'Dup')")
    # Multiple grouped children allowed for one (flow_id, node_id) with distinct group_id
    database.execute("INSERT INTO collections (flow_id, node_id, library_key, name_template, group_dimension, group_id) "
                     "VALUES (1, 'grp1', '1', '{group}', 'decade', '1990s')")
    database.execute("INSERT INTO collections (flow_id, node_id, library_key, name_template, group_dimension, group_id) "
                     "VALUES (1, 'grp1', '1', '{group}', 'decade', '2000s')")
    with pytest.raises(sqlite3.IntegrityError):
        database.execute("INSERT INTO collections (flow_id, node_id, library_key, name_template, group_dimension, group_id) "
                         "VALUES (1, 'grp1', '1', '{group}', 'decade', '1990s')")
    database.close()
    # A file from version 17: franchises and linked movies stay as they are, no franchise has a set yet.
    path = tmp_path / "v17.db"
    conn = sqlite3.connect(path)
    conn.executescript("".join(getattr(db, f"SCHEMA_V{n}") for n in range(1, 18)) + "\nPRAGMA user_version=17;")
    conn.execute("INSERT INTO franchises (guid, library_key, title, tmdb_id) VALUES ('plex://collection/a', '1', 'Dune', 726871)")
    conn.execute("INSERT INTO bindings (item_key, source, set_key) VALUES ('7', 'mediux', 'collection:500')")
    conn.commit()
    conn.close()
    database = db.Database(path)
    assert database.scalar("PRAGMA user_version") == db.SCHEMA_VERSION
    assert database.scalar("SELECT tmdb_id FROM franchises") == 726871
    assert database.scalar("SELECT set_key FROM bindings") == "collection:500"
    assert database.scalar("SELECT COUNT(*) FROM franchise_sets") == 0
    assert (tmp_path / "programarr-pre-v17.db").exists()
    database.close()
    # A file from version 18: copied before the migration, data kept, PERF-01 composite indexes added.
    path_v18 = tmp_path / "v18.db"
    conn = sqlite3.connect(path_v18)
    conn.executescript("".join(getattr(db, f"SCHEMA_V{n}") for n in range(1, 19)) + "\nPRAGMA user_version=18;")
    conn.execute("INSERT INTO items (key, library_key, type, title, tmdb_id, gone) VALUES ('42', '1', 'movie', 'Kept', '555', 0)")
    conn.execute("INSERT INTO history (at, item_key, slot_id, action) VALUES (1, '42', 'm:42', 'write')")
    conn.execute("INSERT INTO reviews (item_key, kind, status) VALUES ('42', 'new_item', 'open')")
    conn.commit()
    conn.close()
    database = db.Database(path_v18)
    assert database.scalar("PRAGMA user_version") == db.SCHEMA_VERSION == 23
    assert database.scalar("SELECT title FROM items WHERE key='42'") == "Kept"
    assert database.scalar("SELECT action FROM history WHERE slot_id='m:42'") == "write"
    assert database.scalar("SELECT status FROM reviews WHERE item_key='42'") == "open"
    assert (tmp_path / "programarr-pre-v18.db").exists()
    indexes = {row["name"] for row in database.query("SELECT name FROM sqlite_master WHERE type='index'")}
    assert {"history_slot_id", "reviews_item_status", "items_tmdb", "items_tvdb", "items_imdb"} <= indexes
    database.close()
    # A file from version 19: copied before migration, existing collections kept with smart=0 defaults.
    path_v19 = tmp_path / "v19.db"
    conn = sqlite3.connect(path_v19)
    conn.executescript("".join(getattr(db, f"SCHEMA_V{n}") for n in range(1, 20)) + "\nPRAGMA user_version=19;")
    conn.execute("INSERT INTO collections (id, library_key, name_template, title, plex_key, show_home) "
                 "VALUES (7, '1', 'Favorites', 'Favorites', '888', 1)")
    conn.commit()
    conn.close()
    database = db.Database(path_v19)
    assert database.scalar("PRAGMA user_version") == db.SCHEMA_VERSION == 23
    assert (tmp_path / "programarr-pre-v19.db").exists()
    assert database.one("SELECT title, plex_key, show_home, smart, smart_rule, smart_query "
                        "FROM collections WHERE id=7") == {
        "title": "Favorites", "plex_key": "888", "show_home": 1,
        "smart": 0, "smart_rule": None, "smart_query": None,
    }
    database.close()
    # A file from version 20: copied before migration, a saved smart collection goes on with the server account.
    path_v20 = tmp_path / "v20.db"
    conn = sqlite3.connect(path_v20)
    conn.executescript("".join(getattr(db, f"SCHEMA_V{n}") for n in range(1, 21)) + "\nPRAGMA user_version=20;")
    conn.execute("INSERT INTO collections (id, library_key, name_template, title, plex_key, show_shared, smart, smart_query) "
                 "VALUES (8, '1', 'Unwatched', 'Unwatched', '889', 1, 1, 'type=1&unwatched=1')")
    conn.commit()
    conn.close()
    database = db.Database(path_v20)
    assert database.scalar("PRAGMA user_version") == db.SCHEMA_VERSION == 23
    assert (tmp_path / "programarr-pre-v20.db").exists()
    assert database.one("SELECT title, plex_key, show_shared, smart, smart_query, play_state "
                        "FROM collections WHERE id=8") == {
        "title": "Unwatched", "plex_key": "889", "show_shared": 1, "smart": 1, "smart_query": "type=1&unwatched=1",
        "play_state": "server",
    }
    database.close()
    monkeypatch.setattr(db, "SCHEMA_VERSION", 1)
    with pytest.raises(RuntimeError, match="newer Programarr"):
        db.Database(path)


def test_v21_upgrade_leaves_existing_flows_unbound(tmp_path):
    path = tmp_path / "v21.db"
    with sqlite3.connect(path) as conn:
        conn.executescript("".join(getattr(db, f"SCHEMA_V{n}") for n in range(1, 22)) + "\nPRAGMA user_version=21;")
        conn.execute("INSERT INTO flows (id, name, graph) VALUES (1, 'Local', '{}')")
    conn.close()
    database = db.Database(path)
    try:
        assert database.scalar("PRAGMA user_version") == db.SCHEMA_VERSION
        assert database.scalar("SELECT name FROM flows") == "Local"
        assert database.scalar("SELECT COUNT(*) FROM playlist_outputs") == 0
        database.execute("INSERT INTO playlist_outputs VALUES (1, 'p', 'server', 'owner', '800', NULL)")
        database.execute("DELETE FROM flows WHERE id=1")
        assert database.scalar("SELECT COUNT(*) FROM playlist_outputs") == 0
    finally:
        database.close()


def test_v22_upgrade_holds_no_exclusions(tmp_path):
    path = tmp_path / "v22.db"
    with sqlite3.connect(path) as conn:
        conn.executescript("".join(getattr(db, f"SCHEMA_V{n}") for n in range(1, 23)) + "\nPRAGMA user_version=22;")
        conn.execute("INSERT INTO arr_exclusions (service, external_id, arr_id, title, state) "
                     "VALUES ('radarr', 360920, 4, 'The Grinch', 'synced')")
    conn.close()
    database = db.Database(path)
    try:
        assert database.scalar("PRAGMA user_version") == db.SCHEMA_VERSION == 23
        assert (tmp_path / "programarr-pre-v22.db").exists()
        assert database.one("SELECT external_id, arr_id, state, missing_at FROM arr_exclusions") == {
            "external_id": 360920, "arr_id": 4, "state": "synced", "missing_at": None}
    finally:
        database.close()


def test_write_works_when_share_refuses_chmod(tmp_path, monkeypatch):
    """NFS/SMB shares with squashed users refuse chmod although writing works (Unraid)."""
    import os as _os

    def refuse(*_args, **_kwargs):
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(_os, "chmod", refuse)
    target = tmp_path / "show.jpg"
    target.write_bytes(b"old")
    archived = paths.archive(target, "s:1", move=False)
    paths.write_atomic(target, b"new")
    assert target.read_bytes() == b"new" and archived.read_bytes() == b"old"
    assert not [p for p in tmp_path.iterdir() if p.name.startswith(".")]


def test_write_error_names_step_and_user(tmp_path):
    with pytest.raises(paths.PathError) as info:
        paths.write_atomic(tmp_path / "missing" / "show.jpg", b"x")
    assert "create file" in str(info.value)
    if os.name == "posix":
        assert "UID" in str(info.value)


def test_query_in_runs_in_chunks(tmp_path, monkeypatch):
    database = db.init(tmp_path / "chunks.db")
    database.execute("CREATE TABLE numbers (n INTEGER PRIMARY KEY, kind TEXT)")
    database.executemany("INSERT INTO numbers VALUES (?, ?)", [(n, "even" if n % 2 == 0 else "odd") for n in range(10)])
    # Far more values than SQLite allows in one statement
    assert database.query_in("SELECT n FROM numbers WHERE n IN ({marks})", range(40000, 80000)) == []
    monkeypatch.setattr(db, "IN_CHUNK", 3)
    rows = database.query_in("SELECT n FROM numbers WHERE kind=? AND n IN ({marks}) AND n < ?", range(10),
                             before=["even"], after=[7])
    assert sorted(row["n"] for row in rows) == [0, 2, 4, 6]


def test_no_await_inside_a_transaction():
    """db.transaction() holds a thread lock, which keeps other threads out but not other tasks on the event
    loop: an await inside would let them run statements in the open transaction, or fail to BEGIN."""
    import ast

    import app

    offenders = []
    for path in Path(app.__file__).parent.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.With) or not any(
                    isinstance(item.context_expr, ast.Call) and isinstance(item.context_expr.func, ast.Attribute)
                    and item.context_expr.func.attr == "transaction" for item in node.items):
                continue
            todo = list(node.body)
            while todo:
                inner = todo.pop()
                if isinstance(inner, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                    continue
                if isinstance(inner, (ast.Await, ast.AsyncFor, ast.AsyncWith)):
                    offenders.append(f"{path.name}:{inner.lineno}")
                todo.extend(ast.iter_child_nodes(inner))
    assert offenders == []


def _jpeg_parts(data: bytes) -> tuple[bytes, bytes]:
    """SOI and the rest of a JPEG Pillow wrote: APP0 (JFIF) right after the start."""
    assert data[:4] == b"\xff\xd8\xff\xe0"
    length = int.from_bytes(data[4:6], "big")
    return data[:4 + length], data[4 + length:]


def test_jpeg_stamp_handles_fill_bytes_and_markers_without_length():
    from PIL import Image

    original = poster_for("fill", "FB")
    head, rest = _jpeg_parts(original)
    # Fill bytes before a marker and a marker without length (TEM) are allowed in the header
    head = head[:2] + b"\xff\xff" + head[2:]
    padded = head + b"\xff\xff\xff\x01" + b"\xff\xff" + rest
    stamped = imaging.stamp(padded, ".jpg", {"src": "upload"})
    assert imaging.read_stamp(stamped) == {"src": "upload"}
    assert stamped.startswith(head)  # after JFIF, which stays first
    restamped = imaging.stamp(stamped, ".jpg", {"src": "tmdb"})
    assert imaging.read_stamp(restamped) == {"src": "tmdb"}
    assert imaging.strip_stamp(restamped) == padded  # one stamp at a time, the rest byte for byte
    assert Image.open(io.BytesIO(imaging.stamp(original, ".jpg", {"src": "x"}))).size == Image.open(
        io.BytesIO(original)).size


def test_jpeg_stamp_leaves_broken_headers_intact():
    original = poster_for("broken", "BR")
    head, rest = _jpeg_parts(original)
    broken = head + b"\xff\xe1\x00\x01" + rest  # APP1 with a length below 2
    stamped = imaging.stamp(broken, ".jpg", {"src": "upload"})
    assert stamped.replace(stamped[len(head):stamped.index(b"\xff\xe1\x00\x01")], b"") == broken
    assert imaging.strip_stamp(stamped) == stamped  # unreadable header: nothing is cut out
    truncated = original[:len(head)] + b"\xff\xfe\x10\x00programarr"  # a segment longer than the file
    assert imaging.strip_stamp(truncated) == truncated
    assert imaging.read_stamp(truncated) is None
    assert imaging.stamp(truncated, ".jpg", {"src": "x"}).endswith(truncated[len(head):])


def test_png_stamp_replacement_preserves_other_metadata():
    from PIL import Image, PngImagePlugin

    metadata = PngImagePlugin.PngInfo()
    metadata.add_itxt("Description", 'PROGRAMARR {"src":"unrelated"}')
    original = io.BytesIO()
    Image.new("RGB", (20, 30)).save(original, format="PNG", pnginfo=metadata)
    data = original.getvalue()
    assert imaging.read_stamp(data) is None

    stamped = imaging.stamp(data, ".png", {"src": "upload"})
    assert imaging.read_stamp(stamped) == {"src": "upload"}
    restamped = imaging.stamp(stamped, ".png", {"src": "tmdb"})
    assert imaging.read_stamp(restamped) == {"src": "tmdb"}
    assert imaging.strip_stamp(restamped) == data
