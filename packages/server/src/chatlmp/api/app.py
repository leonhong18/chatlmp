"""FastAPI application: REST + WebSocket API, the basemap tile archive, and the built frontend.

Run with `uv run uvicorn chatlmp.api.app:app --port 8770` (scripts/dev does this). Everything is
served from 127.0.0.1; the app makes no outbound requests (the CDN-loaded `/docs` explorer is off unless
CHATLMP_API_DOCS=1), and `guard.LocalOnly` refuses other web pages.
"""
from __future__ import annotations

import asyncio
import os
import re
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError

from .. import approx, brand
from ..agent import target
from ..agent.commands.discovery import UI_URL, kept_label
from ..agent.errors import AgentError
from ..agent.hashing import case_fingerprint
from ..cases import default_case, get_provider, load_network, notice_of, providers
from ..config import FRONTEND_DIST, REPO, basemap_path
from ..engine.scopf import ScopfOptions
from ..session import Session
from ..tools import tools
from .deps import broadcast, get_session, set_loop, store
from .guard import LocalOnly
from .serialize import FastJSON, network_payload, result_payload, state_payload


@asynccontextmanager
async def lifespan(app: FastAPI):
    set_loop(asyncio.get_running_loop())
    if os.environ.get("CHATLMP_PRELOAD", "1") == "1":
        # Warm the default case (when one is built) so the first page load is instant, and the AC worker pool so the
        # first N-1 sweep does not pay process start-up.
        case_id = await run_in_threadpool(_preload)
        if case_id is not None:
            try:
                from ..engine import parallel

                parallel.warm(case_id)
            except Exception:  # pragma: no cover - the pool is an optimization
                pass
    yield
    from ..engine import parallel
    from ..pypsa_model import isolate

    parallel.shutdown()
    isolate.shutdown()  # the isolated PyPSA OPFs' pool: a solve in flight is cancelled, not awaited


def _preload() -> str | None:
    case_id = default_case()
    if case_id is not None:
        load_network(case_id)  # the case, its pypsa.Network and its view (and PyPSA's import, paid once)
    return case_id


# FastAPI's explorer pages load Swagger UI and ReDoc from cdn.jsdelivr.net, scripts that would run on this API's own
# origin (where the Origin check cannot tell them from the UI): off unless asked for. /openapi.json is always served.
API_DOCS = os.environ.get("CHATLMP_API_DOCS", "") == "1"
app = FastAPI(title="Chat LMP API", version="0.1.0", lifespan=lifespan, default_response_class=FastJSON,
              description="Power flow, sensitivities, contingency analysis and DC-OPF for the Chat LMP UI. "
                          "See docs/api.md.", docs_url="/docs" if API_DOCS else None,
              redoc_url="/redoc" if API_DOCS else None)
app.add_middleware(LocalOnly)  # Host on every request, Origin on state changes and WebSockets (docs/security.md)


# ---- cases and sessions -------------------------------------------------------------------------------
@app.get("/api/health")
def health():
    return {"ok": True, "basemap": bool(basemap_path())}


@app.get("/api/cases")
def list_cases():
    """Every case, and which one is the default (`default`: the case the UI opens; none unless a plug-in's
    reconstructed case is built). `quick`: the line the welcome view's "Start here" offers the case with (a sample case), else null.
    `notice`: the notice the case's provider declares (cases/__init__.py), else null."""
    default = default_case()
    out = []
    for p in providers():
        ok, why = p.available()
        out.append({"id": p.id, "title": p.title, "description": p.description, "available": ok, "reason": why,
                    "uploaded": getattr(p, "uploaded", False), "default": p.id == default,
                    "quick": getattr(p, "quick", None), "notice": notice_of(p)})
    return {"cases": out}


@app.get("/api/tools")
def list_tools():
    return {"tools": [t.view() for t in tools()]}


class CreateSession(BaseModel):
    case: str | None = None  # None: the default case (`cases.default_case`); a snapshot brings its own
    mode: Literal["dc", "ac"] = "dc"
    snapshot: str | None = None  # an agent's snapshot (docs/agents.md): its case, with its edits in the undo history
    # edits to replay on the case, in the CLI's terms (elements by case row or name, as a session's history logs them):
    # the UI reopens a session the server lost this way
    edits: list[dict] | None = None


