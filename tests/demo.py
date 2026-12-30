"""Run Programarr against simulated services: python -m tests.demo [--port 8796]

Plex, MediUX, ThePosterDB, TMDB, fanart.tv, TVmaze, Discord, FlixPatrol, IMDb, Letterboxd,
MDBList, Tautulli, Tracearr and Trakt are simulated in the same process. The media folders live under
./demo-data/media.
"""
from __future__ import annotations

import argparse
import asyncio
import io
import os
import shutil
from pathlib import Path

from PIL import Image


def degrade(data: bytes) -> bytes:
    img = Image.open(io.BytesIO(data)).convert("RGB").resize((500, 750))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=72)
    return out.getvalue()


async def build(world) -> None:
    from app import db
    from app.posters import binding, catalog, detect, library, tasks
    from tests.fakes.images import poster_for

    plex, mediux, tpdb = world.plex, world.mediux, world.tpdb
    severance = plex.add_show("Severance", 2022, "95396", "371980", seasons=[1, 2])
    mediux.add_show_set("95396", "Severance", 2022, "willtong93", [1, 2], popularity=40)
    mediux.add_show_set("95396", "Severance", 2022, "olivier_pons", [1], popularity=12)
    item = tpdb.add_item("Severance", 2022, "show")
    tpdb.add_show_set(item, "DIIIVOY", [1, 2])
    tpdb.add_show_set(item, "fwlolx", [1, 2])

    andor = plex.add_show("Andor", 2022, "83867", "393189", seasons=[1, 2])
    raw = mediux.add_show_set("83867", "Andor", 2022, "bobaflett", [1, 2], popularity=22)
    root = world.media / "tv" / "Andor (2022)"
    (root / "poster.jpg").write_bytes(degrade(poster_for(mediux.images[raw["show_poster"][0]["id"]], "SHOW")))
    for entry in raw["season_posters"]:
        n = entry["season"]["season_number"]
        (root / f"Season{n:02d}.jpg").write_bytes(degrade(poster_for(mediux.images[entry["id"]], f"S{n}")))

    bear = plex.add_show("The Bear", 2022, "136315", "412429", seasons=[1, 2, 3])
    bear_set = mediux.add_show_set("136315", "The Bear", 2022, "willtong93", [1, 2], popularity=30)
    plex.add_show("Slow Horses", 2022, "95480", "386268", seasons=[1, 2, 3, 4])
    mediux.add_show_set("95480", "Slow Horses", 2022, "mikenobbs", [1, 2, 3], popularity=8)
    world.tvmaze.shows["386268"] = "40011"
    world.tvmaze.shows["371980"] = "40012"
    world.tvmaze.status["371980"] = "Ended"  # Severance: ended, every poster a file -> Complete
    plex.add_show("Star Trek: The Next Generation", 1987, "655", "71470", seasons=[1, 2, 3, 4, 5, 6, 7])
    mediux.add_show_set("655", "Star Trek: The Next Generation", 1987, "bobaflett", [1, 2, 3, 4], popularity=9)
    mediux.add_show_set("655", "Star Trek: The Next Generation", 1987, "mikenobbs", [1, 2, 3, 4, 5, 6, 7], popularity=4)

    grinch = plex.add_movie("The Grinch", 2018, "360920")  # also in the FlixPatrol TOP 10
    plex.set_versions(grinch, {"resolution": "576", "audio": [None], "subtitles": ["eng"]})
    dune = plex.add_movie("Dune", 2021, "438631")  # German audio and English subtitles, but on different versions
    plex.set_versions(dune, {"resolution": "4k", "subtitles": ["eng", "ger"]}, {"audio": ["ger"], "subtitles": ["ger"]})
    mediux.add_movie_set("438631", "Dune", 2021, "willtong93", popularity=50)
    arrival = plex.add_movie("Arrival", 2016, "329865")
    plex.set_versions(arrival, {"resolution": "720", "audio": ["ger", "eng"], "subtitles": ["ger"]})
    (world.media / "movies" / "Arrival (2016)" / "poster.jpg").write_bytes(poster_for("arrival-own", "OWN"))
    lotr = plex.add_movie("Der Herr der Ringe: Die Gefährten", 2001, "120")
    plex.set_versions(lotr, {"resolution": "4k", "audio": [{"languageTag": "de-DE"}, "eng"], "subtitles": ["eng"]})
    mediux.add_collection_set("119", "Der Herr der Ringe", "bobaflett",
                              [("120", "The Fellowship of the Ring", 2001), ("121", "The Two Towers", 2002)])
    lotr_item = tpdb.add_item("The Lord of the Rings: The Fellowship of the Ring", 2001, "movie")
    tpdb.add_movie_set(lotr_item, "DIIIVOY")

    plex.upload(lotr, poster_for("posteria-lotr", "OLD"))  # uploaded with Posteria before Programarr
    await world.enable_libraries()
    await library.sync()  # existing titles

    for key in (severance, bear, dune):
        item = db.get().one("SELECT * FROM items WHERE key=?", (key,))
        ranked, _ = await catalog.gather_ranked(item)
        preferred = next(r for r in ranked if r.set.designer == "willtong93")
        await binding.bind(key, preferred.set)
    _ = bear_set, arrival

    # New titles after the first sync
    part_two = plex.add_movie("Dune: Part Two", 2024, "693134")
    plex.set_versions(part_two, {"resolution": "4k", "subtitles": ["eng"]},
                      {"audio": ["ger", "eng"], "subtitles": ["ger", "eng"]})
    mediux.add_movie_set("693134", "Dune: Part Two", 2024, "willtong93", popularity=60)
    oppenheimer = plex.add_movie("Oppenheimer", 2023, "872585")  # several designers, none preferred: under Review
    plex.set_versions(oppenheimer, {"resolution": "4k", "audio": ["eng", "fre"], "subtitles": ["eng"]})
    for designer, likes in (("olivier_pons", 40), ("mikenobbs", 22), ("bobaflett", 18), ("chrisdc", 12),
                            ("zarox", 9), ("fwlolx", 6), ("rami_designs", 3)):
        mediux.add_movie_set("872585", "Oppenheimer", 2023, designer, popularity=likes)
    tpdb.add_movie_set(tpdb.add_item("Oppenheimer", 2023, "movie"), "MrBunker")
    plex.add_show("Shōgun", 2024, "126308", "419220", seasons=[1])
    mediux.add_show_set("126308", "Shōgun", 2024, "olivier_pons", [1], popularity=15)
    await tasks.sync_and_process()
    await detect.detect_item(andor)
    # Plex has read everything by now; Programarr checks.
    from app.posters import apply

    for key in list(plex.items):
        plex.refresh(key)
    for row in db.get().query("SELECT item_key, id FROM slots WHERE file IS NOT NULL"):
        await apply.verify(row["item_key"], [row["id"]])
    await build_lists(world)
    world.radarr.add_movie(438631, "Dune", "dune-438631")  # the other movies link to Radarr's search
    world.sonarr.add_series(371980, "Severance", "severance", episodes=19, files=10)
    # The Bear: Plex has seasons 1-3; TMDB knows 5, Sonarr monitors season 4.
    world.tmdb.add_title("tv", 136315, "The Bear", "2022-06-23", tvdb=412429, seasons=[
        (1, 8, "2022-06-23"), (2, 10, "2023-06-22"), (3, 10, "2024-06-26"), (4, 10, "2025-06-25"), (5, None, None)])
    world.sonarr.add_series(412429, "The Bear", "the-bear", seasons=[
        {"seasonNumber": n, "monitored": n != 5, "statistics": {"episodeFileCount": 0, "totalEpisodeCount": 10}}
        for n in (1, 2, 3, 4, 5)])
    await build_flows(world)
    await build_collections(world)
    build_awards(world)
    await build_home(world)
    build_history(world)
    await build_overlays(world)
    build_plays(world)
    build_people(world)


