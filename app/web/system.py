"""App-wide API: status, dashboard, jobs, logs, settings, database backups, setup and connection tests."""
from __future__ import annotations

import asyncio
import math
import secrets

from fastapi import APIRouter, HTTPException, Request

from .. import arr, config, db, db_backup, http, jobs, notify, services, settings
from ..plex import Plex, PlexError
from ..posters import backup, library, tasks, views
from ..collections import franchises
from ..collections import store as collection_store
from ..flows import schedule as schedules
from ..flows import store as flow_store
from ..lists import exclusions as exclusion_sync
from ..lists import runs as list_runs
from ..lists import tautulli, tracearr, trakt
from ..media import mdblist
from ..posters.sources import fanart, mediux, mediux_account, tmdb, tpdb
from ..posters.sources.base import SourceError
from ..util import event, safe_http_url, same_origin
from .common import job_row, start_job
from .schemas import (DatabaseBackups, DatabaseRestore, EnabledBody, Follows, Job, JobStarted, Libraries, LogPage,
                      MediuxAccount, Ok, Overview, PathCheck, Saved, SettingsView, Status, TestBody, TestResult)

router = APIRouter(prefix="/api", tags=["system"])

JOB_FIELDS = "id, kind, title, status, done, total, message"


# -- status and dashboard --------------------------------------------------------------
@router.get("/status", response_model=Status)
async def status():
    running = db.get().query(f"SELECT {JOB_FIELDS} FROM jobs WHERE status IN ('queued','running') ORDER BY id")
    return {
        "version": config.VERSION,
        "setup_done": settings.get("setup_done"),
        "automation": settings.get("automation"),
        "last_sync": settings.get("last_sync") or 0,
        "counts": {**views.counts(), "match_open": list_runs.problem_count(), "queue": collection_store.counts()["queued"]},
        "jobs": running,
    }


def _schedule(now: int) -> list[dict]:
    rows = jobs.schedule(now)
    if any(arr.configured(service) for service in exclusion_sync.SERVICES):
        last = (exclusion_sync.last_sync() or {}).get("at")
        started = int(jobs.runner.last_maintenance)
        rows.append({"key": "exclusions", "label": "Exclusion sync", "interval": jobs.MAINTENANCE_SECONDS,
                     "last": last, "next": started + jobs.MAINTENANCE_SECONDS if started else None, "state": "on"})
    rows.append({"key": "database", "label": "Database backup", "interval": 86400,
                 "last": settings.get("last_database_backup") or None, "next": db_backup.next_at(now), "state": "on"})
    for row in db.get().query("SELECT h.*, l.title FROM hub_libraries h JOIN libraries l ON l.key=h.library_key "
                              "WHERE h.rotation IS NOT NULL ORDER BY l.title COLLATE NOCASE"):
        interval = schedules.INTERVAL.match(row["rotation"])
        rows.append({"key": f"rotation-{row['library_key']}", "label": f"Home rotation, {row['title']}",
                     "interval": int(interval.group(1)) * schedules.UNIT_SECONDS[interval.group(2)] if interval else None,
                     "last": row["rotated_at"], "next": row["next_rotation_at"], "state": "on"})
    return rows


def _facts(counts: dict) -> dict:
    database = db.get()
    stored = backup.stats(max_age=600) if backup.enabled() else None
    return {
        "movies": counts["movies"],
        "shows": counts["shows"],
        "linked": counts["linked"],
        "complete": views.complete_count(),
        "files": database.scalar(
            "SELECT COUNT(*) FROM slots s JOIN items i ON i.key=s.item_key WHERE s.file IS NOT NULL AND i.gone=0", (), 0),
        "backup_files": stored["files"] if stored else None,
        "backup_bytes": stored["bytes"] if stored else None,
        "exclusions": len(exclusion_sync.exclusions()),
        "collections": database.scalar("SELECT COUNT(*) FROM collections", (), 0),
        "queued": collection_store.counts()["queued"],
    }


