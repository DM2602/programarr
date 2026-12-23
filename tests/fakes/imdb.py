"""IMDb's GraphQL interface as imdb.com uses it, and Kometa's repository with the hashes of its stored queries.

Written-out queries are read with a small parser, so a query IMDb could not read fails here too. Lists only
answer to the stored query's hash.
"""
from __future__ import annotations

import re

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response

_TOKEN = re.compile(r'\s*(?:,\s*)?("(?:[^"\\]|\\.)*"|[A-Za-z_]\w*|-?\d+(?:\.\d+)?|[{}()\[\]:])')
TITLE = {"id": None, "titleText": {"text": None}, "releaseYear": {"year": None}, "titleType": {"id": None}}


class _Query:
    """'{ field(argument: value) { field { … } } }' as (name, arguments, selection) triples."""

    def __init__(self, text: str):
        self.tokens = []
        place = 0
        while place < len(text.rstrip()):
            found = _TOKEN.match(text, place)
            if not found:
                raise ValueError(f"Syntax Error: unexpected {text[place:place + 10]!r}")
            self.tokens.append(found.group(1))
            place = found.end()

    def take(self, wanted: str | None = None) -> str:
        token = self.tokens.pop(0)
        if wanted and token != wanted:
            raise ValueError(f"Syntax Error: expected {wanted}, found {token}")
        return token

    def value(self):
        token = self.take()
        if token == "{":
            result = {}
            while self.tokens[0] != "}":
                key = self.take()
                self.take(":")
                result[key] = self.value()
            self.take("}")
            return result
        if token == "[":
            items = []
            while self.tokens[0] != "]":
                items.append(self.value())
            self.take("]")
            return items
        if token.startswith('"'):
            return token[1:-1].replace('\\"', '"')
        if re.fullmatch(r"-?\d+(\.\d+)?", token):
            return float(token) if "." in token else int(token)
        return ("word", token)

    def selection(self) -> list[tuple[str, dict, list]]:
        self.take("{")
        fields = []
        while self.tokens[0] != "}":
            name, arguments, inner = self.take(), {}, []
            if self.tokens[0] == ":":  # another name for the answer
                self.take(":")
                name = (name, self.take())
            if self.tokens[0] == "(":
                self.take("(")
                while self.tokens[0] != ")":
                    key = self.take()
                    self.take(":")
                    arguments[key] = self.value()
                self.take(")")
            if self.tokens[0] == "{":
                inner = self.selection()
            fields.append((name, arguments, inner))
        self.take("}")
        return fields


def _pick(data, selection: list):
    """Only what was asked for."""
    if data is None or not selection:
        return data
    if isinstance(data, list):
        return [_pick(row, selection) for row in data]
    picked = {}
    for name, _, inner in selection:
        shown, name = name if isinstance(name, tuple) else (name, name)
        if name not in data:
            raise ValueError(f"Field '{name}' is undefined")
        picked[shown] = _pick(data[name], inner)
    return picked


# Filters the fake knows: anything else is an error, like a misspelt filter at IMDb.
def _fits(row: dict, constraints: dict) -> bool:
    checks = {
        ("titleTypeConstraint", "anyTitleTypeIds"): lambda wanted: row["type"] in wanted,
        ("genreConstraint", "allGenreIds"): lambda wanted: set(wanted) <= row["genres"],
        ("genreConstraint", "excludeGenreIds"): lambda wanted: not row["genres"].intersection(wanted),
        ("keywordConstraint", "anyKeywords"): lambda wanted: bool(row["keywords"].intersection(wanted)),
        ("keywordConstraint", "allKeywords"): lambda wanted: set(wanted) <= row["keywords"],
        ("userRatingsConstraint", "ratingsCountRange"): lambda ends: ends.get("min", 0) <= row["votes"] <= ends.get("max", 1e9),
        ("userRatingsConstraint", "aggregateRatingRange"): lambda ends: ends.get("min", 0) <= row["rating"] <= ends.get("max", 10),
        ("releaseDateConstraint", "releaseDateRange"): lambda ends: ends.get("start", "") <= row["date"] <= ends.get("end", "9999"),
    }
    for name, parts in constraints.items():
        for part, value in parts.items():
            if (name, part) not in checks:
                raise ValueError(f"Field '{part}' is not defined by type '{name}'")
            if not checks[name, part](value):
                return False
    return True