def _result(s: Session, mode: str | None = None, **kw) -> dict:
    with s.lock:  # solve and serialize the same state
        return result_payload(s, s.solve(mode, **kw))


def _solve_query(request: Request) -> str | None:
    """`?solve=none|dc|ac` (absent: the session's mode), refused before anything is applied when it is anything else:
    an unknown mode used to solve DC and become the session's mode."""
    mode = request.query_params.get("solve")
    if mode not in (None, "none", "dc", "ac"):
        raise HTTPException(400, f"unknown solve mode {mode!r}: use none, dc or ac")
    return mode


def _touch(s: Session) -> None:
    s.touched = time.time()  # "newest-used first" in GET /api/sessions (the agent's `snapshot pull` default)


def _agent_detail(e: AgentError) -> str:
    return f"{e.message} ({e.fix})" if e.fix else e.message


_AGENT_STATUS = {"not_found": 404, "unavailable": 409, "invalid_input": 400, "usage": 400}


def _from_target(spec: dict) -> Session:
    """A UI session for a snapshot (`{"snapshot": id}`) or a case with edits (`{"case": id, "edits": [...]}`): each edit
    applied as a normal edit, so the user can undo it."""
    try:
        r = target.resolve(spec)  # checks a snapshot's case fingerprint and validates every edit
    except AgentError as e:
        raise HTTPException(_AGENT_STATUS.get(e.code, 500), _agent_detail(e)) from None
    s = store.create(r.case_id)
    where = f"snapshot {r.snapshot}: " if r.snapshot else ""
    for i, e in enumerate(r.edits):
        try:
            s.apply(e)
        except (ValueError, KeyError, IndexError, AgentError) as ex:
            store.close(s.id)
            msg = _agent_detail(ex) if isinstance(ex, AgentError) else str(ex)
            raise HTTPException(400, f"{where}edit {i + 1} ({e['op']}): {msg}") from None
    return s


@app.post("/api/sessions")
async def create_session(req: CreateSession):
    if req.case is None and not req.snapshot:
        req.case = await run_in_threadpool(default_case)
        if req.case is None:
            raise HTTPException(400, "no case given, and there is no default case: name one, e.g. texas2k or ieee118 "
                                     "(GET /api/cases)")
    try:
        if req.snapshot:
            s = await run_in_threadpool(_from_target, {"snapshot": req.snapshot})
        elif req.edits:
            s = await run_in_threadpool(_from_target, {"case": req.case, "edits": req.edits})
        else:
            s = await run_in_threadpool(store.create, req.case)
    except KeyError as e:  # its text as written: str() of a KeyError quotes it
        raise HTTPException(404, f"{e.args[0] if e.args else e} (GET /api/cases)") from None
    except FileNotFoundError as e:
        raise HTTPException(404, str(e)) from None
    except ValueError as e:  # a case whose files no longer build a model (an upload changed on disk)
        raise HTTPException(422, f"case {req.case!r} could not be loaded: {e}") from None
    _touch(s)

    def opened() -> dict:
        with s.lock:  # one state: an edit sent on the new id waits for the payload
            return {"network": network_payload(s), "state": state_payload(s), "result": _result(s, req.mode),
                    "history": s.history_view(), "approximations": approx.catalogue_view(s.approx)}

    return FastJSON(await run_in_threadpool(opened))


def _updated(s: Session) -> float:
    # tool endpoints also apply edits; the newest edit's time covers them
    return max([getattr(s, "touched", 0.0)] + [e.t for e in s.history[-1:]])


def _case_title(case_id: str) -> str:
    try:
        return get_provider(case_id).title
    except KeyError:  # an upload deleted since the session was opened
        return case_id


@app.get("/api/sessions")
def list_sessions():
    """The open sessions, newest-used first (`chatlmp snapshot pull` hands the first to an agent)."""
    with store.lock:
        sessions = list(store.sessions.values())
    rows = [{"id": s.id, "case": s.base_case.id, "title": _case_title(s.base_case.id), "version": s.version,
             "edits": len(s.history), "updated": round(_updated(s), 3)} for s in sessions]
    return {"sessions": sorted(rows, key=lambda r: -r["updated"])}


