"""OpenAPI schema export cleanup (CLEAN-04) and drift detection (CI-03)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from app import config, openapi


def _openapi_dirs(root: Path) -> list[Path]:
    return sorted(p for p in root.glob("programarr-openapi-*") if p.is_dir())


def test_schema_cleans_up_temp_dir_and_restores_env(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.delenv("PROGRAMARR_DATA_DIR", raising=False)
    monkeypatch.delenv("PROGRAMARR_SCHEDULER", raising=False)
    original_data_dir = config.DATA_DIR

    doc = openapi.schema()
    assert doc["info"]["title"] == config.APP_NAME
    assert _openapi_dirs(tmp_path) == []
    assert "PROGRAMARR_DATA_DIR" not in os.environ
    assert "PROGRAMARR_SCHEDULER" not in os.environ
    assert config.DATA_DIR == original_data_dir


def test_schema_creates_no_temp_dir_when_data_dir_is_set(tmp_path, monkeypatch):
    custom = tmp_path / "explicit-data"
    custom.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.setenv("PROGRAMARR_DATA_DIR", str(custom))
    monkeypatch.setenv("PROGRAMARR_SCHEDULER", "0")
    original_data_dir = config.DATA_DIR
    config.set_data_dir(custom)

    created = []
    orig_temp_dir = tempfile.TemporaryDirectory

    def spy_temp_dir(*args, **kwargs):
        created.append(kwargs.get("prefix"))
        return orig_temp_dir(*args, **kwargs)

    try:
        monkeypatch.setattr(tempfile, "TemporaryDirectory", spy_temp_dir)
        doc = openapi.schema()
        assert doc["info"]["title"] == config.APP_NAME
        assert created == []
        assert _openapi_dirs(tmp_path) == []
        assert os.environ["PROGRAMARR_DATA_DIR"] == str(custom)
        assert os.environ["PROGRAMARR_SCHEDULER"] == "0"
    finally:
        config.set_data_dir(original_data_dir)
    assert config.DATA_DIR == original_data_dir


def test_schema_cleans_up_and_restores_on_error(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    monkeypatch.delenv("PROGRAMARR_DATA_DIR", raising=False)
    monkeypatch.delenv("PROGRAMARR_SCHEDULER", raising=False)
    original_data_dir = config.DATA_DIR
    # Import app.main only after pointing DATA_DIR at a writable folder (CI cannot create /data).
    config.set_data_dir(tmp_path / "import-data")
    try:
        from app import main as app_main
    finally:
        config.set_data_dir(original_data_dir)

    def fail():
        raise RuntimeError("boom")

    monkeypatch.setattr(app_main, "create_app", fail)
    with pytest.raises(RuntimeError, match="boom"):
        openapi.schema()

    assert _openapi_dirs(tmp_path) == []
    assert "PROGRAMARR_DATA_DIR" not in os.environ
    assert "PROGRAMARR_SCHEDULER" not in os.environ
    assert config.DATA_DIR == original_data_dir


def test_check_passes_for_committed_schema_and_fails_on_drift(tmp_path, capsys):
    committed = Path("frontend/openapi.json")
    assert openapi.check(committed) is True
    openapi.main(["--check", str(committed)])

    drifted_doc = json.loads(committed.read_text(encoding="utf-8"))
    drifted_doc["info"]["version"] = "0.0.0-drift"
    drifted = tmp_path / "openapi.json"
    drifted.write_text(json.dumps(drifted_doc), encoding="utf-8")

    assert openapi.check(drifted) is False
    with pytest.raises(SystemExit) as exc:
        openapi.main(["--check", str(drifted)])
    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert "out of date" in captured.err
    assert "python -m app.openapi" in captured.err


def test_subprocess_check_leaves_no_temp_dirs(tmp_path):
    env = {
        **os.environ,
        "TMP": str(tmp_path),
        "TEMP": str(tmp_path),
        "TMPDIR": str(tmp_path),
    }
    env.pop("PROGRAMARR_DATA_DIR", None)
    env.pop("PROGRAMARR_SCHEDULER", None)
    res = subprocess.run(
        [sys.executable, "-m", "app.openapi", "--check"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
    )
    assert res.returncode == 0, res.stderr
    assert _openapi_dirs(tmp_path) == []
