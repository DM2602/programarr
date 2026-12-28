"""All simulated services together, wired into Programarr's settings."""
from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, Response

from app import db, settings
from app.lists import imdb
from app.posters import library

from .arr import FakeArr
from .awards import FakeAwards
from .images import poster_for
from .imdb import FakeImdb
from .letterboxd import FakeLetterboxd
from .lists import FakeFlixPatrol, FakeMdblist, FakeTrakt, fill_tmdb
from .mediux import FakeMediux
from .others import FakeDiscord, FakeFanart, FakeFlareSolverr, FakeTmdb, FakeTvmaze, Router
from .plex import FakePlex
from .plex_watchlist import FakeWatchlist
from .tautulli import FakeTautulli
from .tpdb import FakeTpdb
from .tracearr import FakeTracearr

DISCORD_URL = "https://discord.test/api/webhooks/1/abc"


def _agent_images() -> FastAPI:
    app = FastAPI()

    @app.get("/agent/{name}")
    async def agent(name: str):
        return Response(poster_for(f"agent-{name}", "AGENT"), media_type="image/jpeg")

    return app


class World:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.media = self.root / "media"
        self.plex = FakePlex(self.media)
        self.watchlist = FakeWatchlist(self.plex.token)
        self.mediux = FakeMediux()
        self.tpdb = FakeTpdb()
        self.tmdb = FakeTmdb()
        self.fanart = FakeFanart()
        self.tvmaze = FakeTvmaze()
        self.discord = FakeDiscord()
        self.flixpatrol = FakeFlixPatrol()
        self.mdblist = FakeMdblist()
        self.trakt = FakeTrakt()
        self.awards = FakeAwards()
        self.imdb = FakeImdb()
        self.imdb.hashes = {file: digest for _, _, _, file, digest in imdb.STORED.values()}
        self.letterboxd = FakeLetterboxd()
        self.tautulli = FakeTautulli()
        self.tracearr = FakeTracearr()
        self.radarr = FakeArr("radarr", "radarr-key")
        self.sonarr = FakeArr("sonarr", "sonarr-key")
        self.flare = FakeFlareSolverr({"tpdb.test": self.tpdb.app, "flixpatrol.test": self.flixpatrol.app,
                                       "letterboxd.test": self.letterboxd.app})
        self.apps = {
            "plex.test": self.plex.app,
            "discover.provider.plex.tv": self.watchlist.app,
            "mediux.test": self.mediux.app,
            "mediux-img.test": self.mediux.images_app,
            "tpdb.test": self.tpdb.app,
            "tmdb.test": self.tmdb.app,
            "tmdb-img.test": self.tmdb.images_app,
            "tmdb-images.test": _agent_images(),
            "fanart.test": self.fanart.app,
            "fanart-assets.test": self.fanart.assets_app,
            "tvmaze.test": self.tvmaze.app,
            "discord.test": self.discord.app,
            "flaresolverr.test": self.flare.app,
            "flixpatrol.test": self.flixpatrol.app,
            "mdblist.test": self.mdblist.app,
            "trakt.test": self.trakt.app,
            "awards.test": self.awards.app,
            "imdb.test": self.imdb.app,
            "imdb-hashes.test": self.imdb.hashes_app,
            "letterboxd.test": self.letterboxd.app,
            "boxd.it": self.letterboxd.short_app,
            "tautulli.test": self.tautulli.app,
            "tracearr.test": self.tracearr.app,
            "radarr.test": self.radarr.app,
            "sonarr.test": self.sonarr.app,
        }
        self.router = Router(self.apps)

    def configure(self, **overrides) -> None:
        values = {
            "setup_done": True,
            "plex_url": "https://plex.test",
            "plex_token": self.plex.token,
            "path_maps": [{"plex": "/data/media", "local": str(self.media)}],
            "mediux_api": "https://mediux.test",
            "mediux_site": "https://mediux-site.test",
            "tpdb_base": "https://tpdb.test",
            "tpdb_email": self.tpdb.email,
            "tpdb_password": self.tpdb.password,
            "tpdb_delay": 0,
            "tmdb_key": self.tmdb.key,
            "tmdb_api": "https://tmdb.test/3",
            "tmdb_image": "https://tmdb-img.test/t/p",
            "fanart_key": self.fanart.key,
            "fanart_api": "https://fanart.test/v3",
            "tvmaze_api": "https://tvmaze.test",
            "discord_webhook": DISCORD_URL,
            "designers": [{"source": "any", "name": "willtong93"}, {"source": "tpdb", "name": "DIIIVOY"}],
            "use_mediux_follows": False,
            "automation": True,
            "flixpatrol_base": "https://flixpatrol.test",
            "flixpatrol_delay": 0,
            "mdblist_api": "https://mdblist.test",
            "mdblist_key": self.mdblist.key,
            "trakt_api": "https://trakt.test",
            "trakt_client_id": self.trakt.client_id,
            "awards_url": "https://awards.test",
            "imdb_api": "https://imdb.test/",
            "imdb_hashes": "https://imdb-hashes.test",
            "letterboxd_base": "https://letterboxd.test",
            "letterboxd_delay": 0,
            "tautulli_url": "http://tautulli.test:8181",
            "tautulli_key": self.tautulli.key,
            "tracearr_url": "http://tracearr.test:3000",
            "tracearr_key": self.tracearr.key,
            "radarr_url": "http://radarr.test:7878",
            "radarr_external_url": "https://radarr.example.ch",
            "radarr_key": self.radarr.key,
            "sonarr_url": "http://sonarr.test:8989",
            "sonarr_key": self.sonarr.key,
        }
        values.update(overrides)
        settings.update(values)

    def fill_lists(self) -> None:
        """TMDB titles for the Netflix Switzerland TOP 10, ratings on MDBList, a Trakt chart and lists."""
        fill_tmdb(self.tmdb)
        self.mdblist.ratings.update({
            "movie:1001": {"imdb": (6.4, 5300), "tomatoes": 71, "popcorn": 64},
            "movie:360920": {"imdb": (6.3, 140000), "tomatoes": 60, "popcorn": 61},
            "show:2003": {"imdb": (7.2, 41000), "tomatoes": 88},
            "show:96677": {"imdb": (7.5, 160000), "tomatoes": 95, "popcorn": 89},
        })
        self.mdblist.lists["moviefan/netflix-ch"] = {
            "movies": [
                {"id": 360920, "rank": 379328, "title": "The Grinch", "imdb_id": "tt2709692", "mediatype": "movie",
                 "release_year": 2018},
                # MDBList's TMDB id is wrong here; the IMDb id decides.
                {"id": 1002, "rank": 1544, "title": "Guarding Stars", "imdb_id": "tt9000001", "mediatype": "movie",
                 "release_year": 2026},
            ],
            "shows": [
                {"id": 96677, "rank": 2087, "title": "Lupin", "imdb_id": "tt2531336", "tvdb_id": 383365,
                 "mediatype": "show", "release_year": 2021},
            ],
        }
        def movie(tmdb: int, title: str, year: int, imdb: str | None = None) -> dict:
            slug = title.lower().replace(" ", "-")
            return {"title": title, "year": year, "ids": {"trakt": tmdb + 5, "slug": slug, "imdb": imdb, "tmdb": tmdb}}

        self.trakt.trending = [
            {"watchers": 50, "movie": movie(1001, "Guarding Stars", 2026, "tt9000001")},
            {"watchers": 40, "movie": movie(360920, "The Grinch", 2018, "tt2709692")},
            {"watchers": 30, "movie": movie(1003, "Heartland", 2026)},
        ]
        self.trakt.lists["moviefan/christmas"] = [
            {"rank": 1, "type": "movie", "movie": movie(360920, "The Grinch", 2018, "tt2709692")},
            {"rank": 2, "type": "season", "season": {"number": 1}, "show": {"title": "Lupin", "year": 2021,
                                                                            "ids": {"tmdb": 96677}}},
            {"rank": 3, "type": "show", "show": {"title": "Lupin", "year": 2021,
                                                 "ids": {"trakt": 9, "slug": "lupin", "tmdb": 96677, "tvdb": 383365}}},
        ]
        self.tmdb.charts["/trending/movie/week"] = ["movie:1001", "movie:1002", "movie:360920"]
        self.tmdb.charts["/tv/popular"] = ["tv:2003", "tv:96677"]
        self.tmdb.lists["8001"] = ["movie:360920", "tv:2005"]
        self._fill_watchlist()
        self._fill_imdb()
        self._fill_letterboxd()

    def _fill_watchlist(self) -> None:
        """Movies and shows, newest first. The list names no IDs, only Plex' details of a title do."""
        mine = self.watchlist
        mine.add("movie", "Guarding Stars", 2026, "imdb://tt9000001", "tmdb://1001")
        mine.add("show", "Black Doves", 2024, "tmdb://2003", "tvdb://450003")
        mine.add("movie", "How to Make a Killing", 2026, "tmdb://1010")  # two on TMDB
        mine.add("season", "Season 2", 2026)
        mine.add("show", "Lupin", 2021, "imdb://tt2531336", "tmdb://96677", "tvdb://383365")
        mine.add("movie", "The Grinch", 2018, "imdb://tt2709692", "tmdb://360920")

    def _fill_imdb(self) -> None:
        imdb = self.imdb
        imdb.add("tt2709692", "The Grinch", 2018, popularity=40, rating=6.3, votes=140_000,
                 genres=("Animation", "Comedy", "Family"), keywords=("christmas", "dog"))
        imdb.add("tt9000001", "Guarding Stars", 2026, popularity=1, rating=6.4, votes=5_300, genres=("Action", "Thriller"),
                 keywords=("space-station", "heist"), date="2026-11-14")
        imdb.add("tt9000002", "Steps", 2026, popularity=5, rating=7.1, votes=900, genres=("Drama",), keywords=("dancing",),
                 date="2026-11-21")
        imdb.add("tt9000003", "Heartland", 2026, popularity=9, rating=7.4, votes=22_000, genres=("Drama", "Romance"),
                 keywords=("christmas", "small-town"), date="2026-11-13")
        imdb.add("tt27646728", "Black Doves", 2024, "tvSeries", popularity=12, rating=7.2, votes=41_000,
                 genres=("Drama", "Thriller"), keywords=("christmas", "spy"))
        imdb.add("tt2531336", "Lupin", 2021, "tvSeries", popularity=30, rating=7.5, votes=160_000,
                 genres=("Crime", "Drama"), keywords=("heist", "gentleman-thief"))
        imdb.add("tt3281796", "Power", 2014, "tvSeries", popularity=60, rating=8.1, votes=60_000, genres=("Crime", "Drama"))
        imdb.add("tt9100001", "A Christmas Heist", 2021, "tvEpisode", popularity=900, keywords=("christmas", "heist"))
        imdb.charts = {
            "TOP_RATED_MOVIES": ["tt9000003", "tt9000002", "tt9000001", "tt2709692"],
            "TOP_RATED_TV_SHOWS": ["tt3281796", "tt2531336", "tt27646728"],
            "MOST_POPULAR_MOVIES": ["tt9000001", "tt9000002", "tt9000003"],
            "MOST_POPULAR_TV_SHOWS": ["tt27646728", "tt2531336"],
        }
        imdb.lists["ls000000001"] = {"name": "Christmas  evenings", "ids": ["tt2709692", "tt9100001", "tt27646728", "tt9000003"]}
        imdb.lists["ur1000001"] = {"name": "WATCHLIST", "ids": ["tt9000002", "tt2531336", "tt9000001"]}
        imdb.lists["ls000000002"] = {"ids": [], "private": True}
        imdb.profiles["p.abc123"] = "ur1000001"

    def _fill_letterboxd(self) -> None:
        site = self.letterboxd
        site.add("guarding-stars", "Guarding Stars", 2026, tmdb=1001, imdb="tt9000001")
        site.add("the-grinch", "The Grinch", 2018, tmdb=360920, imdb="tt2709692")
        site.add("how-to-make-a-killing-2026", "How to Make a Killing", 2026, tmdb=1010)  # two on TMDB
        site.add("never-surrender", "Never Surrender", 2026, tmdb=1007)  # another title on TMDB
        site.add("lupin", "Lupin", 2021, tmdb=96677, kind="show")
        site.add("steps", "Steps", 2026, tmdb=1002)
        site.add("home-video", "Home Video", None)  # not on TMDB, its page links nowhere
        site.charts = {
            "popular/this/week": ["guarding-stars", "how-to-make-a-killing-2026", "the-grinch"],
            "popular": ["the-grinch", "guarding-stars"],
            "by/rating": ["steps", "the-grinch"],
        }
        site.pages = {
            "moviefan/list/snow-days": {"title": "Snow days", "slugs": ["the-grinch", "lupin", "never-surrender", "home-video"]},
            "moviefan/list/snow-days/by/rating": {"title": "Snow days", "slugs": ["lupin", "the-grinch"]},
            "moviefan/watchlist": {"title": "Moviefan’s Watchlist", "slugs": ["steps", "guarding-stars"]},
            "moviefan/films/by/date": {"title": "Moviefan’s films", "slugs": ["the-grinch"]},
            "moviefan/likes/films": {"title": "Films Moviefan likes", "slugs": ["guarding-stars", "steps"]},
            "newcomer/watchlist": {"title": "Newcomer’s Watchlist", "slugs": []},
            "secret/watchlist": {"title": "", "slugs": [], "private": True},
        }
        site.feeds["moviefan"] = [
            {"title": "The Grinch", "year": 2018, "tmdb": 360920, "watched": "2026-12-12"},
            {"list": "Snow days"},
            {"title": "Lupin", "year": 2021, "tmdb": 96677, "tag": "tvId", "watched": "2026-12-19"},
            {"title": "The Grinch", "year": 2018, "tmdb": 360920, "watched": "2025-12-24"},
            {"title": "Steps", "year": 2026, "pub": "Mon, 14 Dec 2026 08:30:00 +1300"},  # a review without a day
        ]
        site.short["Xy1"] = "moviefan/list/snow-days"
        site.short["Fi1m"] = "film/the-grinch"

    async def enable_libraries(self) -> None:
        await library.refresh_libraries()
        db.get().execute("UPDATE libraries SET enabled=1")