class SnapshotReq(BaseModel):
    label: str | None = None


@app.post("/api/sessions/{sid}/snapshot")
def snapshot_session(req: SnapshotReq | None = None, s: Session = Depends(get_session)):
    """Save the live session as an agent snapshot (case + edits by content hash) and say how to run it."""
    if s.market is not None:
        raise HTTPException(400, "a market case has no network edits to hand over; snapshot a grid case "
                                 "(texas2k, ieee118, an upload)")
    with s.lock:
        ops = s.edit_ops()
    try:
        edits = [target.parse_edit(e) for e in ops]
    except AgentError as e:
        raise HTTPException(400, _agent_detail(e)) from None
    try:
        fp = case_fingerprint(s.base_case)
    except FileNotFoundError as e:  # an upload whose re-import failed: the session lives on, its files build nothing
        raise HTTPException(409, f"this case's files no longer build a model, so a snapshot of it could not be opened "
                                 f"anywhere ({e}); import the upload again, then snapshot") from None
    r = target.Resolved(s.base_case.id, edits, None, fp)
    doc = target.make_snapshot(r, req.label if req else None)
    return {"snapshot": doc["id"], "case": doc["case"], "edits": doc["edits"], "label": doc["label"],
            **kept_label(doc), "ui": f"{UI_URL}/?snapshot={doc['id']}",
            "cli": f"{brand.COMMAND} opf --snapshot {doc['id']}"}


@app.delete("/api/sessions/{sid}/jobs")
def cancel_session_jobs(sid: str):
    """Stop the session's background jobs (N-1, SCOPF, transfer and hosting studies): the UI leaves a session behind
    on every case switch. The session stays open. A session already gone (closed or evicted) has no jobs: nothing to
    stop, so that is not an error either."""
    try:
        s = store.get(sid)
    except KeyError:
        return {"cancelled": [], "session": None}
    with s.lock:
        return {"cancelled": s.cancel_jobs(), "session": sid}


@app.get("/api/sessions/{sid}/network")
def get_network(s: Session = Depends(get_session)):
    with s.lock:  # one network version throughout: an edit landing midway waits
        return FastJSON(network_payload(s))


@app.get("/api/sessions/{sid}/state")
def get_state(s: Session = Depends(get_session)):
    with s.lock:
        return FastJSON({"state": state_payload(s), "history": s.history_view()})


class SolveReq(BaseModel):
    mode: Literal["dc", "ac"] = "dc"
    method: Literal["nr", "fdxb"] | None = None
    flat: bool = False
    enforce_q_limits: bool = True


@app.post("/api/sessions/{sid}/solve")
async def solve(req: SolveReq, s: Session = Depends(get_session)):
    kw: dict[str, Any] = {}
    if req.mode == "ac":
        kw = {"method": req.method, "flat": req.flat, "enforce_q_limits": req.enforce_q_limits}
    try:
        res = await run_in_threadpool(_result, s, req.mode, **kw)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    broadcast(s, {"type": "result", "result": res})
    return FastJSON(res)


class EditReq(BaseModel):
    op: str
    model_config = {"extra": "allow"}


def _edit_response(s: Session, edit_label: str | None, solve_mode: str | None, structure: dict | None = None,
                   steps: list | None = None, from_version: int | None = None) -> dict:
    """The state after an edit (its undo or redo, or an edit-list rewrite), and the result unless `solve_mode` is
    "none". `network_version` says when the network itself changed: after an added or removed element (`structure`
    says which, and what islanded) `GET …/network` has new arrays; after a changed attribute `patch` carries the
    payload's columns the step changed (`edit_list.patch`; null after a reset: re-fetch) (docs/flexibility.md, "API")."""
    from ..edit_list import patch

    with s.lock:
        out = {"edit": edit_label, "state": state_payload(s), "history": s.history_view(),
               "network_version": s.net_version, "structure": structure or {"added": {}, "removed": {}, "islanded": None}}
        if steps is not None and from_version is not None and from_version != s.net_version:
            out["patch"] = patch(s, steps, from_version)
        if solve_mode != "none":
            try:
                out["result"] = _result(s, solve_mode)
            except ValueError as e:  # e.g. AC asked of a DC-only case: report, keep the edit
                out["result_error"] = str(e)
        return out


