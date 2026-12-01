# Architecture

Chat LMP is one Python engine with three front doors: the **UI** (Vite + Preact + MapLibre, talking to a
FastAPI server on 127.0.0.1), the **CLI** (`chatlmp …`) and the **MCP server** (`chatlmp mcp`, stdio). All
three load cases from one registry and solve with the same engine code. Nothing leaves the machine, and nothing
large lives in git: cases, caches and runs sit under `$CHATLMP_DATA`.

```
 browser (frontend/src)           agent or shell                    agent (MCP client)
   tools/ pages/ ui/ map/       chatlmp <command>               chatlmp mcp (stdio)
        │  HTTP + WebSocket            │                                    │
        ▼                              ▼                                    ▼
 api/app.py + tools/*.py ───► session.py ◄──── agent/target.py ◄── agent/ops.py (the op registry)
 (REST, sessions, jobs)      (working state,     (case + snapshot      cli.py · mcp.py · jobs.py
                              undo, cached LU)     + edits)             sweep.py · tune.py · store.py
                                   │
                                   ▼
     pypsa_model/ (the Network, its array view, the PyPSA solve path)
                                   │
                                   ▼
           engine/  dcpf · acpf · contingency · opf · scopf · sensitivity_service · transfer · hosting
                                   │                                 │
                                   ▼                                 ▼
                cases/ (providers) ◄── importers/ · plug-ins                 engine/parallel.py (worker pool)
                                   │
                                   ▼
                    $CHATLMP_DATA (cases, caches, uploads, runs, snapshots)
```

## Components

One repository, one import namespace (`chatlmp`), and one distribution per component, so each part installs, tests
and changes on its own. Every component has its own `pyproject.toml` and README; the import names are the same
whichever components are installed.

| Component | Distribution | Folder | Import names | Depends on |
|---|---|---|---|---|
| Solver | `chatlmp-solver` | `packages/solver/` | `chatlmp.` `model`, `engine`, `controls`, `pypsa_model`, `importers`, `cases`, `osm_region`, `timeseries`, `session`, `edit_list`, `approx`, `inputs`, `plugins`, `config`, `brand`, `legacy`, `lab`, `testing`, `base`, `present`, `bundled` | NumPy, SciPy, pandas, PyPSA, linopy, HiGHS, pydantic, the geometry stack |
| Agent layer | `chatlmp-agent` | `packages/agent/` | `chatlmp.agent` (the command registry, CLI, MCP server, jobs, runs, sweeps, tuning); its skill stays at the repository root (`skills/`, where the Claude Code plug-in reads it), outside the wheel | the solver; pyarrow, DuckDB, PyYAML |
| Server | `chatlmp-server` | `packages/server/` | `chatlmp.api`, `chatlmp.tools` | the agent layer; FastAPI, uvicorn, orjson |
| UI | `chatlmp-ui` | `frontend/` | `chatlmp_ui` (the built bundle as package data) | nothing: it talks to the server over HTTP |
| Docs | none (a dependency group) | `docs/`, `mkdocs.yml` | none | MkDocs Material (`uv sync --group docs`); the reference pages are generated from the agent layer and the server |
| Product | `chatlmp` | the repository root | none: the `chatlmp` command | the solver, agent layer and server, one version; the UI as the `ui` extra |

**The order.** Imports point one way: solver ← agent layer ← server ← UI. The order follows the import graph rather
than the request path. The server shows the agent layer's work (the Runs page reads its run index, a time-series run
is one of its jobs, every edit the UI sends is checked by its edit parser, a snapshot is its own), so the server sits
above it. The agent layer drives the solver and builds its result frames from the same payload code the API returns,
so that code is the solver's (`chatlmp.present`). The UI imports nothing: it is a static bundle that talks HTTP.
Three things moved down to make the order hold, each importable under its earlier name as the same module object
(`sys.modules` aliases, so private names, monkeypatch targets and `isinstance` checks behave as before):

- `chatlmp.base`: the leaf modules the solver itself uses: typed errors (`errors`), canonical JSON and the
  fingerprints (`hashing`), result frames (`frame`), element identity (`identity`), the artefact store (`store`) and
  its test-only stop points (`testhooks`); also `chatlmp.agent.<name>`;
- `chatlmp.present`: the payloads of the network, solves, N-1, PTDF, FCITC and hosting; `api.serialize`,
  `tools.builtin` and `tools.transfer` import them under their earlier names;
