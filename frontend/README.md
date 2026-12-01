# chatlmp-ui

Chat LMP's browser UI: a TypeScript app (Vite, Preact, MapLibre) that draws the open case on a geographic one-line
and hosts the views and tools (solve, outages, edits, transfer, hosting, contingencies, OPF, time series, runs). It is
the top of the component order solver ← agent layer ← server ← UI, and imports none of them: it talks to the server
(`chatlmp-server`) over HTTP and WebSocket. As a distribution, `chatlmp-ui` carries the built bundle as package data;
its one import name, `chatlmp_ui`, holds `DIST`, the path of that bundle. Nothing imports it: the server finds the
bundle by path.

## Build and install

The source is TypeScript and builds with Node (developed on Node 22):

```
npm --prefix frontend ci
CHATLMP_UI_EXT= npm --prefix frontend run build    # the core alone: typecheck, then the bundle in frontend/dist/
uv build --package chatlmp-ui                       # the wheel, with frontend/dist/ as chatlmp_ui/dist
```

`CHATLMP_UI_EXT` is read at build time: empty, the bundle is the core alone; a list of directories (`:`-separated,
`;` on Windows) adds those UI extensions, in that order. Building the wheel never runs npm, and it stops with the two
commands above when there is no `frontend/dist/index.html`. Install it beside the server: `chatlmp[ui]` or
`chatlmp-server[ui]` once published; from a checkout, `./frontend` in the same command as the server
([packages/server/README.md](../packages/server/README.md)). The server looks for a bundle at `$CHATLMP_UI_DIST`
(read at run time), then a checkout's `frontend/dist`, then the installed `chatlmp_ui` package, and serves the first it
finds at `/`. Without one it is the API alone.

## Develop

```
scripts/dev                       # the API on 127.0.0.1:8770 and the UI's dev server on 127.0.0.1:5180
scripts/dev --ui                  # the UI's dev server alone, against an API already running
npm --prefix frontend run dev     # the same dev server, without the script's set-up
```

The dev server proxies `/api` (WebSockets included) and `/tiles` to the API at `CHATLMP_API_PORT` (default 8770), so
the page and the API share one origin. `scripts/dev` also installs the dependencies on a first run and fetches the
public sample cases when the data directory has none ([docs/data.md](../docs/data.md)). `CHATLMP_UI_EXT=` starts it
with the core alone. Map colours come only from `src/themes/themes.ts`.

## Tests

```
npm --prefix frontend run typecheck    # TypeScript, the core alone; with CHATLMP_UI_EXT set, with those extensions
npm --prefix frontend run test:unit    # frontend/unit/: Vite's module runner over a minimal DOM, every request mocked
npm --prefix frontend run test:ext     # the extension mechanism: test-ext/ loaded in both orders, and an id clash
uv run pytest tests --component ui     # the three above from pytest, and the README's views-and-tools table
```

None needs a browser or a server. The pytest modules that run Node skip where the frontend's packages are not installed
(`npm --prefix frontend ci`). The
browser smoke test of the running app belongs to the whole product ([docs/testing.md](../docs/testing.md)).

## Public interface

- **The built `dist/`**, served by the server at `/`: an `index.html` and its assets, which reach the API at the
  origin they are served from.
- **The registration API for extensions**, so a feature ships beside the core instead of editing the shell: views
  (`registerPage`, `src/pages/registry.ts`), tools (`registerTool`, `src/tools/registry.ts`), inspector parts
  (`registerInspectorSection` and `registerInspectorAction`, `src/ui/inspector-registry.ts`), and the providers in
  `src/ext/providers.ts` (case kinds, colour and contour modes, bus values, map providers, legend blocks, tooltip
  parts, session hooks, panel sections). Every id is claimed in `src/ext/host.ts`: two owners of one id stop
  start-up, naming both. An extension imports the core as `@chatlmp/<path>` and declares the payload fields its
  cases add by augmenting `@chatlmp/api` ([docs/extending.md "UI extensions"](../docs/extending.md#ui-extensions)).
- **`chatlmp_ui.DIST`**: the bundle's path inside the installed package.

The views and tools each have one title and one keyboard key, listed in the repository README's "Views and tools"
table. The server side of a tool is its own ([docs/extending.md "Add a tool"](../docs/extending.md#add-a-tool)).

## See also

The repository's [README](../README.md), and [docs/architecture.md "Components"](../docs/architecture.md#components)
for how the components fit together. The UI's server is [chatlmp-server](../packages/server/README.md).
