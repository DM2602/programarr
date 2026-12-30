"""Print or verify the API's OpenAPI document: python -m app.openapi > frontend/openapi.json

The web app generates its TypeScript types from that file (npm run types).
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import sys
import tempfile
from pathlib import Path

DEFAULT_SCHEMA_PATH = Path("frontend/openapi.json")


def _restore_env(values: dict[str, str | None]) -> None:
    for key, value in values.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


def schema() -> dict:
    """Build the FastAPI app and return its OpenAPI document without leaving temporary state behind."""
    previous_env = {
        "PROGRAMARR_DATA_DIR": os.environ.get("PROGRAMARR_DATA_DIR"),
        "PROGRAMARR_SCHEDULER": os.environ.get("PROGRAMARR_SCHEDULER"),
    }
    with contextlib.ExitStack() as stack:
        temp_dir: str | None = None
        if not previous_env["PROGRAMARR_DATA_DIR"]:
            temp_dir = stack.enter_context(tempfile.TemporaryDirectory(prefix="programarr-openapi-"))
            os.environ["PROGRAMARR_DATA_DIR"] = temp_dir
        stack.callback(_restore_env, previous_env)
        if not previous_env["PROGRAMARR_SCHEDULER"]:
            os.environ["PROGRAMARR_SCHEDULER"] = "0"
        if temp_dir is not None and (config_mod := sys.modules.get("app.config")) is not None:
            previous_data_dir = config_mod.DATA_DIR
            config_mod.set_data_dir(Path(temp_dir))
            stack.callback(config_mod.set_data_dir, previous_data_dir)
        # Building the app touches the data folder (session key); keep that out of the real one.
        from .main import create_app

        return create_app().openapi()


def check(path: Path = DEFAULT_SCHEMA_PATH) -> bool:
    """Return True when the committed OpenAPI JSON matches the current FastAPI routes."""
    committed = json.loads(path.read_text(encoding="utf-8"))
    return schema() == committed


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Print or verify the Programarr OpenAPI schema.")
    parser.add_argument(
        "--check",
        nargs="?",
        const=DEFAULT_SCHEMA_PATH,
        default=None,
        type=Path,
        metavar="PATH",
        help="Verify that PATH matches the generated schema (default: frontend/openapi.json).",
    )
    args = parser.parse_args(argv)
    if args.check is not None:
        if not check(args.check):
            sys.stderr.write(
                f"{args.check} is out of date with FastAPI routes. "
                "Run: python -m app.openapi > frontend/openapi.json && npm --prefix frontend run types\n"
            )
            raise SystemExit(1)
        return
    json.dump(schema(), sys.stdout, indent=2, ensure_ascii=False)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
