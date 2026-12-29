"""Poster sets for franchises: linking one, movies that arrive later, Pending, checks and the pages' API."""
import shutil
from pathlib import Path

import pytest

from app import db, imaging, jobs, settings
from app.collections import franchise_sets, franchises
from app.posters import apply, binding, catalog, library, reviews, status, tasks
from app.posters.apply import Assignment
from app.posters.sources import tpdb
from app.posters.sources.base import ImageRef, SourceError
from tests.fakes.images import poster_for
from tests.test_web import client, run  # noqa: F401 - fixture and helper

MATRIX = [("603", "The Matrix", 1999), ("604", "The Matrix Reloaded", 2003), ("605", "The Matrix Revolutions", 2003),
          ("624860", "The Matrix Resurrections", 2021)]
SERIES = 2344


@pytest.fixture
async def matrix(world):
    """The first two Matrix movies in Plex. TMDB knows the series, a designer has a set for the first three movies with
    a poster for the collection as well."""
    parts = [(int(key), title.replace("The Matrix", "Matrix"), f"{year}-05-01") for key, title, year in MATRIX]
    world.tmdb.add_collection(SERIES, "Matrix Filmreihe", parts,
                              english=("The Matrix Collection", [title for _, title, _ in MATRIX]))
    world.set = world.mediux.add_collection_set(str(SERIES), "The Matrix Collection", "neo", MATRIX[:3],
                                                own_poster=True)
    world.keys = {}
    for tmdb_id, title, year in MATRIX[:2]:
        world.keys[tmdb_id] = world.plex.add_movie(title.replace("The Matrix", "Matrix"), year, tmdb_id)
    await world.enable_libraries()
    await library.sync()
    return world


def arrive(world, tmdb_id: str) -> str:
    title, year = next((title, year) for key, title, year in MATRIX if key == tmdb_id)
    world.keys[tmdb_id] = world.plex.add_movie(title.replace("The Matrix", "Matrix"), year, tmdb_id)
    return world.keys[tmdb_id]


def slot(world, tmdb_id: str) -> dict:
    return db.get().one("SELECT * FROM slots WHERE id=?", (f"m:{world.keys[tmdb_id]}",))


def poster(world, tmdb_id: str) -> bytes | None:
    path = slot(world, tmdb_id)["file"]
    return open(path, "rb").read() if path else None


def pending(world) -> list[str]:
    keys = {key: tmdb_id for tmdb_id, key in world.keys.items()}
    return sorted(keys[row["item_key"]] for row in db.get().query(
        "SELECT s.item_key FROM slots s JOIN items i ON i.key=s.item_key WHERE s.waiting=1 AND i.gone=0"))


async def link(world, set_id: str | None = None) -> dict:
    return await franchise_sets.link("1", SERIES, "mediux", f"collection:{set_id or world.set}")


async def upload(world, tmdb_id: str, label: str = "own") -> None:
    from app.posters import sources

    ref = ImageRef("upload", sources.store_upload(poster_for(label)), "movie")
    key = world.keys[tmdb_id]
    outcomes = await apply.apply(key, [Assignment(f"m:{key}", ref)], "manual", "manual")
    assert outcomes[0].ok


# -- linking -----------------------------------------------------------------------------------------

async def test_link_writes_the_posters_of_all_movies(matrix):
    world = matrix
    await upload(world, "603")  # chosen before: replaced like the seasons of a show, the file goes to the archive
    result = await link(world)
    assert (result["written"], result["failed"], result["waiting"]) == (2, 0, 0)
    for tmdb_id in ("603", "604"):
        row = slot(world, tmdb_id)
        assert row["designer"] == "neo" and row["mode"] == "set" and row["set_key"] == f"collection:{world.set}"
        assert binding.get(world.keys[tmdb_id])["designer"] == "neo"
    assert db.get().scalar("SELECT archived FROM history WHERE slot_id=? ORDER BY id DESC LIMIT 1",
                           (slot(world, "603")["id"],))
    found = franchise_sets.get("1", SERIES)
    assert found["title"] == "Matrix Filmreihe" and found["designer"] == "neo" and found["state"] == "ok"
    assert found["items"] == [world.keys["603"], world.keys["604"]]
    assert franchise_sets.following() == set(found["items"])


async def test_the_franchise_keeps_its_drawn_poster(matrix):
    """The maintainer's decision: a set is for the movies, also when it has a poster for the collection."""
    world = matrix
    world.plex.add_collection("1", "Matrix Filmreihe", list(world.keys.values()), automatic=True)
    await franchises.sync()
    row = franchises.rows()[0]
    await franchises.apply(row["id"])
    drawn = world.plex.collections[row["plex_key"]]["poster"]
    await link(world)
    await tasks.sync_and_process()
    await tasks.check_sets()
    assert world.plex.collections[row["plex_key"]]["poster"] == drawn == franchises.poster_path(row["id"]).read_bytes()
    current = await franchise_sets.series(SERIES)
    ranked, _, _ = await franchise_sets.find_sets(current, franchise_sets.owned("1", current))
    assert {image.kind for entry in ranked for image in entry.set.images} == {"movie"}


