"""The suite `failure` against simulated services: python -m tests.integration.simulated [options of failure.py]

Starts Programarr with Plex, Radarr and Sonarr of tests/fakes on free ports, and runs failure.py against them as the
integration runner does against real ones. It shows that the suite works, not how real services answer.
"""
from __future__ import annotations

import argparse
import logging
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import httpx
import uvicorn

PASSWORD = "simulated"  # pragma: allowlist secret  # of this instance only


def serve(app) -> str:
    """The address of an app that runs in its own thread."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(200):
        if server.started:
            return f"http://127.0.0.1:{port}"
        time.sleep(0.05)
    raise SystemExit("A simulated service did not start")


class Transport(httpx.AsyncBaseTransport):
    """Programarr's requests: to this machine as they are, all others to the simulated services in this process."""

    def __init__(self, router: httpx.AsyncBaseTransport):
        self.router = router
        self.local = httpx.AsyncHTTPTransport()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        chosen = self.local if request.url.host == "127.0.0.1" else self.router
        return await chosen.handle_async_request(request)


def start(folder: Path, used: bool, tmdb: str) -> dict[str, str]:
    """A stack with a few titles; returns the environment of the suite."""
    from app import config, db, http, settings

    config.set_data_dir(folder / "data")
    config.SCHEDULER = False
    config.APP_PASSWORD, config.APP_AUTH = PASSWORD, ""
    config.ensure_dirs()
    db.init(folder / "data" / "programarr.db")
    settings.reset_cache()

    from app.main import app
    from tests.fakes.world import World

    world = World(folder)
    world.fill_lists()
    http.set_transport(Transport(world.router))
    world.plex.add_movie("Guarding Stars", 2026, "1001")
    world.plex.add_movie("The Grinch", 2018, "360920")
    world.plex.add_movie("Heartland", 2026, "1003")
    world.plex.add_show("Lupin", 2021, "96677", "383365", seasons=[1, 2])
    if used:
        world.radarr.exclude(1002, "Steps", 2026)
    if tmdb == "silent":
        del world.router.transports["tmdb.test"]
    env = {
        "PLEX_URL": serve(world.plex.app), "PLEX_TOKEN": world.plex.token,
        "RADARR_URL": serve(world.radarr.app), "RADARR_KEY": world.radarr.key,
        "SONARR_URL": serve(world.sonarr.app), "SONARR_KEY": world.sonarr.key,
        "MEDIA_DIR": str(world.media), "PROGRAMARR_PASSWORD": PASSWORD,
    }
    world.configure(plex_url=env["PLEX_URL"], radarr_url=env["RADARR_URL"], sonarr_url=env["SONARR_URL"],
                    tmdb_key="" if tmdb == "missing" else world.tmdb.key)
    for key, section in world.plex.sections.items():
        db.get().execute("INSERT INTO libraries (key, title, type, enabled) VALUES (?,?,?,1)",
                         (key, section["title"], section["type"]))
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        env["RELAY_URL"] = f"http://127.0.0.1:{probe.getsockname()[1]}"
    env["PROGRAMARR_URL"] = serve(app)
    logging.disable(logging.CRITICAL)  # the app logs every wrong answer, as it should
    return env


def main() -> int:
    parser = argparse.ArgumentParser(description="The suite failure against simulated services. Takes its options too")
    parser.add_argument("--used", action="store_true", help="a stack that looks like one in use: the suite refuses it")
    parser.add_argument("--tmdb", choices=("there", "missing", "silent"), default="there",
                        help="not set up, or without an answer: then there is no mirrored collection or playlist")
    args, options = parser.parse_known_args()
    with tempfile.TemporaryDirectory() as folder:
        env = start(Path(folder), args.used, args.tmdb)
        command = [sys.executable, "-I", Path(__file__).with_name("failure.py"), "--disposable", *options]
        return subprocess.run(command, env={**os.environ, **env}, check=False).returncode


if __name__ == "__main__":
    sys.exit(main())
