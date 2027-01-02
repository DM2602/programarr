"""TMDB, fanart.tv, TVmaze, Discord and FlareSolverr stand-ins, plus the router."""
from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from .images import poster_for


class FakeTmdb:
    def __init__(self, key: str = "tmdb-key", image_base: str = "https://tmdb-img.test/t/p"):
        self.key = key
        self.image_base = image_base
        self.titles: dict[str, dict] = {}  # "movie:603" -> {"title":..., "date":...}
        self.catalog: dict[str, dict] = {}  # "movie:603" -> full title for search, details and lookups
        self.charts: dict[str, list[str]] = {}  # "/trending/movie/week" -> ["movie:603", ...]
        self.lists: dict[str, list[str]] = {}  # list id -> ["movie:603", "tv:1399"]
        self.collections: dict[int, dict] = {}  # TMDB collection id -> name, parts, images
        self.belongs: dict[int, int] = {}  # movie id -> collection id
        self.no_textless: set[str] = set()  # "movie:438631": no poster without text
        self.searches: list[str] = []
        self.discover_queries: list[tuple[str, dict[str, str]]] = []
        self.provider_queries: list[tuple[str, dict[str, str]]] = []
        self.discover_page_size: int = 20
        self.discover_pages: dict[tuple[str, int], tuple[list[str], int] | tuple[list[str], int, int]] = {}
        self.discover_raw: dict[tuple[str, int], dict | tuple[int, dict]] = {}
        self.fail_discover_page: dict[int, tuple[int, dict[str, str]]] = {}
        self.rate_limit_remaining: int = 0
        self.watch_providers: dict[tuple[str, str], list[dict]] = {
            ("movie", "CH"): [
                {"provider_id": 8, "provider_name": "Netflix", "display_priority": 1, "display_priorities": {"CH": 1}},
                {"provider_id": 337, "provider_name": "Disney Plus", "display_priority": 2, "display_priorities": {"CH": 2}},
                {"provider_id": 210, "provider_name": "Sky Show", "display_priority": 5, "display_priorities": {"CH": 3}},
                {"provider_id": 119, "provider_name": "Amazon Prime Video", "display_priority": 4, "display_priorities": {"CH": 4}},
                {"provider_id": 2, "provider_name": "Apple TV", "display_priority": 6, "display_priorities": {"CH": 5}},
                {"provider_id": 621, "provider_name": "Blue TV", "display_priority": 9, "display_priorities": {"CH": 6}},
            ],
            ("tv", "CH"): [
                {"provider_id": 8, "provider_name": "Netflix", "display_priority": 1, "display_priorities": {"CH": 1}},
                {"provider_id": 337, "provider_name": "Disney Plus", "display_priority": 2, "display_priorities": {"CH": 2}},
                {"provider_id": 210, "provider_name": "Sky Show", "display_priority": 5, "display_priorities": {"CH": 3}},
                {"provider_id": 119, "provider_name": "Amazon Prime Video", "display_priority": 4, "display_priorities": {"CH": 4}},
                {"provider_id": 680, "provider_name": "Play Suisse", "display_priority": 10, "display_priorities": {"CH": 5}},
            ],
            ("movie", "DE"): [
                {"provider_id": 8, "provider_name": "Netflix", "display_priority": 1, "display_priorities": {"DE": 1}},
                {"provider_id": 337, "provider_name": "Disney Plus", "display_priority": 2, "display_priorities": {"DE": 2}},
                {"provider_id": 9, "provider_name": "Amazon Prime Video", "display_priority": 3, "display_priorities": {"DE": 3}},
                {"provider_id": 30, "provider_name": "WOW", "display_priority": 8, "display_priorities": {"DE": 4}},
            ],
            ("tv", "DE"): [
                {"provider_id": 8, "provider_name": "Netflix", "display_priority": 1, "display_priorities": {"DE": 1}},
                {"provider_id": 337, "provider_name": "Disney Plus", "display_priority": 2, "display_priorities": {"DE": 2}},
                {"provider_id": 9, "provider_name": "Amazon Prime Video", "display_priority": 3, "display_priorities": {"DE": 3}},
                {"provider_id": 30, "provider_name": "WOW", "display_priority": 8, "display_priorities": {"DE": 4}},
            ],
            ("movie", "US"): [
                {"provider_id": 8, "provider_name": "Netflix", "display_priority": 1, "display_priorities": {"US": 1}},
                {"provider_id": 9, "provider_name": "Amazon Prime Video", "display_priority": 2, "display_priorities": {"US": 2}},
            ],
            ("tv", "US"): [
                {"provider_id": 8, "provider_name": "Netflix", "display_priority": 1, "display_priorities": {"US": 1}},
                {"provider_id": 9, "provider_name": "Amazon Prime Video", "display_priority": 2, "display_priorities": {"US": 2}},
            ],
        }
        self.app = self._make_app()
        self.images_app = self._make_images()

    def add(self, kind: str, tmdb: str, title: str, date: str) -> None:
        self.titles[f"{kind}:{tmdb}"] = {"title": title, "date": date}

    def add_title(self, kind: str, tmdb: int, title: str, date: str, *, original: str | None = None,
                  popularity: float = 10.0, imdb: str | None = None, tvdb: int | None = None,
                  alt: tuple[str, ...] = (), poster: bool = True, seasons: list[tuple] = (),
                  genres: tuple[int, ...] = (18,), vote_average: float = 7.5, vote_count: int = 100,
                  availability: dict[str, dict[int, tuple[str, ...]]] | None = None) -> None:
        """kind is TMDB's: movie or tv. Genres are TMDB genre ids (18: Drama)."""
        self.catalog[f"{kind}:{tmdb}"] = {
            "kind": kind, "id": tmdb, "title": title, "original": original or title, "date": date,
            "popularity": popularity, "imdb": imdb, "tvdb": tvdb, "alt": list(alt), "genres": list(genres),
            "vote_average": vote_average, "vote_count": vote_count, "availability": availability or {},
            "poster": f"/p{kind}{tmdb}.jpg" if poster else None,
            "seasons": [{"season_number": n, "episode_count": count, "air_date": date, "poster_path": f"/p{tmdb}s{n}.jpg"}
                        for n, count, date in seasons],
        }

    def add_collection(self, collection_id: int, name: str, parts: list[tuple[int, str, str]],
                       textless: bool = True, english: tuple[str, list[str]] | None = None) -> None:
        """A movie collection (series): its movies belong to it; textless posters unless told otherwise. english: its
        name and its movies' titles in English, if they differ."""
        self.collections[collection_id] = {"name": name, "parts": parts, "textless": textless, "english": english}
        for movie_id, _, _ in parts:
            self.belongs[movie_id] = collection_id

    def _collection_images(self, collection_id: int) -> dict:
        entry = self.collections[collection_id]
        posters = [{"file_path": f"/collection-{collection_id}-de.jpg", "iso_639_1": "de", "vote_average": 5.8,
                    "vote_count": 4, "width": 1000, "height": 1500}]
        if entry["textless"]:
            posters += [
                {"file_path": f"/collection-{collection_id}-xx-a.jpg", "iso_639_1": None, "vote_average": 5.3,
                 "vote_count": 2, "width": 2000, "height": 3000},
                {"file_path": f"/collection-{collection_id}-xx-b.jpg", "iso_639_1": None, "vote_average": 5.1,
                 "vote_count": 1, "width": 1400, "height": 2100},
            ]
        backdrops = [{"file_path": f"/collection-{collection_id}-xx-backdrop.jpg", "iso_639_1": None,
                      "vote_average": 5.5, "vote_count": 3, "width": 3840, "height": 2160}]
        return {"id": collection_id, "posters": posters, "backdrops": backdrops}

    def _result(self, entry: dict, media_type: bool = False) -> dict:
        if entry["kind"] == "movie":
            row = {"id": entry["id"], "title": entry["title"], "original_title": entry["original"],
                   "release_date": entry["date"]}
        else:
            row = {"id": entry["id"], "name": entry["title"], "original_name": entry["original"],
                   "first_air_date": entry["date"]}
        row.update({"popularity": entry["popularity"], "vote_average": entry.get("vote_average", 7.5),
                    "vote_count": entry.get("vote_count", 100), "poster_path": entry["poster"]})
        if media_type:
            row["media_type"] = entry["kind"]
        return row

    @staticmethod
    def _words(text: str) -> set[str]:
        import re
        return {word for word in re.split(r"[^a-z0-9]+", text.lower()) if len(word) >= 3}

    def _search(self, kind: str, query: str, year: str | None) -> list[dict]:
        wanted = self._words(query)
        found = []
        for entry in self.catalog.values():
            if entry["kind"] != kind:
                continue
            names = [entry["title"], entry["original"], *entry["alt"]]
            if not any(wanted <= self._words(name) for name in names):
                continue
            if year and not (entry["date"] or "").startswith(str(year)):
                continue
            found.append(entry)
        found.sort(key=lambda entry: -entry["popularity"])
        return [self._result(entry) for entry in found]

    def _make_app(self) -> FastAPI:
        app = FastAPI()
        fake = self

        @app.middleware("http")
        async def auth(request: Request, call_next):
            ok = request.query_params.get("api_key") == fake.key or \
                request.headers.get("authorization") == f"Bearer {fake.key}"
            if not ok:
                return JSONResponse({"status_message": "Invalid API key"}, status_code=401)
            return await call_next(request)

        @app.get("/3/configuration")
        async def configuration():
            return {"images": {"base_url": fake.image_base}}

        @app.get("/3/find/{external}")
        async def find(external: str, request: Request):
            source = request.query_params.get("external_source")
            field = {"imdb_id": "imdb", "tvdb_id": "tvdb"}.get(source)
            hits = [entry for entry in fake.catalog.values() if field and str(entry.get(field)) == external]
            return {"movie_results": [fake._result(e) for e in hits if e["kind"] == "movie"],
                    "tv_results": [fake._result(e) for e in hits if e["kind"] == "tv"]}

        @app.get("/3/search/{kind}")
        async def search(kind: str, request: Request):
            query = request.query_params.get("query", "")
            year = request.query_params.get("year") or request.query_params.get("first_air_date_year")
            fake.searches.append(f"{kind}:{query}:{year or ''}")
            return {"page": 1, "results": fake._search(kind, query, year), "total_pages": 1}

        @app.get("/3/trending/{kind}/{window}")
        async def trending(kind: str, window: str):
            return fake._chart(f"/trending/{kind}/{window}", True)

        @app.get("/3/list/{list_id}")
        async def tmdb_list(list_id: str):
            if list_id not in fake.lists:
                return JSONResponse({"status_message": "not found"}, status_code=404)
            items = [fake._result(fake.catalog[key], True) for key in fake.lists[list_id] if key in fake.catalog]
            return {"id": int(list_id), "items": items, "total_pages": 1}

        @app.get("/3/{kind}/{tmdb}/alternative_titles")
        async def alternative_titles(kind: str, tmdb: str):
            entry = fake.catalog.get(f"{kind}:{tmdb}")
            titles = [{"iso_3166_1": "US", "title": title, "type": ""} for title in (entry or {}).get("alt", [])]
            return {"id": int(tmdb), "titles": titles} if kind == "movie" else {"id": int(tmdb), "results": titles}

        @app.get("/3/watch/providers/{kind}")
        async def watch_providers(kind: str, request: Request):
            if kind not in ("movie", "tv"):
                return JSONResponse({"status_message": "not found"}, status_code=404)
            query = {k: v for k, v in request.query_params.items() if k != "api_key"}
            fake.provider_queries.append((kind, query))
            if fake.rate_limit_remaining > 0:
                fake.rate_limit_remaining -= 1
                return JSONResponse({"status_message": "Rate limit exceeded"}, status_code=429,
                                    headers={"Retry-After": "0"})
            region = (query.get("watch_region") or "").upper()
            return {"results": list(fake.watch_providers.get((kind, region), []))}

        @app.get("/3/discover/{kind}")
        async def discover(kind: str, request: Request):
            if kind not in ("movie", "tv"):
                return JSONResponse({"status_message": "not found"}, status_code=404)
            query = {k: v for k, v in request.query_params.items() if k != "api_key"}
            fake.discover_queries.append((kind, query))
            if fake.rate_limit_remaining > 0:
                fake.rate_limit_remaining -= 1
                return JSONResponse({"status_message": "Rate limit exceeded"}, status_code=429,
                                    headers={"Retry-After": "0"})
            page = int(query.get("page") or 1)
            if page in fake.fail_discover_page:
                status, headers = fake.fail_discover_page[page]
                return JSONResponse({"status_message": f"error {status}"}, status_code=status, headers=headers)
            if (kind, page) in fake.discover_raw:
                raw = fake.discover_raw[(kind, page)]
                if isinstance(raw, tuple):
                    status, payload = raw
                    return JSONResponse(payload, status_code=status)
                return JSONResponse(raw, status_code=200)
            if (kind, page) in fake.discover_pages:
                entry = fake.discover_pages[(kind, page)]
                if len(entry) == 3:
                    keys, total_pages, total_results = entry
                else:
                    keys, total_pages = entry
                    total_results = sum(len(item[0]) for (k, _p), item in fake.discover_pages.items() if k == kind)
                rows = [fake._result(fake.catalog[key]) for key in keys if key in fake.catalog]
                return {"page": page, "results": rows, "total_pages": total_pages, "total_results": total_results}
            return fake._discover(kind, query, page)

        @app.get("/3/movie/{chart}")
        async def movie_chart(chart: str, request: Request):
            if chart.isdigit():
                return await details("movie", chart, request)
            return fake._chart(f"/movie/{chart}", False)

        @app.get("/3/tv/{chart}")
        async def tv_chart(chart: str, request: Request):
            if chart.isdigit():
                return await details("tv", chart, request)
            return fake._chart(f"/tv/{chart}", False)

        @app.get("/3/collection/{collection_id}/images")
        async def collection_images(collection_id: int):
            if collection_id not in fake.collections:
                return JSONResponse({"status_message": "not found"}, status_code=404)
            return fake._collection_images(collection_id)

        @app.get("/3/collection/{collection_id}")
        async def collection(collection_id: int, language: str = ""):
            entry = fake.collections.get(collection_id)
            if entry is None:
                return JSONResponse({"status_message": "not found"}, status_code=404)
            name, titles = entry["name"], [title for _, title, _ in entry["parts"]]
            if entry["english"] and language.startswith("en"):
                name, titles = entry["english"]
            parts = [{"id": movie_id, "title": title, "release_date": date, "poster_path": f"/pmovie{movie_id}.jpg"}
                     for title, (movie_id, _, date) in zip(titles, entry["parts"])]
            return {"id": collection_id, "name": name, "parts": parts, "poster_path": f"/pcollection{collection_id}.jpg"}

        @app.get("/3/{kind}/{tmdb}/images")
        async def images(kind: str, tmdb: str):
            posters = [
                {"file_path": f"/{kind}-{tmdb}-de.jpg", "iso_639_1": "de", "vote_average": 5.2, "vote_count": 3,
                 "width": 2000, "height": 3000},
                {"file_path": f"/{kind}-{tmdb}-en.jpg", "iso_639_1": "en", "vote_average": 5.6, "vote_count": 9,
                 "width": 2000, "height": 3000},
                {"file_path": f"/{kind}-{tmdb}-xx.jpg", "iso_639_1": None, "vote_average": 5.0, "vote_count": 1,
                 "width": 1000, "height": 1500},
            ]
            if f"{kind}:{tmdb}" in fake.no_textless:
                posters = [poster for poster in posters if poster["iso_639_1"]]
            return {"posters": posters}

        @app.get("/3/tv/{tmdb}/season/{number}/images")
        async def season_images(tmdb: str, number: int):
            return {"posters": [{"file_path": f"/tv-{tmdb}-s{number}.jpg", "iso_639_1": "en", "vote_average": 5,
                                 "vote_count": 2, "width": 1000, "height": 1500}]}

        @app.get("/3/{kind}/{tmdb}")
        async def details(kind: str, tmdb: str, request: Request = None):
            full = fake.catalog.get(f"{kind}:{tmdb}")
            if full:
                row = fake._result(full)
                row["external_ids"] = {"imdb_id": full["imdb"], "tvdb_id": full["tvdb"]}
                row["genres"] = [{"id": genre, "name": f"Genre {genre}"} for genre in full["genres"]]
                row["original_language"] = "en"
                if kind == "movie":
                    row["production_countries"] = [{"iso_3166_1": "US"}]
                    row["imdb_id"] = full["imdb"]
                else:
                    row["origin_country"] = ["US"]
                    row["number_of_seasons"] = len(full["seasons"]) or 2
                    row["seasons"] = full["seasons"]
                row["status"] = "Released" if kind == "movie" else "Returning Series"
                fake._belongs(kind, tmdb, row)
                return row
            entry = fake.titles.get(f"{kind}:{tmdb}")
            if not entry:
                if kind == "movie" and tmdb.isdigit() and int(tmdb) in fake.belongs:
                    return fake._belongs(kind, tmdb, {"id": int(tmdb), "title": f"Movie {tmdb}"})
                return JSONResponse({"status_message": "not found"}, status_code=404)
            if kind == "movie":
                return fake._belongs(kind, tmdb, {"id": int(tmdb), "title": entry["title"], "release_date": entry["date"]})
            return {"id": int(tmdb), "name": entry["title"], "first_air_date": entry["date"]}


        return app

    def _belongs(self, kind: str, tmdb: str, row: dict) -> dict:
        collection_id = self.belongs.get(int(tmdb)) if kind == "movie" and str(tmdb).isdigit() else None
        if collection_id is not None:
            row["belongs_to_collection"] = {"id": collection_id, "name": self.collections[collection_id]["name"],
                                            "poster_path": f"/collection-{collection_id}-de.jpg"}
        return row

    def _chart(self, path: str, media_type: bool) -> dict:
        keys = self.charts.get(path)
        if keys is None:
            return JSONResponse({"status_message": "not found"}, status_code=404)
        rows = [self._result(self.catalog[key], media_type) for key in keys if key in self.catalog]
        return {"page": 1, "results": rows, "total_pages": 1}

    def _discover(self, kind: str, query: dict[str, str], page: int) -> dict:
        date_field = "primary_release_date" if kind == "movie" else "first_air_date"
        gte = query.get(f"{date_field}.gte")
        lte = query.get(f"{date_field}.lte")
        min_score = float(query["vote_average.gte"]) if "vote_average.gte" in query else None
        min_votes = int(query["vote_count.gte"]) if "vote_count.gte" in query else None
        with_genres = query.get("with_genres") or ""
        or_genres = {int(g) for g in with_genres.split("|") if g.isdigit()} if "|" in with_genres else set()
        and_genres = {int(g) for g in with_genres.split(",") if g.isdigit()} if not or_genres and with_genres else set()
        region = query.get("watch_region") or ""
        providers = {int(p) for p in (query.get("with_watch_providers") or "").replace(",", "|").split("|") if p.isdigit()}
        monetization = {m for m in (query.get("with_watch_monetization_types") or "").replace(",", "|").split("|") if m}

        matched = []
        for entry in self.catalog.values():
            if entry["kind"] != kind:
                continue
            date_val = entry.get("date") or ""
            if gte and (not date_val or date_val < gte):
                continue
            if lte and (not date_val or date_val > lte):
                continue
            entry_genres = set(entry.get("genres") or ())
            if or_genres and not (entry_genres & or_genres):
                continue
            if and_genres and not (and_genres <= entry_genres):
                continue
            if min_score is not None and float(entry.get("vote_average", 7.5)) < min_score:
                continue
            if min_votes is not None and int(entry.get("vote_count", 100)) < min_votes:
                continue
            if region:
                regional = (entry.get("availability") or {}).get(region) or {}
                if not regional:
                    continue
                chosen = [offers for pid, offers in regional.items() if not providers or pid in providers]
                if not chosen:
                    continue
                if monetization and not any(set(offers) & monetization for offers in chosen):
                    continue
            matched.append(entry)

        sort_by = query.get("sort_by") or "popularity.desc"
        if sort_by == "vote_average.desc":
            matched.sort(key=lambda e: (-float(e.get("vote_average", 7.5)), -float(e["popularity"]), e["id"]))
        elif sort_by == "vote_count.desc":
            matched.sort(key=lambda e: (-int(e.get("vote_count", 100)), -float(e["popularity"]), e["id"]))
        elif sort_by in ("primary_release_date.desc", "first_air_date.desc"):
            matched.sort(key=lambda e: (e.get("date") or "", float(e["popularity"]), -e["id"]), reverse=True)
        elif sort_by in ("primary_release_date.asc", "first_air_date.asc"):
            matched.sort(key=lambda e: (e.get("date") or "9999-99-99", -float(e["popularity"]), e["id"]))
        else:
            matched.sort(key=lambda e: (-float(e["popularity"]), e["id"]))

        size = max(1, int(self.discover_page_size))
        total_pages = max(1, (len(matched) + size - 1) // size) if matched else 0
        start = (page - 1) * size
        page_rows = [self._result(entry) for entry in matched[start:start + size]]
        return {"page": page, "results": page_rows, "total_pages": total_pages, "total_results": len(matched)}

    def _make_images(self) -> FastAPI:
        app = FastAPI()

        @app.get("/t/p/{size}/{name}")
        async def image(size: str, name: str):
            label = "" if "-xx" in name else "TMDB"  # textless posters have no text
            return Response(poster_for(f"tmdb-{name}", label, thumb=size != "original"), media_type="image/jpeg")

        return app


class FakeFanart:
    def __init__(self, key: str = "fanart-key", assets: str = "https://fanart-assets.test"):
        self.key = key
        self.assets = assets
        self.app = self._make_app()
        self.assets_app = self._make_assets()

    def _make_app(self) -> FastAPI:
        app = FastAPI()
        fake = self

        @app.get("/v3/movies/{ident}")
        async def movie(ident: str, request: Request):
            if request.query_params.get("api_key") != fake.key:
                return JSONResponse({"status": "error"}, status_code=401)
            return {"name": "Film", "tmdb_id": ident, "movieposter": [
                {"id": "11", "url": f"{fake.assets}/fanart/movies/{ident}/movieposter/a.jpg", "lang": "00", "likes": "4"},
                {"id": "12", "url": f"{fake.assets}/fanart/movies/{ident}/movieposter/b.jpg", "lang": "de", "likes": "1"},
            ]}

        @app.get("/v3/tv/{ident}")
        async def tv(ident: str, request: Request):
            if request.query_params.get("api_key") != fake.key:
                return JSONResponse({"status": "error"}, status_code=401)
            return {"name": "Serie", "thetvdb_id": ident,
                    "tvposter": [{"id": "21", "url": f"{fake.assets}/fanart/tv/{ident}/tvposter/a.jpg", "lang": "en", "likes": "2"}],
                    "seasonposter": [
                        {"id": "31", "url": f"{fake.assets}/fanart/tv/{ident}/seasonposter/s1.jpg", "lang": "00", "likes": "1", "season": "1"},
                        {"id": "32", "url": f"{fake.assets}/fanart/tv/{ident}/seasonposter/s2.jpg", "lang": "en", "likes": "0", "season": "2"},
                    ]}

        return app

    def _make_assets(self) -> FastAPI:
        app = FastAPI()

        @app.get("/{kind}/{rest:path}")
        async def asset(kind: str, rest: str):
            return Response(poster_for(f"fanart-{rest}", "FANART", thumb=kind == "preview"), media_type="image/jpeg")

        return app


class FakeTvmaze:
    def __init__(self, base: str = "https://tvmaze.test"):
        self.base = base
        self.shows: dict[str, str] = {}  # tvdb -> tvmaze id
        self.status: dict[str, str] = {}  # tvdb -> "Ended" / "Running"
        self.lookups = 0
        self.app = self._make_app()

    def _make_app(self) -> FastAPI:
        app = FastAPI()
        fake = self

        @app.get("/lookup/shows")
        async def lookup(request: Request):
            tvdb = request.query_params.get("thetvdb")
            fake.lookups += 1
            if tvdb in fake.shows:
                return {"id": int(fake.shows[tvdb]), "name": "Serie", "status": fake.status.get(tvdb, "Running")}
            return JSONResponse({}, status_code=404)

        @app.get("/shows/{ident}/images")
        async def images(ident: str):
            return [{"id": 91, "type": "poster", "main": True, "resolutions": {
                "original": {"url": f"{fake.base}/img/{ident}-poster.jpg", "width": 680, "height": 1000},
                "medium": {"url": f"{fake.base}/img/{ident}-poster-m.jpg", "width": 210, "height": 295}}},
                {"id": 92, "type": "background", "main": False, "resolutions": {"original": {"url": f"{fake.base}/img/bg.jpg"}}}]

        @app.get("/shows/{ident}/seasons")
        async def seasons(ident: str):
            return [{"id": 100 + n, "number": n, "image": {"medium": f"{fake.base}/img/{ident}-s{n}-m.jpg",
                                                           "original": f"{fake.base}/img/{ident}-s{n}.jpg"}}
                    for n in (1, 2)]

        @app.get("/img/{name}")
        async def image(name: str):
            return Response(poster_for(f"tvmaze-{name}", "TVMAZE", thumb=name.endswith("-m.jpg")), media_type="image/jpeg")

        return app


class FakeDiscord:
    def __init__(self):
        self.messages: list[dict] = []
        self.avatars: list[str] = []
        self.app = self._make_app()

    def _make_app(self) -> FastAPI:
        app = FastAPI()
        fake = self

        @app.post("/api/webhooks/{hook_id}/{token}")
        async def webhook(request: Request):
            content_type = request.headers.get("content-type", "")
            if content_type.startswith("multipart/"):
                form = await request.form()
                payload = json.loads(form["payload_json"])
                files = [name for name in form.keys() if name.startswith("files[")]
                payload["_files"] = files
            else:
                payload = await request.json()
                payload["_files"] = []
            fake.messages.append(payload)
            return Response(status_code=204)

        @app.patch("/api/webhooks/{hook_id}/{token}")
        async def modify(request: Request):
            fake.avatars.append((await request.json())["avatar"])
            return {"id": request.path_params["hook_id"], "name": "Captain Hook"}

        return app

    def titles(self) -> list[str]:
        return [m["embeds"][0]["title"] for m in self.messages]


class FakeFlareSolverr:
    """Fetches through the fakes as if the browser had solved the challenge."""

    def __init__(self, apps):
        self.apps = apps  # host -> app (or one app for every host)
        self.calls = 0
        self.app = self._make_app()

    def app_for(self, host: str):
        return self.apps.get(host) if isinstance(self.apps, dict) else self.apps

    def _make_app(self) -> FastAPI:
        app = FastAPI()
        fake = self

        @app.post("/v1")
        async def v1(request: Request):
            body = await request.json()
            fake.calls += 1
            url = body["url"]
            cookies = {c["name"]: c["value"] for c in body.get("cookies", [])}
            cookies["cf_clearance"] = "ok"
            target = fake.app_for(urlsplit(url).hostname)
            if target is None:
                return {"status": "error", "message": "unknown host"}
            transport = httpx.ASGITransport(app=target)
            async with httpx.AsyncClient(transport=transport, cookies=cookies, follow_redirects=True) as client:
                response = await client.get(url)
            host = urlsplit(url).hostname
            return {"status": "ok", "message": "", "solution": {
                "url": str(response.url), "status": response.status_code, "response": response.text,
                "cookies": [{"name": "cf_clearance", "value": "ok", "domain": host, "path": "/"}],
                "userAgent": "Mozilla/5.0 (FlareSolverr)"}}

        return app


class Router(httpx.AsyncBaseTransport):
    """Send each request to the simulated service for its host."""

    def __init__(self, apps: dict[str, object]):
        self.transports = {host: httpx.ASGITransport(app=app) for host, app in apps.items()}
        self.log: list[str] = []
        # Services that answer, but wrongly: a pattern for the request, like r"GET plex\.test/library/sections", and a
        # function that gets the JSON or text the service sent and returns what arrives instead.
        self.wrong: dict[str, Callable[[Any], Any]] = {}

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        self.log.append(f"{request.method} {host}{request.url.path}")
        transport = self.transports.get(host)
        if transport is None:
            return httpx.Response(502, text=f"no fake for {host}", request=request)
        response = await transport.handle_async_request(request)
        change = next((change for pattern, change in self.wrong.items() if re.fullmatch(pattern, self.log[-1])), None)
        if change is None:
            return response
        text = (await response.aread()).decode()
        try:
            answer = change(json.loads(text))
        except ValueError:
            answer = change(text)
        kept = {name: value for name, value in response.headers.items() if name not in ("content-length", "content-type")}
        body = {"html": answer} if isinstance(answer, str) else {"json": answer}
        return httpx.Response(response.status_code, headers=kept, request=request, **body)
