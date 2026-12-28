"""Plex file filter: resolution, audio and subtitles of the versions of a movie, from the simulated Plex."""
from itertools import pairwise

import pytest

from app import db, languages, plex, plex_versions
from app.flows import engine, graph, store
from app.flows.nodes import TYPES, ConfigError, Title
from app.plex import MovieState, Plex, PlexError, Tracks, Version, versions_of
from app.posters import library
from tests.test_flows import trace
from tests.test_plex_movies import NOW, add, movies  # noqa: F401 - fixture
from tests.test_web import client  # noqa: F401 - fixture

FILTER = TYPES.types["plex_file"]
# Which movies have German audio and English subtitles on the same version?
GERMAN_ENGLISH = {"audio": ["de"], "subtitles": ["en"]}
NOT_READ = "Audio and subtitles not read from Plex"


def flow(*filters: list[dict], each: bool = False, library_key: str = "1") -> dict:
    """The movies through one filter per list of rules, each on the first output of the one before."""
    nodes = [{"id": "lib", "type": "plex_library", "config": {"library": library_key}}]
    nodes += [{"id": f"f{n}", "type": "plex_file", "config": {"each": each, "rules": [
        {"id": f"r{index}", **rule} for index, rule in enumerate(rules, 1)]}} for n, rules in enumerate(filters, 1)]
    nodes.append({"id": "out", "type": "collection", "config": {"library": library_key, "name": "Picked"}})
    return {"nodes": nodes, "edges": [
        {"source": before["id"], "port": "out" if before["id"] == "lib" else "r1", "target": after["id"]}
        for before, after in pairwise(nodes)]}


async def run(graph_: dict) -> dict:
    return await engine.run(store.create(f"Flow {len(store.flows())}", graph_))


def asked(world) -> list[list[str]]:
    """The movies whose files Plex was asked for since the last call, request by request."""
    requests, world.plex.details = world.plex.details, []
    return [keys for keys in requests if keys[0] not in world.plex.collections]


def verdict(rule: dict, *versions: Version) -> tuple[str | None, str]:
    movie = MovieState(None, None, 0, None, versions=versions)
    ports, detail = FILTER.route(FILTER.clean(rule), Title(1, {"kind": "movie"}, movie=movie))
    return ",".join(ports) or None, detail


# -- what Plex says about files ----------------------------------------------------------------------

def test_a_language_has_many_codes():
    for code, others in {
        "de": ("DE", "ger", "deu", "de-CH", "de_AT", "German", " german "), "en": ("eng", "en-US", "English"),
        "fr": ("fre", "fra", "fr-CA"), "zh": ("chi", "zho", "cmn", "zh-Hans-CN"), "cs": ("cze", "ces"),
        "no": ("nor", "nb", "nob", "nn"), "he": ("heb", "iw"), "pt": ("por", "pt-BR"), "gsw": ("Swiss German",),
        "haw": ("HAW",),
    }.items():
        assert {languages.code_of(text) for text in (code, *others)} == {code}
    for text in (None, "", "und", "UND", "zxx", "mis", "mul", "qaa", "xx", "cn", "Unknown", "Deutsch", "x", 7):
        assert languages.code_of(text) is None, text
    assert languages.name_of("de") == "German" and languages.name_of("haw") == "haw"
    codes = [word for word in languages._TABLE.replace(";", " ").split() if word.islower()]
    assert len(codes) > 400 and len(codes) == len(set(codes))  # each belongs to one language
    assert len(set(languages.NAMES.values())) == len(languages.NAMES)


def test_resolutions_by_name_or_size():
    def seen(**media) -> str | None:
        return versions_of({"Media": [media]})[0].resolution

    for name, key in {"8k": "8k", "4k": "4k", "4K": "4k", "2160": "4k", "1440": "1440", "1080": "1080", "1080p": "1080",
                      "720": "720", "576": "sd", "480": "sd", "sd": "sd", "SD": "sd"}.items():
        assert seen(videoResolution=name, width=1, height=1) == key, name
    for (width, height), key in {(7680, 3200): "8k", (4096, 1716): "4k", (3840, 1600): "4k", (2560, 1440): "1440",
                                 (2048, 858): "1080", (1920, 804): "1080", (1440, 1080): "1080", (1280, 534): "720",
                                 (960, 720): "720", (1024, 576): "sd", (640, 480): "sd"}.items():
        assert seen(width=width, height=str(height)) == key, (width, height)
    assert seen() is None and seen(videoResolution="?", width="wide") is None


