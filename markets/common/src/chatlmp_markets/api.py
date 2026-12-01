"""The Markets view's one route (`Plugin.routers`): `POST /api/markets/op/<name>` runs a `markets.*`
op with the JSON body as its inputs and answers with the op's own result document, the same one the CLI prints and
the MCP tool returns. So the view, agents and people read one surface, and a refusal reaches the view with its reason
and fix.

- Only `markets.*` ops are served here; any other name is a 404.
- A refusal or bad input answers with `{"error": {code, message, fix}}`. An expected refusal (`EXPECTED`: the market lacks
  that data, or has no such day) is a 200, because a browser logs every 4xx as a console error and the view shows these on
  ordinary days. `view_status` is that rule, for any route that serves the view. Anything else keeps its status (400 bad
  input, 403 refused, 500 internal; `STATUS` maps them), as does an op name this route does not serve (404).
- `markets.backcast` is a job on the CLI and MCP; here it runs inline, and the view asks it with `stored: true` (score
  the stored rows, re-clear nothing), so a page load never starts a re-clear.
- It is a POST, so the core's API guard checks its Origin like any state change (docs/security.md): a web page in
  the user's browser cannot read market data from it.
"""
from __future__ import annotations

from fastapi import APIRouter, Body
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

PREFIX = "markets."
STATUS = {"usage": 400, "invalid_input": 400, "not_found": 404, "unavailable": 409, "refused": 403, "pending": 202,
          "cancelled": 409, "solve_failed": 422, "internal": 500}

EXPECTED = frozenset({"not_found", "unavailable"})

router = APIRouter(tags=["markets"])


def view_status(code: str) -> int:
    """The HTTP status of a refusal with this error code on a route the browser calls. The body still says what it is."""
    return 200 if code in EXPECTED else STATUS.get(code, 500)


def run(name: str, inputs: dict | None) -> tuple[int, dict]:
    """(HTTP status, document) for one op call."""
    from chatlmp.agent.errors import AgentError, from_exception
    from chatlmp.agent.ops import registry, run_op

    from .commands.common import plain

    op_name = name if name.startswith(PREFIX) else PREFIX + name
    if op_name not in registry():
        err = AgentError("not_found", f"no markets op {name!r}",
                         f"one of {', '.join(sorted(n for n in registry() if n.startswith(PREFIX)))}")
        return 404, err.payload(op_name)
    if inputs is not None and not isinstance(inputs, dict):
        return 400, AgentError("invalid_input", "the body is a JSON object of the op's inputs").payload(op_name)
    try:
        return 200, plain(run_op(op_name, inputs or {}))
    except Exception as e:  # noqa: BLE001 - every failure answers as the agent contract's error document
        err = from_exception(e)
        return view_status(err.code), err.payload(op_name)


@router.post("/api/markets/op/{name}")
async def op(name: str, inputs: dict | None = Body(default=None)):
    status, doc = await run_in_threadpool(run, name, inputs)
    return JSONResponse(doc, status_code=status)