@router.get("/overview", response_model=Overview)
async def overview():
    counts = views.counts()
    recent_jobs = [job_row(row) for row in db.get().query("SELECT * FROM jobs ORDER BY id DESC LIMIT 6")]
    return {
        "setup_done": settings.get("setup_done"),
        "automation": settings.get("automation"),
        "steps": views.setup_steps(),
        "last_sync": settings.get("last_sync") or 0,
        "last_set_check": settings.get("last_set_check") or 0,
        "todo": {
            "review": counts["review"],
            "pending": counts["pending"],
            "problems": views.problems(),
            "unlinked_with_files": views.unlinked_with_files("show"),
            "detect_open": counts["review_kinds"].get("detect", 0),
            "match_open": list_runs.problem_count(),
            "flows_failed": flow_store.failed_count(),
            "franchises_review": franchises.review_count(),
        },
        "recent": views.recent_cards(),
        "facts": _facts(counts),
        "jobs": recent_jobs,
        "flows": flow_store.cards(),
        "flow_adds": flow_store.recent_adds(),
        "schedule": _schedule(db.now()),
    }


# -- jobs -------------------------------------------------------------------------------
@router.get("/jobs/{job_id}", response_model=Job)
async def job_status(job_id: int):
    row = job_row(db.get().one("SELECT * FROM jobs WHERE id=?", (job_id,)))
    if not row:
        raise HTTPException(404, "Job not found")
    return row


@router.post("/jobs/{job_id}/cancel", response_model=Ok)
async def job_cancel(job_id: int):
    jobs.runner.cancel(job_id)
    return {"ok": True, "message": "Cancelling"}


@router.post("/sync", response_model=JobStarted)
async def sync(full: bool = False):
    return start_job("sync", "Full sync with Plex" if full else "Sync with Plex", tasks.sync_and_process, full,
                     lane="bg", dedupe=True)


# -- log --------------------------------------------------------------------------------
@router.get("/log", response_model=LogPage)
async def log(level: str = ""):
    sql = "SELECT e.id, e.at, e.level, e.area, e.message, e.item_key, i.title FROM events e " \
          "LEFT JOIN items i ON i.key=e.item_key"
    if level == "warning":
        sql += " WHERE e.level IN ('warning','error')"
    elif level == "error":
        sql += " WHERE e.level='error'"
    sql += " ORDER BY e.id DESC LIMIT 400"
    rows = db.get().query(sql)
    for row in rows:
        if row["level"] not in ("info", "warning", "error"):
            row["level"] = "info"
    return {"rows": rows}


# -- database backups ------------------------------------------------------------------------
@router.get("/database/backups", response_model=DatabaseBackups)
async def database_backups():
    found = await asyncio.to_thread(db_backup.listing)
    return {
        "backups": [{"name": backup.path.name, "kind": backup.kind, "made_at": int(backup.made.timestamp()),
                     "bytes": backup.size, "problem": backup.problem} for backup in found],
        "folder": str(db_backup.root()),
        "keep": db_backup.KEEP,
        "next": None if db.problem else db_backup.next_at(db.now()),
        "problem": db.problem,
    }


@router.post("/database/backups", response_model=JobStarted)
async def back_up_database():
    return start_job(db_backup.JOB, "Back up database", db_backup.run, dedupe=True)


@router.post("/database/restore", response_model=Ok)
async def restore_database(body: DatabaseRestore):
    try:
        await db_backup.restore(body.name)
    except db_backup.BackupError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True, "message": "Database restored"}


# -- settings -----------------------------------------------------------------------------
EDITABLE = {key for key in settings.DEFAULTS if key not in settings.INTERNAL} - {"hook_token", "setup_done"} - settings.FIXED_URLS
URL_KEYS = ("plex_url", "flaresolverr_url", "base_url", "radarr_url", "radarr_external_url",
            "sonarr_url", "sonarr_external_url", "tautulli_url", "tracearr_url")
ORIGIN_SECRETS = {
    "plex_url": "plex_token",
    "radarr_url": "radarr_key",
    "sonarr_url": "sonarr_key",
    "tautulli_url": "tautulli_key",
    "tracearr_url": "tracearr_key",
}
CHOICES = {
    "naming_movie": ("auto", "poster", "file"),
    "naming_show": ("auto", "poster", "show", "folder"),
    "naming_season": ("auto", "root", "root_plain", "folder"),
    "conflicts": ("archive", "keep"),
    "mediux_quality": ("original", "optimized"),
    "set_changes": ("notify", "apply"),
    "plex_poster_files": ("off", "movies", "all"),
}


