"""A small Plex Media Server: libraries, items, seasons, posters, locks, refresh and collections.

Refresh uses Plex's naming rules to check that Programarr writes poster files where Plex expects them.
"""
from __future__ import annotations

import hashlib
import random
import re
import time
import unicodedata
import uuid
from pathlib import Path
from urllib.parse import quote, unquote

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from .images import poster_for
from .playlists import Playlists

EXTS = (".jpg", ".jpeg", ".png", ".tbn")


def _part(number: int, file: str, audio=("eng",), subtitles=(), size: int = 4_000_000_000) -> dict:
    """A file with its streams, each a three-letter code, Plex' own attributes, or None without a language. Of a file
    it has not analyzed (audio=None) Plex knows no streams."""
    tracks = [(kind, track) for kind, streams in ((2, audio or ()), (3, subtitles)) for track in streams]
    streams = [{"id": number * 100, "streamType": 1}, *(
        {"id": number * 100 + index, "streamType": kind,
         **({"languageCode": track} if isinstance(track, str) else track or {})}
        for index, (kind, track) in enumerate(tracks, 1))]
    return {"id": number, "key": f"/library/parts/{number}/1700000000/file.mkv", "size": size, "file": file,
            "Stream": [] if audio is None else streams}


class FakePlex:
    def __init__(self, media_root: Path, plex_root: str = "/data/media", token: str = "plex-token"):
        self.media_root = Path(media_root)
        self.plex_root = plex_root.rstrip("/")
        self.token = token
        self.sections = {
            "1": {"title": "Filme", "type": "movie", "path": f"{self.plex_root}/movies", "agent": "tv.plex.agents.movie"},
            "2": {"title": "Serien", "type": "show", "path": f"{self.plex_root}/tv", "agent": "tv.plex.agents.series"},
        }
        self.items: dict[str, dict] = {}
        self.seasons: dict[str, dict] = {}
        self.episodes: dict[str, dict] = {}
        self.next_key = 1000
        self.next_file = 5000
        self.refreshes: list[str] = []
        self.unlocks: list[str] = []
        self.selects: list[tuple[str, str]] = []
        self.collections: dict[str, dict] = {}
        self.collection_calls: list[str] = []  # writes to collections, e.g. "move 1001 after 1002"
        # Manage Recommendations: Plex' own rows per library and the order of all rows (as Plex sets it up:
        # every row under Recommended, only Recently Added on Home). Continue Watching is not among them.
        self.builtin_hubs: dict[str, dict] = {}
        self.hub_order: dict[str, list[str]] = {"1": [], "2": []}
        for section, rows in (("1", [("movie.recentlyreleased", "Recently Released Movies"),
                                     ("movie.recentlyadded", "Recently Added Movies"),
                                     ("movie.genre", "Top Movies in (Genre)"),
                                     ("movie.by.actor.or.director", "Movies by Actor or Director")]),
                              ("2", [("tv.recentlyadded", "Recently Added TV"), ("tv.recentlyaired", "Recently Aired"),
                                     ("tv.startwatching", "Start Watching")])):
            for identifier, title in rows:
                home = identifier.endswith("recentlyadded")
                self.builtin_hubs[identifier] = {"section": section, "title": title, "promotedToRecommended": True,
                                                 "promotedToOwnHome": home, "promotedToSharedHome": home}
                self.hub_order[section].append(identifier)
        self.hub_calls: list[str] = []  # e.g. "move custom.collection.1.1005 after movie.recentlyadded"
        self.transcode_composites = True  # False: the photo transcoder fails for composites
        self.up = True
        self.broken: dict[str, int] = {}  # "GET /library/sections/2" -> status for requests starting so
        self.cut_off: dict[str, int] = {}  # section -> its listing fails from this entry on
        self.pages: list[tuple[str, int, int]] = []  # listings asked for: section, first entry, size
        self.tags: dict[str, tuple[str, str]] = {}  # id -> kind (actor, director, label) and name
        self.by_tag: list[str] = []  # movies asked for by one of them, e.g. "actor=3"
        self.refused: set[str] = set()  # those of these filters that Plex answers with an error
        self.ignored: set[str] = set()  # and those it does not know: it lists everything
        self.details: list[list[str]] = []  # items asked for by key, those of one request together
        self.streams = True  # False: it leaves them out everywhere
        self.read_local_on_refresh = True
        self.video_filters = {"resolution", "hdr", "dovi"}  # without "dovi": a Plex before 1.41.6
        self.episode_prefix: bool | None = None  # True/False: episodes filtered only with/without "episode."
        self.account = "owner"
        self.version = "1.42.0"
        self.smart_queries: list[str] = []
        self.omit_total_size = False
        self.smart_create_mode = "ok"  # ok | unsupported | static_fallback | content_mismatch | drop_create_response
        self.smart_update_mode = "ok"  # ok | unsupported | content_mismatch
        self.smart_hub_supported = True
        # ok | missing (a Plex without the setting) | refused | ignored (answers, but keeps the value) | drop_response
        # | unreadable (the settings cannot be read) | reset (a new rule puts it back to the server's account)
        self.viewer_filter_mode = "ok"
        self.viewers: dict[str, dict] = {}  # other accounts by token: name and plays, the number per item key
        self.asked_by: list[str] = []  # the account behind each request
        self._random_seq = 0
        (self.media_root / "movies").mkdir(parents=True, exist_ok=True)
        (self.media_root / "tv").mkdir(parents=True, exist_ok=True)
        self.playlists = Playlists(self)
        self.app = self._make_app()
        self.playlists.routes(self.app)

    # -- building the library -------------------------------------------------
    def _key(self) -> str:
        self.next_key += 1
        return str(self.next_key)

    def local(self, plex_path: str) -> Path:
        return self.media_root / plex_path[len(self.plex_root) + 1:]

    def add_movie_library(self, key: str, title: str, folder: str) -> None:
        self.sections[key] = {"title": title, "type": "movie", "path": f"{self.plex_root}/{folder}",
                              "agent": "tv.plex.agents.movie"}
        self.hub_order[key] = []

    def add_movie(self, title: str, year: int, tmdb: str | None, imdb: str | None = None,
                  folder: str | None = None, file_name: str | None = None, collection: str | None = None,
                  section: str = "1") -> str:
        key = self._key()
        folder = folder or f"{title} ({year})".replace(":", "")
        file_name = file_name or f"{title} ({year}).mkv".replace(":", "")
        plex_file = f"{self.sections[section]['path']}/{folder}/{file_name}"
        path = self.local(plex_file)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"video")
        guids = [{"id": f"tmdb://{tmdb}"}] if tmdb else []
        if imdb:
            guids.append({"id": f"imdb://{imdb}"})
        now = int(time.time())
        self.items[key] = {
            "ratingKey": key, "type": "movie", "title": title, "year": year, "section": section,
            "guids": guids, "file": plex_file, "addedAt": now, "updatedAt": now, "locked": set(),
            "agent_poster": f"https://tmdb-images.test/agent/{key}.jpg", "selected": "agent", "local": None,
            "video": {"resolution": "1080", "hdr": False, "dovi": False},
        }
        return key

    def add_viewer(self, name: str, *watched: str) -> str:
        """Another account that may open the libraries, with its own watched movies. Returns its token."""
        token = f"{name}-token"
        self.viewers[token] = {"name": name, "plays": dict.fromkeys(watched, 1)}
        return token

    @staticmethod
    def _plays(item: dict, viewer: dict | None) -> int | None:
        """How often an account played a movie: another viewer, or the server's own without one."""
        return item.get("viewCount") if viewer is None else viewer["plays"].get(item["ratingKey"])

    def set_movie(self, key: str, **values) -> None:
        """Plex' attributes duration (milliseconds), addedAt, viewCount and lastViewedAt, the last two for the
        token's account. Plex lists none of them without a value: None takes one away."""
        assert set(values) <= {"duration", "addedAt", "updatedAt", "viewCount", "lastViewedAt", "studio"}, values
        self.items[key].update(values)

    def set_versions(self, key: str, *versions: dict) -> None:
        """New files for a movie, one version each: "resolution" as Plex names it, "audio", "subtitles" and "size" of
        its file, see _part. "parts" has these for several files that play one after the other."""
        file = self.items[key]["file"]
        media = []
        for version in versions:
            values = {"resolution": "1080", **version}
            resolution, parts = values.pop("resolution"), []
            for part in values.pop("parts", [values]):
                self.next_file += 1
                parts.append(_part(self.next_file, file, **part))
                file = f"{self.items[key]['file'].removesuffix('.mkv')} - {self.next_file}.mkv"
            media.append({"id": self.next_file, **({"videoResolution": resolution} if resolution else {}), "Part": parts})
        self.items[key]["versions"] = media

    def add_tag(self, kind: str, name: str) -> str:
        """A new actor, director or label. Each has an id of its own, also two people of the same name."""
        key = str(900 + len(self.tags))
        self.tags[key] = (kind, name)
        return key

    def tag(self, kind: str, name: str) -> str:
        return next((key for key, tag in self.tags.items() if tag == (kind, name)), None) or self.add_tag(kind, name)

    def set_tags(self, key: str, **kinds: list[str]) -> None:
        """The actors of a movie in billing order, its directors and labels, by name or id."""
        assert set(kinds) <= {"actor", "director", "label"}, kinds
        self.items[key].setdefault("tags", {}).update({
            kind: [value if value in self.tags else self.tag(kind, value) for value in values]
            for kind, values in kinds.items()})

    def set_genres(self, key: str, *genres: str) -> None:
        """Assign genres to a movie (each gets a stable tag id under kind 'genre')."""
        self.items[key].setdefault("tags", {})["genre"] = [
            value if value in self.tags else self.tag("genre", value) for value in genres
        ]

    def set_video(self, key: str, resolution: str | None = None, hdr: bool | None = None,
                  dovi: bool | None = None) -> None:
        """Video details of a movie, or of every episode of a show."""
        targets = [self.items[key]] if self.items.get(key, {}).get("type") == "movie" else \
            [e for e in self.episodes.values() if e["show"] == key] or [self.episodes[key]]
        for target in targets:
            video = target["video"]
            for name, value in (("resolution", resolution), ("hdr", hdr), ("dovi", dovi)):
                if value is not None:
                    video[name] = value

    def add_show(self, title: str, year: int, tmdb: str | None, tvdb: str | None = None,
                 seasons: list[int] = (1, 2), season_dir: str = "Season {n:02d}", folder: str | None = None) -> str:
        key = self._key()
        folder = folder or f"{title} ({year})".replace(":", "")
        location = f"{self.plex_root}/tv/{folder}"
        self.local(location).mkdir(parents=True, exist_ok=True)
        guids = [{"id": f"tmdb://{tmdb}"}] if tmdb else []
        if tvdb:
            guids.append({"id": f"tvdb://{tvdb}"})
        now = int(time.time())
        self.items[key] = {
            "ratingKey": key, "type": "show", "title": title, "year": year, "section": "2", "guids": guids,
            "location": location, "addedAt": now, "updatedAt": now, "locked": set(), "season_dir": season_dir,
            "agent_poster": f"https://tmdb-images.test/agent/{key}.jpg", "selected": "agent", "local": None,
        }
        for number in seasons:
            self.add_season(key, number)
        return key

    def add_season(self, show_key: str, number: int, episodes: int = 2) -> str:
        show = self.items[show_key]
        key = self._key()
        folder_name = show["season_dir"].format(n=number)  # specials in "Season 00", like Sonarr can do
        folder = f"{show['location']}/{folder_name}"
        self.local(folder).mkdir(parents=True, exist_ok=True)
        now = int(time.time())
        self.seasons[key] = {
            "ratingKey": key, "show": show_key, "index": number, "addedAt": now, "locked": set(),
            "agent_poster": f"https://tmdb-images.test/agent/{key}.jpg", "selected": "agent", "local": None,
        }
        for episode in range(1, episodes + 1):
            ep_key = self._key()
            name = show["title"].replace(":", "")
            file = f"{folder}/{name} - S{number:02d}E{episode:02d}.mkv"
            self.local(file).write_bytes(b"video")
            self.episodes[ep_key] = {"ratingKey": ep_key, "show": show_key, "season": key, "parentIndex": number,
                                     "index": episode, "file": file,
                                     "video": {"resolution": "1080", "hdr": False, "dovi": False}}
        show["updatedAt"] = now
        return key

    def upload(self, key: str, data: bytes, lock: bool = True) -> None:
        """A poster uploaded into Plex (as Posteria or Marquee did), selected and locked."""
        obj = self.items.get(key) or self.seasons[key]
        before = self._shown(obj)
        obj["upload"] = data
        obj["selected"] = "upload"
        if lock:
            obj["locked"].add("thumb")
        self._changed(obj, before)

    def choose(self, key: str, which: str = "agent") -> None:
        """Someone picks a poster in Plex (agent, upload or local); Plex locks the field."""
        obj = self.items.get(key) or self.seasons[key]
        before = self._shown(obj)
        obj["selected"] = which
        obj["locked"].add("thumb")
        self._changed(obj, before)

    def _shown(self, obj: dict) -> tuple:
        if obj["selected"] == "local":
            return "local", (obj["local"] or {}).get("sha")
        if obj["selected"] == "upload":
            return "upload", hashlib.sha1(obj.get("upload") or b"").hexdigest()
        return "agent", obj["agent_poster"]

    def _changed(self, obj: dict, before: tuple) -> None:
        """Plex gives the poster a new address when it changes, and the item a new updatedAt."""
        if self._shown(obj) != before:
            obj["thumb_ts"] = obj.get("thumb_ts", 1) + 1
            if "updatedAt" in obj:
                obj["updatedAt"] = max(int(time.time()), obj["updatedAt"] + 1)

    def remove_item(self, key: str) -> None:
        self.items.pop(key, None)
        for collection in self.collections.values():
            if key in collection["items"]:
                collection["items"].remove(key)

    def add_collection(self, section: str, title: str, item_keys: list[str], smart: bool = False,
                       labels: tuple[str, ...] = (), automatic: bool = False,
                       content: str | None = None, smart_query: str | None = None) -> str:
        """A collection made elsewhere: by Kometa or by hand, or by Plex itself from TMDB's movie collections
        (automatic: a plex://collection/ guid and the poster from TMDB)."""
        key = self._key()
        guid = (f"plex://collection/{hashlib.md5(title.encode()).hexdigest()[:24]}" if automatic
                else f"collection://{uuid.uuid4()}")
        agent = poster_for(f"tmdb-{title}", "TMDB") if automatic else None
        self.collections[key] = {"ratingKey": key, "section": section, "title": title, "items": list(item_keys),
                                 "smart": smart, "labels": list(labels), "sort": 0, "hub": None, "viewer_filter": False,
                                 "content": content, "smart_query": smart_query,
                                 "agent_poster": agent, "uploads": [], "selected": "agent", "locked": set(),
                                 "poster": agent, "guid": guid, "thumb_ts": int(time.time()),
                                 "updatedAt": int(time.time())}
        return key

    def _show_collection_poster(self, collection: dict, selected) -> None:
        """Plex shows another poster: a new thumb address."""
        collection["selected"] = selected
        collection["poster"] = (collection["agent_poster"] if selected == "agent"
                                else collection["uploads"][selected])
        collection["thumb_ts"] += 1
        collection["updatedAt"] += 1

    def upload_collection_poster(self, key: str, data: bytes, lock: bool = True) -> None:
        """Someone uploads a poster for a collection in Plex; Plex selects it and locks the field."""
        collection = self.collections[key]
        collection["uploads"].append(data)
        self._show_collection_poster(collection, len(collection["uploads"]) - 1)
        if lock:
            collection["locked"].add("thumb")

    def choose_collection_poster(self, key: str, which="agent") -> None:
        """Someone picks a collection poster in Plex (agent or an upload's index); Plex locks the field."""
        collection = self.collections[key]
        self._show_collection_poster(collection, which)
        collection["locked"].add("thumb")

    def _collection_posters(self, key: str) -> list[dict]:
        collection = self.collections[key]
        result = []
        if collection["agent_poster"] is not None:
            agent = f"metadata://posters/tv.plex.agents.movie_{hashlib.sha1(collection['agent_poster']).hexdigest()}"
            path = f"/library/metadata/{key}/file?url={quote(agent, safe='')}"
            result.append({"key": path, "ratingKey": agent, "thumb": path, "provider": "tmdb",
                           "selected": collection["selected"] == "agent"})
        for index, data in enumerate(collection["uploads"]):
            upload = f"upload://posters/{hashlib.sha1(data).hexdigest()}"
            path = f"/library/metadata/{key}/file?url={quote(upload, safe='')}"
            result.append({"key": path, "ratingKey": upload, "thumb": path, "selected": collection["selected"] == index})
        return result

    def collection_titles(self, key: str) -> list[str]:
        return [self.items[item]["title"] for item in self.collections[key]["items"] if item in self.items]

    def find_collection(self, title: str) -> dict | None:
        return next((c for c in self.collections.values() if c["title"] == title), None)

    def _hub_json(self, section: str, identifier: str) -> dict | None:
        builtin = self.builtin_hubs.get(identifier)
        if builtin is not None:
            flags, title, deletable = builtin, builtin["title"], False
        else:
            collection = self.collections.get(identifier.rsplit(".", 1)[-1])
            if collection is None or collection["hub"] is None:
                return None
            flags, title, deletable = collection["hub"], collection["title"], True
        return {"identifier": identifier, "title": title, "deletable": deletable,
                "promotedToRecommended": bool(flags["promotedToRecommended"]),
                "promotedToOwnHome": bool(flags["promotedToOwnHome"]),
                "promotedToSharedHome": bool(flags["promotedToSharedHome"]),
                "recommendationsVisibility": "all" if flags["promotedToRecommended"] else "none",
                "homeVisibility": ("all" if flags["promotedToOwnHome"] and flags["promotedToSharedHome"]
                                   else "admin" if flags["promotedToOwnHome"]
                                   else "shared" if flags["promotedToSharedHome"] else "none")}

    def hubs(self, section: str) -> list[str]:
        """The titles of the library's rows in Manage Recommendations, in order."""
        return [self._hub_json(section, identifier)["title"] for identifier in self.hub_order[section]]

    def hub_flags(self, section: str, title: str) -> tuple[bool, bool, bool]:
        hub = next(h for h in (self._hub_json(section, i) for i in self.hub_order[section]) if h["title"] == title)
        return hub["promotedToRecommended"], hub["promotedToOwnHome"], hub["promotedToSharedHome"]

    def _smart_items(self, collection: dict, viewer: dict | None) -> list[dict]:
        """What an account finds in a smart collection: by its own plays only if the collection is set to that."""
        return self._eval_smart(collection["section"], collection["smart_query"],
                                viewer if collection["viewer_filter"] else None)

    def _collection_prefs(self, collection: dict) -> list[dict]:
        """The advanced settings of a collection, each with the values it can have."""
        rows = [{"id": "collectionSort", "type": "int", "default": "0", "value": str(collection["sort"]),
                 "enumValues": "0:Release date|1:Alphabetical|2:Custom"}]
        if collection["smart"] and self.viewer_filter_mode != "missing":
            rows.append({"id": "collectionFilterBasedOnUser", "type": "int", "default": "0",
                         "value": str(int(collection["viewer_filter"])),
                         "enumValues": "0:Always the server admin user|1:User currently viewing the content"})
        return rows

    def _collection_json(self, collection: dict, viewer: dict | None = None) -> dict:
        section = self.sections[collection["section"]]
        thumb = (f"/library/metadata/{collection['ratingKey']}/thumb/{collection['thumb_ts']}" if collection["poster"]
                 else f"/library/collections/{collection['ratingKey']}/composite/{collection['updatedAt']}")
        if collection.get("remote_thumb") and collection["selected"] == "agent":
            thumb = collection["remote_thumb"]  # Plex only refers to the agent's poster by its address
        count = len(self._smart_items(collection, viewer)) \
            if collection["smart"] and collection.get("smart_query") else len(collection["items"])
        data = {
            "Field": [{"name": name, "locked": True} for name in sorted(collection["locked"])],
            "ratingKey": collection["ratingKey"], "key": f"/library/collections/{collection['ratingKey']}/children",
            "guid": collection["guid"],
            "type": "collection", "subtype": section["type"], "title": collection["title"],
            "librarySectionID": int(collection["section"]), "childCount": str(count),
            "titleSort": collection.get("titleSort") or collection["title"],
            "smart": "1" if collection["smart"] else "0", "thumb": thumb, "updatedAt": collection["updatedAt"],
            "collectionSort": str(collection["sort"]),
            "Label": [{"tag": label} for label in collection["labels"]],
        }
        if collection["smart"]:
            data["content"] = collection.get("content") or ""
        if collection["viewer_filter"]:
            data["collectionFilterBasedOnUser"] = "1"
        return data

    def _parse_smart_query(self, raw_query: str) -> list[tuple[str, str]]:
        pairs: list[tuple[str, str]] = []
        for part in (raw_query or "").split("&"):
            if not part or "=" not in part:
                continue
            k, v = part.split("=", 1)
            pairs.append((unquote(k), unquote(v)))
        return pairs

    def _relative_cutoff(self, expr: str, now: float) -> float | None:
        match = re.fullmatch(r"-(\d+)(mon|[dwmy])", expr)
        if not match:
            return None
        amount = int(match.group(1))
        # Match Plex's relative date suffixes: m = minutes, mon = months.
        unit_seconds = {"m": 60, "d": 86400, "w": 7 * 86400, "mon": 30 * 86400, "y": 365 * 86400}[match.group(2)]
        return now - amount * unit_seconds

    def _norm_genre(self, value: str) -> str:
        return " ".join(unicodedata.normalize("NFC", value).split()).casefold()

    def _matches_smart(self, item: dict, pairs: list[tuple[str, str]], now: float, viewer: dict | None = None) -> bool:
        genres = item.get("tags", {}).get("genre", [])
        genre_names = {self._norm_genre(self.tags[tag][1]) for tag in genres}
        genre_ids = set(genres)
        for k, v in pairs:
            if k == "genre":
                if self._norm_genre(v) not in genre_names and v not in genre_ids:
                    return False
            elif k == "genre!":
                if self._norm_genre(v) in genre_names or v in genre_ids:
                    return False
            elif k == "unwatched":
                watched = bool(self._plays(item, viewer))
                if v == "1" and watched:
                    return False
                if v == "0" and not watched:
                    return False
            elif k == "addedAt>>":
                cutoff = self._relative_cutoff(v, now)
                if cutoff is None or (item.get("addedAt") or 0) < cutoff:
                    return False
            elif k == "addedAt<<":
                cutoff = self._relative_cutoff(v, now)
                if cutoff is None or (item.get("addedAt") or 0) >= cutoff:
                    return False
        return True

    def _sort_smart(self, items: list[dict], sort_value: str) -> list[dict]:
        if sort_value == "addedAt:desc":
            return sorted(items, key=lambda i: (-(i.get("addedAt") or 0), i["title"]))
        if sort_value == "addedAt:asc":
            return sorted(items, key=lambda i: (i.get("addedAt") or 0, i["title"]))
        if sort_value == "originallyAvailableAt:desc":
            return sorted(items, key=lambda i: (-(i.get("year") or 0), i["title"]))
        if sort_value == "originallyAvailableAt:asc":
            return sorted(items, key=lambda i: (i.get("year") or 0, i["title"]))
        if sort_value == "titleSort:asc":
            return sorted(items, key=lambda i: i["title"].casefold())
        if sort_value == "titleSort:desc":
            return sorted(items, key=lambda i: i["title"].casefold(), reverse=True)
        if sort_value == "rating:desc":
            return sorted(items, key=lambda i: (-(i.get("rating") or 0), i["title"]))
        if sort_value == "random":
            self._random_seq += 1
            out = list(items)
            random.Random(self._random_seq).shuffle(out)
            return out
        return items

    def _eval_smart(self, section: str, query: str, viewer: dict | None = None) -> list[dict]:
        pairs = self._parse_smart_query(query)
        now = time.time()
        matched = [
            i for i in self.items.values()
            if i["section"] == section and i["type"] == "movie" and self._matches_smart(i, pairs, now, viewer)
        ]
        sort_val = next((v for k, v in pairs if k == "sort"), None)
        if sort_val:
            matched = self._sort_smart(matched, sort_val)
        limit_val = next((v for k, v in pairs if k == "limit"), None)
        if limit_val and limit_val.isdigit():
            matched = matched[:int(limit_val)]
        return matched

    def _smart_uri_parts(self, uri: str) -> tuple[str, str] | None:
        match = re.fullmatch(
            r"server://(?P<machine>[^/]+)/com\.plexapp\.plugins\.library/library/sections/(?P<section>[^/]+)/all\?(?P<query>.+)",
            uri or "",
        )
        if not match or match.group("machine") != "abc123":
            return None
        return match.group("section"), match.group("query")

    def _smart_content(self, section: str, query: str) -> str:
        return f"library:///directory/{quote(f'/library/sections/{section}/all?{query}', safe='')}"

    def _uri_keys(self, uri: str) -> list[str] | None:
        match = re.fullmatch(r"server://(?P<machine>[^/]+)/com\.plexapp\.plugins\.library/library/metadata/(?P<keys>[\d,]+)",
                             uri or "")
        if not match or match.group("machine") != "abc123":
            return None
        return match.group("keys").split(",")

    def season_key(self, show_key: str, number: int) -> str | None:
        for key, season in self.seasons.items():
            if season["show"] == show_key and season["index"] == number:
                return key
        return None

    # -- Plex local asset naming ---------------------------------------------
    def _first(self, folder: Path, names: list[str]) -> Path | None:
        if not folder.is_dir():
            return None
        files = {p.name.lower(): p for p in folder.iterdir() if p.is_file()}
        for name in names:
            for ext in EXTS:
                if name + ext in files:
                    return files[name + ext]
        return None

    def local_asset(self, key: str) -> Path | None:
        if key in self.items:
            item = self.items[key]
            if item["type"] == "movie":
                path = self.local(item["file"])
                stem = path.stem.lower()
                return self._first(path.parent, ["poster", "cover", "default", "folder", "movie", stem])
            return self._first(self.local(item["location"]), ["poster", "show", "folder"])
        season = self.seasons[key]
        show = self.items[season["show"]]
        n = season["index"]
        root = self.local(show["location"])
        names = ["season-specials-poster", "season00-poster", "season00"] if n == 0 else \
            [f"season{n:02d}-poster", f"season{n}-poster", f"season{n:02d}", f"season{n}"]
        found = self._first(root, names)
        if found:
            return found
        episode = next((e for e in self.episodes.values() if e["season"] == key), None)
        if episode:
            folder = self.local(episode["file"]).parent
            if folder != root:
                inner = ["season-specials-poster"] if n == 0 else [f"season{n:02d}", f"season{n}"]
                return self._first(folder, inner)
        return None

    def _read(self, key: str) -> None:
        obj = self.items.get(key) or self.seasons[key]
        before = self._shown(obj)
        path = self.local_asset(key)
        if path is None:
            obj["local"] = None
            if obj["selected"] == "local" and "thumb" not in obj["locked"]:
                obj["selected"] = "upload" if obj.get("upload") else "agent"
            self._changed(obj, before)
            return
        digest = hashlib.sha1(path.read_bytes()).hexdigest()
        obj["local"] = {"sha": digest, "path": str(path)}
        if "thumb" not in obj["locked"]:
            obj["selected"] = "local"
        self._changed(obj, before)

    def refresh(self, key: str) -> None:
        self.refreshes.append(key)
        if not self.read_local_on_refresh:
            return
        if key in self.items:
            self._read(key)
            for season_key, season in self.seasons.items():
                if season["show"] == key:
                    self._read(season_key)
        elif key in self.seasons:
            self._read(key)

    def selected_is_local(self, key: str) -> bool:
        obj = self.items.get(key) or self.seasons[key]
        return obj["selected"] == "local" and obj["local"] is not None

    # -- JSON shapes -----------------------------------------------------------------
    def _fields(self, obj: dict) -> list[dict]:
        return [{"name": name, "locked": True} for name in sorted(obj["locked"])]

    def _thumb(self, key: str) -> str:
        obj = self.items.get(key) or self.seasons.get(key) or {}
        return f"/library/metadata/{key}/thumb/{obj.get('thumb_ts', 1)}"

    def _movie_json(self, item: dict, details: bool = False, viewer: dict | None = None) -> dict:
        data = {
            "ratingKey": item["ratingKey"], "key": f"/library/metadata/{item['ratingKey']}", "type": "movie",
            "title": item["title"], "year": item["year"], "addedAt": item["addedAt"], "updatedAt": item["updatedAt"],
            "thumb": self._thumb(item["ratingKey"]), "Guid": item["guids"],
            "guid": f"plex://movie/{item['ratingKey']}",
            "Media": self._media_json(item, details),
        }
        for name in ("duration", "addedAt", "viewCount", "lastViewedAt"):
            data.pop(name, None)
            if item.get(name) is not None:
                data[name] = item[name]
        if viewer is not None:  # plays belong to the account that asks
            data.pop("viewCount", None)
            data.pop("lastViewedAt", None)
            if self._plays(item, viewer):
                data["viewCount"] = self._plays(item, viewer)
        if item.get("studio"):
            data["studio"] = item["studio"]
        genre_tags = item.get("tags", {}).get("genre", [])
        if genre_tags:
            data["Genre"] = [{"id": int(tag), "tag": self.tags[tag][1]} for tag in genre_tags]
        # In a listing only a few of the people and only by name, and no labels.
        for element, kind, listed in (("Role", "actor", 3), ("Director", "director", 2), ("Label", "label", 0)):
            tags = item.get("tags", {}).get(kind, [])
            rows = [{"id": int(tag), "filter": f"{kind}={tag}", "tag": self.tags[tag][1]} for tag in tags] if details \
                else [{"tag": self.tags[tag][1]} for tag in tags[:listed]]
            if rows:
                data[element] = rows
        if details:
            data["Field"] = self._fields(item)
        return data

    def _media_json(self, item: dict, details: bool) -> list[dict]:
        """The versions of a movie, with their streams only in its details."""
        number = int(item["ratingKey"])
        versions = item.get("versions") or [{"id": number, "videoResolution": item["video"]["resolution"],
                                             "Part": [_part(number, item["file"])]}]
        return [{**version, "Part": [
            {name: value for name, value in part.items() if name != "Stream" or value and details and self.streams}
            for part in version["Part"]]} for version in versions]

    def _show_json(self, item: dict, details: bool = False) -> dict:
        data = {
            "ratingKey": item["ratingKey"], "key": f"/library/metadata/{item['ratingKey']}/children", "type": "show",
            "title": item["title"], "year": item["year"], "addedAt": item["addedAt"], "updatedAt": item["updatedAt"],
            "thumb": self._thumb(item["ratingKey"]), "Guid": item["guids"],
            "guid": f"plex://show/{item['ratingKey']}",
            "leafCount": sum(1 for e in self.episodes.values() if e["show"] == item["ratingKey"]),
        }
        if details:
            data["Location"] = [{"path": item["location"]}]
            data["Field"] = self._fields(item)
        return data

    def _season_json(self, key: str, details: bool = False) -> dict:
        season = self.seasons[key]
        data = {
            "ratingKey": key, "type": "season", "index": season["index"], "parentRatingKey": season["show"],
            "title": "Specials" if season["index"] == 0 else f"Staffel {season['index']}",
            "addedAt": season["addedAt"], "thumb": self._thumb(key),
        }
        if details:
            data["Field"] = self._fields(season)
        return data

    def _posters_json(self, key: str) -> list[dict]:
        obj = self.items.get(key) or self.seasons[key]
        result = [{
            "key": obj["agent_poster"], "ratingKey": obj["agent_poster"], "thumb": obj["agent_poster"],
            "provider": "tv.plex.agents.movie", "selected": obj["selected"] == "agent",
        }]
        if obj.get("upload"):
            upload_key = f"upload://posters/{hashlib.sha1(obj['upload']).hexdigest()}"
            path = f"/library/metadata/{key}/file?url={quote(upload_key, safe='')}"
            result.append({"key": path, "ratingKey": upload_key, "thumb": path, "selected": obj["selected"] == "upload"})
        if obj["local"]:
            meta = f"metadata://posters/com.plexapp.agents.localmedia_{obj['local']['sha']}"
            path = f"/library/metadata/{key}/file?url={quote(meta, safe='')}"
            result.append({"key": path, "ratingKey": meta, "thumb": path, "provider": "local",
                           "selected": obj["selected"] == "local"})
        return result

    # -- app ---------------------------------------------------------------------
    def _make_app(self) -> FastAPI:
        app = FastAPI()
        plex = self

        @app.middleware("http")
        async def auth(request: Request, call_next):
            if not plex.up:
                return Response(status_code=503)
            for rule, status in plex.broken.items():
                method, prefix = rule.split(" ", 1)
                if request.method == method and request.url.path.startswith(prefix):
                    return Response(status_code=status)
            token = request.headers.get("x-plex-token") or request.query_params.get("X-Plex-Token")
            viewer = plex.viewers.get(token)
            if token != plex.token and viewer is None:
                return Response(status_code=401)
            plex.asked_by.append(viewer["name"] if viewer else plex.account)
            if viewer and request.method != "GET":
                return Response(status_code=403)  # only the server's own account changes anything
            request.state.viewer = viewer
            return await call_next(request)

        def container(**values):
            return JSONResponse({"MediaContainer": values})

        @app.get("/")
        async def root():
            return container(friendlyName="Testserver", version=plex.version, machineIdentifier="abc123",
                             myPlexUsername=plex.account)

        @app.get("/library/sections")
        async def sections():
            return container(Directory=[
                {"key": key, "title": s["title"], "type": s["type"], "agent": s["agent"],
                 "Location": [{"path": s["path"]}]}
                for key, s in plex.sections.items()
            ])

        def video_filter(params) -> tuple[dict, str | None]:
            """Plex' own filters on video details; unknown ones are ignored, as Plex does."""
            wanted, refused = {}, None
            for param, value in params.items():
                name = param.removeprefix("episode.")
                if name not in ("resolution", "hdr", "dovi"):
                    continue
                if name not in plex.video_filters:
                    continue  # this Plex does not know the filter and lists everything
                if param.startswith("episode.") != plex.episode_prefix and plex.episode_prefix is not None:
                    refused = param
                wanted[name] = value if name == "resolution" else value == "1"
            return wanted, refused

        def matches(video: dict, wanted: dict) -> bool:
            return all(video[name] == value for name, value in wanted.items())

        def tagged(item: dict, params) -> bool:
            """Whether a movie has the actor, director or label asked for, however far down the cast."""
            return all(params[kind] in item.get("tags", {}).get(kind, [])
                       for kind in {"actor", "director", "label"} - plex.ignored if kind in params)

        @app.get("/library/sections/{section}/all")
        async def section_all(section: str, request: Request):
            kind = int(request.query_params.get("type", "0"))
            start = int(request.query_params.get("X-Plex-Container-Start", "0"))
            size = int(request.query_params.get("X-Plex-Container-Size", "50"))
            plex.pages.append((section, start, size))
            if start >= plex.cut_off.get(section, start + 1):
                return Response(status_code=502)
            wanted, refused = video_filter(request.query_params)
            for name in ("actor", "director", "label"):
                if name in request.query_params:
                    plex.by_tag.append(f"{name}={request.query_params[name]}")
                    if name in plex.refused:
                        return Response(status_code=500)
            smart_pairs = plex._parse_smart_query(request.url.query)
            smart_keys = {"genre", "genre!", "unwatched", "addedAt>>", "addedAt<<", "sort"}
            active_smart = [(k, v) for k, v in smart_pairs if k in smart_keys]
            if active_smart:
                plex.smart_queries.append(request.url.query)
            if kind == 1:
                now = time.time()
                matched = [i for i in plex.items.values() if i["section"] == section
                           and i["type"] == "movie" and matches(i["video"], wanted)
                           and tagged(i, request.query_params)
                           and (not active_smart or plex._matches_smart(i, active_smart, now, request.state.viewer))]
                sort_val = next((v for k, v in active_smart if k == "sort"), None)
                if sort_val:
                    matched = plex._sort_smart(matched, sort_val)
                rows = [plex._movie_json(i, viewer=request.state.viewer) for i in matched]
            elif kind == 2:
                rows = [plex._show_json(i) for i in plex.items.values() if i["section"] == section and i["type"] == "show"]
            elif kind == 3:
                rows = [plex._season_json(k) for k, s in plex.seasons.items()
                        if s["show"] in plex.items and plex.items[s["show"]]["section"] == section]
            elif kind == 4:
                if refused:
                    return Response(status_code=400)
                rows = [{"ratingKey": e["ratingKey"], "type": "episode", "grandparentRatingKey": e["show"],
                         "Media": [{"videoResolution": e["video"]["resolution"]}]}
                        for e in plex.episodes.values()
                        if plex.items[e["show"]]["section"] == section and matches(e["video"], wanted)]
            else:
                rows = []
            page = rows[start:start + size]
            if plex.omit_total_size:
                return container(size=len(page), Metadata=page)
            return container(size=len(page), totalSize=len(rows), Metadata=page)

        @app.put("/library/sections/{section}/all")
        async def section_edit(section: str, request: Request):
            key = request.query_params.get("id")
            if request.query_params.get("type") == "18":
                collection = plex.collections.get(key)
                if collection is None or collection["section"] != section:
                    return Response(status_code=404)
                if "title.value" in request.query_params:
                    collection["title"] = request.query_params["title.value"]
                    plex.collection_calls.append(f"title {key}")
                if "titleSort.value" in request.query_params:
                    collection["titleSort"] = request.query_params["titleSort.value"]
                    plex.collection_calls.append(f"sort-title {key}")
                for param, value in request.query_params.items():
                    if param.endswith(".locked"):
                        field = param[: -len(".locked")]
                        if value == "0":
                            collection["locked"].discard(field)
                        else:
                            collection["locked"].add(field)
                        plex.collection_calls.append(f"{'unlock' if value == '0' else 'lock'} {key} {field}")
                return Response(status_code=200)
            obj = plex.items.get(key) or plex.seasons.get(key)
            if obj is None:
                return Response(status_code=404)
            for param, value in request.query_params.items():
                if param.endswith(".locked"):
                    field = param[: -len(".locked")]
                    if value == "0":
                        obj["locked"].discard(field)
                        plex.unlocks.append(key)
                    else:
                        obj["locked"].add(field)
            return Response(status_code=200)

        def details(key: str, viewer: dict | None) -> dict | None:
            if key in plex.episodes:
                episode = plex.episodes[key]
                return {"ratingKey": key, "type": "episode", "grandparentRatingKey": episode["show"],
                        "index": episode.get("index"), "parentIndex": episode.get("parentIndex"),
                        "Media": [{"Part": [{"file": episode["file"]}]}]}
            if key in plex.items:
                item = plex.items[key]
                return plex._movie_json(item, True, viewer) if item["type"] == "movie" else plex._show_json(item, True)
            if key in plex.seasons:
                return plex._season_json(key, True)
            return plex._collection_json(plex.collections[key], viewer) if key in plex.collections else None

        @app.get("/library/metadata/{keys}")
        async def metadata(keys: str, request: Request):
            plex.details.append(keys.split(","))
            left_out = request.query_params.get("excludeElements", "").split(",")
            rows = [{name: value for name, value in row.items() if name not in left_out}
                    for row in (details(key, request.state.viewer) for key in keys.split(",")) if row]
            if request.query_params.get("checkFiles") == "1":
                for row in rows:
                    source = plex.episodes.get(row["ratingKey"]) or plex.items.get(row["ratingKey"], {})
                    for version in row.get("Media", []):
                        for part in version.get("Part", []):
                            part.update(exists=source.get("exists", True), accessible=source.get("accessible", True))
            return container(size=len(rows), Metadata=rows) if rows else Response(status_code=404)

        @app.post("/library/metadata/{key}/posters")
        async def upload_poster(key: str, request: Request):
            body = await request.body()
            if key in plex.collections:
                collection = plex.collections[key]
                collection["uploads"].append(body)
                plex._show_collection_poster(collection, len(collection["uploads"]) - 1)
                plex.collection_calls.append(f"poster {key}")
                return Response(status_code=200)
            if key in plex.items or key in plex.seasons:
                plex.upload(key, body)
                return Response(status_code=200)
            return Response(status_code=404)

        # -- collections ----------------------------------------------------------
        @app.get("/library/sections/{section}/collections")
        async def section_collections(section: str, request: Request):
            if section not in plex.sections:
                return Response(status_code=404)
            rows = [plex._collection_json(c, request.state.viewer) for c in plex.collections.values()
                    if c["section"] == section]
            return container(size=len(rows), Metadata=rows)

        @app.post("/library/collections")
        async def create_collection(request: Request):
            params = request.query_params
            section = params.get("sectionId", "")
            smart_flag = params.get("smart", "")
            if section not in plex.sections or not params.get("title"):
                return Response(status_code=400)
            wanted = 1 if plex.sections[section]["type"] == "movie" else 2
            if params.get("type") != str(wanted):
                return Response(status_code=400)
            if smart_flag == "1":
                if plex.smart_create_mode == "unsupported":
                    return Response(status_code=501)
                parts = plex._smart_uri_parts(params.get("uri", ""))
                if parts is None or parts[0] != section:
                    return Response(status_code=400)
                _, query = parts
                if plex.smart_create_mode == "static_fallback":
                    matched = [item["ratingKey"] for item in plex._eval_smart(section, query)]
                    key = plex.add_collection(section, params["title"], matched, smart=False)
                    plex.collection_calls.append(f"create {key}")
                    return container(size=1, Metadata=[plex._collection_json(plex.collections[key])])
                stored_query = f"{query}&unwatched=0" if plex.smart_create_mode == "content_mismatch" else query
                key = plex.add_collection(
                    section, params["title"], [], smart=True,
                    content=plex._smart_content(section, stored_query), smart_query=stored_query,
                )
                plex.collection_calls.append(f"smart-create {key}")
                if plex.smart_create_mode == "drop_create_response":
                    plex.smart_create_mode = "ok"
                    return Response(status_code=502)
                return container(size=1, Metadata=[plex._collection_json(plex.collections[key])])
            keys = plex._uri_keys(params.get("uri", ""))
            if not keys or smart_flag != "0":
                return Response(status_code=400)
            key = plex.add_collection(section, params["title"], [k for k in keys if k in plex.items])
            plex.collection_calls.append(f"create {key}")
            return container(size=1, Metadata=[plex._collection_json(plex.collections[key])])

        @app.get("/library/collections/{key}")
        async def collection_details(key: str, request: Request):
            collection = plex.collections.get(key)
            if collection is None:
                return Response(status_code=404)
            row = plex._collection_json(collection, request.state.viewer)
            if request.query_params.get("includePreferences") == "1":
                if plex.viewer_filter_mode == "unreadable":
                    return Response(status_code=503)
                row["Preferences"] = {"Setting": plex._collection_prefs(collection)}
            return container(size=1, Metadata=[row])

        @app.get("/library/collections/{key}/children")
        async def collection_children(key: str, request: Request):
            collection, viewer = plex.collections.get(key), request.state.viewer
            if collection is None:
                return Response(status_code=404)
            if collection["smart"] and collection.get("smart_query") is not None:
                rows = [plex._movie_json(item, viewer=viewer) for item in plex._smart_items(collection, viewer)]
                return container(size=len(rows), Metadata=rows)
            rows = []
            for item_key in collection["items"]:
                item = plex.items.get(item_key)
                if item:
                    rows.append(plex._movie_json(item, viewer=viewer) if item["type"] == "movie"
                                else plex._show_json(item))
            return container(size=len(rows), Metadata=rows)

        @app.put("/library/collections/{key}/items")
        async def collection_add(key: str, request: Request):
            collection = plex.collections.get(key)
            if collection is None:
                return Response(status_code=404)
            uri = request.query_params.get("uri", "")
            if collection["smart"]:
                if plex.smart_update_mode == "unsupported":
                    return Response(status_code=501)
                parts = plex._smart_uri_parts(uri)
                if parts is None or parts[0] != collection["section"]:
                    return Response(status_code=400)
                _, query = parts
                if plex.smart_update_mode != "content_mismatch":
                    collection["smart_query"] = query
                    collection["content"] = plex._smart_content(collection["section"], query)
                    collection["updatedAt"] += 1
                if plex.viewer_filter_mode == "reset":
                    collection["viewer_filter"] = False
                plex.collection_calls.append(f"smart-update {key}")
                return Response(status_code=200)
            keys = plex._uri_keys(uri)
            if not keys:
                return Response(status_code=400)
            for item_key in keys:
                if item_key in plex.items and item_key not in collection["items"]:
                    collection["items"].append(item_key)
            plex.collection_calls.append(f"add {key} {','.join(keys)}")
            return Response(status_code=200)

        @app.delete("/library/collections/{key}/items/{item_key}")
        async def collection_remove(key: str, item_key: str):
            collection = plex.collections.get(key)
            if collection is None:
                return Response(status_code=404)
            if collection["smart"]:
                return Response(status_code=400)
            if item_key not in collection["items"]:
                return Response(status_code=404)
            collection["items"].remove(item_key)
            plex.collection_calls.append(f"remove {key} {item_key}")
            if not collection["items"]:
                del plex.collections[key]  # Plex keeps no empty collections
            return Response(status_code=200)

        @app.put("/library/collections/{key}/items/{item_key}/move")
        async def collection_move(key: str, item_key: str, request: Request):
            collection = plex.collections.get(key)
            if collection is None:
                return Response(status_code=404)
            if collection["smart"]:
                return Response(status_code=400)
            after = request.query_params.get("after")
            if item_key not in collection["items"] or after and after not in collection["items"]:
                return Response(status_code=404)
            collection["items"].remove(item_key)
            collection["items"].insert(collection["items"].index(after) + 1 if after else 0, item_key)
            plex.collection_calls.append(f"move {item_key} after {after or '-'}")
            return Response(status_code=200)

        @app.put("/library/collections/{key}/prefs")
        async def collection_prefs(key: str, request: Request):
            collection = plex.collections.get(key)
            if collection is None:
                return Response(status_code=404)
            if "collectionSort" in request.query_params:
                collection["sort"] = int(request.query_params["collectionSort"])
                plex.collection_calls.append(f"sort {key} {collection['sort']}")
            wanted = request.query_params.get("collectionFilterBasedOnUser")
            if wanted is not None:
                if not collection["smart"] or plex.viewer_filter_mode in ("missing", "refused"):
                    return Response(status_code=400)
                plex.collection_calls.append(f"viewer-filter {key} {wanted}")
                if plex.viewer_filter_mode != "ignored":
                    collection["viewer_filter"] = wanted == "1"
                if plex.viewer_filter_mode == "drop_response":
                    plex.viewer_filter_mode = "ok"
                    return Response(status_code=502)
            return Response(status_code=200)

        @app.delete("/library/collections/{key}")
        async def collection_delete(key: str):
            collection = plex.collections.pop(key, None)
            if collection is None:
                return Response(status_code=404)
            identifier = f"custom.collection.{collection['section']}.{key}"
            if identifier in plex.hub_order[collection["section"]]:
                plex.hub_order[collection["section"]].remove(identifier)
            plex.collection_calls.append(f"delete {key}")
            return Response(status_code=200)

        @app.get("/library/collections/{key}/composite/{stamp}")
        async def composite(key: str, stamp: str):
            return Response(poster_for(f"plex-collection-{key}"), media_type="image/jpeg")

        def hub_flags(params) -> dict:
            return {name: params.get(name) == "1"
                    for name in ("promotedToRecommended", "promotedToOwnHome", "promotedToSharedHome")}

        @app.get("/hubs/sections/{section}/manage")
        async def manage(section: str, request: Request):
            if section not in plex.sections:
                return Response(status_code=404)
            item = request.query_params.get("metadataItemId")
            if item is not None:
                identifier = f"custom.collection.{section}.{item}"
                hub = plex._hub_json(section, identifier) if identifier in plex.hub_order[section] else None
                return container(size=1, Hub=[hub]) if hub else container(size=0)
            rows = [plex._hub_json(section, identifier) for identifier in plex.hub_order[section]]
            return container(size=len(rows), Hub=[row for row in rows if row])

        @app.get("/library/sections/{section}/{field}")
        async def filter_values(section: str, field: str):
            """The values of Plex' own filters. Of a movie's cast, only the first three are among the actors."""
            movies = [item for item in plex.items.values() if item["section"] == section and item["type"] == "movie"]
            if field == "studio":
                names = sorted({item["studio"] for item in movies if item.get("studio")})
                rows = [{"key": quote(name), "title": name, "fastKey": f"/library/sections/{section}/all?studio={quote(name)}"}
                        for name in names]
            elif field in ("actor", "director", "label", "genre"):
                used = {tag for item in movies for tag in item.get("tags", {}).get(field, [])[:3 if field == "actor" else None]}
                rows = [{"key": tag, "title": name, "type": field, "fastKey": f"/library/sections/{section}/all?{field}={tag}"}
                        for tag, (_, name) in plex.tags.items() if tag in used]
            else:
                return Response(status_code=404)
            return container(size=len(rows), **({"Directory": rows} if rows else {}))

        @app.post("/hubs/sections/{section}/manage")
        async def manage_create(section: str, request: Request):
            collection = plex.collections.get(request.query_params.get("metadataItemId", ""))
            if collection is None or collection["section"] != section or collection["hub"] is not None:
                return Response(status_code=400)
            if collection["smart"] and not plex.smart_hub_supported:
                return Response(status_code=501)
            collection["hub"] = hub_flags(request.query_params)
            plex.hub_order[section].append(f"custom.collection.{section}.{collection['ratingKey']}")
            plex.collection_calls.append(f"hub {collection['ratingKey']}")
            return Response(status_code=200)

        @app.put("/hubs/sections/{section}/manage/{identifier}/move")
        async def manage_move(section: str, identifier: str, request: Request):
            order = plex.hub_order.get(section, [])
            after = request.query_params.get("after")
            if identifier not in order or (after is not None and after not in order) or after == identifier:
                return Response(status_code=404)
            order.remove(identifier)
            order.insert(order.index(after) + 1 if after else 0, identifier)
            plex.hub_calls.append(f"move {identifier} after {after}" if after else f"move {identifier} first")
            return Response(status_code=200)

        @app.put("/hubs/sections/{section}/manage/{identifier}")
        async def manage_update(section: str, identifier: str, request: Request):
            if identifier in plex.builtin_hubs and plex.builtin_hubs[identifier]["section"] == section:
                plex.builtin_hubs[identifier].update(hub_flags(request.query_params))
                plex.hub_calls.append(f"flags {identifier}")
                return Response(status_code=200)
            key = identifier.rsplit(".", 1)[-1]
            collection = plex.collections.get(key)
            if collection is None or collection["hub"] is None:
                return Response(status_code=404)
            if collection["smart"] and not plex.smart_hub_supported:
                return Response(status_code=501)
            collection["hub"] = hub_flags(request.query_params)
            plex.collection_calls.append(f"hub {key}")
            return Response(status_code=200)

        @app.get("/library/metadata/{key}/allLeaves")
        async def leaves(key: str):
            rows = [{"ratingKey": e["ratingKey"], "type": "episode", "parentIndex": e["parentIndex"],
                     "index": e["index"], "Media": [{"Part": [{"file": e["file"]}]}]}
                    for e in plex.episodes.values() if e["show"] == key]
            return container(Metadata=rows)

        @app.get("/library/metadata/{key}/children")
        async def children(key: str):
            rows = [plex._season_json(k) for k, s in plex.seasons.items() if s["show"] == key]
            return container(Metadata=rows)

        @app.get("/library/metadata/{key}/posters")
        async def posters(key: str):
            if key in plex.collections:
                return container(Metadata=plex._collection_posters(key))
            if key not in plex.items and key not in plex.seasons:
                return Response(status_code=404)
            return container(Metadata=plex._posters_json(key))

        @app.put("/library/metadata/{key}/refresh")
        async def refresh(key: str):
            plex.refresh(key)
            return Response(status_code=200)

        @app.put("/library/metadata/{key}/poster")
        async def select(key: str, request: Request):
            url = request.query_params.get("url", "")
            if key in plex.collections:
                for index, entry in enumerate(plex._collection_posters(key)):
                    if entry["ratingKey"] == url or entry["key"] == url:
                        uploads = plex.collections[key]["uploads"]
                        which = "agent" if url.startswith("metadata://") else next(
                            i for i, data in enumerate(uploads) if url.endswith(hashlib.sha1(data).hexdigest()))
                        plex.choose_collection_poster(key, which)
                        return Response(status_code=200)
                return Response(status_code=404)
            obj = plex.items.get(key) or plex.seasons.get(key)
            plex.selects.append((key, url))
            before = plex._shown(obj)
            obj["selected"] = "local" if "localmedia" in url else ("upload" if "upload" in url else "agent")
            obj["locked"].add("thumb")
            plex._changed(obj, before)
            return Response(status_code=200)

        @app.get("/library/metadata/{key}/file")
        async def file(key: str, request: Request):
            obj = plex.items.get(key) or plex.seasons.get(key)
            if obj and obj.get("upload") and "upload" in request.query_params.get("url", ""):
                return Response(obj["upload"], media_type="image/jpeg")
            if not obj or not obj["local"]:
                return Response(status_code=404)
            return Response(Path(obj["local"]["path"]).read_bytes(), media_type="image/jpeg")

        @app.get("/library/metadata/{key}/thumb/{stamp}")
        async def thumb(key: str, stamp: str):
            collection = plex.collections.get(key)
            if collection is not None and collection["poster"]:
                return Response(collection["poster"], media_type="image/jpeg")
            return Response(poster_for(f"plex-agent-{key}", thumb=True), media_type="image/jpeg")

        @app.get("/photo/:/transcode")
        async def transcode(request: Request):
            url = request.query_params.get("url", "")
            if "/composite/" in url and not plex.transcode_composites:
                return Response(status_code=500)
            shown = re.match(r"/library/metadata/(\d+)/thumb/", url)
            if shown and shown.group(1) in plex.collections and plex.collections[shown.group(1)]["poster"]:
                return Response(plex.collections[shown.group(1)]["poster"], media_type="image/jpeg")
            match = re.match(r"/library/metadata/(\d+)/file", url)
            if match:
                obj = plex.items.get(match.group(1)) or plex.seasons.get(match.group(1))
                if obj and obj["local"]:
                    return Response(Path(obj["local"]["path"]).read_bytes(), media_type="image/jpeg")
            return Response(poster_for(f"transcode-{url}", thumb=True), media_type="image/jpeg")

        return app
