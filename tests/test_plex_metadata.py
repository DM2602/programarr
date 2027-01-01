"""Plex metadata filter: actors, directors, studio and labels of one movie library, from the simulated Plex. All names
are made up."""
import unicodedata
from itertools import pairwise

import pytest

from app import db, plex_values
from app.flows import engine, graph, store
from app.flows.nodes import TYPES, ConfigError, PlexItem, Title
from app.plex import MovieState, Plex, PlexError
from app.plex_values import NOT_FOUND, NOT_READ, Holders, Value
from app.posters import library
from tests.test_flows import trace
from tests.test_plex_movies import add, movies  # noqa: F401 - fixture
from tests.test_web import client  # noqa: F401 - fixture

FILTER = TYPES.types["plex_metadata"]


def tag(world, kind: str, name: str, note: str | None = None) -> dict:
    """A value as the editor saves it."""
    return {"id": world.plex.tag(kind, name), "name": name, "note": note}


def rule(kind: str, *values: dict, mode: str = "any", **more) -> dict:
    return {"kind": kind, "mode": mode, f"{kind}s": list(values), **more}


def flow(*filters: list[dict], each: bool = False, library: str = "1", output: dict | None = None) -> dict:
    """A Plex library through one filter per list of rules, each on the first output of the one before."""
    nodes = [{"id": "lib", "type": "plex_library", "config": {"library": library}}]
    nodes += [{"id": f"f{n}", "type": "plex_metadata", "config": {"each": each, "rules": [
        {"id": f"r{index}", **entry} for index, entry in enumerate(rules, 1)]}} for n, rules in enumerate(filters, 1)]
    nodes.append(output or {"id": "out", "type": "collection", "config": {"library": library, "name": "Picked"}})
    return {"nodes": nodes, "edges": [
        {"source": before["id"], "port": "out" if before["id"] == "lib" else "r1", "target": after["id"]}
        for before, after in pairwise(nodes)]}


async def run(graph_: dict, name: str = "Picked") -> dict:
    return await engine.run(store.create(name, graph_))


# -- the values --------------------------------------------------------------------------------------

async def test_values_in_one_form_for_every_reader(world):
    plex = world.plex
    keys = [plex.add_movie(title, 2020, str(n)) for n, title in enumerate(("One", "Two", "Three", "Four"), 1)]
    first, second = plex.add_tag("actor", "Bo Lind"), plex.add_tag("actor", "Bo Lind")
    plex.set_tags(keys[0], actor=[first, unicodedata.normalize("NFD", "Élodie  Årud"), "Zoë Ö"], label=["Kids", "Été"])
    plex.set_tags(keys[1], actor=[second, "Eli Moss", "Ada Berg", "Only Far Down"], label=["Christmas"])
    for key, studio in zip(keys, ("Nordlicht", " nordlicht ", "Ähre Film", None), strict=True):
        plex.set_movie(key, studio=studio)
    server = Plex.from_settings()

    async def listed(kind: str) -> list[Value]:
        return await plex_values.available(server, "1", kind)

    # By name whatever the accents, in one spelling. Two people of the same name are two values.
    actors = await listed("actor")
    assert [value.name for value in actors] == ["Ada Berg", "Bo Lind", "Bo Lind", "Eli Moss", "Élodie Årud", "Zoë Ö"]
    assert {value.id for value in actors if value.name == "Bo Lind"} == {first, second}
    assert await listed("label") == [Value(plex.tag("label", name), name) for name in ("Christmas", "Été", "Kids")]
    # Plex has no id for a studio: its name counts, however it is written.
    assert await listed("studio") == [Value("ähre film", "Ähre Film"), Value("nordlicht", "nordlicht")]
    assert await listed("director") == []  # none in this library, which is an answer

    # What others can group by: the movies behind each value, whoever is far down the cast included.
    states = {key: state async for page in server.movie_states("1") for key, state in page.items()}
    assert [sorted(states[key].studios) for key in keys] == [["Nordlicht"], ["nordlicht"], ["Ähre Film"], []]
    reader = plex_values.Reader("1", states)
    plex.set_tags(keys[2], actor=["Ada Berg", "Eli Moss", "Zoë Ö", second])
    assert await reader.holders("actor", Value(second, "Bo Lind")) == Holders(frozenset(keys[1:3]))
    assert await reader.holders("studio", Value("nordlicht", "Nordlicht")) == Holders(frozenset(keys[:2]))
    assert await reader.holders("label", Value(plex.tag("label", "Été"), "Été")) == Holders(frozenset(keys[:1]))


async def test_an_answer_without_values_is_no_empty_list(world, monkeypatch):
    async def answer(self, path, params=None, timeout=60.0):
        return body

    monkeypatch.setattr(Plex, "_get", answer)
    for body in ({"size": 0}, {"size": "0"}, {"size": 0, "Directory": []}):
        assert await Plex("https://plex.test", "t").filter_values("1", "label") == []
    for body in ({}, {"size": 3}, {"size": 1, "Directory": {"key": "1"}}, {"Directory": ["Kids"]}):
        with pytest.raises(PlexError, match="Unexpected response from Plex for /library/sections/1/label"):
            await Plex("https://plex.test", "t").filter_values("1", "label")