- `chatlmp.bundled`: the packaged data, `approximations.json` and `examples/` (the repository's `examples/` and
  `docs/approximations.json` are links to it); also `chatlmp.agent.bundled_examples`.

One upward import is allowed: the approximation lab's map-click row times the API, lazily, and says it needs the
server when that is missing (`tests/components.py`, `ALLOWED_UP`).

**The rules, and the tests that hold them** (`tests/test_suite_hygiene.py`, from the table in `tests/components.py`):
no module imports a component above its own; each component declares every third-party package it imports, so it
installs and runs alone; every module is in one component; `chatlmp` is a PEP 420 namespace (no component ships
`chatlmp/__init__.py`, which would hide every other component in a checkout and still pass from wheels), and every
folder on `chatlmp.__path__` is a component's; and the engine fingerprint, part of every run hash, walks every
component's folder, so an edit in any of them misses the result cache, and a checkout (one folder per component)
hashes as a wheel install (one merged folder) does. Code that walks its own package walks `chatlmp.__path__`, never
`Path(__file__).parents[…]`; data a component reads lives inside a regular sub-package of that component
(`chatlmp.bundled`), never at the namespace root or outside the component's folder. The console scripts are declared
once, by the `chatlmp` distribution (one owner per file in `bin/`); `python -m chatlmp.agent` runs the CLI where only
the agent layer is installed.

**Why the UI is a distribution of its own** rather than files inside the server's: the server is useful without it
(agents and scripts drive it headless), the UI is built with Node, which a Python install should not need, and as
its own distribution the bundle is built, versioned and replaced without touching the server's code. The server
looks for it by path and never imports it (`config.ui_dist`: `$CHATLMP_UI_DIST`, a checkout's `frontend/dist`, then
the `chatlmp_ui` package), so the order holds, and without it the server is the API alone.