async def test_movies_the_set_lacks_wait_unless_their_poster_was_chosen(matrix):
    world = matrix
    for tmdb_id in ("605", "624860"):
        arrive(world, tmdb_id)
    await library.sync()
    small = world.mediux.add_collection_set(str(SERIES), "The Matrix Collection", "trinity", MATRIX[:1])
    await upload(world, "604")  # picked by the user: stays, and is not pending
    settings.set("plex_poster_files", "movies")
    assert await apply.keep_plex_poster(world.keys["605"], f"m:{world.keys['605']}")  # only what Plex shows by itself
    mine, kept = poster(world, "604"), poster(world, "605")
    result = await link(world, small)
    assert result["written"] == 1 and result["waiting"] == 2
    assert pending(world) == ["605", "624860"]
    assert poster(world, "604") == mine and binding.get(world.keys["604"]) is None
    assert poster(world, "605") == kept
    # The set gets their posters: both arrive with the next check, the user's own stays.
    for tmdb_id, title, year in MATRIX[1:]:
        world.mediux.add_to_collection_set(small, tmdb_id, title, year)
    before = len(world.discord.messages)
    totals = await tasks.check_sets()
    assert totals["applied"] == 2 and totals["failed"] == 0 and pending(world) == []
    assert slot(world, "605")["designer"] == slot(world, "624860")["designer"] == "trinity"
    assert poster(world, "604") == mine
    assert sorted(world.discord.titles()[before:]) == ["Poster set: Matrix Resurrections",
                                                       "Poster set: Matrix Revolutions"]


async def test_a_file_from_before_is_replaced_once_the_set_has_a_poster(matrix):
    """As for the seasons of a show: applying the set is the decision to replace the files that are there."""
    world = matrix
    own = world.plex.local(world.plex.items[world.keys["604"]]["file"]).parent / "poster.jpg"
    own.write_bytes(poster_for("from another tool"))
    await tasks.check_folders()
    small = world.mediux.add_collection_set(str(SERIES), "The Matrix Collection", "trinity", MATRIX[:1])
    assert (await link(world, small))["waiting"] == 1
    assert pending(world) == ["604"] and own.read_bytes() == poster_for("from another tool")
    world.mediux.add_to_collection_set(small, *MATRIX[1])
    assert (await tasks.check_sets())["applied"] == 1 and slot(world, "604")["designer"] == "trinity"
    archived = db.get().scalar("SELECT archived FROM history WHERE slot_id=? ORDER BY id DESC LIMIT 1",
                               (slot(world, "604")["id"],))
    assert Path(archived).read_bytes() == poster_for("from another tool")


async def test_another_set_takes_over(matrix):
    world = matrix
    await link(world)
    other = world.mediux.add_collection_set(str(SERIES), "The Matrix Collection", "trinity", MATRIX[:1])
    await upload(world, "604")  # the second movie now has a poster of its own
    result = await link(world, other)
    assert result["written"] == 1 and result["waiting"] == 0
    assert slot(world, "603")["designer"] == "trinity"
    assert binding.get(world.keys["604"]) is None  # and no longer follows the first set
    assert franchise_sets.following() == {world.keys["603"]}


async def test_a_change_in_the_set_before_is_no_longer_asked_about(matrix):
    world = matrix
    await link(world)
    _, raw = world.mediux._find("collections", world.set)
    for tmdb_id in ("603", "604"):
        world.mediux.change_image(raw["posters"][tmdb_id], f"neo-{tmdb_id}-new")
    assert (await tasks.check_sets())["changed"] == 2 and len(reviews.open_items("set_changed")) == 2
    other = world.mediux.add_collection_set(str(SERIES), "The Matrix Collection", "trinity", MATRIX[:1])
    await link(world, other)  # writes one movie, the other one waits
    assert pending(world) == ["604"] and not reviews.open_items("set_changed")


async def test_a_cancelled_change_leaves_the_franchise_with_the_set_before(matrix, monkeypatch):
    world = matrix
    await link(world)
    other = world.mediux.add_collection_set(str(SERIES), "The Matrix Collection", "trinity", MATRIX)

    def cancel(done=None, total=None, message=None):
        if done == 1:
            raise jobs.Cancelled()

    with monkeypatch.context() as patch:
        patch.setattr(jobs, "progress", cancel)
        with pytest.raises(jobs.Cancelled):
            await link(world, other)
    assert slot(world, "603")["designer"] == "trinity" and slot(world, "604")["designer"] == "neo"
    assert franchise_sets.get("1", SERIES)["set_key"] == f"collection:{world.set}"
    assert franchise_sets.following() == {world.keys["604"]}  # and can still be unlinked with the franchise
    assert (await tasks.check_sets())["applied"] == 0 and slot(world, "603")["designer"] == "trinity"
    # Applied once more, the set is there for all movies.
    assert (await link(world, other))["written"] == 2
    assert franchise_sets.following() == {world.keys["603"], world.keys["604"]}


async def test_a_failed_write_when_applied_again_keeps_the_movie_linked(matrix):
    world = matrix
    await link(world)
    _, raw = world.mediux._find("collections", world.set)
    del world.mediux.images[raw["posters"]["604"]["id"]]
    result = await link(world)
    assert (result["written"], result["failed"]) == (1, 1)
    assert franchise_sets.following() == set(world.keys.values())
    assert await franchise_sets.unlink("1", SERIES)  # right away, no set check in between
    assert all(binding.get(key) is None for key in world.keys.values())


async def test_nothing_is_linked_if_nothing_can_be_written(matrix):
    world = matrix
    await upload(world, "603")
    await upload(world, "604")
    settings.set("path_maps", [{"plex": "/data/media", "local": "/nowhere"}])
    result = await link(world)
    assert result["failed"] == 2 and "Folder not found" in result["message"]
    assert franchise_sets.get("1", SERIES) is None and franchise_sets.following() == set()


async def test_sets_without_the_movies_are_refused(matrix):
    world = matrix
    cover = world.mediux.add_collection_set(str(SERIES), "The Matrix Collection", "cover only", [], own_poster=True)
    with pytest.raises(SourceError, match="no posters for the movies"):
        await link(world, cover)
    with pytest.raises(SourceError, match="no longer available"):
        await link(world, "999999")
    assert franchise_sets.links() == []