async def test_searching_values_in_the_editor(world, client):  # noqa: F811
    plex = world.plex
    keys = [plex.add_movie(title, 2020, str(n)) for n, title in enumerate(("Anna", "Bert", "Cora", "Dora"), 1)]
    first, second, third = (plex.add_tag("actor", "Ana Ruíz") for _ in range(3))
    for key, cast in zip(keys, ([first, "Søren Bøg"], [first, "Ruben Ana"], [first, second], [third, second]), strict=True):
        plex.set_tags(key, actor=cast)
    plex.set_movie(keys[0], studio="Nordlicht")
    await world.enable_libraries()

    def search(kind: str = "actor", q: str = "", key: str = "1") -> dict:
        response = client.get("/api/plex/values", params={"library": key, "kind": kind, "q": q})
        assert response.status_code == 200, response.text
        return response.json()

    def names(q: str, **where) -> list[str]:
        return [value["name"] for value in search(q=q, **where)["values"]]

    # Without accents and in any order of the words; those that start like this come first.
    assert names("ana") == ["Ana Ruíz"] * 3 + ["Ruben Ana"] and names("ru") == ["Ruben Ana"] + ["Ana Ruíz"] * 3
    assert names("RUIZ") == names("ruíz an") == ["Ana Ruíz"] * 3 and names("soren") == ["Søren Bøg"] and names("x") == []
    assert names("nord", kind="studio") == ["Nordlicht"] and search("label") == {"values": [], "total": 0}
    # People of the same name are told apart by their movies, the others need no note.
    notes = {value["id"]: value["note"] for value in search()["values"]}
    assert notes == {first: "Anna, Bert, 1 more", second: "Cora, Dora", third: "Dora", plex.tag("actor", "Søren Bøg"): None,
                     plex.tag("actor", "Ruben Ana"): None}
    # What Plex lists is kept for a moment while someone types.
    lists = [entry for entry in world.router.log if entry == "GET plex.test/library/sections/1/actor"]
    assert len(lists) == 1
    plex.set_tags(keys[0], actor=[first, "Ulla Sand"])
    assert names("ulla") == []
    db.get().execute("UPDATE cache SET expires_at=1")
    assert names("ulla") == ["Ulla Sand"]

    # Only a movie library that is in use, and what Plex answered if it did not work.
    for where in ({"library": "2", "kind": "actor"}, {"library": "9", "kind": "actor"}, {"library": "1/../2", "kind": "label"}):
        assert client.get("/api/plex/values", params=where).status_code == 404
    assert client.get("/api/plex/values", params={"library": "1", "kind": "writer"}).status_code == 422
    db.get().execute("DELETE FROM cache")
    plex.broken["GET /library/sections/1/actor"] = 500
    failed = client.get("/api/plex/values", params={"library": "1", "kind": "actor"})
    assert failed.status_code == 502 and failed.json()["detail"] == "Plex returned 500 for /library/sections/1/actor"


async def test_a_long_list_of_values(world, client):  # noqa: F811
    keys = [world.plex.add_movie(f"Movie {n}", 2020, str(n)) for n in range(50)]
    for n, key in enumerate(keys):
        world.plex.set_tags(key, director=[f"Person {n:02d}"], label=[world.plex.add_tag("label", "Same")])
    await world.enable_libraries()
    found = client.get("/api/plex/values", params={"library": "1", "kind": "director", "q": "person"}).json()
    assert found["total"] == 50 and [value["name"] for value in found["values"]] == [f"Person {n:02d}" for n in range(30)]
    # Even if they were all in the same movie, the id tells them apart.
    world.plex.set_tags(keys[0], label=[value for value, (kind, _) in world.plex.tags.items() if kind == "label"][:2])
    for key in keys[1:]:
        world.plex.set_tags(key, label=[])
    alike = client.get("/api/plex/values", params={"library": "1", "kind": "label"}).json()["values"]
    assert [value["note"] for value in alike] == [f"Movie 0, ID {value['id']}" for value in alike] and len(alike) == 2


# -- rules -------------------------------------------------------------------------------------------