def build_plays(world) -> None:
    """Runtime, date added and plays of the movies in Plex, for its own account only: The Grinch, watched by
    others in Tautulli, is the one unwatched movie under 90 minutes from the last 30 days. Set last, so that
    nothing before sees other dates."""
    import time

    now, minute, day = int(time.time()), 60_000, 86400
    keys = {item["title"]: key for key, item in world.plex.items.items()}
    for title, runtime, added, plays, played in (
        ("The Grinch", 85, None, None, None), ("Dune: Part Two", 166, None, 1, 3),
        ("Oppenheimer", 180, None, None, None), ("Dune", 155, 400, 2, 90), ("Arrival", 116, 700, 1, 500),
        ("Der Herr der Ringe: Die Gefährten", 179, 900, None, 12)):  # started, but not finished
        world.plex.set_movie(keys[title], duration=runtime * minute + 12_000, viewCount=plays,
                             lastViewedAt=played and now - played * day)
        if added:
            world.plex.set_movie(keys[title], addedAt=now - added * day)


def build_people(world) -> None:
    """Directors, cast, studios and labels of the movies in Plex, all made up: two people are called Ana Ruíz, and
    Oppenheimer has no cast at all."""
    plex = world.plex
    keys = {item["title"]: key for key, item in plex.items.items()}
    one, other = plex.add_tag("actor", "Ana Ruíz"), plex.add_tag("actor", "Ana Ruíz")
    for title, director, cast, studio, labels in (
        ("Dune", "Mia Falk", [one, "Bo Lind", "Søren Bøg", "Eli Moss"], "Nordlicht Film", ["Favorites"]),
        ("Dune: Part Two", "Mia Falk", [one, "Bo Lind", "Eli Moss"], "Nordlicht Film", []),
        ("Arrival", "Mia Falk", ["Eli Moss", other], "Ähre Pictures", ["Favorites", "Movie night"]),
        ("Oppenheimer", "Jan Novák", [], "Nordlicht Film", []),
        ("The Grinch", "Eva Sand", ["Bo Lind", "Zoë Ott", "Ada Berg", "Eli Moss"], "Ähre Pictures", ["Christmas", "Kids"]),
        ("Der Herr der Ringe: Die Gefährten", "Jan Novák", [other, "Ada Berg"], "Drei Quellen", ["Favorites"])):
        plex.set_movie(keys[title], studio=studio)
        plex.set_tags(keys[title], director=[director], actor=cast, label=labels)


