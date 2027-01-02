"""List sources: previews, the match log with corrections, exclusions and title search."""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException

from .. import arr, db
from ..flows.codes import COUNTRIES
from ..lists import exclusions as exclusion_sync
from ..lists import runs, tracearr
from ..lists import tmdb as tmdb_list
from ..lists.base import SourceError
from ..media import mdblist, store, tmdb
from .common import start_job
from .schemas import (
    Changed,
    ExclusionBody,
    ExclusionsPage,
    FixBody,
    JobStarted,
    ListSources,
    MatchesPage,
    MdblistLists,
    MediaSearch,
    MediaView,
    MissingBody,
    Ok,
    OverridesPage,
    PreviewBody,
    ProblemsPage,
    RunDetail,
    RunsPage,
    TmdbProviders,
    TracearrServers,
)

router = APIRouter(prefix="/api", tags=["lists"])


def _bad(exc: Exception) -> HTTPException:
    return HTTPException(400, str(exc))


@router.get("/lists/sources", response_model=ListSources)
async def sources():
    return {"sources": [adapter.info() for adapter in runs.ADAPTERS.values()]}


@router.post("/lists/preview", response_model=JobStarted)
async def preview(body: PreviewBody):
    try:
        params = runs.prepare(body.source, body.params)
    except SourceError as exc:
        raise _bad(exc) from exc
    label = runs.adapter(body.source).describe(params)
    return start_job("preview", f"Preview: {label}", runs.preview, body.source, params, lane="flows")


@router.get("/lists/runs", response_model=RunsPage)
async def list_runs(source_ref: str = "", limit: int = 100, previews: bool = False):
    return {"runs": runs.runs(source_ref or None, limit, previews_only=previews)}


@router.get("/lists/runs/{run_id}", response_model=RunDetail)
async def run_detail(run_id: int):
    detail = runs.run_detail(run_id)
    if detail is None:
        raise HTTPException(404, "Run not found")
    return detail


@router.post("/lists/runs/{run_id}/again", response_model=JobStarted)
async def run_again(run_id: int):
    row = db.get().one("SELECT source, params FROM parser_runs WHERE id=?", (run_id,))
    if not row:
        raise HTTPException(404, "Run not found")
    try:
        params = runs.prepare(row["source"], db.loads(row["params"], {}) or {})
    except SourceError as exc:
        raise _bad(exc) from exc
    label = runs.adapter(row["source"]).describe(params)
    return start_job("preview", f"Preview: {label}", runs.preview, row["source"], params, lane="flows")


@router.get("/lists/problems", response_model=ProblemsPage)
async def problems():
    return {"rows": runs.problems(), "cleared": runs.cleared_count()}


@router.post("/lists/problems/clear", response_model=Changed)
async def clear_problems():
    return {"ok": True, "changed": runs.clear_problems(), "message": "List cleared"}


@router.get("/lists/matches", response_model=MatchesPage)
async def matches(status: str = "", q: str = "", page: int = 1):
    return runs.matches(status, q, page)


@router.post("/lists/entries/{entry_id}/fix", response_model=Changed)
async def fix(entry_id: int, body: FixBody):
    try:
        result = await runs.fix(entry_id, body.kind, body.tmdb_id)
    except (SourceError, tmdb.TmdbError) as exc:
        raise _bad(exc) from exc
    return {"ok": True, "changed": result["changed"], "message": "Match saved"}


@router.post("/lists/entries/{entry_id}/ignore", response_model=Changed)
async def ignore(entry_id: int):
    try:
        changed = runs.ignore(entry_id)
    except SourceError as exc:
        raise _bad(exc) from exc
    return {"ok": True, "changed": changed, "message": "Skipped"}


@router.post("/lists/entries/{entry_id}/reset", response_model=Changed)
async def reset(entry_id: int):
    try:
        changed = await runs.reset(entry_id)
    except (SourceError, tmdb.TmdbError) as exc:
        raise _bad(exc) from exc
    return {"ok": True, "changed": changed, "message": "Match reset"}


@router.get("/lists/overrides", response_model=OverridesPage)
async def overrides():
    return {"rows": runs.overrides()}


@router.delete("/lists/overrides/{override_id}", response_model=Changed)
async def remove_override(override_id: int):
    try:
        changed = await runs.remove_override(override_id)
    except (SourceError, tmdb.TmdbError) as exc:
        raise _bad(exc) from exc
    return {"ok": True, "changed": changed, "message": "Correction removed"}


@router.get("/lists/mdblist/mine", response_model=MdblistLists)
async def mdblist_mine():
    try:
        return {"lists": await mdblist.my_lists()}
    except mdblist.MdblistError as exc:
        raise HTTPException(502, str(exc)) from exc


@router.get("/lists/tracearr/servers", response_model=TracearrServers)
async def tracearr_servers():
    """Names of the media servers Tracearr watches."""
    try:
        return {"servers": list(await tracearr.servers())}
    except SourceError as exc:
        raise HTTPException(502, str(exc)) from exc


