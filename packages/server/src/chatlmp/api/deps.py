"""Shared API state: the session store and the WebSocket broadcaster."""
from __future__ import annotations

import asyncio

from fastapi import HTTPException

from ..session import Session, SessionStore

store = SessionStore()
_loop: asyncio.AbstractEventLoop | None = None
MARKET_REFUSAL = ("this is a market case, in PTDF form with no network model, so this tool does not run on it; "
                  "open a grid case (texas2k, ieee118, an upload)")


def set_loop(loop: asyncio.AbstractEventLoop) -> None:
    global _loop
    _loop = loop


def get_session(sid: str) -> Session:
    try:
        return store.get(sid)
    except KeyError:
        raise HTTPException(404, f"no session {sid!r}; create one with POST /api/sessions") from None


def get_grid_session(sid: str) -> Session:
    """`get_session` for the tools that need a network (outages, N-1, OPF, SCOPF): 400 on a market case."""
    s = get_session(sid)
    if s.market is not None:
        raise HTTPException(400, MARKET_REFUSAL)
    return s


def broadcast(session: Session, message: dict) -> None:
    """Push a message to every WebSocket subscribed to the session (safe from worker threads)."""
    if _loop is None:
        return
    for q in list(session.subscribers):
        _loop.call_soon_threadsafe(q.put_nowait, message)


# a session the store closes (evicted, or its upload deleted or re-imported) tells its sockets, which then close
store.on_close = lambda s: broadcast(s, {"type": "closed", "session": s.id})