def test_any_all_and_none_of(world):
    def verdict(mode: str, *holders: Holders, kind: str = "actor", known: bool = True, each: bool = False) -> tuple:
        values = [({"id": str(n), "name": name, "note": None}, held)
                  for n, (name, held) in enumerate(zip("ABCDE", holders))]
        movie = MovieState(None, None, 0, None, credits=frozenset({"actor", "director"} if known else ()))
        title = Title(1, {"kind": "movie"}, copies=(PlexItem("1", "11"), PlexItem("1", "12")), movie=movie)
        return FILTER.route({"each": each, "rules": [{"id": "match", "kind": kind, "mode": mode, "found": values}]}, title)

    has, lacks = Holders(frozenset({"12", "30"})), Holders(frozenset({"30"}))  # one of the two copies is enough
    unread, gone = Holders(problem=NOT_READ, error="Plex returned 500"), Holders(problem=NOT_FOUND)
    yes, no = ["match"], ["no_match"]
    assert verdict("any", has, lacks) == (yes, "Actor A") and verdict("any", lacks, has, has) == (yes, "Actor B, C")
    assert verdict("any", lacks, lacks) == (no, "Not actor A or B")
    assert verdict("all", has, has) == (yes, "Actor A, B") and verdict("all", has, lacks) == (no, "Actor A, not B")
    assert verdict("none", lacks) == (yes, "Not actor A") and verdict("none", has, lacks) == (no, "Actor A")
    assert verdict("none", *[lacks] * 5) == (yes, "Not actor A, B or 3 more")
    # What Plex did not answer decides nothing: such a title gets no output, unless the rest is enough.
    for problem in (unread, gone):
        for mode in ("any", "none"):
            assert verdict(mode, lacks, problem) == ([], f"B {problem.problem}")
            assert verdict(mode, lacks, problem, each=True) == ([], f"B {problem.problem}")
        assert verdict("all", has, problem) == ([], f"B {problem.problem}")
        assert verdict("any", has, problem) == (yes, "Actor A") and verdict("none", has, problem) == (no, "Actor A")
        assert verdict("all", lacks, problem) == (no, "Not actor A")
    # Without any cast in Plex nobody knows who is not in it. No label at all is an answer.
    for mode in ("any", "all", "none"):
        assert verdict(mode, lacks, known=False) == (no, "Cast unknown")
        assert verdict(mode, lacks, kind="director", known=False) == (no, "Director unknown")
    assert verdict("none", lacks, kind="label", known=False) == (yes, "Not label A")
    assert verdict("any", has, known=False) == (yes, "Actor A")


def test_order_of_outputs_with_an_open_one(world):
    """As in every filter: the first output that fits or each one. An open one before them holds a title back."""
    has, lacks, unread = Holders(frozenset({"1"})), Holders(), Holders(problem=NOT_READ)
    title = Title(1, {"kind": "movie"}, copies=(PlexItem("1", "1"),),
                  movie=MovieState(None, None, 0, None, credits=frozenset({"actor"})))

    def ports(*held: Holders, each: bool) -> list[str]:
        rules = [{"id": f"r{n}", "kind": "actor", "mode": "any", "found": [({"id": str(n), "name": str(n)}, holders)]}
                 for n, holders in enumerate(held, 1)]
        return FILTER.route({"rules": rules, "each": each}, title)[0]

    for held, first, each in (((lacks, has, has), ["r2"], ["r2", "r3"]), ((lacks, lacks), ["no_match"], ["no_match"]),
                              ((has, unread), ["r1"], ["r1"]), ((unread, has), [], ["r2"]), ((lacks, unread), [], [])):
        assert (ports(*held, each=False), ports(*held, each=True)) == (first, each)


def test_settings_of_a_rule(world):
    ana, bo, cy, di = ({"id": str(n), "name": name, "note": None} for n, name in enumerate(("Ana Ruíz", "Bo", "Cy", "Di"), 1))
    other = {"id": "9", "name": "Ana Ruíz", "note": "Cora, Dora"}
    clean = FILTER.clean({"rules": [rule("actor", ana, dict(ana), {"id": 9, "name": " Ana  Ruíz ", "note": "Cora, Dora"},
                                         {"id": "", "name": "No id"}, {"id": "5"}, "Bo", label="Mine",
                                         labels=[{"id": 7, "name": "Kids"}])]})
    # The lists of the other fields stay, so switching back and forth in the form loses nothing.
    assert clean == {"each": False, "rules": [{
        "id": "match", "label": "Mine", "kind": "actor", "mode": "any", "actors": [ana, other], "directors": [],
        "studios": [], "labels": [{"id": "7", "name": "Kids", "note": None}]}]}

    def words(*args, **kwargs) -> str:
        return FILTER.summary(FILTER.clean(rule(*args, **kwargs)))

    assert words("director", ana) == "Director Ana Ruíz" and words("actor", ana, other) == \
        "Actor Ana Ruíz or Ana Ruíz (Cora, Dora)"
    assert words("actor", bo, cy, di, mode="all") == "Actor Bo, Cy and Di"
    assert words("label", ana, bo, cy, di, mode="none") == "Not label Ana Ruíz, Bo or 2 more"
    several = FILTER.clean({"rules": [{"id": "match", **rule("actor", bo)}, {"id": "r2", **rule("studio", cy, mode="none")}]})
    assert [port.label for port in FILTER.ports_for(several)] == ["Actor Bo", "Not studio Cy", "No match"]
    assert several["rules"][1]["studios"] == [{"id": "cy", "name": "Cy", "note": None}]
    twice = rule("studio", {"id": "a", "name": "Cy"}, {"id": "b", "name": "cy "}, mode="all")  # one studio
    assert [value["id"] for value in FILTER.clean(twice)["rules"][0]["studios"]] == ["cy"]
    for wrong, message in ((rule("actor"), "Actors: add at least one"), (rule("writer", ana), "Filter by: select one"),
                           (rule("actor", ana, mode="only"), "Match: select one"),
                           (rule("studio", bo, cy, mode="all"), "Studios: a movie has only one, choose Any of"),
                           (rule("label", *({"id": n, "name": f"L{n}"} for n in range(1, 27))), "Labels: at most 25")):
        with pytest.raises(ConfigError, match=message):
            FILTER.clean(wrong)


