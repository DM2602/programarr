"""IMDb, Letterboxd, Tautulli and Tracearr as list sources."""
import pytest
from fastapi.testclient import TestClient

from app import cache, config, db, settings
from app.lists import imdb, letterboxd, runs, scrape, tautulli, tracearr
from app.lists.base import RawEntry, SourceError
from app.media import normalize


@pytest.fixture
def sites(world):
    world.fill_lists()
    scrape.reset()
    return world


async def read(source: str, params: dict) -> tuple[dict, dict, list[dict]]:
    """A preview: its result, the stored run and the entries with the TMDB ID they matched."""
    result = await runs.preview(source, runs.prepare(source, params))
    run = db.get().one("SELECT * FROM parser_runs WHERE id=?", (result["run"],))
    rows = db.get().query("SELECT e.*, m.tmdb_id FROM parser_entries e LEFT JOIN media_cache m ON m.id=e.media_id "
                          "WHERE run_id=? ORDER BY position", (result["run"],))
    return result, run, rows


def titles(rows: list[dict]) -> list[str]:
    return [row["raw_title"] for row in rows]


# -- IMDb ------------------------------------------------------------------------------------------

async def test_imdb_charts_in_rank_order_matched_by_id(sites):
    result, run, rows = await read("imdb", {"chart": "top-movies", "limit": 3})
    assert result["outcome"] == "ok" and run["label"] == "IMDb Top 250 movies"
    assert titles(rows) == ["Heartland", "Steps", "Guarding Stars"] and [row["position"] for row in rows] == [1, 2, 3]
    assert [(row["method"], row["raw_kind"], row["tmdb_id"]) for row in rows] == [("id", "movie", 1003), ("id", "movie", 1002),
                                                                                 ("id", "movie", 1001)]
    assert db.loads(rows[0]["raw_ids"]) == {"imdb": "tt9000003"} and rows[0]["raw_url"] == "https://www.imdb.com/title/tt9000003/"
    assert rows[0]["raw_year"] == 2026
    _, run, rows = await read("imdb", {"chart": "popular-shows", "limit": 250})
    assert run["label"] == "IMDb most popular TV shows" and titles(rows) == ["Black Doves", "Lupin"]
    assert [row["tmdb_id"] for row in rows] == [2003, 96677]
    params = runs.prepare("imdb", {"chart": "top-shows"})
    assert params["limit"] == 250 and runs.adapter("imdb").name(params) == "IMDb Top 250"


async def test_imdb_list_page_by_page_without_episodes(sites):
    sites.imdb.page = 2  # four titles, two per answer
    result, run, rows = await read("imdb", {"chart": "list", "list": "https://www.imdb.com/de/list/ls000000001/?sort=x"})
    assert titles(rows) == ["The Grinch", "Black Doves", "Heartland"] and [row["position"] for row in rows] == [1, 2, 3]
    assert run["label"] == "Christmas evenings" and run["status"] == "partial"
    assert db.loads(run["notes"]) == ["Left out: 1 episode, game or podcast"] and result["incomplete"] is None
    assert len(sites.imdb.queries) == 2 and sites.imdb.queries[1]["variables"]["after"] == "2"
    sites.imdb.queries.clear()
    _, _, rows = await read("imdb", {"chart": "list", "list": "ls000000001", "limit": 1})
    assert titles(rows) == ["The Grinch"] and len(sites.imdb.queries) == 1


async def test_imdb_watchlist_newest_first_and_private_lists(sites):
    _, run, rows = await read("imdb", {"chart": "list", "list": "https://www.imdb.com/user/ur1000001/watchlist/"})
    assert titles(rows) == ["Guarding Stars", "Lupin", "Steps"] and run["label"] == "IMDb watchlist ur1000001"
    _, _, rows = await read("imdb", {"chart": "list", "list": "https://www.imdb.com/user/p.abc123/watchlist/?ref_=x"})
    assert titles(rows) == ["Guarding Stars", "Lupin", "Steps"]
    asked = len(sites.imdb.queries)
    await read("imdb", {"chart": "list", "list": "p.abc123"})
    assert len(sites.imdb.queries) == asked + 1  # the number behind the profile is known now
    for address, message in (("ls000000002", "IMDb: this list is private"), ("ls999999999", "IMDb has no list ls999999999"),
                             ("ur404", "IMDb has no public watchlist ur404"), ("p.nobody", "IMDb has no user p.nobody")):
        result, _, _ = await read("imdb", {"chart": "list", "list": address})
        assert result["outcome"] == "error" and result["message"] == message


async def test_imdb_takes_a_new_hash_from_kometa(sites):
    sites.imdb.hashes["LIST_HASH"] = "a" * 64
    params = {"chart": "list", "list": "ls000000001"}
    _, _, rows = await read("imdb", params)
    assert len(rows) == 3 and cache.get("imdb:LIST_HASH") == "a" * 64
    before = sum("imdb-hashes" in line for line in sites.router.log)
    await read("imdb", params)
    assert sum("imdb-hashes" in line for line in sites.router.log) == before == 1  # remembered