async def build_overlays(world) -> None:
    """Ratings on MDBList, video details in Plex and dates in Sonarr and Radarr for the overlays; both
    libraries in dry run, with the status band."""
    import datetime as dt

    from app import db
    from app.overlays import engine, store

    world.mdblist.ratings.update({
        "movie:438631": {"imdb": (8.0, 950000), "score": 79, "tomatoes": 83, "popcorn": 90, "tmdb": 78, "trakt": 81,
                         "letterboxd": 78},
        "movie:693134": {"imdb": (8.5, 600000), "score": 86, "tomatoes": 92, "tmdb": 82, "letterboxd": 88},
        "movie:329865": {"imdb": (7.9, 800000), "score": 75, "tomatoes": 94, "tmdb": 76, "letterboxd": 80},
        "movie:120": {"imdb": (8.9, 2000000), "score": 88, "tomatoes": 92, "tmdb": 84, "letterboxd": 86},
        "movie:872585": {"imdb": (8.3, 850000), "score": 84, "tomatoes": 93, "tmdb": 81, "letterboxd": 84},
        "show:95396": {"imdb": (8.7, 300000), "score": 85, "tomatoes": 97, "tmdb": 84},
        "show:83867": {"imdb": (8.5, 250000), "score": 83, "tomatoes": 95, "tmdb": 82},
        "show:136315": {"imdb": (8.5, 270000), "score": 74, "tomatoes": 99, "tmdb": 80},
        "show:95480": {"imdb": (8.2, 120000), "score": 80, "tomatoes": 97, "tmdb": 79},
        "show:655": {"imdb": (8.7, 160000), "score": 80, "tmdb": 83},
        "show:126308": {"imdb": (8.6, 210000), "score": 82, "tomatoes": 99, "tmdb": 85},
    })
    world.mdblist.ratings["movie:360920"]["score"] = 58  # The Grinch, from the lists
    db.get().execute("UPDATE media_cache SET ratings_at=NULL")  # asked before these were on MDBList
    titles = {item["title"]: key for key, item in world.plex.items.items()}
    world.plex.set_video(titles["Dune"], resolution="4k", hdr=True, dovi=True)
    world.plex.set_video(titles["Dune: Part Two"], resolution="4k", hdr=True)
    world.plex.set_video(titles["Oppenheimer"], resolution="4k")
    world.plex.set_video(titles["Der Herr der Ringe: Die Gefährten"], resolution="4k", hdr=True)
    world.plex.set_video(titles["Severance"], resolution="4k", hdr=True, dovi=True)
    world.plex.set_video(titles["Shōgun"], resolution="4k", hdr=True)
    # Status band: new episodes, a new season, a finale, a series finale, a season coming back, a new release.
    now = dt.datetime.now(dt.UTC).replace(microsecond=0)
    sonarr = world.sonarr
    sonarr.add_episode(371980, 2, 1, now - dt.timedelta(days=60))
    sonarr.add_episode(371980, 2, 7, now - dt.timedelta(days=4))
    sonarr.add_episode(371980, 2, 8, now - dt.timedelta(days=1))
    sonarr.add_episode(371980, 2, 9, now + dt.timedelta(days=6), has_file=False)
    sonarr.add_series(386268, "Slow Horses", "slow-horses")
    sonarr.add_episode(386268, 4, 1, now - dt.timedelta(days=2))
    sonarr.add_episode(386268, 4, 2, now - dt.timedelta(days=2))
    sonarr.add_series(419220, "Shōgun", "shogun")
    sonarr.add_episode(419220, 1, 10, now - dt.timedelta(days=3), finale="season")
    world.tmdb.add_title("tv", 83867, "Andor", "2022-09-21", tvdb=393189, seasons=[
        (1, 12, "2022-09-21"), (2, 12, "2025-04-22")])
    sonarr.add_series(393189, "Andor", "andor", status="ended", tmdb=83867)
    sonarr.add_episode(393189, 2, 12, now - dt.timedelta(days=4), finale="series")
    sonarr.add_episode(412429, 4, 1, now + dt.timedelta(days=12), has_file=False)  # The Bear comes back
    world.radarr.add_movie(872585, "Oppenheimer", "oppenheimer-872585",
                           digital=(now - dt.timedelta(days=3)).date().isoformat())
    for key in ("1", "2"):  # off until switched on: here all three
        store.save(key, {"rating": {"on": True}, "quality": {"on": True}, "status": {"on": True}})
    await engine.run("1")
    await engine.run("2")


