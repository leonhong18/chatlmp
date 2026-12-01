"""The time-series tool: hourly security-constrained dispatch over Operating Days (docs/timeseries.md).

A run is the agent command `timeseries` on the session's case and edits (the scenario overlay), started as a
detached job: the same job, cache and Parquet files as `chatlmp timeseries`, so a UI run and an agent run of the
same work are one run. The UI polls the job and reads each hour's arrays for the map from the run's Parquet.

    POST   /api/sessions/{sid}/timeseries/jobs      start (or find) the run for this session's network
    GET    /api/timeseries/jobs/{job}               state and progress; the per-hour result when done
    DELETE /api/timeseries/jobs/{job}               cancel (finished hours are kept)
    GET    /api/timeseries/jobs/{job}/hours/{ts}    one hour's prices, flows and binding pairs (the map)
    GET    /api/timeseries/inputs                   the named inputs providers and the bundled synthetic day
    POST   /api/timeseries/inputs?name=             store an inputs file (CSV or Parquet body) for a run

A plug-in's provider may add routes of its own (`Plugin.routers`), such as what its archive covers.
"""
from __future__ import annotations

import json
import os
import uuid
from pathlib import Path

import numpy as np
import pandas as pd
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import ConfigDict, Field

from ..api.deps import get_session
from ..api.serialize import FastJSON, arr
from ..session import Session
from ..timeseries.runner import COUPLING_NOTE, TimeseriesOptions
from . import Tool, register

router = APIRouter()
global_router = APIRouter(prefix="/api/timeseries", tags=["timeseries"])


class TimeseriesRequest(TimeseriesOptions):
    model_config = ConfigDict(extra="forbid")  # a misspelt option is refused, never run with the default

    no_cache: bool = Field(False, description="solve again even when this exact run is stored")


def _check(req: TimeseriesRequest, s: Session) -> None:
    """Refuse, before a job is made, what the run would only fail on later: no inputs, no first day, hours an inputs
    file lacks (`runner.check`), and an outage of an element this session's network does not have."""
    from ..agent.errors import AgentError
    from ..timeseries import provider as P
    from ..timeseries.runner import check, positional_outages

    if req.inputs is None and P.default() is None:
        raise HTTPException(400, "no hourly inputs: this server has no inputs provider, so give `inputs`: a file stored "
                                 f"with POST /api/timeseries/inputs, or the bundled synthetic day {P.SAMPLE}")
    try:
        src = req.provider()
        if req.start is None and src.default_start() is None:
            raise HTTPException(400, f"give `start`, the first Operating Day (YYYY-MM-DD): {src.title or src.id} "
                                     "has no default day")
        check(req)
    except P.InputsError as e:
        raise HTTPException(400, e.message) from None
    try:
        with s.lock:
            positional_outages(s, req.outages)
    except AgentError as e:
        raise HTTPException(400, f"outages: {e.message}") from None
    except (IndexError, KeyError, ValueError) as e:
        raise HTTPException(400, f"outages: {e}") from None


def _submit(inputs: dict) -> dict:
    from ..agent import jobs
    from ..agent.errors import AgentError

    try:
        # restart: a cancelled run is run again (its finished hours come back), not handed back as it was
        out, finished = jobs.submit("timeseries", inputs, detach=True, restart=True)
    except AgentError as e:
        raise HTTPException(_status(e.code), e.message) from None
    return _view_id(out["job"]["id"] if finished else out["job"])


def _status(code: str) -> int:
    return {"not_found": 404, "unavailable": 503, "invalid_input": 400, "usage": 400, "refused": 403,
            "solve_failed": 409, "pending": 202}.get(code, 500)


def _dir(job: str) -> Path:
    from ..agent import store
    from ..agent.errors import AgentError

    if not job.startswith("ts-"):
        raise HTTPException(404, f"{job} is not a time-series run")
    try:
        return store.find_run(job)
    except AgentError as e:
        raise HTTPException(404, e.message) from None


def _view_id(job: str) -> dict:
    from ..agent import jobs

    d = _dir(job)
    doc = jobs.status(d)
    out = {"job": {"id": doc["id"], "state": doc["state"], "progress": doc.get("progress"), "error": doc.get("error"),
                   "inputs": {k: doc["inputs"].get(k) for k in ("start", "days", "source", "as_of", "case", "inputs")},
                   "target": doc.get("target")}}
    if doc["state"] in ("done", "cancelled") and (d / "result.json").is_file():
        res = jobs.results(d)
        rows = pd.read_parquet(d / "hours.parquet") if (d / "hours.parquet").is_file() else pd.DataFrame()
        out["result"] = {"summary": res["summary"], "notes": res["notes"], "zones": res["zones"],
                         "top_pairs": res["top_pairs"], "status": res["status"],
                         "hours": json.loads(rows.to_json(orient="records")) if len(rows) else []}
    return out


@router.post("/timeseries/jobs", response_class=FastJSON)
async def start_timeseries(req: TimeseriesRequest, s: Session = Depends(get_session)):
    """Start (or find) the time-series run of this session's case and edits."""
    if s.market is not None:
        raise HTTPException(400, "a market case has no network to dispatch")
    await run_in_threadpool(_check, req, s)
    inputs = {**req.model_dump(mode="json"), "case": s.base_case.id, "edits": s.edit_ops(), "limit": 500}
    return await run_in_threadpool(_submit, inputs)