async def test_imdb_lists_without_a_known_hash(sites):
    """Kometa has not caught up with a change either: the query is written out, for some hours right away."""
    for file, digest in sites.imdb.hashes.items():
        sites.imdb.published[file], sites.imdb.hashes[file] = digest, "b" * 64
    sites.imdb.page = 2
    _, run, rows = await read("imdb", {"chart": "list", "list": "ls000000001"})
    assert titles(rows) == ["The Grinch", "Black Doves", "Heartland"] and run["label"] == "Christmas evenings"
    assert ["query" in body for body in sites.imdb.queries] == [False, True, True]
    assert cache.get("imdb:LIST_HASH") == imdb.WRITTEN
    _, _, rows = await read("imdb", {"chart": "list", "list": "ur1000001"})
    assert titles(rows) == ["Guarding Stars", "Lupin", "Steps"]
    result, _, _ = await read("imdb", {"chart": "list", "list": "ls000000002"})
    assert result["message"] == "IMDb: this list is private"
    sites.imdb.written_lists = False
    result, _, _ = await read("imdb", {"chart": "list", "list": "ls000000001"})
    assert result["message"] == "IMDb changed how its lists are read, try again later"


async def test_imdb_refusals(sites):
    sites.imdb.blocked = True
    result, _, _ = await read("imdb", {"chart": "top-movies"})
    assert result["message"] == "IMDb refuses requests from this address (bot check)"
    settings.set("imdb_api", "https://nowhere.test/")
    result, _, _ = await read("imdb", {"chart": "top-movies"})
    assert result["message"] == "IMDb returned 502"


def search(query: str) -> tuple[dict, dict]:
    return imdb.parse_search(imdb._filters(f"https://www.imdb.com/search/title/?{query}"))


def test_imdb_search_address_becomes_filters():
    constraints, sort = search("title_type=feature,tv_movie&genres=sci-fi,!horror&release_date=2020,2024-02&user_rating=7,"
                               "&num_votes=10000,&countries=ch&primary_language=DE&keywords=time travel&runtime=,120"
                               "&certificates=US%3APG-13&role=nm0000138,!nm0000115&sort=user_rating,desc&ref_=adv&count=100")
    assert constraints == {
        "titleTypeConstraint": {"anyTitleTypeIds": ["movie", "tvMovie"]},
        "genreConstraint": {"allGenreIds": ["Sci-Fi"], "excludeGenreIds": ["Horror"]},
        "releaseDateConstraint": {"releaseDateRange": {"start": "2020-01-01", "end": "2024-02-29"}},
        "userRatingsConstraint": {"aggregateRatingRange": {"min": 7}, "ratingsCountRange": {"min": 10000}},
        "originCountryConstraint": {"allCountries": ["CH"]},
        "languageConstraint": {"anyPrimaryLanguages": ["de"]},
        "keywordConstraint": {"allKeywords": ["time-travel"]},
        "runtimeConstraint": {"runtimeRangeMinutes": {"max": 120}},
        "certificateConstraint": {"anyRegionCertificateRatings": [{"rating": "PG-13", "region": "US"}]},
        "titleCreditsConstraint": {"allCredits": [{"nameId": "nm0000138"}], "excludeCredits": [{"nameId": "nm0000115"}]},
    }
    assert sort == {"sortBy": "USER_RATING", "sortOrder": "DESC"}
    # Groups, ranks and awards; a single value is a range of its own; no title type: all movies and shows.
    constraints, sort = search("groups=top_250,oscar_winners,best_picture_nominee&moviemeter=1,500&user_rating=8.5&adult=include")
    assert constraints["rankedTitleListConstraint"] == {"allRankedTitleLists": [
        {"rankRange": {"max": 250}, "rankedTitleListType": "TOP_RATED_MOVIES"},
        {"rankRange": {"min": 1, "max": 500}, "rankedTitleListType": "TITLE_METER"}]}
    assert constraints["awardConstraint"] == {"allEventNominations": [
        {"eventId": "ev0000003", "winnerFilter": "WINNER_ONLY"}, {"eventId": "ev0000003", "searchAwardCategoryId": "bestPicture"}]}
    assert constraints["userRatingsConstraint"] == {"aggregateRatingRange": {"min": 8.5, "max": 8.5}}
    assert constraints["titleTypeConstraint"] == {"anyTitleTypeIds": list(imdb.KINDS)}
    assert sort == {"sortBy": "POPULARITY", "sortOrder": "ASC"}
    assert "tvEpisode" not in constraints["titleTypeConstraint"]["anyTitleTypeIds"]
    # Fixed words stand without quotes, texts with them.
    assert imdb.literal(constraints["explicitContentConstraint"]) == "{explicitContentFilter: INCLUDE_ADULT}"
    assert imdb.literal({"searchTerm": 'The "best"', "limits": [1, 2.5]}) == '{searchTerm: "The \\"best\\"", limits: [1, 2.5]}'