def test_needs_exactly_one_movie_library(world, client):  # noqa: F811
    db.get().executemany("INSERT INTO libraries (key, title, type, enabled) VALUES (?,?,?,1)", [
        ("1", "Filme", "movie"), ("2", "Serien", "show"), ("3", "Filme 4K", "movie")])
    rules = [rule("studio", {"id": "a", "name": "A"})]

    def problems(graph_: dict) -> list[tuple[str | None, str]]:
        return [(problem.node, problem.message) for problem in graph.check(graph_).problems]

    needs = "Needs exactly one Plex movie library as source, connected: "
    assert problems(flow(rules, rules)) == []
    assert problems(flow(rules, library="2"))[0] == ("f1", f"{needs}Serien (shows)")
    two = flow(rules)
    two["nodes"].append({"id": "lib2", "type": "plex_library", "config": {"library": "3"}})
    two["edges"].append({"source": "lib2", "port": "out", "target": "f1"})
    assert problems(two) == [("f1", f"{needs}Filme, Filme 4K")]
    # The form gets what it needs from the server, the limits of Plex' cast included.
    info = next(node for node in client.get("/api/flows/nodes").json()["types"] if node["type"] == "plex_metadata")
    assert info["rules"] and "one Plex movie library" in info["hint"]
    fields = {field["key"]: field for field in info["fields"]}
    assert [(key, fields[key]["type"], fields[key]["dynamic"], fields[key]["when"]) for key in list(fields)[2:]] == [
        (f"{kind}s", "lookup", f"plex.{kind}", {"kind": [kind]}) for kind in ("actor", "director", "studio", "label")]
    assert "leading cast" in fields["actors"]["hint"]


def test_a_saved_flow_opens_as_it_was(world, client):  # noqa: F811
    db.get().execute("INSERT INTO libraries (key, title, type, enabled) VALUES ('1', 'Filme', 'movie', 1)")
    ana = {"id": "17", "name": "Ana Ruíz", "note": "Cora, Dora"}
    config = {"each": True, "rules": [
        {"id": "match", "label": "", "kind": "actor", "mode": "all", "actors": [ana, {"id": "18", "name": "Ana Ruíz", "note": "Anna"}],
         "directors": [{"id": "3", "name": "Mia Falk", "note": None}], "studios": [], "labels": []},
        {"id": "r2", "label": "Rest", "kind": "label", "mode": "none", "actors": [], "directors": [], "studios": [],
         "labels": [{"id": "5", "name": "Été", "note": None}]}]}
    graph_ = flow([rule("actor", ana)])
    graph_["nodes"][1]["config"] = config
    graph_["edges"][1]["port"] = "r2"
    flow_id = client.post("/api/flows", json={"name": "People", "graph": graph_}).json()["id"]
    opened = client.get(f"/api/flows/{flow_id}").json()
    assert opened["graph"]["nodes"][1]["config"] == config and opened["problems"] == []
    assert opened["summaries"]["f1"] == "2 outputs, each that fits"
    assert opened["ports"]["f1"] == [
        {"key": "match", "label": "Actor Ana Ruíz (Cora, Dora) and Ana Ruíz (Anna)"}, {"key": "r2", "label": "Rest"},
        {"key": "no_match", "label": "No match"}]


# -- runs --------------------------------------------------------------------------------------------

