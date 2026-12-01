# chatlmp-markets

The shared market method of Chat LMP: what every market package builds on. It loads into the core (`chatlmp`) as the
plug-in `markets`. Its interfaces are listed, and frozen, in `docs/interfaces.md`; the cold-start guide is
`docs/guide/markets.md`.

## Layers

- **`chatlmp`, the core**, is the repository root: solvers, the UI shell, the op registry and the plug-in mechanism.
  It holds no market rules and no market data, and imports nothing from this package.
- **`chatlmp-markets`, this package**, is a member of the repository's uv workspace: code every market uses (the data
  model, parameter tables, timeline, price components, the market registry, the clearing core, the back-cast harness
  with rungs E0 to E2, the generic `markets.*` ops and the Markets view, pass orchestration and external areas, the
  network builds and the network data release).
- **`chatlmp-<market>`, one per market**, holds that market's numbers, file formats, documents and rules. In this
  repository they are `markets/pjm` (`chatlmp-pjm`), `markets/miso` (`chatlmp-miso`), `markets/spp` (`chatlmp-spp`),
  `markets/nyiso` (`chatlmp-nyiso`), `markets/caiso` (`chatlmp-caiso`) and `markets/ieso` (`chatlmp-ieso`), workspace
  members beside this one. `markets/ercot` (`chatlmp-market-ercot`) is a case package, not a market of this layer: it
  depends on the core and on this package (`chatlmp-markets[network]`) and adds the case `ercot-osm`. The placement rule: code
  that a second market needs moves down into this package; one market's values go up into its own.
- **Data comes from your own files.** No automated downloader is part of this package or a dependency of it: each
  market reads the files you download yourself under the ISO's terms (`docs/guide/markets.md`, "Your own files"). No
  module here imports, and no op, input, variable or panel here serves, a downloader
  (`tests/test_guards_boundaries.py`).

Where things are: `src/chatlmp_markets/` (`plugin.py`, `registry.py`, `model/`, `params/`, `timeline/`, `clearing/`
and `losses/`, `backcast/` (with `masked.py`, `commitment.py` and `e2.py`) and `infer/`, `nodes/`, `data.py`,
`commands/` and `api.py`, `externals/`, `research/`, `network/`, `release/`, `files.py`), `frontend-ext/` (the Markets
view, a UI extension of the core) and `tests/` (synthetic per-market price fixtures: `tests/fixtures/schemas.py`).

The clearing core (`clearing/problem.py` docstring) reuses the core's HiGHS runner (`chatlmp.engine.opf.highs_instance`,
`run_highs`). Its gates are `tests/test_clearing_two_area.py` (brute force), `tests/test_clearing_ieee118.py` (the core's
`engine/opf.py` LMPs to 1e-6, and the two-area split); `tests/fixtures/ieee118.py` writes the core's DC OPF in the
clearing core's terms and is the place to start when a change moves prices. An exact tie is priced at the incremental
price (`problem.py`, "Solving" step 4), so a toy whose load exactly fills a block reads the next block's price: put a
test's load inside a block unless the tie is the point.

Look-ahead is `clearing/lookahead.py`: `Problem`s of each interval stacked by the same `_Run` pipeline, joined by
ramp, state-of-charge and terminal rows; a one-interval horizon is `Problem.solve`'s LP. Its docstring states exactly how
each binding-interval price and its ramp or SOC rent are derived. Gate: `tests/test_lookahead.py` (brute force in
`tests/fixtures/lookahead_toys.py`).

Reserves are built into the same `Problem` by `clearing/reserves.py` (its docstring is the reference). Its gates:
`tests/test_reserves_ercot.py` (the core's `engine/reserves.py` MCPCs through `tests/fixtures/ercot_reserves.py`),
`test_reserves_cascade.py` and `test_reserves_scenario.py`. To check any reserve price without trusting a dual, use
`tests/fixtures/reserve_toys.py` `probe_value`: a forced 1 MW award's objective change (an optional free MW hides a
negative price).

Runs are `clearing/runs.py` (`Chain` executes `model.Run`s; MW from one run, prices from another) and
`clearing/fast_start.py`; their docstrings are the reference. A pricing run is a transformed `Problem.copy()` solved
with `solve(source=dispatch_solution)`: transforms never mutate the base problem, and a run's market-specific values
(thresholds, penalties, the `offline` flag) are fields the market package passes, never constants here. Gates:
`tests/test_fast_start.py`, `tests/test_runs.py`.

