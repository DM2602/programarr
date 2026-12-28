"""Award collections: the awards source (Kometa's IMDb award data) and the flow templates built on it."""
import httpx
import pytest

from app import db, http, settings
from app.flows import engine, graph, store, templates
from app.lists import awards
from app.lists.base import SourceError
from app.posters import library
from tests.test_web import client  # noqa: F401 - fixture

OSCARS = "ev0000003"
SOURCE = awards.Awards()

# Six ceremonies: in each a best picture, a director and an animated film; picture winners tt0000001..6.
YEARS = ["2026", "2025", "2024", "2023", "2022", "2021"]


def picture(index: int) -> str:
    return f"tt000000{index}"


@pytest.fixture
async def ceremonies(world):
    for index, year in enumerate(YEARS, start=1):
        world.awards.ceremony(OSCARS, year, "oscar", {
            "best motion picture of the year": ([picture(index), f"tt100000{index}"], [picture(index)]),
            "best achievement in directing": ([f"tt200000{index}", picture(index)], [f"tt200000{index}"]),
            "best animated feature film": ([f"tt300000{index}"], [f"tt300000{index}"]),
        })
        world.awards.ceremony(OSCARS, year, "honorary award", {"honorary award": ([], [f"tt400000{index}"])})
    world.awards.ceremony("ev0000223", "2025", "primetime emmy", {
        "outstanding drama series": (["tt5000001", "tt5000002"], ["tt5000001"]),
        "outstanding lead actor in a drama series": (["tt5000003"], ["tt5000003"])})
    awards._parsed.clear()
    return world


def params(**values) -> dict:
    return SOURCE.clean({"event": "oscars", **values})


async def ids(**values) -> list[str]:
    fetched = await SOURCE.fetch(params(**values))
    return [entry.ids["imdb"] for entry in fetched.entries]


async def test_ceremonies_categories_and_names(ceremonies):
    # The latest ceremony with results (the coming one is still empty), every category.
    assert await ids() == [picture(1), "tt2000001", "tt3000001", "tt4000001"]
    assert SOURCE.name(params()) == "Oscars Winners 2026"
    assert await ids(editions="before", back=2) == [picture(3), "tt2000003", "tt3000003", "tt4000003"]
    assert SOURCE.name(params(editions="before", back=2)) == "Oscars Winners 2024"
    assert await ids(editions="year", year=2022, result="nominees") == [
        picture(5), "tt1000005", "tt2000005", "tt3000005"]  # each title once
    assert SOURCE.name(params(editions="year", year=2022, result="nominees")) == "Oscars 2022 Nominees"
    # All ceremonies, Kometa's best picture and best director categories.
    assert await ids(editions="all", categories="picture") == [picture(index) for index in range(1, 7)]
    assert SOURCE.name(params(editions="all", categories="picture")) == "Oscars Best Picture Winners"
    assert SOURCE.name(params(editions="all", categories="director")) == "Oscars Best Director Winners"
    assert await ids(categories="words", words=["Animated"]) == ["tt3000001"]
    entry = (await SOURCE.fetch(params(categories="picture"))).entries[0]
    assert (entry.title, entry.url, entry.extra["award"]) == (
        picture(1), "https://www.imdb.com/title/tt0000001/", "Oscars 2026: best motion picture of the year")
    emmys = SOURCE.clean({"event": "emmys", "categories": "series"})
    assert [entry.ids["imdb"] for entry in (await SOURCE.fetch(emmys)).entries] == ["tt5000001"]
    assert SOURCE.name(SOURCE.clean({"event": "emmys"})) == "Emmys 2025"
    assert SOURCE.name(SOURCE.clean({"event": "golden"})) == "Golden Globes, latest ceremony: winners"  # not read yet
    # Read once a day.
    requests = len(ceremonies.awards.requests)
    await ids()
    assert len(ceremonies.awards.requests) == requests


async def test_latest_with_nominees_but_no_winners(ceremonies):
    ceremonies.awards.ceremony(OSCARS, "2027", "oscar", {"best picture": ([picture(7)], [])})
    assert await ids(categories="picture") == [picture(1)]
    assert SOURCE.name(params()) == "Oscars Winners 2026"
    assert await ids(result="nominees") == [picture(7)]
    assert SOURCE.values(params(result="nominees")) == {"year": "2027"}


async def test_other_kometa_events_and_filters(ceremonies):
    assert len({row[1] for row in awards.EVENTS.values()}) == 32
    for key, (name, event_id, _) in awards.EVENTS.items():
        ceremonies.awards.ceremony(event_id, "2028", "test", {"test": ([picture(1)], [picture(1)])})
        assert await ids(event=key) == [picture(1)], name
    ceremonies.awards.ceremony("ev0000147", "2029", "palme d'or", {"feature": ([picture(2)], [picture(2)])})
    ceremonies.awards.ceremony("ev0000147", "2029", "jury prize", {"feature": ([picture(3)], [picture(3)])})
    ceremonies.awards.ceremony("ev0000123", "2029", "bafta", {"best film": ([picture(4)], [picture(4)])})
    awards._parsed.clear()
    db.get().execute("DELETE FROM cache WHERE key LIKE 'awards:%'")
    assert await ids(event="cannes", categories="highlight") == [picture(2)]
    assert await ids(event="bafta", categories="picture") == [picture(4)]