def _step(s: Session, step, solve_mode: str | None, undone: bool = False) -> tuple:
    """Run one step (`step()`: an edit, an undo or a redo, returning its Edit or None) and build its reply in one hold
    of the session's lock, so the reply's `patch` spans exactly this step's network change and carries its rows, even
    with other steps in flight. Returns (the Edit or None, the reply)."""
    with s.lock:
        nv0 = s.net_version
        e = step()
        return e, _edit_response(s, e.label if e else None, solve_mode, e.structure(undone=undone) if e else None,
                                 [e] if e else None, nv0)


def _apply(s: Session, op: dict):
    """One edit from the UI (REST or WebSocket): validated and normalised by the CLI's own validator
    (`target.parse_edit`: types, ranges, finite numbers, no unknown fields), so the live session, its history and its
    snapshot hand-off read the same edit. Its integer `branch` and `gen` fields are positions in the payload, so they
    become the elements' references (`refs.positional_op`) before the op is applied and logged."""
    op = target.parse_edit(op)
    with s.lock:
        if s.view is not None and op.get("op") != "reset":
            from ..pypsa_model.refs import positional_op

            op = positional_op(s.view, op)
        return s.apply(op)


def _edited(s: Session, label: str | None) -> None:
    """Tell every socket on the session that its state changed (an edit, an undo or a redo, from any client)."""
    broadcast(s, {"type": "edit", "label": label, "version": s.version, "network_version": s.net_version})


def _edit_error(ex: Exception) -> HTTPException:
    if isinstance(ex, AgentError):
        return HTTPException(_AGENT_STATUS.get(ex.code, 400), _agent_detail(ex))
    return HTTPException(400, str(ex))


@app.post("/api/sessions/{sid}/edit")
async def edit(req: EditReq, request: Request, s: Session = Depends(get_session)):
    """Apply one edit (any op of `chatlmp edits`: the operating-point ops, and add_bus, add_branch, add_gen,
    add_load, remove and set on the network) and re-solve in the session's current mode (`?solve=none|dc|ac`
    overrides). Integer `branch` and `gen` fields are positions in the network payload."""
    op = req.model_dump()
    try:
        e, out = await run_in_threadpool(_step, s, lambda: _apply(s, op), _solve_query(request))
    except (ValueError, KeyError, IndexError, AgentError) as ex:
        raise _edit_error(ex) from None
    _touch(s)
    _edited(s, e.label)
    return FastJSON(out)


@app.post("/api/sessions/{sid}/undo")
async def undo(request: Request, s: Session = Depends(get_session)):
    e, out = await run_in_threadpool(_step, s, lambda: s.undo(), _solve_query(request), True)
    _touch(s)
    if e:
        _edited(s, e.label)
    return FastJSON(out)


@app.post("/api/sessions/{sid}/redo")
async def redo(request: Request, s: Session = Depends(get_session)):
    e, out = await run_in_threadpool(_step, s, lambda: s.redo(), _solve_query(request))
    _touch(s)
    if e:
        _edited(s, e.label)
    return FastJSON(out)


# ---- the edit list (docs/flexibility.md, "The edit list") -------------------------------------------------
class EditsReq(BaseModel):
    version: int = Field(description="the history `version` the list was computed from: when the session has moved "
                                     "on since (another edit, an undo, a redo), the answer is 409 and nothing changes")
    edits: list[dict | str] = Field(description="the undo history's edits as they should be, in order, in the CLI's "
                                                "terms (each history entry's `op`, or `--edit` shorthand): integer "
                                                "`branch` and `gen` are case rows, as the history logs them, not "
                                                "positions in the network payload")


class Moved(Exception):
    """The session's edits changed after the client read them."""


