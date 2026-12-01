"""Built-in tools: Solve, Outage, Transfer (PTDF), Contingency (N-1) and OPF. The Transfer and Contingency payloads
are the solver's (`chatlmp.present.screening`), shared with the agent commands."""
from __future__ import annotations

from typing import Literal

import numpy as np
from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from ..api.deps import broadcast, get_grid_session, get_session
from ..api.serialize import FastJSON, arr, opf_payload
from ..engine.opf import PWL_SEGMENTS
from ..model.case import RATE_A
from ..present.screening import ctg_payload, ptdf_payload  # noqa: F401  (ctg_payload: its name in the tools)
from ..session import Session
from . import Tool, register

# ---- Solve (core; its endpoint lives in the app) ---------------------------------------------------
register(Tool("solve", "Solve", "s", "DC or AC (Newton-Raphson) power flow with convergence diagnostics.", order=10,
              endpoints=["/solve"]))

# ---- Outage ------------------------------------------------------------------------------------------
outage = APIRouter()


@outage.get("/lodf/{branch}", response_class=FastJSON)
def get_lodf(branch: int, s: Session = Depends(get_grid_session)):
    """Line outage distribution factors for one branch outage (fraction of its pre-outage flow moved)."""
    if not 0 <= branch < s.case.nl:
        raise HTTPException(404, "no such branch")
    r = s.lodf(branch)
    v = r["lodf"]
    top = np.argsort(-np.abs(v))
    top = [int(k) for k in top if k != branch][:12]
    return FastJSON({"branch": branch, "lodf": arr(v, 4), "radial": r["radial"], "ms": round(r["ms"], 3),
                     "top": [{"branch": k, "label": s.case.branch_label(k), "lodf": round(float(v[k]), 4)}
                             for k in top]})


@outage.get("/post-outage/{branch}", response_class=FastJSON)
def get_post_outage(branch: int, s: Session = Depends(get_grid_session)):
    """Post-outage branch flows for one outage, exact for the DC model (radial outages included), applied
    to the current state's flows: AC real power when the session solves AC and its last AC solution is of this state
    (not of the state before an edit left unsolved, or before an AC solve that diverged), else DC. `base` says which."""
    from ..engine.contingency import post_outage_flows

    if not 0 <= branch < s.case.nl:
        raise HTTPException(404, "no such branch")
    with s.lock:
        solver = s.solver()
        dc = solver.solve(s.state.pg, s.pd)
        ac = s.mode == "ac" and s.last_ac is not None and s.last_ac_version == s.version
        base = s.last_ac.sf.real if ac else dc.pf
        post, radial, islands = post_outage_flows(solver, base, np.array([branch]))
        rate = s.case.branch[:, RATE_A]
        with np.errstate(divide="ignore", invalid="ignore"):
            loading = np.where(rate > 0, np.abs(post[:, 0]) / rate * 100, np.nan)
        return FastJSON({"branch": branch, "p": arr(post[:, 0], 1), "loading": arr(loading, 1),
                         "radial": bool(radial[0]), "islanded": [] if islands[0] is None else [int(b) for b in islands[0]],
                         "version": s.version, "base": "ac" if ac else "dc"})


register(Tool("outage", "Outage", "o", "Click a branch to open or close it; see the flow change instantly.",
              outage, order=20))

# ---- Transfer (PTDF) ---------------------------------------------------------------------------------
transfer = APIRouter()


class Endpoint(BaseModel):
    kind: Literal["bus", "area", "zone", "buses", "system"]
    id: int | str | list[int]


class TransferReq(BaseModel):
    source: Endpoint
    sink: Endpoint
    basis: Literal["gen", "load"] = "gen"
    mw: float = Field(100.0, description="transfer size used for the incremental-flow view")


@transfer.post("/ptdf", response_class=FastJSON)
def post_ptdf(req: TransferReq, s: Session = Depends(get_session)):
    """Power transfer distribution factors for a source→sink transfer (bus, area, zone or bus set)."""
    try:
        return ptdf_payload(s, req.source.model_dump(), req.sink.model_dump(), req.basis)
    except (KeyError, ValueError) as e:
        raise HTTPException(400, str(e.args[0] if isinstance(e, KeyError) and e.args else e)) from None


from .transfer import router as _atc_router  # noqa: E402  (FCITC with contingencies; also registers Hosting)

transfer.routes.extend(_atc_router.routes)

register(Tool("transfer", "Transfer", "t", "Choose a source and a sink: PTDF heat map, and the transfer capability "
              "with contingencies (FCITC) with its limiter table, in several directions.", transfer, order=30))

# ---- Contingency -------------------------------------------------------------------------------------
contingency = APIRouter()


class CtgReq(BaseModel):
    ac_top_k: int | None = Field(None, ge=0, le=10_000_000)
    limit: int = Field(60, ge=1, le=5000)
    source: Literal["n1", "imported"] = Field("n1", description="every branch, or the case's imported .con list")
    monitored: bool = Field(True, description="apply the case's imported monitored set (.mon), when it has one")


