"""The OPF tool's security-constrained mode: SCOPF with reserves (`engine/scopf.py`), blocking or as a job.

POST .../scopf runs and returns the result (agents, small cases); POST .../scopf/jobs runs it in the background with
its iterations streamed over the session's websocket (the UI). Both take `ScopfOptions` as the body, so the API, the
CLI and the MCP tool share one schema (`GET /api/scopf/schema`).
"""
from __future__ import annotations

from typing import Literal

import numpy as np
from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import Field

from ..api.deps import broadcast, get_grid_session, get_session
from ..agent.identity import tag
from ..api.serialize import FastJSON, arr
from ..engine.opf import OPFError
from ..engine.scopf import ScopfOptions, ScopfResult, result_payload
from ..model.case import RATE_A
from ..session import Session

router = APIRouter()
schema_router = APIRouter()


class ScopfRequest(ScopfOptions):
    limit: int = Field(200, ge=1)  # binding pairs returned, worst first
    engine: Literal["pypsa", "kernel"] | None = None  # whose LP: PyPSA's LOPF or the kernel's; None: the session's

    def options(self) -> ScopfOptions:
        return ScopfOptions(**self.model_dump(exclude={"limit", "engine"}))


def scopf_payload(s: Session, r: ScopfResult, limit: int = 200, job=None) -> dict:
    """The result for the UI: OPF-shaped arrays for the map (prices, flows, per-branch shadow price) plus the full
    machine-readable result under `scopf`. A background `job` describes its rows from the network it ran on (an edit
    since then makes it stale, not renamed)."""
    c = s.case if job is None else job.case
    names = s if job is None else job.ids
    d = result_payload(c, r, limit)
    rate = c.branch[:, RATE_A]
    with np.errstate(divide="ignore", invalid="ignore"):
        loading = np.where(rate > 0, np.abs(r.flow) / rate * 100, np.nan)
    mu = np.zeros(c.nl)
    for p in r.pairs:
        k = int(r.mon.branch[p.element])
        if p.mu and k >= 0:
            mu[k] += p.mu
    binding = np.flatnonzero(mu != 0)
    binding = binding[np.argsort(-np.abs(mu[binding]))]
    kv = c.branch_kv()
    worst: dict[int, dict] = {}
    for q in d["pairs"]:
        if q["branch"] is not None and q["branch"] not in worst:
            worst[q["branch"]] = q
    pd = r.pd
    live = np.isfinite(r.lmp)
    rent = sum(abs(p.mu) * abs(p.flow) for p in r.pairs)
    return {
        "mode": "opf", "kind": "scopf", "version": r.version, "status": d["status"], "solver_status": r.status,
        "objective": d["objective"],
        "lambda": d["lambda"], "notes": d["notes"], "bus": {"lmp": d["bus"]["lmp"]},
        "branch": {"p": arr(r.flow, 1), "loading": arr(loading, 1), "mu": arr(mu, 3)},
        "gen": {"p": arr(r.pg, 1)},
        "binding": tag(names, [
            {"branch": int(k), "label": c.branch_label(int(k)), "mu": round(float(abs(mu[k])), 3),
             "dir": int(np.sign(mu[k])), "flow": round(float(worst[k]["flow"]) if k in worst else float(r.flow[k]), 1),
             "limit": round(float(worst[k]["limit"]) if k in worst else float(rate[k]), 1),
             "violation": round(float(worst[k]["violation"]) if k in worst else 0.0, 2), "kv": float(kv[k])}
            for k in binding]),
        "summary": {
            "cost_per_h": round(r.cost, 0), "lambda": round(r.lam, 2),
            "lmp_min": round(float(np.nanmin(r.lmp)), 2), "lmp_max": round(float(np.nanmax(r.lmp)), 2),
            "lmp_load_weighted": round(float(np.nansum(r.lmp * pd) / max(pd[live].sum(), 1e-9)), 2),
            "binding": d["binding_pairs"], "relaxed_limits": d["relaxed_limits"], "relaxed_mw": d["relaxed_mw"],
            "congestion_rent": round(rent, 0),
            "gen_mw": round(float(r.pg.sum()), 1), "load_mw": round(float(pd[live].sum()), 1),
            "solve_ms": round(r.timings["total_ms"], 1), "backend": "highs", "engine": r.engine,
            "cost_model": s.state.cost_model if job is None else job.cost_model,
            "max_loading": round(float(np.nanmax(loading)), 1) if np.isfinite(loading).any() else None,
            **{k: d[k] for k in ("segments", "no_load_per_h", "note")},  # the OPF's words (engine/opf.py cost_summary)
        },
        "scopf": {**d, "pairs": tag(names, d["pairs"])},
    }