@pytest.mark.parametrize("query, message", [
    ("genres=horror&colors=color&has=trivia", "IMDb's filters colors, has cannot be used here"),
    ("genres=horror&online_availability=US/IMDb", "IMDb's filter online availability cannot be used here"),
    ("title_type=tv_episode,video_game", "only movies and shows can be used"),
    ("title_type=film", "unknown title type film"),
    ("genres=scary", "unknown genre scary"),
    ("groups=now-playing-us", "unknown title group now-playing-us"),
    ("release_date=soon,", "cannot read the date soon"),
    ("release_date=2024-13,", "cannot read the date 2024-13"),
    ("user_rating=good,", "cannot read the number good"),
    ("lists=!watchlist", "your own watchlist needs an IMDb account"),
    ("country_of_origin=!US", "cannot exclude country of origin"),
    ("companies=disney", "cannot use disney"),
    ("genres=horror&sort=my_rating,desc", "cannot sort by my_rating,desc"),
    ("ref_=nav", "the address has no filters"),
])
def test_imdb_search_says_what_it_cannot_do(world, query, message):
    with pytest.raises(SourceError, match="Search: ") as caught:
        runs.prepare("imdb", {"chart": "search", "search": f"https://www.imdb.com/search/title/?{query}"})
    assert message in str(caught.value)


async def test_imdb_advanced_search(sites):
    address = "www.imdb.com/de/search/title/?explore=genres&genres=drama&num_votes=20000,&sort=user_rating,desc&ref_=x"
    params = runs.prepare("imdb", {"chart": "search", "search": address, "limit": 3})
    assert params["search"] == "https://www.imdb.com/search/title/?genres=drama&num_votes=20000,&sort=user_rating,desc"
    sites.imdb.page = 2
    result, run, rows = await read("imdb", params)
    assert titles(rows) == ["Power", "Lupin", "Heartland"] and result["outcome"] == "ok"
    assert run["label"] == "IMDb search: drama, votes 20000–"
    assert ', after: "2",' in sites.imdb.queries[-1]["query"]
    for wrong in ("https://www.imdb.com/find/?q=x", "https://example.com/search/title/?genres=drama", "horror"):
        with pytest.raises(SourceError, match="Search: paste the address"):
            runs.prepare("imdb", {"chart": "search", "search": wrong})


async def test_imdb_keywords(sites):
    result, run, rows = await read("imdb", {"chart": "keywords", "keywords": ["Christmas", "small town "], "type": "both"})
    assert titles(rows) == ["Heartland", "Black Doves", "The Grinch"]  # by popularity, without the episode
    assert run["label"] == "IMDb movies and shows with christmas, small town" and result["outcome"] == "ok"
    _, run, rows = await read("imdb", {"chart": "keywords", "keywords": ["christmas", "small-town"], "match": "all"})
    assert titles(rows) == ["Heartland"] and run["label"] == "IMDb movies with christmas and small town"
    _, _, rows = await read("imdb", {"chart": "keywords", "keywords": "christmas", "sort": "rating", "votes": 50_000})
    assert titles(rows) == ["The Grinch"]
    _, _, rows = await read("imdb", {"chart": "keywords", "keywords": ["heist"], "type": "shows", "sort": "newest"})
    assert titles(rows) == ["Lupin"] and "releaseDateRange: {end:" in sites.imdb.queries[-1]["query"]
    # Nothing found is more likely a typo: a mirrored collection must not take it for an empty list.
    result, run, rows = await read("imdb", {"chart": "keywords", "keywords": ["chrismas"]})
    assert not rows and run["status"] == "partial" and result["incomplete"] == "IMDb found no titles"


def test_imdb_form(world):
    for params, message in (({"chart": "list"}, "List address is missing"), ({"chart": "list", "list": "nonsense"}, "List: paste"),
                            ({"chart": "list", "list": "https://www.imdb.com/user/ur123/ratings/"}, "List: paste"),
                            ({"chart": "keywords"}, "Keywords: add at least one"), ({"chart": "keywords", "keywords": ["--"]}, "Keywords"),
                            ({"chart": "search"}, "Search address is missing"), ({"chart": "top-movies", "limit": 1001}, "Titles: 1–1000")):
        with pytest.raises(SourceError, match=message):
            runs.prepare("imdb", params)
    clean = runs.prepare("imdb", {"chart": "top-movies", "list": "ls1", "keywords": ["x"], "votes": 5, "search": "y"})
    assert clean["list"] == clean["search"] == "" and clean["keywords"] == [] and clean["votes"] is None


# -- Letterboxd ------------------------------------------------------------------------------------

def film_pages(world) -> list[str]:
    return [path for path in world.letterboxd.requests if path.startswith("/film/")]


async def test_letterboxd_popular_page_by_page(sites):
    sites.letterboxd.per_page = 2
    result, run, rows = await read("letterboxd", {"chart": "popular", "period": "week"})
    assert run["label"] == "Letterboxd popular films – week" and result["outcome"] == "ok"
    assert titles(rows) == ["Guarding Stars", "How to Make a Killing", "The Grinch"]
    assert rows[0]["raw_url"] == "https://letterboxd.com/film/guarding-stars/"
    # Title and year settle two of them. Two films share the third name: its page decides.
    assert [(row["status"], row["method"], row["tmdb_id"]) for row in rows] == [
        ("matched", "exact", 1001), ("matched", "id", 1010), ("matched", "exact", 360920)]
    assert film_pages(sites) == ["/film/how-to-make-a-killing-2026/"]
    # Again within two hours: neither the chart nor the film is loaded.
    loaded = len(sites.letterboxd.requests)
    _, _, rows = await read("letterboxd", {"chart": "popular", "period": "week"})
    assert len(sites.letterboxd.requests) == loaded and rows[1]["tmdb_id"] == 1010
    _, run, rows = await read("letterboxd", {"chart": "popular", "period": "all", "limit": 1})
    assert titles(rows) == ["The Grinch"] and run["label"] == "Letterboxd popular films – all time"
    _, run, rows = await read("letterboxd", {"chart": "rated"})
    assert titles(rows) == ["Steps", "The Grinch"] and run["label"] == "Letterboxd highest rated films"


