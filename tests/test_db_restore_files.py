"""Poster files that are newer than the database, as after going back to a backup of it: Programarr recognises what it wrote
since, so no clean poster, no link to a set and no choice made by hand gets lost."""
import io
import shutil
import sqlite3
import time
from contextlib import closing
from pathlib import Path

import pytest
from PIL import Image

from app import db, imaging, settings
from app.overlays import engine, store
from app.posters import apply, backup, binding, catalog, library, tasks
from app.posters.apply import Assignment
from app.posters.sources.base import ImageRef
from tests.fakes.images import poster_for
from tests.test_overlays import item, slot, titles  # noqa: F401 - fixture and helpers
from tests.test_plex_files import upload_ref


class Past:
    """Keeps the database of now and brings it back later; an hour goes by after each step."""

    def __init__(self, folder: Path, monkeypatch):
        self.copy, self.offset = folder / "past.db", 0
        real = time.time
        monkeypatch.setattr(db, "now", lambda: int(real()) + self.offset)

    def keep(self, hour: bool = True) -> None:
        with closing(sqlite3.connect(self.copy)) as copy:
            db.get().conn.backup(copy)
        if hour:
            self.hour()

    def hour(self) -> None:
        self.offset += 3600

    def back(self) -> None:
        self.hour()
        path = db.get().path
        db.get().close()
        shutil.copyfile(self.copy, path)
        db.init(path)
        settings.reset_cache()


@pytest.fixture
def past(tmp_path, monkeypatch):
    return Past(tmp_path, monkeypatch)


def outside_changes() -> list[str]:
    return [row["message"] for row in db.get().query("SELECT message FROM events WHERE message LIKE '%outside%'")]


def clean(path: Path | str) -> bytes:
    """The picture of a poster without overlays, whatever its stamp says."""
    data = Path(path).read_bytes()
    assert "ov" not in (imaging.read_stamp(data) or {}), f"{path} carries overlays"
    return imaging.strip_stamp(data)


def as_version_0_1_5(monkeypatch) -> None:
    """Up to then the stamp of a poster did not say when its overlays were drawn."""
    stamp = imaging.stamp
    monkeypatch.setattr(imaging, "stamp", lambda data, ext, info: stamp(
        data, ext, {name: value for name, value in info.items() if name != "d"}))


def backup_copy(key: str) -> Path | None:
    return backup.find(item(key), "movie", None)


# -- posters with overlays --------------------------------------------------------------------------------
async def test_overlays_drawn_again_since(titles, past):  # noqa: F811
    dune, before = f"m:{titles.dune}", titles.dune_file.read_bytes()
    await engine.go_live("1")
    past.keep()
    titles.mdblist.ratings["movie:438631"]["score"] = 64
    db.get().execute("UPDATE media_cache SET ratings_at=0 WHERE tmdb_id=438631")
    assert (await engine.run("1"))["written"] == 1
    newer = titles.dune_file.read_bytes()
    past.back()
    known = slot(dune)
    assert store.state(dune)["drawn_sha1"] != known["file_sha1"] or known["file_size"] != len(newer)

    await tasks.check_folders()
    now = slot(dune)
    assert {key: now[key] for key in ("mode", "source", "image_id", "applied_at", "designer")} == \
        {key: known[key] for key in ("mode", "source", "image_id", "applied_at", "designer")}
    assert now["written_sha1"] == now["file_sha1"] == store.state(dune)["drawn_sha1"] and store.in_place(dune)
    assert not outside_changes() and titles.dune_file.read_bytes() == newer
    await backup.run()
    assert clean(backup_copy(titles.dune)) == imaging.strip_stamp(before)
    # The next pass draws it with the values this database has, and the clean poster comes back.
    assert (await engine.run("1"))["written"] == 1
    assert (await engine.remove("1"))["lost"] == 0
    assert titles.dune_file.read_bytes() == before


async def test_overlays_that_0_1_5_drew_again_since(titles, past, monkeypatch):  # noqa: F811
    """They look like a poster edited by hand, and nothing may overwrite that. It is settled with the next poster."""
    as_version_0_1_5(monkeypatch)
    dune = f"m:{titles.dune}"
    await engine.go_live("1")
    past.keep()
    titles.mdblist.ratings["movie:438631"]["score"] = 64
    db.get().execute("UPDATE media_cache SET ratings_at=0 WHERE tmdb_id=438631")
    assert (await engine.run("1"))["written"] == 1
    newer = titles.dune_file.read_bytes()
    past.back()
    await tasks.check_folders()
    assert slot(dune)["mode"] == "extern" and len(outside_changes()) == 1
    await engine.run("1")
    assert titles.dune_file.read_bytes() == newer
    await apply.apply(titles.dune, [Assignment(dune, upload_ref("movie", name="dune-new"))], "manual", "manual")
    assert store.in_place(dune) and slot(dune)["mode"] == "manual"