async def test_unlink_lets_the_movies_go(matrix):
    world = matrix
    arrive(world, "624860")
    await library.sync()
    await link(world)
    assert pending(world) == ["624860"]
    files = poster(world, "603")
    assert await franchise_sets.unlink("1", SERIES)
    assert franchise_sets.links() == [] and pending(world) == []
    assert all(binding.get(key) is None for key in world.keys.values())
    assert poster(world, "603") == files and slot(world, "603")["mode"] == "manual"
    assert not await franchise_sets.unlink("1", SERIES)


# -- movies that arrive later ------------------------------------------------------------------------

async def test_a_new_movie_gets_its_poster_from_the_franchises_set(matrix):
    world = matrix
    # A preferred designer has the movie as well: the franchise's set comes first.
    world.mediux.add_movie_set("605", "The Matrix Revolutions", 2003, "willtong93", popularity=99)
    await link(world)
    arrive(world, "605")
    summary = await tasks.sync_and_process()
    assert summary["auto"] == {"applied": 1}
    assert slot(world, "605")["designer"] == "neo" and slot(world, "605")["mode"] == "set"
    assert world.plex.selected_is_local(world.keys["605"])
    assert "New: Matrix Revolutions (2003)" in world.discord.titles()
    assert world.keys["605"] in franchise_sets.following()


async def test_a_new_movie_tmdb_has_only_just_added_to_the_series(matrix):
    world = matrix
    parts = world.tmdb.collections[SERIES]["parts"]
    late = parts.pop()  # the answer without it is kept for a week
    settings.set("mediux_enabled", False)
    page = world.tpdb.add_item("The Matrix Collection", None, "collection")
    pages = [world.tpdb.add_item(title, year, "movie") for _, title, year in MATRIX]
    await franchise_sets.link("1", SERIES, "tpdb", world.tpdb.add_collection_set(page, "DIIIVOY", pages))
    parts.append(late)
    arrive(world, "624860")
    assert (await tasks.sync_and_process())["auto"] == {"applied": 1}
    assert slot(world, "624860")["designer"] == "DIIIVOY"
    assert (await franchise_sets.series(SERIES)).ids()[-1] == "624860"
    assert world.keys["624860"] in franchise_sets.following()


async def test_a_new_movie_the_set_lacks_is_pending(matrix):
    world = matrix
    world.mediux.add_movie_set("624860", "The Matrix Resurrections", 2021, "willtong93", popularity=99)
    await link(world)
    arrive(world, "624860")
    summary = await tasks.sync_and_process()
    assert summary["auto"] == {"waiting": 1} and pending(world) == ["624860"]
    assert not reviews.open_items() and slot(world, "624860")["file"] is None
    assert "Pending: Matrix Resurrections (2021)" in world.discord.titles()
    # The poster Plex shows is kept as file, as set under Files. The movie still waits for the one of the set.
    db.get().execute("UPDATE items SET added_at=added_at-7200")
    assert (await tasks.keep_plex_posters())["kept"] == 1
    assert slot(world, "624860")["source"] == "plex" and pending(world) == ["624860"]
    assert (await tasks.check_sets())["applied"] == 0 and pending(world) == ["624860"]
    world.mediux.add_to_collection_set(world.set, *MATRIX[3])
    assert (await tasks.check_sets())["applied"] == 1
    assert pending(world) == [] and slot(world, "624860")["designer"] == "neo"


async def pending_with_plex_poster(world) -> Path:
    """The fourth movie arrives, the set lacks it, and an hour later the poster Plex shows is kept as file."""
    await link(world)
    arrive(world, "624860")
    await tasks.sync_and_process()
    db.get().execute("UPDATE items SET added_at=added_at-7200")
    await tasks.keep_plex_posters()
    assert slot(world, "624860")["source"] == "plex" and pending(world) == ["624860"]
    return Path(slot(world, "624860")["file"])


async def test_a_pending_movie_stays_pending_through_an_upgrade(matrix):
    """Radarr deletes the folder with the poster, which then comes back from the backup."""
    world = matrix
    path = await pending_with_plex_poster(world)
    for _ in range(2):
        path.unlink()
        assert (await tasks.check_folders())["restored"] == 1
        assert path.exists() and slot(world, "624860")["source"] == "plex" and pending(world) == ["624860"]
    world.mediux.add_to_collection_set(world.set, *MATRIX[3])
    assert (await tasks.check_sets())["applied"] == 1
    assert pending(world) == [] and slot(world, "624860")["designer"] == "neo"
    # The set's own poster comes back as such.
    path.unlink()
    assert (await tasks.check_folders())["restored"] == 1
    assert slot(world, "624860")["designer"] == "neo" and slot(world, "624860")["mode"] == "set"


async def test_a_poster_of_the_set_before_comes_back_without_ending_the_wait(matrix):
    world = matrix
    await link(world)
    other = world.mediux.add_collection_set(str(SERIES), "The Matrix Collection", "trinity", MATRIX[:1])
    await link(world, other)
    assert pending(world) == ["604"] and slot(world, "604")["designer"] == "neo"
    Path(slot(world, "604")["file"]).unlink()
    assert (await tasks.check_folders())["restored"] == 1
    assert pending(world) == ["604"] and slot(world, "604")["designer"] == "neo"
    world.mediux.add_to_collection_set(other, *MATRIX[1])
    assert (await tasks.check_sets())["applied"] == 1 and slot(world, "604")["designer"] == "trinity"


