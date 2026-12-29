"""Evaluate pip-audit and detect-secrets JSON reports for CI with redacted output."""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path


def _append_summary(summary_path: Path | None, markdown: str) -> None:
    if summary_path is None:
        return
    with summary_path.open("a", encoding="utf-8") as handle:
        handle.write(markdown + "\n")


def _load_json(path: Path) -> dict | list:
    return json.loads(path.read_text(encoding="utf-8"))


def evaluate_pip_audit(
    report_path: Path,
    exceptions_path: Path,
    *,
    summary_path: Path | None = None,
    today: date | None = None,
) -> int:
    current_date = today or date.today()
    report = _load_json(report_path)
    if not isinstance(report, dict) or not isinstance(report.get("dependencies"), list):
        print("Invalid pip-audit JSON report: missing 'dependencies' list", file=sys.stderr)
        return 2
    exceptions = _load_json(exceptions_path)
    if not isinstance(exceptions, list):
        print("Invalid pip-audit exceptions file: expected a JSON list", file=sys.stderr)
        return 2

    rows: list[tuple[str, str, str, str, str]] = []
    failed = False
    warnings: list[str] = []

    for dep in report["dependencies"]:
        name = str(dep.get("name") or "")
        version = str(dep.get("version") or "")
        for vuln in dep.get("vulns") or []:
            vuln_id = str(vuln.get("id") or "")
            aliases = {str(alias) for alias in (vuln.get("aliases") or []) if alias}
            ids = {vuln_id} | aliases
            fix_versions = [str(v) for v in (vuln.get("fix_versions") or []) if v]
            fix_text = ", ".join(fix_versions) if fix_versions else "none"

            matched = next(
                (
                    exc
                    for exc in exceptions
                    if str(exc.get("package") or "").lower() == name.lower()
                    and str(exc.get("version") or "") == version
                    and str(exc.get("id") or "") in ids
                ),
                None,
            )
            if matched is not None:
                expires = date.fromisoformat(str(matched["expires"]))
                issue = str(matched.get("issue") or "")
                if current_date <= expires:
                    status = f"IGNORED (until {expires.isoformat()}, {issue})"
                    rows.append((name, version, vuln_id, fix_text, status))
                    continue
                warnings.append(
                    f"Expired pip-audit exception for {name}=={version} {vuln_id} "
                    f"(expired {expires.isoformat()}, {issue})"
                )

            if fix_versions:
                failed = True
                status = "FAIL"
            else:
                status = "WARN (no fix available)"
                warnings.append(
                    f"Python advisory with no available fix: {name}=={version} {vuln_id}"
                )
            rows.append((name, version, vuln_id, fix_text, status))

    print("Package | Version | Advisory | Fix | Status")
    print("--- | --- | --- | --- | ---")
    if rows:
        for row in rows:
            print(" | ".join(row))
    else:
        print("(none) | - | - | - | OK")

    for message in warnings:
        print(f"::warning::{message}")

    summary_lines = [
        "### Python dependency audit (`pip-audit`)",
        "",
        "| Package | Version | Advisory | Fix | Status |",
        "| --- | --- | --- | --- | --- |",
    ]
    if rows:
        for row in rows:
            summary_lines.append("| " + " | ".join(row) + " |")
    else:
        summary_lines.append("| (none) | - | - | - | OK |")
    if warnings:
        summary_lines.append("")
        summary_lines.extend(f"- Warning: {message}" for message in warnings)
    _append_summary(summary_path, "\n".join(summary_lines))

    return 1 if failed else 0


def evaluate_secrets(report_path: Path, *, summary_path: Path | None = None) -> int:
    report = _load_json(report_path)
    if not isinstance(report, dict) or not isinstance(report.get("results"), dict):
        print("Invalid detect-secrets JSON report: missing 'results' object", file=sys.stderr)
        return 2

    findings: list[tuple[str, str, str, str]] = []
    for filename, items in sorted(report["results"].items()):
        for item in items:
            line = str(item.get("line_number") or "")
            detector = str(item.get("type") or "")
            hashed = str(item.get("hashed_secret") or "")
            digest_ref = f"sha1:{hashed[:12]}" if hashed else "sha1:unknown"
            findings.append((str(filename), line, detector, digest_ref))

    print("File | Line | Type | Digest")
    print("--- | --- | --- | ---")
    if findings:
        for row in findings:
            print(" | ".join(row))
    else:
        print("(none) | - | - | OK")

    summary_lines = [
        "### Secret scan (`detect-secrets`, redacted)",
        "",
        "| File | Line | Type | Digest |",
        "| --- | --- | --- | --- |",
    ]
    if findings:
        for row in findings:
            summary_lines.append("| " + " | ".join(row) + " |")
    else:
        summary_lines.append("| (none) | - | - | OK |")
    _append_summary(summary_path, "\n".join(summary_lines))

    return 1 if findings else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    audit_parser = subparsers.add_parser("pip-audit")
    audit_parser.add_argument("--input", type=Path, required=True)
    audit_parser.add_argument("--exceptions", type=Path, required=True)
    audit_parser.add_argument("--summary", type=Path, default=None)
    audit_parser.add_argument("--today", type=date.fromisoformat, default=None)

    secrets_parser = subparsers.add_parser("secrets")
    secrets_parser.add_argument("--input", type=Path, required=True)
    secrets_parser.add_argument("--summary", type=Path, default=None)

    args = parser.parse_args(argv)
    if args.command == "pip-audit":
        return evaluate_pip_audit(
            args.input,
            args.exceptions,
            summary_path=args.summary,
            today=args.today,
        )
    return evaluate_secrets(args.input, summary_path=args.summary)


if __name__ == "__main__":
    raise SystemExit(main())
