"""The route the Markets view reads SPP's own ops through (`Plugin.routers`): `POST /api/spp/op/<name>` runs a `spp.*` op
with the JSON body as its inputs and answers with the op's own document, the same one the CLI prints. The generic route
(`chatlmp_markets.api`) serves only `markets.*`, so a market's own ops need one of their own.

Only `spp.*` ops are served; any other name is a 404. A refusal answers with `{"error": {code, message, fix}}`, and an
expected one (no such data on disk, no such day) is a 200 by `chatlmp_markets.api.view_status`: a browser logs every 4xx as
a console error, and the view shows these on ordinary days. Any other refusal keeps the status that says what kind. It is a
POST, so the core's API guard checks its Origin like any state change.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

PREFIX = "spp."

router = APIRouter(tags=["spp"])


def run(name: str, inputs: Any) -> tuple[int, dict]:
    """(HTTP status, document) for one op call."""
    from chatlmp.agent.errors import AgentError, from_exception
    from chatlmp.agent.ops import registry, run_op
    from chatlmp_markets.api import view_status
    from chatlmp_markets.commands.common import plain

    op_name = name if name.startswith(PREFIX) else PREFIX + name
    if op_name not in registry():
        err = AgentError("not_found", f"no spp op {name!r}",
                         f"one of {', '.join(sorted(n for n in registry() if n.startswith(PREFIX)))}")
        return 404, err.payload(op_name)
    if inputs is not None and not isinstance(inputs, dict):
        return 400, AgentError("invalid_input", "the body is a JSON object of the op's inputs").payload(op_name)
    try:
        return 200, plain(run_op(op_name, inputs or {}))
    except Exception as e:  # noqa: BLE001 - every failure answers as the agent contract's error document
        err = from_exception(e)
        return view_status(err.code), err.payload(op_name)


@router.post("/api/spp/op/{name}")
async def op(name: str, inputs: Any = Body(default=None)):
    status, doc = await run_in_threadpool(run, name, inputs)
    return JSONResponse(doc, status_code=status)