@pytest.mark.parametrize("in_set", [False, True])
async def test_a_pending_movie_that_plex_adds_again(matrix, in_set):
    """Deleted and downloaded anew: another key in Plex, and the backup only has Plex' own poster."""
    world = matrix
    path = await pending_with_plex_poster(world)
    del world.plex.items[world.keys["624860"]]
    shutil.rmtree(path.parent)
    if in_set:
        world.mediux.add_to_collection_set(world.set, *MATRIX[3])
    arrive(world, "624860")
    assert (await tasks.sync_and_process())["auto"] == {"applied" if in_set else "waiting": 1}
    assert pending(world) == ([] if in_set else ["624860"])
    assert slot(world, "624860")["designer"] == ("neo" if in_set else None) and path.exists()


async def test_a_movie_back_from_the_backup_follows_the_set_again(matrix):
    world = matrix
    await link(world)
    path = Path(slot(world, "604")["file"])
    del world.plex.items[world.keys["604"]]
    shutil.rmtree(path.parent)
    arrive(world, "604")
    assert (await tasks.sync_and_process())["auto"] == {"restored": 1}
    assert slot(world, "604")["designer"] == "neo" and world.keys["604"] in franchise_sets.following()
    assert await franchise_sets.unlink("1", SERIES)
    assert binding.get(world.keys["604"]) is None


async def test_posters_from_the_backup_win_when_they_were_chosen(matrix):
    world = matrix
    await link(world)
    await upload(world, "604")
    mine = poster(world, "604")
    path = Path(slot(world, "604")["file"])
    del world.plex.items[world.keys["604"]]
    shutil.rmtree(path.parent)
    arrive(world, "604")
    apps = dict(world.router.transports)
    for host in ("tmdb.test", "mediux.test"):  # nobody has to be asked for that
        del world.router.transports[host]
    assert (await tasks.sync_and_process())["auto"] == {"restored": 1}
    world.router.transports.update(apps)
    assert (await tasks.check_sets())["applied"] == 0
    assert slot(world, "604")["mode"] == "manual"
    assert imaging.strip_stamp(poster(world, "604")) == imaging.strip_stamp(mine)


async def test_the_kept_plex_poster_does_not_hide_a_new_movie(matrix):
    """The question about its franchise stayed open for hours, in the meantime Plex' own poster became the file."""
    world = matrix
    await link(world)
    arrive(world, "605")
    apps = dict(world.router.transports)
    for host in ("tmdb.test", "mediux.test"):
        del world.router.transports[host]
    assert (await tasks.sync_and_process())["auto"] == {"error": 1}
    db.get().execute("UPDATE items SET added_at=added_at-7200")
    assert (await tasks.keep_plex_posters())["kept"] >= 1 and slot(world, "605")["source"] == "plex"
    world.router.transports.update(apps)
    assert (await tasks.sync_and_process())["auto"] == {"applied": 1}
    assert slot(world, "605")["designer"] == "neo"


async def test_a_plex_poster_kept_by_the_user_is_a_choice(matrix):
    world = matrix
    arrive(world, "624860")
    await library.sync()
    await tasks.keep_current(world.keys["624860"], f"m:{world.keys['624860']}")
    assert (await link(world))["waiting"] == 0 and pending(world) == []
    world.mediux.add_to_collection_set(world.set, *MATRIX[3])
    assert (await tasks.check_sets())["applied"] == 0 and slot(world, "624860")["source"] == "plex"


async def test_other_movies_and_libraries_are_not_affected(matrix):
    world = matrix
    await link(world)
    world.plex.add_movie_library("5", "Filme 4K", "movies4k")
    other = world.plex.add_movie("Matrix Revolutions", 2003, "605", section="5")
    alone = world.plex.add_movie("Dune", 2021, "438631")
    await world.enable_libraries()
    db.get().execute("UPDATE libraries SET baseline_at=1")
    summary = await tasks.sync_and_process()
    assert summary["auto"] == {"review": 2}
    assert {row["item_key"] for row in reviews.open_items("new_item")} == {other, alone}


async def test_a_new_movie_waits_for_an_answer_about_its_franchise(matrix):
    world = matrix
    await link(world)
    key = arrive(world, "605")
    apps = dict(world.router.transports)
    for host in ("tmdb.test", "mediux.test"):
        del world.router.transports[host]
    assert (await tasks.sync_and_process())["auto"] == {"error": 1}
    assert db.get().scalar("SELECT auto_pending FROM items WHERE key=?", (key,)) == 1 and not reviews.open_items()
    world.router.transports.update(apps)
    assert (await tasks.sync_and_process())["auto"] == {"applied": 1}
    assert slot(world, "605")["designer"] == "neo"


async def test_a_new_movie_waits_while_the_set_cannot_be_read(matrix, monkeypatch):
    world = matrix
    await link(world)
    arrive(world, "605")
    monkeypatch.setitem(world.router.transports, "mediux.test", None)  # TMDB still answers
    before = len(world.discord.messages)
    assert (await tasks.sync_and_process())["auto"] == {"waiting": 1}
    assert pending(world) == ["605"] and not reviews.open_items() and len(world.discord.messages) == before
    assert "MediUX" in binding.get(world.keys["605"])["note"]  # shown under Pending
    monkeypatch.undo()
    assert (await tasks.check_sets())["applied"] == 1 and pending(world) == []
    assert binding.get(world.keys["605"])["note"] is None


async def test_review_decides_when_the_set_is_gone(matrix):
    world = matrix
    await link(world)
    world.mediux.drop_set("collections", world.set)
    world.mediux.add_movie_set("605", "The Matrix Revolutions", 2003, "willtong93")
    arrive(world, "605")
    before = len(world.discord.messages)
    assert (await tasks.sync_and_process())["auto"] == {"review": 1}
    (entry,) = reviews.open_items("new_item")
    assert "franchise is no longer available" in entry["reason"] and entry["data"]["candidates"]
    assert franchise_sets.get("1", SERIES)["state"] == "gone"
    # The set check does not report it again, and not for every movie.
    await tasks.check_sets()
    assert [title for title in world.discord.titles()[before:] if title.startswith("Set gone")] == [
        "Set gone: Matrix Filmreihe"]
    assert binding.get(world.keys["603"])["state"] == "gone"