def test_streams_of_a_version():
    def media(*parts: list[tuple] | None) -> dict:
        return {"videoResolution": "1080", "Part": [{} if streams is None else {"Stream": [
            {"streamType": 1}, *({"streamType": kind, **values} for kind, values in streams)]} for streams in parts]}

    def tracks(*parts: list[tuple] | None) -> tuple[Tracks | None, Tracks | None]:
        version, = versions_of({"Media": [media(*parts)]})
        return version.audio, version.subtitles

    # Whatever Plex names it by. The same language twice is one, and streams of other types do not count.
    assert tracks([(2, {"languageCode": "ger", "language": "Deutsch"}), ("2", {"languageTag": "de-DE"}),
                   (2, {"language": "German"}), (2, {"languageTag": "?", "languageCode": "eng"}),
                   (4, {"languageCode": "fre"}), (3, {"languageCode": "eng"}), (3, {"languageCode": "eng"})]) == (
        Tracks(("de", "en"), False), Tracks(("en",), False))
    # No language is not the same as no audio.
    assert tracks([(2, {}), (2, {"languageCode": "eng"}), (3, {"languageCode": "und", "language": "Unknown"})]) == (
        Tracks(("en",), True), Tracks((), True))
    assert tracks([]) == (Tracks((), False), Tracks((), False))
    # Of a movie in two files, a language has to be in both.
    english, both = (2, {"languageCode": "eng"}), [(2, {"languageCode": "ger"}), (2, {"languageCode": "eng"})]
    assert tracks([english], both)[0] == tracks(both, [english])[0] == Tracks(("en",), False)
    assert tracks([english], None)[0] == tracks(None, [english])[0] == Tracks((), True)
    # A listing has no streams, which says nothing about them.
    assert tracks(None) == (None, None)
    assert versions_of({}) == versions_of({"Media": None}) == ()


# -- conditions --------------------------------------------------------------------------------------

def test_one_version_has_to_meet_all_criteria(world):
    def version(resolution: str | None, audio: str = "", subtitles: str = "", unknown: bool = False) -> Version:
        return Version(resolution, Tracks(tuple(audio.split()), unknown), Tracks(tuple(subtitles.split()), unknown))

    german, english = version("1080", "de", "de fr"), version("4k", "en", "en de")
    assert verdict(GERMAN_ENGLISH, german, english) == (
        "no_match", "Version 1: 1080p · German audio · no English subtitles, "
                    "Version 2: 4K · no German audio · English subtitles")
    both = version("720", "en de", "en")
    assert verdict(GERMAN_ENGLISH, both) == ("match", "720p · German audio · English subtitles")
    assert verdict(GERMAN_ENGLISH, german, both, english) == (
        "match", "Version 2 of 3: 720p · German audio · English subtitles")
    # Each criterion alone, several choices for one of them, and all together
    assert verdict({"resolution": ["4k", "1080"]}, version("720"), english) == ("match", "Version 2 of 2: 4K")
    assert verdict({"resolution": ["4k", "1080"]}, both) == ("no_match", "720p")
    assert verdict({"audio": ["fr", "de", "en"]}, both) == ("match", "720p · German and English audio")
    assert verdict({"subtitles": ["fr", "it"]}, both) == ("no_match", "720p · no French or Italian subtitles")
    assert verdict({"resolution": ["4k"], **GERMAN_ENGLISH}, both, english)[0] == "no_match"
    assert verdict({"resolution": ["720"], **GERMAN_ENGLISH}, both, english)[0] == "match"
    # What is not known never matches, but a language that is there does.
    vague = version(None, "en", unknown=True)
    assert verdict({"audio": ["de"]}, vague) == ("no_match", "resolution unknown · audio language unknown")
    assert verdict({"audio": ["en"]}, vague) == ("match", "resolution unknown · English audio")
    assert verdict({"resolution": ["sd"]}, vague) == ("no_match", "resolution unknown")
    assert verdict({"resolution": ["sd"]}) == ("no_match", "No file")
    # Not read yet: open, unless the resolution settles it
    listed = Version("1080")
    assert verdict({"audio": ["de"]}, listed) == (None, NOT_READ)
    assert verdict({"resolution": ["4k"], "audio": ["de"]}, listed) == ("no_match", "1080p")
    assert verdict({"audio": ["de"]}, listed, german) == ("match", "Version 2 of 2: 1080p · German audio")


