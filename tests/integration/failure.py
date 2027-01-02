"""The suite `failure`: Plex, Radarr and Sonarr answer wrongly, and Programarr has to keep what it has.

Only for a disposable stack with synthetic media, like the one the integration runner starts (see AGENTS.md). The suite
deletes the exclusions in Radarr and Sonarr, takes the media folders away and changes Programarr's settings. It refuses
to start without --disposable, and when a service holds more than a test stack would.

    python tests/integration/failure.py --disposable [--report FILE] [--skip TEXT]

It needs nothing but Python. Addresses and keys come from the environment; leave out what the stack does not have:

    PROGRAMARR_URL, PROGRAMARR_PASSWORD   the instance to test, set up with its libraries selected
    PLEX_URL, PLEX_TOKEN                  the services as this script reaches them
    RADARR_URL, RADARR_KEY
    SONARR_URL, SONARR_KEY
    RELAY_URL                             this script as Programarr reaches it, http://127.0.0.1:8799 by default
    MEDIA_DIR                             the folder that holds the media folders of the libraries

Programarr talks to the services through a relay in this script. It passes everything on as it is, and changes one kind
of answer for each case. "Set up again" needs no relay: there the exclusions are deleted in the service itself.

A case that had nothing to lose in this stack counts as skipped. For the mirrored collection and playlist, TMDB has to
be set up and to know at least two of the movies.

Exit status: 0 when every case that could run has passed, 1 when one failed, 2 when the suite did not start.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import struct
import sys
import time
import urllib.error
import urllib.request
import uuid
import zlib
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from http.cookiejar import CookieJar
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from typing import Any
from urllib.parse import urlsplit

EXCLUDED = 8  # exclusions the suite adds to each service, more than Programarr takes for a tidy-up
MAX_TITLES = 200  # a stack with more in its libraries is no test stack
NAME = "Programarr failure suite"
EXCLUSIONS = {"radarr": "/api/v3/exclusions", "sonarr": "/api/v3/importlistexclusion"}
Change = Callable[[Any], Any]


class Failed(Exception):
    """Something was lost, or a step did not work."""


class Skipped(Exception):
    """The stack lacks what the case needs."""


class Refused(Exception):
    """This is no stack to run the suite on."""


# -- services ---------------------------------------------------------------------------------------------

class Service:
    """One service of the stack over HTTP. Messages name the service and the path, never its address."""

    def __init__(self, name: str, url: str, headers: dict[str, str]):
        self.name = name
        self.url = url.rstrip("/")
        self.headers = {"Accept": "application/json", **headers}
        cookies = urllib.request.HTTPCookieProcessor(CookieJar())
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), cookies)

    def call(self, method: str, path: str, body: Any = None, content_type: str = "application/json") -> Any:
        data = body if body is None or isinstance(body, bytes) else json.dumps(body).encode()
        headers = {**self.headers, "Content-Type": content_type}
        request = urllib.request.Request(self.url + path, data, headers, method=method)
        where = f"{self.name}: {method} {path.partition('?')[0]}"
        try:
            with self.opener.open(request, timeout=120) as response:
                text = response.read()
        except urllib.error.HTTPError as exc:
            raise Failed(f"{where} returned {exc.code} {exc.read(200).decode(errors='replace')}".strip()) from None
        except OSError as exc:
            raise Failed(f"{where}: {exc.__class__.__name__}") from None
        try:
            return json.loads(text) if text.strip() else None
        except ValueError:
            return text

    def get(self, path: str) -> Any:
        return self.call("GET", path)


class Programarr(Service):
    def __init__(self, url: str, password: str):
        super().__init__("Programarr", url, {"X-Programarr": "1"})
        state = self.get("/api/auth/state")
        if state["password_required"] and not state["signed_in"]:
            self.call("POST", "/api/auth/login", {"password": password})

    def job(self, path: str, body: Any = None) -> dict:
        """Start a job and wait for its end. A case decides itself what a failed job means."""
        number = self.call("POST", path, body)["job"]
        ends = time.monotonic() + 300
        while time.monotonic() < ends:
            job = self.get(f"/api/jobs/{number}")
            if job["finished_at"]:
                return job
            time.sleep(0.02)
        raise Failed(f"Programarr: the job of {path} did not end")

    def must(self, path: str, body: Any = None) -> None:
        job = self.job(path, body)
        result = job["result"] or {}
        if job["status"] != "done" or result.get("outcome") == "error" or result.get("failed"):
            raise Failed(f"Programarr: {path}: {result.get('message') or job['message'] or job['status']}")


# -- the relay ----------------------------------------------------------------------------------------------

@dataclass
class Fault:
    """A wrong answer: for which requests, and what becomes of the JSON. Without a change the answer stops halfway."""
    service: str
    path: str
    change: Change | None
    seen: int = 0


class Relay(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, url: str, targets: dict[str, str]):
        parts = urlsplit(url)
        local = parts.hostname in ("127.0.0.1", "localhost")
        super().__init__(("127.0.0.1" if local else "0.0.0.0", parts.port or 8799), Handler)  # noqa: S104 - containers
        self.url, self.targets = url.rstrip("/"), targets
        self.fault: Fault | None = None
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        Thread(target=self.serve_forever, daemon=True).start()

    @contextlib.contextmanager
    def wrong(self, service: str, path: str, change: Change | None) -> Iterator[None]:
        self.fault = Fault(service, path, change)
        try:
            yield
            if not self.fault.seen:
                raise Failed(f"Programarr did not ask {service.title()} for {path}")
        finally:
            self.fault = None


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    wbufsize = 65536  # header and body go out together, without the pause between two small packets
    server: Relay

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - the name in the standard library
        pass

    def _pass_on(self) -> None:
        name, _, rest = self.path.lstrip("/").partition("/")
        target = self.server.targets.get(name)
        if target is None:
            return self.send_error(404)
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)) or None
        headers = {key: value for key, value in self.headers.items()
                   if key.lower() not in ("host", "connection", "accept-encoding", "content-length")}
        request = urllib.request.Request(f"{target}/{rest}", body, headers, method=self.command)
        try:
            response = self.server.opener.open(request, timeout=120)
        except urllib.error.HTTPError as exc:
            response = exc
        except OSError:
            return self.send_error(502)
        with response:
            status, kind, answer = response.status, response.headers.get("Content-Type"), response.read()
        fault, end = self.server.fault, None
        if fault and self.command == "GET" and status == 200 and name == fault.service \
                and re.fullmatch(fault.path, "/" + rest.partition("?")[0]):
            fault.seen += 1
            if fault.change:
                answer = json.dumps(fault.change(json.loads(answer))).encode()
            else:
                end = len(answer) // 2
        self.send_response(status)
        self.send_header("Content-Type", kind or "application/octet-stream")
        self.send_header("Content-Length", str(len(answer)))
        self.end_headers()
        self.wfile.write(answer[:end])
        self.close_connection = self.close_connection or end is not None

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = _pass_on  # noqa: N815 - names of the standard library


def plex_list(keep: Callable[[list], list]) -> Change:
    """Another list in Plex' answer, with the sizes that belong to it."""
    def change(answer: dict) -> dict:
        box = answer["MediaContainer"]
        name = next((key for key in ("Metadata", "Directory", "Hub") if key in box), "Metadata")
        rows = keep(box.get(name) or [])
        total = {"totalSize": len(rows)} if "totalSize" in box else {}
        return {"MediaContainer": {**box, "size": len(rows), **total, name: rows}}
    return change


