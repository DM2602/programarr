"""A small MediUX: the public REST API (api.mediux.io) and its image host, shaped as AURA 1.0 reads them.

The builders keep the old shapes (set dicts with show_poster and season_posters lists), so tests can
reach into a set; the routes answer in the new API's envelope, with ETags."""
from __future__ import annotations

import hashlib
import json
import time

from fastapi import FastAPI, Request, Response

from .images import poster_for

IMAGE_HOST = "https://mediux-img.test"


def _stamp() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())


def _missing(path: str) -> Response:
    if path.startswith(("shows/", "movies/", "collections/")):  # a title MediUX does not know
        body = {"error": {"code": "entity.notInMediux", "message": "Not in MediUX", "docs": ""}}
        return Response(json.dumps(body), status_code=422, media_type="application/json")
    body = {"error": {"code": "resource.notFound", "message": "Not found", "docs": ""}}
    return Response(json.dumps(body), status_code=404, media_type="application/json")


class FakeMediux:
    def __init__(self):
        self.shows: dict[str, dict] = {}
        self.movies: dict[str, dict] = {}
        self.collections: dict[str, dict] = {}
        self.images: dict[str, str] = {}  # image id -> label on the picture
        self.requests: list[str] = []  # API paths asked for
        self.image_requests: list[str] = []
        self.not_modified = 0  # answers "unchanged" (304)
        self.creators: list[dict] = []  # MediUX' creator index (/users), with old mediux.pro names
        self.limited = 0  # this many API requests answer 429
        self.retry_after = "0"
        self.next_id = 500
        # The account side: device flow, tokens, follows and hides (kind "follow" or "hide", username)
        self.account = {"id": "acc-0000-4000-8000-000000000001", "username": "moviefan", "avatar": None,
                        "scopes": ["relationships:read", "offline_access"]}
        self.relationships: list[tuple[str, str]] = []
        self.device_codes: dict[str, dict] = {}  # device code -> {user_code, approved, denied}
        self.access_tokens: set[str] = set()
        self.refresh_tokens: set[str] = set()
        self.revoked: list[str] = []
        self.auth_forms: list[dict] = []  # forms posted to the sign-in routes
        self.access_ttl = 3600
        self.poll_interval = 0  # MediUX asks for 5 s; tests do not wait
        self.app = self._make_api()
        self.images_app = self._make_images()

    def add_creator(self, username: str, legacy: str | None = None) -> dict:
        """A creator in the index; legacy = the name on mediux.pro before MediUX renamed the account."""
        creator = {"id": hashlib.sha1(username.encode()).hexdigest()[:8] + "-0000-4000-8000-000000000000",
                   "username": username, "legacyUsername": legacy, "avatar": None,
                   "contentCounts": {"sets": 1, "boxsets": 0, "loadouts": 0, "assets": 1}, "changed": _stamp()}
        self.creators.append(creator)
        return creator

    def approve(self, denied: bool = False) -> str:
        """The user approves (or denies) the newest code at mediux.io/link; returns its user code."""
        entry = list(self.device_codes.values())[-1]
        entry["denied" if denied else "approved"] = True
        return entry["user_code"]

    def _tokens(self) -> dict:
        access, refresh = f"at-{self._id()}", f"rt-{self._id()}"
        self.access_tokens.add(access)
        self.refresh_tokens.add(refresh)
        return {"access_token": access, "refresh_token": refresh, "token_type": "Bearer", "expires_in": self.access_ttl,
                "scope": "relationships:read offline_access"}

    def _auth(self, path: str, form: dict) -> tuple[int, dict]:
        self.auth_forms.append({"path": path, **form})
        if form.get("client_id") != "iMTiIKRXJjOSxVjrZuGdLfOiwqbnntkD":
            return 401, {"error": "invalid_client"}
        if path == "api/auth/device/code":
            device = f"dc-{self._id()}"
            user = f"ABCD-{self._id()}"
            self.device_codes[device] = {"user_code": user, "approved": False, "denied": False}
            return 200, {"device_code": device, "user_code": user, "verification_uri": "https://mediux.io/link",
                         "verification_uri_complete": f"https://mediux.io/link?code={user}", "expires_in": 600,
                         "interval": self.poll_interval}
        if path == "api/auth/oauth2/token":
            if form.get("grant_type") == "refresh_token":
                old = form.get("refresh_token", "")
                if old not in self.refresh_tokens:
                    return 400, {"error": "invalid_grant", "error_description": "Refresh token is not valid"}
                self.refresh_tokens.discard(old)  # each refresh token works once
                return 200, self._tokens()
            entry = self.device_codes.get(form.get("device_code", ""))
            if entry is None:
                return 400, {"error": "invalid_grant"}
            if entry["denied"]:
                return 400, {"error": "access_denied"}
            if not entry["approved"]:
                return 400, {"error": "authorization_pending"}
            del self.device_codes[form["device_code"]]
            return 200, self._tokens()
        if path == "api/auth/oauth2/revoke":
            self.revoked.append(form.get("token", ""))
            self.refresh_tokens.discard(form.get("token", ""))
            return 200, {}
        return 404, {"error": "not_found"}

    def _signed_in(self, path: str, request: Request) -> Response | None:
        token = request.headers.get("authorization", "").removeprefix("Bearer ")
        if token not in self.access_tokens:
            return Response(json.dumps({"error": {"code": "auth.unauthorized", "message": "Sign in"}}),
                            status_code=401, media_type="application/json")
        if path == "account":
            return Response(json.dumps({"data": self.account}), media_type="application/json")
        limit = int(request.query_params.get("limit") or 50)
        start = int(request.query_params.get("after") or 0)
        rows = self.relationships[start:start + limit]
        data = [{"kind": kind, "target": {"id": f"u-{name}", "username": name, "avatar": None}} for kind, name in rows]
        cursor = str(start + limit) if start + limit < len(self.relationships) else None
        return Response(json.dumps({"data": data, "meta": {"nextCursor": cursor}}), media_type="application/json")

    def _id(self) -> str:
        self.next_id += 1
        return str(self.next_id)

    def image(self, label: str) -> dict:
        image_id = f"img{self._id()}"
        self.images[image_id] = label
        return {"id": image_id, "modified_on": "2026-01-10T10:00:00.000Z", "extension": "jpg", "language": "en"}

    def _set(self, title: str, designer: str, popularity: int) -> dict:
        return {"id": self._id(), "set_title": title, "user_created": {"username": designer},
                "date_created": "2026-01-01T00:00:00.000Z", "date_updated": "2026-01-10T10:00:00.000Z",
                "popularity": popularity}

    # -- data ----------------------------------------------------------------
    def add_show_set(self, tmdb: str, title: str, year: int, designer: str, seasons: list[int],
                     show_poster: bool = True, popularity: int = 10, tvdb: str | None = None) -> dict:
        show = self.shows.setdefault(tmdb, {"id": tmdb, "title": title, "year": year, "first_air_date": f"{year}-01-01",
                                            "tvdb_id": tvdb, "show_sets": []})
        raw = {
            **self._set(title, designer, popularity),
            "show_poster": [self.image(f"{designer}-{tmdb}-show")] if show_poster else [],
            "season_posters": [{**self.image(f"{designer}-{tmdb}-s{n}"), "season": {"season_number": n}} for n in seasons],
        }
        show["show_sets"].append(raw)
        return raw

    def add_season_to_set(self, raw: dict, number: int) -> dict:
        entry = {**self.image(f"{raw['user_created']['username']}-x-s{number}"), "season": {"season_number": number}}
        raw["season_posters"].append(entry)
        raw["date_updated"] = _stamp()
        return entry

    def drop_season(self, tmdb: str, number: int) -> None:
        """TMDB no longer has this season: MediUX stops listing it, and its posters lose the season's number."""
        self.shows[tmdb].setdefault("dropped", set()).add(number)

    def change_image(self, entry: dict, label: str) -> None:
        """A designer replaces a poster: on MediUX that is a new image with a new ID."""
        old = entry["id"]
        entry["id"] = f"img{self._id()}"
        entry["modified_on"] = _stamp()
        self.images[entry["id"]] = label
        for raw in self._all_sets():
            if any(image is entry for image in self._entries(raw)):
                raw["date_updated"] = _stamp()
        self.images.pop(old, None)

    def add_movie_set(self, tmdb: str, title: str, year: int, designer: str, popularity: int = 5,
                      collection: dict | None = None) -> dict:
        movie = self.movies.setdefault(tmdb, {"id": tmdb, "title": title, "year": year, "release_date": f"{year}-05-01",
                                              "movie_sets": [], "collection": None})
        raw = {**self._set(title, designer, popularity), "movie_poster": [self.image(f"{designer}-{tmdb}-movie")]}
        movie["movie_sets"].append(raw)
        return raw

    def add_collection_set(self, collection_id: str, name: str, designer: str, movies: list[tuple[str, str, int]],
                           own_poster: bool = False) -> str:
        """Posters for the movies of a series. own_poster: one for the collection itself as well."""
        collection = self.collections.setdefault(collection_id, {"id": collection_id, "title": name, "movies": {},
                                                                 "collection_sets": []})
        raw = {**self._set(f"Set #{self.next_id + 1}", designer, 3), "posters": {},
               "collection_poster": self.image(f"{designer}-{collection_id}-own") if own_poster else None}
        for tmdb, title, year in movies:
            collection["movies"][tmdb] = {"id": tmdb, "title": title, "year": year}
            raw["posters"][tmdb] = self.image(f"{designer}-{tmdb}-coll")
            movie = self.movies.setdefault(tmdb, {"id": tmdb, "title": title, "year": year,
                                                  "release_date": f"{year}-01-01", "movie_sets": [], "collection": None})
            movie["collection"] = collection_id
        collection["collection_sets"].append(raw)
        return raw["id"]

    def add_to_collection_set(self, set_id: str, tmdb: str, title: str, year: int) -> dict:
        """The designer adds the poster of another movie."""
        collection, raw = self._find("collections", set_id)
        collection["movies"][tmdb] = {"id": tmdb, "title": title, "year": year}
        raw["posters"][tmdb] = self.image(f"{raw['user_created']['username']}-{tmdb}-coll")
        raw["date_updated"] = _stamp()
        return raw["posters"][tmdb]

    def drop_set(self, family: str, set_id: str) -> None:
        owner, raw = self._find(family, set_id)
        owner[f"{family[:-1]}_sets"].remove(raw)

    def _all_sets(self):
        for show in self.shows.values():
            yield from show["show_sets"]
        for movie in self.movies.values():
            yield from movie["movie_sets"]
        for collection in self.collections.values():
            yield from collection["collection_sets"]

    @staticmethod
    def _entries(raw: dict):
        yield from raw.get("show_poster") or []
        yield from raw.get("season_posters") or []
        yield from raw.get("movie_poster") or []
        yield from (raw.get("posters") or {}).values()
        if raw.get("collection_poster"):
            yield raw["collection_poster"]

    # -- answers in the new API's shapes -------------------------------------
    @staticmethod
    def _image(entry: dict | None) -> dict | None:
        if not entry:
            return None
        return {"id": entry["id"], "extension": entry.get("extension", "jpg"), "language": entry.get("language"),
                "width": 1000, "height": 1500, "fileSize": 1000, "createdAt": entry["modified_on"],
                "updatedAt": entry["modified_on"]}

    @staticmethod
    def _summary(raw: dict) -> dict:
        return {"id": int(raw["id"]), "title": raw["set_title"],
                "creator": {"id": f"u-{raw['user_created']['username']}", "username": raw["user_created"]["username"]},
                "language": "en", "downloadCount": raw["popularity"], "downloadAverage": 1,
                "createdAt": raw["date_created"], "updatedAt": raw["date_updated"]}

    def _show_set(self, show: dict, raw: dict) -> dict:
        seasons = [{**self._season(show, entry["season"]["season_number"]), "poster": self._image(entry),
                    "backdrop": None, "episodes": []} for entry in raw["season_posters"]]
        return {"kind": "showSet", **self._summary(raw), "group": None, "show": {
            "id": int(show["id"]), "title": show["title"], "year": show["year"],
            "poster": self._image((raw["show_poster"] or [None])[0]), "backdrop": None,
            "seasons": sorted(seasons, key=lambda season: season["seasonNumber"])}}

    @staticmethod
    def _season(show: dict, number: int) -> dict:
        """A season as MediUX names it; one TMDB dropped has 1000000 plus its ID as number."""
        season_id = 500000 + number
        return {"id": season_id,
                "seasonNumber": 1_000_000 + season_id if number in show.get("dropped", ()) else number}

    def _movie_set(self, movie: dict, raw: dict) -> dict:
        return {"kind": "movieSet", **self._summary(raw), "group": None, "movie": {
            "id": int(movie["id"]), "title": movie["title"], "year": movie["year"],
            "poster": self._image((raw["movie_poster"] or [None])[0]), "backdrop": None}}

    def _collection_set(self, collection: dict, raw: dict) -> dict:
        movies = [{"id": int(tmdb), "title": movie["title"], "year": movie["year"],
                   "poster": self._image(raw["posters"].get(tmdb)), "backdrop": None}
                  for tmdb, movie in collection["movies"].items()]
        return {"kind": "collectionSet", **self._summary(raw), "group": None, "collection": {
            "id": int(collection["id"]), "title": collection["title"], "year": 2001,
            "poster": self._image(raw.get("collection_poster")), "backdrop": None, "movies": movies}}

    def _find(self, family: str, set_id: str):
        for owner in getattr(self, family).values():
            for raw in owner[f"{family[:-1]}_sets"]:
                if raw["id"] == set_id:
                    return owner, raw
        return None, None

    def answer(self, path: str) -> dict | None:
        """The data for an API path, None when MediUX has nothing there."""
        parts = path.strip("/").split("/")
        if parts == ["config"]:
            return {"languages": [{"code": "en", "name": "English"}, {"code": "de", "name": "German"}],
                    "images": {"templates": {"host": IMAGE_HOST,
                                             "original": "{host}/{area}/original/{id}.{extension}",
                                             "size": "{host}/{area}/{size}/{id}.avif",
                                             "jpg": "{host}/assets/jpg/{id}.jpg"}}}
        if parts == ["users"]:
            chunks: dict[str, list[dict]] = {}
            for creator in self.creators:
                chunks.setdefault(creator["id"][:2], []).append(creator)
            return [{"chunk": prefix, "path": f"/users/chunks/{prefix}", "itemCount": len(members),
                     "updatedAt": max(member["changed"] for member in members)}
                    for prefix, members in sorted(chunks.items())]
        if len(parts) == 3 and parts[:2] == ["users", "chunks"]:
            members = [{key: value for key, value in creator.items() if key != "changed"}
                       for creator in self.creators if creator["id"][:2] == parts[2]]
            return members or None
        if len(parts) == 2 and parts[0] == "assets":
            return {"id": parts[1], "extension": "jpg"} if parts[1] in self.images else None
        if parts[0] in ("shows", "movies", "collections") and len(parts) in (2, 3):
            owner = getattr(self, parts[0]).get(parts[1])
            if owner is None:
                return None
            if len(parts) == 3:
                key = {"shows": "show_sets", "movies": "movie_sets", "collections": "collection_sets"}[parts[0]]
                return [self._summary(raw) for raw in owner[key]] if parts[2] == "sets" else None
            if parts[0] == "shows":
                numbers = {entry["season"]["season_number"] for raw in owner["show_sets"] for entry in raw["season_posters"]}
                return {"kind": "show", "id": int(owner["id"]), "title": owner["title"], "year": owner["year"],
                        "firstAirDate": owner["first_air_date"], "externalIds": {"tvdb": owner.get("tvdb_id")},
                        "seasons": [{**self._season(owner, number), "title": f"Season {number}"}
                                    for number in sorted((numbers | owner.get("listed", set())) - owner.get("dropped", set()))]}
            if parts[0] == "movies":
                collection = self.collections.get(owner.get("collection") or "")
                return {"kind": "movie", "id": int(owner["id"]), "title": owner["title"], "year": owner["year"],
                        "releaseDate": owner["release_date"],
                        "collection": {"id": int(collection["id"]), "title": collection["title"],
                                       "movies": [{"id": int(t), "title": m["title"], "year": m["year"]}
                                                  for t, m in collection["movies"].items()]} if collection else None}
            return {"kind": "collection", "id": int(owner["id"]), "title": owner["title"],
                    "movies": [{"id": int(t), "title": m["title"], "year": m["year"], "releaseDate": f"{m['year']}-05-01"}
                               for t, m in owner["movies"].items()]}
        if len(parts) == 2 and parts[0] in ("show-set", "movie-set", "collection-set"):
            family = {"show-set": "shows", "movie-set": "movies", "collection-set": "collections"}[parts[0]]
            owner, raw = self._find(family, parts[1])
            if raw is None:
                return None
            return {"shows": self._show_set, "movies": self._movie_set, "collections": self._collection_set}[family](owner, raw)
        return None

    # -- apps ------------------------------------------------------------------
    def _make_api(self) -> FastAPI:
        app = FastAPI()
        fake = self

        @app.post("/{path:path}")
        async def auth(path: str, request: Request):
            form = {key: str(value) for key, value in (await request.form()).items()}
            status, body = fake._auth(path, form)
            return Response(json.dumps(body), status_code=status, media_type="application/json")

        @app.get("/{path:path}")
        async def api(path: str, request: Request):
            fake.requests.append(f"/{path}")
            if path in ("account", "relationships"):
                return fake._signed_in(path, request)
            if fake.limited:
                fake.limited -= 1
                return Response(json.dumps({"error": {"code": "request.rateLimited", "message": "Too many requests"}}),
                                status_code=429, media_type="application/json",
                                headers={"Retry-After": fake.retry_after})
            data = fake.answer(path)
            if data is None:
                return _missing(path)
            body = json.dumps({"data": data}, sort_keys=True)
            etag = f'"{hashlib.sha1(body.encode()).hexdigest()[:16]}"'
            if request.headers.get("if-none-match") == etag:
                fake.not_modified += 1
                return Response(status_code=304, headers={"ETag": etag})
            return Response(body, media_type="application/json", headers={"ETag": etag})

        return app

    def _make_images(self) -> FastAPI:
        app = FastAPI()
        fake = self

        @app.get("/assets/{rendition}/{name}")
        async def image(rendition: str, name: str):
            fake.image_requests.append(f"/assets/{rendition}/{name}")
            image_id, _, extension = name.rpartition(".")
            label = fake.images.get(image_id)
            if label is None:
                return Response(status_code=404)
            text = label.rsplit("-", 1)[-1].upper()
            if rendition == "w300":
                return Response(poster_for(label, text, thumb=True, fmt="AVIF"), media_type="image/avif")
            if rendition == "jpg" or extension in ("jpg", "jpeg"):
                return Response(poster_for(label, text), media_type="image/jpeg")
            return Response(poster_for(label, text, fmt="PNG"), media_type="image/png")

        return app