TOP10_FLOW = {
    "nodes": [
        {"id": "flixpatrol1", "type": "flixpatrol", "position": {"x": 0, "y": 120},
         "config": {"platform": "netflix", "region": "switzerland", "sections": ["movies", "shows"], "limit": 10}},
        {"id": "type1", "type": "type", "position": {"x": 290, "y": 120}, "config": {}},
        {"id": "rating1", "type": "rating", "position": {"x": 580, "y": 0},
         "config": {"metric": "imdb", "min": 6, "missing": "match"}},
        {"id": "radarr1", "type": "radarr", "position": {"x": 870, "y": 0},
         "config": {"quality_profile": 1, "root_folder": "/data/movies", "tags": ["top-10"], "limit": 5,
                    "compare": ["moviefan/netflix-ch"]}},
        {"id": "sonarr1", "type": "sonarr", "position": {"x": 870, "y": 260},
         "config": {"quality_profile": 1, "root_folder": "/data/tv", "tags": ["top-10"]}},
        {"id": "collection1", "type": "collection", "position": {"x": 870, "y": 470},
         "config": {"library": "1", "name": "Top 10 {list}", "sync": "mirror", "order": "list"}},
    ],
    "edges": [
        {"source": "flixpatrol1", "port": "out", "target": "type1"},
        {"source": "type1", "port": "movie", "target": "rating1"},
        {"source": "rating1", "port": "match", "target": "radarr1"},
        {"source": "type1", "port": "show", "target": "sonarr1"},
        {"source": "type1", "port": "movie", "target": "collection1"},
    ],
}