def part_of_a_page(answer: dict | list) -> dict | list:
    """Half of Radarr's or Sonarr's list. What they say about its length stays."""
    if isinstance(answer, list):
        return answer[: len(answer) // 2]
    first = answer["records"][: int(answer["totalRecords"]) // 2] if answer.get("page", 1) == 1 else []
    return {**answer, "records": first}


def another_list(_: dict) -> dict:
    return {"MediaContainer": {"size": 1, "Setting": [{"id": "FriendlyName"}]}}


NOTHING, ONE, ANOTHER_LIST = plex_list(lambda rows: []), plex_list(lambda rows: rows[:1]), another_list


# -- the suite ------------------------------------------------------------------------------------------------

def png(width: int = 600, height: int = 900) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    rows = b"".join(b"\0" + bytes((40, 60, row % 256)) * width for row in range(height))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


class Suite:
    def __init__(self) -> None:
        def service(name: str, key: str, header: str) -> Service | None:
            url = os.environ.get(f"{name.upper()}_URL")
            return Service(name.title(), url, {header: os.environ.get(key, "")}) if url else None

        if not os.environ.get("PROGRAMARR_URL") or not os.environ.get("PLEX_URL"):
            raise Refused("PROGRAMARR_URL and PLEX_URL are missing")
        self.app = Programarr(os.environ["PROGRAMARR_URL"], os.environ.get("PROGRAMARR_PASSWORD", ""))
        self.plex = service("plex", "PLEX_TOKEN", "X-Plex-Token")
        arrs = {name: service(name, f"{name.upper()}_KEY", "X-Api-Key") for name in EXCLUSIONS}
        self.arrs = {name: found for name, found in arrs.items() if found}
        self.media = Path(os.environ["MEDIA_DIR"]) if os.environ.get("MEDIA_DIR") else None
        self.libraries: list[dict] = []
        self.posters: list[str] = []  # titles that get a poster
        self.flow = 0
        self.before: dict[str, Any] = {}
        values = self.app.get("/api/settings")["values"]
        self.addresses = {f"{name}_url": values[f"{name}_url"] for name in ("plex", *self.arrs)}  # as they were

    def refuse_a_real_stack(self) -> None:
        for name, arr in self.arrs.items():
            titles = len(arr.get("/api/v3/movie" if name == "radarr" else "/api/v3/series"))
            if titles > MAX_TITLES or arr.get(EXCLUSIONS[name]):
                raise Refused(f"{arr.name} has {titles} titles or exclusions of its own, this is no fresh stack")
        if self.app.get("/api/library")["total"] > MAX_TITLES or self.app.get("/api/exclusions")["rows"]:
            raise Refused("Programarr knows too many titles or has exclusions, this is no fresh stack")

    # -- preparing --------------------------------------------------------------------------------------

    def connect(self, url: str | None) -> None:
        """Programarr reaches the services through the relay, or again as before (None)."""
        addresses = {f"{name}_url": f"{url}/{name}" for name in ("plex", *self.arrs)} if url else self.addresses
        keys = {"plex_token": self.plex.headers["X-Plex-Token"],
                **{f"{name}_key": arr.headers["X-Api-Key"] for name, arr in self.arrs.items()}}
        self.app.call("POST", "/api/settings", {**addresses, **keys})  # a new address needs its key again

    def prepare(self) -> None:
        """Exclusions in both services, posters, an order for the Home screen, a mirrored collection and playlist."""
        self.libraries = [lib for lib in self.app.call("POST", "/api/libraries/refresh")["libraries"] if lib["enabled"]]
        if not self.libraries:
            raise Refused("No library is selected in Programarr")
        self.app.must("/api/sync")
        for name, arr in self.arrs.items():
            for number in range(9_000_001, 9_000_001 + EXCLUDED):  # IDs without a title on TMDB and TVDB
                movie = {"tmdbId": number, "movieTitle": f"Failure suite {number}", "movieYear": 2000}
                show = {"tvdbId": number, "title": f"Failure suite {number}"}
                arr.call("POST", EXCLUSIONS[name], movie if name == "radarr" else show)
        if self.arrs:
            self.app.must("/api/exclusions/sync")
        for lib in self.libraries:
            cards = self.app.get(f"/api/library?library_key={lib['key']}")["cards"]
            if cards:
                self._poster(cards[0])
            view = self.app.get(f"/api/home/{lib['key']}")
            order = [row["entry"] for row in view["rows"]][::-1]
            if order:
                self.app.call("PUT", f"/api/home/{lib['key']}", {"order": order, "pinned": order[:1], "rotation": None})
        self._mirrors()
        self.app.must("/api/sync")
        self.before = self.state()
        for name, excluded in self.before["exclusions"].items():
            if len(excluded) != EXCLUDED:
                raise Failed(f"Programarr took over {len(excluded)} of {EXCLUDED} exclusions from {name.title()}")

    def _poster(self, card: dict) -> None:
        edge = uuid.uuid4().hex
        form = (f'--{edge}\r\nContent-Disposition: form-data; name="file"; filename="poster.png"\r\n'
                f"Content-Type: image/png\r\n\r\n").encode() + png() + f"\r\n--{edge}--\r\n".encode()
        image = self.app.call("POST", f"/api/upload?kind={card['type']}", form, f"multipart/form-data; boundary={edge}")
        slots = self.app.get(f"/api/items/{card['key']}")["slots"]
        own = next(slot["id"] for slot in slots if slot["kind"] != "season")
        self.app.must(f"/api/items/{card['key']}/apply", {"slot": own, "token": image["token"]})
        self.posters.append(card["key"])

    def _mirrors(self) -> None:
        """A flow from a movie library into a collection and a playlist. Without TMDB there is neither."""
        lib = next((lib for lib in self.libraries if lib["type"] == "movie"), None)
        if lib is None:
            return
        key = lib["key"]
        nodes = [
            {"id": "in", "type": "plex_library", "config": {"library": key}},
            {"id": "collection", "type": "collection", "config": {"library": key, "name": NAME, "sync_mode": "mirror"}},
            {"id": "playlist", "type": "playlist", "config": {"library_keys": [key], "name": NAME, "mode": "mirror"}},
        ]
        edges = [{"source": "in", "port": "out", "target": target} for target in ("collection", "playlist")]
        graph = {"nodes": nodes, "edges": edges}
        flow = self.app.call("POST", "/api/flows", {"name": NAME, "graph": graph})["id"]
        with contextlib.suppress(Failed):  # TMDB is not set up
            self.app.call("PUT", f"/api/flows/{flow}", {"dry_run": False})
            self.app.job(f"/api/flows/{flow}/run")
            self.flow = flow

    # -- looking ------------------------------------------------------------------------------------------

    def in_plex(self) -> dict[str, list[str]]:
        """The members of the mirrored collection and playlist, asked from Plex itself."""
        def rows(path: str) -> list[dict]:
            return self.plex.get(path)["MediaContainer"].get("Metadata") or []

        lists = [("collection", f"/library/sections/{lib['key']}/collections", "/library/collections/{}/children")
                 for lib in self.libraries]
        found: dict[str, list[str]] = {}
        for kind, listing, members in [*lists, ("playlist", "/playlists", "/playlists/{}/items")] if self.flow else []:
            for row in rows(listing):
                if row["title"] == NAME:
                    found[kind] = sorted(item["title"] for item in rows(members.format(row["ratingKey"])))
        return found

    def files(self) -> dict[str, int] | None:
        """The poster files below MEDIA_DIR with their checksums."""
        if self.media is None:
            return None
        return {str(path.relative_to(self.media)): zlib.crc32(path.read_bytes())
                for path in sorted(self.media.rglob("*")) if path.suffix.lower() in (".jpg", ".jpeg", ".png")}

    def kept(self) -> dict[str, Any]:
        """What stays the same even while an answer is wrong."""
        rows = self.app.get("/api/exclusions")["rows"]
        libraries = self.app.get("/api/settings")["libraries"]
        return {
            "selected libraries": sorted(lib["title"] for lib in libraries if lib["enabled"]),
            "exclusions": {name: sorted(row["title"] for row in rows if row["service"] == name) for name in self.arrs},
            "mirrors in Plex": self.in_plex(),
            "poster files": self.files(),
        }

    def state(self) -> dict[str, Any]:
        """All of it, as it is once the services answer correctly."""
        first = self.app.get("/api/library")
        pages = [first, *(self.app.get(f"/api/library?page={number}") for number in range(2, first["pages"] + 1))]
        slots = [slot for key in self.posters for slot in self.app.get(f"/api/items/{key}")["slots"]]
        views = [self.app.get(f"/api/home/{lib['key']}") for lib in self.libraries]
        return {
            **self.kept(),
            "titles": sorted(card["title"] for page in pages for card in page["cards"]),
            "posters": {slot["id"]: [slot["file"], slot["source"], slot["mode"]] for slot in slots},
            "Home order": {view["title"]: [f"{row['entry']}{' (pinned)' if row['pinned'] else ''}"
                                           for row in view["rows"] if row["listed"]] for view in views},
        }

    def compare(self, now: dict[str, Any], when: str) -> None:
        changes = [change for name, value in now.items() for change in differences(name, self.before[name], value)]
        if changes:
            raise Failed(f"{when}: {'; '.join(changes)}")

    def sync(self) -> None:
        """Everything Programarr does by itself. With a wrong answer a job may fail, that is as it should be."""
        for path in ("/api/sync", *([f"/api/flows/{self.flow}/run"] if self.flow else []),
                     *(["/api/exclusions/sync"] if self.arrs else []),
                     *(f"/api/items/{key}/rescan" for key in self.posters)):
            self.app.job(path)

    def check_afterwards(self) -> None:
        self.sync()
        self.compare(self.state(), "afterwards")

    def need_mirrors(self) -> None:
        """At the end of a case about them: one that was not there, or had one title only, could lose nothing."""
        mirrors = self.before["mirrors in Plex"]
        if missing := [kind for kind in ("collection", "playlist") if len(mirrors.get(kind, [])) < 2]:
            raise Skipped(f"no mirrored {' or '.join(missing)} with two titles to lose (is TMDB set up?), "
                          "the rest was kept")

    def go_on(self) -> None:
        """After a failed case: what can come back does, and what is left is the start for the next case."""
        enabled = {"enabled": [lib["key"] for lib in self.libraries]}
        for step in (lambda: self.app.call("POST", "/api/libraries", enabled), self.sync,
                     lambda: self.before.update(self.state())):
            with contextlib.suppress(Failed):
                step()


def differences(name: str, before: Any, now: Any) -> list[str]:
    """What is missing and what is new, in a few words."""
    if before == now:
        return []
    if isinstance(before, dict) and isinstance(now, dict):
        return [change for key in {**before, **now}
                for change in differences(f"{name}, {key}", before.get(key), now.get(key))]
    if isinstance(before, list) and isinstance(now, list):
        lost, new = ([str(entry) for entry in one if entry not in other]
                     for one, other in ((before, now), (now, before)))
        parts = [f"{len(found)} {word} ({', '.join(found[:3])}{', …' if len(found) > 3 else ''})"
                 for word, found in (("lost", lost), ("new", new)) if found]
        return [f"{name}: {' and '.join(parts) or 'another order'}"]
    return [f"{name}: {'gone' if now is None else 'new' if before is None else 'changed'}"]


# -- the cases ------------------------------------------------------------------------------------------------

def plex_listing(change: Change | None) -> Callable[[Suite, Relay], None]:
    def run(suite: Suite, relay: Relay) -> None:
        with relay.wrong("plex", r"/library/sections/\d+/all", change):
            suite.sync()
            suite.compare(suite.kept(), "while the answer was wrong")
        suite.check_afterwards()
        suite.need_mirrors()
    return run


def plex_libraries(change: Change | None) -> Callable[[Suite, Relay], None]:
    def run(suite: Suite, relay: Relay) -> None:
        with relay.wrong("plex", r"/library/sections", change), contextlib.suppress(Failed):  # an error is right here
            suite.app.call("POST", "/api/libraries/refresh")
        suite.compare(suite.kept(), "after the wrong answer")
        suite.check_afterwards()
    return run


def plex_rows(suite: Suite, relay: Relay) -> None:
    if all(len(rows) < 2 for rows in suite.before["Home order"].values()):
        raise Skipped("Plex has no library with two rows for Home")
    with relay.wrong("plex", r"/hubs/sections/\d+/manage", ONE):
        for lib in suite.libraries:
            with contextlib.suppress(Failed):
                suite.app.call("PUT", f"/api/home/{lib['key']}/order", {"order": []})
    suite.check_afterwards()


def exclusions(name: str, change: Change | None) -> Callable[[Suite, Relay], None]:
    def run(suite: Suite, relay: Relay) -> None:
        if name not in suite.arrs:
            raise Skipped(f"no {name.title()} in this stack")
        with relay.wrong(name, EXCLUSIONS[name] + r"(/paged)?", change):
            suite.app.job("/api/exclusions/sync")
            suite.compare(suite.kept(), "while the answer was wrong")
        suite.check_afterwards()
    return run


def set_up_again(name: str) -> Callable[[Suite, Relay], None]:
    """Its exclusions are gone for real. Programarr keeps them, and brings them back when the user says so."""
    def run(suite: Suite, _: Relay) -> None:
        if name not in suite.arrs:
            raise Skipped(f"no {name.title()} in this stack")
        arr = suite.arrs[name]
        for row in arr.get(EXCLUSIONS[name]):
            arr.call("DELETE", f"{EXCLUSIONS[name]}/{row['id']}")
        suite.sync()
        suite.compare(suite.kept(), "after the next sync")
        if arr.get(EXCLUSIONS[name]):
            raise Failed(f"Programarr wrote to {arr.name} without being asked")
        missing = [row["external_id"] for row in suite.app.get("/api/exclusions")["rows"]
                   if row["service"] == name and row.get("missing")]
        suite.app.must(f"/api/exclusions/missing/{name}", {"action": "restore", "external_ids": missing})
        if len(arr.get(EXCLUSIONS[name])) != EXCLUDED:
            raise Failed(f"{arr.name} did not get its exclusions back")
        suite.check_afterwards()
    return run


def media_away(suite: Suite, _: Relay) -> None:
    """The share is not mounted: the folders are there, but empty."""
    if not suite.before["poster files"]:
        raise Skipped("MEDIA_DIR is not set, or there is no poster below it")
    folders = [path for path in suite.media.iterdir() if path.is_dir() and not path.name.startswith(".")]
    away = [(path, path.with_name(f".{path.name}-away")) for path in folders]
    for path, hidden in away:
        path.rename(hidden)
        path.mkdir()
    try:
        suite.sync()
        written = [path.name for folder in folders for path in folder.rglob("*")]
    finally:
        for path, hidden in away:
            for left in sorted(path.rglob("*"), reverse=True):  # what Programarr should not have written
                left.rmdir() if left.is_dir() else left.unlink()
            path.rmdir()
            hidden.rename(path)
    if written:
        raise Failed(f"written into the empty folders: {', '.join(written[:5])}")
    suite.check_afterwards()
    suite.need_mirrors()


CASES: dict[str, Callable[[Suite, Relay], None]] = {
    "right answers": lambda suite, _: suite.check_afterwards(),
    "Plex lists no titles": plex_listing(NOTHING),
    "Plex lists one title": plex_listing(ONE),
    "Plex stops halfway through its titles": plex_listing(None),
    "Plex sends something else than its titles": plex_listing(ANOTHER_LIST),
    "Plex lists no libraries": plex_libraries(NOTHING),
    "Plex stops halfway through its libraries": plex_libraries(None),
    "Plex sends something else than its libraries": plex_libraries(ANOTHER_LIST),
    "Plex lists one row for Home": plex_rows,
}
for _name in EXCLUSIONS:
    _title = _name.title()
    CASES |= {
        f"{_title} sends part of its exclusions": exclusions(_name, part_of_a_page),
        f"{_title} stops halfway through its exclusions": exclusions(_name, None),
        f"{_title} sends something else than its exclusions": exclusions(_name, lambda _: {"status": "ok"}),
        f"{_title} is set up again, its exclusions are gone": set_up_again(_name),
    }
CASES["the media folders are empty"] = media_away


def main() -> int:
    parser = argparse.ArgumentParser(description="Wrong answers of Plex, Radarr and Sonarr, on a disposable stack only")
    parser.add_argument("--disposable", action="store_true", help="this stack may be changed and thrown away")
    parser.add_argument("--skip", action="append", default=[], metavar="TEXT", help="leave out cases with this text")
    parser.add_argument("--report", type=Path, metavar="FILE", help="write the result as JSON")
    args = parser.parse_args()
    results: list[dict[str, str]] = []
    try:
        if not args.disposable:
            raise Refused("This suite deletes exclusions and moves media folders. Use --disposable on a test stack.")
        suite = Suite()
        suite.refuse_a_real_stack()
        targets = {name: found.url for name, found in {"plex": suite.plex, **suite.arrs}.items()}
        relay = Relay(os.environ.get("RELAY_URL") or "http://127.0.0.1:8799", targets)
        suite.connect(relay.url)
        suite.prepare()
    except (Refused, Failed, OSError) as exc:
        print(f"did not start: {re.sub(r'https?://[^ /)]+', '<address>', str(exc))}")
        return 2
    for name, run in CASES.items():
        if any(text.lower() in name.lower() for text in args.skip):
            outcome, detail = "skipped", "left out with --skip"
        else:
            try:
                run(suite, relay)
                outcome, detail = "passed", ""
            except Skipped as exc:
                outcome, detail = "skipped", str(exc)
            except Failed as exc:
                outcome, detail = "FAILED", re.sub(r"https?://[^\s/)]+", "<address>", str(exc))
                suite.go_on()
        results.append({"case": name, "outcome": outcome, "detail": detail})
        print(f"{outcome:8}{name}{f': {detail}' if detail else ''}", flush=True)
    with contextlib.suppress(Failed):
        suite.connect(None)
    passed = all(row["outcome"] != "FAILED" for row in results)
    if args.report:
        args.report.write_text(json.dumps({"passed": passed, "cases": results}, indent=2), encoding="utf-8")
    count = Counter(row["outcome"] for row in results)
    skipped = f", {count['skipped']} skipped" if count["skipped"] else ""
    print(f"{count['passed']} of {len(results)} cases passed{skipped}")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