async def test_a_director_or_an_actor_then_a_studio_without_a_label(movies):  # noqa: F811
    plex = movies.plex
    for number, (title, (studio, tags)) in enumerate({
        "Directed": ("Nordlicht", {"director": ["Mia Falk"], "actor": ["Bo"]}),
        "Fifth in the cast": ("Nordlicht", {"director": ["Eva Sand"], "actor": ["Bo", "Cy", "Di", "Eli", "Ana Ruíz"]}),
        "Both": ("Nordlicht", {"director": ["Eva Sand", "Mia Falk"], "actor": ["Ana Ruíz"], "label": ["Christmas"]}),
        "Other studio": ("Südfilm", {"director": ["Mia Falk"], "actor": ["Bo"]}),
        "For kids": ("nordlicht", {"director": ["Mia Falk"], "label": ["Christmas", "Kids"]}),
        "Neither": ("Nordlicht", {"director": ["Eva Sand"], "actor": ["Bo"]}),
        "Nothing known": (None, {}),
    }.items(), 1):
        plex.set_tags(add(movies, title, number, studio=studio), **tags)
    await library.sync()
    picked = flow([rule("director", tag(movies, "director", "Mia Falk")), rule("actor", tag(movies, "actor", "Ana Ruíz"))],
                  [rule("studio", {"id": "nordlicht", "name": "Nordlicht"})],
                  [rule("label", tag(movies, "label", "Kids"), mode="none"),
                   rule("director", tag(movies, "director", "Mia Falk"))])
    picked["edges"].append({"source": "f1", "port": "r2", "target": "f2"})
    flow_id = store.create("Picked", picked)
    assert store.get(flow_id)["dry_run"]
    movies.router.log.clear()
    result = await engine.run(flow_id)
    assert result["outcome"] == "ok" and result["message"] == "Dry run: collections: 3 to add", result
    assert trace(result["run"], "f1") == {
        "Directed": ("r1", "Director Mia Falk"), "Fifth in the cast": ("r2", "Not director Mia Falk, Actor Ana Ruíz"),
        "Both": ("r1", "Director Mia Falk"), "Other studio": ("r1", "Director Mia Falk"),
        "For kids": ("r1", "Director Mia Falk"), "Neither": ("no_match", "Not director Mia Falk, Not actor Ana Ruíz"),
        "Nothing known": ("no_match", "Director unknown, Cast unknown")}
    assert trace(result["run"], "f2") == {
        "Directed": ("r1", "Studio Nordlicht"), "Fifth in the cast": ("r1", "Studio Nordlicht"),
        "Both": ("r1", "Studio Nordlicht"), "Other studio": ("no_match", "Studio Südfilm"),
        "For kids": ("r1", "Studio nordlicht")}
    assert trace(result["run"], "f3") == {
        "Directed": ("r1", "Not label Kids"), "Fifth in the cast": ("r1", "Not label Kids"),
        "Both": ("r1", "Not label Kids"), "For kids": ("r2", "Label Kids, Director Mia Falk")}
    assert set(trace(result["run"], "out")) == {"Directed", "Fifth in the cast", "Both"}
    nodes = store.run_detail(result["run"])["nodes"]
    assert [node["summary"] for node in nodes[1:4]] == [
        "2 outputs, first that fits", "Studio Nordlicht", "2 outputs, first that fits"]

    # One listing for all filters, then two requests per person or label, however many movies there are. Her movies are
    # more than half of the library, so one more asks whether Plex applies the director filter at all. Only reads.
    asked = [entry.removeprefix("GET plex.test/library/") for entry in movies.router.log if "plex.test" in entry]
    assert len(asked) == 9 and asked.count("sections/1/all") == 5 and asked.count("sections/1/label") == 1
    assert [entry.split("=")[0] for entry in plex.by_tag] == ["director", "director", "actor", "label"]
    assert plex.by_tag[1] == f"director={plex_values.NOBODY}"
    assert all(entry.startswith("GET ") for entry in movies.router.log) and plex.collections == {}


async def test_none_of_needs_a_known_field(movies):  # noqa: F811
    full, bare = add(movies, "Full", 1, studio="Nordlicht"), add(movies, "Bare", 2)
    movies.plex.set_tags(full, actor=["Bo"], director=["Eva Sand"], label=["Kids"])
    away = add(movies, "Away", 3, studio="Südfilm")
    movies.plex.set_tags(away, actor=["Cy"], director=["Mia Falk"], label=["Christmas"])
    await library.sync()
    assert bare
    for kind, value, unknown in (("actor", tag(movies, "actor", "Cy"), "Cast unknown"),
                                 ("director", tag(movies, "director", "Mia Falk"), "Director unknown"),
                                 ("studio", {"id": "südfilm", "name": "Südfilm"}, "Studio unknown")):
        result = await run(flow([rule(kind, value, mode="none")]), kind)
        said = "Studio Nordlicht" if kind == "studio" else f"Not {kind} {value['name']}"
        assert result["outcome"] == "ok" and trace(result["run"], "f1") == {
            "Full": ("r1", said), "Bare": ("no_match", unknown), "Away": ("no_match", f"{kind.capitalize()} {value['name']}")}
    # Having no label is known, so none of them is right.
    result = await run(flow([rule("label", tag(movies, "label", "Christmas"), mode="none")]), "label")
    assert trace(result["run"], "f1") == {
        "Full": ("r1", "Not label Christmas"), "Bare": ("r1", "Not label Christmas"), "Away": ("no_match", "Label Christmas")}