@pytest.mark.parametrize("version", ["0.1.5", "this"])
async def test_new_poster_with_overlays_since(titles, past, monkeypatch, version):  # noqa: F811
    if version == "0.1.5":
        as_version_0_1_5(monkeypatch)
    dune = f"m:{titles.dune}"
    await engine.go_live("1")
    first = Path(store.state(dune)["original"])
    past.keep()
    await apply.apply(titles.dune, [Assignment(dune, upload_ref("movie", name="dune-new"))], "manual", "manual")
    written = slot(dune)
    assert not first.exists()
    past.back()

    await tasks.check_folders()
    now = slot(dune)
    assert (now["source"], now["mode"]) == ("upload", "manual")
    assert 0 <= written["applied_at"] - now["applied_at"] <= 1  # the stamp is made just before the file is written
    assert now["written_sha1"] == now["file_sha1"] and store.in_place(dune) and not outside_changes()
    await backup.run()
    assert clean(backup_copy(titles.dune)) == poster_for("dune-new", "UP")
    assert (await engine.remove("1"))["lost"] == 0
    assert clean(titles.dune_file) == poster_for("dune-new", "UP")


@pytest.mark.parametrize("originals", [True, False], ids=["original", "backup"])
async def test_overlays_switched_on_since(titles, past, originals):  # noqa: F811
    dune, arrival, before = f"m:{titles.dune}", f"m:{titles.arrival}", titles.dune_file.read_bytes()
    past.keep()
    await engine.go_live("1")  # also saves Plex' poster of Arrival as file
    saved = clean(store.state(arrival)["original"])
    past.back()
    if not originals:  # the clean posters are in the poster backup as well
        shutil.rmtree(store.root())
    assert store.library("1")["mode"] == "dry_run" and not store.state(dune) and not slot(arrival)["file"]

    await tasks.check_folders()
    assert store.in_place(dune) and store.in_place(arrival) and not outside_changes()
    assert slot(dune)["mode"] == "manual" and slot(arrival)["source"] == "plex"
    await backup.run()
    assert clean(backup_copy(titles.dune)) == imaging.strip_stamp(before)
    assert clean(backup_copy(titles.arrival)) == saved
    # Going live again draws each one from its clean poster, taking them off brings that back.
    assert (await engine.go_live("1"))["written"] == 3
    assert (await engine.remove("1"))["restored"] == 3
    assert titles.dune_file.read_bytes() == before and clean(slot(arrival)["file"]) == saved


@pytest.mark.parametrize("poster", ["applied", "found"])
async def test_overlays_drawn_in_the_second_of_the_backup(titles, past, monkeypatch, poster):  # noqa: F811
    dune = f"m:{titles.dune}"
    if poster == "found":
        titles.dune_file.write_bytes(poster_for("dune-hand", "HAND"))
        library.scan_files()
    monkeypatch.setattr(db, "now", lambda: slot(dune)["applied_at"] or 1_800_000_000)
    before, known = titles.dune_file.read_bytes(), outside_changes()
    past.keep(hour=False)
    await engine.go_live("1")
    past.back()

    await tasks.check_folders()
    assert store.in_place(dune) and outside_changes() == known
    assert (await engine.go_live("1"))["written"] and (await engine.remove("1"))["lost"] == 0
    assert titles.dune_file.read_bytes() == before


async def test_a_backup_while_a_poster_is_written(titles, past, monkeypatch):  # noqa: F811
    """It falls between the new poster and what comes after it: the overlays on it are known all the same."""
    dune, hashes = f"m:{titles.dune}", imaging.hashes
    await engine.go_live("1")

    def meanwhile(data: bytes) -> dict:
        past.keep()
        return hashes(data)

    with monkeypatch.context() as patch:
        patch.setattr(imaging, "hashes", meanwhile)
        await apply.apply(titles.dune, [Assignment(dune, upload_ref("movie", name="dune-new"))], "manual", "manual")
    past.back()
    await tasks.check_folders()
    assert store.in_place(dune)
    assert (await engine.remove("1"))["lost"] == 0
    assert clean(titles.dune_file) == poster_for("dune-new", "UP")


