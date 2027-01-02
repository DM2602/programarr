"""The suite `failure` of the integration runner, tried against simulated services on their own ports."""
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.lists import exclusions
from tests.integration import failure

SCRIPT = Path(failure.__file__)
# Programarr holds missing exclusions back since pull request 86. Without it, these cases fail as they should.
SKIP = () if hasattr(exclusions, "missing") else ("--skip", "exclusions")


def run(*command: str) -> subprocess.CompletedProcess:
    root = SCRIPT.parents[2]
    return subprocess.run([sys.executable, *command], cwd=root, capture_output=True, text=True, timeout=300)


def simulated(report: Path, *options: str) -> tuple[dict[str, str], dict[str, str], str]:
    """The outcome and the detail of each case, and what the suite printed."""
    done = run("-m", "tests.integration.simulated", "--report", str(report), *options, *SKIP)
    assert done.returncode == 0, done.stdout
    result = json.loads(report.read_text())
    rows = [row for row in result["cases"] if not SKIP or "exclusions" not in row["case"]]
    assert result["passed"] and [row["case"] for row in result["cases"]] == list(failure.CASES)
    return {row["case"]: row["outcome"] for row in rows}, {row["case"]: row["detail"] for row in rows}, done.stdout


def test_every_case_passes(tmp_path):
    outcomes, details, printed = simulated(tmp_path / "report.json")
    assert set(outcomes.values()) == {"passed"} and len(failure.CASES) == 18, printed
    assert "127.0.0.1" not in "".join(details.values())


@pytest.mark.parametrize("tmdb", ["missing", "silent"])
def test_without_mirrors_the_cases_about_them_are_skipped(tmp_path, tmdb):
    """Two empty lists are the same, but nothing was tried with them."""
    outcomes, details, printed = simulated(tmp_path / "report.json", "--tmdb", tmdb)
    skipped = {case for case, outcome in outcomes.items() if outcome == "skipped"}
    assert skipped == {"Plex lists no titles", "Plex lists one title", "Plex stops halfway through its titles",
                       "Plex sends something else than its titles", "the media folders are empty"}, printed
    assert all("no mirrored collection or playlist" in details[case] for case in skipped), details
    assert set(outcomes.values()) == {"passed", "skipped"} and printed.splitlines()[-1].endswith(" skipped")


@pytest.mark.parametrize("case, before", [
    ("Plex lists one row for Home", {"Home order": {"Movies": ["a"], "Shows": []}}),
    ("the media folders are empty", {"poster files": {}}),
])
def test_a_case_with_nothing_to_lose_is_skipped(case, before, tmp_path):
    (tmp_path / "Movies").mkdir()
    with pytest.raises(failure.Skipped):
        failure.CASES[case](SimpleNamespace(before=before, media=tmp_path), None)


def test_a_mirror_needs_two_titles():
    """The case "Plex lists one title" takes the others away."""
    suite = SimpleNamespace(before={"mirrors in Plex": {"collection": ["a", "b"], "playlist": ["a"]}})
    with pytest.raises(failure.Skipped, match="no mirrored playlist with two titles"):
        failure.Suite.need_mirrors(suite)
    suite.before["mirrors in Plex"]["playlist"] += ["b"]
    failure.Suite.need_mirrors(suite)


def test_it_only_starts_on_a_disposable_stack():
    alone = run("-I", str(SCRIPT))
    assert alone.returncode == 2 and "--disposable" in alone.stdout
    used = run("-m", "tests.integration.simulated", "--used")
    assert used.returncode == 2 and "this is no fresh stack" in used.stdout


def test_what_was_lost_in_a_few_words():
    before = {"radarr": ["a", "b", "c", "d", "e"], "sonarr": ["x"]}
    now = {"radarr": ["e"], "sonarr": ["x", "y"]}
    assert failure.differences("exclusions", before, now) == [
        "exclusions, radarr: 4 lost (a, b, c, …)", "exclusions, sonarr: 1 new (y)"]
    assert failure.differences("order", ["a", "b"], ["b", "a"]) == ["order: another order"]
    assert failure.differences("mirrors", {"playlist": ["a"]}, {}) == ["mirrors, playlist: gone"]
    assert failure.differences("files", {"a": 1}, {"a": 1}) == []