async def build_flows(world) -> None:
    """Netflix Switzerland to Radarr and Sonarr with one dry run, and Trakt trending split by genre, not run yet."""
    from app.flows import engine, store

    world.radarr.add_movie(360920, "The Grinch", "the-grinch-360920")  # in Plex too: the flow leaves it alone
    world.radarr.add_movie(1006, "Woodwalkers 2", "woodwalkers-2-1006", has_file=False)  # in Radarr, not in Plex
    world.radarr.exclude(1007, "Hill 12", 2026)  # excluded in Radarr: no flow adds it
    world.radarr.exclude(536869, "Cats", 2019)
    world.sonarr.exclude(418004, "The Idol", 2023)
    for tmdb_id, name in ((1001, "Guarding Stars"), (1002, "Steps"), (1003, "Heartland"), (1004, "The Christmas Switch")):
        world.radarr.know(tmdb_id, name, 2026)
    for tvdb_id, name, year in ((480001, "The Law of Beasts", 2026), (480002, "The Body", 2026), (450003, "Black Doves", 2024),
                                (383365, "Lupin", 2021), (420005, "The Empress", 2022)):
        world.sonarr.know(tvdb_id, name, year)
    flow_id = store.create("Netflix Switzerland", TOP10_FLOW, "every:6h")
    await engine.run(flow_id)
    store.create("Trakt trending", {
        "nodes": [
            {"id": "trakt1", "type": "trakt", "position": {"x": 0, "y": 120},
             "config": {"chart": "trending", "type": "movies", "limit": 20}},
            {"id": "genre1", "type": "genre", "position": {"x": 290, "y": 120}, "config": {"rules": [
                {"id": "action", "mode": "any", "genres": ["action", "thriller"]},
                {"id": "family", "mode": "any", "genres": ["family", "animation"]},
            ], "each": False}},
            {"id": "radarr1", "type": "radarr", "position": {"x": 580, "y": 0},
             "config": {"quality_profile": 4, "root_folder": "/data/movies", "tags": ["trakt", "action"]}},
            {"id": "radarr2", "type": "radarr", "position": {"x": 580, "y": 260},
             "config": {"quality_profile": 1, "root_folder": "/data/movies", "tags": ["trakt", "family"]}},
        ],
        "edges": [{"source": "trakt1", "port": "out", "target": "genre1"},
                  {"source": "genre1", "port": "action", "target": "radarr1"},
                  {"source": "genre1", "port": "family", "target": "radarr2"}],
    })