async def test_letterboxd_list_with_a_series_and_an_unknown_film(sites):
    _, run, rows = await read("letterboxd", {"chart": "list", "list": "https://letterboxd.com/Moviefan/list/snow-days/detail/page/2/"})
    assert run["label"] == "Snow days" and titles(rows) == ["The Grinch", "Lupin", "Never Surrender", "Home Video"]
    found = {row["raw_title"]: (row["method"], row["tmdb_id"], row["raw_kind"]) for row in rows}
    assert found["Lupin"] == ("exact", 96677, None)  # a series, also without its page
    assert found["Never Surrender"] == ("id", 1007, "movie")  # only an alternative title on TMDB
    assert found["Home Video"] == (None, None, None)
    assert film_pages(sites) == ["/film/never-surrender/", "/film/home-video/"]
    # The list is read anew each time; films without a link are not asked for again right away.
    await read("letterboxd", {"chart": "list", "list": "moviefan/list/snow-days"})
    assert len(film_pages(sites)) == 2 and sites.letterboxd.requests.count("/moviefan/list/snow-days/") == 2
    _, _, rows = await read("letterboxd", {"chart": "list", "list": "letterboxd.com/moviefan/list/snow-days/by/rating/"})
    assert titles(rows) == ["Lupin", "The Grinch"]


async def test_letterboxd_short_address(sites):
    _, run, rows = await read("letterboxd", {"chart": "list", "list": "https://boxd.it/Xy1", "limit": 1})
    assert titles(rows) == ["The Grinch"] and run["label"] == "Snow days"
    await read("letterboxd", {"chart": "list", "list": "boxd.it/Xy1", "limit": 1})
    assert sites.router.log.count("GET boxd.it/Xy1") == 1
    for code in ("Fi1m", "gone"):
        result, _, _ = await read("letterboxd", {"chart": "list", "list": f"https://boxd.it/{code}"})
        assert result["message"] == f"https://boxd.it/{code} leads to no list, paste the list's full address"


async def test_letterboxd_member_lists(sites):
    _, run, rows = await read("letterboxd", {"chart": "watchlist", "user": "https://letterboxd.com/Moviefan/watchlist/"})
    assert run["label"] == "Letterboxd watchlist – moviefan" and titles(rows) == ["Steps", "Guarding Stars"]
    _, _, rows = await read("letterboxd", {"chart": "films", "user": "moviefan"})
    assert titles(rows) == ["The Grinch"]
    _, run, rows = await read("letterboxd", {"chart": "likes", "user": "@moviefan"})
    assert titles(rows) == ["Guarding Stars", "Steps"] and run["label"] == "Letterboxd liked films – moviefan"
    result, run, rows = await read("letterboxd", {"chart": "watchlist", "user": "newcomer"})
    assert result["outcome"] == "ok" and not rows  # empty, not broken
    result, _, _ = await read("letterboxd", {"chart": "watchlist", "user": "nobody"})
    assert result["message"] == "Letterboxd has no member nobody"
    result, _, _ = await read("letterboxd", {"chart": "list", "list": "moviefan/list/gone"})
    assert result["message"] == "Letterboxd has no list moviefan/list/gone"
    # The page of a private list carries Cloudflare's script, but it is Letterboxd's own answer.
    result, _, _ = await read("letterboxd", {"chart": "watchlist", "user": "secret"})
    assert result["message"] == "Letterboxd: this list or profile is private" and sites.flare.calls == 0


async def test_letterboxd_recently_watched(sites):
    _, run, rows = await read("letterboxd", {"chart": "diary", "user": "moviefan"})
    assert run["label"] == "Letterboxd recently watched – moviefan"
    # Newest day first, each film once, without the list among the entries.
    assert [(row["raw_title"], row["method"], row["tmdb_id"]) for row in rows] == [
        ("Lupin", "id", 96677), ("Steps", "exact", 1002), ("The Grinch", "id", 360920)]
    assert [db.loads(row["extra"]) for row in rows] == [{"watched": "2026-12-19"}, {"watched": "2026-12-14"},
                                                        {"watched": "2026-12-12"}]
    assert sites.letterboxd.requests == ["/moviefan/rss/"]


def test_letterboxd_feed_drops_unsafe_links():
    xml = """<?xml version="1.0" encoding="utf-8"?>
    <rss version="2.0" xmlns:letterboxd="https://letterboxd.com" xmlns:tmdb="https://themoviedb.org">
      <channel>
        <item>
          <link>javascript:alert(1)</link>
          <letterboxd:filmTitle>Evil</letterboxd:filmTitle>
          <letterboxd:watchedDate>2026-12-20</letterboxd:watchedDate>
        </item>
        <item>
          <link>https://letterboxd.com/moviefan/film/dune/</link>
          <letterboxd:filmTitle>Dune</letterboxd:filmTitle>
          <letterboxd:watchedDate>2026-12-19</letterboxd:watchedDate>
        </item>
      </channel>
    </rss>"""
    films = letterboxd.parse_feed(xml)
    assert [(f["title"], f["url"]) for f in films] == [
        ("Evil", ""),
        ("Dune", "https://letterboxd.com/moviefan/film/dune/"),
    ]