async def test_wrong_choices(ceremonies):
    with pytest.raises(SourceError, match="Best series: only for Emmys"):
        params(categories="series")
    with pytest.raises(SourceError, match="only 6 ceremonies"):
        await ids(editions="before", back=6)
    with pytest.raises(SourceError, match="no ceremony in 1990"):
        await ids(editions="year", year=1990)
    with pytest.raises(SourceError, match="IMDb awards returned 404"):
        await SOURCE.fetch(SOURCE.clean({"event": "golden"}))
    settings.set("awards_url", "https://nowhere.test")
    awards._parsed.clear()
    db.get().execute("DELETE FROM cache")
    with pytest.raises(SourceError, match="IMDb awards"):
        await ids()


async def test_template_flow(ceremonies):
    world = ceremonies
    # Two of the best picture winners are in Plex, one more is known to TMDB.
    for index, (tmdb_id, title) in enumerate([(872585, "Oppenheimer"), (545611, "Everything Everywhere All at Once"),
                                              (776503, "CODA")], start=1):
        world.tmdb.add_title("movie", tmdb_id, title, f"{2024 - index}-07-19", imdb=picture(index))
        if index < 3:
            world.plex.add_movie(title, 2024 - index, str(tmdb_id))
    await world.enable_libraries()
    await library.sync()
    assert {template["key"] for template in templates.infos()} == {
        "oscars", "golden", "emmys", "bafta", "berlinale", "cannes", "cesar", "choice", "nfr",
        "pca", "razzie", "sag", "spirit", "sundance", "tiff", "venice"}
    for template in templates.infos():
        assert graph.check(templates.build(template["key"])[1]).ok
    name, flow_graph, schedule = templates.build("oscars")
    assert (name, schedule, len(flow_graph["nodes"])) == ("Oscars", "every:1d", 14)
    assert not graph.check(flow_graph).problems
    flow_id = store.create(name, flow_graph, schedule)
    result = await engine.run(flow_id)
    assert result["outcome"] == "ok" and result["message"] == "Dry run: collections: 4 to add", result
    titles = [row["title"] for row in db.get().query("SELECT title FROM collections ORDER BY id")]
    assert titles == ["Oscars Best Picture Winners", "Oscars Best Director Winners", "Oscars Winners 2026",
                      "Oscars Winners 2025", "Oscars Winners 2024", "Oscars Winners 2023", "Oscars Winners 2022"]
    # A new ceremony moves the names along.
    world.awards.ceremony(OSCARS, "2027", "oscar", {"best motion picture of the year": ([picture(1)], [picture(1)])})
    awards._parsed.clear()
    db.get().execute("DELETE FROM cache WHERE key LIKE 'awards:%'")
    await engine.run(flow_id)
    titles = [row["title"] for row in db.get().query("SELECT title FROM collections ORDER BY id")]
    assert titles[2:] == ["Oscars Winners 2027", "Oscars Winners 2026", "Oscars Winners 2025", "Oscars Winners 2024",
                          "Oscars Winners 2023"]


def test_template_api(ceremonies, client):  # noqa: F811
    assert client.get("/api/flows/templates").json()["templates"][2] == {
        "key": "emmys", "name": "Emmys", "description": "Best series winners, winners of the last five ceremonies",
        "library": "show"}
    assert client.post("/api/flows/templates/emmys").status_code == 400  # no library selected yet
    db.get().execute("INSERT OR REPLACE INTO libraries (key, title, type, enabled) VALUES ('2', 'Serien', 'show', 1)")
    flow = client.post("/api/flows/templates/emmys").json()
    assert flow["name"] == "Emmys" and flow["dry_run"] is True
    assert [node["type"] for node in flow["graph"]["nodes"]].count("awards") == 6
    assert client.post("/api/flows/templates/nope").status_code == 400


async def test_year_of_the_ceremony_in_collection_names(ceremonies):
    world = ceremonies
    world.tmdb.add_title("movie", 872585, "Oppenheimer", "2023-07-19", imdb=picture(2))
    world.plex.add_movie("Oppenheimer", 2023, "872585")
    await world.enable_libraries()
    await library.sync()
    flow_graph = {
        "nodes": [{"id": "src", "type": "awards", "config": {"event": "oscars", "editions": "before", "back": 1}},
                  {"id": "col", "type": "collection", "config": {"library": "1", "name": "Academy Awards {year}"}}],
        "edges": [{"source": "src", "port": "out", "target": "col"}]}
    flow_id = store.create("Awards", flow_graph)
    result = await engine.run(flow_id)
    assert result["message"] == "Dry run: collections: 1 to add", result
    assert db.get().one("SELECT title FROM collections")["title"] == "Academy Awards 2025"  # not this year
    assert SOURCE.values(params(editions="all")) == {}


@pytest.mark.parametrize("body", [
    "2026: [unclosed",                            # no YAML
    "2026: 2026-13-45",                           # a date that does not exist
    "- a list",
    "2026: text",                                 # a ceremony that is no mapping
    "2026: {oscar: text}",
    "2026: {oscar: {picture: text}}",
    "2026: {oscar: {picture: {winner: 5}}}",
])
async def test_broken_award_data_ends_in_a_message(world, monkeypatch, body):
    monkeypatch.setattr(http, "_transport", httpx.MockTransport(lambda request: httpx.Response(200, text=body)))
    awards._parsed.clear()
    with pytest.raises(SourceError, match="IMDb awards: unexpected data"):
        await SOURCE.fetch(params())


async def test_award_data_is_read_only_up_to_a_limit(world, monkeypatch):
    monkeypatch.setattr(awards, "MAX_BYTES", 1024, raising=False)
    body = "#" * 4096
    monkeypatch.setattr(http, "_transport", httpx.MockTransport(lambda request: httpx.Response(200, text=body)))
    awards._parsed.clear()
    with pytest.raises(SourceError, match="IMDb awards: File larger than"):
        await SOURCE.fetch(params())