def test_settings(world, client):  # noqa: F811
    clean = FILTER.clean({"rules": [{"label": " Both ", "resolution": ["1080", "4k", "?"], "audio": ["ger", "German", "de", "gsw"],
                                     "subtitles": "eng, FR"}]})
    assert clean == {"each": False, "rules": [{"id": "match", "label": "Both", "resolution": ["4k", "1080"],
                                               "audio": ["de", "gsw"], "subtitles": ["en", "fr"]}]}
    assert FILTER.summary(clean) == "4K or 1080p, German or Swiss German audio, English or French subtitles"
    assert FILTER.summary(FILTER.clean({"subtitles": ["en"]})) == "English subtitles"
    several = FILTER.clean({"rules": [{"id": "a", "audio": ["de"]}, {"id": "b", "resolution": ["sd"]}]})
    assert [port.label for port in FILTER.ports_for(several)] == ["German audio", "SD", "No match"]
    for wrong, message in (({}, "Set a resolution or a language"), ({"resolution": ["2k"]}, "Set a resolution"),
                           ({"audio": ["Deutsch"]}, "Audio language: unknown language Deutsch, use a code such as de"),
                           ({"audio": ["de"], "subtitles": ["xy"]}, "Subtitle language: unknown language xy"),
                           ({"subtitles": ["und"]}, "Subtitle language: unknown language und")):
        with pytest.raises(ConfigError, match=message):
            FILTER.clean(wrong)
    info = next(node for node in client.get("/api/flows/nodes").json()["types"] if node["type"] == "plex_file")
    assert info["label"] == "Plex file" and info["rules"] and "One version" in info["hint"]
    assert [(field["key"], field["type"], field["required"]) for field in info["fields"]] == [
        ("resolution", "multi", False), ("audio", "tokens", False), ("subtitles", "tokens", False)]
    assert {"de", "gsw", "yue"} <= set(info["fields"][1]["suggestions"])


def test_a_saved_flow_opens_as_it_was(world, client):  # noqa: F811
    db.get().executemany("INSERT INTO libraries (key, title, type, enabled) VALUES (?,?,?,1)", [
        ("1", "Filme", "movie"), ("2", "Serien", "show")])
    config = {"each": True, "rules": [
        {"id": "match", "label": "", "resolution": [], "audio": ["de"], "subtitles": ["en", "fr"]},
        {"id": "r2", "label": "Sharp", "resolution": ["4k", "1080"], "audio": [], "subtitles": []}]}
    graph_ = flow([GERMAN_ENGLISH])
    graph_["nodes"][1]["config"], graph_["edges"][1]["port"] = config, "r2"
    flow_id = client.post("/api/flows", json={"name": "Files", "graph": graph_}).json()["id"]
    opened = client.get(f"/api/flows/{flow_id}").json()
    assert opened["graph"]["nodes"][1]["config"] == config and opened["problems"] == [] and opened["dry_run"]
    assert opened["ports"]["f1"] == [
        {"key": "match", "label": "German audio, English or French subtitles"}, {"key": "r2", "label": "Sharp"},
        {"key": "no_match", "label": "No match"}]
    problems = graph.check(flow([GERMAN_ENGLISH], library_key="2")).problems
    assert (problems[0].node, problems[0].message) == (
        "f1", "Needs exactly one Plex movie library as source, connected: Serien (shows)")


# -- runs --------------------------------------------------------------------------------------------

