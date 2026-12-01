# Security model

*Part of the [Chat LMP documentation](index.md).*

Chat LMP is a local, single-user tool. The API has no accounts or logins, and it trusts whoever can reach it, so
it is built to be reached only from the machine it runs on.

## Local only

- `scripts/dev` binds the API to `127.0.0.1:8770` and the UI to `127.0.0.1:5180`. Nothing listens on another
  interface, and the API, the UI, the CLI and the MCP server make no requests beyond `127.0.0.1`, except the one CLI
  command below that downloads. PyPSA's own release check, which reading a network file would otherwise run (a
  request to api.github.com), is turned off where PyPSA is imported. What does reach the internet says so and runs
  only when you start it: `chatlmp cases fetch`, which downloads the public test cases (Texas2k from Google Drive,
  IEEE 118 and 300 from MATPOWER's GitHub repository; the MCP server does not offer it), the data scripts
  (`scripts/fetch_cases.py`, which `scripts/dev` runs when the test cases are missing and says so,
  `scripts/fetch_test_models.py`, `scripts/extract_basemap.sh`) and any fetcher a plug-in adds, which its own docs
  describe.
- FastAPI's API explorer pages (`/docs`, `/redoc`) are off unless `CHATLMP_API_DOCS=1`: they load Swagger UI and
  ReDoc from cdn.jsdelivr.net, and those scripts run on the API's own origin, where the checks below cannot tell
  them from the UI. The schema they show is always at `/openapi.json` and in
  [reference/openapi.json](reference/openapi.json).
- Do not bind it to `0.0.0.0` or put it on a shared host. Anyone who reaches the port can open, edit and delete your
  cases and uploads. There is no hosted mode.
- The CLI and the MCP server ([agents.md](agents.md)) solve in-process. Three commands reach the running API over
  HTTP, all on this machine: `snapshot pull` reads a UI session and saves it as a snapshot (the only one that changes
  anything, and it refuses any address that is not `127.0.0.1` or `localhost`), and `doctor` and `ui` only check that
  the UI and the API answer.

## What the API checks

Binding to `127.0.0.1` keeps other machines out, but not the web pages you open in your own browser. Such a page can
send requests to `127.0.0.1`, open a WebSocket to it (browsers apply no same-origin rule to WebSockets), and after
DNS rebinding it can reach the API under its own host name. One middleware (`packages/server/src/chatlmp/api/guard.py`) refuses
all three before any handler runs:

| Check | Applies to | Passes | Refused with |
|---|---|---|---|
| `Host` | every request and WebSocket handshake | `127.0.0.1`, `localhost` or `[::1]` (any port), or the host of an allowed extra origin | 400 |
| `Origin` | every request except `GET`, `HEAD` and `OPTIONS`; the GETs that start work (below); every WebSocket handshake | `http://127.0.0.1` or `http://localhost` at the UI or API port (`CHATLMP_UI_PORT`, `CHATLMP_API_PORT`); the request's own host and port (the built UI served by the API on any port); an allowed extra origin | 403 (a WebSocket is closed before it opens) |
| `Sec-Fetch-Site`, when there is no `Origin` | the same | `same-origin` or `none` | 403 |

A request with neither `Origin` nor `Sec-Fetch-Site` passes: that is curl, a script or the CLI, which the bind
already confines to this machine. Browsers always send one of the two on these requests. `Origin: null` (a sandboxed
frame or a `file://` page) is refused, and so is a request with two `Host` or two `Origin` headers (400).

Reads (`GET`) stay open to any origin, because a page on another origin cannot read the answer: neither the API nor
the development server sends CORS headers. No GET changes anything except the few that start work, which are therefore
checked like a state change (`working_gets()` in `guard.py`). The core has none; a plug-in declares its own as
`Plugin.guarded_gets` ([extending.md](extending.md) "Plug-ins"), such as a GET that starts a long build on first use.
A rebound page, which could read the answers, fails the `Host` check.

One more safeguard backs the middleware: **session ids are random** (`s-` and 22 URL-safe characters, 128 bits), so a
page cannot guess the id of the session open in your UI.

## Serving the UI elsewhere

The UI works through Vite's proxy (`frontend/vite.config.ts`), which keeps the browser's `Host` and `Origin`, so the
API sees `127.0.0.1:5180` for both, and a UI on any other loopback port passes the same way. A proxy that rewrites
`Host` to the API's address passes too when the UI's port is `CHATLMP_UI_PORT` in the API's environment. The
development server sends no CORS headers (`cors: false`), so a page on another local port cannot read the API through
it either.

If you serve it under another host name (a reverse proxy, a name in `/etc/hosts`), list its origin, with scheme and
port, in `CHATLMP_ALLOWED_ORIGINS` when you start the API. Several are comma-separated, and each one's host is also
allowed as a `Host`:

```
CHATLMP_ALLOWED_ORIGINS="http://studio.local:8080" scripts/dev
```

Every origin you list can drive the API, so list only pages you control. A refused request's `detail` says which
header failed and names this setting.

## Not covered

- **Other processes on this machine.** The API trusts whoever reaches it; any program you run can drive it, as it can
  read your files.
- **Browser extensions** with access to `127.0.0.1` pages act as the UI does.
- **Framing.** The UI (and `/docs`, when turned on) sends no `X-Frame-Options` or `frame-ancestors`, so a page could
  frame them and lure clicks onto an overlay (clickjacking). It needs your clicks; Chrome's local-network-access prompt blocks the frame,
  Safari and Firefox do not.
- **A shared or hosted deployment.** There are no accounts; see "Local only" above.
- **`python -m` inside a folder of files you did not write.** `python -m` puts the working directory first on the
  import path, so a planted `yaml.py` there runs when a `python -m chatlmp.…` command imports it. The `chatlmp`
  console script does not do that; for a module command (the lab, the OSM region builder) add `-P`
  (`uv run python -P -m chatlmp.osm_region …`) or run it from the checkout. The processes Chat LMP starts itself
  (detached job runners, the lab's engine bench) start with `-P`.

## Tests

`tests/test_api_guard.py` sends a foreign `Origin`, `Origin: null`, another local port, `Sec-Fetch-Site: cross-site`
and a foreign `Host` to every route in the OpenAPI schema (and the working GETs) and to the WebSocket, refuses
repeated `Host` and `Origin` headers, and checks that the UI's own headers, a client with no browser headers, and an
extra origin from the environment still pass. Tests reach the app as
`TestClient(app, base_url="http://127.0.0.1")`: TestClient's default host, `testserver`, is refused like any other.