Passes are `clearing/passes.py`: `PassGraph` runs a process's passes on copies of a problem that holds supply and
network only, each pass adding its `Demand` and carrying commitments. A `carry` pass's mode follows its first run
(`integers="free"` keeps the source's units on and may add more; otherwise it fixes them), so write `Carry` only for an
exclusion or to override. Gates: `tests/test_passes.py`, `tests/test_injection_rows.py` (the RDT and NISL brute forces),
`tests/test_externals.py`.

- A market's back-cast plugs in through the `backcast.HourModel` protocol; a market's E0 and E1 reading of its price
  files lives in its ladder's `Rung.config` (`docs/interfaces.md`, "Back-cast harness" and "E0 and E1").
  - A stored row's stamp covers everything the row depends on: derive `engine_sources()` from the import graph and the
    parameter tables (`backcast/stamps.py`, "What a stamp covers"), never hand-list files.
  - A missing or unreadable input is never scored as zero or present: declare it (`E2Hour.missing`; `backcast/e2.py`,
    "Missing inputs") and let the result say so.
- Inference uses one sign convention everywhere (congestion = −Σ SF·μ with μ ≥ 0; loss = −ℓ·energy;
  `infer/panel.py`). Market signs are adapted once, in E0's canonical frame, never inside `infer/`.
- **Generic ops and the Markets view.** A market package gives its data to `markets.*` through `DATA`, a
  `chatlmp_markets.data.MarketData` beside `MARKET`. Every member is optional: a missing one makes the op refuse
  with `unavailable`, naming the member. The view reads the same ops through `POST /api/markets/op/<name>`.
  - Market content goes into its panels as `registerPanelSection` sections (`frontend-ext/README.md`), never as a
    new view or key.
  - `tests/test_ui_marks.py` renders every panel on a result marked invented and fails on one that drops the mark
    (`testing.ui_marks`, `frontend-ext/kit/marks.mjs`; packages run it on their sections): a new panel goes into the
    kit's `PANELS`.
  - The Markets view takes key `6`: the core's views, tools and shell keys own the letters, and a market package gets a
    key of its own only by an exception recorded in `frontend-ext/README.md`.
  - The smoke extension `e2e/smoke_ext.py` opens the Markets view in a browser and checks each panel's content or
    refusal on a sandbox with no market files; how a panel draws a market's own data is not browser-checked yet (also
    typecheck and rendering without a browser: `tests/test_ui_marks.py`, `tests/test_guides_and_labels.py`). Say so
    wherever a panel is described.
  - `tests/test_markets_ops.py` reuses the core's contract checks on `tests/fixtures/markets_world.py`. A new
    `markets.*` op goes into its tables.
  - `tests/test_ui_markets.py` runs the core's frontend typecheck with this extension; see `frontend-ext/README.md`,
    "Checking it".
- **Money is labelled, never converted.** Write it with `model.money(market.currency, ...)` in Python and `money(v, currency)`
  in a panel (`frontend-ext/panels/common.tsx`), so two markets never read as one unit; `tests/test_real_days.py` holds it.
- **What a package adds to a generic op** goes through `MarketData.notes`, `next_steps` and `no_data_reason`
  (`commands/common.py`, `MarketOp`), never by editing the `Op`; a package's own op is a `ReadFirstOp`. Tests:
  `tests/test_markets_ops_hooks.py`.
- **Masked supply and E2.** A market plugs its copper plate in through `backcast.E2Source` and gets an `HourModel`
  (`backcast.E2Model`; `docs/interfaces.md`, "Masked-supply back-cast"). The "Never" below about masked codes is held by
  the shape of `masked.py`: keep every masked record free of unit and location fields, and placement code-blind.
  `InferenceOptions.penalty_capacity` is tuned on synthetic cases only; re-check it on real data.
- **Mitigation is for forward what-ifs only:** `clearing/mitigation.py` refuses a replay, because replays read
  published prices. Its thresholds and caps are inputs from the market package. `backcast/fundamental.py` is a
  model for markets with no public offers: its price is always labelled inferred, and an unlabelled input is inferred.
- `network/` calibrates a sliced OSM case to a market's published outputs (`network/calibrate.py`'s docstring) and
  `research/` is the per-element record framework (`docs/research.md`). Each takes everything market-specific as data;
  the conductor catalogue stays with its owner and is passed by path. Tests: `tests/test_research_records.py`.