async def test_a_movie_with_a_poster_in_its_folder_is_left_to_review(matrix):
    world = matrix
    await link(world)
    key = arrive(world, "605")
    own = world.plex.local(world.plex.items[key]["file"]).parent / "poster.jpg"
    own.write_bytes(poster_for("from the download"))
    assert (await tasks.sync_and_process())["auto"] == {"review": 1}
    assert (await tasks.check_sets())["applied"] == 0  # and the set check does not take it either
    assert slot(world, "605")["file"] == str(own) and own.read_bytes() == poster_for("from the download")
    assert pending(world) == [] and len(reviews.open_items("new_item")) == 1


# -- checks ------------------------------------------------------------------------------------------

async def test_the_check_reaches_movies_that_came_while_automation_was_off(matrix):
    world = matrix
    await link(world)
    settings.set("automation", False)
    arrive(world, "605")
    arrive(world, "624860")
    assert (await tasks.sync_and_process())["skipped"] == 2
    assert slot(world, "605")["file"] is None and pending(world) == []
    result = await franchise_sets.check_now("1", SERIES)
    assert (result["applied"], result["waiting"], result["failed"]) == (1, 1, 0)
    assert slot(world, "605")["designer"] == "neo" and pending(world) == ["624860"]
    assert world.discord.titles()[-1] == "Poster set: Matrix Revolutions"


async def test_the_check_respects_what_the_user_did(matrix):
    world = matrix
    arrive(world, "605")
    arrive(world, "624860")
    await library.sync()
    await link(world)
    await upload(world, "603", "own 1")
    binding.unbind(world.keys["604"])
    await tasks.remove_file(world.keys["605"], f"m:{world.keys['605']}")
    binding.unbind(world.keys["624860"])  # it was pending
    mine = poster(world, "603")
    world.mediux.add_to_collection_set(world.set, *MATRIX[3])
    for entry in list(world.mediux._entries(world.mediux._find("collections", world.set)[1])):
        world.mediux.change_image(entry, "new")
    totals = await tasks.check_sets()
    assert totals["applied"] == totals["changed"] == totals["failed"] == 0
    assert poster(world, "603") == mine and binding.get(world.keys["604"]) is None
    assert poster(world, "605") is None and poster(world, "624860") is None and pending(world) == []


async def test_a_poster_picked_for_a_pending_movie_stays(matrix):
    """The movie stays linked, and the checks have nothing to complain about."""
    world = matrix
    arrive(world, "624860")
    await library.sync()
    await link(world)
    await upload(world, "624860")
    mine = poster(world, "624860")
    assert pending(world) == []
    world.mediux.add_to_collection_set(world.set, *MATRIX[3])
    totals = await tasks.check_sets()
    assert totals["failed"] == totals["applied"] == 0 and poster(world, "624860") == mine
    assert binding.get(world.keys["624860"])["note"] is None


async def test_keeping_the_file_ends_the_wait(matrix):
    world = matrix
    await link(world)
    other = world.mediux.add_collection_set(str(SERIES), "The Matrix Collection", "trinity", MATRIX[:1])
    await link(world, other)
    assert pending(world) == ["604"]
    kept = await tasks.keep_current(world.keys["604"], f"m:{world.keys['604']}")
    assert kept["message"] == "File kept" and pending(world) == []
    world.mediux.add_to_collection_set(other, *MATRIX[1])
    assert (await tasks.check_sets())["applied"] == 0 and slot(world, "604")["designer"] == "neo"


async def test_keep_ends_the_wait(matrix):
    world = matrix
    arrive(world, "624860")
    await library.sync()
    await link(world)
    await tasks.keep_current(world.keys["624860"], f"m:{world.keys['624860']}")
    assert pending(world) == [] and slot(world, "624860")["source"] == "plex"
    world.mediux.add_to_collection_set(world.set, *MATRIX[3])
    totals = await tasks.check_sets()
    assert totals["failed"] == totals["applied"] == 0 and slot(world, "624860")["source"] == "plex"


async def test_pending_movies_give_up_after_the_limit(matrix):
    world = matrix
    arrive(world, "624860")
    await library.sync()
    await link(world)
    db.get().execute("UPDATE slots SET waiting_since=? WHERE waiting=1", (db.now() - 181 * 86400,))
    totals = await tasks.check_sets()
    assert totals["gave_up"] == 1 and totals["failed"] == 0 and pending(world) == []
    assert "No longer pending: Matrix Resurrections" in world.discord.titles()
    assert (await tasks.check_sets())["failed"] == 0


async def test_changed_posters_go_to_review(matrix):
    world = matrix
    await link(world)
    _, raw = world.mediux._find("collections", world.set)
    world.mediux.change_image(raw["posters"]["603"], "neo-603-new")
    totals = await tasks.check_sets()
    assert totals["changed"] == 1 and totals["applied"] == 0
    (entry,) = reviews.open_items("set_changed")
    assert entry["item_key"] == world.keys["603"]


async def test_one_set_is_asked_for_once_per_check(matrix):
    world = matrix
    arrive(world, "605")
    await library.sync()
    await link(world)
    world.mediux.requests.clear()
    await tasks.check_sets()
    assert world.mediux.requests.count(f"/collection-set/{world.set}") == 1