async def test_german_audio_and_english_subtitles_on_the_same_version(movies):  # noqa: F811
    plex = movies.plex
    for number, (title, versions) in enumerate({
        "On two versions": ({"audio": ["ger"], "subtitles": ["ger"]}, {"audio": ["eng"], "subtitles": ["eng"]}),
        "On the second": ({"resolution": "4k"}, {"audio": ["eng", "ger"], "subtitles": ["ger", "eng"]}),
        "Other codes": ({"audio": [{"languageTag": "de-DE"}], "subtitles": [{"language": "English"}]},),
        "Each twice": ({"audio": ["ger", "deu", "ger"], "subtitles": ["eng", "eng"]},),
        "Audio without language": ({"audio": [None], "subtitles": ["eng"]},),
        "Undefined": ({"audio": ["ger"], "subtitles": [{"languageCode": "und", "language": "Unknown"}]},),
        "Not analyzed": ({"resolution": None, "audio": None},),
        "In two files": ({"parts": [{"audio": ["ger"], "subtitles": ["eng"]}, {"audio": ["ger"]}]},),
    }.items(), 1):
        plex.set_versions(add(movies, title, number), *versions)
    await library.sync()
    asked(movies)
    movies.router.log.clear()
    result = await run(flow([GERMAN_ENGLISH]))
    assert result["outcome"] == "ok" and result["message"] == "Dry run: collections: 3 to add", result
    assert trace(result["run"], "f1") == {
        "On two versions": ("no_match", "Version 1: 1080p · German audio · no English subtitles, "
                                        "Version 2: 1080p · no German audio · English subtitles"),
        "On the second": ("r1", "Version 2 of 2: 1080p · German audio · English subtitles"),
        "Other codes": ("r1", "1080p · German audio · English subtitles"),
        "Each twice": ("r1", "1080p · German audio · English subtitles"),
        "Audio without language": ("no_match", "1080p · audio language unknown · English subtitles"),
        "Undefined": ("no_match", "1080p · German audio · subtitle language unknown"),
        "Not analyzed": ("no_match", "resolution unknown · audio language unknown · subtitle language unknown"),
        "In two files": ("no_match", "1080p · German audio · no English subtitles")}
    assert set(trace(result["run"], "out")) == {"On the second", "Other codes", "Each twice"}
    # One request for all of them, only reads, and no file path in what is kept or shown.
    assert [len(keys) for keys in asked(movies)] == [8]
    assert all(entry.startswith("GET ") for entry in movies.router.log) and plex.collections == {}
    kept = db.get().query("SELECT value FROM cache UNION ALL SELECT detail FROM flow_trace")
    assert len(kept) > 16 and not any(".mkv" in row["value"] or "/movies" in row["value"] for row in kept)


async def test_a_resolution_takes_no_further_request(movies):  # noqa: F811
    for number, (title, resolutions) in enumerate({
        "Only SD": ("480",), "Old and new": ("576", "4k"), "Full HD": ("1080",), "HD": ("720", "sd"), "Unknown": (None,),
    }.items(), 1):
        movies.plex.set_versions(add(movies, title, number), *({"resolution": name} for name in resolutions))
    await library.sync()
    asked(movies)
    result = await run(flow([{"resolution": ["4k", "1080"]}]))
    assert result["outcome"] == "ok" and trace(result["run"], "f1") == {
        "Only SD": ("no_match", "SD"), "Old and new": ("r1", "Version 2 of 2: 4K"), "Full HD": ("r1", "1080p"),
        "HD": ("no_match", "Version 1: 720p, Version 2: SD"), "Unknown": ("no_match", "resolution unknown")}
    # Nor do the other filters on a Plex library.
    other = flow([GERMAN_ENGLISH])
    other["nodes"][1] = {"id": "f1", "type": "plex_movie", "config": {"rules": [{"id": "r1", "mode": "unwatched"}]}}
    assert (await run(other))["outcome"] == "ok" and asked(movies) == []


@pytest.mark.parametrize("each", [False, True])
async def test_only_movies_an_output_depends_on_are_asked_for(movies, monkeypatch, each):  # noqa: F811
    monkeypatch.setattr(plex_versions, "BATCH", 2)
    keys = {}
    for number, (title, version) in enumerate({
        "Sharp": {"resolution": "4k", "audio": ["ger"]}, "German": {"audio": ["ger"]}, "French": {"audio": ["fre"]},
        "Small": {"resolution": "sd", "audio": ["ger"]}, "English": {},
    }.items(), 1):
        keys[title] = add(movies, title, number)
        movies.plex.set_versions(keys[title], version)
    await library.sync()
    asked(movies)
    rules = [{"resolution": ["4k"]}, {"resolution": ["1080", "4k"], "audio": ["de"]}]
    result = await run(flow(rules, each=each))
    seen = trace(result["run"], "f1")
    assert {title: port for title, (port, _) in seen.items()} == {
        "Sharp": "r1,r2" if each else "r1", "German": "r2", "French": "no_match", "Small": "no_match", "English": "no_match"}
    assert seen["Sharp"][1] == ("4K, 4K · German audio" if each else "4K")
    assert seen["Small"][1] == "SD"  # and nothing about its audio, which was not read

    def wanted(*titles: str) -> list[str]:
        requests = asked(movies)
        assert all(len(batch) <= 2 for batch in requests)
        assert sorted(key for batch in requests for key in batch) == sorted(keys[title] for title in titles)
        return requests

    wanted("German", "French", "English", *(["Sharp"] if each else []))
    # A second filter asks for the rest only.
    picked = flow(rules, [{"audio": ["de"]}], each=each)
    picked["edges"].append({"source": "f1", "port": "r2", "target": "f2"})
    result = await run(picked)
    assert trace(result["run"], "f2") == {"Sharp": ("r1", "4K · German audio"), "German": ("r1", "1080p · German audio")}
    wanted(*([] if each else ["Sharp"]))