async def test_two_people_of_the_same_name(movies):  # noqa: F811
    first, second = (movies.plex.add_tag("actor", "Ana Ruíz") for _ in range(2))
    for number, (title, cast) in enumerate({"Anna": [first], "Bert": [second], "Both": [first, second]}.items(), 1):
        movies.plex.set_tags(add(movies, title, number), actor=cast)
    await library.sync()
    one = {"id": first, "name": "Ana Ruíz", "note": "Anna, Both"}
    two = {"id": second, "name": "Ana Ruíz", "note": "Bert, Both"}
    result = await run(flow([rule("actor", one), rule("actor", two)], each=True))
    assert trace(result["run"], "f1") == {
        "Anna": ("r1", "Actor Ana Ruíz (Anna, Both), Not actor Ana Ruíz (Bert, Both)"),
        "Bert": ("r2", "Not actor Ana Ruíz (Anna, Both), Actor Ana Ruíz (Bert, Both)"),
        "Both": ("r1,r2", "Actor Ana Ruíz (Anna, Both), Actor Ana Ruíz (Bert, Both)")}
    assert set(movies.plex.by_tag) == {f"actor={first}", f"actor={second}", f"actor={plex_values.NOBODY}"}
    result = await run(flow([rule("actor", one, two, mode="all")]), "All")
    assert set(trace(result["run"], "out")) == {"Both"}


@pytest.mark.parametrize("kind", ["actor", "director", "label"])
async def test_a_filter_that_plex_does_not_apply_takes_nothing_out(movies, kind):  # noqa: F811
    keys = [add(movies, f"Movie {number}", number) for number in (1, 2)]
    for key, name in zip(keys, ("Ana", "Bo"), strict=True):
        movies.plex.set_tags(key, **{kind: [name]})
    await library.sync()
    flow_id = store.create("Without Ana", flow([rule(kind, tag(movies, kind, "Ana"), mode="none")]))
    store.update(flow_id, dry_run=False)

    def members() -> list[str]:
        return movies.plex.collection_titles(movies.plex.find_collection("Picked")["ratingKey"])

    await engine.run(flow_id)
    assert members() == ["Movie 2"]
    # Now Plex lists both for any of them, and the first one, which is looked at, does have the value.
    movies.plex.ignored = {kind}
    result = await engine.run(flow_id)
    assert result["outcome"] == "partial" and members() == ["Movie 2"]
    assert f"Plex ignores the {kind} filter" in " ".join(store.run_detail(result["run"])["notes"])


async def test_a_label_saved_in_another_unicode_form_is_the_same_label(movies):  # noqa: F811
    movies.plex.set_tags(add(movies, "Anna", 1), label=["\u00c9t\u00e9"])
    add(movies, "Bert", 2)
    await library.sync()
    saved = tag(movies, "label", "\u00c9t\u00e9")
    saved["name"] = unicodedata.normalize("NFD", saved["name"])
    result = await run(flow([rule("label", saved, mode="none")]))
    assert {title: port for title, (port, _) in trace(result["run"], "f1").items()} == {"Anna": "no_match", "Bert": "r1"}


@pytest.mark.parametrize("role", [{"tag": "Ana Ru\u00edz"}, "Ana Ru\u00edz"])  # a tag without an ID, and no tag
async def test_only_a_tag_with_the_id_is_the_person(movies, monkeypatch, role):  # noqa: F811
    movies.plex.set_tags(add(movies, "Anna", 1), actor=["Ana Ru\u00edz"])
    await library.sync()
    complete = Plex.metadata

    async def details(self, key):
        return {**await complete(self, key), "Role": [role]}

    monkeypatch.setattr(Plex, "metadata", details)
    result = await run(flow([rule("actor", tag(movies, "actor", "Ana Ru\u00edz"))]))
    assert result["outcome"] == "partial"
    assert trace(result["run"], "f1") == {"Anna": (None, "Ana Ru\u00edz not found in Plex")}


@pytest.mark.parametrize("first", [None, "4k"])
async def test_the_collection_gets_the_copy_with_the_value(movies, first):  # noqa: F811
    plain, labelled = (add(movies, "Twice", 1, folder=folder) for folder in ("Plain", "Labelled"))
    movies.plex.set_versions(plain, {"resolution": "4k"})
    movies.plex.set_tags(labelled, label=["Kids"])
    await library.sync()
    picked = flow([rule("label", tag(movies, "label", "Kids"))])
    if first:  # no copy meets both filters: the one nearer to the output counts
        picked["nodes"].insert(1, {"id": "files", "type": "plex_file", "config": {
            "rules": [{"id": "r1", "resolution": [first]}]}})
        picked["edges"][0]["target"] = "files"
        picked["edges"].append({"source": "files", "port": "r1", "target": "f1"})
    flow_id = store.create("Kids", picked)
    store.update(flow_id, dry_run=False)
    assert (await engine.run(flow_id))["outcome"] == "ok"
    assert movies.plex.find_collection("Picked")["items"] == [labelled]


