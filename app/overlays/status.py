"""The status band: new episodes, seasons and shows, finales, the next episode or season, new releases.

Shows take their dates from Sonarr's calendar (one request for the weeks around today), movies their release
day from Radarr's movie list. The dates stay with the titles (items.dates), so previews and later runs have
them, and a run while Sonarr or Radarr is down keeps the last ones. The text follows today's date: "NEXT
EPISODE FRIDAY" turns into "NEXT EPISODE TOMORROW", and a new episode is no longer new after the days set.

One band per poster; the first that applies wins:
  1. a season (or a show) whose first episode aired within the days set: NEW SEASON (NEW SHOW)
  2. the latest episode within those days is a season or series finale: SEASON FINALE, SERIES FINALE
  3. other episodes within those days: NEW EPISODE, or NEW EPISODES for more than one
  4. the next monitored episode within the countdown: NEXT EPISODE, or RETURNS for a season's first episode,
     with TODAY, TOMORROW, the weekday, or the date in full, short or as numbers
Only episodes that are there (a file in Sonarr) count as new. Movies: NEW RELEASE for the days after their
digital or physical release.
"""
from __future__ import annotations

import datetime as dt
import logging

from .. import cache, db
from ..arr import client as arr
from ..arr import library as arr_library
from ..util import event

log = logging.getLogger("programarr.overlays")

NEW_DAYS = (3, 7, 14, 30)
COUNTDOWN_DAYS = (14, 30, 60)
LANGUAGES = ("en", "de")
DATES = ("full", "short", "numeric")  # December 9, Dec 9, 12/9; 9. Dezember, 9. Dez., 9.12.
LOOK_BACK = max(NEW_DAYS) + 1  # days of Sonarr's calendar before today
LOOK_AHEAD = max(COUNTDOWN_DAYS) + 1
RECENT = 12  # episodes kept per show
VIEW_SECONDS = 15 * 60  # the Overlays page asks again after this; runs always ask

TEXTS = {
    "en": {
        "new_episode": "NEW EPISODE", "new_episodes": "NEW EPISODES", "new_season": "NEW SEASON",
        "new_show": "NEW SHOW", "season_finale": "SEASON FINALE", "series_finale": "SERIES FINALE",
        "new_release": "NEW RELEASE",
        "next_episode": "NEXT EPISODE {when}", "returns": "RETURNS {when}", "premieres": "PREMIERES {when}",
        "today": "TODAY", "tomorrow": "TOMORROW", "weekday": "{day}",
        "date": "{month} {number}", "numeric": "{month}/{number}",
        "weekdays": ("MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY"),
        "months": ("JANUARY", "FEBRUARY", "MARCH", "APRIL", "MAY", "JUNE", "JULY", "AUGUST", "SEPTEMBER",
                   "OCTOBER", "NOVEMBER", "DECEMBER"),
        "short": ("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"),
    },
    "de": {
        "new_episode": "NEUE FOLGE", "new_episodes": "NEUE FOLGEN", "new_season": "NEUE STAFFEL",
        "new_show": "NEUE SERIE", "season_finale": "STAFFELFINALE", "series_finale": "SERIENFINALE",
        "new_release": "NEU ERSCHIENEN",
        "next_episode": "NÄCHSTE FOLGE {when}", "returns": "NEUE STAFFEL {when}", "premieres": "START {when}",
        "today": "HEUTE", "tomorrow": "MORGEN", "weekday": "AM {day}",
        "date": "AM {number}. {month}", "numeric": "AM {number}.{month}.",
        "weekdays": ("MONTAG", "DIENSTAG", "MITTWOCH", "DONNERSTAG", "FREITAG", "SAMSTAG", "SONNTAG"),
        "months": ("JANUAR", "FEBRUAR", "MÄRZ", "APRIL", "MAI", "JUNI", "JULI", "AUGUST", "SEPTEMBER",
                   "OKTOBER", "NOVEMBER", "DEZEMBER"),
        "short": ("JAN.", "FEB.", "MÄRZ", "APR.", "MAI", "JUNI", "JULI", "AUG.", "SEPT.", "OKT.", "NOV.",
                  "DEZ."),
    },
}
FINALES = ("season", "series")  # Sonarr also knows "midseason": shown as a new episode


def current_day() -> dt.date:
    """Today in the container's time zone."""
    return dt.datetime.now(dt.UTC).astimezone().date()


def service_for(kind: str) -> str:
    return "sonarr" if kind == "show" else "radarr"


def configured(kind: str) -> bool:
    return arr.configured(service_for(kind))


# -- dates from Sonarr and Radarr --------------------------------------------------------------------------
def _moment(value) -> dt.datetime | None:
    if not value:
        return None
    try:
        moment = dt.datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=dt.UTC)


def _day(value) -> dt.date | None:
    try:
        return dt.date.fromisoformat(str(value)[:10]) if value else None
    except ValueError:
        return None


def show_dates(series: dict[int, dict], episodes: list[dict], now: dt.datetime) -> dict[int, dict]:
    """Per TVDB ID: the recent episodes with a file [season, episode, day, finale], the days each season's
    first episode aired, and the next monitored episode without a file [season, episode, day, moment].
    Days are in the container's time zone, as people see them."""
    by_id = {row["id"]: tvdb for tvdb, row in series.items() if row.get("id") is not None}
    result: dict[int, dict] = {tvdb: {"recent": [], "premieres": {}, "next": None} for tvdb in series}
    for episode in episodes:
        tvdb = by_id.get(episode.get("seriesId"))
        season, number = episode.get("seasonNumber"), episode.get("episodeNumber")
        moment = _moment(episode.get("airDateUtc"))
        if tvdb is None or not season or not number or moment is None:
            continue  # specials and episodes without a date stay out
        facts = result[tvdb]
        day = moment.astimezone().date().isoformat()
        if moment <= now:
            if number == 1:
                facts["premieres"][str(season)] = day
            if episode.get("hasFile"):
                finale = episode.get("finaleType")
                facts["recent"].append([season, number, day, finale if finale in FINALES else None])
        elif episode.get("monitored") and not episode.get("hasFile"):
            current = facts["next"]
            if current is None or moment.isoformat() < current[3]:
                facts["next"] = [season, number, day, moment.isoformat()]
    for facts in result.values():
        facts["recent"] = sorted(facts["recent"], key=lambda row: (row[2], row[0], row[1]))[-RECENT:]
    return result