# Number settings: the smallest and largest value the app takes (0 where it means "off" or "keep all").
RANGES: dict[str, tuple[float, float]] = {
    "archive_keep": (0, 1000), "tpdb_pages": (1, 20), "ratings_days": (1, 365), "runs_keep_days": (1, 3650),
    "queue_days": (0, 3650), "poll_minutes": (1, 1440), "folder_check_hours": (0, 720),
    "set_check_hours": (0, 720), "wait_max_days": (0, 3650), "tpdb_delay": (0, 60), "flixpatrol_delay": (0, 60),
    "letterboxd_delay": (0, 60),
}


def _hook_base(request: Request) -> str:
    return (settings.get("base_url") or str(request.base_url)).rstrip("/")


def _hooks(request: Request) -> dict[str, str]:
    base = _hook_base(request)
    token = settings.get("hook_token")
    return {name: f"{base}/api/hooks/{name}?token={token}" for name in ("sonarr", "radarr", "plex")}


@router.post("/settings/hook-token", response_model=dict[str, str])
async def new_hook_token(request: Request):
    """A new webhook token, e.g. when a webhook address landed in a log: the old addresses stop working."""
    settings.set("hook_token", secrets.token_urlsafe(24))
    event("info", "settings", "New webhook token")
    return _hooks(request)


@router.get("/settings", response_model=SettingsView)
async def get_settings(request: Request):
    follows = settings.get("mediux_follows") or {}
    return {
        "values": {**settings.public_view(), **{key: services.enabled(name) for key, name in services.SWITCHES.items()}},
        "libraries": library.libraries(),
        "hooks": _hooks(request),
        "discord_events": [{"key": key, "label": label} for key, label in settings.DISCORD_EVENTS.items()],
        "naming_detected": settings.get("naming_detected") or {},
        "follows": {"follow": follows.get("follow", []), "hide": follows.get("hide", []), "at": follows.get("at") or None},
        "franchise_label": franchises.detected_label(),
        "data_dir": str(config.DATA_DIR),
        "version": config.VERSION,
    }


def _clean_designers(value) -> list[dict]:
    result, seen = [], set()
    for entry in value or []:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name", "")).strip().lstrip("@")
        source = entry.get("source", "any")
        source = source if source in ("any", "mediux", "tpdb") else "any"
        if not name or (name.casefold(), source) in seen:
            continue
        seen.add((name.casefold(), source))
        result.append({"source": source, "name": name[:64]})
    return result[:60]


def _clean_path_maps(value) -> list[dict]:
    result = []
    for entry in value or []:
        if not isinstance(entry, dict):
            continue
        plex_path, local = str(entry.get("plex", "")).strip(), str(entry.get("local", "")).strip()
        if plex_path and local:
            result.append({"plex": plex_path, "local": local})
    return result


def _number(key: str, value, kind: type) -> int | float:
    """A number setting as its kind, within its range; "1e400", "nan", 2.5 for a count and true are no numbers."""
    if isinstance(value, bool):
        raise HTTPException(400, f"Invalid value for {key}")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise HTTPException(400, f"Invalid value for {key}") from None
    if not math.isfinite(number) or (kind is int and not number.is_integer()):
        raise HTTPException(400, f"Invalid value for {key}")
    low, high = RANGES.get(key, (0, 10**6))
    if not low <= number <= high:
        raise HTTPException(400, f"{key} must be between {low} and {high}")
    return kind(number)