def _rewrite(s: Session, req: EditsReq, solve_mode: str | None) -> tuple:
    """The rewrite and its reply in one hold of the session's lock (as `_step`): (label, the reply)."""
    if s.market is not None:
        raise ValueError("a market case has no network edits")
    ops = [target.parse_edit(e) for e in req.edits]
    with s.lock:
        if req.version != s.version:
            raise Moved(f"the session's edits changed since this list was read (version {req.version}, now "
                        f"{s.version}): nothing was changed; read the history again and retry")
        before = (s.elements_added(), s.elements_removed())
        nv0 = s.net_version
        dead0 = s._dead_load()  # the loaded buses already cut off, so the new list's cut is said as an edit's is
        off, new = s.rewrite(ops)
        added, removed = s.elements_added(), s.elements_removed()
        islanded = s._islanded(dead0)

        def diff(a: dict, b: dict) -> dict:  # names in `a` and not in `b`, by kind
            return {k: [x for x in v if x not in b.get(k, [])] for k, v in a.items()}

        def union(a: dict, b: dict) -> dict:
            return {k: v for k in {*a, *b} if (v := a.get(k, []) + b.get(k, []))}

        # what now exists that did not (an add applied, a remove taken off) and what is gone that was there
        structure = {"added": union(diff(added, before[0]), diff(before[1], removed)),
                     "removed": union(diff(before[0], added), diff(removed, before[1])), "islanded": islanded}
        label = f"Edit list: {len(off)} off, {len(new)} applied" if off or new else None
        return label, _edit_response(s, label, solve_mode, structure, off + new, nv0)


@app.put("/api/sessions/{sid}/edits")
async def put_edits(req: EditsReq, request: Request, s: Session = Depends(get_session)):
    """Make these the undo history's edits (the edit list's remove and put back): the edits from the first one that
    differs are undone and the rest applied as new edits, all or nothing, then re-solve as an edit does (`?solve=`).
    `version` is the history version the list was read at: 409, changing nothing, when the session has moved since. A
    list equal to the history changes nothing (no redo lost, nothing broadcast)."""
    try:
        label, out = await run_in_threadpool(_rewrite, s, req, _solve_query(request))
    except Moved as ex:
        raise HTTPException(409, str(ex)) from None
    except (ValueError, KeyError, IndexError, AgentError) as ex:
        raise _edit_error(ex) from None
    _touch(s)
    if label:
        _edited(s, label)
    return FastJSON(out)


def _rows(text: str) -> list[int]:
    try:
        return [int(x) for x in text.split(",") if x.strip()]
    except ValueError:
        raise HTTPException(400, "rows are comma-separated integers (positions in the network payload)") from None


_ROWS = "positions in the network payload, comma-separated"


@app.get("/api/sessions/{sid}/elements")
def get_elements(branch: str = Query("", description=f"branches: {_ROWS}"),
                 gen: str = Query("", description=f"units: {_ROWS}"),
                 bus: str = Query("", description=f"buses, each with its loads: {_ROWS}"),
                 s: Session = Depends(get_session)):
    """Every editable attribute of some branches, units and buses (with their loads), now and in the case (`base`,
    null for an element an edit added): the inspectors' editors."""
    from ..edit_list import elements

    if s.view is None:
        raise HTTPException(400, "a market case has no network elements to edit")
    rows = {"branch": _rows(branch), "gen": _rows(gen), "bus": _rows(bus)}
    with s.lock:
        sizes = {"branch": s.case.nl, "gen": s.case.ng, "bus": s.case.nb}
        for k, v in rows.items():
            bad = [x for x in v if not 0 <= x < sizes[k]]
            if bad:
                raise HTTPException(404, f"{k} {bad[0]} out of range (0..{sizes[k] - 1})")
        return FastJSON(elements(s, **rows))


class ReproduceReq(BaseModel):
    command: Literal["dc", "ac", "opf", "scopf"] = Field("dc", description="the command to run the edits with")
    options: ScopfOptions | None = Field(None, description="scopf: the run's options (an OPF result's `scopf.options`); "
                                                           "each that differs from its default becomes a flag")


