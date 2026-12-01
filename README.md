# Chat LMP

**A local-first power-flow studio.** It does steady-state network analysis (AC and DC power flow, OPF, SCOPF, N-1,
transfer capability and hosting) on the bundled sample grids and on your own models (PSS/E RAW, MATPOWER, CGMES,
PowerWorld AUX or PyPSA). It uses public data only, runs entirely on `127.0.0.1`, and has the visual language of the
[North America Grid map](https://github.com/leonhong18/north-america-grid).

![Texas2k (ACTIVSg2000), Texas A&M's synthetic 2,000-bus grid, AC-solved on the map: lines coloured by loading, with animated flow (Thermal dark)](docs/screenshots/overview-thermal-dark.webp)<br><sub>[© OpenStreetMap contributors, ODbL](https://www.openstreetmap.org/copyright)</sub>

Chat LMP opens a case on a geographic one-line, with lines coloured and sized by loading and flow animated
along their routes. You can solve AC or DC, trip lines, add and remove units, loads, lines and transformers, trace
transfers, map how much generation or load every bus can host, run a **full AC N-1 over every outage**, solve a
DC-OPF for LMPs and run a security-constrained dispatch for **every hour of a day on that hour's topology**, then see
each answer on the map. Every one of those is also a command of the `chatlmp` CLI and a tool of its MCP server, built
for an agent to drive, and the **Runs** page shows what agents ran. The **approximation lab** behind it all keeps
every shortcut honest.

[Quick start](#quick-start) · [Tour](#a-tour) · [Use it from an agent](#use-it-from-an-agent) ·
[How accurate is it?](#how-accurate-is-it) · [Speed](#speed) · [Markets](#markets) · [Development](#development) ·
[Data and licences](#data-and-licences) · [Docs](#documentation)

## Quick start

Trying it needs nothing but a checkout, [uv](https://docs.astral.sh/uv/) and Node.js (developed on Node 22) on macOS or
Linux: no data of your own and no accounts. uv brings Python 3.13, the version every package requires (3.13 or later)
and CI tests. From the checkout's root:

```
scripts/dev                 # API on 127.0.0.1:8770, UI on 127.0.0.1:5180
```

Then open http://127.0.0.1:5180 in a browser.

The first run installs the Python and Node dependencies (`uv sync`, `npm install`) and fetches the public test cases
(Texas2k, IEEE 118 and IEEE 300, about 7 MB) into the data directory: `$CHATLMP_DATA`, else the platform's user
data directory (`~/Library/Application Support/chatlmp` on macOS, `~/.local/share/chatlmp` on Linux). Data never
goes into git; see [docs/data.md](docs/data.md). Nothing opens on its own: a first visit shows a welcome view that
lists the sample cases, ready to solve, with **Open case…** for your own model and quick actions.
Press `?` for every keyboard shortcut and `/` to find a substation, branch, case or command. Without a basemap the map
draws on a plain background ([basemap](docs/data.md#basemap)).

The same from the CLI, no server needed:

```
uv run python scripts/fetch_cases.py                     # the public test cases (scripts/dev does this too)
uv run chatlmp doctor --no-ui                         # data directory, cases, plug-ins, and any optional input missing
uv run chatlmp ac --case texas2k --format table        # AC power flow on Texas2k
uv run chatlmp ac --case texas2k --edit "branch_status branch=2839 on=false" --format table   # one line out
uv run chatlmp cases import tests/fixtures/psse/v33_controls.raw   # a bundled PSS/E sample, as an uploaded case
```

The checkout also bundles small models to open with **Open case…** or `chatlmp cases import`: PSS/E RAW samples
(`tests/fixtures/psse/`), a tiny CGMES model (`tests/fixtures/cgmes/`) and two PyPSA example networks
(`tests/fixtures/pypsa/`). `uv run python scripts/fetch_test_models.py` fetches more public test models (PSS/E, CGMES,
PyPSA's SciGrid-DE). Then take the **[ten-minute tutorial on Texas2k](docs/guide/texas2k-tutorial.md)**: solve, an
outage, an edit that removes one line and adds another, and the same from the CLI and over MCP.

**Plug-ins.** Everything in this README is the core, and it runs on the sample cases and your own models. A plug-in
package installed beside it can add a market's cases, commands, views and tools through the `chatlmp.plugins` entry
point; `chatlmp doctor` lists the loaded plug-ins and the inputs they still need
([docs/extending.md](docs/extending.md#plug-ins)). The market packages in `markets/` are such plug-ins
([Markets](#markets)).

| Welcome | Keyboard map |
|---|---|
| ![](docs/screenshots/thermal-dark-welcome.webp)<br><sub>[© OpenStreetMap contributors, ODbL](https://www.openstreetmap.org/copyright)</sub> | ![](docs/screenshots/thermal-dark-keys.webp)<br><sub>[© OpenStreetMap contributors, ODbL](https://www.openstreetmap.org/copyright)</sub> |

### Components

One repository and one `chatlmp` import namespace, split into parts that install and test on their own. `uv sync`
installs the Python components, editable, and `scripts/dev` runs them with the UI's dev server.

| Component | Folder | Distribution | What it is | README |
|---|---|---|---|---|
| Solver | `packages/solver/` | `chatlmp-solver` | the case model, the engines, importers, sessions and the approximation lab | [packages/solver](packages/solver/README.md) |
| Agent layer | `packages/agent/` | `chatlmp-agent` | the command registry: the CLI, the MCP server, jobs, runs, sweeps and tuning | [packages/agent](packages/agent/README.md) |
| Server | `packages/server/` | `chatlmp-server` | the HTTP and WebSocket API and the tools' routes | [packages/server](packages/server/README.md) |
| UI | `frontend/` | `chatlmp-ui` | the browser app; its wheel carries the built bundle (`npm --prefix frontend run build` first) | [frontend](frontend/README.md) |
| Docs | `docs/`, `mkdocs.yml` | none (the `docs` dependency group) | this documentation and its static site | [docs](docs/README.md) |
| Product | the repository root | `chatlmp` | the three Python components at one version, the `chatlmp` command, the UI as the `ui` extra | this file |

Imports point one way: solver ← agent layer ← server ← UI (the UI imports nothing: it talks to the server over HTTP).
Installing or testing one component alone: [docs/architecture.md "Components"](docs/architecture.md#components).

### Views and tools

One name and one key for each, used the same way by the view switch, the tool rail, the find box (`/`), the keyboard map
(`?`), the welcome view and this table (`tests/test_ui_names.py` keeps them in step). Every tool panel's header shows the
open case and the tool's state; a tool with nothing to show yet says so in one line, with the action that gets a result.
The shell keeps `A` `D` (solve AC or DC), `F` `K` `V` (flow, line colouring, contour), `Y` `M` (theme, mode), and `0` `[` `]`; the top bar's Edits button opens the edit list (every change, each removable).

| Name | Key | Kind | What it shows |
|---|---|---|---|
| **Network** | `N` | view | the map of the open case, with the tools below |
| **Runs** | `R` | view | what agents and people ran (jobs, sweeps, tunes, snapshots), opened back on the map |
| **Solve** | `S` | tool | AC or DC power flow, contours and the scenario |
| **Outage** | `O` | tool | lines opened and closed, and where the flow went |
| **Build** | `Z` | tool | units, loads, buses, lines and transformers added or removed on the map, and what each change did |
| **Transfer** | `T` | tool | PTDF and the transfer capability with contingencies (FCITC) |
| **Hosting** | `X` | tool | injection capability and load hosting at every bus |
| **Contingency** | `C` | tool | full AC N-1, ranked |
| **OPF** | `P` | tool | DC-OPF LMPs and the security-constrained dispatch |
| **Time series** | `J` | tool | a security-constrained dispatch for every hour of a day |
| **Lab** | `L` | tool | every shortcut the engine may take, its error and speedup |

## A tour

### Cases

| Case | What it is | Size |
|---|---|---|
| **Texas2k** (ACTIVSg2000) | A sample: Texas A&M's synthetic grid on the ERCOT footprint, with full AC data and substation coordinates, so it draws on the map. Synthetic: it does not represent the real grid. | 2,007 buses, 3,043 branches |
| **IEEE 118 / 300** | MATPOWER's test systems, kept for verification, on a schematic layout | 118 / 300 buses |
| **Your own model** (Open case…) | A PSS/E RAW (v29-35, node-breaker included) with its `.con`/`.mon`/`.sub`, CIM/CGMES 2.4.15 or 3.0 (CIM14 and older are refused), MATPOWER or PowerWorld AUX file, or a PyPSA network (netCDF or CSV folder). DC lines and series FACTS devices come in as fixed injections, with a warning ([docs/import.md](docs/import.md) lists what else is skipped). It opens with an import report, and every tool runs on it. Uploads stay on this machine. | any |

**Open case…** imports the formats grid operators and the commercial tools use. Operators' own models are usually
restricted (CEII in the US), so Chat LMP is built and tested on public ones only. Texas2k's RAW and MATPOWER files agree
to the digits they print, and written out at full precision and read back it gives an identical Ybus and AC solution.
See [docs/import.md](docs/import.md).

| Open case… | Import report | Imported case (AC) |
|---|---|---|
| ![](docs/screenshots/thermal-dark-open-case.webp)<br><sub>[© OpenStreetMap contributors, ODbL](https://www.openstreetmap.org/copyright)</sub> | ![](docs/screenshots/thermal-dark-import-report.webp)<br><sub>[© OpenStreetMap contributors, ODbL](https://www.openstreetmap.org/copyright)</sub> | ![](docs/screenshots/transit-light-imported.webp)<br><sub>[© OpenStreetMap contributors, ODbL](https://www.openstreetmap.org/copyright)</sub> |

### Voltage controls

A PSS/E model says which transformers change taps under load and which shunts switch, and the voltage band each one
holds. AC on such a model runs those controls on whichever engine solves it, the kernel or PyPSA:
- **Devices:** on-load tap changers (COD 1, a local or remote bus) and switched shunts (MODSW 1 discrete, 2
  continuous).
- **The loop:** each device moves until its controlled bus is inside its band, it reaches a limit, or a generator
  holds the bus. Step sizes come from the solved Jacobian, so it settles in a few rounds.
- **Where:** the Solve panel counts the tap steps and shunt switchings; `chatlmp ac --case <case> --full` (or MCP `ac`) lists
  every device's positions and status; `--no-controls`, or the Lab's `ac_controls` toggle, holds them at the file's
  positions. N-1 holds the base solve's positions.

The loop matches pandapower's discrete controllers, and the PyPSA engine matches the kernel, to 1.4e-10 p.u. (the tests hold 1e-8). On
PSS/E's own sample case the controls bring the median |V − PSS/E's solution| from 0.028 to 0.008 p.u. See
[docs/voltage-controls.md](docs/voltage-controls.md).

### Network tools

| Tool (key) | What you get |
|---|---|
| **Solve** (S, then D or A) | DC power flow, or AC Newton-Raphson with generator reactive limits (PV→PQ switching with back-off) and convergence diagnostics. Voltage, angle and LMP contour surfaces. Scenario controls for wind availability, load by area and the cost model. |
| **Outage** (O) | Click any line to open or close it. The network re-solves in milliseconds, the flow change animates, and "Δ since last edit" shows where the flow went. ⌘Z / ⇧⌘Z restore exact states. The inspector derates a line or a unit in one click (80% of its rating), trips units and sets loads, and the edit list (the top bar's Edits button) shows every change, removes any one, and copies the CLI command that runs the scenario. |
| **Build** (Z) | Add a unit, a load or a bus at a station, a substation on empty map, or a line or transformer between two stations (**Connect**, with typical parameters by kV and their source); remove any of them from its inspector. Each change re-solves, pulses on the map, reads the load-weighted LMP and max loading before and after, and says out loud if it cuts load off; added elements are drawn apart, and every change is in the edit list, undoable and copied as CLI ([docs/flexibility.md](docs/flexibility.md#the-build-tool)). |
| **Transfer** (T) | Pick a source and a sink (area or bus) to get a PTDF heat map and the most affected branches, then the **transfer capability with contingencies** (FCITC) one way or both: the limiter table (element, contingency, OTDF, headroom), the most limiting pairs re-solved in AC, and any limiter's post-contingency flows on the map ([docs/hosting.md](docs/hosting.md)). |
| **Hosting** (X) | **Injection capability and load hosting at every bus** (138 kV and up by default) before any N-1 violation, as a heatmap. Click a station for its capability, the element and outage that bind it, and the post-contingency flows with the site at that capability; the best sites are re-solved in AC. 225 sites at 345 kV on Texas2k in 0.5 s ([docs/hosting.md](docs/hosting.md)). |
| **Contingency** (C) | **Full AC N-1 over every outage**, run as a background job. An instant DC screen through LODF comes first, then Newton-Raphson on every outage across a worker pool, worst DC outages first. Results stream into the ranking with a time estimate, a progress bar and Cancel. Top 25 remains as a clearly labelled fast screen. |
| **OPF** (P) | DC optimal power flow (HiGHS): an LMP contour, binding constraints with shadow prices, λ and congestion rent. LMPs are lossless, as in ERCOT. **Security-constrained** mode: the same dispatch kept within every limit after every N-1 (or imported) contingency, with shift factors solved from the topology on each run, the five ERCOT AS products co-optimised (fixed or demand curves), Att. P penalties on what cannot be enforced, and binding (element, contingency) pairs on the map and in the table ([docs/scopf.md](docs/scopf.md)). |
| **Time series** (J) | A security-constrained dispatch for every hour of one or more Operating Days, each on that hour's topology, from an inputs file's load, wind and solar (yours, or the bundled sample day; a plug-in can supply its own hourly inputs). A timeline scrubber steps the map through the hours (LMP contour, flows, binding pairs), with λ, zone prices and supply charts. No coupling between hours ([docs/timeseries.md](docs/timeseries.md)). |
| **Lab** (L) | Every shortcut the engine may take, with its measured error and speedup, and whether it is on. The exact method is one toggle away. |

![Opening a 345 kV line: the DC re-solve lands in milliseconds, flows animate to the new state, and ⌘Z undoes it](docs/screenshots/demo-outage.webp)<br><sub>[© OpenStreetMap contributors, ODbL](https://www.openstreetmap.org/copyright)</sub>

| Solve (voltage contour) | Outage (Δ flow) | Transfer (PTDF) |
|---|---|---|
| ![](docs/screenshots/thermal-dark-solve.webp)<br><sub>[© OpenStreetMap contributors, ODbL](https://www.openstreetmap.org/copyright)</sub> | ![](docs/screenshots/thermal-dark-outage.webp)<br><sub>[© OpenStreetMap contributors, ODbL](https://www.openstreetmap.org/copyright)</sub> | ![](docs/screenshots/transit-light-transfer.webp)<br><sub>[© OpenStreetMap contributors, ODbL](https://www.openstreetmap.org/copyright)</sub> |
| **Contingency (full AC N-1)** | **OPF (LMP contour)** | **Lab** |
| ![](docs/screenshots/livewire-dark-contingency.webp)<br><sub>[© OpenStreetMap contributors, ODbL](https://www.openstreetmap.org/copyright)</sub> | ![](docs/screenshots/transit-light-opf.webp)<br><sub>[© OpenStreetMap contributors, ODbL](https://www.openstreetmap.org/copyright)</sub> | ![](docs/screenshots/livewire-dark-lab.webp)<br><sub>[© OpenStreetMap contributors, ODbL](https://www.openstreetmap.org/copyright)</sub> |

**Full AC N-1.** On Texas2k the sweep covers all 3,043 outages in 4.5 s on 10 workers (the lab's `n1_parallel`
row, measured under load); 149 of them violate a limit in AC, and 12 of those do not solve in AC at all, which a DC
screen cannot see. The ranking is usable at once, because the worst DC outages
are solved first. The panel gives the expected time up front and the time left while it runs. A cancelled run keeps
what it has solved and marks the rest as DC results. Outages are scored on the violations they *cause*, so a base case
that carries violations of its own does not flag every outage that inherits them.

**Security-constrained dispatch.** The OPF tool's second mode keeps the dispatch within every limit after every
N-1 contingency (2,761 × 3,043 pairs on Texas2k in 0.3 s), with the five ERCOT AS products co-optimised. Clicking a
binding (element, contingency) pair draws its post-contingency flows. The same constraint generation also runs on
PyPSA's own LOPF when asked (`--engine pypsa`): one linopy model with the reserves, slacks and generated rows in it,
LMPs in `buses_t.marginal_price`, the same certified optimum (the kernel solves by default:
[docs/pypsa.md](docs/pypsa.md) "The end state"; [docs/scopf.md](docs/scopf.md)).

| Full N-1, every rated branch (Att. P on what cannot be enforced) | 345 kV, AS demand curves, a pair's post-contingency view |
|---|---|
| ![](docs/screenshots/thermal-dark-scopf.webp)<br><sub>[© OpenStreetMap contributors, ODbL](https://www.openstreetmap.org/copyright)</sub> | ![](docs/screenshots/transit-light-scopf-pair.webp)<br><sub>[© OpenStreetMap contributors, ODbL](https://www.openstreetmap.org/copyright)</sub> |

**Hourly time series.** The Time series tool runs a security-constrained dispatch for every hour of a day, each
on that hour's topology (the case and its edits, and an optional outage list), with the hour's load by zone and wind
and solar availability from a CSV or Parquet file (a synthetic Texas2k day ships in `examples/timeseries/`); a plug-in
can provide hourly inputs of its own, though no package in this repository does. Shift factors are solved from each
hour's topology; hours are independent (no ramps, storage or commitment). Warm starts across hours are exact: the
sample day runs 2.7× faster on Texas2k than cold solves, with the same LMPs (0.49 s for the day on the worker pool in
the lab's last run, measured under load; [docs/timeseries.md](docs/timeseries.md)).

**Transfer capability and hosting.** FCITC for any source and sink, in several directions per scan, with an exact
DC limiter table and AC confirmation (Texas2k West ⇄ Coast over 2,761 × 3,043 pairs in 0.18 s, equal to a 28 s
brute force: the lab's `fcitc_brute` row). The Hosting tool answers "how much generation or load can this bus take,
and what congests" for every bus at once: on Texas2k, 225 sites at 345 kV in 0.5 s, each site's capability equal to FCITC run for that bus alone
([docs/hosting.md](docs/hosting.md)).

| Injection capability at 345 kV, Texas2k: a site's limiter and its post-contingency flows | FCITC limiter table, Texas2k |
|---|---|
| ![](docs/screenshots/thermal-dark-hosting-site.webp)<br><sub>[© OpenStreetMap contributors, ODbL](https://www.openstreetmap.org/copyright)</sub> | ![](docs/screenshots/transit-light-transfer-fcitc.webp)<br><sub>[© OpenStreetMap contributors, ODbL](https://www.openstreetmap.org/copyright)</sub> |

### Runs (R)

What agents (and people) ran, as it runs: every job, sweep, tune and snapshot that the `chatlmp` CLI and MCP server
made, with its state, case and live progress, filtered by kind, state and case. A run's detail has the command that runs
it again (the same run id while the engine and the case are unchanged), the same call over MCP, its inputs and provenance, and its results: a sweep's summary and its
top metric against each parameter, a tune's trace and best point, N-1's worst outages. **Open in Network view** stores the
run's network (a job's case and edits, a sweep scenario, a tune's best point) as a snapshot and opens it here with the
edits in the undo history; `chatlmp runs list|show|open` reads the same index ([docs/agents.md](docs/agents.md)). The
welcome view's **Agents** action copies the line that connects Claude Code and opens this page.

| A sweep: its top metric against a parameter (Thermal dark) | The same in Transit light |
|---|---|
| ![](docs/screenshots/thermal-dark-runs.webp) | ![](docs/screenshots/transit-light-runs.webp) |

### The approximation lab

The rule is that a shortcut is the default only if it stays within **0.1%** of the exact method on
the metric that matters, with a **10× or better** speedup. Exact reformulations (same answer to solver
tolerance) are adopted whenever they are faster. `uv run python -m chatlmp.lab` measures 29 shortcuts on the public
cases and writes [docs/approximations.md](docs/approximations.md); the session defaults follow its verdicts. Its last
run (2026-11-30) was measured under load, so its speeds are provisional: the speeds below are the ones its verdicts
rest on, from the run on a quiet machine earlier that day, and its errors are the last run's:
- **The textbook N-1 shortcut fails.** AC-confirming only the DC top 25 misses **83%** of AC-violating
  outages on Texas2k (149 violators, 12 of them unsolvable in AC, which DC cannot see). Full AC is the default
  everywhere, and the exact speedups below make it practical.
- **On (exact):**
  - LODF screening: 86× faster than re-solving.
  - LU reuse per topology: 22×.
  - The worker pool: 9.4× (10 workers).
  - Outages that start from the base reactive-limit state: 2×.
  - Direct HiGHS assembly: 2.5×.
  - Multi-element OTDF by the Woodbury identity over the base LU, against re-factorizing each contingency
    (the sensitivity service's post-contingency rows).
- **Off (measured, failed the rule):**
  - DC in place of AC: 37-104× faster, but up to 37% of a rating off on Texas2k. IEEE 118 and 300 carry no
    ratings, so there the error is a share of the larger of the branch's AC flow and the base MVA: up to 47% and 115%.
  - ERCOT-style |SF| < 1e-4 thresholding: 0.8% off, and slower.
  - Low-rank PTDF: its spectrum is flat.
  - Fast-decoupled load flow: exact, but only 1.2× Newton's speed.

### Themes

Live Wire, Transit and Thermal from the North America Grid map, each in light and dark (Y cycles the theme,
M the mode). Every text colour meets WCAG AA (a contrast of 4.5:1 or more) in all six combinations, and every
control has a visible focus ring.

| | Light | Dark |
|---|---|---|
| Thermal | ![](docs/screenshots/overview-thermal-light.webp)<br><sub>[© OpenStreetMap contributors, ODbL](https://www.openstreetmap.org/copyright)</sub> | ![](docs/screenshots/overview-thermal-dark.webp)<br><sub>[© OpenStreetMap contributors, ODbL](https://www.openstreetmap.org/copyright)</sub> |
| Live Wire | ![](docs/screenshots/overview-livewire-light.webp)<br><sub>[© OpenStreetMap contributors, ODbL](https://www.openstreetmap.org/copyright)</sub> | ![](docs/screenshots/overview-livewire-dark.webp)<br><sub>[© OpenStreetMap contributors, ODbL](https://www.openstreetmap.org/copyright)</sub> |
| Transit | ![](docs/screenshots/overview-transit-light.webp)<br><sub>[© OpenStreetMap contributors, ODbL](https://www.openstreetmap.org/copyright)</sub> | ![](docs/screenshots/overview-transit-dark.webp)<br><sub>[© OpenStreetMap contributors, ODbL](https://www.openstreetmap.org/copyright)</sub> |

Every page, in every theme × mode combination, is captured by `tests/e2e/smoke.py`; the ones worth keeping are
in [docs/screenshots/](docs/screenshots/) (`--refresh-docs` writes there, else a git-ignored `.smoke-output/`).

## Use it from an agent

Everything above is also a command of the `chatlmp` CLI and a tool of its MCP server, built for an agent to
drive: JSON in and out, a JSON Schema for every command (`chatlmp schema opf`), errors with a `fix` line and
meaningful exit codes, runs addressed and cached by the hash of case, edits and inputs, and provenance on every
solve and every job result. Long work (N-1, N-1-1, SCOPF, sweeps, tuning) runs as jobs with ids, progress, cancel
and resume. **Every
network command's evaluation is a real solve of the edited network**: nothing is learned, so shift factors always
follow the topology and impedances in front of them. Plug-in packages add their own commands, and those may rest on
other models than a network solve (sensitivities estimated from market prices, say). A plug-in is a package installed
beside the core (the `uv tool install` below is the core alone; install a plug-in into the same environment to add
it), and `chatlmp doctor` and `chatlmp guide` list the loaded ones and their commands (docs/extending.md "Plug-ins").
The design, the command map and the conventions are in [docs/agents.md](docs/agents.md); three ways to connect,
cheapest first:

**Shell, no server.** Install once, or run straight from the repo without reading it:

```
uv tool install --from /path/to/your/checkout chatlmp   # or: uvx --from /path/to/your/checkout chatlmp …
chatlmp doctor                                         # data dir, cases, workers, versions, and a `fix` if not
chatlmp commands                                       # what it can do
chatlmp opf --case texas2k --edit "branch_rating branch=2947 mva=400"
chatlmp sweep run examples/sweeps/corridor.yaml         # a scenario grid on the worker pool → Parquet
chatlmp tune run examples/tune/first-overload.yaml      # an optimiser over inputs, every step a solve
```

The installed tool reads the same data directory as the checkout, so fetch the sample cases once first
(`uv run python scripts/fetch_cases.py` in the checkout).

**MCP**, for a client that keeps its own session: `claude mcp add chatlmp -- uv run --directory /path/to/your/checkout
chatlmp mcp` connects Claude Code (local only). The server reads its cases from `$CHATLMP_DATA` (else the user data
directory above), so fetch the sample cases there first, and pass another folder with `-e`, as in `claude mcp add -e
CHATLMP_DATA=/path/to/data chatlmp -- uv run --directory /path/to/your/checkout chatlmp mcp`.
[docs/agents.md "Connect your agent"](docs/agents.md#connect-your-agent) has the same for Codex CLI, Gemini CLI,
Cursor, opencode and pi.

**A skill or a prompt**, for an agent that reads its own instructions: drop
[skills/chatlmp/SKILL.md](skills/chatlmp/SKILL.md) into any agent's skills directory (when to use it, the
guide and worked recipes), or copy one of [examples/agent-prompts/](examples/agent-prompts/) straight into a chat.

**A worked example: sweep a corridor's rating and report where prices move.** The base-case Texas2k OPF binds on one
line, Houston 2 – Houston 12 345 kV (branch 2947, 681 MVA). An agent asked "what is that corridor worth, and to
whom?" writes [examples/sweeps/corridor.yaml](examples/sweeps/corridor.yaml): the rating from 340 to 1,020 MVA ×
West load from 95% to 110%, a DC-OPF per scenario, with every bus LMP recorded. Then it runs:

```
uv run chatlmp sweep run examples/sweeps/corridor.yaml   # 20 OPF scenarios; prints the run id
uv run chatlmp sweep summarize <run>          # spread, slopes and R², the buses that move most
uv run chatlmp sweep results <run> --sql "select rating, avg(bus_lmp_1891) as lmp from scenarios group by 1 order by 1"
```

What it reports back, from the summary and the DuckDB query:

| Rating (MVA) | 340 | 510 | 680 | 850 | 1,020 |
|---|---|---|---|---|---|
| LMP at Houston 12 345 ($/MWh) | 25.32 | 25.53 | 25.79 | 26.80 | 26.80 |
| Binding constraints | 2 | 1–2 | 1 | 1 | 1 |

- **Prices move at the corridor's load end, not system-wide.** Houston 12 and Houston 27 345 kV move by $1.49 and
  $1.41 (R² 0.89 on the rating), while λ moves 14 cents. Above about 850 MVA the corridor stops binding and the
  discount disappears.
- **Squeezing it below 510 MVA binds a second constraint** that lifts LMPs on part of the 115 kV network in area 3
  (`sweep summarize` names the buses that move most).
- **West load barely matters here** (R² ≤ 0.1 on every metric), which is itself an answer: this corridor is a Houston
  question.

The agent can then hand its best scenario to a person: every scenario has a snapshot id, and
`chatlmp ui <snapshot>` opens it in the UI with its edits in the undo history. The other way round, **Hand this
session to an agent** in the command palette copies a ready-to-run command for the session on screen.

**Agent benchmark.** A fixed task suite grades model-agnostic help quality, workflow success and recovery from
errors across model sizes; the results are under "How well agents use it" below.

**Throughput per scenario** (one run of `uv run python scripts/bench_agent.py` on the development machine on
2026-10-12, with 10 workers and the cache off: every scenario a full solve and its Parquet row; the script prints this
table, the run itself is not stored in the repository, and the engine has changed since, so run it for your own
machine's figures):

| Case | Command | Scenarios | Wall time | Per scenario | Scenarios per second |
|---|---|---|---|---|---|
| Texas2k | `dc` | 400 | 1.0 s | 2.4 ms | 411 |
| Texas2k | `ac` (Newton-Raphson, reactive limits) | 200 | 1.0 s | 5.1 ms | 195 |
| Texas2k | `opf` (DC-OPF, LMPs) | 100 | 1.4 s | 14 ms | 71 |
| Texas2k | `n1` (full AC, 3,043 outages each) | 20 | 92 s | 4.6 s | 0.2 |

A scenario of full AC
N-1 costs about what one N-1 costs in the UI on the whole pool: the pool parallelises across scenarios instead.
At these rates a sweep of a few thousand DC or AC scenarios, or a few hundred OPFs, on Texas2k takes seconds.

**How well agents use it.** A benchmark of 26 tasks gives a headless agent nothing but a shell, `chatlmp` on its
PATH and one question. The agent gets no docs, no source and no MCP client, and runs inside Claude Code's OS sandbox
with no network. The CLI computes the ground truth at run time. Six tasks are held out from fixes, and help-only
synthesis asks for one command per task from the help text alone. A task that asks for an edit passes only if the
agent's commands carry it and its answer differs from the unedited case's
([docs/agent-bench.md](docs/agent-bench.md), `scripts/agent_bench.py`). The last round ran on 2026-10-20, under the
project's earlier name and on the code of that day, when PyPSA's solvers were still the default engine; it has not
been re-run since. Two tasks that need a plug-in are left out of its record (a basic task and its help-only synthesis
item), so 25 tasks and 9 synthesis items:

| Model | Basic | Workflow | Recovery | MCP | Held out | Median turns (workflow) | Median cost per task | Help-only synthesis |
|---|---|---|---|---|---|---|---|---|
| Claude Sonnet 5.5 | 5/5 | 8/8 | 4/4 | 1/2 | 6/6 | 4 | $0.08 | 9/9 |
| Claude Haiku 4.5 | 5/5 | 8/8 | 4/4 | 2/2 | 5/6 | 9 | $0.04 | 9/9 |

No `chatlmp` run exited 1 (`internal`), counted from the wrapper's own log. The recorded runs of both models cost
$3.72 at list price (`uv run python scripts/agent_bench.py --models haiku,sonnet`). The round took 23.5 minutes
with six subjects in parallel. Sonnet's MCP miss was a 900 s timeout on a full N-1. Codex (`codex exec`, in its own sandbox) answered both basic tasks it
was given. What the agents tripped on, and what the core still owes them, is in the report.

### Flexible networks: add and take away elements

Any grid case can be changed element by element, from the CLI, MCP and the API: add a bus, a line or transformer, a
unit or a load, remove any of them (a bus with everything connected to it), or set any attribute by our name or
PyPSA's. Each change is an edit like any other (undoable, in the snapshot id, replayed by pool workers), applied to
the case's `pypsa.Network` through PyPSA's component API, and every study runs on the edited network: an N-1 includes
the outage of a line you added. Edits that strand load are reported, and an edited session exports as a PyPSA
netCDF. Details in [docs/flexibility.md](docs/flexibility.md).

```
uv run chatlmp edit add gen name=my-ccgt bus=1858 pmax=500 fuel=gas cost=24.5 --edits-file plan.json
uv run chatlmp edit add line name=tie from=1858 to=1855 x=0.006 rate=900 --edits-file plan.json
uv run chatlmp edit check --case texas2k --edits-file plan.json   # labels, islands, dead load, snapshot id
uv run chatlmp opf --case texas2k --edit "remove branch=1855-1858-1" --edits-file plan.json
```

## How accurate is it?

**The engine, against independent references** (`uv run pytest` runs every row). A "within" result is the bound the
test holds; a measured figure comes from the approximation lab ([docs/approximations.md](docs/approximations.md)), the
page named beside it or the date given, with the test's looser bound in brackets:

| Check | Reference | Result |
|---|---|---|
| Admittance matrix, all three test cases | pandapower's MATPOWER-port `makeYbus` | within 1e-9 |
| AC power flow, IEEE 118 / 300 | PYPOWER `runpf` | within 1e-9 pu and 1e-8°; losses to 1 kW |
| AC power flow, IEEE 118 and Texas2k | pandapower `runpp` | within 1e-8 pu and 1e-6° |
| AC with reactive limits, Texas2k | PowerWorld's solved state stored in the case | max ΔV 1.5e-4 pu, max Δθ 0.015°, branch flows within 0.07 MW, measured on 2026-12-01 with the test's own computation (held to 5e-4 pu, 0.05° and 0.5 MW) |
| AC with tap changers and switched shunts acting, PSS/E fixture | pandapower's `DiscreteTapControl` and `DiscreteShuntController` | the same positions; max ΔV 1.4e-10 pu ([docs/voltage-controls.md](docs/voltage-controls.md)) (held to 1e-8) |
| The same controls on PyPSA, PSS/E's sample case | the kernel | the same positions; max ΔV 6e-11 pu (held to 1e-8) |
| DC power flow, Texas2k | pandapower `rundcpp` | within 1e-6 MW |
| PTDF, IEEE 118 | pandapower `makePTDF` | within 1e-9 |
| LODF and N-1 screening | re-factorizing each outage of a sample (12 Texas2k lines in the test, 400 in the lab) | 5e-14 of rating (held to 1e-6 MW) |
| N-1-1 screen (rank-2 updates, islands), Texas2k | re-factorized post-pair networks; PyPSA `lpf` | 4e-14 of rating; every path identical to brute force |
| Full AC N-1, IEEE 118 with five lines rated | a serial sweep with the reference Newton, outage by outage | same convergence, violations and ranking; every figure within 1e-9 |
| DC-OPF LMPs, windy Texas2k | a PyPSA network built directly (linopy + HiGHS) | within $0.001/MWh |
| PyPSA's `lpf`, `pf` and `optimize` on the case's own Network (`chatlmp pypsa check`), Texas2k | the kernels on the same Network | DC 3.5e-11 MW, AC 8.7e-15 pu with the same units at their limits, LMPs 3.7e-11 $/MWh ([docs/pypsa.md](docs/pypsa.md)) |
| Export → import as a PyPSA netCDF: IEEE 118, Texas2k, RAW uploads, an edited session | the Network that was written | every frame identical, bit for bit |
| SCOPF, rated IEEE 118, complete N-1 (with reserves, islanding, imported lists) | the brute-force full formulation, one network per contingency | λ and LMPs within 1e-6 |
| SCOPF, Texas2k full N-1 at 345 kV | the full formulation over every contingency the LP used and a sample of the rest | λ and LMPs 7e-11 $/MWh, on either engine |
| SCOPF on PyPSA's LOPF, rated IEEE 118 and Texas2k | PyPSA's own `optimize_security_constrained` over the same outages | λ and LMPs within 1e-6 (3e-12 and 1.3e-9 measured, [docs/scopf.md](docs/scopf.md)) |
| Time series, every hour | a direct SCOPF on that hour's own inputs and topology; warm starts against cold solves | within 1e-9 |
| FCITC (transfer capability with N-1), Texas2k | brute force: re-factorized post-contingency networks, the transfer ramped with real DC solves | within 1e-6 MW; the limiter sits at its limit |
| Hosting heatmap, Texas2k | FCITC run bus by bus, on a sample of 16 buses in the test | within 1e-6 MW, the same limiter |

Texas2k is synthetic, and the IEEE cases are test systems: these checks say the engine solves the network in front of
it exactly, not that any case is a real grid.

## Speed

On Texas2k (2,007 buses, 3,043 branches), on the development machine with 10 workers. Every row but two is the
approximation lab's last run ([docs/approximations.md](docs/approximations.md), 2026-11-30), which was measured under
load, so these times are provisional; the N-1-1 and hosting rows are from [docs/n11.md](docs/n11.md) and
[docs/hosting.md](docs/hosting.md).

| Operation | Texas2k |
|---|---|
| DC power flow (cached LU) | 98 µs |
| AC Newton-Raphson with reactive limits | 20 ms (23 ms as a fresh session's first solve) |
| N-1 DC screen, every outage | 0.13 s |
| **Full AC N-1, every outage** | **4.5 s** |
| N-1-1 DC screen, the worst 25 first outages × every second outage | 0.8 s (76,050 pairs) |
| DC-OPF (HiGHS, direct matrices) | 58 ms |
| **SCOPF, full N-1** (constraint generation, certified) | 0.33 s (2,761 outages × 3,043 elements); on PyPSA's LOPF 0.92 s |
| **Time series, a day** (24 hourly SCOPFs, N-1, 345 kV monitored, warm, worker pool) | 0.49 s (2.2 s cold, serial) |
| **FCITC with N-1**, both directions | 0.18 s |
| **Hosting heatmap**, every candidate bus, N-1 | 0.5 s (225 sites at 345 kV) |

## Markets

Seven market packages are in this copy of the repository under `markets/`, each a plug-in that installs on its own:
ERCOT, PJM, MISO, SPP, NYISO, CAISO and IESO, with the layer they share in `markets/common/`. PJM, MISO, SPP, NYISO,
CAISO and IESO each bring their network cases, their market's rules and readers for the files you download from the
operator; ERCOT brings its network case, the build and the checks behind it, and a reader for the ERCOT price reports
you download. Everything above runs without them: a root `uv sync` installs the core alone, and
`uv sync --all-packages` adds every market. The packages, what each check measures and where each market stands are
in [docs/markets/index.md](docs/markets/index.md).

**The market cases come from a data release** separate from this repository, published as release
[2026.12.01](https://github.com/leonhong18/chatlmp/releases/tag/2026.12.01): `chatlmp markets fetch <m>` downloads a
market's asset, checks it against the SHA-256 pinned in the package and unpacks it into the data directory. A case can
also be built on your machine instead, but the build reads an OpenStreetMap power-network GeoPackage that this
repository cannot make: [docs/markets/data.md](docs/markets/data.md) says what it must hold, and that a public
OpenStreetMap extract alone is not enough yet.

> **Market cases are approximate public reconstructions.** The ERCOT, PJM, MISO, SPP, NYISO, CAISO and IESO cases are
> built from public sources. Each case's transmission network comes from OpenStreetMap, and the area each substation
> belongs to is inferred from OpenStreetMap operator tags, EIA records and footprints drawn from EIA-861 service
> territories over the Census Bureau's counties. Only the ERCOT case places generators from EIA-860 and load and
> interchange from EIA-930. The PJM, MISO, SPP, NYISO, CAISO and IESO cases carry OpenStreetMap's plants and a
> placeholder load sized to their whole interconnection, so their power flows show heavy overloads that say nothing
> about the real grid; their checks place EIA-860's generators and EIA-930's load on a copy of the network, in US areas
> only, and the other areas keep the placeholder load. They are not the ISOs' own network models, which are
> confidential, and no ISO has reviewed or endorsed them. Line impedances are typical values by voltage class, and so
> are line ratings, except where a FERC Form 1 rating applies: the ERCOT case gives a line whose owner (inferred) files
> Form 1 that owner's median rating for its voltage class, and a market check's copy gives a line with both ends in a
> US area the Form 1 class median of the largest utility in the nearest US county (each market's page quotes the
> method). Results will differ from the ISOs' own studies and from published prices. Do not use them for operational,
> planning, investment or trading decisions. Each market's page says what has been measured, with the figures, and
> what has not.
>
> ERCOT, PJM, MISO, SPP, NYISO, CAISO and IESO are named only to say which market a package or case is about. Chat LMP
> is not affiliated with or endorsed by any of them, and uses none of their logos.
>
> Network data © OpenStreetMap contributors, available under the Open Database License (ODbL) 1.0; the built network
> files, published in the data release, are offered under the ODbL. Data from the U.S. Energy Information
> Administration and county data from the U.S. Census Bureau (public domain). Line ratings from FERC Form 1 (ERCOT's
> case and the market checks): FERC Form 1 data via Catalyst Cooperative's Public Utility Data Liberation project
> (PUDL), CC-BY-4.0 (https://creativecommons.org/licenses/by/4.0/). ISO price and node files are never included: you
> download them yourself under each ISO's terms, and the tool reads them on your machine.

**Where they stand: ERCOT is matched, not verified; PJM, MISO, SPP, NYISO, CAISO and IESO are measured and not
matched,** each failing at least one check, as the table names. Matched means the case is consistent with the public
data it was built from (OpenStreetMap's lines, EIA's generators, EIA-930's load and interchange) and solves as a DC
power flow. It does not mean its topology, impedances, ratings, flows or prices match the ISO's. Verified adds an AC
power flow within the voltage band, a DC-OPF with no limit relaxed, and a comparison with the operator's published
prices over at least 24 hours. That comparison runs only on your machine, from files you download, so "verified" is a
label you can only earn locally, by design: no committed `verification.json` carries it
([the checks and their bars](docs/markets/index.md#matched-and-verified)). Every figure comes from that market's
`verification.json`. The six markets' figures describe a copy of their whole interconnection with EIA-860's generators
and EIA-930's load for one hour placed on it, not the cases as they ship; the areas EIA data do not fill keep the
network's placeholder load (28,890 MW in the East, 44,410 MW in the West). S1 and S3 are one solve of that whole
interconnection, shared by the markets on it, so each row gives the shared figure and the market's own area beside it.
Each market's page gives every check with its figure and bar, and the command that measures it again.

| Market | Folder | Matched | Verified |
|---|---|---|---|
| **ERCOT** | `markets/ercot/` | yes, though L1 and L2 pass by construction, and N3 and S1 partly by construction (N3's tie neighbours set by latitude; S1's one island and balance before the reference bus); S1: the DC power flow solves with branch angles at most 26.4°. Measured with both optional inputs, the Census population estimates and PUDL's Form 1 table: without the population estimates the same build is not matched ([its page](docs/markets/ercot.md)) | no: S2 is not a pass, as the AC power flow converges only with synthetic reactive compensation (14,846 MVAr) and leaves 159 buses below 0.9 pu without it; S3: the DC-OPF reaches an optimum only with 35 branch limits relaxed; P1: prices not compared (local only) |
| **PJM** | `markets/pjm/` | no: L2 fails (net export 9,993 MW against EIA-930's 426 MW, a gap of 11.6% of PJM's demand) and S1 fails on the shared Eastern solve (7 branches over 30°, none in PJM's area); N2 not measured (no official circuit-km total on hand); N1 0.990, N3 6 of 6 pairs and G1 0.998 pass, L1 by construction ([its page](docs/markets/pjm.md)) | no: S2: AC converges only with synthetic compensation and leaves 40 buses outside the band; S3: the shared Eastern DC-OPF relaxes 194 branch limits, 77 of them in PJM's area; P1: prices not compared (local only) |
| **MISO** | `markets/miso/` | no: L2 fails (net export -760 MW against EIA-930's 138 MW, a gap of 1.2% of MISO's demand) and S1 fails on the shared Eastern solve (7 branches over 30°, none in MISO's area); N2 not measured (no official circuit-km total on hand); N1 0.988 and G1 0.996 pass, N3 9 of 10 pairs by construction (only on its miss's written explanation), L1 by construction ([its page](docs/markets/miso.md)) | never: P1: MISO's terms forbid derivative works of its data, so its prices are not to be compared; S2: AC does not converge; S3: the shared Eastern DC-OPF relaxes 194 branch limits, 50 of them in MISO's area |
| **SPP** | `markets/spp/` | no: N3 fails (4 of 5 EIA-930 pairs), L2 fails (net export -7,290 MW against EIA-930's -112 MW, a gap of 18.2% of SPP's demand) and S1 fails on the shared Eastern solve (7 branches over 30°, none in SPP's area); N1 0.986, N2 0.862 and G1 0.994 pass, L1 by construction; Eastern footprint only, the West's figures reported, never judged ([its page](docs/markets/spp.md)) | no: S2: AC does not converge; S3: the shared Eastern DC-OPF relaxes 194 branch limits, 7 of them in SPP's area; P1: prices not compared (local only) |
| **NYISO** | `markets/nyiso/` | no: N1 fails (765 kV at 0.854 of OpenStreetMap), N2 fails (138 kV at 0.506 of NYISO's published circuit-km) and S1 fails on the shared Eastern solve (7 branches over 30°, none in NYISO's area); N3 3 of 3 pairs, G1 0.999 and L2 pass, L1 by construction ([its page](docs/markets/nyiso.md)) | no: S2: AC does not converge; S3: the shared Eastern DC-OPF relaxes 194 branch limits, 11 of them in NYISO's area; P1: prices not compared (local only) |
| **CAISO** | `markets/caiso/` | no: N3 fails (9 of 11 EIA-930 pairs), L2 fails (net export 4,548 MW against EIA-930's -4,738 MW, a gap of 32.6% of CISO's demand) and S1 fails on the shared Western solve (11 branches over 30°, none in CISO's area); N2 not measured (no official circuit-km total on hand); N1 0.966 and G1 0.965 pass, L1 by construction; CISO only ([its page](docs/markets/caiso.md)) | no: S2: AC does not converge; S3: the shared Western DC-OPF relaxes 107 branch limits, 17 of them in CISO's area; P1: prices not compared (local only) |
| **IESO** | `markets/ieso/` | no, and it cannot be by this method: G1, L1, L2 and N3 rest on EIA data, which do not cover Ontario, so they are not measured; S1 fails on the shared Eastern solve (7 branches over 30°, none in IESO's area); N1 1.011 and N2 0.977 pass ([its page](docs/markets/ieso.md)) | no: S2: AC does not converge; S3: the shared Eastern DC-OPF relaxes 194 branch limits, none of them in IESO's area; P1: prices not compared (local only) |

No figure derived from an operator's prices is published here: the price comparison runs on your machine, from files
you download yourself ([docs/markets/data.md](docs/markets/data.md)).

## Development

```
uv run pytest                          # core tests: unit, reference, API, agent (about 1,800; docs/testing.md)
uv run pytest tests --component solver # one component's tests (solver, agent, server, ui, docs, product)
uv run playwright install chromium     # once, for the browser smoke test
uv run pytest -m e2e                   # headless smoke test (needs scripts/dev running)
uv run python tests/e2e/smoke.py       # same, prints checks; screenshots to .smoke-output/ (--refresh-docs for docs/screenshots/)
tests/e2e/run_sharded.sh 3             # the full smoke test split 3 ways, each its own browser and dev server, then merged
uv run python -m chatlmp.lab        # approximation lab → docs/approximations.{md,json}
uv run python -m chatlmp.lab.engine_bench  # each engine's solve, click and memory (docs/pypsa.md "Speed and memory")
npm --prefix frontend run typecheck    # TypeScript
uv run python scripts/bench_agent.py   # sweep throughput per scenario (the table under "Use it from an agent")
```

`run_sharded.sh <n>` cuts full-smoke wall time on an idle machine by splitting the full run's independent
segments across `n` processes, each its own browser(s) and its own dev server, then merging their `smoke.json`
and screenshots; it makes the same check-key assertions as the single run (`tests/e2e/smoke.py`'s docstring and
`--shard`/`--merge`/`--plan` flags have the mechanics; docs/testing.md "Smoke segments" the registry it plans from). Under real CPU contention the gain is smaller than
on an idle machine.

Every grid case is a `pypsa.Network`: the case model, the file format and the exactness referee. Chat LMP's own
NumPy/SciPy/HiGHS engine following MATPOWER conventions (the kernels) solves every operation on the Network's array
view, so factorizations, warm starts and screening stay under our control; PyPSA's `lpf`, `pf` and `optimize` are one
setting away (`--engine pypsa`) for comparison and for unit commitment, storage and multi-period runs
([docs/pypsa.md](docs/pypsa.md) "The end state"). pandapower and
PYPOWER serve only as references in the tests. The
frontend is Vite, TypeScript, Preact and MapLibre GL, with WebGL flow particles. Cases, tools, pages and
lab experiments are plug-ins: see [docs/extending.md](docs/extending.md), and [docs/api.md](docs/api.md)
for the API.

Not in this release: AC OPF and AC security constraints, area interchange, phase-shifter and reactive-flow
control (PSS/E COD 2-3), saved scenarios, and coupling between the time series' hours (ramps, storage, commitment).

## Data and licences

The code is licensed under the [Apache License 2.0](LICENSE): free to use, change and redistribute, provided copies keep
the copyright and [NOTICE](NOTICE) file, which credit the author (the licence's section 4). Bundled third-party files
(fonts and test fixtures) and what the repository takes from grid operators are listed in
[THIRD_PARTY.md](THIRD_PARTY.md); to cite the software, see [CITATION.cff](CITATION.cff).

Public data only: no CEII, no NDA models and no logins. The app makes no requests beyond 127.0.0.1. Sources,
checksums and terms are in [docs/data.md](docs/data.md).

- **Texas2k (ACTIVSg2000):** Texas A&M University, synthetic, "free for commercial or non-commercial use".
  Cite Birchfield et al., IEEE Trans. Power Systems 32(4), 2017.
- **IEEE 118 and 300:** fetched from MATPOWER. MATPOWER's code is BSD-3-Clause, but its LICENSE says the case
  files are not covered by it, so they are fetched on demand and never redistributed.
- **PyPSA's `ac-dc-meshed` and `storage-hvdc` examples (test fixtures):** © PyPSA Contributors, CC-BY-4.0.
- **Basemap:** © OpenStreetMap contributors, Protomaps.
- **Fonts:** Saira, Overpass and IBM Plex (SIL OFL).
- **CGMES test models (local tests only):** ENTSO-E, CC BY-NC-SA 4.0 (non-commercial, share-alike; the licence the
  v3-0-3 package ships), with a reference to ENTSO-E; fetched on demand, never redistributed.
- **Themes:** the [North America Grid map](https://github.com/leonhong18/north-america-grid) (same author).
- **Market data (the market packages only):** a data release separate from this repository,
  [2026.12.01](https://github.com/leonhong18/chatlmp/releases/tag/2026.12.01), each asset with its own
  `ATTRIBUTION.md`. Networks © OpenStreetMap contributors, ODbL 1.0, and the built network files are offered under the
  ODbL; data from the U.S. Energy Information Administration and county data from the U.S. Census Bureau, both public
  domain (each market's page says what its case takes from them); the line ratings of the ERCOT case and of every
  market's checks are, where a line takes a Form 1 rating, derived from FERC Form 1 data via Catalyst Cooperative's
  Public Utility Data Liberation project (PUDL), CC-BY-4.0 (https://creativecommons.org/licenses/by/4.0/). Operator
  files are never included ([docs/markets/data.md](docs/markets/data.md)).
- **ERCOT's AS Plan and AS demand-curve parameters (the SCOPF's reserve defaults):** a summary computed from the AS
  Plan reports ERCOT posts, redistributed as an analysis of raw data, and the four parameters of ERCOT's posted AORDC
  workbook for RTC+B go-live, reproduced unmodified with ERCOT named as their source; both under ERCOT's
  [Terms of Use](https://www.ercot.com/help/terms), item 5 ([THIRD_PARTY.md](THIRD_PARTY.md), "Grid operators'
  content").

## Documentation

Start at **[docs/index.md](docs/index.md)**: the guide (getting started, concepts, a tutorial per tool, troubleshooting,
FAQ, glossary), the generated reference (CLI, MCP tools, HTTP API) and the architecture.

| Doc | What's in it |
|---|---|
| [docs/index.md](docs/index.md) | the entry point: who should read what |
| [docs/guide/](docs/guide/getting-started.md) | getting started, concepts, one tutorial per tool and view, troubleshooting, FAQ, glossary |
| [docs/reference/](docs/reference/index.md) | generated from the code: every CLI command, MCP tool and HTTP endpoint (`scripts/gen_reference.py`) |
| [docs/architecture.md](docs/architecture.md) | the components, the module map, data flow, engines, data directories, environment variables, extension points |
| [docs/guide/texas2k-tutorial.md](docs/guide/texas2k-tutorial.md) | ten minutes on Texas2k: solve, an outage, an add-and-remove edit, the same from the CLI and MCP |
| [docs/data.md](docs/data.md) | every dataset, where it lives, its source and terms; modelling choices that change numbers |
| [docs/markets/](docs/markets/index.md) | the market packages in this copy (ERCOT, PJM, MISO, SPP, NYISO, CAISO, IESO): what each case is, the matched and verified checks with each market's figures, the data release (2026.12.01) and the operators' terms |
| [docs/approximations.md](docs/approximations.md) | the lab: every shortcut, its error, speedup and verdict |
| [docs/pypsa.md](docs/pypsa.md) | the case model as a PyPSA Network: the builder's units and names, the `gs_` columns, the two engines and how they agree, what PyPSA lacks and how it is supplied, `pypsa check`, PyPSA import and export |
| [docs/why-not-plain-pypsa.md](docs/why-not-plain-pypsa.md) | Chat LMP or plain PyPSA: what PyPSA 1.2.4 alone gives, what Chat LMP adds, measured; when PyPSA is the better tool |
| [docs/scopf.md](docs/scopf.md) | security-constrained dispatch with reserves: the model, constraint generation, penalties, AS, validation against brute force |
| [docs/timeseries.md](docs/timeseries.md) | the hourly time series: each hour's topology and inputs, the inputs file, warm starts, Parquet per hour |
| [docs/hosting.md](docs/hosting.md) | transfer capability with contingencies (FCITC) and the hosting heatmap: the definition, the exact pruned screen, AC confirmation, validation, speed |
| [docs/n11.md](docs/n11.md) | N-1-1 from the CLI and MCP: the second outage after the worst first ones, what a pair adds, the exact rank-2 screen, AC confirmation, checks, speed |
| [docs/import.md](docs/import.md) | opening your own model: the formats operators distribute, what each importer reads, placement, costs, verification |
| [docs/voltage-controls.md](docs/voltage-controls.md) | tap changers and switched shunts: what the importer reads, the control loop, the two engines, N-1, validation |
| [docs/osm-region.md](docs/osm-region.md) | building a study case for a region from OpenStreetMap's power layers: the source, the region config, what the build does, what the case is and is not |
| [docs/agents.md](docs/agents.md) | the agent interface: the CLI, the MCP server, snapshots, jobs, sweeps and tuning |
| [docs/compare.md](docs/compare.md) | comparing two states (snapshots, runs, the case): deltas, movers, and the patch re-applied with `--edits-file` |
| [docs/runs.md](docs/runs.md) | the Runs page: what agents and people ran, the command that reproduces each run, opening one on the map |
| [docs/flexibility.md](docs/flexibility.md) | adding, removing and setting buses, branches, units and loads: identity, the ops and their PyPSA calls, units, islands, undo and replay |
| [docs/api.md](docs/api.md) · [docs/extending.md](docs/extending.md) | the REST/WebSocket API; adding cases, tools, pages, experiments and plug-ins |
| [docs/security.md](docs/security.md) | the security model: local only, the host and origin checks, serving the UI elsewhere, what is not covered |
| [docs/docs-site.md](docs/docs-site.md) | `docs/` as a static site (MkDocs Material): building it locally, the strict build, the link check |