async def build_collections(world) -> None:
    """Live flows that keep collections: TMDB trending in list order with a queue, genres from the movie
    library; Plex' franchises and Kometa's collections next to them."""
    from app.collections import franchises
    from app.collections import store as collections
    from app.collections import sync
    from app.flows import engine, store
    from tests.fakes.images import poster_for

    plex, mediux, tpdb, tmdb = world.plex, world.mediux, world.tpdb, world.tmdb
    for tmdb_id, title, date, genres in ((438631, "Dune", "2021-09-15", (878, 12)),
                                         (693134, "Dune: Part Two", "2024-02-27", (878, 12)),
                                         (872585, "Oppenheimer", "2023-07-19", (18, 36)),
                                         (329865, "Arrival", "2016-11-10", (878, 18)),
                                         (120, "The Lord of the Rings: The Fellowship of the Ring", "2001-12-18", (12, 14))):
        tmdb.add_title("movie", tmdb_id, title, date, genres=genres, popularity=40.0)
    tmdb.charts["/trending/movie/week"] = ["movie:693134", "movie:872585", "movie:1006", "movie:360920", "movie:1001"]
    trending = store.create("Trending movies", {
        "nodes": [
            {"id": "tmdb1", "type": "tmdb", "position": {"x": 0, "y": 80}, "config": {"chart": "trending-movie-week", "limit": 20}},
            {"id": "collection1", "type": "collection", "position": {"x": 290, "y": 80},
             "config": {"library": "1", "name": "Trending {month}", "sync": "mirror", "order": "list"}},
        ],
        "edges": [{"source": "tmdb1", "port": "out", "target": "collection1"}],
    }, "every:1d")
    store.update(trending, dry_run=False)
    genres = store.create("Genre collections", {
        "nodes": [
            {"id": "plex1", "type": "plex_library", "position": {"x": 0, "y": 120}, "config": {"library": "1"}},
            {"id": "genre1", "type": "genre", "position": {"x": 290, "y": 120}, "config": {"rules": [
                {"id": "scifi", "mode": "any", "genres": ["science-fiction"]},
                {"id": "family", "mode": "any", "genres": ["family", "animation"]},
            ], "each": True}},
            {"id": "collection1", "type": "collection", "position": {"x": 580, "y": 0},
             "config": {"library": "1", "name": "Science Fiction", "sync": "mirror", "order": "release"}},
            {"id": "collection2", "type": "collection", "position": {"x": 580, "y": 240},
             "config": {"library": "1", "name": "Family", "sync": "mirror", "order": "alpha"}},
        ],
        "edges": [{"source": "plex1", "port": "out", "target": "genre1"},
                  {"source": "genre1", "port": "scifi", "target": "collection1"},
                  {"source": "genre1", "port": "family", "target": "collection2"}],
    }, "every:1d")
    store.update(genres, dry_run=False)
    await engine.run(trending)
    await engine.run(genres)
    shown = collections.for_node(trending, "collection1")
    collections.update(shown["id"], {"show_home": 1, "show_recommended": 1})
    await sync.apply_visibility(shown["id"])
    # Kometa's and hand-made collections; ThePosterDB has posters for the genre names.
    keys = {item["title"]: key for key, item in plex.items.items()}
    plex.add_collection("1", "Christmas Movies", [keys["The Grinch"]], labels=("Kometa",))
    plex.add_collection("1", "IMDb Top 250", [keys["Dune"], keys["Oppenheimer"], keys["Arrival"]], labels=("Kometa",))
    plex.add_collection("1", "Unwatched", [], smart=True)
    plex.add_collection("2", "Apple TV+", [keys["Severance"], keys["Slow Horses"]], labels=("Kometa",))
    # Franchises Plex makes itself from TMDB's movie collections. Dune gets a poster drawn here (waiting for
    # Apply: automation is off), the Lord of the Rings keeps the one uploaded in Plex.
    tmdb.add_collection(726871, "Dune Filmreihe", [(438631, "Dune", "2021-09-15"), (693134, "Dune: Part Two", "2024-02-27")],
                        english=("Dune Collection", ["Dune", "Dune: Part Two"]))
    tmdb.add_collection(119, "Der Herr der Ringe Filmreihe", [
        (120, "Der Herr der Ringe: Die Gefährten", "2001-12-18"), (121, "Der Herr der Ringe: Die zwei Türme", "2002-12-18"),
        (122, "Der Herr der Ringe: Die Rückkehr des Königs", "2003-12-17")],
        english=("The Lord of the Rings Collection", [
            "The Lord of the Rings: The Fellowship of the Ring", "The Lord of the Rings: The Two Towers",
            "The Lord of the Rings: The Return of the King"]))
    plex.add_collection("1", "Dune Filmreihe", [keys["Dune"], keys["Dune: Part Two"]], automatic=True)
    lotr = plex.add_collection("1", "Der Herr der Ringe Filmreihe",
                               [keys["Der Herr der Ringe: Die Gefährten"]], automatic=True)
    plex.upload_collection_poster(lotr, poster_for("own-lotr-collection", "OWN"))
    await franchises.sync()
    # Sets for the movies of Dune: complete or only the first one, on MediUX and on ThePosterDB. Not linked yet.
    first, second = ("438631", "Dune", 2021), ("693134", "Dune: Part Two", 2024)
    mediux.add_collection_set("726871", "Dune Collection", "fwlolx", [first, second], own_poster=True)
    mediux.add_collection_set("726871", "Dune Collection", "mikenobbs", [first])
    page = tpdb.add_item("Dune Collection", None, "collection")
    movies = [tpdb.add_item(title, year, "movie") for _, title, year in (first, second)]
    tpdb.add_collection_set(page, "DIIIVOY", movies)
    tpdb.add_collection_set(page, "MrBunker", movies[:1])
    for name, designers in (("Science Fiction", ("DIIIVOY", "MrBunker")), ("Family", ("fwlolx",))):
        page = tpdb.add_item(name, None, "collection")
        for designer in designers:
            tpdb.add_poster(page, name, designer, None, kind="collection")


