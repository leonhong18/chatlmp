# Extending Chat LMP

*Part of the [Chat LMP documentation](index.md).*

Three things are plug-ins: **cases**, **tools** and **lab experiments**. Each has a registry and the
built-ins use it, so a new one is a new file plus one import. A separate package can add all of them, and commands,
routes and inputs too, without touching the core: see [Plug-ins](#plug-ins).

## Add a case

A case provider (`packages/solver/src/chatlmp/cases/`) has `id`, `title`, `description`, `available() -> (ok, why)`
and `load() -> Case`. Register it with `register(provider)` and import the module from
`cases/__init__.py` (see `cases/builtin.py`), or list it in a plug-in's `Plugin.cases` ([Plug-ins](#plug-ins)). If its files can be rebuilt while a process runs, give it
`sources() -> list[Path]` (the files `load()` reads, present or not): every load stats them, and a change drops the
cached case, its Network and fingerprint and the agent sessions built on it, so a long-lived MCP server or API
solves the rebuilt case on its next use. A provider with a cache of its own clears it in an optional `stale()`.

A case can carry a notice, one plain-text string shown wherever the case is: the UI's case header, the API's network
payload (`case.notice`), every agent result on it and `cases show`. Set it as `meta["notice"]` in `load()`, or declare
it as the provider's `notice` so the case lists and `doctor`, which never load a case, show it too (the loaded case then
gets it as `meta["notice"]`); `cases.notice(case_id)` reads it.

Every grid case is also a `pypsa.Network`: `cases.load_network(id)` builds it from `load()`'s arrays with the one
native builder (`pypsa_model/build.py`, its unit and naming table in [pypsa.md](pypsa.md)), and sessions hold that
Network and run the kernels on its array view. A provider that has its own Network (a netCDF file, say) can define
`network()` to return it; it must carry the builder's `gs_` columns and `n.meta["gs"]` so the view can give the case
back (`pypsa_model.io.save`/`load` keep them). Never build a Network through pandapower's bridge or PyPSA's
pypower and pandapower importers.

`Case` (`model/case.py`) holds MATPOWER-layout arrays (`bus`, `gen`, `branch`, `gencost`) plus metadata:
bus names, `bus_lon`/`bus_lat` with `geo=True` for real coordinates (otherwise `model/layout.py` gives a
schematic), `bus_sub` (co-located buses share a substation id), area and zone names, `branch_kind`
(`line`/`transformer`), circuit ids and generator fuels. Set `meta["cost_models"]` to offer cost
alternatives and `meta["pmax_nameplate"]` to enable the wind-availability control.

Rules learned the hard way:

- Classify transformers from the source's own transformer list or terminal voltages, never from the tap
  ratio alone (PowerWorld exports ratio-1.0 transformers; pandapower's importer then finds none).
- Never build a PyPSA network through pandapower's bridge (it drops R/X). Build it with `pypsa_model/build.py`.
- Downloads go to `$CHATLMP_DATA` via `scripts/fetch_cases.py`, with the source, checksum and terms
  recorded in `SOURCE.txt`.

### Imported (uploaded) cases

Uploads are cases too: `cases/uploads.py` registers an `UploadProvider` per directory in
`$CHATLMP_DATA/uploads/`, and `get_provider` finds an upload by id even in a worker process that never saw it,
so the N-1 pool works on them. Loading one runs `importers/build.build_case`, which picks the network file, applies
its companions, adds cost models and places the buses: the model's own coordinates, then each plug-in's
`Plugin.placement`, else a schematic (`importers/placement.py`; [import.md](import.md)).

**Add an importer**: write `read_x(source, case_id, name) -> (Case, ImportReport)` in `packages/solver/src/chatlmp/importers/`.
Count every record type with `report.count`, and route every approximation or dropped record through `report.warn`
or `report.skip`, with an example. Then teach `importers/build.classify` its extension or signature and add it to
`NETWORK_ORDER`. Set `meta["gen_ids"]` (machine ids) so contingency and cost files can name units, set
`meta["source_format"]`, and set real coordinates with `geo=True` and `meta["coordinates"]` when the format has
them. Test it against an independent reference: the same network from another format, Ybus and the AC solution.

### Cases that carry more than the core's payload

A plug-in's grid case can carry data the core's network payload has no field for (routes to draw, where each
parameter came from, kinds of bus). Its `Plugin.network_payload` adds those keys to the payload (`present/results.py`
refuses a key the core or another plug-in already sends), and its UI extension draws them: a map provider, tooltip
parts, inspector sections ([UI extensions](#ui-extensions)). To build a region's network from OpenStreetMap, use
`chatlmp.osm_region` ([osm-region.md](osm-region.md)): a region's differences are its config and hooks, never a
branch in the core.

### Cases without a network (PTDF-form)

A case whose `meta["kind"]` is `market` has no physical network: a market case in PTDF form, its branches the
monitored elements and its sensitivities estimated rather than solved. A session on it holds the arrays and builds no
Network or view (`Session.__init__`), and every network command refuses it. The plug-in that adds such a case sets
its sessions up through `Plugin.session_kinds` (`{kind: setup(session)}`, for any kind other than `grid`) and returns
its own results through `Plugin.result_payload`; its provider declares `kind = "market"`, so the agent contract's
tests know the case without loading it. In the UI, frontend tools declare the case kinds they serve (`kinds`, default
`['grid']`), so the rail shows the right set, and the plug-in's UI extension registers the kind itself
(`registerCaseKind`: the tool it opens on, whether it takes edits, its legend and inspectors).
`frontend/test-ext/alpha/` registers such a kind, `alpha`, with a tool of its own.

### Sensitivities and contingency studies on any case

`engine/sensitivity_service.SensitivityService(case, topo, reference=weights)` gives PTDF rows, multi-element LODF
(`lodf(monitored, outage)`) and post-contingency PTDF (`otdf(monitored, outage)`) over one cached LU per topology;
islanding outage sets fall back to re-factorization.

Studies over every (element, contingency) pair stream `scopf.PostFlows` LODF blocks rather than building rows:
`engine/transfer.py` (FCITC, any number of directions per scan) and `engine/hosting.py` (every bus at once, element
by element on the pool with the unit-flow matrix in shared memory) are the patterns ([hosting.md](hosting.md)). A
background study in the UI is `Session.start_task(kind, work)`: progress, cancel, and an edit cancels it.

## Add a tool

Backend: create a FastAPI `APIRouter` whose paths sit under `/api/sessions/{sid}/` and register it:

```python
from fastapi import APIRouter, Depends
from chatlmp.api.deps import get_session
from chatlmp.tools import Tool, register

router = APIRouter()

@router.post("/my-tool")
def run(body: dict, s=Depends(get_session)):
    ...  # use s.case, s.state, s.topo, s.solver(), s.solve(...)

register(Tool("mytool", "My tool", "m", "What it does.", router, order=60))
```

Import the module from `tools/__init__.py` (a plug-in lists its tools in `Plugin.tools` instead: [Plug-ins](#plug-ins));
the app mounts every registered router and lists it at `GET /api/tools`.

Frontend: create `frontend/src/tools/mytool.tsx` that calls `registerTool({id, title, key, order, icon,
Panel, needs, kinds?, available?, onMapClick?, onActivate?, status?, Legend?})` and import it from `tools/index.ts` (or
from a UI extension's own index: [UI extensions](#ui-extensions)). `needs` says where the tool applies, for the keyboard
map ("physical cases"); `kinds` lists the case kinds it works on (default `['grid']`, `'*'` for every kind). The rail button, keyboard key, find-box
entry and panel come for free. The title and key are the tool's one name and key everywhere: add its row to the README's
"Views and tools" table (`tests/test_ui_names.py` checks the table and that no two views or tools share a key). `status`
returns the panel header's chip (`{label, tone: 'ok' | 'warn' | 'hot' | 'busy' | 'idle'}`, `NOT_RUN` before a first
result), and a panel with nothing to show yet renders `EmptyState` (`ui/widgets.tsx`): one line and the action that gets
a result. A tool talks to the map through `store.ts` signals (`colorMode`, `contour`,
`selection`, `override` for custom flows) rather than calling MapLibre directly. `onMapClick` also receives where the
click landed (`{lon, lat, x, y}`); `S.overlay` draws a tool's own points and dashed links, each point in its role's style
(`registerOverlayRole`, below); `onKey` handles keys before the global ones while the tool is
open, and `keys` lists them in the keymap (the Build tool, `tools/build.tsx`, uses all three). Text keeps 4.5:1 (WCAG AA) in every theme
and mode: muted text on a tinted surface (a `Seg`, an empty state, a selected row) uses `--m-muted-ink` rather than
`--m-muted`, and signal colours as text use the `--x-*` tokens, which pass on the plain panel only. The e2e smoke's
`CONTRAST` check measures the Runs page, the tool panels and the top bar.

### Extend the inspector

The Branch and Substation inspectors take rows and buttons from other modules, so a feature never edits `ui/App.tsx`:

```ts
import { registerInspectorAction, registerInspectorSection } from '../ui/inspector-registry'

registerInspectorSection({ kind: 'branch', order: 50, id: 'compare', Component: ({ id }) => <><dt>Δ flow</dt><dd>…</dd></> })
registerInspectorAction({ kind: 'sub', order: 50, id: 'add-unit', Component: ({ id }) => <button class="btn">Add unit</button> })
```

A section renders at the end of the inspector's details (`dl.kv`: `dt`/`dd` pairs, or one `<div class="insp-wide">`
across both columns), a `block: true` one after them, a `head: true` one right under the headline numbers; an action at
the end of the action row. A part that applies to some cases only renders `null` on the rest. `id` is a branch's row index or a substation's index in
`S.topo.subs`. Edits go through `actions.ts`: `edit(op)`, or `applyEdit(payload)` for an edit response fetched another way.

## Add a page

Full-screen pages (Runs, and any an extension adds) live in `frontend/src/pages/` or in the extension: call
`registerPage({id, title, description, key, order, icon, Page, Summary?})` and import the file
from `pages/index.ts` (or the extension's index). The view switch, the keyboard key, the welcome view's button, the
find-box entry and the top-bar readouts (`Summary`) come for free; `?view=<id>` opens it (a `?view=` that names no
registered page opens the network view). Give each readout `data-p` (1 always stays; higher numbers drop first when the bar is narrow).
Chart series colours come from `CHART` in `themes/themes.ts`.

## UI extensions

A UI extension is a directory of modules that register views, tools and the providers below with the shell's
registries, so a set of features (a market's cases and pages, say) ships beside the core instead of inside it. The
core never imports one: `CHATLMP_UI_EXT` names them, and `main.tsx` loads them through the virtual module
`virtual:chatlmp-ext` after the core's own registrations, before anything renders (`frontend/scripts/extensions.mjs`
writes it for the dev server, the build, the typecheck and the self-test). Unset or empty, the UI is the core alone. A
plug-in package ships its extension beside its code, and its own `scripts/dev` names it
([Developing a plug-in package](#developing-a-plug-in-package)). The core's three test extensions,
`frontend/test-ext/` (`alpha`, `beta` and `clash`), are small working examples.

```sh
CHATLMP_UI_EXT=/path/to/ui scripts/dev                 # one extension
CHATLMP_UI_EXT=/path/to/a:/path/to/b:/path/to/c ...    # several (';' on Windows), loaded in this order
CHATLMP_UI_EXT=/path/to/ui npm --prefix frontend run typecheck   # the core with it; unset: the core alone
CHATLMP_UI_EXT=frontend/test-ext/alpha:frontend/test-ext/beta npm --prefix frontend run typecheck   # from the repository root
```

- **The directory** holds an `index.ts` (or `.tsx`) that imports the rest. It imports the core as `@chatlmp/<path>`
  (`@chatlmp/store`, `@chatlmp/tools/registry`, `@chatlmp/ext/providers`, …) and the frontend's own packages by name:
  Vite resolves `preact`, `@preact/signals` and the rest to the frontend's one copy (two copies break rendering and
  reactivity) and serves the directory; the typecheck adds it to a generated tsconfig. JSX compiles as the core's. A
  relative path resolves against the directory the command was started from; the name in messages is its
  `package.json` `name`, else the directory's.
- **Several at once** load in the listed order, each after the ones before it, so one may import another's modules
  (a seams extension listing both of its markets' extensions first, then its own; `frontend/test-ext/beta` imports a
  module of `alpha`'s this way). A directory listed twice loads once.
- **One id, one owner.** Every registry claims its ids (`ext/host.ts`): a view, tool, keyboard key or registry item
  that two extensions (or an extension and the core, or one module twice) register stops start-up with a message naming
  both, shown in place of the app. A registration after start-up (a module reloaded in development) replaces the
  earlier one.
- **Payload types**: an extension declares the fields its cases add to the core's payloads by augmenting the core's
  interfaces (`declare module '@chatlmp/api' { interface Network { … } }`), so the core's typecheck never sees them.
- **Its own actions** use the core's `guard`, `sent`, `onSession`, `onState` and `takeResult` (`actions.ts`) to apply a
  reply only to the session and state it was asked for.

What an extension can register, besides views, tools and inspector parts (`ext/providers.ts` documents each):

| Registry | For |
|---|---|
| `registerCaseKind` | a `case.kind` other than `grid`: the tool it opens on, whether it takes edits, its summary, legend (its content only: the shell puts it in the legend's landmark), tooltip, inspectors, contour cycle and branch names |
| `registerColorMode`, `registerContourMode` | a line colouring (offered in the Solve panel and the K key's cycle where it `applies`) or a contour of bus values |
| `registerBusValues` | the values the stations are coloured by: the first provider by `order` that answers (the OPF's LMPs at 50) |
| `registerMapProvider` | routes, dashed branches, unplaced and hidden stations, feature properties and layers; flows, shadow prices, Δ colouring and highlights |
| `registerOverlayRole` | how `S.overlay` draws a role's points |
| `registerLegendBlock`, `registerTooltipPart` | a legend block after the contour's; a note in a branch's tooltip |
| `registerSessionHook` | dropping the module's state when another case opens, and work once a case is open |
| `registerPanelSection`, `registerImportedPart` | a section of a tool's panel; an importer's placement labels and rows in the Solve panel's imported-model card |
| `registerTimeseriesSource` | a backend inputs provider's button in the Time series tool's Inputs row (its `id` the provider's name) and the rows that pick its days and vintages ([timeseries.md](timeseries.md#the-inputs-a-file-or-a-provider-timeseriesproviderpy)) |
| `registerWelcomePart` | a clause in the welcome view's description and a section before "Start here" |

`npm --prefix frontend run test:ext` (`frontend/scripts/ext-selftest.mjs`, run by `tests/test_ui_ext.py`) loads the two test
extensions in `frontend/test-ext/` in both orders and a third that takes one of their ids, through Vite's module runner;
with `CHATLMP_UI_EXT` set it also loads those and fails on any conflict. The README's "Views and tools" table lists the
core's views and tools (`tests/test_ui_names.py`); an extension lists its own in its own package's docs.

An extension's browser checks join the smoke test the same way, as steps and segments of its own: directories, each
holding a `smoke_ext.py`, named in `CHATLMP_E2E_EXT` (unset: none; [testing.md](testing.md#smoke-segments) "Smoke
segments").

## Add a lab experiment

Write a function in `packages/solver/src/chatlmp/lab/experiments.py` that times the exact method and the
shortcut and returns `result(id, title, kind, case, error, metric, exact_ms, approx_ms, summary, ...)`.
`kind` is `exact` (adopted when faster at solver tolerance), `approximation` (must pass 0.1% / 10×) or
`model`. Add its row to `core_rows` in `lab/__main__.py` (a plug-in gives its rows as `Plugin.lab_rows`, each with an
`order` that places it among the core's, and the lab writes them to the plug-in's own `Plugin.lab_results` file,
never the core's). If the shortcut has a session toggle, add it to `CATALOGUE` in
`approx.py` with its `(setting, on value, exact value)` so the defaults follow the verdict; `lab_default: False`
makes a row report-only. The engine rows `engine_dc|ac|opf|scopf` (`lab/engine.py`) are the accuracy gate on the
kernels, which solve every operation by default ([pypsa.md](pypsa.md) "The end state"): `lab/engine.decide` keeps an
operation on the kernel when its rows on every case are exact within the exactness suite's tolerances, whatever the
speedup, and sends it back to PyPSA otherwise. The lab runs the kernels
(`CHATLMP_ENGINE=kernel`); an experiment that wants PyPSA asks for it (`Session.solve(..., engine="pypsa")`,
`Session.pypsa_engine()`). `python -m chatlmp.lab --only <ids>` re-runs some rows and keeps the others.

## Plug-ins

A plug-in is a package that adds to the core through its registries: a market's cases, commands, views and tools, say.
The core finds plug-ins through the `chatlmp.plugins` entry-point group of every installed distribution; the module
named there has a `PLUGIN` attribute, a `chatlmp.plugins.Plugin`:

```toml
# the plug-in package's pyproject.toml
[project.entry-points."chatlmp.plugins"]
pjm = "chatlmp_pjm.plugin"          # its module's PLUGIN ("module:NAME" names another attribute)
```

```python
# chatlmp_pjm/plugin.py: cheap to import; every collection is a list or a function that returns one
from chatlmp.plugins import Plugin

def _cases():
    from .cases import PjmProvider
    return [PjmProvider()]

PLUGIN = Plugin("pjm", title="PJM", cases=_cases, commands=("chatlmp_pjm.commands",))
```

A plug-in's imports come from the components ([architecture.md](architecture.md#components)): `chatlmp.plugins`,
case providers, importers and the engines from the solver (`chatlmp-solver`), commands (`Op`) from the agent layer
(`chatlmp-agent`), tools and routers from the server (`chatlmp-server`). It depends on the distributions it imports,
or on `chatlmp`, the whole product.

`CHATLMP_PLUGINS` replaces discovery with an explicit list of such modules, comma-separated
(`CHATLMP_PLUGINS=chatlmp_pjm.plugin,chatlmp_miso.plugin`); set and empty, it loads none: the core alone, whatever is
installed. A `Plugin`'s members are all optional:

| Member | What it adds | Where the core reads it |
|---|---|---|
| `cases` | case providers ([Add a case](#add-a-case)) | `cases.providers()` / `get_provider()` |
| `tools` | `Tool`s, with their session routers ([Add a tool](#add-a-tool)) | `tools.tools()`; the app mounts their routers |
| `commands` | modules (dotted names) whose import registers agent `Op`s ([agents.md](agents.md#adding-a-command)) | `agent/ops.py` `_load`, after the core's |
| `routers`, `startup` | FastAPI routers with absolute paths, and a function run once when the API app is built | `api/app.py` |
| `needs`, `features`, `built` | the inputs its features read (`inputs.Need`), feature titles, and "ready once built" checks | `chatlmp doctor` (`inputs.report`) |
| `session_kinds` | `{case meta["kind"]: setup(session)}` for a case that is not a grid ([a PTDF-form case](#cases-without-a-network-ptdf-form)) | `Session.__init__` |
| `network_payload`, `result_payload` | `(session) -> extra network payload keys`; `(session, out) -> a result payload` for its own solve mode, else None | `present/results.py` |
| `placement` | `(case, report, placed) -> how, or None`: placement for an imported model, run on every import after the model's own coordinates | `importers/placement.py` |
| `guarded_gets` | GET paths that start work, so the API guard checks their Origin like a state change ([security.md](security.md)) | `api/guard.py` |
| `agent_info` | extra keys of `GET /api/agent`: where it keeps its own state, each key a store the e2e sandbox guard checks | `plugins.stores()`, `api/runs.py` |
| `state` | a `State`: the top-level data directories an e2e sandbox starts empty, the entries below them it keeps, and the variable that points each of its stores into one | `plugins.layout()`, `tests/e2e/sandbox.py` |
| `fingerprint_roots` | the sources hashed into the engine fingerprint, so an edit to them misses the result cache (default: its top-level package) | `base/hashing.py` |
| `lab_rows`, `lab_results` | `(quick) -> [LabRow]`: its approximation-lab rows, each with an `order` among the core's; the JSON file the lab writes them to (its Markdown page beside it) | `lab/__main__.py` |
| `hourly_inputs` | Time series inputs providers (`timeseries/provider.HourlyInputs`), each by its `id`, one of them perhaps the `default` ([timeseries.md](timeseries.md#the-inputs-a-file-or-a-provider-timeseriesproviderpy)) | `timeseries/provider.py` |
| `requires` | names of plug-ins that must load first (a seams package names both of its markets) | load order |
| `guide` | the command that prints its own guide, as the words after `chatlmp` (`markets guide --market <id>`); default: its own op named `<word>.guide`, if any | `chatlmp guide` (PLUG-INS) |
| `packages` | module prefixes whose registrations are its own even outside its loading (a command module imported directly first); default: the top-level package of its module | every registry's owner check |

The rules that let many plug-ins load together:

- **One order.** A plug-in loads after every plug-in it `requires`; plug-ins that do not depend on each other load in
  name order, whatever the order of the entry points or of `CHATLMP_PLUGINS`.
- **A missing requirement stops the start**, naming the plug-in and what it requires, as do a cycle, two plug-ins with
  one name, and a module that cannot be imported.
- **Nothing is overwritten.** Two owners (two plug-ins, or a plug-in and the core) of one case id, command (its name,
  MCP tool name and aliases share one namespace), tool id or key, route (method and path), input, feature or session
  kind stop the start with an error that names both. The CLI and MCP report it as a `usage` error (exit 2) whose fix
  names `CHATLMP_PLUGINS`; the API refuses to start. An item is owned by the code that registers it, not by its
  class's module: what a plug-in's module registers while it is being imported, even with one of the core's provider
  or tool classes, is that plug-in's.
- **Every item names its owner.** `chatlmp doctor` lists the loaded plug-ins (`plugins`: name, module, where it was
  found, version, requirements) and gives every case, input and feature its `plugin`; `chatlmp commands` and
  `chatlmp cases list` do the same per command and case (`core` for the core's own).

Registries apply the plug-ins on their own first use, so a plug-in's heavy imports wait until something needs them:
`chatlmp commands` imports no case and no router. `tests/test_plugins.py` holds every rule above with small test-only
plug-ins (`tests/fixtures/plugins/chatlmp_testplugins.py`), each loaded in a subprocess of its own. They load from a
checkout too, each named as `module:NAME`: `ALPHA` adds a case, a tool, a command module, a route, an input and a
feature, `SEAMS` requires `alpha` and `beta`, and each `DUP_*` takes an id another one owns:

```sh
export PYTHONPATH=tests/fixtures/plugins                                   # from the repository root
CHATLMP_PLUGINS=chatlmp_testplugins:ALPHA uv run chatlmp cases list         # alpha-case, its plugin "alpha"
CHATLMP_PLUGINS=chatlmp_testplugins:ALPHA uv run chatlmp alpha hello        # its command
CHATLMP_PLUGINS=chatlmp_testplugins:SEAMS uv run chatlmp commands           # refused: alpha-beta requires alpha
CHATLMP_PLUGINS=chatlmp_testplugins:SEAMS,chatlmp_testplugins:BETA,chatlmp_testplugins:ALPHA uv run chatlmp doctor --no-ui
                                                                           # plugins: alpha, beta, then alpha-beta
CHATLMP_PLUGINS=chatlmp_testplugins:ALPHA,chatlmp_testplugins:DUP_CASE uv run chatlmp cases list
                                                                           # refused: alpha-case has two owners
```

### Developing a plug-in package

A plug-in package is a uv project of its own beside a checkout of the core. The core's root project never installs a
plug-in, so `uv sync` and `uv run` at the core's root are always the core alone. The package declares its entry points
and depends on the core by path, editable, so its environment runs the core's code straight from the checkout:

```toml
# the plug-in package's pyproject.toml
[project]
name = "chatlmp-pjm"
dependencies = ["chatlmp"]

[project.entry-points."chatlmp.plugins"]
pjm = "chatlmp_pjm.plugin"

[project.entry-points."chatlmp.sandbox"]
pjm = "chatlmp_pjm.testing:SANDBOX"                    # its part of the test sandbox (below)

[tool.uv.sources]
chatlmp = { path = "../chatlmp", editable = true }      # the core's checkout
```

Everything with the plug-in then runs from the package's environment: `uv run --project <package> chatlmp …` is the
CLI and MCP server with the plug-in loaded. Its suite runs there too, in the same data sandbox as the core's: it
extends the sandbox through the `chatlmp.sandbox` entry-point group (the directories it writes, the stores it keeps)
and loads `chatlmp.testing.pytest_plugin` from its top-level `conftest.py`, which brings the overlay, the leak guard and
the shared fixtures ([testing.md](testing.md#plug-in-packages-tests)). To check the core with the plug-in installed,
run the core's `tests/` from the package's environment as well (give the package the core's `dev` dependency group). A
case provider with no network declares `kind = "market"`, so the agent contract's tests check that every network
command refuses it.

For the UI, the package keeps its UI extension in a directory of its own and a `scripts/dev` of its own that sets two
variables and runs the core's:

```sh
#!/usr/bin/env bash
# the plug-in package's scripts/dev: the core's dev servers, with this package's environment and UI extension
set -euo pipefail
PKG="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export CHATLMP_PROJECT="$PKG"                 # the uv project whose environment runs the API
export CHATLMP_UI_EXT="$PKG/frontend-ext"     # the UI extension to load
exec "$PKG/../chatlmp/scripts/dev" "$@"       # the core's checkout
```

The core's `scripts/dev` then runs the API from that project's environment (with `CHATLMP_RELOAD=1` it also reloads on
edits under the project's `src/`) and the UI from the core's `frontend/`, with the extension loaded. The package's
browser checks join the smoke test through `CHATLMP_E2E_EXT` ([UI extensions](#ui-extensions)).

## Add a theme

Themes live in `frontend/src/themes/themes.ts`: interface tokens (`ui`), basemap colours (`base`), the
voltage-class palette (`volt`) and the analysis ramps (`grid`: loading, voltage, price, sensitivity, flow
particles, outages, highlights) per light and dark mode. Labels need glyph PBFs for the theme's font
stacks in `frontend/public/fonts/` (copied from the North America Grid build; ranges outside the copied
Latin sets fall back to an empty glyph file).