class FakeImdb:
    def __init__(self) -> None:
        self.titles: dict[str, dict] = {}
        self.charts: dict[str, list[str]] = {}  # TOP_RATED_MOVIES -> IMDb ids in order
        self.lists: dict[str, dict] = {}  # ls… or ur… -> {"name", "ids", "private"}
        self.profiles: dict[str, str] = {}  # p.… -> ur…
        self.hashes = {"LIST_HASH": "", "WATCHLIST_HASH": ""}  # the ones IMDb takes; set by World
        self.published: dict[str, str] = {}  # what Kometa's repository says, if it differs
        self.page = 100  # titles per answer at most
        self.blocked = False  # CloudFront's refusal
        self.written_lists = True  # lists also answer to a query written out
        self.queries: list[dict] = []
        self.app = self._make_app()
        self.hashes_app = self._make_hashes()

    def add(self, imdb: str, title: str, year: int, kind: str = "movie", *, popularity: int = 100, rating: float = 7.0,
            votes: int = 10_000, genres: tuple[str, ...] = (), keywords: tuple[str, ...] = (), date: str | None = None) -> None:
        self.titles[imdb] = {"id": imdb, "title": title, "year": year, "type": kind, "popularity": popularity,
                             "rating": rating, "votes": votes, "genres": set(genres), "keywords": set(keywords),
                             "date": date or f"{year}-06-01"}

    def _title(self, imdb: str) -> dict:
        row = self.titles[imdb]
        return {"id": imdb, "titleText": {"text": row["title"]}, "releaseYear": {"year": row["year"]},
                "titleType": {"id": row["type"]}}

    def _pages(self, ids: list[str], first: int, after: str, wrap) -> dict:
        start = int(after) if after else 0
        end = start + min(first, self.page)
        return {"total": len(ids), "pageInfo": {"hasNextPage": end < len(ids), "endCursor": str(min(end, len(ids)))},
                "edges": [wrap(self._title(imdb)) for imdb in ids[start:end]]}

    def _written(self, text: str) -> dict:
        query = _Query(text)
        (name, arguments, inner), = query.selection()
        if name == "chartTitles":
            chart = arguments["chart"]["chartType"][1]
            ids = self.charts[chart][:arguments["first"]]
            return {name: _pick({"edges": [{"node": self._title(imdb)} for imdb in ids]}, inner)}
        if name == "userProfile":
            user = self.profiles.get(arguments["input"]["profileId"])
            return {name: _pick({"userId": user}, inner) if user else None}
        if name in ("list", "predefinedList") and self.written_lists:
            ref = arguments["id" if name == "list" else "userId"]
            if name == "predefinedList" and arguments["classType"] != ("word", "WATCH_LIST"):
                raise ValueError("Unknown list class")
            search = next(entry for entry in inner if entry[0] == "titleListItemSearch")[1]
            found = self._list(name, ref, search["first"], search.get("after", ""), search["sort"]["by"][1],
                               search["sort"]["order"][1], lambda title: {"title": title})
            return {name: _pick(found, inner)}
        if name == "advancedTitleSearch":
            rows = [row for row in self.titles.values() if _fits(row, arguments["constraints"])]
            sort, order = arguments["sort"]["sortBy"][1], arguments["sort"]["sortOrder"][1]
            key = {"POPULARITY": "popularity", "USER_RATING": "rating", "USER_RATING_COUNT": "votes",
                   "RELEASE_DATE": "date", "YEAR": "year"}[sort]
            rows.sort(key=lambda row: row[key], reverse={"ASC": False, "DESC": True}[order])
            return {name: _pick(self._pages([row["id"] for row in rows], arguments["first"], arguments.get("after", ""),
                                            lambda title: {"node": {"title": title}}), inner)}
        raise ValueError(f"Field '{name}' is undefined")

    def _stored(self, body: dict) -> dict:
        variables = body["variables"]
        kind, constant, root = {"TitleListMainPage": ("LIST_HASH", "lsConst", "list"),
                                "WatchListPageRefiner": ("WATCHLIST_HASH", "urConst", "predefinedList")}[body["operationName"]]
        if body["extensions"]["persistedQuery"] != {"version": 1, "sha256Hash": self.hashes[kind]}:
            raise _Error("PersistedQueryNotFound", "PERSISTED_QUERY_NOT_FOUND")
        return {root: self._list(root, variables[constant], variables["first"], variables.get("after", ""),
                                 variables["sort"]["by"], variables["sort"]["order"], lambda title: {"listItem": title})}

    def _list(self, root: str, ref: str, first: int, after: str, by: str, order: str, wrap) -> dict | None:
        found = self.lists.get(ref)
        if found is None:
            if root == "predefinedList":
                return None
            raise _Error("Resource not found", "RESOURCE_NOT_FOUND")
        if found.get("private"):
            raise _Error("Forbidden", "FORBIDDEN")
        assert (by, order) in (("LIST_ORDER", "ASC"), ("DATE_ADDED", "DESC"))
        ids = found["ids"] if by == "LIST_ORDER" else found["ids"][::-1]
        return {"id": ref, "name": {"originalText": found.get("name", "")},
                "titleListItemSearch": self._pages(ids, first, after, wrap)}

    def _make_app(self) -> FastAPI:
        app = FastAPI()
        fake = self

        @app.post("/")
        async def graphql(request: Request):
            if fake.blocked or not request.headers.get("x-imdb-client-name"):
                return Response("<H1>403 ERROR</H1>", status_code=403, headers={"server": "CloudFront"}, media_type="text/html")
            body = await request.json()
            fake.queries.append(body)
            try:
                data = fake._written(body["query"]) if "query" in body else fake._stored(body)
            except _Error as exc:
                return JSONResponse({"errors": [{"message": str(exc), "extensions": {"code": exc.code}}], "data": None})
            except (ValueError, KeyError) as exc:
                return JSONResponse({"errors": [{"message": str(exc), "extensions": {"code": "GRAPHQL_VALIDATION_FAILED"}}]},
                                    status_code=400)
            return {"data": data}

        return app

    def _make_hashes(self) -> FastAPI:
        app = FastAPI()

        @app.get("/{name}")
        async def digest(name: str):
            return PlainTextResponse(f"{self.published.get(name) or self.hashes[name]}\n")

        return app


class _Error(Exception):
    def __init__(self, message: str, code: str):
        super().__init__(message)
        self.code = code
