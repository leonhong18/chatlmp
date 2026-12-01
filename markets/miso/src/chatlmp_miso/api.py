"""The route behind MISO's panel sections (`Plugin.routers`): `POST /api/miso/op/<name>` runs a `miso.*` op with the JSON
body as its inputs and answers with its result document, the one the CLI prints, cut to the call's `limit`.

- Only `miso.*` ops that write nothing are served here; any other name (and `miso.import`, which files the
  person's own files, a CLI and MCP command only) is a 404. Each runs inline (never a job), for a one-day window from
  the panels. A refusal answers `{"error": {code, message, fix}}`. Its status is `chatlmp_markets.api.view_status`: an
  expected refusal (no file for that day, no such day) is a 200, so an ordinary day logs no browser console error, and
  anything else keeps a status that says what kind.
- It is a POST, so the core's API guard checks its Origin like any state change (docs/security.md in the core).
"""
from __future__ import annotations

from chatlmp_markets.api import view_status
from fastapi import APIRouter, Body
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

PREFIX = "miso."

router = APIRouter(tags=["miso"])


def run(name: str, inputs: dict | None) -> tuple[int, dict]:
    """(HTTP status, document) for one op call."""
    from chatlmp.agent.errors import AgentError, from_exception
    from chatlmp.agent.ops import get, registry, run_op, validate
    from chatlmp_markets.commands.common import plain

    op_name = name if name.startswith(PREFIX) else PREFIX + name
    ops = registry()
    if op_name not in ops or getattr(ops[op_name], "side_effects", False):
        known = ", ".join(sorted(n for n, o in ops.items() if n.startswith(PREFIX)
                                 and not getattr(o, "side_effects", False)))
        return 404, AgentError("not_found", f"no miso op {name!r}", f"one of {known}").payload(op_name)
    if inputs is not None and not isinstance(inputs, dict):
        return 400, AgentError("invalid_input", "the body is a JSON object of the op's inputs").payload(op_name)
    try:
        out = run_op(op_name, inputs or {})
        op = get(op_name)
        if op.reshow is not None and "error" not in out:
            out = op.reshow(out, validate(op, inputs or {}), None)
        return 200, plain(out)
    except Exception as e:  # noqa: BLE001 - every failure answers as the agent contract's error document
        err = from_exception(e)
        return view_status(err.code), err.payload(op_name)


@router.post("/api/miso/op/{name}")
async def op(name: str, inputs: dict | None = Body(default=None)):
    status, doc = await run_in_threadpool(run, name, inputs)
    return JSONResponse(doc, status_code=status)