async def test_letterboxd_behind_cloudflare(sites):
    sites.letterboxd.challenge = True
    result, _, _ = await read("letterboxd", {"chart": "popular"})
    assert result["message"] == "Letterboxd shows a Cloudflare check. Set up FlareSolverr under Settings › Sources."
    settings.set("flaresolverr_url", "https://flaresolverr.test")
    _, _, rows = await read("letterboxd", {"chart": "popular"})
    assert len(rows) == 3 and sites.flare.calls == 1  # the cookie serves the film page too
    scrape.reset()
    result, _, _ = await read("letterboxd", {"chart": "watchlist", "user": "secret"})
    assert result["message"] == "Letterboxd: this list or profile is private"


async def test_letterboxd_stops_asking_when_film_pages_fail(sites):
    settings.set("letterboxd_base", "https://letterboxd.test")
    page = await scrape.page("https://letterboxd.test/moviefan/list/snow-days/", 0, "Letterboxd")
    assert len(letterboxd.parse_films(page)[0]) == 4  # not the covers beside the list
    params = runs.prepare("letterboxd", {"chart": "list", "list": "moviefan/list/snow-days"})
    source = runs.adapter("letterboxd")
    fetch = source.fetch

    async def then_blocked(params):
        found = await fetch(params)
        sites.letterboxd.challenge = True
        return found

    source.fetch = then_blocked
    try:
        result = await runs.preview("letterboxd", params)
    finally:
        del source.fetch
    run = db.get().one("SELECT * FROM parser_runs WHERE id=?", (result["run"],))
    assert run["status"] == "partial" and db.loads(run["notes"]) == [
        "Letterboxd shows a Cloudflare check. Set up FlareSolverr under Settings › Sources."]
    assert len(film_pages(sites)) == 1 and run["matched"] == 3  # the rest as far as title and year go
    assert result["incomplete"].startswith("Letterboxd shows a Cloudflare check")  # no reason to drop titles


def test_letterboxd_page_without_films():
    with pytest.raises(SourceError, match="layout changed"):
        letterboxd.parse_films("<html><body><h1>Popular</h1></body></html>")
    film = letterboxd.parse_ids('<body data-tmdb-type="tv" data-tmdb-id="87108"></body>')
    assert film == {"tmdb": 87108, "kind": "show"}
    old = letterboxd.parse_films('<ul><li class="poster-container"><div data-film-slug="alien"><img alt="Alien"></div></li></ul>')
    assert old == ([{"slug": "alien", "title": "Alien", "year": None}], False, None)
    tile = letterboxd.parse_films('<div class="react-component griditem" data-item-slug="heat-1995" data-item-link="/film/heat-1995/" '
                                  'data-item-name="Heat\u00a0(1995)"></div><a class="next" href="/x/films/page/2/">Older</a>')
    assert tile == ([{"slug": "heat-1995", "title": "Heat", "year": 1995}], True, None)


def test_letterboxd_form(world):
    for params, message in (({"chart": "list", "list": "https://letterboxd.com/moviefan/"}, "List: paste the address"),
                            ({"chart": "list"}, "List address is missing"), ({"chart": "watchlist"}, "Member is missing"),
                            ({"chart": "diary", "user": "no spaces please"}, "Member: enter the name")):
        with pytest.raises(SourceError, match=message):
            runs.prepare("letterboxd", params)
    clean = runs.prepare("letterboxd", {"chart": "rated", "period": "year", "user": "x", "list": "y"})
    assert clean == {"chart": "rated", "period": "week", "list": "", "user": "", "limit": 100}


def test_an_exact_match_is_only_open_with_a_namesake():
    exact = normalize.Match("matched", "exact", 1, 1.0, [{"similarity": 0.94}])
    assert not exact.open
    exact.candidates.append({"similarity": 1.0})
    assert exact.open and normalize.Match("matched", "year±1", 1).open and normalize.Match("failed").open
    assert not normalize.Match("matched", "id", 1).open and not normalize.Match("excluded", "ignored").open
    assert not normalize.Match("failed", "error").open  # TMDB does not answer: the page would not help


# -- Tautulli --------------------------------------------------------------------------------------

@pytest.fixture
async def server(sites):
    """A Plex server with a history in Tautulli."""
    plex, history = sites.plex, sites.tautulli
    grinch = plex.add_movie("Der Grinch", 2018, "360920", "tt2709692")
    stars = plex.add_movie("Guarding Stars", 2026, "1001")
    lupin = plex.add_show("Lupin", 2021, "96677", "383365")
    doves = plex.add_show("Black Doves", 2024, "2003")
    await sites.enable_libraries()
    from app.posters import library
    await library.sync()
    steps = plex.add_movie("Steps", 2026, "1002")  # after the sync: only Plex knows it
    history.watched("movies", int(grinch), "The Grinch", 2018, users=3, plays=4, hours=6.2, section=1)
    history.watched("movies", int(stars), "Guarding Stars", 2026, users=1, plays=9, hours=12, section=1)
    history.watched("movies", int(steps), "Steps", 2026, users=2, plays=2, hours=3, section=1)
    history.watched("movies", 99999, "Heartland", 2026, users=1, plays=1, hours=1.5, section=1)  # gone from Plex
    history.watched("movies", 88888, "Evening News", 2026, users=5, plays=50, hours=25, section=0, live=1)
    history.watched("tv", int(lupin), "Lupin", 2023, users=2, plays=10, hours=8, section=2)
    history.watched("tv", int(doves), "Black Doves", 2025, users=1, plays=6, hours=9.5, section=2)
    return sites


