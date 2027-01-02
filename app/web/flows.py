"""Flows: editing, running (dry run or live), their history title by title, and Radarr/Sonarr options."""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException

from .. import arr, db
from ..arr import library
from ..collections import store as collection_store
from ..flows import engine, schedule, store, templates
from ..flows import graph as graphs
from ..flows.nodes import TYPES
from .schemas import (
    ArrOptions,
    FlowCheck,
    FlowCheckBody,
    FlowCreate,
    FlowRunBody,
    FlowRunDetail,
    FlowRunsPage,
    FlowsPage,
    FlowTemplates,
    FlowTitlesPage,
    FlowUpdate,
    FlowView,
    JobStarted,
    NodeTypes,
    Ok,
    ScheduleCheck,
)

router = APIRouter(prefix="/api", tags=["flows"])


def _flow_or_404(flow_id: int) -> dict:
    flow = store.get(flow_id)
    if flow is None:
        raise HTTPException(404, "Flow not found")
    return flow


async def _profile_names(graph: dict | None) -> None:
    """Quality profile names for the summaries: read from Radarr or Sonarr when one is not known yet."""
    services_by_type = {
        "radarr": "radarr",
        "sonarr": "sonarr",
        "radarr_library": "radarr",
        "sonarr_library": "sonarr",
    }
    for node in (graph or {}).get("nodes", []):
        service = services_by_type.get(node.get("type"))
        profile = (node.get("config") or {}).get("quality_profile")
        if service is None or profile in (None, "") or not arr.configured(service):
            continue
        if library.profile_name(service, profile) is None:
            try:
                await library.options(service)
            except arr.ArrError:
                pass


@router.get("/flows", response_model=FlowsPage)
async def flows():
    return {"flows": store.flows()}


@router.post("/flows", response_model=FlowView)
async def create(body: FlowCreate):
    try:
        flow_id = store.create(body.name, body.graph.model_dump() if body.graph else None, body.schedule)
    except (ValueError, schedule.ScheduleError) as exc:
        raise HTTPException(400, str(exc)) from exc
    flow = store.get(flow_id)
    await _profile_names(flow["graph"])
    return store.view(flow)


@router.get("/flows/nodes", response_model=NodeTypes)
async def node_types():
    return {"types": TYPES.infos()}


@router.get("/flows/templates", response_model=FlowTemplates)
async def flow_templates():
    """Flows to start from: Kometa's award collections."""
    return {"templates": templates.infos()}


@router.post("/flows/templates/{key}", response_model=FlowView)
async def create_from_template(key: str):
    """A new flow from a template, as a dry run like every new flow."""
    try:
        name, graph, schedule_text = templates.build(key)
        flow_id = store.create(name, graph, schedule_text)
    except (ValueError, schedule.ScheduleError) as exc:
        raise HTTPException(400, str(exc)) from exc
    return store.view(store.get(flow_id))


@router.post("/flows/check", response_model=FlowCheck)
async def check(body: FlowCheckBody):
    graph = body.graph.model_dump()
    await _profile_names(graph)
    checked = graphs.check(graph)
    infos = graphs.summaries(checked)
    return {"problems": [problem.as_dict() for problem in checked.problems],
            "summaries": {node_id: info["summary"] for node_id, info in infos.items()},
            "facts": {node_id: info["facts"] for node_id, info in infos.items() if info["facts"]},
            "ports": {node_id: [{"key": key, "label": label} for key, label in info["ports"].items()]
                      for node_id, info in infos.items()}}


@router.get("/flows/schedule", response_model=ScheduleCheck)
async def check_schedule(value: str = ""):
    try:
        normalised = schedule.normalise(value)
    except schedule.ScheduleError as exc:
        return {"ok": False, "schedule": None, "text": "", "next_run_at": None, "message": str(exc)}
    return {"ok": True, "schedule": normalised, "text": schedule.describe(normalised),
            "next_run_at": schedule.next_run(normalised, db.now()), "message": None}