@router.get("/lists/tmdb/providers", response_model=TmdbProviders)
async def tmdb_providers(kind: Literal["movie", "show"] = "movie", region: str = ""):
    """TMDB watch providers available in a two-letter country region for movies or TV shows."""
    code = region.strip().upper()
    if code not in COUNTRIES:
        raise HTTPException(400, "Region: select a two-letter country code, e.g. CH")
    try:
        return {"providers": await tmdb_list.watch_providers(kind, code)}
    except SourceError as exc:
        raise HTTPException(502, str(exc)) from exc


@router.get("/exclusions", response_model=ExclusionsPage)
async def exclusions():
    last = exclusion_sync.last_sync() or {}
    results = last.get("results") or {}
    return {
        "rows": exclusion_sync.exclusions(),
        "synced_at": last.get("at"),
        "services": [service for service in exclusion_sync.SERVICES if arr.configured(service)],
        "errors": [result["error"] for result in results.values() if result.get("error")],
        "missing": exclusion_sync.missing(),
    }


@router.post("/exclusions/sync", response_model=JobStarted)
async def sync_exclusions():
    return start_job("exclusions", "Sync exclusions with Radarr and Sonarr", _sync_job)


async def _sync_job() -> dict:
    results = await exclusion_sync.sync()
    errors = [result.get("error") or exclusion_sync.missing_text(service) for service, result in results.items()
              if result.get("error") or result.get("missing")]
    if errors:
        return {"outcome": "error", "message": "; ".join(errors)}
    if not results:
        return {"outcome": "error", "message": "Radarr and Sonarr are not set up"}
    parts = []
    for service, result in results.items():
        labels = (("new", "new"), ("written", "sent"), ("removed", "removed"))
        changes = [f"{result[key]} {label}" for key, label in labels if result.get(key)]
        parts.append(f"{service.capitalize()}: {', '.join(changes) or 'no changes'}")
    return {"outcome": "ok", "message": "; ".join(parts)}


@router.post("/exclusions/missing/{service}", response_model=JobStarted)
async def resolve_missing(service: Literal["radarr", "sonarr"], body: MissingBody):
    verb = "Restore" if body.action == "restore" else "Remove"
    return start_job("exclusions", f"{verb} exclusions missing in {arr.label(service)}", _missing_job, service,
                     body.action == "restore", body.external_ids)


async def _missing_job(service: str, restore: bool, external_ids: list[int]) -> dict:
    try:
        return {"outcome": "ok", "message": await exclusion_sync.resolve_missing(service, restore, external_ids)}
    except (SourceError, arr.ArrError) as exc:
        return {"outcome": "error", "message": str(exc)}


@router.post("/exclusions", response_model=Ok)
async def exclude(body: ExclusionBody):
    try:
        await exclusion_sync.exclude(body.kind, body.tmdb_id, body.media_id, body.reason)
    except (SourceError, tmdb.TmdbError) as exc:
        raise _bad(exc) from exc
    return {"ok": True, "message": "Excluded"}


@router.delete("/exclusions/media/{media_id}", response_model=Ok)
async def unexclude_media(media_id: int):
    try:
        await exclusion_sync.unexclude_media(media_id)
    except SourceError as exc:
        raise HTTPException(404, str(exc)) from exc
    return {"ok": True, "message": "Exclusion removed"}


@router.delete("/exclusions/arr/{service}/{external_id}", response_model=Ok)
async def unexclude_arr(service: Literal["radarr", "sonarr"], external_id: int):
    try:
        await exclusion_sync.unexclude_arr(service, external_id)
    except SourceError as exc:
        raise HTTPException(404, str(exc)) from exc
    return {"ok": True, "message": "Exclusion removed"}


@router.delete("/exclusions/{exclusion_id}", response_model=Ok)
async def unexclude(exclusion_id: int):
    try:
        await exclusion_sync.unexclude(exclusion_id)
    except SourceError as exc:
        raise HTTPException(404, str(exc)) from exc
    return {"ok": True, "message": "Exclusion removed"}


@router.get("/media/search", response_model=MediaSearch)
async def media_search(q: str, kind: str = "", year: int | None = None):
    text = q.strip()
    if not text:
        return {"results": []}
    kinds = [kind] if kind in ("movie", "show") else ["movie", "show"]
    results: list[dict] = []
    try:
        if text.isdigit() and kind in ("movie", "show"):
            data = await tmdb.details(kind, int(text))
            if data:
                results.append(tmdb.brief(kind, data))
        for each in kinds:
            results += await tmdb.search(each, text, year)
    except tmdb.TmdbError as exc:
        raise HTTPException(502, str(exc)) from exc
    results.sort(key=lambda row: -row["popularity"])
    seen, unique = set(), []
    for row in results:
        if (row["kind"], row["tmdb_id"]) not in seen:
            seen.add((row["kind"], row["tmdb_id"]))
            unique.append(runs.candidate_view(row))
    return {"results": unique[:20]}


@router.get("/media/{media_id}", response_model=MediaView)
async def media(media_id: int):
    row = store.get(media_id)
    if not row:
        raise HTTPException(404, "Title not found")
    return store.view(row)