@pytest.mark.parametrize("change", ["other set", "unlink"])
async def test_a_change_during_a_set_check_wins(matrix, monkeypatch, change):
    """Set checks run in the background, Apply set and Unlink next to them."""
    world = matrix
    arrive(world, "624860")
    await library.sync()
    await link(world)
    world.mediux.add_to_collection_set(world.set, *MATRIX[3])  # what the check is about to find
    other = world.mediux.add_collection_set(str(SERIES), "The Matrix Collection", "trinity", MATRIX[:2])
    load_set, done = catalog.load_set, []

    async def slow(*args, **kwargs):
        poster_set = await load_set(*args, **kwargs)
        if not done:
            done.append(await (link(world, other) if change == "other set" else franchise_sets.unlink("1", SERIES)))
        return poster_set

    monkeypatch.setattr(catalog, "load_set", slow)
    await binding.check_binding(world.keys["624860"])
    bound = binding.get(world.keys["624860"])
    assert slot(world, "624860")["file"] is None
    if change == "other set":
        assert bound["designer"] == "trinity" and bound["set_key"] == f"collection:{other}"
        assert pending(world) == ["624860"] and "m:" not in " ".join(bound["snapshot"])
    else:
        assert bound is None and pending(world) == []


async def test_a_failed_write_is_tried_again(matrix, monkeypatch):
    world = matrix
    await link(world)
    arrive(world, "605")
    monkeypatch.setitem(world.router.transports, "mediux-img.test", None)
    assert (await tasks.sync_and_process())["auto"] == {"waiting": 1} and pending(world) == ["605"]
    assert binding.get(world.keys["605"])["note"]
    monkeypatch.undo()
    assert (await tasks.check_sets())["applied"] == 1 and slot(world, "605")["designer"] == "neo"


@pytest.mark.parametrize("kept_first", [False, True])
async def test_a_kept_plex_poster_does_not_end_the_wait_of_a_season(world, kept_first):
    """With Plex posters kept as files for shows as well, seasons used to leave Pending for good or never got there."""
    show = world.plex.add_show("Severance", 2022, "95396", "371980", seasons=[1, 2])
    raw = world.mediux.add_show_set("95396", "Severance", 2022, "willtong93", [1])
    await world.enable_libraries()
    await library.sync()
    settings.set("plex_poster_files", "all")
    db.get().execute("UPDATE items SET added_at=added_at-7200")
    if kept_first:
        assert (await tasks.keep_plex_posters())["kept"] == 3
    item = db.get().one("SELECT * FROM items WHERE key=?", (show,))
    ranked, _ = await catalog.gather_ranked(item)
    assert (await binding.bind(show, ranked[0].set))["waiting"] == [2]
    if not kept_first:
        assert (await tasks.keep_plex_posters())["kept"] == 1
    row = db.get().one("SELECT * FROM slots WHERE id=?", (f"S:{show}:2",))
    assert row["source"] == "plex" and row["waiting"] == 1
    # The show has ended and has all files, but it is not complete: its set is still checked.
    db.get().execute("UPDATE items SET show_status='ended'")
    assert not status.is_done(show)
    world.mediux.add_season_to_set(raw, 2)
    assert (await tasks.check_sets())["applied"] == 1 and status.is_done(show)
    row = db.get().one("SELECT * FROM slots WHERE id=?", (f"S:{show}:2",))
    assert row["source"] == "mediux" and row["waiting"] == 0


# -- the series and its sources ----------------------------------------------------------------------

async def test_one_movie_is_enough_and_mediux_alone_as_well(world):
    """Plex makes a collection only from the number of movies set for the library. Without a TMDB key MediUX knows the
    series."""
    settings.set("tmdb_key", "")
    world.set = world.mediux.add_collection_set(str(SERIES), "The Matrix Collection", "neo", MATRIX[:2])
    world.keys = {"603": world.plex.add_movie("The Matrix", 1999, "603")}
    await world.enable_libraries()
    await library.sync()
    item = db.get().one("SELECT * FROM items")
    assert await franchise_sets.collection_of(item) == SERIES
    assert db.get().scalar("SELECT collection_id FROM items") == str(SERIES)
    current = await franchise_sets.series(SERIES)
    assert current.title == "The Matrix Collection" and [movie.year for movie in current.movies] == [1999, 2003]
    assert await franchise_sets.in_plex("1", current) is None
    assert (await link(world))["written"] == 1
    arrive(world, "604")
    assert (await tasks.sync_and_process())["auto"] == {"applied": 1}


async def test_movies_without_a_series(world):
    world.tmdb.add("movie", "438631", "Dune", "2021-09-15")
    world.plex.add_movie("Dune", 2021, "438631")
    unknown = world.plex.add_movie("Home video", 2020, None)
    await world.enable_libraries()
    await library.sync()
    rows = {row["title"]: row for row in db.get().query("SELECT * FROM items")}
    assert await franchise_sets.collection_of(rows["Dune"]) is None
    assert await franchise_sets.collection_of(rows["Home video"]) is None and unknown
    with pytest.raises(SourceError, match="TMDB has no such collection"):
        await franchise_sets.series(1)
    settings.set("tmdb_key", "")
    settings.set("mediux_enabled", False)
    with pytest.raises(SourceError, match="TMDB"):
        await franchise_sets.collection_of(rows["Dune"])


