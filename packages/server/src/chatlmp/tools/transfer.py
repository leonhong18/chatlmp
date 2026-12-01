"""Transfer capability with contingencies (the Transfer tool's FCITC) and the Hosting tool (docs/hosting.md).

Both run as background jobs on the session (`Session.start_task`), broadcast their progress over the session's
websocket, and keep their result for click-through: a limiter's post-contingency flows at the capability it sets.
The payload builders are the solver's (`chatlmp.present.transfer`), shared with the agent commands `atc` and
`hosting` (agent/commands/transfer.py), so the UI, the API, the CLI and the MCP tools show the same numbers; they are
imported here under the names the tools and their tests have always used.
"""
from __future__ import annotations

from typing import Literal

import numpy as np
from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import Field

from ..api.deps import broadcast, get_session
from ..agent.identity import Ids, tag
from ..api.serialize import FastJSON
from ..engine.hosting import HostingOptions, HostingResult, candidate_buses
from ..engine.sensitivity import check_transfer, make_group
from ..engine.transfer import AtcOptions, run_atc
from ..present.transfer import (  # noqa: F401  (re-exported: the payload builders' names in the tools)
    SIDE_TITLE,
    Direction,
    Endpoint,
    ac_view,
    atc_payload,
    ctg_view,
    element_view,
    hosting_payload,
    limiter_flows,
    limiter_row,
    run_hosting,
    site_row,
    tag_hosting,
)
from ..session import Session
from . import Tool, register

router = APIRouter()  # mounted under the Transfer tool
hosting_router = APIRouter()


# ---- FCITC (the Transfer tool)------------------------------------------------------------------------------
class AtcRequest(AtcOptions):
    directions: list[Direction] = Field(min_length=1, max_length=20)
    basis: Literal["gen", "load"] = "gen"
    limit: int = Field(50, ge=1, le=5000)

    def options(self) -> AtcOptions:
        return AtcOptions(**self.model_dump(include=set(AtcOptions.model_fields)))


def groups(s: Session, dirs: list[Direction], basis: str, topo=None):
    """Each direction's (source, sink) groups on the session's network, checked to be a transfer (`topo`: the
    topology the run solves, the session's by default); a bad endpoint is a 400 that says why."""
    try:
        out = [(make_group(s.case, s.state.gen_on, d.source.kind, d.source.id, basis),
                make_group(s.case, s.state.gen_on, d.sink.kind, d.sink.id, basis)) for d in dirs]
        for src, snk in out:
            check_transfer(s.case, s.topo if topo is None else topo, src, snk)
        return out
    except (KeyError, ValueError, IndexError) as e:
        raise HTTPException(400, str(e.args[0] if e.args else e)) from None


def _no_market(s: Session):
    if s.market is not None:
        raise HTTPException(400, "a market case has no network for transfer studies; use a grid case")


def _job_view(s: Session, kind: str) -> dict:
    job = s.tasks.get(kind)
    if job is None:
        raise HTTPException(404, f"no {kind} run in this session; start one with POST .../{kind}/jobs")
    out = {"job": {**job.view(), "stale": job.version != s.version}}
    if job.state in ("done", "cancelled") and job.result is not None:
        out["result"] = job.result["payload"]
    return out


def _progress(s: Session, kind: str):
    def on(job):
        broadcast(s, {"type": kind, "state": job.state})
    return on


@router.post("/atc", response_class=FastJSON)
async def post_atc(req: AtcRequest, s: Session = Depends(get_session)):
    """FCITC of each direction with contingencies, blocking: the limiter table (element, contingency, PTDF/OTDF,
    headroom, status) and the AC confirmation of the most limiting pairs."""
    _no_market(s)
    case, topo, solver, pg, pd, vg, qd = s.transfer_inputs()
    g = groups(s, req.directions, req.basis, topo)
    try:
        sc, res, state = await run_in_threadpool(run_atc, case, topo, solver, pg, pd, g, req.options(), vg, qd)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    return tag(s, atc_payload(sc, res, state, req.limit))


@router.post("/atc/jobs", response_class=FastJSON)
def start_atc_job(req: AtcRequest, s: Session = Depends(get_session)):
    """Start an FCITC run in the background (progress over the websocket); poll GET .../atc/jobs/current."""
    _no_market(s)
    case, topo, solver, pg, pd, vg, qd = s.transfer_inputs()
    g = groups(s, req.directions, req.basis, topo)
    opts = req.options()
    ids = Ids.of(s)  # the network the job runs on: its rows are named from it

    def work(job):
        def prog(done, total):
            job.progress(done, total, "screen")
            broadcast(s, {"type": "progress", "tool": "atc", "done": done, "total": total})

        sc, res, state = run_atc(case, topo, solver, pg, pd, g, opts, vg, qd, progress=prog, cancel=job.cancelled)
        return {"screen": sc, "results": res, "payload": tag(ids, atc_payload(sc, res, state, req.limit))}

    job = s.start_task("atc", work, _progress(s, "atc"))
    return {"job": job.view()}


