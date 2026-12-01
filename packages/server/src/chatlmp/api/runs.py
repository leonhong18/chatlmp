"""The Runs page's API: what agents and people ran (jobs, sweeps, tunes, snapshots), one run's detail, and opening a
run's network in the studio. It reads the same index as `chatlmp runs …` (`agent/runs.py`); nothing here solves.

    GET  /api/runs?kind=&state=&case=&limit=   the index, newest first (kind and state take comma lists)
    GET  /api/runs/{id}?limit=                  one run: inputs, reproduce command, provenance, kind-specific detail
    POST /api/runs/{id}/open  {"scenario": n}   store its network as a snapshot; the UI opens /?snapshot=<id>
    GET  /api/agent                             how to drive this install from an agent (CLI, MCP connect line)
"""
from __future__ import annotations

import shlex

from fastapi import APIRouter, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel

from .. import brand
from ..agent import runs as R
from ..agent.errors import AgentError

router = APIRouter(tags=["runs"])

_STATUS = {"not_found": 404, "unavailable": 409, "pending": 409, "invalid_input": 400, "usage": 400, "refused": 403}


def _http(e: AgentError) -> HTTPException:
    return HTTPException(_STATUS.get(e.code, 500), f"{e.message} ({e.fix})" if e.fix else e.message)


@router.get("/api/runs")
async def list_runs(kind: str | None = None, state: str | None = None, case: str | None = None, limit: int = 200):
    try:
        return await run_in_threadpool(R.list_runs, kind, state, case, max(1, min(limit, 5000)))
    except AgentError as e:
        raise _http(e) from None


@router.get("/api/runs/{run_id}")
async def show_run(run_id: str, limit: int = 20):
    try:
        return await run_in_threadpool(R.show_run, run_id, max(1, min(limit, 1000)))
    except AgentError as e:
        raise _http(e) from None


class OpenReq(BaseModel):
    scenario: int | None = None


@router.post("/api/runs/{run_id}/open")
async def open_run(run_id: str, req: OpenReq | None = None):
    try:
        return await run_in_threadpool(R.open_run, run_id, req.scenario if req else None)
    except AgentError as e:
        raise _http(e) from None


@router.get("/api/agent")
def agent_info():
    """The welcome view's Agents card and the palette: the CLI, the MCP server and the line that connects Claude Code,
    and where this server keeps its data, its agents' runs and each plug-in's own stores (the e2e smoke drives the CLI
    against the same, and refuses servers that keep any of them in shared data: tests/e2e/sandbox.py)."""
    from .. import plugins
    from ..agent.commands.discovery import launch

    stores = plugins.stores()
    run = launch()  # this checkout through uv, or the installed command: the same line `guide` and `doctor` give
    return {"name": brand.DISPLAY_NAME, "command": brand.COMMAND, "mcp_server": brand.MCP_SERVER,
            "cli": shlex.join(run), "mcp_add": f"claude mcp add {brand.MCP_SERVER} -- {shlex.join([*run, 'mcp'])}",
            "mcp_json": {"mcpServers": {brand.MCP_SERVER: {"command": run[0], "args": [*run[1:], "mcp"]}}},
            "start": f"{brand.COMMAND} commands", "examples": R.EXAMPLES, "docs": "docs/agents.md",
            # where it keeps state: the data, the agents' runs and each plug-in's stores (`Plugin.agent_info`), named
            # in `stores`; `sandbox` is how an e2e sandbox lays them out
            **stores, "stores": list(stores), "sandbox": plugins.layout()}
