"""`POST /api/ieso/op/<name>`: the `ieso.*` ops for the Markets view's IESO sections, the same result document the CLI
prints and the MCP tool returns. The shared route (`chatlmp_markets.api`) serves only `markets.*`. A POST, so the core's
API guard checks its Origin like any state change (docs/security.md in the core). A refusal the view expects on ordinary
days (no file for that day) answers 200 with the error document, by the shared rule `view_status`, so it never reaches
the browser console."""
from __future__ import annotations

from fastapi import APIRouter, Body
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

PREFIX = "ieso."

router = APIRouter(tags=["ieso"])


def run(name: str, inputs: dict | None) -> tuple[int, dict]:
    """(HTTP status, document) for one op call."""
    from chatlmp.agent.errors import AgentError, from_exception
    from chatlmp.agent.ops import registry, run_op
    from chatlmp_markets.api import view_status
    from chatlmp_markets.commands.common import plain

    op_name = name if name.startswith(PREFIX) else PREFIX + name
    if op_name not in registry():
        return 404, AgentError("not_found", f"no ieso op {name!r}",
                               f"one of {', '.join(sorted(n for n in registry() if n.startswith(PREFIX)))}").payload(op_name)
    if inputs is not None and not isinstance(inputs, dict):
        return 400, AgentError("invalid_input", "the body is a JSON object of the op's inputs").payload(op_name)
    try:
        return 200, plain(run_op(op_name, inputs or {}))
    except Exception as e:  # noqa: BLE001 - every failure answers as the agent contract's error document
        err = from_exception(e)
        return view_status(err.code), err.payload(op_name)


@router.post("/api/ieso/op/{name}")
async def op(name: str, inputs: dict | None = Body(default=None)):
    status, doc = await run_in_threadpool(run, name, inputs)
    return JSONResponse(doc, status_code=status)
