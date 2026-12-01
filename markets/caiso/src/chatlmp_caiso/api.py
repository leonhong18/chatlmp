"""The route the CAISO sections of the Markets view read (`Plugin.routers`): `POST /api/caiso/op/<name>` runs a
`caiso.*` op with the JSON body as its inputs and answers with the op's own result document, the same one the CLI prints
and the MCP tool returns, refusals included. Markets' route (`chatlmp_markets/api.py`) serves only `markets.*`.

An expected refusal (no data for that day, no such area) answers 200 with the error document, because a browser logs every
4xx as a console error and the view shows these on ordinary days: `chatlmp_markets.api.view_status` is that rule, the
same on both routes. Only `caiso.*` ops are served here; any other name is a 404. It is a POST, so the core's API guard checks its Origin
like any state change (docs/security.md): a web page in the user's browser cannot read market data from it."""
from __future__ import annotations

from fastapi import APIRouter, Body
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from chatlmp_markets.api import view_status

PREFIX = "caiso."

router = APIRouter(tags=["caiso"])


def run(name: str, inputs: dict | None) -> tuple[int, dict]:
    """(HTTP status, document) for one op call."""
    from chatlmp.agent.errors import AgentError, from_exception
    from chatlmp.agent.ops import registry, run_op

    from chatlmp_markets.commands.common import plain

    op_name = name if name.startswith(PREFIX) else PREFIX + name
    if op_name not in registry():
        err = AgentError("not_found", f"no caiso op {name!r}",
                         f"one of {', '.join(sorted(n for n in registry() if n.startswith(PREFIX)))}")
        return 404, err.payload(op_name)
    if inputs is not None and not isinstance(inputs, dict):
        return 400, AgentError("invalid_input", "the body is a JSON object of the op's inputs").payload(op_name)
    try:
        return 200, plain(run_op(op_name, inputs or {}))
    except Exception as e:  # noqa: BLE001 - every failure answers as the agent contract's error document
        err = from_exception(e)
        return view_status(err.code), err.payload(op_name)


@router.post("/api/caiso/op/{name}")
async def op(name: str, inputs: dict | None = Body(default=None)):
    status, doc = await run_in_threadpool(run, name, inputs)
    return JSONResponse(doc, status_code=status)