async def build_home(world) -> None:
    """Home and Recommended of the movie library: an order kept here that rotates daily, Trending and Plex'
    own rows pinned, Family shown over the holidays only, Trending first in the Collections tab. Kometa's
    Apple TV+ on Home in the TV library."""
    from app.collections import home, sync
    from app.collections import store as collections

    plex = world.plex
    rows = {row["name_template"]: row for row in collections.all_rows()}
    trending, scifi, family = rows["Trending {month}"], rows["Science Fiction"], rows["Family"]
    collections.update(scifi["id"], {"show_recommended": 1, "show_home": 1})
    collections.update(family["id"], {"show_recommended": 1, "show_home": 1, "show_shared": 1,
                                      "active_dates": '[["12-01", "01-06"]]'})
    home.check_schedules()
    for collection in (scifi, family):
        await sync.apply_visibility(collection["id"])
    kometa = {collection["title"]: key for key, collection in plex.collections.items()}
    christmas = kometa["Christmas Movies"]
    await plex_visibility("1", christmas, False, True, False)
    await plex_visibility("2", kometa["Apple TV+"], True, True, True)
    order = ["hub:movie.recentlyreleased", f"collection:{trending['id']}", "hub:movie.recentlyadded",
             f"collection:{scifi['id']}", f"hub:custom.collection.1.{christmas}", f"collection:{family['id']}",
             "hub:movie.genre", "hub:movie.by.actor.or.director"]
    home.save("1", order, {"hub:movie.recentlyreleased", "hub:movie.recentlyadded", "hub:movie.genre",
                           "hub:movie.by.actor.or.director", f"collection:{trending['id']}"})
    home.set_rotation("1", "every:1d")
    await home.apply("1")
    home.save_featured("1", [trending["id"]])
    await home.apply_featured("1")


async def plex_visibility(library_key: str, rating_key: str, recommended: bool, home: bool, shared: bool) -> None:
    """Where Kometa's collections are shown, as Kometa would have left it."""
    from app.plex import Plex

    await Plex.from_settings().set_visibility(library_key, rating_key, recommended, home, shared)


def build_awards(world) -> None:
    """Kometa's IMDb award data for the templates under Flows › From template: a few ceremonies with titles of
    the demo library (Oppenheimer won best picture, Dune and Arrival were nominated, Shōgun won the Emmy) and
    one that is not in Plex (Anora); titles TMDB does not know here stay unmatched."""
    tmdb, awards = world.tmdb, world.awards
    for kind, tmdb_id, imdb, title, date in [
        ("movie", 872585, "tt15398776", "Oppenheimer", "2023-07-19"), ("movie", 438631, "tt1160419", "Dune", "2021-09-15"),
        ("movie", 693134, "tt15239678", "Dune: Part Two", "2024-02-27"), ("movie", 329865, "tt2543164", "Arrival", "2016-11-10"),
        ("movie", 1064213, "tt28607951", "Anora", "2024-10-14"),
        ("tv", 126308, "tt2788316", "Shōgun", "2024-02-27"), ("tv", 136315, "tt14452776", "The Bear", "2022-06-23"),
        ("tv", 95396, "tt11280740", "Severance", "2022-02-17"), ("tv", 95480, "tt5875444", "Slow Horses", "2022-04-01"),
    ]:
        entry = tmdb.catalog.get(f"{kind}:{tmdb_id}")
        if entry is not None:
            entry["imdb"] = imdb
        else:
            tmdb.add_title(kind, tmdb_id, title, date, imdb=imdb)
    oscars = "ev0000003"
    awards.ceremony(oscars, "2026", "oscar", {
        "best motion picture of the year": (["tt30144839", "tt31193180"], ["tt30144839"]),
        "best achievement in directing": (["tt30144839"], ["tt30144839"])})
    awards.ceremony(oscars, "2025", "oscar", {
        "best motion picture of the year": (["tt28607951", "tt15239678"], ["tt28607951"]),
        "best achievement in directing": (["tt28607951"], ["tt28607951"]),
        "best achievement in visual effects": (["tt15239678"], ["tt15239678"])})
    awards.ceremony(oscars, "2024", "oscar", {
        "best motion picture of the year": (["tt15398776", "tt14230458"], ["tt15398776"]),
        "best achievement in directing": (["tt15398776"], ["tt15398776"])})
    awards.ceremony(oscars, "2023", "oscar", {"best motion picture of the year": (["tt6710474"], ["tt6710474"])})
    awards.ceremony(oscars, "2022", "oscar", {
        "best motion picture of the year": (["tt10366460", "tt1160419"], ["tt10366460"]),
        "best achievement in cinematography": (["tt1160419"], ["tt1160419"])})
    awards.ceremony(oscars, "2017", "oscar", {
        "best motion picture of the year": (["tt4975722", "tt2543164"], ["tt4975722"]),
        "best achievement in sound editing": (["tt2543164"], ["tt2543164"])})
    awards.ceremony("ev0000292", "2024", "golden globe", {
        "best motion picture - drama": (["tt15398776"], ["tt15398776"]),
        "best director - motion picture": (["tt15398776"], ["tt15398776"])})
    emmys = "ev0000223"
    awards.ceremony(emmys, "2025", "primetime emmy", {"outstanding drama series": (["tt31938062", "tt11280740"], ["tt31938062"])})
    awards.ceremony(emmys, "2024", "primetime emmy", {
        "outstanding drama series": (["tt2788316", "tt5875444"], ["tt2788316"]),
        "outstanding comedy series": (["tt11815682", "tt14452776"], ["tt11815682"])})