async def test_files_are_read_again_once_they_change(movies, monkeypatch):  # noqa: F811
    keys = {title: add(movies, title, number) for number, title in enumerate(("Anna", "Bert", "Cora"), 1)}
    for key in keys.values():
        movies.plex.set_versions(key, {"audio": ["ger"], "subtitles": ["eng"]})
    await library.sync()
    asked(movies)
    flow_id = store.create("Files", flow([GERMAN_ENGLISH]))

    async def fits() -> tuple[list[str], list[str]]:
        """The titles that match, and the movies Plex was asked for."""
        result = await engine.run(flow_id)
        assert result["outcome"] == "ok"
        requests = asked(movies)
        assert len(requests) <= 1
        return sorted(trace(result["run"], "out")), sorted(key for batch in requests for key in batch)

    everything = sorted(keys)
    assert await fits() == (everything, sorted(keys.values()))
    assert await fits() == (everything, [])
    # A better file without the subtitles
    movies.plex.set_versions(keys["Bert"], {"resolution": "4k", "audio": ["ger"]})
    assert await fits() == (["Anna", "Cora"], [keys["Bert"]])
    assert await fits() == (["Anna", "Cora"], [])
    # The same file, replaced in place, then a second version next to it
    part = movies.plex.items[keys["Anna"]]["versions"][0]["Part"][0]
    part["size"], part["Stream"] = 5, [{"streamType": 2, "languageCode": "eng"}]
    assert await fits() == (["Cora"], [keys["Anna"]])
    movies.plex.items[keys["Anna"]]["versions"].append({"id": 1, "videoResolution": "sd", "Part": [{
        "id": 1, "Stream": [{"streamType": 2, "languageCode": "ger"}, {"streamType": 3, "languageCode": "eng"}]}]})
    assert await fits() == (["Anna", "Cora"], [keys["Anna"]])
    # Plex refreshed a movie and found subtitles
    movies.plex.items[keys["Bert"]]["versions"][0]["Part"][0]["Stream"].append({"streamType": 3, "languageCode": "eng"})
    assert await fits() == (["Anna", "Cora"], [])
    movies.plex.set_movie(keys["Bert"], updatedAt=NOW + 5)
    assert await fits() == (everything, [keys["Bert"]])
    # It does not always say so: the next night they are all read anew.
    movies.plex.items[keys["Cora"]]["versions"][0]["Part"][0]["Stream"].pop()
    monkeypatch.setattr(db, "now", lambda: NOW + 19 * 3600)
    assert await fits() == (everything, [])
    monkeypatch.setattr(db, "now", lambda: NOW + 24 * 3600)
    assert await fits() == (["Anna", "Bert"], sorted(keys.values()))


async def test_copies_in_one_library_are_versions_of_one_movie(movies, monkeypatch):  # noqa: F811
    first, second = (add(movies, "Twice", 1, folder=f"Twice {n}") for n in range(2))
    movies.plex.set_versions(first, {"audio": ["eng"], "subtitles": ["eng"]}, {"resolution": "720", "audio": ["ger"]})
    movies.plex.set_versions(second, {"resolution": "4k", "audio": ["ger"], "subtitles": ["eng"]})
    await library.sync()
    result = await run(flow([GERMAN_ENGLISH], [{"resolution": ["720"]}]))
    assert trace(result["run"], "f1") == {"Twice": ("r1", "Version 3 of 3: 4K · German audio · English subtitles")}
    assert trace(result["run"], "f2") == {"Twice": ("r1", "Version 2 of 3: 720p")}
    # If only one of the copies can be read, a version of that one can still match. Without one, it stays open.
    monkeypatch.setattr(plex_versions, "BATCH", 1)
    for broken, seen in ((first, ("r1", "Version 3 of 3: 4K · German audio · English subtitles")), (second, (None, NOT_READ))):
        db.get().execute("DELETE FROM cache")
        movies.plex.broken = {f"GET /library/metadata/{broken}": 500}
        result = await run(flow([GERMAN_ENGLISH]))
        assert result["outcome"] == "partial" and trace(result["run"], "f1") == {"Twice": seen}
        assert "audio and subtitles of 1 movie not read" in store.run_detail(result["run"])["notes"][0]