def _ctg_progress(s: Session):
    def progress(done, total):
        broadcast(s, {"type": "progress", "tool": "contingency", "done": done, "total": total})
    return progress


def job_payload(s: Session, limit: int) -> dict:
    job = s.ctg_job
    if job is None:
        raise HTTPException(404, "no N-1 run in this session; start one with POST .../contingency/jobs")
    # the state before the results: a job that finishes between the two reads then reads "running" with every result,
    # never "done" with a partial ranking (the poll after it sees "done")
    prog = job.progress()
    out = job.result()
    out["base"] = job.base
    p = ctg_payload(s, out, limit, job)
    p["job"] = {**prog, "mode": job.mode, "error": job.error, "stale": job.version != s.version,
                "source": getattr(job, "source", "n1"), "monitored": getattr(job, "monitored", False)}
    return p


@contingency.post("/contingency", response_class=FastJSON)
async def post_contingency(req: CtgReq, s: Session = Depends(get_grid_session)):
    """N-1 over every in-service branch, blocking: DC LODF screen, then AC on the worst `ac_top_k` (all by
    default). The UI uses the background job below."""
    try:
        out = await run_in_threadpool(s.contingency, req.ac_top_k, _ctg_progress(s), req.source, req.monitored)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    return FastJSON(ctg_payload(s, out, req.limit))


@contingency.post("/contingency/jobs", response_class=FastJSON)
async def start_contingency_job(req: CtgReq, s: Session = Depends(get_grid_session)):
    """Start N-1 in the background. Returns at once with the DC-ranked list; poll the job for AC results
    as they land (worst DC outages first), progress and the ETA. Starting a new run cancels the previous one."""
    try:
        await run_in_threadpool(s.start_contingency, req.ac_top_k, _ctg_progress(s), req.source, req.monitored)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    return FastJSON(job_payload(s, req.limit))


@contingency.get("/contingency/sets", response_class=FastJSON)
def get_contingency_sets(s: Session = Depends(get_grid_session)):
    """What can be run: N-1 over every in-service branch, and the case's imported list and monitored set."""
    with s.lock:
        return s.contingency_sets()


@contingency.get("/contingency/jobs/current", response_class=FastJSON)
def get_contingency_job(limit: int = 60, s: Session = Depends(get_session)):
    """The running or last N-1 run: partial or final ranking, progress, ETA, and whether the network changed."""
    return FastJSON(job_payload(s, max(1, min(limit, 5000))))


@contingency.delete("/contingency/jobs/current", response_class=FastJSON)
def cancel_contingency_job(limit: int = 60, s: Session = Depends(get_session)):
    """Cancel the running N-1: queued outages are dropped, solves in flight finish. Results so far stay. With no run
    in this session, nothing to cancel: `{"job": null}`, as the other tools' jobs answer."""
    if s.ctg_job is None:
        return FastJSON({"job": None})
    s.ctg_job.cancel()
    return FastJSON(job_payload(s, max(1, min(limit, 5000))))


@contingency.get("/contingency/estimate", response_class=FastJSON)
async def get_contingency_estimate(s: Session = Depends(get_grid_session)):
    """Expected wall time of a full AC N-1: a few timed outage solves × outages ÷ workers."""
    return await run_in_threadpool(s.n1_estimate)


register(Tool("contingency", "Contingency", "c", "N-1: full AC over every outage in the background, DC LODF screen first.",
              contingency, order=40))

# ---- OPF ---------------------------------------------------------------------------------------------
opf = APIRouter()


class OPFReq(BaseModel):
    backend: Literal["highs", "linopy"] | None = None
    segments: int = Field(PWL_SEGMENTS, ge=1, le=50, description="pieces per unit's offer curve: more approach the "
                                                                 "quadratic-cost answer")


@opf.post("/opf", response_class=FastJSON)
async def post_opf(req: OPFReq, s: Session = Depends(get_grid_session)):
    """DC optimal power flow: LMPs, binding constraints and shadow prices."""
    from ..engine.opf import OPFError

    try:
        r = await run_in_threadpool(s.opf, req.backend, None, req.segments)
    except OPFError as e:
        raise HTTPException(409, str(e)) from None
    return FastJSON(opf_payload(s, r))


from .scopf import router as _scopf_router  # noqa: E402  (the security-constrained mode)

opf.routes.extend(_scopf_router.routes)

register(Tool("opf", "OPF", "p", "DC-OPF and security-constrained dispatch with reserves: LMP contour, binding "
              "(element, contingency) pairs and shadow prices, MCPCs.", opf, order=50))

register(Tool("lab", "Approximations", "l", "Shortcuts in use, with their measured error and speedup.", order=90,
              endpoints=["/approximations"]))