@global_router.get("/jobs/{job}", response_class=FastJSON)
def get_job(job: str):
    """A run's state and progress, with every hour's row, the run summary and the top pairs once it is done."""
    return _view_id(job)


@global_router.delete("/jobs/{job}", response_class=FastJSON)
def cancel_job(job: str):
    from ..agent import jobs

    jobs.cancel(_dir(job))
    return _view_id(job)


@global_router.get("/jobs/{job}/hours/{ts}", response_class=FastJSON)
def get_hour(job: str, ts: str, limit: int = 100):
    """One hour of a run: bus prices with their energy and congestion terms, branch flows, loading and shadow
    prices, the binding pairs (worst first) with each one's shift factor by zone."""
    d = _dir(job) / "hours" / ts
    if (d / "error.json").is_file():
        return {"ts": ts, "error": json.loads((d / "error.json").read_text())}
    if not (d / "bus.parquet").is_file():
        raise HTTPException(404, f"hour {ts} has not been solved in {job}")
    bus = pd.read_parquet(d / "bus.parquet")
    br = pd.read_parquet(d / "branch.parquet")
    pair = pd.read_parquet(d / "pair.parquet")
    sf = pd.read_parquet(d / "sf.parquet")
    pairs = json.loads(pair.head(max(1, min(limit, 5000))).to_json(orient="records"))
    if len(sf):
        g = sf.groupby(["element", "contingency"])
        sfd = {k: dict(zip(v.zone, v.sf.round(4))) for k, v in g}
        for q in pairs:
            q["sf"] = sfd.get((q["element"], q["contingency"]), {})
    return {"ts": ts, "lmp": arr(bus.lmp.to_numpy(), 3), "congestion": arr(bus.congestion.to_numpy(), 3),
            "p": arr(br.p.to_numpy(), 1), "loading": arr(br.loading.to_numpy(), 1), "mu": arr(br.mu.to_numpy(), 3),
            "off": np.flatnonzero(~br.on.to_numpy()).tolist(), "pairs": pairs, "pairs_total": int(len(pair))}


# ---- inputs: the named providers, the bundled day and uploaded files ----------------------------------------
UPLOADS = "timeseries/inputs"  # under $CHATLMP_DATA: uploaded inputs files, named by their content
MAX_UPLOAD = 64 * 1024 * 1024


def _summary(path: Path) -> dict:
    from ..timeseries.files import FileInputs

    return FileInputs(path).coverage()


@global_router.get("/inputs", response_class=FastJSON)
def list_inputs():
    """Where a run's hours can come from: the plug-ins' named providers (the default first), and the bundled
    synthetic day (an inputs file: docs/timeseries.md, "The inputs file")."""
    from ..timeseries import provider as P

    sample = P.locate(P.SAMPLE)
    out = [{"id": p.id, "title": p.title, "default": bool(getattr(p, "default", False)), "owner": P.owner(p.id)}
           for p in P.providers()]
    out.sort(key=lambda p: not p["default"])
    return {"providers": out, "sample": {"inputs": P.SAMPLE, **_summary(sample)} if sample else None,
            "coupling": COUPLING_NOTE}


@global_router.post("/inputs", response_class=FastJSON)
async def upload_inputs(request: Request, name: str = "inputs.csv"):
    """Store an inputs file (the request body: CSV or Parquet) under the data directory, named by its content, and
    check it. Its `inputs` is what a run then takes."""
    from ..config import DATA
    from ..timeseries.files import parse
    from ..timeseries.provider import InputsError

    raw = await request.body()
    if not raw:
        raise HTTPException(400, "send the file as the request body")
    if len(raw) > MAX_UPLOAD:
        raise HTTPException(413, f"an inputs file is at most {MAX_UPLOAD // 2 ** 20} MB")
    base = Path(name).name or "inputs.csv"
    try:
        t = parse(raw, base)
    except InputsError as e:
        raise HTTPException(400, e.message) from None
    ext = ".parquet" if raw[:4] == b"PAR1" else ".csv"
    d = DATA / UPLOADS
    d.mkdir(parents=True, exist_ok=True)
    f = d / f"{t.sha}{ext}"
    if not f.is_file():
        tmp = d / f".{t.sha}.{uuid.uuid4().hex}.tmp"
        tmp.write_bytes(raw)
        os.replace(tmp, f)
    # resolved, as a run stores its inputs (timeseries/provider.normalise): the UI names a run's file by comparing the
    # two, and a data folder behind a link (macOS's /var -> /private/var) would otherwise never match
    return {"inputs": str(f.resolve()), "name": base, **_summary(f)}


TOOLS = [Tool("timeseries", "Time series", "j", "A security-constrained dispatch for every hour of one or more days, "
                                               "each on its own topology, with a timeline that drives the map.",
              router, order=55)]
for _t in TOOLS:
    register(_t)

__all__ = ["router", "global_router", "TOOLS"]