@pytest.mark.parametrize("complete_first", [True, False])
async def test_copies_in_one_library_share_their_values(movies, complete_first):  # noqa: F811
    keys = [add(movies, "Twice", 1, folder=f"Twice {n}") for n in range(2)]
    key = keys[0 if complete_first else 1]
    movies.plex.set_tags(key, director=["Mia Falk"], label=["Kids"])
    movies.plex.set_movie(key, studio="Nordlicht")
    movies.plex.set_tags(add(movies, "Other", 2), director=["Eva Sand"])
    await library.sync()
    result = await run(flow([rule("director", tag(movies, "director", "Mia Falk"))],
                            [rule("studio", {"id": "nordlicht", "name": "Nordlicht"})],
                            [rule("label", tag(movies, "label", "Kids"))],
                            [rule("director", tag(movies, "director", "Eva Sand"), mode="none")]))
    assert result["outcome"] == "ok" and set(trace(result["run"], "out")) == {"Twice"}
    assert trace(result["run"], "f2")["Twice"] == ("r1", "Studio Nordlicht")


async def test_a_filter_plex_refuses_takes_nothing_out_of_a_collection(movies):  # noqa: F811
    keys = {title: add(movies, title, number) for number, title in enumerate(("Anna", "Bert", "Cora"), 1)}
    movies.plex.set_tags(keys["Anna"], director=["Mia Falk"], actor=["Ana Ruíz"])
    movies.plex.set_tags(keys["Bert"], director=["Eva Sand"], actor=["Ana Ruíz"])
    movies.plex.set_tags(keys["Cora"], director=["Eva Sand"], actor=["Bo"])
    await library.sync()
    both = flow([rule("director", tag(movies, "director", "Mia Falk")), rule("actor", tag(movies, "actor", "Ana Ruíz"))],
                each=True)
    both["nodes"] += [{"id": name.lower(), "type": "collection", "config": {"library": "1", "name": name}}
                      for name in ("Ana", "Rest")]
    both["edges"] += [{"source": "f1", "port": "r2", "target": "ana"}, {"source": "f1", "port": "no_match", "target": "rest"}]
    flow_id = store.create("Both", both)
    store.update(flow_id, dry_run=False)
    await engine.run(flow_id)

    def members(title: str) -> set[str]:
        return set(movies.plex.collection_titles(movies.plex.find_collection(title)["ratingKey"]))

    assert (members("Picked"), members("Ana"), members("Rest")) == ({"Anna"}, {"Anna", "Bert"}, {"Cora"})
    movies.plex.refused.add("actor")
    result = await engine.run(flow_id)
    # The director is certain. Whether the others have the actor is not: no output, and no No match either.
    assert result["outcome"] == "partial" and trace(result["run"], "f1") == {
        "Anna": ("r1", "Director Mia Falk, Ana Ruíz not read from Plex"),
        "Bert": (None, "Not director Mia Falk, Ana Ruíz not read from Plex"),
        "Cora": (None, "Not director Mia Falk, Ana Ruíz not read from Plex")}
    detail = store.run_detail(result["run"])
    node = next(node for node in detail["nodes"] if node["id"] == "f1")
    assert node["count_in"] == 3 and node["entries"] == {"failed": 2}
    unread = "Actor Ana Ruíz not read from Plex"
    assert detail["notes"] == [f"Filme: {unread} (Plex returned 500 for /library/sections/1/all)"] + [
        f"{name}: nothing taken out, Plex metadata: {unread}" for name in ("Picked", "Ana", "Rest")]
    assert (members("Picked"), members("Ana"), members("Rest")) == ({"Anna"}, {"Anna", "Bert"}, {"Cora"})
    # With the first output that fits, an open one before the others holds the title back as well.
    both["nodes"][1]["config"]["each"] = False
    both["nodes"][1]["config"]["rules"].reverse()
    store.update(flow_id, graph=both)
    result = await engine.run(flow_id)
    assert trace(result["run"], "f1") == dict.fromkeys(keys, (None, "Ana Ruíz not read from Plex"))
    assert store.run_detail(result["run"])["notes"][0].startswith(f"Filme: {unread} (")  # Plex still told the director

    movies.plex.refused.clear()
    # With the new rules Anna goes to the other collection, and hers would be empty: the user has to agree.
    held = await engine.run(flow_id)
    assert members("Picked") == {"Anna"}
    assert (await engine.run(flow_id, released=store.release(flow_id, held["run"])))["outcome"] == "ok"


