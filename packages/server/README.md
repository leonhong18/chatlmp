# chatlmp-server

Chat LMP's server: the FastAPI application the UI talks to. It keeps the open sessions (editable working copies of a
case, the 12 most recently used), answers the REST and WebSocket API, mounts the analysis tools' routes, takes model
uploads, lists the agent layer's runs, serves the basemap tiles and, when a built UI is found, serves it at `/`. It
sits third in the component order solver ← agent layer ← server ← UI: it depends on the agent layer
(`chatlmp-agent`) and the solver (`chatlmp-solver`), and nothing imports it; the UI talks to it over HTTP. Its import
names are `chatlmp.api` (the app, the session store, the guard, uploads, runs) and `chatlmp.tools` (the tool
registry and the built-in tools).

## Install

Until the distributions are on PyPI, name the components below it in the same command:

```
uv pip install --no-sources packages/solver packages/agent packages/server
```

Without a UI it is the API alone, for agents and scripts. To serve the UI too, build the bundle first
([frontend/README.md](../../frontend/README.md)), then install the `ui` extra with the UI's folder beside it:

```
uv pip install --no-sources packages/solver packages/agent 'packages/server[ui]' ./frontend
```

Once published, that is `chatlmp-server[ui]`, or `chatlmp[ui]` for the full product. Inside the repository's workspace,
`uv sync` installs every component editable, and the server serves a checkout's `frontend/dist` directly. The full
product is the root distribution: `uv tool install --from <checkout> chatlmp`.

## Run it

```
uvicorn chatlmp.api.app:app --host 127.0.0.1 --port 8770
```

Bind it to `127.0.0.1` only: the API has no logins and trusts whoever reaches it
([docs/security.md](../../docs/security.md)). It reads cases from `$CHATLMP_DATA` through the solver (the public
sample cases come from `scripts/fetch_cases.py`: [docs/data.md](../../docs/data.md)). At start-up it warms the
default case and the worker pool; `CHATLMP_PRELOAD=0` skips that. `CHATLMP_UI_DIST` points it at a built UI
anywhere on disk. In a checkout, `scripts/dev` starts it on port 8770 with the UI's development server beside it.

From another shell:

```
curl http://127.0.0.1:8770/api/health                     # {"ok": true, "basemap": false}
curl -X POST http://127.0.0.1:8770/api/sessions \
  -H 'content-type: application/json' -d '{"case": "ieee118", "mode": "dc"}'
```

The second opens a session on IEEE 118 (its id is the reply's `network.session`);
`POST /api/sessions/<id>/solve` with `{"mode": "ac"}` solves it. `CHATLMP_API_DOCS=1` adds FastAPI's explorer
pages at `/docs` and `/redoc` (they load scripts from a CDN); the schema is always at `/openapi.json`.

## Tests

```
uv run pytest tests --component server   # in the workspace
pytest tests                             # in an environment holding the solver, the agent layer and the server
```

The test-only dependencies are the `dev` dependency group: pytest and httpx (FastAPI's `TestClient`). The tests call
the app in-process with `TestClient(app, base_url="http://127.0.0.1")`: the client's default host, `testserver`, is
not loopback, so the guard refuses it.

## Public interface

- **The HTTP and WebSocket API**: [docs/api.md](../../docs/api.md) explains it by area, and the generated
  [HTTP reference](../../docs/reference/http.md) and [openapi.json](../../docs/reference/openapi.json) list every
  endpoint, parameter and schema. Arrays are columnar, aligned with the network payload's index order.
- **The guard** (`chatlmp.api.guard`): every request and WebSocket handshake must name a loopback host; a
  state-changing request and every WebSocket must come from the app's own UI or API origin. Requests with neither
  `Origin` nor `Sec-Fetch-Site` (curl, scripts, the CLI) pass. `CHATLMP_ALLOWED_ORIGINS` (comma-separated) adds
  origins, for a UI served under another host name ([docs/security.md](../../docs/security.md#what-the-api-checks)).
- **`chatlmp.api.app:app`**: the ASGI application.
- **`chatlmp.tools`**: `Tool` and `register`, a tool with a FastAPI router under `/api/sessions/{sid}/`, listed at
  `GET /api/tools`. A tool's routes take their session from `chatlmp.api.deps.get_session` and may answer with
  `chatlmp.api.serialize.FastJSON` ([docs/extending.md "Add a tool"](../../docs/extending.md#add-a-tool)).

A plug-in (entry-point group `chatlmp.plugins`; `CHATLMP_PLUGINS=` loads none) adds tools (`Plugin.tools`), routers
with absolute paths and a start-up function (`Plugin.routers`, `Plugin.startup`), and the GET paths that start work,
which the guard then checks like a state change (`Plugin.guarded_gets`). Two owners of one tool id, key or route stop
the start, naming both ([docs/extending.md "Plug-ins"](../../docs/extending.md#plug-ins)).

## See also

The repository's [README](../../README.md), and [docs/architecture.md "Components"](../../docs/architecture.md#components)
for how the components fit together. The component below is the [agent layer](../agent/README.md); the
[UI](../../frontend/README.md) is the client.