async def test_tautulli_most_popular_movies(server):
    result, run, rows = await read("tautulli", {"chart": "popular", "days": 30})
    assert run["label"] == "Tautulli most popular movies – 30 days" and result["outcome"] == "ok"
    # By viewers and without live TV; IDs from the library, from Plex, or the title where Plex has it no more.
    assert [(row["raw_title"], row["method"], row["tmdb_id"]) for row in rows] == [
        ("Der Grinch", "id", 360920), ("Steps", "id", 1002), ("Guarding Stars", "id", 1001), ("Heartland", "exact", 1003)]
    assert db.loads(rows[0]["extra"]) == {"viewers": 3, "plays": 4}
    assert db.loads(rows[0]["raw_ids"]) == {"tmdb": 360920, "imdb": "tt2709692"}
    assert server.tautulli.queries == [{"cmd": "get_home_stats", "stat_id": "popular_movies", "time_range": "30",
                                        "stats_type": "plays", "stats_count": "45"}]
    _, _, rows = await read("tautulli", {"chart": "popular", "limit": 2})
    assert titles(rows) == ["Der Grinch", "Steps"]


async def test_tautulli_most_watched(server):
    _, run, rows = await read("tautulli", {"chart": "watched", "limit": 1})
    assert titles(rows) == ["Guarding Stars"] and db.loads(rows[0]["extra"]) == {"plays": 9, "hours": 12.0}
    _, run, rows = await read("tautulli", {"chart": "watched", "type": "shows", "by": "duration", "days": 1, "library": "2"})
    assert run["label"] == "Tautulli most watched shows – 1 day, Serien"
    # The show's own year, not the one of the episode Tautulli names.
    assert [(row["raw_title"], row["raw_year"], row["tmdb_id"]) for row in rows] == [("Black Doves", 2024, 2003), ("Lupin", 2021, 96677)]
    assert server.tautulli.queries[-1]["section_id"] == "2" and server.tautulli.queries[-1]["stats_type"] == "duration"
    server.tautulli.as_list = True
    _, _, rows = await read("tautulli", {"chart": "watched", "type": "shows"})
    assert titles(rows) == ["Lupin", "Black Doves"]
    for params, message in (({"library": "2"}, "Library: Serien has no movies"), ({"library": "77"}, "Library: select one"),
                            ({"days": 0}, "Days: 1–3650")):
        with pytest.raises(SourceError, match=message):
            runs.prepare("tautulli", params)


async def test_tautulli_problems(server):
    fake = server.tautulli
    params = {"chart": "popular"}
    fake.enabled = False
    assert (await read("tautulli", params))[0]["message"] == "Tautulli: the API is off (Tautulli's settings, Web Interface)"
    fake.enabled = True
    settings.set("tautulli_key", "wrong")
    assert (await read("tautulli", params))[0]["message"] == "Tautulli rejects the API key"
    settings.set("tautulli_url", "https://plex.test")
    assert (await read("tautulli", params))[0]["message"].startswith("Tautulli returned 4")
    settings.set("tautulli_url", "")
    with pytest.raises(SourceError, match="Set up Tautulli under Settings › Services"):
        runs.prepare("tautulli", params)


async def test_tautulli_ids_of_the_old_plex_agents(sites):
    row = {"title": "Lupin", "year": 2023, "rating_key": 4711, "guid": "com.plexapp.agents.thetvdb://383365/1/2?lang=en"}
    entry = await tautulli.Tautulli._entry(row, "show", 1)
    assert entry == RawEntry(position=1, title="Lupin", year=None, kind="show", ids={"tvdb": 383365})


# -- Tracearr --------------------------------------------------------------------------------------

@pytest.fixture
async def watched(sites):
    """Two libraries in Plex; Tracearr watches that server and a Jellyfin with some of the same titles."""
    plex, history = sites.plex, sites.tracearr
    plex.add_movie("Der Grinch", 2018, "360920", "tt2709692")
    plex.add_movie("Guarding Stars", 2026, "1001")
    plex.add_show("Lupin", 2021, "96677", "383365")
    await sites.enable_libraries()
    from app.posters import library
    await library.sync()
    history.add_server("Cabin", "jellyfin")
    history.watched("movie", "The Grinch", 2018, "ab", 4, 6.2, tmdb=360920, imdb="tt2709692")
    history.watched("movie", "The Grinch", 2018, "bc", 2, 3.0, server="Cabin", tmdb=360920, imdb="tt2709692")
    history.watched("movie", "Guarding Stars", 2026, "a", 9, 12.0, tmdb=1001)
    history.watched("movie", "Steps", 2026, "ad", 2, 3.0, tmdb=1002)
    history.watched("movie", "Heartland", 2026, "d", 1, 1.5, server="Cabin")  # Tracearr knows no IDs
    history.watched("show", "Black Doves", 2024, "a", 6, 9.5, tmdb=2003)
    history.watched("show", "Lupin", 2021, "ab", 10, 8.0, tvdb=383365)
    return sites


