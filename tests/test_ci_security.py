"""Unit tests for CI security report evaluators (CI-01, #56)."""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from scripts import ci_security

EXCEPTIONS_FILE = Path(__file__).resolve().parents[1] / ".github" / "security" / "pip-audit-exceptions.json"


def _write_json(path: Path, data: dict | list) -> Path:
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_exceptions_file_schema_is_valid():
    data = json.loads(EXCEPTIONS_FILE.read_text(encoding="utf-8"))
    assert isinstance(data, list) and data
    for entry in data:
        assert set(entry) >= {"id", "package", "version", "issue", "expires", "reason"}
        date.fromisoformat(entry["expires"])
        assert entry["id"] and entry["package"] and entry["version"] and entry["reason"]


def test_pip_audit_ignores_active_exception_including_alias(tmp_path, capsys):
    report = _write_json(
        tmp_path / "audit.json",
        {
            "dependencies": [
                {
                    "name": "Pillow",
                    "version": "13.0.0",
                    "vulns": [
                        {
                            "id": "GHSA-rr9w-vmjp-9cg9",
                            "aliases": ["CVE-2026-137940"],
                            "fix_versions": [],
                        }
                    ],
                }
            ]
        },
    )
    summary = tmp_path / "summary.md"
    code = ci_security.evaluate_pip_audit(
        report,
        EXCEPTIONS_FILE,
        summary_path=summary,
        today=date(2027, 1, 15),
    )
    out = capsys.readouterr().out
    assert code == 0
    assert "IGNORED (until 2027-02-01, #53)" in out
    assert "IGNORED (until 2027-02-01, #53)" in summary.read_text(encoding="utf-8")


def test_pip_audit_fails_on_expired_exception_with_fix(tmp_path, capsys):
    report = _write_json(
        tmp_path / "audit.json",
        {
            "dependencies": [
                {
                    "name": "pillow",
                    "version": "13.0.0",
                    "vulns": [
                        {
                            "id": "CVE-2026-137940",
                            "aliases": [],
                            "fix_versions": ["13.1.0"],
                        }
                    ],
                }
            ]
        },
    )
    code = ci_security.evaluate_pip_audit(
        report,
        EXCEPTIONS_FILE,
        today=date(2027, 2, 2),
    )
    out = capsys.readouterr().out
    assert code == 1
    assert "Expired pip-audit exception" in out
    assert "FAIL" in out


def test_pip_audit_warns_without_failing_on_unfixed_vuln_and_fails_on_fixable(tmp_path, capsys):
    unfixed = _write_json(
        tmp_path / "unfixed.json",
        {
            "dependencies": [
                {
                    "name": "example-pkg",
                    "version": "1.0.0",
                    "vulns": [{"id": "CVE-2026-999999", "aliases": [], "fix_versions": []}],
                }
            ]
        },
    )
    code = ci_security.evaluate_pip_audit(unfixed, EXCEPTIONS_FILE, today=date(2026, 12, 29))
    out = capsys.readouterr().out
    assert code == 0
    assert "::warning::" in out
    assert "WARN (no fix available)" in out

    fixable = _write_json(
        tmp_path / "fixable.json",
        {
            "dependencies": [
                {
                    "name": "example-pkg",
                    "version": "1.0.0",
                    "vulns": [{"id": "CVE-2026-888888", "aliases": [], "fix_versions": ["1.0.1"]}],
                }
            ]
        },
    )
    code = ci_security.evaluate_pip_audit(fixable, EXCEPTIONS_FILE, today=date(2026, 12, 29))
    out = capsys.readouterr().out
    assert code == 1
    assert "FAIL" in out


def test_secrets_evaluator_redacts_output_and_exits_nonzero(tmp_path, capsys):
    clean = _write_json(tmp_path / "clean.json", {"results": {}})
    assert ci_security.evaluate_secrets(clean) == 0
    assert "OK" in capsys.readouterr().out

    secret_text = "super-secret-token-value-12345"  # pragma: allowlist secret
    dirty = _write_json(
        tmp_path / "dirty.json",
        {
            "results": {
                "app/example.py": [
                    {
                        "type": "Secret Keyword",
                        "filename": "app/example.py",
                        "line_number": 42,
                        "hashed_secret": "abcdef1234567890fedcba",  # pragma: allowlist secret
                        "is_secret": True,
                        "raw": secret_text,
                    }
                ]
            }
        },
    )
    summary = tmp_path / "summary.md"
    code = ci_security.evaluate_secrets(dirty, summary_path=summary)
    out = capsys.readouterr().out
    summary_text = summary.read_text(encoding="utf-8")

    assert code == 1
    for text in (out, summary_text):
        assert "app/example.py" in text
        assert "42" in text
        assert "Secret Keyword" in text
        assert "sha1:abcdef123456" in text
        assert secret_text not in text