async def test_sets_from_theposterdb(matrix):
    """The site has two pages for the collection, the newer one empty. A set's own page has the posters of its movies."""
    world = matrix
    settings.set("mediux_enabled", False)
    world.tpdb.add_item("Matrix Collection", None, "collection")
    page = world.tpdb.add_item("The Matrix Collection", None, "collection")
    world.tpdb.add_item("The Matrix Reloaded Fan Edits Collection", None, "collection")
    pages = {tmdb_id: world.tpdb.add_item(title, year, "movie") for tmdb_id, title, year in MATRIX}
    preferred = world.tpdb.add_collection_set(page, "DIIIVOY", [pages["603"], pages["604"]])
    other = world.tpdb.add_collection_set(page, "morpheus", [pages["603"]])
    world.tpdb.add_collection_set(page, "cover only", [])  # one poster, for the collection
    current = await franchise_sets.series(SERIES)
    movies = franchise_sets.owned("1", current)
    ranked, errors, found = await franchise_sets.find_sets(current, movies)
    assert not errors and found.startswith("https://tpdb.test/posters/")
    assert [(entry.set.set_key, entry.set.complete) for entry in ranked] == [(preferred, True), (other, False)]
    assert ranked[0].covers == [603, 604] and ranked[0].complete and ranked[0].rank is not None
    assert ranked[1].covers == [] and [image.kind for image in ranked[1].set.images] == ["collection"]
    full = await franchise_sets.load(current, movies, "tpdb", other)
    assert franchise_sets.covered(full) == {"603"} and full.complete

    result = await franchise_sets.link("1", SERIES, "tpdb", preferred)
    assert result["written"] == 2 and slot(world, "603")["designer"] == "DIIIVOY"
    arrive(world, "605")
    assert (await tasks.sync_and_process())["auto"] == {"waiting": 1}
    # The designer adds the third movie. Its title in Plex is German, ThePosterDB has the English one.
    world.tpdb.add_poster(pages["605"], "The Matrix Revolutions (2003)", "DIIIVOY", preferred, kind="movie")
    world.tpdb.page_requests.clear()
    assert (await tasks.check_sets())["applied"] == 1
    assert world.tpdb.page_requests.count(f"/set/{preferred}") == 1
    assert slot(world, "605")["designer"] == "DIIIVOY" and pending(world) == []


async def test_one_set_for_two_franchises(matrix):
    """On ThePosterDB, a set can have the posters of several series."""
    world = matrix
    world.tmdb.add_collection(945, "John Wick Filmreihe", [(245891, "John Wick", "2014-10-22")],
                              english=("John Wick Collection", ["John Wick"]))
    wick = world.plex.add_movie("John Wick", 2014, "245891")
    await library.sync()
    pages = [world.tpdb.add_item(title, year, "movie") for title, year in (("The Matrix", 1999), ("John Wick", 2014))]
    both = world.tpdb.add_collection_set(world.tpdb.add_item("The Matrix Collection", None, "collection"), "keanu", pages)
    assert (await franchise_sets.link("1", SERIES, "tpdb", both))["written"] == 1
    assert (await franchise_sets.link("1", 945, "tpdb", both))["written"] == 1
    assert franchise_sets.followers(franchise_sets.get("1", 945)) == [wick]
    assert await franchise_sets.unlink("1", 945)
    assert binding.get(wick) is None and binding.get(world.keys["603"])["designer"] == "keanu"


async def test_only_a_few_sets_are_read_from_theposterdb(matrix):
    """One page per set with a pause before each: the first of the preferred designers, then Load full set."""
    world = matrix
    page = world.tpdb.add_item("The Matrix Collection", None, "collection")
    movie = world.tpdb.add_item("The Matrix", 1999, "movie")
    for uploader in ("DIIIVOY", "willtong93", "DIIIVOY", "DIIIVOY", "willtong93", "morpheus"):
        world.tpdb.add_collection_set(page, uploader, [movie])
    current = await franchise_sets.series(SERIES)
    ranked, errors, _ = await franchise_sets.find_sets(current, franchise_sets.owned("1", current))
    read = [entry.set.designer for entry in ranked if entry.set.source == "tpdb" and entry.set.complete]
    assert not errors and read == ["willtong93", "willtong93", "DIIIVOY", "DIIIVOY"]
    assert sum(path.startswith("/set/") for path in world.tpdb.page_requests) == franchise_sets.FULL_SETS == 4


async def test_the_linked_set_comes_first(matrix):
    world = matrix
    world.mediux.add_collection_set(str(SERIES), "The Matrix Collection", "willtong93", MATRIX)
    current = await franchise_sets.series(SERIES)
    movies = franchise_sets.owned("1", current)
    ranked, _, _ = await franchise_sets.find_sets(current, movies)
    assert [entry.set.designer for entry in ranked] == ["willtong93", "neo"]
    await link(world)
    ranked, _, _ = await franchise_sets.find_sets(current, movies, franchise_sets.get("1", SERIES))
    assert [entry.set.designer for entry in ranked] == ["neo", "willtong93"]


def test_collection_names_as_compared():
    same = {"The Matrix Collection", "Matrix Collection", "the matrix", "The Matrix (N/A)",
            "The Matrix Collection (N/A)"}
    assert {tpdb._collection_name(name) for name in same} == {"matrix"}
    assert tpdb._collection_name("The Collection") == "collection" and tpdb._collection_name("Collection") == "collection"


# -- API ---------------------------------------------------------------------------------------------