**Installing.** From a checkout with uv: `uv sync` (the solver, agent layer and server, editable, plus the
development tools; the UI's distribution only with `--extra ui`, the docs tooling with `--group docs`),
`uv tool install --from <checkout> chatlmp` (the product as a command). One component alone:
`uv pip install packages/solver` into an environment of its own (its dependencies are all on PyPI, so plain pip
works too), or the components it needs beside it: `uv pip install --no-sources packages/solver packages/agent
packages/server`. Until the distributions are on PyPI, `pip install` of the agent layer, the server or the product
needs every component it depends on named in the same command, as above; uv resolves them from the workspace by
itself. The root project installs no plug-in: a plug-in package is a project of its own that depends on the core
([extending.md](extending.md#developing-a-plug-in-package)).

**Testing a component.** Every core test belongs to one component (`tests/components.py`: the highest component it
imports, or a module's own `COMPONENT`). `uv run pytest tests --component solver` runs the solver's tests; in an
environment that holds only some components, `pytest tests` runs theirs and says which modules it left out.

## Module map

The modules below sit in their component's folder (`packages/<component>/src/chatlmp/`; the table above says which).

| Module | What it holds |
|---|---|
| `model/` | `Case` (`case.py`): MATPOWER-layout arrays (`bus`, `gen`, `branch`, `gencost`) plus names, coordinates, areas, zones and `meta`; the MATPOWER and AUX readers; cost models (`costs.py`); the schematic layout |
| `cases/` | case providers, a plug-in registry: the built-ins (Texas2k, IEEE 118/300: `builtin.py`), uploads (`uploads.py`) and any plug-in's (`Plugin.cases`) |
| `importers/` | PSS/E RAW (29-35) with `.con`/`.mon`/`.sub`, CIM/CGMES, MATPOWER, PowerWorld AUX, PyPSA netCDF and CSV folders (`pypsa_net.py`); `build.py` assembles an upload; `placement.py` (the model's own coordinates, then each plug-in's placement, else a schematic); `psse_write.py` (export) |
| `pypsa_model/` | the case as a `pypsa.Network` (see [The engines](#the-engines)): the native builder, the MATPOWER-layout array view, the network fingerprint, netCDF IO, and the PyPSA solve path (`solve.py`) |
| `engine/` | the kernels, which solve by default (see [The engines](#the-engines)): power flow, sensitivities, N-1, DC-OPF and SCOPF, ERCOT AS, FCITC, hosting, and `parallel.py` (the process pool) |
| `controls/` | voltage controls: PSS/E tap changers and switched shunts, a loop around whichever engine solves the AC ([voltage-controls.md](voltage-controls.md)) |
| `osm_region/` | a region's network from OpenStreetMap: one pipeline, a region's differences in its config and hooks ([osm-region.md](osm-region.md)) |
| `session.py` | an editable study: the case's Network and its array view, a working state over them, exact undo/redo, solvers cached by switching state, background tasks |
| `approx.py` | which shortcuts the engine may take and the engine setting per operation; defaults read from `bundled/approximations.json` (`docs/approximations.json` links to it) |
| `base/` | the leaf modules every layer shares: `errors`, `hashing`, `frame`, `identity`, `store`, `testhooks` (also importable as `agent.<name>`) |
| `present/` | the payloads the API returns and the agent commands build their frames from: `results`, `screening`, `transfer`, `values` |
| `bundled/` | the packaged data: `approximations.json`, `examples/`, and the resolver of `examples/...` paths |
| `api/` | the FastAPI app (`app.py`), the session store and WebSocket broadcaster (`deps.py`), the JSON response and the payloads' names (`serialize.py`), uploads |
| `tools/` | the UI's analysis tools as plug-ins: a `Tool` with a router under `/api/sessions/{sid}/` (`builtin.py`, `transfer.py`, `scopf.py`, `timeseries.py`) |
| `agent/` | the agent interface: `ops.py` (the registry), `commands/` (one module per group), `cli.py`, `mcp.py`, `target.py`, `jobs.py`, `runs.py`, `sweep.py` + `designs.py`, `tune.py`, `scenario.py`, `selectors.py`, `reproduce.py` (and `frame`, `store`, `hashing`, … as aliases of `base/`) |
| `timeseries/` | hourly SCOPF over Operating Days: inputs from an `HourlyInputs` provider (`provider.py`: the core's inputs file, `files.py`, or a plug-in's), each hour's topology, the runner |
| `lab/` | the approximation lab: exact methods against shortcuts, written to `docs/approximations.{md,json}` |
| `inputs.py` | the inputs features read (`inputs.Need`), whether each is on this machine and the docs section on getting it: the core's basemap, and each plug-in's (`chatlmp doctor`) |
| `plugins.py` | plug-in discovery (the `chatlmp.plugins` entry points, `CHATLMP_PLUGINS`), load order, requirements and the owner of every registered item ([extending.md](extending.md#plug-ins)) |
| `testing/` | test support for the core's suite and a plug-in package's: the data sandbox, the leak guard and the pytest plug-in ([testing.md](testing.md#plug-in-packages-tests)) |
| `brand.py` | the product name, CLI command and MCP server name (one line to rename) |

Frontend (`frontend/src/`): `main.tsx` mounts `ui/App.tsx`; `store.ts` holds the application state as signals,
`actions.ts` the server-backed actions and `api.ts` the typed client; `map/` draws the geographic one-line
(`map.ts`), animated flow (`flow-layer.ts`) and contours (`contour.ts`, built in `contour.worker.ts` off the main
thread); `tools/` and `pages/` are registries of panels and full-screen views; `themes/themes.ts` is the only source of
map colours. The map pushes feature state once per reply and only for features whose state changed: at 15k branches
each `setFeatureState` call counts.

Outside the app: `scripts/` (dev server, data fetchers, the reference generator, the agent benchmark),
`tests/` (pytest; `tests/e2e/` the browser smoke; `tests/fixtures/plugins/` small test plug-ins), `examples/` (sweep
and tune specs, a time-series inputs file) and `frontend/test-ext/` (three small UI extensions the extension
self-test loads).

## How a request flows

**The UI.** The browser opens a session (`POST /api/sessions {case}`); the API keeps the 12 most recent in its
store. A session holds an immutable `Case` and a small working state (branch and unit status, dispatch,
setpoints, loads, scenario knobs). An edit (`POST …/edit` or a WebSocket message) pushes a full copy of the
working state onto the undo history and re-solves in the session's mode; solvers are cached per switching state,
so opening a line takes milliseconds. Results go back as columnar arrays in
the network's index order (`present/results.py`, which the API returns through `api/serialize.py`), and the WebSocket pushes results, edits and job progress to the
page. Long studies (N-1, SCOPF, FCITC, hosting, time series) run as session tasks: progress, cancel, and any edit
cancels them.

**The CLI and MCP.** A command is an `Op` (`agent/ops.py`): a pydantic input model, a function, a presenter and
an output model. `cli.py` turns each op into a subcommand with flags generated from the input model, and `mcp.py`
into a tool with the same JSON Schemas. A network command resolves its **target** (`agent/target.py`: case,
optional snapshot, ordered edits) into a fresh session, applies the edits with the same code as the UI, runs the
engine and returns a `Frame` (scalars plus element tables). `ops.run_op` adds the run hash and provenance, and
caches cacheable frames under `runs/cache/`. Long ops run as **jobs** (`agent/jobs.py`) in the caller's process
or a detached `python -m chatlmp.agent.jobs run <dir>` process, with `job.json`, `frame.npz` and
`result.json` in `runs/<id>/`. Sweeps and tunes evaluate scenarios through `agent/scenario.py`, each a real solve,
on the worker pool.

**Hand-offs.** A snapshot id is the hash of the case fingerprint and the edit list, so the UI and an agent name
the same state the same way: `chatlmp ui <snapshot>` opens it in the browser (`/?snapshot=<id>`), and the
command palette's **Hand this session to an agent** saves the live session as a snapshot.

## The engines

The roles are settled: the end state is stated once, in [pypsa.md "The end state"](pypsa.md#the-end-state) (the
decision of 2026-10-20, "Our engine solves"), and this section only maps it onto the code.

**The case model.** Every grid case is a `pypsa.Network`, built by one native builder (`pypsa_model/build.py`), with
project attributes in `gs_`-prefixed columns and `n.meta["gs"]`; a session holds the Network with its edits applied.
The Network is also the file format (PyPSA networks open as cases, every case exports as one) and the exactness
referee (`tests/test_pypsa_exact.py`, `chatlmp pypsa check`). A case with no network (a PTDF-form market case a
plug-in adds, `meta["kind"] == "market"`) has no topology and stays an array case.

**The kernels solve** (`engine/`), on the Network's MATPOWER-layout array view (`pypsa_model/view.py`). They are the
default engine of every operation that has a choice (`dc`, `ac`, `opf` and `scopf`) and the only engine of the rest:
PTDF/LODF/OTDF, N-1 on the worker pool, FCITC and hosting, and on top of them the time series (`timeseries/`).
`chatlmp doctor` prints the defaults, and each result of `dc`, `ac`, `opf` and `scopf` says in `provenance.engine`
which engine ran (the operations with a choice; the others run on the kernels alone).

**PyPSA's solvers are one setting away** for comparison and for what the kernels do not do (unit commitment, storage,
multi-period): `--engine pypsa` (CLI), `engine` (MCP) or the Lab panel's engine rows run `dc`, `ac`, `opf` and `scopf`
on PyPSA's `lpf`, `pf` and `optimize`, with reactive limits, soft limits and islands supplied around them; the two
agree to solver tolerance on every case. New analyses run on the view with the session's edit log replayed; they are
not ported onto PyPSA's solvers.

Each kernel is pinned in the tests to an independent reference (PYPOWER, pandapower, PowerWorld's stored Texas2k
solution, PyPSA, brute force); AC reactive limits (PV→PQ switching) on both engines are pinned to pandapower's
`enforce_q_lims` on IEEE 118 and to frozen goldens of the voltages and limited units on IEEE 118, IEEE 300 and Texas2k
(`tests/test_qlimits.py`). The results are in the README ("How accurate is it?") and the deep docs
([scopf.md](scopf.md), [hosting.md](hosting.md), [timeseries.md](timeseries.md),
[approximations.md](approximations.md)). What Chat LMP adds to plain PyPSA is in
[Chat LMP or plain PyPSA?](why-not-plain-pypsa.md); what the results mean is in [the concepts](guide/concepts/index.md).

## Data directories

Everything below is under `$CHATLMP_DATA` (default: the platform's user data directory, `platformdirs`); sources and terms are
in [data.md](data.md).

| Directory | Written by | Holds |
|---|---|---|
| `cases/` | `scripts/fetch_cases.py`, `scripts/fetch_test_models.py` | Texas2k, IEEE 118/300, importer test models |
| `basemap/` | `scripts/extract_basemap.sh` | `texas.pmtiles`, the map tiles |
| `cache/` | the app | schematic layouts for cases without coordinates |
| `uploads/<id>/` | "Open case…", `cases import` | uploaded models and everything derived from them (`agent/runs/`) |
| `runs/` | the CLI, MCP, sweeps, tunes | jobs (`runs/<id>/`) and the result cache (`runs/cache/`); under `$CHATLMP_AGENT_DATA` when it is set |
| `snapshots/` | `snapshot create`, the hand-off | saved case + edits (also under `$CHATLMP_AGENT_DATA` when set) |
| `timeseries/` | the Time series tool | `inputs/`: the inputs files uploaded to it, each named by its content (a run's per-hour Parquet goes in its run directory) |

The one read-only input outside it is optional: the North America Protomaps archive that
`scripts/extract_basemap.sh` cuts the basemap from (`$CHATLMP_BASEMAP_SOURCE`). The bundled cases need nothing
outside it; a feature whose input is absent says so instead of failing.

A plug-in keeps its own data in directories of its own under `$CHATLMP_DATA`, or in stores its own variables name,
and documents them. It declares them so the sandboxes keep tests off the real ones (`Plugin.state` for the e2e
sandbox, a `SandboxExtension` for the test suite: [testing.md](testing.md#plug-in-packages-tests)), and
`GET /api/agent` reports each store (`plugins.stores()`).

## Environment variables

| Variable | Default | Effect |
|---|---|---|
| `CHATLMP_SETTINGS` | `settings.env` in the user config directory | the per-user settings file: `KEY=VALUE` lines for any variable below, read by every entry point (`config.py`; `scripts/dev` and `scripts/extract_basemap.sh` export what it supplied); a variable already in the environment wins; empty turns it off |
| `CHATLMP_DATA` | the user data directory (`~/Library/Application Support/chatlmp`, `~/.local/share/chatlmp`) | the data root above |
| `CHATLMP_AGENT_DATA` | `$CHATLMP_DATA` | where the CLI and MCP write snapshots, runs and the cache (tests use a temp dir) |
| `CHATLMP_WORKERS` | CPU count − 2, at most 10 | size of the worker pool (N-1, sweeps, hosting, time series) |
| `CHATLMP_API_PORT` / `CHATLMP_UI_PORT` | 8770 / 5180 | ports for `scripts/dev` (parallel worktrees); the API accepts its UI's origin at these ports ([security.md](security.md)) |
| `CHATLMP_UI_URL` | `http://127.0.0.1:5180` | where the e2e smoke test points (`chatlmp ui` links use `CHATLMP_UI_PORT`); keep it on `127.0.0.1` or `localhost` |
| `CHATLMP_ALLOWED_ORIGINS` | unset | extra origins (comma-separated) the API accepts, with their hosts ([security.md](security.md)) |
| `CHATLMP_RELOAD` | unset | `1`: `scripts/dev` reloads the API on backend edits (and on edits to the `src/` of the project `CHATLMP_PROJECT` names) |
| `CHATLMP_PROJECT` | the repository root | the uv project whose environment `scripts/dev` runs the API from: a plug-in package's own `scripts/dev` sets it to its project ([extending.md](extending.md#developing-a-plug-in-package)) |
| `CHATLMP_UI_EXT` | unset: none | the UI extensions to load, `os.pathsep`-separated, in order ([extending.md](extending.md#ui-extensions)); read by the dev server, the build, the typecheck and the extension self-test |
| `CHATLMP_E2E_EXT` | unset: none | the smoke test's extensions (directories holding a `smoke_ext.py`), `os.pathsep`-separated ([testing.md](testing.md#smoke-segments)) |
| `CHATLMP_API_DOCS` | unset | `1`: the API serves FastAPI's explorer pages, `/docs` and `/redoc`, which load their scripts from cdn.jsdelivr.net ([security.md](security.md#local-only)); `/openapi.json` is always served |
| `CHATLMP_PLUGINS` | unset: every installed plug-in (the `chatlmp.plugins` entry points) | the plug-in modules to load, comma-separated, in place of discovery; empty: none, the core alone ([extending.md](extending.md#plug-ins)) |
| `CHATLMP_PRELOAD` | `1` | `0`: the API skips warming the default case (`cases.default_case()`, when a plug-in provides one) and the worker pool at start-up |
| `CHATLMP_BASEMAP` | `$CHATLMP_DATA/basemap/texas.pmtiles` | another basemap archive |
| `CHATLMP_BASEMAP_SOURCE` | unset | the North America `.pmtiles` archive `scripts/extract_basemap.sh` cuts the Texas basemap from, when no argument is given |
| `CHATLMP_UPDATE_GOLDEN` | unset | `1`: `tests/test_agent_cli.py` rewrites its golden outputs |
| `CHATLMP_TEST_HOOKS` | unset | test-only: a JSON file of pause and delay points in the agent's write paths, for the agent hardening suites ([testing.md](testing.md), "The agent hardening suites"); never set it outside a test |

A plug-in reads variables of its own (where its data and stores live, its optional inputs) and documents them; the
settings file supplies them like the core's, and `chatlmp doctor` lists the inputs it still needs.

### Earlier names

Before 0.1.0 the project had another name (`CHANGELOG.md` at the repository root, "Renamed"). A setup made under it keeps working until 0.2.0, which removes these fallbacks
(`packages/solver/src/chatlmp/legacy.py`):

- **Variables.** Each `GRID_STUDIO_<X>` is read as `CHATLMP_<X>` when that is unset, from the environment and from
  the settings file alike; when both are set, the new name wins. `chatlmp doctor` lists any earlier name still in
  use (`data.earlier_names`), so you can rename them at your convenience.
- **The settings file and the default data directory.** When the new name's config directory
  (`~/Library/Application Support/chatlmp` on macOS, `~/.config/chatlmp` on Linux) has no `settings.env`, the one in
  the earlier name's directory (`.../gridstudio/settings.env`) is read; once a new one exists, the earlier file is no
  longer read at all (`chatlmp doctor` says so while both exist). The default data directory
  (`~/Library/Application Support/chatlmp` on macOS, `~/.local/share/chatlmp` on Linux) is the earlier name's while
  only that one holds `cases/`. On macOS (and Windows) the settings file and the data share one folder, so moving
  only `settings.env` into the new folder leaves the data where it was; move `cases/` and the rest of the data
  there too when you want the new folder to hold everything.
- **The command.** `gridstudio` still runs the CLI and the MCP server, with a one-line deprecation note on stderr,
  so MCP client configurations written for it keep working; point them at `chatlmp` when convenient.
- **Data.** The UI still reads the theme, mode and welcome choices it saved.

## Extension points

Each of these is a registry; a new one is a new file and one import. How-tos are in [extending.md](extending.md). A
package outside the core adds to the same registries as a plug-in ([extending.md](extending.md#plug-ins));
`tests/fixtures/plugins/chatlmp_testplugins.py` holds small working ones.

| Add | Where | Registered by |
|---|---|---|
| a case | `packages/solver/src/chatlmp/cases/` | `register(provider)`, imported from `cases/__init__.py`, or a plug-in's `cases` ([extending.md](extending.md#add-a-case)) |
| an importer | `packages/solver/src/chatlmp/importers/` | `importers/build.classify` and `NETWORK_ORDER` ([extending.md](extending.md#imported-uploaded-cases)) |
| a UI tool (server side) | `packages/server/src/chatlmp/tools/` | `register(Tool(...))`, imported from `tools/__init__.py`, or a plug-in's `tools` ([extending.md](extending.md#add-a-tool)) |
| a UI tool (frontend) | `frontend/src/tools/<id>.tsx` | `registerTool({...})`, imported from `tools/index.ts` |
| a page | `frontend/src/pages/<id>.tsx` | `registerPage({...})`, imported from `pages/index.ts` ([extending.md](extending.md#add-a-page)) |
| a CLI command and MCP tool | `packages/agent/src/chatlmp/agent/commands/<group>.py` | `register(Op(...))`, its module named in the import tuple in `agent/ops.py` `_load` or in a plug-in's `commands` ([agents.md](agents.md#adding-a-command)); then `uv run python scripts/gen_reference.py` |
| a time-series inputs provider | `packages/solver/src/chatlmp/timeseries/provider.py` (`HourlyInputs`) | a plug-in's `hourly_inputs` ([timeseries.md](timeseries.md#the-inputs-a-file-or-a-provider-timeseriesproviderpy)) |
| a lab experiment | `packages/solver/src/chatlmp/lab/experiments.py` | called from `lab/__main__.py`; toggles in `approx.py` `CATALOGUE` ([extending.md](extending.md#add-a-lab-experiment)) |
| a theme | `frontend/src/themes/themes.ts` | the theme table ([extending.md](extending.md#add-a-theme)) |
| a plug-in (any of the above from its own package) | its package's `plugin.py` | its `PLUGIN`, named in the `chatlmp.plugins` entry-point group or `CHATLMP_PLUGINS` ([extending.md](extending.md#plug-ins)) |
| a UI extension (views, tools and map providers from outside the core) | a directory with an `index.ts` | named in `CHATLMP_UI_EXT` ([extending.md](extending.md#ui-extensions)) |

## See also

- [Documentation home](index.md)
- [Concepts](guide/concepts/index.md)
- [Reference](reference/index.md): CLI, MCP tools, HTTP API
- [extending.md](extending.md) · [agents.md](agents.md) · [api.md](api.md) · [data.md](data.md)
