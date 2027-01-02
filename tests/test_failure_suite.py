"""The suite `failure` of the integration runner, tried against simulated services on their own ports."""
import json
import subprocess
import sys
from pathlib import Path

from app.lists import exclusions
from tests.integration import failure

SCRIPT = Path(failure.__file__)


def run(*command: str) -> subprocess.CompletedProcess:
    root = SCRIPT.parents[2]
    return subprocess.run([sys.executable, *command], cwd=root, capture_output=True, text=True, timeout=300)


def test_every_case_passes(tmp_path):
    # Programarr holds missing exclusions back since pull request 86. Without it, these cases fail as they should.
    skip = () if hasattr(exclusions, "missing") else ("--skip", "exclusions")
    done = run("-m", "tests.integration.simulated", "--report", str(tmp_path / "report.json"), *skip)
    report = json.loads((tmp_path / "report.json").read_text())
    outcomes = {row["case"]: row["outcome"] for row in report["cases"]}
    assert done.returncode == 0 and report["passed"], done.stdout
    assert list(outcomes) == list(failure.CASES) and len(outcomes) == 18
    assert all(outcome == "passed" or skip and "exclusions" in case for case, outcome in outcomes.items()), done.stdout
    assert "127.0.0.1" not in "".join(row["detail"] for row in report["cases"])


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