@app.post("/api/sessions/{sid}/reproduce")
def post_reproduce(req: ReproduceReq, s: Session = Depends(get_session)):
    """The CLI command and the MCP call that run a command (dc, ac, opf, or scopf with its options) on the session's
    case with its edits: the edit list's Copy as CLI and Copy as MCP. Changes nothing in the session (a cost table it
    loaded is written to a file the command names: `agent.reproduce`)."""
    from ..agent.reproduce import reproduce

    if s.market is not None:
        raise HTTPException(400, "a market case has no network edits to reproduce")
    try:
        with s.lock:
            return reproduce(s, req.command, req.options)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None


# ---- approximations ---------------------------------------------------------------------------------
@app.get("/api/approximations")
def lab():
    return approx.lab_results()


@app.get("/api/sessions/{sid}/approximations")
def get_approx(s: Session = Depends(get_session)):
    return {"settings": s.approx.as_dict(), "catalogue": approx.catalogue_view(s.approx)}


@app.put("/api/sessions/{sid}/approximations")
def put_approx(body: dict, s: Session = Depends(get_session)):
    """Change session settings (`approx.ApproxUpdate`: each setting takes only its own type and values; a body with
    any bad setting changes nothing). `engine` sets the engine of every operation at once; `engine_dc`, `engine_ac`,
    `engine_opf` and `engine_scopf` one each."""
    try:
        update = approx.ApproxUpdate.model_validate(body)
    except ValidationError as e:
        bad = "; ".join(f"{'.'.join(map(str, x['loc'])) or 'body'}: {x['msg']}" for x in e.errors()[:3])
        raise HTTPException(400, bad) from None
    with s.lock:  # never between the settings a solve reads
        update.apply(s.approx)
        return {"settings": s.approx.as_dict(), "catalogue": approx.catalogue_view(s.approx)}


# ---- tools and plug-ins ----------------------------------------------------------------------------
# Every route below is recorded with its owner (the core, or the plug-in that registered the tool or router), so two
# owners of one method and path stop the start (`_check_routes`), naming both.
_ROUTE_OWNERS: dict[int, str] = {}


def _include(router, owner: str, **kw) -> None:
    n = len(app.router.routes)
    app.include_router(router, **kw)
    for r in app.router.routes[n:]:
        _ROUTE_OWNERS[id(r)] = owner


def _route_keys(r):
    """(method, path) of a route, or of every route an included router holds (FastAPI includes them lazily)."""
    contexts = getattr(r, "effective_route_contexts", None)
    if callable(contexts):
        for c in contexts():
            for m in sorted(getattr(c, "methods", None) or ["WEBSOCKET"]):
                yield m, c.path
        return
    if getattr(r, "path", None) is not None:
        for m in sorted(getattr(r, "methods", None) or ["WEBSOCKET"]):
            yield m, r.path


def _check_routes() -> None:
    """Two owners of one method and path stop the start, and so does a route an earlier route of another owner always
    answers first: Starlette serves a request from the first route whose pattern matches it, so a plug-in's
    `GET /api/uploads/special` behind the core's `GET /api/uploads/{uid}` would never be reached."""
    from starlette.routing import compile_path

    from .. import plugins

    claims = plugins.Claims("route")
    seen: list[tuple[str, str, object, str]] = []  # (method, path, its compiled pattern, owner), in matching order
    for r in app.router.routes:
        who = _ROUTE_OWNERS.get(id(r), plugins.CORE)
        for m, path in _route_keys(r):
            claims.claim(f"{m} {path}", who)
            sample = re.sub(r"\{[^}]*\}", "x", path)  # a request this route answers when nothing comes first
            for m0, p0, rx, who0 in seen:
                if m0 == m and who0 != who and p0 != path and rx.match(sample):
                    raise plugins.PluginError(
                        f"route {m + ' ' + path!r} of {plugins._label(who)} is never reached: {m0 + ' ' + p0!r} of "
                        f"{plugins._label(who0)} answers it first",
                        "give the route a path no earlier route matches (a plug-in's own prefix, such as "
                        "/api/<plug-in>/…), docs/extending.md \"Plug-ins\"")
            seen.append((m, path, compile_path(path)[0], who))