async def test_overlays_on_a_poster_found_in_the_folder(titles, past):  # noqa: F811
    """It has no stamp of its own, so only the original tells what was there."""
    dune, by_hand = f"m:{titles.dune}", poster_for("dune-hand", "HAND")
    titles.dune_file.write_bytes(by_hand)
    library.scan_files()
    assert slot(dune)["mode"] == "extern" and slot(dune)["written_sha1"] is None
    past.keep()
    await engine.go_live("1")
    past.back()
    await tasks.check_folders()
    assert slot(dune)["source"] == "extern" and store.in_place(dune)
    await engine.go_live("1")
    past.keep()

    # A second one, while the database still knows the overlays on the first.
    titles.dune_file.write_bytes(poster_for("dune-hand-2", "HAND"))
    library.scan_files()
    assert (await engine.run("1"))["written"] == 1
    past.back()
    await tasks.check_folders()
    assert slot(dune)["source"] == "extern" and store.in_place(dune)
    await engine.remove("1")
    assert titles.dune_file.read_bytes() == poster_for("dune-hand-2", "HAND")


async def test_overlays_taken_off_since(titles, past):  # noqa: F811
    dune, before = f"m:{titles.dune}", titles.dune_file.read_bytes()
    await engine.go_live("1")
    past.keep()
    await engine.remove("1")
    past.back()
    known = slot(dune)
    await tasks.check_folders()
    now = slot(dune)
    assert (now["mode"], now["source"], now["applied_at"]) == (known["mode"], known["source"], known["applied_at"])
    assert now["written_sha1"] == now["file_sha1"] and not outside_changes()
    assert (await engine.run("1"))["written"] == 3  # the library is live again, as it was then
    await engine.remove("1")
    assert titles.dune_file.read_bytes() == before


@pytest.mark.parametrize("then", ["remove", "run"])
async def test_overlays_right_after_going_back(titles, past, then):  # noqa: F811
    """Before any folder was read: the poster on the disk is another one than the database says."""
    before = titles.dune_file.read_bytes()
    await engine.go_live("1")
    past.keep()
    store.save("1", {"rating": {"on": True, "corner": "br"}, "quality": {"on": True}})
    assert (await engine.run("1"))["written"] == 2  # Blank has no rating
    past.back()
    if then == "run":
        store.save("1", {"rating": {"on": True, "corner": "bl"}, "quality": {"on": True}})
        assert (await engine.run("1"))["written"] == 2
        assert store.in_place(f"m:{titles.dune}")
    assert (await engine.remove("1"))["restored"] == 3
    assert titles.dune_file.read_bytes() == before and not outside_changes()