async def _fetch(kind: str, fresh: bool) -> dict[int, dict]:
    if kind == "movie":
        movies = await arr_library.index("radarr", fresh=fresh)
        return {tmdb: {"released": row.get("released")} for tmdb, row in movies.items()}
    series = await arr_library.index("sonarr", fresh=fresh)
    now = dt.datetime.now(dt.UTC)
    episodes = await arr.get("sonarr", "/calendar", {
        "start": (now - dt.timedelta(days=LOOK_BACK)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "end": (now + dt.timedelta(days=LOOK_AHEAD)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "unmonitored": "true",
    })
    return show_dates(series, [row for row in episodes or [] if isinstance(row, dict)], now)


async def refresh(library_key: str, kind: str, fresh: bool = True) -> dict:
    """Ask Sonarr (shows) or Radarr (movies) for the library's dates; without fresh, at most every 15 minutes."""
    service = service_for(kind)
    if not arr.configured(service):
        return {"configured": False}
    key = f"overlays:dates:{library_key}"
    if not fresh and cache.get(key):
        return {"configured": True, "cached": True}
    try:
        dates = await _fetch(kind, fresh)
    except arr.ArrError as exc:
        if cache.get(f"overlays:dates-error:{library_key}") != str(exc):
            event("warning", "overlays", f"Status band: {exc}")
        cache.put(f"overlays:dates-error:{library_key}", str(exc), 86400)
        cache.put(key, 1, 60)  # the page asks again in a minute
        return {"configured": True, "error": str(exc)}
    cache.put(f"overlays:dates-error:{library_key}", "", 60)
    id_field = "tvdb_id" if kind == "show" else "tmdb_id"
    database = db.get()
    items = database.query(f"SELECT key, {id_field} AS external FROM items WHERE library_key=? AND type=? AND gone=0",
                           (library_key, kind))
    now = db.now()
    found = 0
    with database.transaction():
        for item in items:
            try:
                facts = dates.get(int(item["external"])) if item["external"] else None
            except (TypeError, ValueError):
                facts = None
            found += facts is not None
            database.execute("UPDATE items SET dates=?, dates_at=? WHERE key=?",
                             (db.dumps(facts or {}), now, item["key"]))
    cache.put(key, 1, VIEW_SECONDS)
    return {"configured": True, "titles": found}


def error(library_key: str) -> str | None:
    """Why the last request for the library's dates failed; the dates before it stay."""
    return cache.get(f"overlays:dates-error:{library_key}") or None


# -- what the band says --------------------------------------------------------------------------------------
def when(day: dt.date, today: dt.date, language: str, dates: str = "full") -> str:
    """TODAY, TOMORROW, the weekday within the week, else the date: full, short or as numbers."""
    texts = TEXTS[language]
    ahead = (day - today).days
    if ahead <= 0:
        return texts["today"]
    if ahead == 1:
        return texts["tomorrow"]
    if ahead < 7:
        return texts["weekday"].format(day=texts["weekdays"][day.weekday()])
    if dates == "numeric":
        return texts["numeric"].format(month=day.month, number=day.day)
    months = texts["short" if dates == "short" else "months"]
    return texts["date"].format(month=months[day.month - 1], number=day.day)


def facts_of(item: dict) -> dict:
    value = item.get("dates")
    if isinstance(value, dict):
        return value
    return db.loads(value, {}) or {} if value else {}


def label(item: dict, options: dict, day: dt.date | None = None) -> tuple[str, str] | None:
    """(state, text) for the band: state new, finale or countdown; None when nothing applies."""
    status = options.get("status") or {}
    if not status.get("on"):
        return None
    facts = facts_of(item)
    if not facts:
        return None
    today = day or current_day()
    texts = TEXTS[status["language"]]
    days = status["new_days"]

    def is_new(value) -> bool:
        day = _day(value)
        return day is not None and 0 <= (today - day).days < days

    if item.get("type") == "movie":
        if status["new"] and is_new(facts.get("released")):
            return "new", texts["new_release"]
        return None
    recent = [row for row in facts.get("recent") or [] if is_new(row[2])]
    if recent:
        season, _, _, finale = recent[-1]
        if status["new"] and is_new((facts.get("premieres") or {}).get(str(season))):
            return "new", texts["new_show" if season == 1 else "new_season"]
        if status["finale"] and finale in FINALES:
            return "finale", texts[f"{finale}_finale"]
        if status["new"]:
            return "new", texts["new_episodes" if len(recent) > 1 else "new_episode"]
    upcoming = facts.get("next")
    if status["countdown"] and upcoming:
        season, number, day_text = upcoming[0], upcoming[1], upcoming[2]
        day = _day(day_text)
        if day and 0 <= (day - today).days <= status["countdown_days"]:
            key = "next_episode" if number != 1 else "premieres" if season == 1 else "returns"
            return "countdown", texts[key].format(when=when(day, today, status["language"], status["dates"]))
    return None
