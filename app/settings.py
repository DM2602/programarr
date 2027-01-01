"""Settings live in the database as JSON values, with defaults here."""
from __future__ import annotations

import copy
import secrets
from typing import Any

from . import db

DISCORD_EVENTS = {
    "auto": "Poster set automatically (new title)",
    "season": "New season or pending movie: poster set from the linked set",
    "waiting": "New season or movie pending (no poster in the set yet)",
    "review": "New item in Review",
    "set_changed": "Linked set changed",
    "detect": "Match existing finished",
    "flow": "Flow made changes (Radarr, Sonarr, collections)",
    "flow_dry": "Dry run found changes",
    "collection": "Queued title added to its collection",
    "franchise": "Franchise poster set automatically",
    "error": "Errors (service unreachable, write or flow failed)",
}

# The <service>_enabled settings are the switches of app/services.py; None: nobody has used it yet.
DEFAULTS: dict[str, Any] = {
    "setup_done": False,
    # Plex
    "plex_url": "",
    "plex_token": "",
    "path_maps": [],
    # Files
    "naming_movie": "auto",
    "naming_show": "show",
    "naming_season": "folder",
    "keep_png": True,
    "conflicts": "archive",
    "unlock_fields": True,
    "verify_plex": True,
    "archive_keep": 10,
    "backup_posters": True,  # a copy of every poster file in /data/backup, put back when a file goes missing
    "plex_poster_files": "movies",  # titles without a file: save Plex' poster as file (off, movies, all)
    # MediUX (public API, no account)
    "mediux_enabled": True,
    "mediux_quality": "original",
    "mediux_api": "https://api.mediux.io",
    "mediux_site": "https://mediux.io",
    # ThePosterDB
    "tpdb_enabled": True,
    "tpdb_email": "",
    "tpdb_password": "",
    "tpdb_cookies": {},
    "tpdb_base": "https://theposterdb.com",
    "tpdb_delay": 1.5,
    "tpdb_pages": 2,
    "flaresolverr_enabled": None,
    "flaresolverr_url": "",
    # Other online sources
    "tmdb_enabled": None,
    "tmdb_key": "",
    "tmdb_api": "https://api.themoviedb.org/3",
    "tmdb_image": "https://image.tmdb.org/t/p",
    "tmdb_languages": "de,en,null",
    "fanart_enabled": None,
    "fanart_key": "",
    "fanart_client_key": "",
    "fanart_api": "https://webservice.fanart.tv/v3",
    "tvmaze_enabled": True,
    "tvmaze_api": "https://api.tvmaze.com",
    "allow_private_urls": False,
    # Lists
    "mdblist_enabled": None,
    "mdblist_key": "",
    "mdblist_api": "https://api.mdblist.com",
    "trakt_enabled": None,
    "trakt_client_id": "",
    "trakt_api": "https://api.trakt.tv",
    "flixpatrol_enabled": True,
    "flixpatrol_base": "https://flixpatrol.com",
    "flixpatrol_delay": 1.0,
    "imdb_enabled": True,
    "imdb_api": "https://api.graphql.imdb.com/",
    "imdb_hashes": "https://raw.githubusercontent.com/Kometa-Team/IMDb-Hash/master",  # names of IMDb's stored queries
    "letterboxd_enabled": True,
    "letterboxd_base": "https://letterboxd.com",
    "letterboxd_delay": 1.0,
    "ratings_days": 7,
    "runs_keep_days": 60,
    # Radarr and Sonarr (links now, flow outputs in phase 3)
    "radarr_enabled": None,
    "radarr_url": "",
    "radarr_external_url": "",
    "radarr_key": "",
    "sonarr_enabled": None,
    "sonarr_url": "",
    "sonarr_external_url": "",
    "sonarr_key": "",
    "arr_min_free_gb": 200,  # flows add nothing to a root folder with less free space, 0 = no minimum
    "arr_daily_limit": 40,  # new titles a day from all flows together, 0 = no limit
    # Tautulli and Tracearr (what was watched, list sources)
    "tautulli_enabled": None,
    "tautulli_url": "",
    "tautulli_key": "",
    "tracearr_enabled": None,
    "tracearr_url": "",
    "tracearr_key": "",
    # Collections
    "queue_days": 30,  # titles in Radarr or Sonarr wait this long for Plex, 0 = no limit
    "franchise_posters": True,  # posters drawn here for Plex' franchises (with automation on, right away)
    "franchise_label": "",  # the word below the divider; empty: the one Plex appends to the names (Filmreihe)
    "awards_url": "https://raw.githubusercontent.com/Kometa-Team/IMDb-Awards/master",  # Kometa's IMDb award data
    # Poster automation is opt-in.
    "automation": False,
    "designers": [],
    "use_mediux_follows": True,
    "source_order": ["mediux", "tpdb"],
    "auto_new": True,
    "auto_require_complete": True,
    "auto_count_specials": False,
    "auto_collection_consistency": True,
    "poll_minutes": 15,
    "folder_check_hours": 24,
    "set_check_hours": 24,
    "wait_max_days": 180,
    "set_changes": "notify",
    "detect_movies": True,
    # Notifications and interfaces
    "discord_enabled": None,
    "discord_webhook": "",
    "discord_events": {key: key != "flow_dry" for key in DISCORD_EVENTS},
    "base_url": "",
    "hook_token": "",
    # Internal state
    "naming_detected": {},
    "mediux_follows": {"follow": [], "hide": [], "at": 0},
    "mediux_account": {},  # the MediUX sign-in with its tokens (sources/mediux_account.py)
    "last_sync": 0,
    "last_set_check": 0,
    "last_folder_check": 0,
    "discord_avatar_for": "",
    "franchise_libraries": {},  # library key -> when Programarr first listed its franchises
    "last_schedule_check": 0,  # collections' dates and weekdays
    "overlay_day": "",  # the day the status bands were last brought up to date
    "arr_added": {},  # how many titles flows added to Radarr and Sonarr on a day: {"day", "count"}
    "arr_no_room": [],  # root folders Discord heard of: too little free space for new titles
}

