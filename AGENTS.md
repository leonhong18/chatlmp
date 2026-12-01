# Project agent memory

Chat LMP: a local-first power-flow studio (FastAPI + NumPy/SciPy/HiGHS backend, Vite + MapLibre
frontend). Start with `README.md`; `docs/extending.md` covers adding cases, tools and lab experiments. One `chatlmp`
namespace over workspace components (docs/architecture.md "Components"; `uv sync` installs the Python ones, editable): solver
`packages/solver/` ← agent layer `packages/agent/` (`chatlmp.agent`) ← server `packages/server/` (`chatlmp.api`,
`chatlmp.tools`) ← UI `frontend/`; short module paths below sit under a component's `src/chatlmp/`.

- Run: `scripts/dev` (the core alone; API 127.0.0.1:8770, UI 127.0.0.1:5180; `CHATLMP_RELOAD=1` for backend reload).
  Tests: `uv run pytest` (the core's suite, `tests/`: unit, reference, API and agent, about 10 min on a busy machine;
  `-m 'not slow'` for a quicker loop). Each test module is one component's (`tests/components.py`): `uv run pytest tests
  --component solver` (repeatable) runs one; the layer, declared-dependency and namespace checks are
  `tests/test_suite_hygiene.py`. Browser smoke: `uv run pytest -m e2e` or `uv run python tests/e2e/smoke.py` with `scripts/dev`
  running on a sandbox (`tests/e2e/sandbox.py make`; the smoke refuses servers on shared data and fails on any
  write there: docs/testing.md "The e2e sandbox"; every page in all six theme × mode combinations; `--quick` for
  one). Screenshots land in the git-ignored `.smoke-output/`; `--refresh-docs` (or
  `CHATLMP_SMOKE_REFRESH_DOCS=1`) writes the committed set to `docs/screenshots/` as WebP instead
  (`tests/test_docs_images.py` checks every Markdown reference resolves and flags anything unreferenced).
  Frontend: `npm --prefix frontend run typecheck`; its unit tests `npm --prefix frontend run test:unit` (`frontend/unit/`,
  Vite's module runner over a minimal DOM, `fetch` mocked: no browser; `tests/test_ui_unit.py` runs them in the suite).
- `tests/conftest.py` sandboxes the whole suite (docs/testing.md): a per-session overlay as `CHATLMP_DATA`, set
  before any `chatlmp` import (paths bind at import, so a test's `setenv` cannot redirect them), and a leak guard
  that fails the session if the real data directory changed. Keep scratch clones of the data out of `$TMPDIR`:
  macOS's nightly dirhelper sweep deletes them (clones keep their source's old dates), so the overlay is in
  `.test-sandbox/`. Subprocesses take the `env` fixture. Never bypass it, and never run a case's build or rebuild
  command (a plug-in's rebuild hooks included) against a real data directory: a mock that fails to apply then rebuilds
  the real cases in place. The machinery is `chatlmp.testing` (a plug-in adds its overlay rows and stores as a
  `SandboxExtension`, entry point `chatlmp.sandbox`). A plug-in package runs its own suite from its own project on the
  same sandbox (docs/testing.md "Plug-in packages' tests"); no file under `tests/` may import a plug-in's modules or
  need one by marker (`tests/test_suite_hygiene.py`): a core test that needs a plug-in goes in that plug-in's suite.
- Data never goes in git: cases, caches and the basemap live in `$CHATLMP_DATA` (default: the user data
  directory; layout and every variable in docs/architecture.md). `scripts/fetch_cases.py` and
  `scripts/extract_basemap.sh` rebuild them; the basemap source (`$CHATLMP_BASEMAP_SOURCE`) is read-only.
- Plug-ins (`packages/solver/src/chatlmp/plugins.py`, docs/extending.md "Plug-ins"): a package adds cases, tools,
  commands, routes, inputs, lab rows, hourly inputs and the rest as the fields of a `Plugin`, registered through the
  `chatlmp.plugins` entry point, never by a core import of its modules: no core module imports a plug-in
  (`tests/test_suite_hygiene.py`). The root project installs the core alone; a plug-in package is developed beside it as
  its own uv project (the core an editable path dependency), whose own `scripts/dev` sets `CHATLMP_PROJECT` and
  `CHATLMP_UI_EXT` and calls the core's. Registries apply plug-ins on first use and refuse a second owner of any id,
  naming both (an id belongs to the code that registers it, `plugins.owner(plugins.caller())`, even mid-discovery);
  `CHATLMP_PLUGINS=` (empty) loads none, the core alone. Plug-in loading stays in subprocesses in tests
  (`tests/test_plugins.py`, `tests/fixtures/plugins`). An input (`inputs.Need`) names its own package's guide (`guide=`, required): the core's page is docs/data.md, never a
  plug-in's (`tests/test_core_inputs.py`).
- Docs start at `docs/index.md` (guide in `docs/guide/`, `docs/architecture.md`). `docs/reference/` is generated:
  run `uv run python scripts/gen_reference.py` after changing an op, a flag, a field description or an endpoint
  (`tests/test_docs_reference.py` fails while it is stale). Engine method pages carry an "Engine:" note pointing at
  docs/pypsa.md "The end state"; keep them pointing there, never restating it. `docs/` also builds into a static
  site (`mkdocs.yml`, docs/docs-site.md): `docs/examples` is a symlink to `examples/` so guide pages can link into
  it, but a link to a file outside `docs/` that cannot be symlinked in at a matching depth (the README, whose own
  links assume it sits at the repo root) has to stay plain text instead of a Markdown link, or the strict build
  breaks. `uv sync --group docs` installs the tooling; `tests/test_docs_site.py` pins the strict build.
- Session defaults for shortcuts come from `docs/approximations.json`; re-run
  `uv run python -m chatlmp.lab` after any engine change and commit the regenerated docs.
- Texas2k sharp edges: its 562 transformers have tap 1.0 (classified from the AUX Transformer block,
  `cases/builtin.py`); PowerWorld writes names with unescaped apostrophes; the June-2016 costs are
  placeholders, so fuel-based "studio" costs are the default (`model/costs.py`); wind Pmax is set to
  the case dispatch, with nameplate kept in `case.meta`.
- AC solver contract: reactive limits use PV→PQ switching with back-off, so results do not depend on
  the starting point; tests pin AC to PYPOWER/pandapower and Texas2k to PowerWorld's stored solution.
  Islands stay live only with both generation and load. Stressed Texas2k scenarios (e.g. wind ≥ 98% of
  nameplate) genuinely diverge with limits on: the UI keeps the last solution and says so.
- Voltage controls (docs/voltage-controls.md, `packages/solver/src/chatlmp/controls`): PSS/E tap changers (COD 1) and switched
  shunts (MODSW 1-2) land in `case.meta["controls"]`, and every AC solve of such a case runs the loop around whichever
  engine solves it (`controls.adapter`: one `pf(case, V0, q_start, ybus)` callable per engine; PyPSA's via
  `PypsaEngine.set_positions`, which the session resets after each solve). Each solve starts from the file's positions;
  N-1 holds the base solve's (`Session.held_case`; workers get them as `meta["patch"]["controls"]`).
- DC-OPF is a piecewise-linear LP on purpose: HiGHS's QP path reported the bounded Texas2k QP as
  unbounded. Never use pandapower's PyPSA bridge (it drops impedances); `tests/test_opf.py` builds
  PyPSA directly as the cross-check.
- Case model (docs/pypsa.md): every grid case is a `pypsa.Network` (`cases.load_network`, built only by
  `pypsa_model/build.py`); `Session.net` holds it with edits applied and `Session.case` is its array view, which every
  kernel reads. Engine roles: docs/pypsa.md "The end state", the one statement; point to it, never restate it. The
  kernels solve `dc`/`ac`/`opf`/`scopf` by default (`approx.engine_<op>`; `--engine pypsa`,
  `CHATLMP_ENGINE=kernel|pypsa`); the lab's engine rows (`lab/engine.py`) and
  `tests/test_pypsa_exact.py` are the accuracy gate, not a speed rule. New analyses run on the view with the edit log
  replayed, never ported onto PyPSA's solvers. PyPSA 1.2's
  LOPF ignores phase shifts, builds Kirchhoff cycles through open branches and fixes any unit with a `p_set`: the OPF
  solve copy corrects all three (`pypsa_model/solve.py`). Its topology and KVL steps are dense at 15,000-branch scale (GBs) and
  its cycle basis follows a set's iteration order (`PYTHONHASHSEED`): `pypsa_model/topology.py` replaces both, LP
  entry for entry (`tests/test_pypsa_speed.py`). A PyPSA OPF can run in a short-lived process (`pypsa_model/isolate.py`,
  opt-in: `CHATLMP_PYPSA_ISOLATE=always|auto`; `never` by default, as it now costs more than it returns). PyPSA
  stays a lazy import (`tests/test_startup.py`), pinned <1.3.
- Frontend: MapLibre v6's worker is set with `setWorkerUrl` from a `?url` import (Vite's prebundle
  breaks the default URL). Map colours come only from `frontend/src/themes/themes.ts`.
- UI shell (`ui/App.tsx`, `store.ts`, `actions.ts`, `styles/app.css`): features plug in instead of editing it. Views and
  tools register (`registerPage`, `registerTool` with `status`; `EmptyState` before a first result), the inspectors take
  `registerInspectorSection`/`Action` (`ui/inspector-registry.ts`), and each view or tool has one title and key, listed
  in the README's "Views and tools" table (`tests/test_ui_names.py`). The Runs page (R) and `chatlmp runs …` read one
  index, `agent/runs.py` (docs/runs.md).
- UI extensions (docs/extending.md "UI extensions"): a plug-in's views, tools, inspectors and case behaviour live in its
  own extension directory, loaded through `CHATLMP_UI_EXT` (several dirs, in order; unset or empty, the core alone, as
  `scripts/dev` starts it). `frontend/src` must never name an extension's ids, payload fields or types:
  route such behaviour through `ext/providers.ts` (case kinds, colour/contour modes, bus values, map providers, legend,
  tooltip, session hooks, panel sections) and augment `@chatlmp/api` from the extension. Ids are claimed (`ext/host.ts`):
  a duplicate stops start-up naming both owners. Landmarks are the shell's: pages render in its `<main>`, every legend
  (a case kind's `Legend` is content only) in `ui/legend-frame.tsx`. Check both builds: `npm --prefix frontend run
  typecheck` with and without extensions (`CHATLMP_UI_EXT=frontend/test-ext/alpha:frontend/test-ext/beta`, as CI
  does), `npm --prefix frontend run test:ext` and `test:unit` (`frontend/unit/`, a minimal DOM, which a plug-in's own
  UI probes reuse).
- Inspector edits and the edit list (`ui/inspector-edits.tsx`, `ui/edit-list.tsx`, `packages/solver/src/chatlmp/edit_list.py`): a UI
  change sends an existing op with absolute values (a percent pick becomes MW or MVA first), so Copy as CLI replays it
  (`agent/reproduce.py` writes it; `tests/test_edit_list.py` runs the copied command). Each applied op records `Edit.target` and `Edit.values`
  ([before, after, case]); the list's remove and put back is `Session.rewrite` (`PUT …/edits` with the history
  `version`: all or nothing, 409 once the session moved on). A new editable attribute needs a reader in
  `edit_list.read` and, if the network payload carries it, a column in `edit_list.patch`. The Build tool (Z,
  `tools/build.tsx`, `ui/edit-forms.tsx`; docs/flexibility.md "The Build tool") sends the flex ops the same way; a new
  line's or transformer's defaults come from the public `model/typical.py` (a case may pass its own as
  `meta["line_params"]`), never from a plug-in's case builder. A reply that adds or removes elements makes `applyEdit` fetch the
  network before taking its result, and the selection and the Δ baseline follow their elements by `key`.
  Every API reader and step holds `s.lock` (a step and its reply in one hold, so `patch` spans only its own step); a
  refused rewrite restores both versions, the results and the jobs. A loaded cost table is the `cost_model` op's
  `costs` (unit name → gencost row, in `WorkingState.cost_tables`): never write session state into `case.meta`,
  which every session on the case shares.
- CI (docs/ci.md, `.github/workflows/`): pytest on Linux and macOS with only the public test cases, so a test that
  reads any other data must skip with the reason when it is missing (reproduce with the empty-data commands there).
  CI never downloads market data (an operator's terms may cap a report's downloads, docs/ci.md "Data"; the workflows
  block their hosts); pin new actions to a commit SHA.
- Parallel worktrees: `CHATLMP_API_PORT`/`CHATLMP_UI_PORT` move `scripts/dev`, and
  `CHATLMP_UI_URL` points the e2e smoke test at it (keep it on 127.0.0.1 or localhost).
- API guard (docs/security.md, `api/guard.py`): a non-loopback Host is refused everywhere, a foreign Origin on every
  non-GET request and WebSocket; `CHATLMP_ALLOWED_ORIGINS` adds origins. Tests use
  `TestClient(app, base_url="http://127.0.0.1")` (its default host `testserver` is refused); session ids are random.
- `tests/e2e/run_sharded.sh <n>` splits the full smoke test into independent segments, each its own browser(s)
  and its own dev server (own ports, own sandbox made by `tests/e2e/sandbox.py make`), and merges `smoke.json`
  (`tests/e2e/smoke.py`'s own docstring and `--shard`/`--merge`/`--plan` flags have the mechanics). Segments and
  steps are a registry (docs/testing.md "Smoke segments"): each step has a data gate (skipped, never failed, when
  absent) and its own checks, each segment a weight and a worker need that size the shard's `CHATLMP_WORKERS`. A
  plug-in's steps live in its own smoke extension, loaded through `CHATLMP_E2E_EXT` (several, in order; unset or empty:
  the core alone): the core harness never names a plug-in's case, tool or page, so a new one goes in its extension.
- Islanding outages and offers have one rule each. `contingency.split_after` decides what an islanding outage leaves
  (as `topology()` would: a part stays live with both generation and load, under its own reference; the rest goes
  dead) and `is_bridge` whether a branch really islands (a near-zero reactance passes the 1e-6 tolerance without
  being one); the N-1 screen, SCOPF rows, N-1-1 and `scopf_full` all use them. The dispatch LPs over a case's gencost
  (OPF, PTDF-form OPF, SCOPF, both engines, and the marginal-unit report) take their offer pieces from
  `model.costs.offer_curves` (identical offers tie-broken by case row; pass the units' gencost rows, so a piecewise-linear
  row is offered as its own pieces, and size an LP's columns by `offer_pieces`): never build those slopes by hand, or warm/cold
  and kernel/PyPSA dispatch diverge on tied units.
- N-1 is full AC by default everywhere (Top 25 is only a labelled fast screen). The UI runs it as a background
  `N1Job` (`engine/contingency.py`, `.../contingency/jobs`): DC screen, then AC chunks fed worst-DC-outage first
  to a spawn-context process pool (`engine/parallel.py`, `CHATLMP_WORKERS`; inside a macOS agent sandbox no process
  pool can start, so its tasks run on one in-process thread and `provenance.pool` says so); an edit cancels it. AC solves
  use a pre-ordered Jacobian LU (`ACOptions.ordered_lu`, exact; measured by the lab's `n1_large` experiment in
  `lab/experiments.py`). macOS ships bash 3.2, so shell scripts avoid `wait -n`.
- OSM region builder (docs/osm-region.md; `packages/solver/src/chatlmp/osm_region`): `build_network(Extract, RegionConfig, Hooks)` is the one
  pipeline from OSM ways to a bus-branch network; a market's differences are its config (`cuts`, radii, labels, `params`) and
  hooks, never a branch in the core, and the core names no market or private source (`tests/test_osm_region.py`). Keys and
  results follow OSM ids, never row order (`tests/test_osm_region_order.py`). A market's builder is its client: hold a
  change there to that builder's rebuild, diffed against the code before it.
- Model import (docs/import.md): "Open case…" uploads land in `$CHATLMP_DATA/uploads/<id>/` (case id `upload-<id>`),
  never in git, and are re-imported from their files by `importers/build.build_case`; `cases.get_provider` finds an
  upload by id so N-1 pool workers can load it, then apply the parent's row indices: an importer must give the same
  rows in every process, so never let a set of strings set row order (hash seed; `tests/test_import_cgmes.py` checks
  under several seeds). A grid operator's own models are restricted (CEII: ERCOT's SSWG, NOM and CRR cases, for
  instance): never fetch, commit or test with one; develop on the public test files `scripts/fetch_test_models.py`
  downloads. The published Texas2k RAW and .m differ in printed digits, so the RAW importer's exactness test is the full-precision round trip (`importers/psse_write.py`).
  A PyPSA upload (netCDF or CSV folder, `importers/pypsa_net.py`) is its own Network: the upload provider's `network()`
  hands it to the registry instead of rebuilding it from the arrays; a network's metadata never sets the session-only
  `case.meta` keys (`pypsa_model.meta.RUNTIME`, the pool workers' `patch`). `cases export --to pypsa`
  (`pypsa_model/export.py`) writes it stamped with its fingerprint: an unchanged export opens bit-identical, an edited
  or foreign one is normalised and every approximation is in the import report. Uploads are expanded once and
  atomically (`importers/build.built_dir`), because N-1 pool workers re-import an upload by id all at once; never
  rebuild a shared folder in place. Only `pypsa_model/`, `importers/pypsa_net.py` and `agent/commands/pypsa.py` may
  import `pypsa` (a test holds it). A load without coordinates computes a schematic layout on every call
  (`placement.place` → `model/layout.schematic_layout`), so those same concurrent loads, and threads within one
  API process, race on its on-disk cache: write it to a uniquely-named temp file in `CACHE_DIR`
  (`tempfile.mkstemp`, never a name derived only from the pid — two threads in one process share a pid) then
  `os.replace` into place, and treat a read that fails to parse as a miss to recompute, never an error — the
  pattern any new on-disk cache under concurrent load should follow.
- Agent interface (docs/agents.md): `uv run chatlmp …` (CLI) and `chatlmp mcp` (MCP, stdio) are one registry,
  `packages/agent/src/chatlmp/agent/ops.py`; a new command is an `Op` there and gets its CLI flags, MCP tool and schemas for free.
  The product name lives only in `packages/solver/src/chatlmp/brand.py` (the root `pyproject.toml` declares the console
  scripts literally, held equal to `brand.py`/`legacy.py` by `tests/test_agent_packaging.py`; `uv sync` after a rename);
  the earlier name's deprecated fallbacks (`GRID_STUDIO_*` variables, the `gridstudio` command and
  settings directory) live in `packages/solver/src/chatlmp/legacy.py` and the files its docstring names until 0.2.0, and
  `tests/test_legacy_names.py` fails on the earlier name outside its allowlist. Results are cached by a run hash that includes a hash of the engine source, so any code edit misses
  the cache; tests point `CHATLMP_AGENT_DATA` at a temp dir. Artefacts of `upload-*` cases stay under the upload
  (`base/store.root_for`), and frames keep full precision (rounded only when shown) so tune and `sens fd` work.
  `tests/test_agent_contract.py` holds every op to the output contract (docs/agents.md, "Conformance"): give a new op
  examples and `next` (a targeted one also an output model and a market-case refusal), and mark a cancelled frame
  `partial` so it is never cached as the answer. A new op that writes anything beyond its result sets
  `side_effects=True` (no sweep or tune runs it), one that reads data outside the case gives `hash_extra`, and a case
  provider whose files can be rebuilt gives `sources()` (a long-lived MCP server reloads it when they change).
  The `hardening` suites (docs/testing.md, "The agent hardening suites") hold the same contract with real CLI and MCP
  processes at once, runners SIGKILLed at named points (`base/testhooks.py`, test-only `CHATLMP_TEST_HOOKS`: give a
  new agent write path a point), the same request across processes, and a seeded fuzz of every op's flags (a new op is
  fuzzed once it registers; an input model must forbid unknown fields, `ops.Input`). `chatlmp mcp` lists only `mcp.CORE` plus a generic `run` tool (`--all-tools` for every op; every op stays
  callable by name): add an op to `CORE` only if the guide's first-contact path needs it, since `tests/test_agent_mcp.py`
  holds the default list under 40 KB. Several calls run at once (an MCP thread each, parallel CLI processes): a
  store file is written with `store.atomic_write` and any read-modify-write holds `store.locked(folder)`; an id is
  checked against `store.RUN_ID`/`SNAPSHOT_ID` before it names a path (`tests/test_agent_store.py`). Network
  commands require `--case` (or `--snapshot`). The UI and API default is `cases.default_case()`: the first built
  provider marked `reconstructed` (a plug-in may register one), else none, as with the core alone, and then
  nothing opens on its own; Texas2k is a sample and the tests' fixture, never a default (`agent/target.DEFAULT_CASE`
  only reads old stored runs).
- Installing and connecting an agent without reading the repo (docs/agents.md "Quick start" and "Connect your
  agent"): `uv tool install --from <repo> chatlmp` / `uvx --from <repo> chatlmp …` work from a checkout
  without reading it; MCP config for six clients lives in that section, each snippet written to its client's
  documented layout (the opencode one not re-checked against its docs for this release; the page says so) and parsed
  by `tests/test_agent_packaging.py`, which also holds the brand.py-is-the-only-
  rename-point check (`ops.register` rebrands every op's `examples`/`next` centrally, so a rename does not
  leak into the 200+ help/next strings written by hand across `agent/commands/`). `skills/chatlmp/SKILL.md`
  and `examples/agent-prompts/` are the no-MCP path (a skill or a copy-paste prompt), and `examples/` itself is
  a link into the solver's `chatlmp.bundled` (with `docs/approximations.json`), which its wheel ships, so an installed
  tool resolves its spec paths with no checkout nearby; update all four together when the command map changes.
- Agent benchmark (docs/agent-bench.md): `scripts/agent_bench.py` runs real `claude -p` / `codex exec` subjects (it
  bills; a full round is a few dollars) on `bench/tasks.yaml`, each inside its runtime's OS sandbox, proved before
  every round; never run a subject unsandboxed or with permissions skipped. Agents read help from outside the repo:
  put an inline example beside any `examples/` file or docs pointer, and never write to `/tmp` (sandbox-denied).
- SCOPF (docs/scopf.md; `engine/scopf.py`, OPF tool's security-constrained mode, agent op `scopf`): constraint
  generation over exact OTDF rows; `certified` means nothing outside the LP is violated. One loop grows either LP
  (`engine_scopf`): PyPSA's LOPF (`pypsa_model/scopf.py`), whose rows must read its flow variables (`PostFlows.terms`)
  so the nodal duals stay the LMPs, or the kernel's (rows over the units, LMP = λ − Σμ·SF). Its yardstick is
  `engine/scopf_full.py` (one B-θ network per contingency): only buildable for a few hundred contingencies, so tests
  compare on a rated IEEE 118 and on Texas2k over the contingencies the LP used. Compare LMPs at buses with load or
  generation: identical rows (series elements, equivalent outages) make a bare bus's price non-unique.
- Compare (docs/compare.md; agent op `compare`): two states of one case (snapshot, run, sweep scenario `sw-…/<n>`,
  case) under one solve, matched on each result table's key, never engine internals. The edit-patch format lives only
  in `agent/patch.py`; `--edits-file` (on every target; `inputs.edits_file` in sweep and tune specs) is folded into
  `edits` when read, so jobs and specs store edits, not paths, and a patch applies only to its `apply_to` state. When
  edits follow PyPSA's add/remove API, change `patch.py` and compare's `KEY`/`STATUS` tables (`STATUS` reads the
  presenters' `on` column; PyPSA calls it `active`), nothing else.
- Time series (docs/timeseries.md; `packages/solver/src/chatlmp/timeseries`, tool key J, agent op `timeseries`, jobs `ts-…`):
  one SCOPF per hour on that hour's topology. Inputs come from an `HourlyInputs` provider (`timeseries/provider.py`):
  the core's inputs file (`files.py`; `examples/timeseries/texas2k-day.csv` is synthetic) or a named provider a plug-in
  registers (`Plugin.hourly_inputs`; one may be the default, and may have several data vintages); the run hash takes
  the provider's `hash_key`. No coupling between hours:
  keep saying so in the UI and docs. Warm starts (`scopf.prepare`, seeded rows) must stay exact: the lab's
  `timeseries_warm` compares against cold solves. It monitors 345 kV by default (below it the public models are not N-1
  secure and penalty pockets set λ; `lmp_median` and `penalty_load_share` sit beside λ). Tests run on the bundled file
  (`tests/test_timeseries.py`).
- Transfer capability and hosting (docs/hosting.md; `engine/transfer.py`, `engine/hosting.py`, agent ops `atc` and `hosting`,
  Transfer tool T and Hosting tool X): FCITC streams `scopf.PostFlows` LODF blocks; the hosting screen is exact (pruned by
  |F|, |LODF| ≤ 1 and far-family bounds, not approximated) and is pinned to `fcitc(bus → system)` per bus, which is pinned
  to a brute force (`lab/transfer.brute_fcitc`). Pre-existing violations in the push direction are skipped, never limits.
  Its worker tasks attach the unit-flow matrix from shared memory (`SharedMemory(track=False)`); any script that calls
  it with `parallel=True` needs an `if __name__ == "__main__"` guard (spawn pool).
- Flexible networks (docs/flexibility.md; `pypsa_model/edits.py`, `refs.py`): `add_*`, `remove` and `set` change the
  session's own copy of the case's `pypsa.Network` in place, each recording its exact undo steps; the working state
  stays the operating point and follows elements by name. Integers in edits and in agent results are case rows
  (`gs_row`), never positions, and every result row carries `key` (the name): `base/identity.py` rewrites each frame in
  `ops.evaluate`, so a new command's `branch`/`gen` columns must hold view positions. The API stays positional (the
  UI's protocol) and adds `key`.
  Pool workers replay `case.meta["patch"]["edits"]` (the network ops since the last reset) on their own copy.
## Maintaining this file

Keep this file for knowledge useful to almost every future agent session in this project.
Do not repeat what the codebase already shows; point to the authoritative file or command instead.
Prefer rewriting or pruning existing entries over appending new ones.
When updating this file, preserve this bar for all agents and keep entries concise.
