"""The local API's guard against web pages in the user's own browser (docs/security.md).

The API listens on 127.0.0.1 and has no logins, so the threat is a page the user visits: it can send requests to
127.0.0.1, open WebSockets to it (browsers apply no same-origin rule to them) and, after DNS rebinding, reach the API
under its own host name. One ASGI middleware refuses both:

- **Host.** Every request and WebSocket handshake must name a loopback host (`127.0.0.1`, `localhost`, `::1`) or the
  host of an extra allowed origin. A rebound page's requests carry its own host name and are refused (400).
- **Origin.** A state-changing request (any method but GET, HEAD and OPTIONS, plus the GETs in `working_gets()`, which
  start work) and every WebSocket handshake must come
  from the app's own UI or API: an `Origin` of `http://127.0.0.1` or `http://localhost` at the configured UI or API
  port, the request's own host, or an extra allowed origin. Without an `Origin`, a `Sec-Fetch-Site` other than
  `same-origin` or `none` is refused. Requests with neither header (the CLI, the MCP server, curl, scripts) pass:
  browsers always send one of them on these requests.
- **One of each.** A request with two `Host` or two `Origin` headers is refused (400): no browser sends one, and the
  guard must not read a different value than the app does.

`CHATLMP_ALLOWED_ORIGINS` (comma-separated, e.g. `http://studio.lan:8080`) allows more origins and their hosts,
for someone who serves the UI elsewhere.
"""
from __future__ import annotations

import json
import os
from functools import lru_cache
from urllib.parse import urlsplit

from starlette.types import ASGIApp, Receive, Scope, Send

from .. import config  # noqa: F401  (first: it adopts the settings' earlier names, legacy.py)

LOOPBACK = ("127.0.0.1", "localhost", "::1")
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
# GETs that start work, checked like a state change: a page can trigger one without reading the answer. The core has
# none; plug-ins declare theirs (`Plugin.guarded_gets`: say, a report that computes and stores its answer on first
# use after new data).
CORE_WORKING_GETS: frozenset[str] = frozenset()
_WORKING: frozenset[str] | None = None


def working_gets() -> frozenset[str]:
    """The GETs checked like a state change: the core's and every plug-in's (read once per process)."""
    global _WORKING
    if _WORKING is None:
        from .. import plugins

        _WORKING = CORE_WORKING_GETS.union(*(frozenset(paths) for _, paths in plugins.contributions("guarded_gets")))
    return _WORKING


def __getattr__(name: str):
    if name == "WORKING_GETS":
        return working_gets()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
ENV = "CHATLMP_ALLOWED_ORIGINS"
_HINT = f"the API answers only its own UI on this machine; to allow another origin set {ENV} (docs/security.md)"


def _origin(url: str) -> tuple[str, str, int] | None:
    """(scheme, host, port) of an origin such as `http://127.0.0.1:5180`; None when it is not one."""
    try:
        u = urlsplit(url.strip())
        port = u.port
    except ValueError:
        return None
    if u.scheme not in ("http", "https") or not u.hostname or u.username or u.password:
        return None
    return u.scheme, u.hostname.lower(), port or (443 if u.scheme == "https" else 80)


def _host(header: str) -> tuple[str, int | None] | None:
    """(host, port) of a Host header (`127.0.0.1:8770`, `[::1]:8770`, `localhost`)."""
    try:
        u = urlsplit(f"//{header.strip()}")
        return (u.hostname.lower(), u.port) if u.hostname else None
    except ValueError:
        return None


@lru_cache(maxsize=8)
def _policy(api_port: str, ui_port: str, extra: str) -> tuple[frozenset, frozenset]:
    """(allowed origins, allowed hosts) for these settings."""
    origins = {("http", h, int(p)) for h in LOOPBACK for p in (api_port, ui_port) if p.isdigit()}
    hosts = set(LOOPBACK)
    for item in extra.split(","):
        o = _origin(item) if item.strip() else None
        if o is not None:
            origins.add(o)
            hosts.add(o[1])
    return frozenset(origins), frozenset(hosts)


def policy() -> tuple[frozenset, frozenset]:
    """The allowed origins and hosts, read from the environment on each call (cached per setting)."""
    return _policy(os.environ.get("CHATLMP_API_PORT", "8770"), os.environ.get("CHATLMP_UI_PORT", "5180"),
                   os.environ.get(ENV, ""))


def check(scope: Scope) -> tuple[int, str] | None:
    """Why this request is refused, as (HTTP status, message), or None when it may pass."""
    headers: dict[str, str] = {}
    for k, v in scope.get("headers") or ():
        name = k.decode("latin-1").lower()
        if name in headers and name in ("host", "origin"):
            return 400, f"a request with two {name.title()} headers is not allowed: {_HINT}"
        headers[name] = v.decode("latin-1")
    origins, hosts = policy()
    host = _host(headers.get("host", ""))
    if host is None or host[0] not in hosts:
        return 400, f"host {headers.get('host', '')!r} is not allowed: {_HINT}"
    if scope["type"] == "http" and scope.get("method", "GET") in SAFE_METHODS and scope.get("path") not in working_gets():
        return None
    if "origin" in headers:
        o = _origin(headers["origin"])  # "null" (a sandboxed frame, a file:// page) is no origin
        own = o is not None and o[0] == scope.get("scheme", "http").replace("ws", "http") and (o[1], o[2]) == (
            host[0], host[1] or (443 if o[0] == "https" else 80))
        if o is None or not (own or o in origins):
            return 403, f"origin {headers['origin']!r} is not allowed: {_HINT}"
        return None
    site = headers.get("sec-fetch-site")
    if site is not None and site not in ("same-origin", "none"):
        return 403, f"a {site} request is not allowed: {_HINT}"
    return None


class LocalOnly:
    """ASGI middleware: refuses a foreign Host on every request, and a foreign Origin on state-changing requests and
    WebSocket handshakes (the module docstring says exactly what passes)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        refused = check(scope) if scope["type"] in ("http", "websocket") else None
        if refused is None:
            await self.app(scope, receive, send)
            return
        status, message = refused
        if scope["type"] == "websocket":
            # closing before accept: the server answers the handshake with 403
            await send({"type": "websocket.close", "code": 1008,
                        "reason": "host not allowed" if status == 400 else "origin not allowed"})
            return
        body = json.dumps({"detail": message}).encode()
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})