@router.get("/flows/runs", response_model=FlowRunsPage)
async def runs(flow: int = 0, page: int = 1):
    return store.runs(flow or None, page)


@router.get("/flows/runs/{run_id}", response_model=FlowRunDetail)
async def run_detail(run_id: int):
    detail = store.run_detail(run_id)
    if detail is None:
        raise HTTPException(404, "Run not found")
    return detail


@router.get("/flows/runs/{run_id}/titles", response_model=FlowTitlesPage)
async def run_titles(run_id: int, show: str = "all", q: str = "", page: int = 1):
    result = store.run_titles(run_id, show, q, page)
    if result is None:
        raise HTTPException(404, "Run not found")
    return result


@router.get("/flows/{flow_id}", response_model=FlowView)
async def flow(flow_id: int):
    found = _flow_or_404(flow_id)
    await _profile_names(found["graph"])
    return store.view(found)


@router.put("/flows/{flow_id}", response_model=FlowView)
async def update(flow_id: int, body: FlowUpdate):
    current = _flow_or_404(flow_id)
    sent = body.model_fields_set
    graph = body.graph.model_dump() if body.graph is not None else None
    if graph is not None and engine.busy(flow_id) and graphs.normalise(graph) != current["graph"]:
        raise HTTPException(409, "Wait for the run to finish before changing its graph")
    if "dry_run" in sent and body.dry_run is False:
        # Going live needs a flow that passes its checks.
        live_graph = graph if graph is not None else current["graph"]
        checked = graphs.check(live_graph)
        if not checked.ok:
            raise HTTPException(400, f"Fix the flow first: {checked.problems[0].message}")
        clashes = collection_store.conflicts(flow_id, live_graph)
        if clashes:
            raise HTTPException(400, clashes[0])
    try:
        updated = store.update(
            flow_id,
            name=body.name if "name" in sent and body.name is not None else None,
            graph=graph,
            schedule_text=body.schedule if "schedule" in sent else store.UNSET,
            enabled=body.enabled if "enabled" in sent else None,
            dry_run=body.dry_run if "dry_run" in sent else None,
        )
    except (ValueError, schedule.ScheduleError) as exc:
        raise HTTPException(400, str(exc)) from exc
    await _profile_names(updated["graph"])
    return store.view(updated)


@router.delete("/flows/{flow_id}", response_model=Ok)
async def delete(flow_id: int):
    if engine.busy(flow_id):
        raise HTTPException(409, "This flow is running")
    if not store.delete(flow_id):
        raise HTTPException(404, "Flow not found")
    return {"ok": True, "message": "Flow deleted"}


@router.post("/flows/{flow_id}/clone", response_model=FlowView)
async def clone(flow_id: int):
    _flow_or_404(flow_id)
    flow = store.get(store.clone(flow_id))
    await _profile_names(flow["graph"])
    return store.view(flow)


@router.post("/flows/{flow_id}/run", response_model=JobStarted)
async def run(flow_id: int, body: FlowRunBody | None = None):
    _flow_or_404(flow_id)
    dry_run, released = body.dry_run if body else None, None
    if body and body.release is not None:
        released, dry_run = store.release(flow_id, body.release), False
        if released is None:
            raise HTTPException(409, "There is a newer run, or the flow has changed")
    try:
        job = engine.start(flow_id, "manual", dry_run, released)
    except engine.FlowError as exc:
        raise HTTPException(409 if "running" in str(exc) else 400, str(exc)) from exc
    return {"job": job}


@router.get("/arr/{service}/options", response_model=ArrOptions)
async def arr_options(service: Literal["radarr", "sonarr"], fresh: bool = False):
    result = {"service": service, "configured": arr.configured(service), "profiles": [], "root_folders": [],
              "tags": [], "error": None}
    if not result["configured"]:
        return result
    try:
        result.update(await library.options(service, fresh=fresh))
    except arr.ArrError as exc:
        result["error"] = str(exc)
    return result
