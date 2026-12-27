"""Tautulli's API v2 with the two commands Programarr uses."""
from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse


class FakeTautulli:
    def __init__(self, key: str = "tautulli-key"):
        self.key = key
        self.enabled = True
        self.rows: dict[str, list[dict]] = {}  # "movies" | "tv" -> rows in any order
        self.as_list = False  # older versions send all cards, whatever was asked for
        self.queries: list[dict] = []
        self.app = self._make_app()

    def watched(self, kind: str, rating_key: int, title: str, year: int, *, users: int, plays: int, hours: float,
                section: int, live: int = 0, guid: str = "") -> None:
        """kind: movies or tv. For shows Tautulli gives the show's number, but an episode's year."""
        self.rows.setdefault(kind, []).append({
            "title": title, "year": year, "users_watched": users, "total_plays": plays, "total_duration": int(hours * 3600),
            "rating_key": rating_key, "section_id": section, "live": live, "guid": guid,
            "media_type": "movie" if kind == "movies" else "episode"})

    def _card(self, stat: str, query: dict) -> dict:
        popular, kind = stat.startswith("popular"), stat.split("_")[1]
        by = "total_duration" if query.get("stats_type") == "duration" else "total_plays"
        rows = [row for row in self.rows.get(kind, [])
                if not query.get("section_id") or str(row["section_id"]) == query["section_id"]]
        rows.sort(key=lambda row: (-row["users_watched"] if popular else 0, -row[by]))
        shown = []
        for row in rows[:int(query.get("stats_count", 10))]:
            shown.append({**row, "users_watched": row["users_watched"] if popular else ""})
            if popular:
                shown[-1].pop("total_duration")
        return {"stat_id": stat, "stat_title": stat, "rows": shown, **({} if popular else {"stat_type": by})}

    def _make_app(self) -> FastAPI:
        app = FastAPI()
        fake = self

        def answer(data=None, result: str = "success", message: str | None = None, status: int = 200):
            return JSONResponse({"response": {"result": result, "message": message, "data": data or {}}}, status_code=status)

        @app.get("/api/v2")
        async def api(request: Request):
            query = dict(request.query_params)
            if not fake.enabled:
                return answer(result="error", message="API not enabled", status=404)
            if query.pop("apikey", None) != fake.key:
                return answer(result="error", message="Invalid apikey", status=401)
            fake.queries.append(query)
            if query["cmd"] == "get_tautulli_info":
                return answer({"tautulli_version": "v2.19.2", "tautulli_install_type": "docker"})
            if query["cmd"] == "get_home_stats":
                if fake.as_list:
                    return answer([fake._card(stat, query) for stat in ("top_movies", "popular_movies", "top_tv", "popular_tv")])
                return answer(fake._card(query["stat_id"], query))
            return answer(result="error", message=f"Unknown command: {query['cmd']}", status=400)

        return app