async def test_a_failed_request_takes_nothing_out_of_a_collection(movies, monkeypatch):  # noqa: F811
    monkeypatch.setattr(plex_versions, "BATCH", 1)
    keys = {title: add(movies, title, number) for number, title in enumerate(("Anna", "Bert", "Cora"), 1)}
    movies.plex.set_versions(keys["Anna"], {"audio": ["ger"]})
    movies.plex.set_versions(keys["Bert"], {"resolution": "4k", "audio": ["ger"]})
    await library.sync()
    split = flow([{"resolution": ["4k"]}, {"audio": ["de"]}], each=True)
    split["nodes"] += [{"id": name.lower(), "type": "collection", "config": {"library": "1", "name": name}}
                       for name in ("German", "Rest")]
    split["edges"] += [{"source": "f1", "port": "r2", "target": "german"}, {"source": "f1", "port": "no_match", "target": "rest"}]
    flow_id = store.create("Files", split)
    store.update(flow_id, dry_run=False)
    assert (await engine.run(flow_id))["outcome"] == "ok"

    def members() -> list[set[str]]:
        return [set(movies.plex.collection_titles(movies.plex.find_collection(name)["ratingKey"]))
                for name in ("Picked", "German", "Rest")]

    before = [{"Bert"}, {"Anna", "Bert"}, {"Cora"}]
    assert members() == before
    db.get().execute("DELETE FROM cache")
    asked(movies)
    movies.plex.broken = {f"GET /library/metadata/{keys[title]}": 500 for title in ("Anna", "Bert")}
    result = await engine.run(flow_id)
    # The resolution is in the listing, so that output is certain. No output is, and No match neither, without a language.
    assert result["outcome"] == "partial" and trace(result["run"], "f1") == {
        "Anna": (None, f"1080p, {NOT_READ}"), "Bert": ("r1", f"4K, {NOT_READ}"),
        "Cora": ("no_match", "1080p, 1080p · no German audio")}
    detail = store.run_detail(result["run"])
    node = next(node for node in detail["nodes"] if node["id"] == "f1")
    assert node["count_in"] == 3 and node["entries"] == {"failed": 1}
    unread = "audio and subtitles of 2 movies not read from Plex"
    assert detail["notes"] == [f"Filme: {unread} (Plex returned 500 for the files of 1 movie)"] + [
        f"{name}: nothing taken out, Plex file: {unread}" for name in ("Picked", "German", "Rest")]
    assert members() == before
    # What was read is kept, the rest is asked for again.
    assert asked(movies) == [[keys["Cora"]]]
    movies.plex.broken.clear()
    assert (await engine.run(flow_id))["outcome"] == "ok" and members() == before
    assert sorted(asked(movies)) == sorted([keys[title]] for title in ("Anna", "Bert"))


async def test_an_interrupted_listing_leaves_the_rest_open(movies, monkeypatch):  # noqa: F811
    monkeypatch.setattr(plex, "MOVIE_PAGE", 2)
    keys = [add(movies, title, number) for number, title in enumerate(("Anna", "Bert", "Cora"), 1)]
    movies.plex.set_versions(keys[0], {"audio": ["ger"]})
    await library.sync()
    asked(movies)
    movies.plex.cut_off["1"] = 2  # Plex fails on the second page
    result = await run(flow([{"audio": ["de"]}]))
    assert result["outcome"] == "partial" and trace(result["run"], "f1") == {
        "Anna": ("r1", "1080p · German audio"), "Bert": ("no_match", "1080p · no German audio"),
        "Cora": (None, "Not read from Plex")}
    assert asked(movies) == [keys[:2]]
    assert store.run_detail(result["run"])["notes"][1] == (
        "Picked: nothing taken out, Plex file: 1 movie not read from Plex")


async def test_plex_is_not_asked_again_once_it_stops_answering(movies, monkeypatch):  # noqa: F811
    monkeypatch.setattr(plex_versions, "BATCH", 1)
    for number, title in enumerate(("Anna", "Bert", "Cora"), 1):
        add(movies, title, number)
    await library.sync()
    calls = []

    async def silent(self, keys):
        calls.append(keys)
        raise PlexError("Plex is not responding (https://plex.test)")

    monkeypatch.setattr(Plex, "movie_versions", silent)
    picked = flow([{"resolution": ["1080"]}], [{"audio": ["en"]}], [{"subtitles": ["en"]}])
    # Both filters on languages come after the first one and lead to the collection.
    picked["edges"][2]["source"] = "f1"
    picked["edges"].append({"source": "f2", "port": "r1", "target": "out"})
    result = await run(picked)
    assert len(calls) == 1 and result["outcome"] == "partial"
    assert set(trace(result["run"], "f2").values()) == set(trace(result["run"], "f3").values()) == {(None, NOT_READ)}
    assert store.run_detail(result["run"])["notes"][0] == (
        "Filme: audio and subtitles of 3 movies not read from Plex (Plex is not responding (https://plex.test))")