def test_api(matrix, client):  # noqa: F811
    world = matrix
    key = world.keys["603"]
    found = client.get(f"/api/items/{key}/franchise").json()
    assert found["error"] is None
    series = found["franchise"]
    assert series["title"] == "Matrix Filmreihe" and series["library"] == "Filme" and series["count"] == 2
    assert series["franchise_id"] is None and series["binding"] is None and series["tmdb_id"] == SERIES
    assert series["image"] == f"/img/tmdb/pcollection{SERIES}.jpg"
    assert [(movie["title"], bool(movie["item_key"])) for movie in series["movies"]] == [
        ("Matrix", True), ("Matrix Reloaded", True), ("Matrix Revolutions", False), ("Matrix Resurrections", False)]
    assert series["movies"][2]["thumb"] == "/img/tmdb/pmovie605.jpg"
    assert [entry["label"] for entry in series["links"]] == ["TMDB", "MediUX"]

    base = f"/api/libraries/1/franchises/{SERIES}"
    page = client.get(f"{base}/sets").json()
    (entry,) = page["sets"]
    assert entry["designer"] == "neo" and entry["covers"] == [603, 604] and entry["missing"] == [] and entry["complete"]
    assert [image["tmdb_id"] for image in entry["images"]] == [603, 604, 605] and not entry["bound"]
    assert page["errors"] == {} and page["tpdb_url"] is None
    assert client.post(f"{base}/check").status_code == client.post(f"{base}/unbind").status_code == 404

    job = run(client, "POST", f"{base}/bind", json={"token": entry["token"]})
    assert job["title"] == "Apply set: Matrix Filmreihe"
    assert job["result"]["written"] == 2 and job["result"]["waiting"] == 0
    arrive(world, "624860")
    run(client, "POST", "/api/sync")
    series = client.get(f"/api/items/{key}/franchise").json()["franchise"]
    assert series["binding"]["designer"] == "neo" and series["binding"]["source_label"] == "MediUX"
    assert series["binding"]["bound_at"] and series["count"] == 3
    states = {movie["tmdb_id"]: (movie["linked"], movie["pending"], movie["origin"]) for movie in series["movies"]}
    assert states[603] == (True, False, "MediUX, neo") and states[624860] == (True, True, None)
    assert states[605] == (False, False, None)
    assert client.get(f"{base}/sets").json()["sets"][0]["bound"]

    (row,) = client.get("/api/pending").json()["rows"]
    assert row["title"] == "Matrix Resurrections" and row["season"] is None and row["designer"] == "neo"
    assert client.get("/api/status").json()["counts"]["pending"] == 1
    job = run(client, "POST", f"{base}/check")
    assert job["title"] == "Check set: Matrix Filmreihe"
    assert job["result"]["waiting"] == 1 and job["result"]["failed"] == 0
    assert client.post(f"/api/items/{row['item_key']}/slots/dismiss", json={"slot": row["slot"]}).json()["ok"]
    assert client.get("/api/status").json()["counts"]["pending"] == 0

    assert client.post(f"{base}/unbind").json()["message"].startswith("Unlinked")
    assert client.get(f"/api/items/{key}/franchise").json()["franchise"]["binding"] is None


def test_api_franchise_in_plex(matrix, client):  # noqa: F811
    world = matrix
    # A poster uploaded in Plex: nothing is drawn, so the TMDB collection is not known from drawing either.
    plex_key = world.plex.add_collection("1", "Matrix Filmreihe", list(world.keys.values()), automatic=True)
    world.plex.upload_collection_poster(plex_key, poster_for("own"))
    (brief,) = client.get("/api/franchises").json()["franchises"]
    assert brief["state"] == "plex" and brief["designer"] is None
    found = client.get(f"/api/franchises/{brief['id']}/movies").json()["franchise"]
    assert found["franchise_id"] == brief["id"] and found["tmdb_id"] == SERIES and len(found["movies"]) == 4
    db.get().execute("UPDATE franchises SET tmdb_id=NULL")
    movie = client.get(f"/api/items/{world.keys['604']}/franchise").json()["franchise"]
    assert movie["franchise_id"] == brief["id"] and movie["image"].startswith(f"/img/plex-collection/{plex_key}")
    entry = client.get(f"/api/libraries/1/franchises/{SERIES}/sets").json()["sets"][0]
    run(client, "POST", f"/api/libraries/1/franchises/{SERIES}/bind", json={"token": entry["token"]})
    (brief,) = client.get("/api/franchises").json()["franchises"]
    assert brief["designer"] == "neo" and brief["source_label"] == "MediUX"


def test_api_theposterdb_and_errors(matrix, client):  # noqa: F811
    world = matrix
    page = world.tpdb.add_item("The Matrix Collection", None, "collection")
    pages = [world.tpdb.add_item(title, year, "movie") for _, title, year in MATRIX[:2]]
    world.tpdb.add_collection_set(page, "morpheus", pages)
    base = f"/api/libraries/1/franchises/{SERIES}"
    sets = client.get(f"{base}/sets").json()
    entry = next(entry for entry in sets["sets"] if entry["source"] == "tpdb")
    assert not entry["loaded"] and entry["images"][0]["kind"] == "collection"
    assert sets["tpdb_url"].endswith(f"/posters/{page}")
    full = client.post(f"{base}/sets/full", json={"token": entry["token"]}).json()
    assert full["loaded"] and full["covers"] == [603, 604]
    assert [image["kind"] for image in full["images"]] == ["movie"] * 2

    assert client.post(f"{base}/bind", json={"token": "x"}).status_code == 400
    assert client.post(f"{base}/sets/full", json={"token": "x"}).status_code == 400
    assert client.get(f"/api/libraries/9/franchises/{SERIES}/sets").status_code == 404
    assert client.get("/api/libraries/1/franchises/1/sets").status_code == 502
    show = world.plex.add_show("Severance", 2022, "95396", "371980", seasons=[1])
    run(client, "POST", "/api/sync")
    assert client.get(f"/api/items/{show}/franchise").json() == {"franchise": None, "error": None}
    settings.set("tmdb_key", "")
    settings.set("mediux_enabled", False)
    lost = client.get(f"/api/items/{world.keys['603']}/franchise").json()
    assert lost["franchise"] is None and "TMDB" in lost["error"]
