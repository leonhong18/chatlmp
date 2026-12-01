"""Analysis tools as plug-ins. See docs/extending.md.

A tool is a `Tool` with an id, a title, a keyboard key for the UI rail, and a FastAPI router whose
paths sit under /api/sessions/{sid}/. Register it with `register()` (a plug-in lists its tools as `Plugin.tools`:
plugins.py; two owners of one id or key are refused); the app mounts every registered
router at startup and lists the tools at GET /api/tools so the frontend can show them. The frontend
half of a tool lives in frontend/src/tools/<id>.ts and registers itself the same way.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from fastapi import APIRouter

from .. import plugins


@dataclass
class Tool:
    id: str
    title: str
    key: str
    description: str
    router: APIRouter | None = None
    order: int = 100
    endpoints: list[str] = field(default_factory=list)

    def view(self) -> dict:
        return {"id": self.id, "title": self.title, "key": self.key, "description": self.description,
                "order": self.order, "endpoints": self.endpoints}


_TOOLS: dict[str, Tool] = {}
_IDS = plugins.Claims("tool")
_KEYS = plugins.Claims("tool key")


def register(tool: Tool) -> Tool:
    who = plugins.owner(plugins.caller())
    _IDS.claim(tool.id, who)
    _KEYS.claim(tool.key, who)
    if tool.router is not None and not tool.endpoints:
        tool.endpoints = sorted({r.path for r in tool.router.routes})
    _TOOLS[tool.id] = tool
    return tool


def owner(tool_id: str) -> str:
    """The plug-in that registered a tool (`plugins.CORE` for the core's)."""
    return _IDS.owner(tool_id)


def _apply(plugin, items) -> None:
    for t in items:
        register(t)


_plug = plugins.Once("tools", _apply)


def tools() -> list[Tool]:
    _plug()
    return sorted(_TOOLS.values(), key=lambda t: t.order)


from . import builtin, timeseries  # noqa: E402,F401  (the core's tools; plug-ins' on the first `tools()`)