async def test_tracearr_most_popular_movies(watched):
    result, run, rows = await read("tracearr", {"chart": "popular"})
    assert run["label"] == "Tracearr most popular movies – 30 days" and result["outcome"] == "ok"
    # By viewers over all servers, each person once; the title decides where Tracearr has no ID.
    assert [(row["raw_title"], row["method"], row["tmdb_id"]) for row in rows] == [
        ("The Grinch", "id", 360920), ("Steps", "id", 1002), ("Guarding Stars", "id", 1001), ("Heartland", "exact", 1003)]
    assert db.loads(rows[0]["extra"]) == {"viewers": 3, "plays": 6, "hours": 9.2}
    assert db.loads(rows[0]["raw_ids"]) == {"tmdb": 360920, "imdb": "tt2709692"}
    assert watched.tracearr.queries == [{"path": "top-media", "media_type": "movie", "days": "30", "sort": "viewers", "pageSize": "1000"}]
    _, run, rows = await read("tracearr", {"chart": "popular", "server": "Cabin", "days": 1})
    assert run["label"] == "Tracearr most popular movies on Cabin – 1 day" and titles(rows) == ["The Grinch", "Heartland"]
    assert watched.tracearr.queries[-1]["server_id"] == watched.tracearr.servers[1]["server_id"]


async def test_tracearr_most_watched(watched):
    _, _, rows = await read("tracearr", {"chart": "watched", "limit": 2})
    assert titles(rows) == ["Guarding Stars", "The Grinch"] and watched.tracearr.queries[-1]["sort"] == "plays"
    _, run, rows = await read("tracearr", {"chart": "watched", "type": "shows", "by": "duration"})
    assert run["label"] == "Tracearr most watched shows – 30 days" and watched.tracearr.queries[-1]["sort"] == "watch_time"
    assert [(row["raw_title"], row["tmdb_id"]) for row in rows] == [("Black Doves", 2003), ("Lupin", 96677)]
    # One library: its titles only, and as many as asked for.
    _, run, rows = await read("tracearr", {"chart": "watched", "library": "1", "limit": 2})
    assert run["label"] == "Tracearr most watched movies – 30 days, Filme" and titles(rows) == ["Guarding Stars", "The Grinch"]
    _, _, rows = await read("tracearr", {"chart": "watched", "type": "shows", "library": "2"})
    assert titles(rows) == ["Lupin"]
    for params, message in (({"library": "2"}, "Library: Serien has no movies"), ({"days": 366}, "Days: 1–365"),
                            ({"server": ""}, "Server: select one")):
        with pytest.raises(SourceError, match=message):
            runs.prepare("tracearr", params)


async def test_tracearr_ranks_titles_with_the_same_number(sites, monkeypatch):
    """Tracearr orders them by its own IDs, which says nothing; read page by page the rank is the same."""
    history = sites.tracearr
    for title, viewers, plays, hours, day in (("Again", "a", 1, 2.0, "2026-12-01"), ("Twice", "a", 2, 3.0, "2026-12-02"),
                                              ("One evening", "a", 1, 2.0, "2026-12-22"), ("Together", "ab", 2, 4.0, "2026-12-03")):
        history.watched("movie", title, 2026, viewers, plays, hours, day=day)
    ranked = ["Together", "Twice", "One evening", "Again"]  # more plays or viewers first, then the last one watched
    for chart, sort in (("popular", "viewers"), ("watched", "plays")):
        assert [row["title"] for row in history._top("movie", sort, None)] != ranked
        found = await tracearr.Tracearr().fetch(runs.prepare("tracearr", {"chart": chart}))
        assert [entry.title for entry in found.entries] == ranked
    monkeypatch.setattr(tracearr, "PAGE", 3)
    found = await tracearr.Tracearr().fetch(runs.prepare("tracearr", {"limit": 3}))
    assert [entry.title for entry in found.entries] == ranked[:3]
    assert [query.get("cursor") is None for query in history.queries[-2:]] == [True, False]


async def test_tracearr_problems(watched):
    fake = watched.tracearr

    async def message(params: dict | None = None) -> str:
        return (await read("tracearr", params or {}))[0]["message"]

    fake.top_media = False
    assert await message() == "Tracearr 3.1.4 or newer is required"
    fake.top_media = True
    fake.failure = (503, {"error": "Service Unavailable", "message": "Tracearr is starting up.", "maintenance": True})
    assert await message() == "Tracearr is starting up."
    fake.failure = (403, {"statusCode": 403, "error": "Forbidden", "message": "API key is not associated with an owner account"})
    assert await message() == "Tracearr: API key is not associated with an owner account"
    fake.failure = (429, {"statusCode": 429, "error": "Too Many Requests", "message": "Rate limit exceeded, retry in 1 minute"})
    assert await message() == "Tracearr: too many requests, try again in a minute"
    fake.failure = (200, {"data": None})
    assert await message() == "Tracearr sent no statistics"
    fake.failure = (200, ["something", "else"])
    assert await message() == "Tracearr sent no API answer, check the address"
    fake.failure = None
    assert await message({"server": "Garage"}) == "Tracearr has no server named Garage"
    fake.add_server("Attic", "emby")
    assert await message({"server": "Attic"}) == "Tracearr has 2 servers named Attic, give each its own name"
    for key in ("trr_pub_wrong", "trr_pub_0123…"):  # the second one copied from a shortened view
        settings.set("tracearr_key", key)
        assert await message() == "Tracearr rejects the API key"
    settings.set("tracearr_url", "https://plex.test")
    settings.set("tracearr_key", fake.key)
    assert (await message()).startswith("Tracearr returned 4")
    settings.set("tracearr_url", "")
    with pytest.raises(SourceError, match="Set up Tracearr under Settings › Services"):
        runs.prepare("tracearr", {})