def _job_view(s: Session, limit: int) -> dict:
    job = s.scopf_job
    if job is None:
        raise HTTPException(404, "no SCOPF run in this session; start one with POST .../scopf/jobs")
    out = {"job": {**job.view(), "stale": job.version != s.version}}
    if job.result is not None and job.state == "done":
        out["result"] = scopf_payload(s, job.result, limit, job)
    return out


@router.post("/scopf", response_class=FastJSON)
async def post_scopf(req: ScopfRequest, s: Session = Depends(get_grid_session)):
    """Security-constrained DC-OPF with optional AS co-optimisation, blocking: dispatch, λ and LMP components,
    binding (element, contingency) pairs with shadow prices, MCPCs. Deterministic for the same inputs."""
    try:
        r = await run_in_threadpool(s.scopf, req.options(), engine=req.engine)
    except OPFError as e:
        raise HTTPException(409, str(e)) from None
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    return FastJSON(scopf_payload(s, r, req.limit))


@router.post("/scopf/jobs", response_class=FastJSON)
async def start_scopf_job(req: ScopfRequest, s: Session = Depends(get_grid_session)):
    """Start a SCOPF in the background; each constraint-generation iteration is broadcast as it lands."""

    def progress(job):
        broadcast(s, {"type": "scopf", "state": job.state})

    def on_iteration(rec):
        broadcast(s, {"type": "progress", "tool": "scopf", "iteration": rec["iteration"], "rows": rec["rows"],
                      "violations": rec["violations"]})

    try:
        job = await run_in_threadpool(s.start_scopf, req.options(), progress, req.engine, on_iteration)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    return {"job": job.view()}


@router.get("/scopf/jobs/current", response_class=FastJSON)
def get_scopf_job(limit: int = 200, s: Session = Depends(get_session)):
    """The running or last SCOPF: state, iterations so far, and the result once done."""
    return FastJSON(_job_view(s, max(1, min(limit, 20000))))


@router.delete("/scopf/jobs/current", response_class=FastJSON)
def cancel_scopf_job(s: Session = Depends(get_session)):
    """Stop the running SCOPF after its current iteration."""
    if s.scopf_job is not None:
        s.scopf_job.cancel()
    return {"job": s.scopf_job.view() if s.scopf_job else None}


@router.get("/scopf/flows/{contingency}", response_class=FastJSON)
def get_scopf_flows(contingency: int, s: Session = Depends(get_grid_session)):
    """Every branch's flow after one contingency (−1: base case) at the last SCOPF dispatch."""
    r = s.last_scopf
    if r is None:
        raise HTTPException(404, "no SCOPF result for the current network; run one first")
    if not -1 <= contingency < r.ctgs.n:
        raise HTTPException(404, "no such contingency in the run")
    p = r.post_flows(contingency)
    rate = s.case.branch[:, RATE_A]
    if r.options.rating == "b":
        from ..model.case import RATE_B

        rb = s.case.branch[:, RATE_B]
        rate = np.where((rb > 0) & (contingency >= 0), rb, rate)
    with np.errstate(divide="ignore", invalid="ignore"):
        loading = np.where(rate > 0, np.abs(p) / rate * 100, np.nan)
    return {"contingency": contingency, "label": r.ctgs.name(contingency), "p": arr(p, 1), "loading": arr(loading, 1),
            "version": r.version}


@schema_router.get("/api/scopf/schema")
def scopf_schema():
    """JSON Schema of the SCOPF options (the body of POST .../scopf)."""
    return ScopfRequest.model_json_schema()