@pytest.mark.parametrize("version", ["0.1.5", "this"])
async def test_a_poster_edited_by_hand_stays(titles, past, monkeypatch, version):  # noqa: F811
    """An image editor can keep the stamp. Its times say that Programarr wrote nothing since."""
    if version == "0.1.5":
        as_version_0_1_5(monkeypatch)
    dune = f"m:{titles.dune}"

    def edit() -> bytes:
        data = titles.dune_file.read_bytes()
        image = Image.open(io.BytesIO(data)).convert("RGB")
        image.paste((200, 0, 0), (0, 0, image.width, image.height // 2))
        buffer = io.BytesIO()
        image.save(buffer, format="JPEG", quality=90)
        edited = imaging.stamp(buffer.getvalue(), ".jpg", imaging.read_stamp(data))
        titles.dune_file.write_bytes(edited)
        past.hour()
        return edited

    edited = edit()  # without overlays
    await tasks.check_folders()
    assert slot(dune)["mode"] == "extern" and len(outside_changes()) == 1
    await apply.apply(titles.dune, [Assignment(dune, upload_ref("movie", name="dune-new"))], "manual", "manual")
    await engine.go_live("1")
    before = clean(backup_copy(titles.dune))
    edited = edit()  # with overlays
    await tasks.check_folders()
    assert slot(dune)["mode"] == "extern" and len(outside_changes()) == 2
    await engine.run("1")
    assert titles.dune_file.read_bytes() == edited  # nothing drawn over it
    # Its original is not known, so it does not replace the clean copy.
    await backup.run()
    assert clean(backup_copy(titles.dune)) == before


# -- posters from sets and chosen by hand ------------------------------------------------------------------
async def show_with_sets(world) -> str:
    show = world.plex.add_show("Severance", 2022, "95396", "371980", seasons=[1, 2])
    for designer, popularity in (("first", 50), ("second", 10)):
        world.mediux.add_show_set("95396", "Severance", 2022, designer, [1, 2], popularity=popularity)
    await world.enable_libraries()
    return show


async def link(show: str, designer: str) -> None:
    ranked, _ = await catalog.gather_ranked(item(show))
    result = await binding.bind(show, next(entry.set for entry in ranked if entry.set.designer == designer))
    assert result["written"] == 3


@pytest.mark.parametrize("before", [None, "first"])
async def test_linked_to_a_set_since(world, past, before):
    show = await show_with_sets(world)
    await library.sync()
    if before:
        await link(show, before)
    past.keep()
    await link(show, "second")
    wanted = {row["id"]: row["file_sha1"] for row in db.get().query("SELECT id, file_sha1 FROM slots")}
    past.back()
    assert (binding.get(show) or {}).get("designer") == before

    await tasks.check_folders(relink=True)
    assert binding.get(show)["designer"] == "second" and not outside_changes()
    rows = db.get().query("SELECT * FROM slots")
    assert {row["id"]: row["file_sha1"] for row in rows} == wanted
    assert {(row["mode"], row["designer"], row["written_sha1"] == row["file_sha1"]) for row in rows} == {("set", "second", True)}


async def test_an_unlinked_set_stays_unlinked_when_only_overlays_are_newer(titles, past):  # noqa: F811
    """The stamp of the poster still names the set. Overlays drawn since do not make the link newer."""
    for designer in ("first", "second"):
        titles.mediux.add_show_set("95396", "Severance", 2022, designer, [1, 2])
    await link(titles.show, "first")
    await engine.go_live("2")
    binding.unbind(titles.show)
    past.keep()
    titles.mdblist.ratings["show:95396"]["score"] = 41
    db.get().execute("UPDATE media_cache SET ratings_at=0")
    assert (await engine.run("2"))["written"] == 1
    past.back()

    await tasks.check_folders(relink=True)
    assert binding.get(titles.show) is None and slot(f"s:{titles.show}")["mode"] == "manual"
    assert store.in_place(f"s:{titles.show}") and not outside_changes()
    past.back()  # with a poster from another set it is linked to that
    await link(titles.show, "second")
    past.back()
    await tasks.check_folders(relink=True)
    assert binding.get(titles.show)["designer"] == "second"


async def test_title_added_since_keeps_its_set(world, past):
    """Only the database does not know the title: the automation must not choose again."""
    settings.update({"automation": True, "designers": [{"name": "first", "source": "any"}]})
    other = world.plex.add_movie("Dune", 2021, "438631")
    show = await show_with_sets(world)
    hidden = world.plex.items.pop(show)
    await library.sync()
    past.keep()
    world.plex.items[show] = hidden
    await library.sync()
    await link(show, "second")
    files = {row["file"]: row["file_sha1"] for row in db.get().query("SELECT * FROM slots WHERE item_key=?", (show,))}
    past.back()
    assert not item(show) and item(other)

    summary = await tasks.sync_and_process()
    assert summary["auto"] == {"restored": 1} and binding.get(show)["designer"] == "second"
    assert {row["file"]: row["file_sha1"] for row in db.get().query("SELECT * FROM slots WHERE item_key=?", (show,))} == files


async def test_chosen_by_hand_since(world, past):
    """A season that was pending then and got a poster by hand since: the set must not replace it."""
    show = world.plex.add_show("Severance", 2022, "95396", "371980", seasons=[1, 2])
    raw = world.mediux.add_show_set("95396", "Severance", 2022, "first", [1])
    await world.enable_libraries()
    await library.sync()
    ranked, _ = await catalog.gather_ranked(item(show))
    await binding.bind(show, ranked[0].set)
    season = f"S:{show}:2"
    assert slot(season)["waiting"] == 1
    past.keep()
    await tasks.apply_image(show, season, upload_ref("season", 2, name="by-hand").to_dict())
    chosen = slot(season)
    past.back()
    assert slot(season)["waiting"] == 1 and not slot(season)["file"]

    await tasks.check_folders()
    world.mediux.add_season_to_set(raw, 2)
    await binding.check_binding(show)
    assert slot(season)["file_sha1"] == chosen["file_sha1"] and slot(season)["mode"] == "manual"


async def test_a_file_put_in_by_hand_is_still_from_outside(world, past):
    movie = world.plex.add_movie("Dune", 2021, "438631")
    await world.enable_libraries()
    await library.sync()
    first = ImageRef.from_dict(upload_ref("movie", name="first").to_dict())
    await apply.apply(movie, [Assignment(f"m:{movie}", first)], "manual", "manual")
    file = Path(slot(f"m:{movie}")["file"])
    older = file.read_bytes()
    past.hour()
    await apply.apply(movie, [Assignment(f"m:{movie}", upload_ref("movie", name="second"))], "manual", "manual")
    past.hour()
    file.write_bytes(older)  # one Programarr wrote before, put back by hand
    await tasks.check_folders()
    assert slot(f"m:{movie}")["mode"] == "extern" and len(outside_changes()) == 1