async def test_answers_that_lack_something(movies, monkeypatch):  # noqa: F811
    keys = {title: add(movies, title, number) for number, title in enumerate(("Anna", "Bert", "Cora"), 1)}
    await library.sync()
    flow_id = store.create("Files", flow([{"audio": ["en"]}]))
    store.update(flow_id, dry_run=False)

    async def seen() -> tuple[str, dict, str]:
        result = await engine.run(flow_id)
        return result["outcome"], trace(result["run"], "f1"), " | ".join(store.run_detail(result["run"])["notes"])

    # No streams at all: that is not a library of movies without a language.
    movies.plex.streams = False
    outcome, titles, notes = await seen()
    assert outcome == "partial" and titles == dict.fromkeys(keys, (None, NOT_READ))
    assert "audio and subtitles of 3 movies not read from Plex (Plex names no audio or subtitles)" in notes
    # One movie without any among others is, until Plex has analyzed it.
    movies.plex.streams = True
    movies.plex.set_versions(keys["Cora"], {"audio": None})
    english, unknown = ("r1", "1080p · English audio"), ("no_match", "1080p · audio language unknown")
    assert await seen() == ("ok", {"Anna": english, "Bert": english, "Cora": unknown}, "")
    asked(movies)
    assert (await seen())[1]["Cora"] == unknown and asked(movies) == []
    movies.plex.set_versions(keys["Cora"], {"audio": None}, {"audio": ["eng"]})
    assert (await seen())[1]["Cora"] == ("r1", "Version 2 of 2: 1080p · English audio")
    # A movie that is missing in the answer, for example taken out of Plex just now
    db.get().execute("DELETE FROM cache")
    complete = Plex.movie_versions

    async def without_anna(self, wanted):
        return {key: versions for key, versions in (await complete(self, wanted)).items() if key != keys["Anna"]}

    monkeypatch.setattr(Plex, "movie_versions", without_anna)
    outcome, titles, notes = await seen()
    assert outcome == "partial" and titles["Anna"] == (None, NOT_READ) and titles["Bert"] == english
    assert notes.startswith("Filme: audio and subtitles of 1 movie not read from Plex | ")


async def test_a_row_that_is_none_of_the_movies_asked_for_is_left_aside(movies, monkeypatch):  # noqa: F811
    anna, bert = (add(movies, title, number) for number, title in enumerate(("Anna", "Bert"), 1))
    movies.plex.set_versions(bert, {"audio": ["ger"]})
    await library.sync()
    complete = Plex.movie_versions

    async def unkeyed(self, wanted):  # Anna's row comes without a rating key, and without streams
        found = await complete(self, wanted)
        found["None"] = tuple(version._replace(audio=None, subtitles=None) for version in found.pop(anna))
        return found

    monkeypatch.setattr(Plex, "movie_versions", unkeyed)
    result = await run(flow([{"audio": ["de"]}]))
    assert result["outcome"] == "partial"
    assert trace(result["run"], "f1") == {"Anna": (None, NOT_READ), "Bert": ("r1", "1080p · German audio")}


async def test_the_reason_given_is_that_of_the_movies_asked_for(movies, monkeypatch):  # noqa: F811
    anna, bert, cora = (add(movies, title, number) for number, title in enumerate(("Anna", "Bert", "Cora"), 1))
    await library.sync()
    server = Plex.from_settings()
    reader = plex_versions.Reader({key: state async for page in server.movie_states("1") for key, state in page.items()})
    complete = Plex.movie_versions

    async def answers(self, wanted):
        if anna in wanted:
            raise PlexError("Plex returned 500", 500)
        return await complete(self, wanted)

    monkeypatch.setattr(Plex, "movie_versions", answers)
    assert await reader.read([anna]) == {} and reader.error == "Plex returned 500"
    movies.plex.streams = False
    assert await reader.read([bert]) == {} and reader.error == plex_versions.NO_STREAMS
    assert await reader.read([anna]) == {} and reader.error == "Plex returned 500"
    movies.plex.streams = True
    assert list(await reader.read([cora])) == [cora] and reader.error is None