- `network/east*.py`, `assign.py`, `slices.py` and `gate.py` build the Eastern Interconnection core
  (`network/east_build.py`'s docstring is the usage note): the OSM core, the evidence resolver (first tier that answers;
  polygons are priors, never a boundary; every decision keeps its evidence), the ties, the per-market slices with DC
  reduced rings, and the gate. It runs from an inputs YAML naming public sources only, writes outside the repository,
  and nothing derived from OSM goes in git. Its GeoPackage needs columns a plain OSM export lacks (`ref_eia` on
  `power_plant`, `country` on the substation layers), and no tool here writes one: `docs/guide/markets.md`,
  "Installing and pointing at data".
- `network/west/` builds the Western OSM core (`python -m chatlmp_markets.network.west build`; `network/west/build.py`'s
  docstring): BA assignment (the Western evidence on the shared resolver `network/assign.py`; `nodes.areas.assign` runs
  on it too), ties, the DC links and the slices. Everything it writes is derived from OSM and goes to `--out`, never
  into git.
- `release/` is the network data release: `markets fetch` (downloads an asset pinned in `release/assets.json`, checks
  its sha256 and unpacks it; refused for an asset with no pin; release 2026.12.01 pins all nine) and `markets build`, which runs a build with no enrichment and packs and unpacks it as a release would.
- `nodes/` matches a market's published nodes to physical sites under one auto-accept rule (`nodes/matcher.py`). Each
  market's curation decisions live under `$CHATLMP_MARKETS_CURATION` or its own data root (`nodes/curation.py`).

