# Changelog

All notable changes to Chat LMP are documented here. The format loosely follows
[Keep a Changelog](https://keepachangelog.com/en/1.0.0/); versioning follows
[Semantic Versioning](https://semver.org/) once tagged releases begin.

## [Unreleased] - 0.1.0

The first described state of the project: a local-first power-flow studio, built on a `pypsa.Network` case model with
its own NumPy/SciPy/HiGHS kernels solving by default.

### Renamed

- The project, formerly **Grid Studio**, is now **Chat LMP**: the command, the Python package and distribution, the
  MCP server, the agent skill (`skills/chatlmp/`) and the Claude Code plugin are all `chatlmp`, and the
  environment variables take the `CHATLMP_` prefix. Until 0.2.0 the earlier names keep working, deprecated: every
  `GRID_STUDIO_*` variable (environment or settings file) when its `CHATLMP_*` name is unset, the settings file and
  data directory under `gridstudio/` when the `chatlmp/` ones are absent, and the `gridstudio` command (a note on
  stderr). An install (`uv tool install`, say) therefore puts a `gridstudio` executable beside `chatlmp`, so MCP client
  configurations written for the earlier command keep working until 0.2.0 removes it. `chatlmp doctor` lists the
  earlier names a setup still uses; [docs/architecture.md](docs/architecture.md#earlier-names) "Earlier names" has the details.

### Added

- An OpenStreetMap region builder (`chatlmp.osm_region`, [docs/osm-region.md](docs/osm-region.md)): a region config, a read-only GeoPackage or OSM extract source, topology cleaning and typical parameters, to a studio case.
- **Network view** on a geographic one-line (MapLibre), with lines coloured and sized by loading and flow
  animated along their routes, in three themes (Live Wire, Transit, Thermal) each in light and dark mode.
- **Cases**: Texas2k (ACTIVSg2000, 2,007 buses), the IEEE 118/300 test systems, and **Open case…** import of PSS/E
  RAW (v29-35, node-breaker included), CIM/CGMES (2.4.15 and 3.0), MATPOWER, PowerWorld AUX, and PyPSA (netCDF or
  CSV folder) models.
- **Solve**: AC power flow (Newton-Raphson with generator reactive-limit switching) and DC power flow, with
  voltage, angle and LMP contour surfaces; PSS/E tap-changer and switched-shunt controls run automatically when
  a model carries them.
- **Outage**: click-to-trip any line or transformer, with an instant re-solve, an animated flow delta, and
  undo/redo.
- **Edits from the inspector and the edit list**: a branch's rating with one-click derates (100, 90, 80, 50% of the
  case's), its other ratings, impedance and tap; a station's units (trip and start, a capacity derate, dispatch,
  voltage setpoint, Pmin, energy cost) and loads (MW, or a share of the case's). Every change is an op of the CLI's
  vocabulary with absolute values. The edit list (the top bar's Edits button) shows each edit in order with a plain
  label, removes any one on its own (and puts it back), copies the CLI command or MCP call that runs the scenario,
  and saves it as a snapshot; the map marks edited branches and stations. `chatlmp edits` gives worked recipes.
- **Build** (Z): add a unit, a load or a bus at a station, a substation on empty map, or a line or transformer drawn
  between two stations, with typical parameters by kV class and their source; remove any element from its
  inspector. Each change re-solves, pulses on the map, reads the load-weighted LMP, max loading and overloads before
  and after, and says out loud when it cuts load off; added elements are drawn apart, and every change is in the
  edit list, undoable and copied as CLI ([docs/flexibility.md](docs/flexibility.md#the-build-tool)).
- **Transfer**: PTDF between any source and sink, and transfer capability with contingencies (FCITC) in one or
  both directions, with the limiter table and AC confirmation.
- **Hosting**: injection and load-hosting capability at every candidate bus before any N-1 violation, as a
  heatmap, with AC confirmation of the best sites.
- **Contingency**: full AC N-1 over every outage by default (a DC screen first, then AC on a worker pool,
  worst-DC-outage first), run as a cancellable background job with progress and an ETA.
- **OPF**: DC optimal power flow (HiGHS) with LMPs, binding constraints and shadow prices; a
  **security-constrained** mode (SCOPF) that keeps the dispatch within every limit after every N-1 contingency,
  with the five ERCOT ancillary-service products co-optimised, on either the built-in kernel or PyPSA's LOPF.
- **Time series**: an hourly security-constrained dispatch for a full Operating Day, from an hourly inputs file or a
  plug-in's inputs provider, each hour solved on that hour's own topology, with a timeline scrubber over the map.
- **Runs**: a page and CLI/MCP index of every job, sweep, tune and snapshot, each reproducible by the command
  that made it.
- **The approximation lab**: every performance shortcut the engine may take, with its measured error and
  speedup against an exact reference, and whether it is on by default.
- **Flexible networks**: adding, removing and setting buses, branches, generators and loads as ordinary,
  undoable edits on any case.
- **Plug-ins**: a package adds cases, tools, commands, API routes, inputs and lab rows through the `chatlmp.plugins`
  entry point, and views and tools to the UI through `CHATLMP_UI_EXT`, without editing the core
  ([docs/extending.md](docs/extending.md#plug-ins)).
- **Agent interface**: the `chatlmp` CLI and an MCP server (stdio) sharing one command registry — JSON
  Schemas for every command, typed errors with a `fix` line, jobs with ids/progress/cancel/resume, and
  provenance (case, edits, engine fingerprint, cache status) on every result. A bundled skill
  (`skills/chatlmp/SKILL.md`) and copy-paste prompts (`examples/agent-prompts/`) cover agents with no MCP
  client.
- **Sweeps and tuning**: scenario grids (grid, random, Latin hypercube, Monte Carlo) run on a local worker
  pool with Parquet results and DuckDB queries, and an optimiser (`tune`) that fits inputs to a target from real
  solves.
- **Accuracy validation**: the engine is checked against independent references (pandapower, PYPOWER, PyPSA's
  own solvers, and PowerWorld's stored solution on Texas2k) in the test suite, documented in the README's
  "How accurate is it?" and `docs/approximations.md`.
- **Documentation**: a guide (getting started, concepts, a tutorial per tool), a generated reference (CLI, MCP
  tools, HTTP API), and deep-dive docs per subsystem under `docs/`.
- **Market packages** (`markets/`, plug-ins outside the core; a root `uv sync` installs the core alone): the shared
  layer `chatlmp-markets` (the `markets.*` commands, the Markets view, the network build and its checks), one package
  per market for PJM, MISO, SPP, NYISO, CAISO and IESO (each its network cases, its market's dated and cited rules,
  and readers for the files you download from the operator), and ERCOT's case package `chatlmp-market-ercot`. The
  market cases are approximate reconstructions from public data, endorsed by no operator. Their networks are published
  as a separate data release, [2026.12.01](https://github.com/leonhong18/chatlmp/releases/tag/2026.12.01), and
  `chatlmp markets fetch <m>` installs a market's pinned asset ([docs/markets/data.md](docs/markets/data.md)).

### Scope notes

Not yet included: AC OPF and AC security constraints, area interchange, phase-shifter and reactive-flow control
(PSS/E COD 2-3), saved scenarios, and coupling between the time series' hours (ramps, storage, unit commitment).