for _t in tools():
    if _t.router is not None:
        from ..tools import owner as _tool_owner

        _include(_t.router, _tool_owner(_t.id), prefix="/api/sessions/{sid}", tags=[_t.id])

from ..tools.scopf import schema_router as _scopf_schema  # noqa: E402

app.include_router(_scopf_schema)

# Uploaded network models ("Open case…"; docs/import.md).
from .uploads import router as _uploads_router  # noqa: E402

app.include_router(_uploads_router)

# Runs: what agents and people ran (jobs, sweeps, tunes, snapshots), opened back into the studio (pages/runs.tsx).
from .runs import router as _runs_router  # noqa: E402

app.include_router(_runs_router)

# Time series: hourly runs are agent jobs, read back per hour by job id, and the inputs they can take
# (docs/timeseries.md); a plug-in's inputs provider adds its own routes (the archive's coverage and day-ahead run).
from ..tools.timeseries import global_router as _timeseries_router  # noqa: E402

app.include_router(_timeseries_router)

# The plug-ins' own routers (`Plugin.routers`: a plug-in's own pages and inputs); their startup hooks (`Plugin.startup`,
# e.g. warming a cache) run at the end.
from .. import plugins as _plugins  # noqa: E402

for _p, _routers in _plugins.contributions("routers"):
    for _r in _routers:
        _include(_r, _p.name)


# ---- WebSocket --------------------------------------------------------------------------------------
@app.websocket("/api/sessions/{sid}/ws")
async def ws(websocket: WebSocket, sid: str):
    """Server push (results, edits, progress) plus edits/solves sent as JSON messages:
    {"type": "edit", ...op} → {"type": "edited", ...}; {"type": "solve", "mode": "ac"} → {"type": "result", ...}.
    A frame that is not a JSON object, or names no known type, gets {"type": "error", ...} and the socket stays open.
    An unknown session is accepted, then closed with 4404 (the UI's "session lost"): a close before accept would
    reach the browser as a refused handshake, like the guard's refusal of a foreign Origin or Host."""
    import json

    try:
        s = store.get(sid)
    except KeyError:
        await websocket.accept()
        await websocket.close(code=4404)
        return
    await websocket.accept()
    q: asyncio.Queue = asyncio.Queue()
    s.subscribers.append(q)

    async def send(msg: dict) -> None:  # as the REST replies are written: NaN and ∞ as null, numpy as numbers
        await websocket.send_text(FastJSON(msg).body.decode())

    async def pump():
        while True:
            msg = await q.get()
            await send(msg)
            if msg.get("type") == "closed":  # the store closed the session: nothing more will come
                await websocket.close(code=4404)
                return

    task = asyncio.create_task(pump())
    try:
        while True:
            frame = await websocket.receive()
            if frame["type"] == "websocket.disconnect":
                raise WebSocketDisconnect(frame.get("code", 1000))
            store.touch(sid)  # a socket in use keeps its session from eviction, as any REST request naming it does
            try:
                try:
                    msg = json.loads(frame.get("text") or frame.get("bytes") or "")
                except ValueError:
                    msg = None
                if not isinstance(msg, dict):
                    raise ValueError('a frame is a JSON object with a "type": edit, solve or ping')
                kind = msg.pop("type", None)
                if kind == "edit":
                    e, out = await run_in_threadpool(_step, s, lambda: _apply(s, msg), None)
                    await send({"type": "edited", **out})
                    _edited(s, e.label)
                elif kind == "solve":
                    res = await run_in_threadpool(_result, s, msg.get("mode"))
                    await send({"type": "result", "result": res})
                elif kind == "ping":
                    await send({"type": "pong"})
                else:
                    raise ValueError(f"unknown frame type {kind!r}: use edit, solve or ping")
            except (ValueError, KeyError, IndexError, AgentError) as ex:
                await send({"type": "error", "message": _edit_error(ex).detail})
    except WebSocketDisconnect:
        pass
    finally:
        task.cancel()
        if q in s.subscribers:
            s.subscribers.remove(q)


# ---- basemap tiles (HTTP range requests over a local PMTiles archive) -------------------------------
_RANGE = re.compile(r"bytes=(\d*)-(\d*)")
_RANGE_CHUNK = 256 * 1024  # bytes read and sent at a time: a range is never held whole