@router.get("/atc/jobs/current", response_class=FastJSON)
def get_atc_job(s: Session = Depends(get_session)):
    return _job_view(s, "atc")


@router.delete("/atc/jobs/current", response_class=FastJSON)
def cancel_atc_job(s: Session = Depends(get_session)):
    job = s.tasks.get("atc")
    if job is not None:
        job.cancel()
    return {"job": job.view() if job else None}


@router.get("/atc/flows/{direction}/{rank}", response_class=FastJSON)
def get_atc_flows(direction: int, rank: int, s: Session = Depends(get_session)):
    """Post-contingency flows of limiter `rank` (1-based) of a direction, with its transfer limit applied."""
    job = s.tasks.get("atc")
    if job is None or job.result is None:
        raise HTTPException(404, "no FCITC result in this session; run one first")
    res = job.result["results"]
    if not 0 <= direction < len(res) or not 1 <= rank <= len(res[direction].limiters):
        raise HTTPException(404, "no such limiter")
    r, lim = res[direction], res[direction].limiters[rank - 1]
    return limiter_flows(job.result["screen"], r.x, lim.mw, lim.contingency) | {"version": job.version}


# ---- Hosting ------------------------------------------------------------------------------------------------
class HostingRequest(HostingOptions):
    limit: int = Field(25, ge=1, le=5000)

    def options(self) -> HostingOptions:
        return HostingOptions(**self.model_dump(include=set(HostingOptions.model_fields)))


@hosting_router.post("/hosting", response_class=FastJSON)
async def post_hosting(req: HostingRequest, s: Session = Depends(get_session)):
    """Injection capability and load hosting at every candidate bus with N-1, blocking (the UI uses the job)."""
    _no_market(s)
    try:
        res = await run_in_threadpool(run_hosting, s.transfer_inputs(), req.options())
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    return tag_hosting(s, hosting_payload(res, req.limit))


@hosting_router.post("/hosting/jobs", response_class=FastJSON)
def start_hosting_job(req: HostingRequest, s: Session = Depends(get_session)):
    """Start the hosting screen in the background: DC screen on the worker pool, then AC confirmation."""
    _no_market(s)
    inputs = s.transfer_inputs()
    opts = req.options()
    ids = Ids.of(s)
    try:  # the candidates now: an unknown bus is the caller's 400, never a job that fails later
        candidate_buses(inputs[0], inputs[1], opts)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None

    def work(job):
        def prog(done, total):
            job.progress(done, total, "screen")
            broadcast(s, {"type": "progress", "tool": "hosting", "done": done, "total": total})

        res = run_hosting(inputs, opts, progress=prog, cancel=job.cancelled)
        return {"result": res, "payload": tag_hosting(ids, hosting_payload(res, req.limit)), "ids": ids}

    try:
        job = s.start_task("hosting", work, _progress(s, "hosting"))
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    return {"job": job.view()}


@hosting_router.get("/hosting/jobs/current", response_class=FastJSON)
def get_hosting_job(s: Session = Depends(get_session)):
    return _job_view(s, "hosting")


@hosting_router.delete("/hosting/jobs/current", response_class=FastJSON)
def cancel_hosting_job(s: Session = Depends(get_session)):
    job = s.tasks.get("hosting")
    if job is not None:
        job.cancel()
    return {"job": job.view() if job else None}


@hosting_router.get("/hosting/site/{index}", response_class=FastJSON)
def get_hosting_site(index: int, side: Literal["gen", "load"] = "gen", s: Session = Depends(get_session)):
    """One candidate's capability and limiter, with the post-contingency flows at that capability (click-through)."""
    job = s.tasks.get("hosting")
    if job is None or job.result is None:
        raise HTTPException(404, "no hosting result in this session; run one first")
    res: HostingResult = job.result["result"]
    if not 0 <= index < len(res.buses):
        raise HTTPException(404, "no such candidate")
    ac = {a["index"]: a for a in getattr(res, side).ac}.get(index)
    row = tag(job.result.get("ids"), site_row(res, side, index, ac))
    lim = res.limiter(side, index)
    if lim is not None:
        sc = res.screen
        grp = make_group(sc.case, sc.topo.gen_on, "system", 0, basis=res.balance)
        x = np.zeros(sc.case.nb)
        x[grp.buses] -= grp.weights
        x[res.buses[index]] += 1.0
        row["flows"] = limiter_flows(sc, x if side == "gen" else -x, lim.mw, lim.contingency)
    return row | {"side": side, "version": job.version}


register(Tool("hosting", "Hosting", "x", "Injection capability and load hosting at every bus with N-1: the heatmap, "
              "each site's binding limiter, AC confirmation of the best sites.", hosting_router, order=35))