SECRETS = {
    "plex_token",
    "tpdb_password",
    "tmdb_key",
    "fanart_key",
    "fanart_client_key",
    "discord_webhook",
    "mdblist_key",
    "trakt_client_id",
    "radarr_key",
    "sonarr_key",
    "tautulli_key",
    "tracearr_key",
}

INTERNAL = {"naming_detected", "mediux_follows", "mediux_account", "last_sync", "last_set_check", "last_folder_check", "tpdb_cookies",
            "discord_avatar_for", "franchise_libraries", "awards_url", "imdb_api", "imdb_hashes", "letterboxd_base",
            "last_schedule_check", "overlay_day", "arr_added", "arr_no_room"}

FIXED_URLS = frozenset({
    "mediux_api", "mediux_site", "tpdb_base", "tmdb_api", "tmdb_image",
    "fanart_api", "tvmaze_api", "mdblist_api", "trakt_api", "flixpatrol_base",
})

_cache: dict[str, Any] | None = None


def _load() -> dict[str, Any]:
    global _cache
    if _cache is None:
        values = copy.deepcopy(DEFAULTS)
        for row in db.get().query("SELECT key, value FROM settings"):
            if row["key"] in DEFAULTS:
                values[row["key"]] = db.loads(row["value"], DEFAULTS[row["key"]])
        if not values.get("hook_token"):
            values["hook_token"] = secrets.token_urlsafe(24)
            db.get().upsert("settings", ("key",), {"key": "hook_token", "value": db.dumps(values["hook_token"])})
        if isinstance(values.get("discord_events"), dict):
            merged = dict(DEFAULTS["discord_events"])
            merged.update({k: bool(v) for k, v in values["discord_events"].items() if k in DISCORD_EVENTS})
            values["discord_events"] = merged
        _cache = values
    return _cache


def reset_cache() -> None:
    global _cache
    _cache = None


def get(key: str) -> Any:
    if key not in DEFAULTS:
        raise KeyError(key)
    return copy.deepcopy(_load()[key])


def all_values() -> dict[str, Any]:
    return copy.deepcopy(_load())


def set(key: str, value: Any) -> None:  # noqa: A001 - mirrors get()
    if key not in DEFAULTS:
        raise KeyError(key)
    db.get().upsert("settings", ("key",), {"key": key, "value": db.dumps(value)})
    _load()[key] = copy.deepcopy(value)


def update(values: dict[str, Any]) -> None:
    """Several settings at once: all of them or none."""
    for key in values:
        if key not in DEFAULTS:
            raise KeyError(key)
    database = db.get()
    with database.transaction():
        for key, value in values.items():
            database.upsert("settings", ("key",), {"key": key, "value": db.dumps(value)})
    cached = _load()
    for key, value in values.items():
        cached[key] = copy.deepcopy(value)


def public_view() -> dict[str, Any]:
    """Settings for the UI: secrets are reported as set/unset only."""
    view = {}
    for key, value in _load().items():
        if key in INTERNAL:
            continue
        if key in SECRETS:
            view[key] = bool(value)
        else:
            view[key] = copy.deepcopy(value)
    return view