- **What an agent is told.** `docs/guide/markets.md` is the cold-start guide (`chatlmp markets guide` prints it from an
  installed package; `--market <id>` prints that market's own facts and its package's guide first, and
  `--authoring` the plug-in author's part: `commands/guide.py`). Every op's `--help` carries the relevant notes
  (`commands/common.py` `NOTE`), and `tests/test_agent_docs.py` holds them. Agents read help from outside the repository:
  put an inline example beside any file pointer.
  - Agents cut results with `head -c` and filter help with `grep`, so anything at the tail goes unread: `READ_FIRST` puts
    `synthetic`, `ok`, `reasons`, `issues`, `notes` and `market_notes` ahead of the arrays, and op help puts key facts before
    the shared paragraph (`MarketOp.summary`). `tests/test_agent_surface.py` measures field order, on every op.
  - **Pass, fail, not checked.** `ok` is three-valued: `None` when nothing was enforced (`Scoreboard.ok` with no bar,
    `E1Report.ok` when the congestion check had nothing to test, `markets.backcast` on such a rung), never `True`. A
    new check reports None when it had nothing to test and fails when it has too little; `tests/test_verdicts.py`
    holds each case (docs/interfaces.md, "Changes").
  - A world of invented data writes `SYNTHETIC` at the archive's root (`MarketData.synthetic_mark`):
    `provenance.synthetic` is on every op, and a marked result leads with it. The Markets view shows it too: every panel's
    `Answered` puts the result's `synthetic`, `issues` and `market_notes` above its content (`panels/common.tsx` `Marks`),
    and `InventedData` (`markets.tsx`) puts a banner above every panel for a marked market; `tests/test_guides_and_labels.py`
    renders both through `tests/fixtures/ui_render.mjs` (the core's Vite plugin, no browser).
  - Components and signs: posted columns map once to the canonical frame. The reference is per area and per run. The time
    base is the UTC interval end. Each market states its offer-disclosure lag (`MarketData.offer_disclosure`).
  - Masked offers are never attributed to units. Each result names its sources' terms code in `provenance.terms`,
    as the package's `MarketData.terms(what, sources)` states them (empty when it states none).
  - The network is reconstructed from OpenStreetMap and published outputs; the real model is CEII and must never be
    requested. `provenance.inferred` lists what was inferred; `provenance.basis` is `published` only when it is empty.
- **Hardening** (`-m hardening`): `tests/test_hardening_markets.py` reuses the core's own suites from the workspace's
  checkout through `chatlmp_markets.testing` (the shared test kit for market packages; its docstring is the usage note).
  Every agent write path has a named test-hook point: a new one goes in `tests/test_write_path_hooks.py` and the guide.
  A new `markets.*` op goes in the tables of `tests/test_agent_contract_markets.py`, which holds the agent contract over
  the whole list.

## The interface-freeze rule

What `docs/interfaces.md` lists is frozen: market packages are built against it.
- `tests/frozen_surface.json` pins every exported name and record field, and `tests/test_frozen_surface.py` fails
  when one changes.
- Additive changes update that page and the JSON in the same commit.
- Breaking changes bump `chatlmp_markets.INTERFACE_VERSION`, are logged under "Changes" on that page, and wait for the
  maintainers' approval ("Changing a frozen interface").
- Never change a meaning under an unchanged name.
- **Interface version 2** is additive over v1; `tests/frozen_surface.json` keeps the v1 surface and pins `Literal`
  values, and `tests/test_interface_v2.py` holds the current surface to it. **Versions 3 to 5** add to that surface but
  change meanings and tighten checks (in version 5 the network builds read public inputs only); the newest version's
  list heads "Changes" in `docs/interfaces.md`. Changes made in parallel do not each bump it; the change that joins
  them bumps it once. Code that reads a v2-widened field must handle the new values: `tests/test_reserves_interface_v2.py`
  and `tests/test_markets_ops_v2.py` hold those readers. `docs/interface-gaps.md` is the register of the market
  packages' gaps: what v2 implemented, the breaking proposals (B1 to B3, awaiting the maintainers), and each market's
  migration. A new gap from a market package goes there first.
- To check v1 callers after an interface change, run each market package's own suite against this checkout and
  compare with the previous version.

## Running it

- From the repository root: `uv sync --package chatlmp-markets`, then
  `uv run --package chatlmp-markets pytest markets/common/tests`. The UI typecheck tests skip until the core's
  frontend is installed (`npm --prefix frontend ci`), so state a count as passed and skipped together, with whether
  that was done.
- `uv run python -m chatlmp_markets.params validate <dir>` checks a market's parameter CSVs.
- **Every `chatlmp` command runs sandboxed.** Set `CHATLMP_SETTINGS=` (empty: the per-user settings file is not read)
  and point `CHATLMP_DATA` and `CHATLMP_AGENT_DATA` (and any market's archive or curation variable) at folders under
  `markets/common/sandbox/` (git-ignored). For example, from `markets/common/`:

  ```sh
  CHATLMP_SETTINGS= CHATLMP_DATA=$PWD/sandbox/data CHATLMP_AGENT_DATA=$PWD/sandbox/agent \
    CHATLMP_PLUGINS=chatlmp_markets.plugin uv run chatlmp doctor
  ```

  `tests/conftest.py` does this for the tests, on top of the core's session sandbox and leak guard (`chatlmp.testing`;
  it imports the hooks by name, since it is not a top-level conftest), and passes the variables explicitly to every
  subprocess (`sandbox_env`). Never run a bare `chatlmp` command: it reads the settings file and writes the shared data.
  Importing `chatlmp.testing.pytest_plugin` bare starts that overlay too: it clones the real data folder.
- This package depends on no market package: tests that compare with a market's arithmetic use synthetic fixtures of
  that market's shape (`tests/fixtures/ercot_reserves.py`, for ERCOT's reserve clearing).
- This package does not register the `market` session kind: another plug-in may own it, and the core refuses two
  owners of one kind.

## Data and terms boundaries

- **Public sources only.** No logins, no registrations, no keys the project obtains.
- **No CEII.** The network is reconstructed from OpenStreetMap and published market outputs. The real network model
  is CEII: never request it, use it or describe how to get it.
- **Terms gate everything.**
  - Each source's terms travel as a terms code into every result's `provenance.terms` (`MarketData.terms`).
  - Nothing here fetches: a person downloads each ISO's files by hand, under its terms, and the market reads them.
  - Raw rows from a source whose redistribution is `none` never leave the machine.
  - Whether an ISO's terms allow a use belongs to the person running the tool. An agent never decides it.
- **Reverse engineering means only** inferring network parameters (shift factors, loss factors, limits) from
  published outputs.

## Never

- Commit market data: no real files, extracts or fixtures copied from them, under any market's terms. Tests use
  synthetic fixtures in the exact file formats.
- Request, store or reason from CEII.
- Infer the identity or location of the unit behind a masked offer code, in any market. Supply is placed from public
  fleet data and scored against published aggregates.
- Script access to a host whose terms forbid it.
- Bundle or commit an API key.
- Write the shared data folder, a market's files or curation folder outside a sandbox, or the per-user settings file.

## Maintaining this file

Keep this file for knowledge useful to almost every future agent session in this package.
Do not repeat what the codebase already shows; point to the authoritative file or command instead.
Prefer rewriting or pruning existing entries over appending new ones.
When updating this file, preserve this bar for all agents and keep entries concise.
