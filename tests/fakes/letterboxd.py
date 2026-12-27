"""Letterboxd's pages in the markup of December 2026: charts, lists, watchlists, films of a member, the RSS feed
and film pages with their links to TMDB and IMDb. Short addresses (boxd.it) redirect."""
from __future__ import annotations

import json
from html import escape

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from .lists import CHALLENGE

SCRIPT = '<script src="/cdn-cgi/challenge-platform/scripts/jsd/main.js"></script>'
PRIVATE = (f'<!DOCTYPE html><html><head><title>Letterboxd</title>{SCRIPT}</head><body><section class="message">'
           "<strong>Sorry, that resource is classified.</strong> Shall we play a game, Professor Falken?</section></body></html>")


class FakeLetterboxd:
    def __init__(self) -> None:
        self.films: dict[str, dict] = {}  # slug -> title, year and what its page links to
        self.charts: dict[str, list[str]] = {}  # "popular/this/week" -> slugs
        self.pages: dict[str, dict] = {}  # "name/list/slug", "name/watchlist", … -> {"title", "slugs", "private"}
        self.feeds: dict[str, list[dict]] = {}
        self.short: dict[str, str] = {}  # boxd.it/x -> path
        self.per_page = 72
        self.challenge = False  # a Cloudflare check unless the clearance cookie is sent
        self.requests: list[str] = []
        self.app = self._make_app()
        self.short_app = self._make_short()

    def add(self, slug: str, title: str, year: int | None, *, tmdb: int | None = None, kind: str = "movie",
            imdb: str | None = None) -> None:
        self.films[slug] = {"title": title, "year": year, "tmdb": tmdb, "kind": kind, "imdb": imdb}

    def _poster(self, slug: str) -> str:
        film = self.films[slug]
        name = escape(f"{film['title']} ({film['year']})" if film["year"] else film["title"])
        uid = escape(json.dumps({"lid": "abc", "uid": f"film:{abs(hash(slug)) % 90000 + 1}", "type": "film"}))
        return (f'<div class="react-component" data-component-class="LazyPoster" data-item-name="{name}" '
                f'data-item-slug="{slug}" data-item-link="/film/{slug}/" data-item-full-display-name="{name}" '
                f"data-postered-identifier='{uid}' data-target-link=\"/film/{slug}/\"> <div class=\"poster film-poster\"> "
                f'<img src="https://s.ltrbxd.test/empty.png" class="image" alt="{escape(film["title"])}"/> '
                '<span class="frame"><span class="frame-title"></span></span> </div> </div>')

    def _grid(self, slugs: list[str], number: int, path: str) -> str:
        chosen = slugs[(number - 1) * self.per_page: number * self.per_page]
        items = "".join(f'<li class="griditem">{self._poster(slug)}</li>' for slug in chosen)
        more = number * self.per_page < len(slugs)
        following = f'<div class="paginate-nextprev"><a class="next" href="/{path}/page/{number + 1}/">Older</a></div>' if more else ""
        empty = "" if slugs else '<p class="body-text">No films yet</p>'
        return f'<div class="poster-grid"><ul class="grid -p70">{items}</ul></div>{empty}{following}'

    def _page(self, title: str, body: str) -> HTMLResponse:
        # Another list's covers beside the films and in the share dialog: no part of the list.
        other = next(iter(self.films), None)
        beside = (f'<aside class="sidebar"><ul class="posterlist"><li>{self._poster(other)}</li></ul></aside>'
                  f'<figure class="poster-list"><li>{self._poster(other)}</li></figure>') if other else ""
        return HTMLResponse(f'<!DOCTYPE html><html><head><meta property="og:title" content="&#8206;{escape(title)}">{SCRIPT}</head>'
                            f'<body class="list-page"><h1>{escape(title)}</h1>{beside}{body}</body></html>')

    def _make_app(self) -> FastAPI:
        app = FastAPI()
        fake = self

        @app.middleware("http")
        async def cloudflare(request: Request, call_next):
            fake.requests.append(request.url.path)
            if fake.challenge and request.cookies.get("cf_clearance") != "ok":
                return HTMLResponse(CHALLENGE, status_code=403, headers={"cf-mitigated": "challenge"})
            return await call_next(request)

        @app.get("/csi/films/films-browser-list/{path:path}")
        async def chart(path: str):
            path, _, number = path.strip("/").partition("/page/")
            if path not in fake.charts:
                return HTMLResponse("<h1>404</h1>", status_code=404)
            return HTMLResponse(fake._grid(fake.charts[path], int(number or 1), f"films/{path}"))

        @app.get("/film/{slug}/")
        async def film(slug: str):
            entry = fake.films.get(slug)
            if not entry:
                return HTMLResponse("<h1>404</h1>", status_code=404)
            section = "movie" if entry["kind"] == "movie" else "tv"
            links = (f'<a href="https://www.themoviedb.org/{section}/{entry["tmdb"]}/" data-track-action="TMDB">TMDB</a>'
                     if entry["tmdb"] else "")
            links += (f'<a href="http://www.imdb.com/title/{entry["imdb"]}/maindetails" data-track-action="IMDb">IMDb</a>'
                      if entry["imdb"] else "")
            data = f' data-tmdb-type="{section}" data-tmdb-id="{entry["tmdb"]}"' if entry["tmdb"] else ""
            return HTMLResponse(f"<!DOCTYPE html><html><head>{SCRIPT}</head><body class=\"film\"{data}>"
                                f'<h1 class="primaryname">{escape(entry["title"])}</h1><p class="text-footer">{links}</p></body></html>')

        @app.get("/{user}/rss/")
        async def rss(user: str):
            if user not in fake.feeds:
                return HTMLResponse("<h1>404</h1>", status_code=404)
            items = []
            for row in fake.feeds[user]:
                if "list" in row:
                    items.append(f"<item><title>{escape(row['list'])}</title><guid isPermaLink=\"false\">letterboxd-list-1</guid></item>")
                    continue
                watched = f"<letterboxd:watchedDate>{row['watched']}</letterboxd:watchedDate>" if row.get("watched") else ""
                tmdb = f"<tmdb:{row.get('tag', 'movieId')}>{row['tmdb']}</tmdb:{row.get('tag', 'movieId')}>" if row.get("tmdb") else ""
                items.append(
                    f"<item><title>{escape(row['title'])}, {row['year']} - ★★★★</title>"
                    f"<link>https://letterboxd.com/{user}/film/x/</link><pubDate>{row.get('pub', 'Tue, 15 Dec 2026 09:00:00 +1300')}</pubDate>"
                    f"{watched}<letterboxd:rewatch>No</letterboxd:rewatch><letterboxd:filmTitle>{escape(row['title'])}</letterboxd:filmTitle>"
                    f"<letterboxd:filmYear>{row['year']}</letterboxd:filmYear>{tmdb}</item>")
            return Response('<?xml version="1.0" encoding="utf-8"?><rss version="2.0" xmlns:letterboxd="https://letterboxd.com" '
                            'xmlns:tmdb="https://themoviedb.org"><channel><title>Letterboxd</title>'
                            f'{"".join(items)}</channel></rss>', media_type="application/rss+xml")

        @app.get("/{path:path}")
        async def member(path: str):
            path, _, number = path.strip("/").partition("/page/")
            found = fake.pages.get(path)
            if found is None:
                return HTMLResponse("<h1>Sorry, we can’t find the page you’ve requested.</h1>", status_code=404)
            if found.get("private"):
                return HTMLResponse(PRIVATE, status_code=403)
            return fake._page(found["title"], fake._grid(found["slugs"], int(number or 1), path))

        return app

    def _make_short(self) -> FastAPI:
        app = FastAPI()

        @app.get("/{code}")
        async def redirect(code: str):
            if code not in self.short:
                return HTMLResponse("<h1>404</h1>", status_code=404)
            return RedirectResponse(f"https://letterboxd.com/{self.short[code]}/", status_code=301)

        return app