# -- in the app ------------------------------------------------------------------------------------

async def test_checked_settings_stay_as_they_are(server):
    """A run repeated from its own settings, or a flow saved again, asks for the same list."""
    for source, params in (
        ("imdb", {"chart": "list", "list": "https://www.imdb.com/user/p.abc123/watchlist/"}),
        ("imdb", {"chart": "search", "search": "https://www.imdb.com/search/title/?title=der bär&user_rating=7,&ref_=x"}),
        ("imdb", {"chart": "keywords", "keywords": ["Time Loop"], "votes": 100}), ("imdb", {}),
        ("letterboxd", {"chart": "list", "list": "https://letterboxd.com/Moviefan/list/snow-days/by/rating/page/2/"}),
        ("letterboxd", {"chart": "list", "list": "https://boxd.it/Xy1"}), ("letterboxd", {"chart": "diary", "user": "@Moviefan"}),
        ("letterboxd", {}), ("tautulli", {"chart": "watched", "type": "shows", "by": "duration", "library": "2"}), ("tautulli", {}),
        ("tracearr", {"chart": "popular", "by": "duration", "server": "Attic", "library": "1"}), ("tracearr", {}),
    ):
        clean = runs.prepare(source, params)
        assert runs.prepare(source, clean) == clean and runs.adapter(source).ref(clean).startswith(f"{source}:")
        assert runs.adapter(source).describe(clean) and runs.adapter(source).name(clean)


def test_settings_and_connection_test(sites):
    config.SCHEDULER = False
    from app.main import create_app

    with TestClient(create_app(), headers={"X-Programarr": "1"}) as client:
        sources = {row["key"]: row for row in client.get("/api/lists/sources").json()["sources"]}
        assert sources["tautulli"]["missing"] is None and sources["imdb"]["missing"] is None
        assert {field["key"]: field["dynamic"] for field in sources["tautulli"]["fields"]}["library"] == "tautulli.libraries"
        values = client.get("/api/settings").json()["values"]
        assert values["tautulli_url"] == "http://tautulli.test:8181" and values["tautulli_key"] is True
        assert values["letterboxd_delay"] == 0 and not {"imdb_api", "imdb_hashes", "letterboxd_base"} & set(values)
        assert client.post("/api/test/tautulli", json={}).json() == {"ok": True, "message": "Connected to Tautulli 2.19.2"}
        wrong = client.post("/api/test/tautulli", json={"value": "nope", "extra": "http://tautulli.test:8181/"}).json()
        assert wrong == {"ok": False, "message": "Tautulli rejects the API key"}
        assert {field["key"]: field["dynamic"] for field in sources["tracearr"]["fields"]}["server"] == "tracearr.servers"
        assert client.get("/api/lists/tracearr/servers").json() == {"servers": ["Attic"]}
        assert values["tracearr_url"] == "http://tracearr.test:3000" and values["tracearr_key"] is True
        assert client.post("/api/test/tracearr", json={}).json() == {"ok": True, "message": "Connected to Tracearr 3.4.0"}
        wrong = client.post("/api/test/tracearr", json={"value": "trr_pub_no", "extra": "http://tracearr.test:3000/"}).json()
        assert wrong == {"ok": False, "message": "Tracearr rejects the API key"}
        sites.tracearr.top_media = False  # the connection works, but the lists would not
        old = client.post("/api/test/tracearr", json={}).json()
        assert old == {"ok": False, "message": "Tracearr 3.1.4 or newer is required"}
        assert client.post("/api/settings", json={"letterboxd_delay": 61}).status_code == 400
        saved = client.post("/api/settings", json={
            "tautulli_url": " http://tautulli:8181/ ", "tautulli_key": False, "tracearr_url": "http://tracearr:3000/",
            "tracearr_key": False, "imdb_api": "https://evil.test"}).json()["saved"]
        assert saved == ["tautulli_key", "tautulli_url", "tracearr_key", "tracearr_url"]
        assert settings.get("tautulli_url") == "http://tautulli:8181" and settings.get("tracearr_url") == "http://tracearr:3000"
        missing = {row["key"]: row["missing"] for row in client.get("/api/lists/sources").json()["sources"]}
        assert missing["tautulli"] == "Set up Tautulli under Settings › Services"
        assert missing["tracearr"] == "Set up Tracearr under Settings › Services"
        assert client.get("/api/lists/tracearr/servers").status_code == 502