async def test_plex_is_not_asked_again_once_it_stops_answering(movies, monkeypatch):  # noqa: F811
    movies.plex.set_tags(add(movies, "Anna", 1, studio="Nordlicht"), director=["Mia Falk"], actor=["Ana Ruíz", "Bo"])
    await library.sync()
    asked: list[dict] = []

    async def silent(self, section_key, plex_type, filters):
        asked.append(filters)
        raise PlexError("Plex is not responding (https://plex.test)")

    monkeypatch.setattr(Plex, "filtered", silent)
    people = [rule("actor", tag(movies, "actor", "Ana Ruíz"), tag(movies, "actor", "Bo")),
              rule("director", tag(movies, "director", "Mia Falk"))]
    # The studio is part of the listing Plex answered before.
    result = await run(flow([rule("studio", {"id": "nordlicht", "name": "Nordlicht"})], people, people))
    assert len(asked) == 1 and result["outcome"] == "partial"
    assert trace(result["run"], "f1") == {"Anna": ("r1", "Studio Nordlicht")}
    assert trace(result["run"], "f2") == {"Anna": (None, "Ana Ruíz not read from Plex, Bo not read from Plex")}
    names = "Actor Ana Ruíz, Actor Bo, Director Mia Falk"
    assert store.run_detail(result["run"])["notes"][0] == \
        f"Filme: {names} not read from Plex (Plex is not responding (https://plex.test))"


async def test_values_plex_no_longer_has(movies):  # noqa: F811
    keys = {title: add(movies, title, number) for number, title in enumerate(("Anna", "Bert"), 1)}
    movies.plex.set_tags(keys["Anna"], actor=["Ana Ruíz"], label=["Kids"])
    movies.plex.set_tags(keys["Bert"], actor=["Bo"], label=["Christmas"])
    await library.sync()
    ana, bo, kids = tag(movies, "actor", "Ana Ruíz"), tag(movies, "actor", "Bo"), tag(movies, "label", "Kids")

    async def verdicts(*rules: dict) -> tuple[str, dict]:
        result = await run(flow(list(rules)), f"Run {len(store.flows())}")
        return result["outcome"], trace(result["run"], "f1")

    found = {"Anna": ("no_match", "Actor Ana Ruíz"), "Bert": ("r1", "Not actor Ana Ruíz")}
    assert await verdicts(rule("actor", ana, mode="none")) == ("ok", found)
    # Corrected accents are the same person. After a library was built anew the id can belong to someone else.
    movies.plex.tags[ana["id"]] = ("actor", "Ana Ruiz")
    assert await verdicts(rule("actor", ana, mode="none")) == ("ok", found)
    movies.plex.tags[ana["id"]] = ("actor", "Someone Else")
    lost = ("partial", dict.fromkeys(keys, (None, "Ana Ruíz not found in Plex")))
    assert await verdicts(rule("actor", ana, mode="none")) == await verdicts(rule("actor", ana)) == lost
    movies.plex.set_tags(keys["Anna"], actor=["Bo"])  # and nobody has it
    assert await verdicts(rule("actor", ana, mode="none")) == lost
    assert (await verdicts(rule("actor", ana, bo)))[1] == dict.fromkeys(keys, ("r1", "Actor Bo"))
    # A Plex that does not know a filter lists every movie, also with someone else of the same name in the first one.
    movies.plex.ignored = {"actor", "label"}
    assert (await verdicts(rule("label", tag(movies, "label", "Christmas"))))[0] == "partial"
    movies.plex.set_tags(keys["Anna"], actor=[movies.plex.add_tag("actor", "Bo")])
    assert await verdicts(rule("actor", bo)) == ("partial", dict.fromkeys(keys, (None, "Bo not found in Plex")))
    movies.plex.ignored = set()

    # A label is its name: made again it has another id, and one that no movie has any more is on none of them.
    movies.plex.set_tags(keys["Anna"], label=[movies.plex.add_tag("label", "Kids")])
    assert await verdicts(rule("label", kids)) == (
        "ok", {"Anna": ("r1", "Label Kids"), "Bert": ("no_match", "Not label Kids")})
    movies.plex.set_tags(keys["Anna"], label=[])
    assert await verdicts(rule("label", kids, mode="none")) == ("ok", dict.fromkeys(keys, ("r1", "Not label Kids")))
    # No label anywhere can also mean that Plex does not show them to this account.
    movies.plex.set_tags(keys["Bert"], label=[])
    assert await verdicts(rule("label", kids, mode="none")) == (
        "partial", dict.fromkeys(keys, (None, "Kids not found in Plex")))


async def test_plex_is_only_asked_for_titles_that_reach_the_filter(movies):  # noqa: F811
    movies.plex.set_tags(add(movies, "Anna", 1, studio="Nordlicht"), director=["Mia Falk"])
    await library.sync()
    movies.router.log.clear()
    unreached = flow([rule("studio", {"id": "other", "name": "Other"})], [rule("director", tag(movies, "director", "Mia Falk"))])
    result = await run(unreached)
    assert result["outcome"] == "ok" and trace(result["run"], "f1") == {"Anna": ("no_match", "Studio Nordlicht")}
    assert [entry for entry in movies.router.log if "plex.test" in entry] == ["GET plex.test/library/sections/1/all"]
    # An interrupted listing: a movie Plex did not get to is not judged, also not by its studio.
    movies.plex.cut_off["1"] = 0
    result = await run(unreached, "Again")
    assert trace(result["run"], "f1") == {"Anna": (None, "Not read from Plex")} and movies.plex.by_tag == []