async def test_what_an_answer_without_streams_means(movies):  # noqa: F811
    keys = {title: add(movies, title, number) for number, title in enumerate(("Anna", "Bert"), 1)}
    for key in keys.values():
        movies.plex.set_versions(key, {"audio": ["ger"]})
    await library.sync()
    flow_id = store.create("Files", flow([{"audio": ["de"]}]))
    store.update(flow_id, dry_run=False)

    def members() -> set[str]:
        return set(movies.plex.collection_titles(movies.plex.find_collection("Picked")["ratingKey"]))

    await engine.run(flow_id)
    assert members() == {"Anna", "Bert"}
    asked(movies)
    # A new movie that Plex has not analyzed: asked again with one that has streams, they come along, so it has none.
    keys["Cora"] = add(movies, "Cora", 3)
    movies.plex.set_versions(keys["Cora"], {"audio": None})
    await library.sync()
    result = await engine.run(flow_id)
    assert result["outcome"] == "ok"
    assert trace(result["run"], "f1")["Cora"] == ("no_match", "1080p · audio language unknown")
    first, again = asked(movies)
    assert first == [keys["Cora"]] and again[1:] == first and again[0] in (keys["Anna"], keys["Bert"])
    # Plex leaves the streams out altogether. What it named for other movies before says nothing about that.
    movies.plex.set_versions(keys["Bert"], {"resolution": "4k", "audio": ["ger"]})
    movies.plex.streams = False
    result = await engine.run(flow_id)
    assert result["outcome"] == "partial" and trace(result["run"], "f1")["Bert"] == (None, NOT_READ)
    assert members() == {"Anna", "Bert"} and asked(movies) == [[keys["Bert"]], [keys["Anna"], keys["Bert"]]]
    movies.plex.streams = True
    result = await engine.run(flow_id)
    assert result["outcome"] == "ok" and members() == {"Anna", "Bert"} and asked(movies) == [[keys["Bert"]]]


async def two_copies(world) -> tuple[str, str]:
    """One film twice in the library; the second copy, with the higher item key, is the 4K one in German."""
    hd, uhd = (add(world, "Twice", 1, folder=folder) for folder in ("Twice HD", "Twice UHD"))
    world.plex.set_versions(hd, {"resolution": "1080", "audio": ["eng"]})
    world.plex.set_versions(uhd, {"resolution": "4k", "audio": ["ger"]})
    await library.sync()
    return hd, uhd


def synced(graph_: dict, sync: str) -> dict:
    graph_["nodes"][-1]["config"]["sync"] = sync
    return graph_


@pytest.mark.parametrize("sync", ["mirror", "append"])
async def test_the_collection_gets_the_copy_that_met_the_filter(movies, sync):  # noqa: F811
    hd, uhd = await two_copies(movies)
    flow_id = store.create("Files", synced(flow([{"resolution": ["1080"]}]), sync))
    store.update(flow_id, dry_run=False)

    async def members() -> list[str]:
        assert (await engine.run(flow_id))["outcome"] == "ok"
        return movies.plex.find_collection("Picked")["items"]

    assert await members() == [hd]
    # Another copy meets the filter now. A collection that only grows keeps its copy, or it would show the film twice.
    after = [uhd] if sync == "mirror" else [hd]
    store.update(flow_id, graph=synced(flow([{"audio": ["de"]}]), sync))
    assert await members() == after
    # A filter that both meet leaves the copy that is there.
    store.update(flow_id, graph=synced(flow([{"resolution": ["1080", "4k"]}]), sync))
    assert await members() == after


async def test_each_output_gets_its_own_copy(movies):  # noqa: F811
    hd, uhd = await two_copies(movies)
    picked = flow([{"audio": ["en"]}, {"resolution": ["4k"]}], each=True)
    picked["nodes"].append({"id": "second", "type": "collection", "config": {"library": "1", "name": "Sharp"}})
    picked["edges"].append({"source": "f1", "port": "r2", "target": "second"})
    flow_id = store.create("Files", picked)
    store.update(flow_id, dry_run=False)
    assert (await engine.run(flow_id))["outcome"] == "ok"
    assert [movies.plex.find_collection(name)["items"] for name in ("Picked", "Sharp")] == [[hd], [uhd]]


async def test_an_answer_of_another_kind_is_no_answer(world, monkeypatch):
    for body in ({}, {"Metadata": {}}, {"Metadata": ["x"]}):
        async def answer(self, *args, body=body, **kwargs):
            return body

        monkeypatch.setattr(Plex, "_get", answer)
        with pytest.raises(PlexError, match="Unexpected response from Plex for the files of 2 movies"):
            await Plex.from_settings().movie_versions(["1", "2"])