def build_history(world) -> None:
    """What was watched on the server, the same in Tautulli and Tracearr. Tracearr watches a second server too."""
    items = {item["title"]: (int(key), item) for key, item in world.plex.items.items()}
    for kind, title, viewers, plays, hours in (
        ("movie", "Dune: Part Two", "abcd", 6, 14.5), ("movie", "The Grinch", "abcde", 9, 12.0), ("movie", "Oppenheimer", "ab", 2, 5.8),
        ("movie", "Arrival", "a", 1, 1.9), ("show", "Severance", "abc", 41, 33.2), ("show", "The Bear", "abcd", 38, 19.0),
        ("show", "Slow Horses", "ab", 12, 9.4)):
        key, item = items[title]
        ids = {name: number for name, number in (guid["id"].split("://") for guid in item["guids"])}
        world.tautulli.watched("movies" if kind == "movie" else "tv", key, title, 2026, users=len(viewers), plays=plays,
                               hours=hours, section=int(item["section"]))
        world.tracearr.watched(kind, title, item["year"], viewers, plays, hours, tmdb=int(ids["tmdb"]))
    world.tautulli.watched("movies", 990001, "Evening News", 2026, users=6, plays=80, hours=40, section=0, live=1)
    world.tracearr.add_server("Cabin", "jellyfin")
    world.tracearr.watched("movie", "Guarding Stars", 2026, "abcdefg", 9, 15.0, server="Cabin", tmdb=1001)
    world.tracearr.watched("movie", "Arrival", 2016, "f", 2, 3.8, server="Cabin", tmdb=329865)


async def build_lists(world) -> None:
    """Previews of a FlixPatrol TOP 10, an MDBList list and a Trakt chart, one excluded title."""
    from app.lists import exclusions, runs, scrape
    from app.media import store

    world.fill_lists()
    scrape.reset()
    await runs.preview("flixpatrol", runs.prepare("flixpatrol", {"platform": "netflix", "region": "switzerland",
                                                                 "sections": ["movies", "shows"], "limit": 10}))
    await runs.preview("mdblist", runs.prepare("mdblist", {"list": "moviefan/netflix-ch", "limit": 100}))
    await runs.preview("trakt", runs.prepare("trakt", {"chart": "trending", "type": "movies", "limit": 10}))
    power = store.find("show", 2010)
    await exclusions.exclude(None, None, power["id"], "Seen it")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8796)
    parser.add_argument("--data", default="demo-data")
    args = parser.parse_args()

    root = Path(args.data).resolve()
    if root.exists():
        shutil.rmtree(root)
    (root / "data").mkdir(parents=True, exist_ok=True)
    os.environ["PROGRAMARR_DATA_DIR"] = str(root / "data")
    os.environ.setdefault("PROGRAMARR_SCHEDULER", "0")
    os.environ.setdefault("APP_AUTH", "off")  # the demo runs on 127.0.0.1 without a password

    from app import config, db, http, settings
    from tests.fakes.world import World

    config.set_data_dir(root / "data")
    config.ensure_dirs()
    db.init(root / "data" / "programarr.db")
    settings.reset_cache()
    world = World(root)
    http.set_transport(world.router)
    world.configure()
    asyncio.run(build(world))

    import uvicorn

    from app.main import app

    print(f"Programarr demo: http://127.0.0.1:{args.port}  (media folders: {world.media})")
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