def _range_chunks(path: Path, start: int, length: int):
    with open(path, "rb") as fh:
        fh.seek(start)
        while length > 0:
            data = fh.read(min(_RANGE_CHUNK, length))
            if not data:
                return
            length -= len(data)
            yield data


@app.get("/tiles/basemap.pmtiles")
@app.head("/tiles/basemap.pmtiles")
def basemap(request: Request):
    """The archive, or the byte range a PMTiles client asks for. The route is a GET any page may request (a cross-site
    `<video src>` asks for `bytes=0-`), so a range is streamed in chunks, never read into memory whole."""
    path = basemap_path()
    if path is None:
        raise HTTPException(404, "no basemap archive; run scripts/extract_basemap.sh")
    size = path.stat().st_size
    rng = request.headers.get("range")
    headers = {"Accept-Ranges": "bytes", "Cache-Control": "public, max-age=86400"}
    if not rng:
        return FileResponse(path, media_type="application/octet-stream", headers=headers)
    m = _RANGE.match(rng)
    if not m or not (m.group(1) or m.group(2)):
        return Response(status_code=416, headers={"Content-Range": f"bytes */{size}"})
    if m.group(1):
        start = int(m.group(1))
        end = int(m.group(2)) if m.group(2) else size - 1
    else:  # a suffix: the last N bytes
        start, end = max(0, size - int(m.group(2))), size - 1
    end = min(end, size - 1)
    if start > end:
        return Response(status_code=416, headers={"Content-Range": f"bytes */{size}"})
    length = end - start + 1
    headers.update({"Content-Range": f"bytes {start}-{end}/{size}", "Content-Length": str(length)})
    if request.method == "HEAD":
        return Response(status_code=206, media_type="application/octet-stream", headers=headers)
    return StreamingResponse(_range_chunks(path, start, length), status_code=206,
                             media_type="application/octet-stream", headers=headers)


# ---- built frontend (production mode; in dev, Vite serves it on :5180) ------------------------------
@app.get("/fonts/{stack}/{rng}.pbf")
def glyphs(stack: str, rng: str):
    """Map glyphs: the copied Latin ranges, and an empty PBF for any other range (MapLibre skips it)."""
    if not re.fullmatch(r"[\w-]+", stack) or not re.fullmatch(r"\d+-\d+", rng):
        raise HTTPException(404)
    for root in ([FRONTEND_DIST] if FRONTEND_DIST is not None else []) + [REPO / "frontend" / "public"]:
        f = root / "fonts" / stack / f"{rng}.pbf"
        if f.is_file():
            return FileResponse(f, media_type="application/x-protobuf")
    return Response(b"", media_type="application/x-protobuf")


class Frontend:
    """The built frontend's files at `/`, except an `/api/...` request no route took: it gets the API's own JSON error,
    404, or 405 when the path is a route of other methods, as it does with no frontend built. The mount matches every
    path and method, so the static files would answer it with a plain-text 404 or 405."""

    def __init__(self, directory):
        self.files = StaticFiles(directory=directory, html=True)

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if path == "/api" or path.startswith("/api/"):
            from starlette.routing import Match, Mount

            allow = {m for r in scope["app"].router.routes if not isinstance(r, Mount)
                     if r.matches(scope)[0] == Match.PARTIAL for m in (getattr(r, "methods", None) or ())}
            if allow:
                raise HTTPException(405, headers={"Allow": ", ".join(sorted(allow))})
            raise HTTPException(404)
        await self.files(scope, receive, send)


def mount_frontend(target: FastAPI, directory) -> None:
    target.mount("/", Frontend(directory), name="frontend")


_plugins.validate()  # cases, inputs and session kinds: a second owner stops the start
_check_routes()  # every route is declared by now
for _p, _start in _plugins.hooks("startup"):
    _start()

if FRONTEND_DIST is not None and FRONTEND_DIST.is_dir():  # config.ui_dist: the checkout's build or chatlmp-ui's
    mount_frontend(app, FRONTEND_DIST)

__all__ = ["app", "StreamingResponse"]