@router.post("/settings", response_model=Saved)
async def save_settings(body: dict):
    """Partial update, checked as a whole before anything is saved. Secrets: empty or true keeps the
    stored value, false clears it."""
    changes = {}
    for key, value in body.items():
        if key not in EDITABLE:
            continue
        if key in settings.SECRETS and value in (None, "", True):
            continue
        if key in settings.SECRETS and value is False:
            value = ""
        default = settings.DEFAULTS[key]
        if isinstance(default, bool) or key in services.SWITCHES:
            if value not in (True, False, 0, 1) or isinstance(value, float):
                raise HTTPException(400, f"Invalid value for {key}")
            value = bool(value)
        elif isinstance(default, int):
            value = _number(key, value, int)
        elif isinstance(default, float):
            value = _number(key, value, float)
        elif isinstance(default, str):
            if value is None:
                value = ""
            if not isinstance(value, str) or (key in CHOICES and value not in CHOICES[key]):
                raise HTTPException(400, f"Invalid value for {key}")
        elif not isinstance(value, type(default)) and value is not None:  # lists and objects
            raise HTTPException(400, f"Invalid value for {key}")
        if key == "designers":
            value = _clean_designers(value)
        elif key == "path_maps":
            value = _clean_path_maps(value)
        elif key == "source_order":
            order = [str(v) for v in (value or []) if v in ("mediux", "tpdb")]
            value = order + [v for v in ("mediux", "tpdb") if v not in order]
        elif key == "discord_events":
            value = {k: bool(v) for k, v in (value or {}).items() if k in settings.DISCORD_EVENTS}
        elif key in URL_KEYS:
            value = str(value or "").strip().rstrip("/")
            if value and not safe_http_url(value):
                raise HTTPException(400, f"{key} must start with http:// or https://")
        elif key == "discord_webhook":
            value = value.strip()
            if value and not safe_http_url(value):
                raise HTTPException(400, "discord_webhook must start with http:// or https://")
            if value and not notify.is_discord_webhook(value):
                raise HTTPException(400, "discord_webhook must be a Discord webhook URL (https://discord.com/api/webhooks/...)")
        elif key == "franchise_label":
            value = " ".join(value.split())[:40]
        changes[key] = value
    for url_key, secret_key in ORIGIN_SECRETS.items():
        if url_key in changes and secret_key not in changes and settings.get(secret_key):
            old_url = str(settings.get(url_key) or "")
            if old_url != changes[url_key] and not same_origin(old_url, changes[url_key]):
                changes[secret_key] = ""
    switched = [name for key, name in services.SWITCHES.items() if key in changes and changes[key] != services.enabled(name)]
    settings.update(changes)
    for name in switched:
        event("info", "settings", f"{services.SERVICES[name].label} {'on' if services.enabled(name) else 'off'}")
    if "tpdb_email" in changes or "tpdb_password" in changes:
        settings.set("tpdb_cookies", {})
    if "automation" in changes:
        event("info", "status", "Automation on" if changes["automation"] else "Automation off")
    return {"ok": True, "saved": sorted(changes)}


@router.post("/libraries/refresh", response_model=Libraries)
async def libraries_refresh():
    try:
        await library.refresh_libraries()
    except PlexError as exc:
        raise HTTPException(502, str(exc)) from exc
    return {"libraries": library.libraries()}


@router.post("/libraries", response_model=Ok)
async def libraries_save(body: EnabledBody):
    enabled = {str(key) for key in body.enabled}
    database = db.get()
    for lib in library.libraries():
        database.execute("UPDATE libraries SET enabled=? WHERE key=?", (1 if lib["key"] in enabled else 0, lib["key"]))
    return {"ok": True, "message": "Saved"}


@router.get("/paths/check", response_model=PathCheck)
async def paths_check():
    return library.folder_status()


@router.post("/setup/finish", response_model=JobStarted)
async def setup_finish():
    settings.set("setup_done", True)
    event("info", "sync", "Setup finished, first sync starts")
    return start_job("sync", "First sync with Plex", tasks.sync_and_process, True, lane="bg", dedupe=True)


# -- connection tests ---------------------------------------------------------------------
ONE_VALUE = {name: service.needs[0] for name, service in services.SERVICES.items() if len(service.needs) == 1}


@router.get("/mediux/account", response_model=MediuxAccount)
async def get_mediux_account():
    """The MediUX account Programarr is signed in to, and a sign-in waiting for approval."""
    return mediux_account.status()


@router.post("/mediux/account/sign-in", response_model=MediuxAccount)
async def sign_in_to_mediux():
    """A code to approve at mediux.io/link; Programarr waits for the approval in the background."""
    try:
        return await mediux_account.start()
    except SourceError as exc:
        raise HTTPException(502, str(exc)) from exc


@router.post("/mediux/follows/refresh", response_model=Follows)
async def reload_mediux_follows():
    """The designers the signed-in account follows and hides, read again."""
    if not services.ready("mediux"):
        raise HTTPException(409, services.missing("mediux"))
    try:
        read = await mediux_account.refresh_follows()
    except SourceError as exc:
        raise HTTPException(502, str(exc)) from exc
    if read is None:
        raise HTTPException(409, "Sign in to MediUX first")
    follows = settings.get("mediux_follows")
    return {"follow": follows["follow"], "hide": follows["hide"], "at": follows["at"] or None}


@router.delete("/mediux/account", response_model=MediuxAccount)
async def sign_out_of_mediux():
    await mediux_account.sign_out()
    return mediux_account.status()


class _TestRefused(Exception):
    """A connection test was refused before sending any request."""


@router.post("/test/{what}", response_model=TestResult)
async def test_connection(what: str, body: TestBody):
    """Tries what is typed in, else what is stored, also before the service is switched on."""
    def value(name: str) -> str:
        return body.value or settings.get(name)

    def address(name: str) -> str:
        return body.extra or settings.get(name)

    def checked_pair(url_key: str, secret_key: str, secret_label: str) -> tuple[str, str]:
        raw_extra = (body.extra or "").strip()
        target = raw_extra or str(settings.get(url_key) or "").strip()
        if target:
            cleaned = safe_http_url(target)
            if not cleaned:
                raise _TestRefused("Address must start with http:// or https://")
            target = cleaned.rstrip("/")
        if raw_extra and not body.value and settings.get(secret_key) and not same_origin(settings.get(url_key), target):
            raise _TestRefused(f"Enter the {secret_label} again to test a different address")
        return target, value(secret_key)

    try:
        if what in ONE_VALUE and not value(ONE_VALUE[what]):
            return {"ok": False, "message": "Nothing entered yet"}
        if what == "plex":
            url, token = checked_pair("plex_url", "plex_token", "token")
            info = await Plex(url, token).identity()
            return {"ok": True, "message": f"Connected to {info['name']} (Plex {info['version']})"}
        if what == "mediux":
            return {"ok": True, "message": await mediux.test()}
        if what == "tpdb":
            name = await tpdb.login()
            return {"ok": True, "message": f"Signed in to ThePosterDB ({name})"}
        if what == "tmdb":
            return {"ok": True, "message": await tmdb.test(value("tmdb_key"))}
        if what == "fanart":
            return {"ok": True, "message": await fanart.test(value("fanart_key"))}
        if what == "flaresolverr":
            endpoint = safe_http_url(value("flaresolverr_url"))
            if not endpoint:
                return {"ok": False, "message": "Address must start with http:// or https://"}
            endpoint = endpoint.rstrip("/")
            async with http.client(timeout=20.0, origin=endpoint) as client:
                response = await client.get(endpoint + "/")
            data = response.json()
            return {"ok": True, "message": data.get("msg") or f"FlareSolverr {data.get('version', '')} reachable"}
        if what == "mdblist":
            info = await mdblist.account(value("mdblist_key"))
            used = f", {info['used']} of {info['limit']} requests today" if info.get("limit") else ""
            return {"ok": True, "message": f"Connected as {info.get('user') or 'unknown user'}{used}"}
        if what == "trakt":
            rows = await trakt.get("/movies/trending", {"limit": 1}, client_id=value("trakt_client_id"))
            return {"ok": bool(isinstance(rows, list)), "message": "Trakt client ID is valid"}
        if what in ("radarr", "sonarr"):
            url, key = checked_pair(f"{what}_url", f"{what}_key", "API key")
            return {"ok": True, "message": await arr.test(what, url=url, key=key)}
        if what in ("tautulli", "tracearr"):
            module = tautulli if what == "tautulli" else tracearr
            url, key = checked_pair(f"{what}_url", f"{what}_key", "API key")
            return {"ok": True, "message": await module.test(url=url, key=key)}
        if what == "discord":
            webhook = safe_http_url(value("discord_webhook"))
            if not webhook:
                return {"ok": False, "message": "Address must start with http:// or https://"}
            if not notify.is_discord_webhook(webhook):
                return {"ok": False, "message": "Webhook must be a Discord address (https://discord.com/api/webhooks/…)"}
            ok = await notify.send("test", "Programarr is connected", "This is how Programarr messages look.",
                                   webhook=webhook)
            return {"ok": ok, "message": "Test message sent" if ok else "Discord rejected the message"}
    except (_TestRefused, SourceError, PlexError, http.FetchError, http.RedirectRefused, mdblist.MdblistError,
            list_runs.SourceError, arr.ArrError) as exc:
        return {"ok": False, "message": str(exc)}
    except Exception as exc:  # noqa: BLE001 - shown next to the button
        return {"ok": False, "message": f"Error: {exc.__class__.__name__}"}
    raise HTTPException(404, "Unknown test")
