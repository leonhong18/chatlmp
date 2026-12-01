# Hourly time series on changing topology

*Part of the [Chat LMP documentation](index.md).*

> **Engine:** Chat LMP's own kernels solve this, on the case's PyPSA Network ([pypsa.md](pypsa.md#the-end-state)).

The **Time series** tool (key J), the `timeseries` command of the CLI and MCP server, and
`POST /api/sessions/{sid}/timeseries/jobs` all run one engine (`packages/solver/src/chatlmp/timeseries/`). For every hour of
one or more Operating Days it builds that hour's network and inputs, then runs a security-constrained dispatch on
it (`engine/scopf.py`, [scopf.md](scopf.md)).

    network_for(day, hour)  →  load, wind and solar for the hour  →  SCOPF on that topology  →  Parquet per hour

The hours' load, wind and solar come from an **inputs provider**: an [inputs file](#the-inputs-file) you give
(`--inputs FILE`; a synthetic Texas2k day ships as `examples/timeseries/texas2k-day.csv`), or a named provider that a
plug-in registers ([below](#the-inputs-a-file-or-a-provider-timeseriesproviderpy); no package in this repository
registers one).

    chatlmp timeseries --case texas2k --inputs examples/timeseries/texas2k-day.csv   # 24 hours, a few seconds

**No coupling between hours.** Each hour is an independent dispatch: there are no ramp limits, no storage state of
charge and no unit commitment. The UI, every result (`notes.coupling`) and this page say so.

**Shift factors are solved from topology on every run, never learned** (a design rule). Every hour's rows come
from the sensitivity service over that hour's own LU factor. Nothing is carried from another hour except, as a warm
start, *which* (element, contingency) rows to put in the LP first, never their coefficients.

## One hour

### The topology: `network_for(case, day, hour)` (`timeseries/network.py`)

| Layer | Source |
|---|---|
| the base | the target's own switching: the case plus any edit (the scenario overlay) |
| known de-energized points | what the inputs provider knows for the hour (`deenergized`: how many points were published, and the case's buses they darken; none for a file). `--no-deenergized` ignores them. |
| the outage list | branches or units out over a window of hours (`outages: [{branch \| gen, start, end}]`, hour-ending times, both ends inclusive; an element as edits name it: a case row, a name or a branch's from-to[-ckt]). Outage schedules are not public, so the list is empty unless you supply one. |

### The inputs: a file or a provider (`timeseries/provider.py`)

A run's `inputs` names where its hours come from:
- a path to an inputs file (CSV or Parquet, [below](#the-inputs-file)), relative to the current directory; an
  `examples/...` path also finds the copy bundled with an installed tool. The run stores it as an absolute path and
  its hash includes the file's content, so an edited file is a new run;
- a registered provider's name (a plug-in's; `GET /api/timeseries/inputs` lists them);
- nothing: the default provider, if a plug-in set one; with none, an error that names `--inputs`.

No package in this repository registers a provider: with the core and the market packages here, every run reads an
inputs file. A file refuses `--source` and `--as-of` (a provider's data vintages), and `--no-deenergized` (a
provider's de-energized points) changes nothing for it. The rest of this section is the interface a plug-in's
provider implements.

A provider is the `HourlyInputs` protocol (`timeseries/provider.py`): how its zones map onto a case (`profile`),
one hour's inputs (`hour_inputs`, `zone_mw`), installed wind and solar MW (`installed`), MW per bus (`bus_load`) and
per unit (`availability`), what it covers (`coverage`), the hour's known de-energized points (`deenergized`), and
what a run records about it (`notes`, `hash_key`). A plug-in registers its own in `Plugin.hourly_inputs`
([extending.md](extending.md#plug-ins)), and may make one the default. A provider with more than one data vintage
reads `source` (`actual`, `forecast`, or `auto`: the actual where published, else the forecast) and `as_of` (nothing
published after it); each hour records the vintage of each input it read (`load_src`, `wind_src`, `solar_src`), and
the provider's `hash_key` puts them in the run hash, so new data is a new run.

### The inputs file

One row per hour, a column per zone and region, and one `installed` row (`timeseries/files.py`):

    # comment lines start with #
    date,he,load:COAST,load:EAST,...,load:SYSTEM,wind:COAST+SCENT+SOUTH,...,wind:SYSTEM,solar:SYSTEM
    installed,,,,...,,10000,...,40000,33000
    2026-10-10,1,11200,1360,...,44960,4840,...,22000,0
    2026-10-10,2,...

| Column | Meaning |
|---|---|
| `date`, `he` | the Operating Day (YYYY-MM-DD) and hour ending (1-24); each hour once |
| `load:<zone>` | MW. A zone is one of the case's areas, by name or number (letter case and spaces do not matter); `load:SYSTEM` is the system total |
| `wind:<region>`, `solar:<region>` | available MW. A region is `SYSTEM`, or the case's areas joined by `+` (`wind:NORTH+WEST+FWEST`); an empty cell keeps those units at the case's Pmax for the hour |
| the `installed` row | `date` is `installed`; each wind and solar column's installed MW (required, > 0) |

How it maps onto a case:
- **Load.** When the `load:` zones name every area of the case, each area follows its own column (profile `area`);
  otherwise the case follows `load:SYSTEM` (profile `system`), and without it the file does not fit the case. So a
  file with both runs on any case: by area where they match, else on the system shape. With `load_basis: shape` (the
  default for a file) the case keeps its own size and follows each zone's hourly shape, normalised to the zone's mean
  over the run; `absolute` sets each zone's load to the file's MW.
- **Wind and solar.** Availability is a capacity factor, the column's MW over its installed MW, and each unit is
  available at that share of its own nameplate (`meta["pmax_nameplate"]`, else Pmax). A unit follows the region that
  holds its area, else `SYSTEM` if the file has it, else keeps the case's Pmax. An area may be in one region of each
  kind.
- **Vintages.** A file has one value per hour: `source` stays `auto` and `as_of` unset, and every hour's sources read
  `file`.

Parquet takes the same columns, with `date` as text. Errors name the file, the row and the column. The bundled day
(`examples/timeseries/texas2k-day.csv`) is synthetic: made-up load shapes by Texas2k area, three wind groups and
system solar, not measured data. In the UI, the Time series tool runs it as **Sample day** or takes your file
(**File…**: it is stored, named by its content, under `$CHATLMP_DATA/timeseries/inputs/`). A UI extension adds a
provider's own button and rows with `registerTimeseriesSource` ([extending.md](extending.md#ui-extensions)); no
extension in this repository does.

### The units and the scenario overlay

**The units** are the case's own: Pmax and costs (studio fuel costs by default), with wind and solar Pmax set by
the hour's availability. The case's ratings apply to every hour.

**The scenario overlay** is the target's edits (a snapshot, or the UI session's undo history):
- ratings, impedances, switching and unit status apply to every hour;
- load scales multiply the hour's load, and transfers add to it;
- the hour's availability replaces a `renewables` edit.

### The dispatch

Each hour is a SCOPF with the run's options ([scopf.md](scopf.md)): N-1 by default, reserves off, fixed or on
ERCOT's AS demand curves, Att. P penalties, and λ at a load-weighted reference (ERCOT's convention; the slack is an
option). One default differs from the OPF tool: the time series monitors **the bulk system** (345 kV where the case
has it, every rated branch otherwise). Below 345 kV the public models are not N-1 secure (about 60 pairs on
Texas2k), and their penalty-priced pockets set a load-weighted λ in the tens of thousands of dollars.
`monitor_min_kv: 0` monitors every rated branch.

**When rows cannot be enforced.** A row no dispatch can enforce prices the buses behind it at its Att. P penalty (up
to $2M/MWh), and even a sliver of load priced that way lifts the load-weighted λ to thousands of dollars. That λ is
the model's true answer, so the run keeps it and also reports what penalty pockets cannot move:
- `lmp_median`: the median LMP over the buses with load;
- `penalty_load_share`: the share of load priced beyond ERCOT's $5,000 offer cap.

When this happens, the tool charts the median LMP instead of λ, quotes λ, and says why. A uniform violation price
(`penalty: 5000`) caps the pockets' prices; the slack reference avoids their weight but reads the slack bus's own
congestion.

Per hour the result has:
- λ, every bus's LMP with its energy and congestion terms, and every zone's load-weighted price;
- every branch's flow and shadow price, and every unit's dispatch;
- the binding (element, contingency) pairs, each with its shift factor to every zone. These are taken from the
  SCOPF's own rows (the sensitivity service on that hour's topology), against the hour's distributed load
  reference.

## Many hours: chains, warm starts and the pool

Hours run in fixed chains of consecutive hours (`chain`, default 6). The chain boundaries do not depend on the
worker count, so neither do the results. The chains run on the worker pool (`engine/parallel.py`,
`CHATLMP_WORKERS`).

Inside a chain (`warm: true`, the default; both parts are exact):
- **LU and contingency-model reuse.** Hours with the same topology share one LU factor and one prepared contingency
  model (`scopf.prepare`): the monitored set, the islanding classification and the LODF blocks. None of these
  depend on the dispatch.
- **Seeded rows.** Each hour's LP starts with the previous hour's binding rows, matched by element and contingency
  name, so a topology change in between is safe. The LP is still a relaxation of the full formulation, and
  constraint generation still certifies it, so the optimum is the same. It just needs fewer iterations.

The lab measures both against cold solves of the same day (`timeseries_warm`, [approximations.md](approximations.md))
on the bundled synthetic Texas2k day:

| Case, day | Cold (serial) | Warm (serial) | Max LMP gap (relative) | Warm on the pool |
|---|---|---|---|---|
| Texas2k, the bundled day, 24 h | 2.1 s | 0.76 s (2.7×) | 3.5e-14 | 0.3 s |

## Results

A run is a job (`ts-<run hash>`) in `$CHATLMP_DATA/runs/` (an uploaded case's runs stay under its upload):

    hours.parquet                          one row per hour: λ, LMP range, cost, load, wind, solar, binding pairs,
                                           zone prices (price_<zone>), MCPCs, sources, topology, timings
    hours/<YYYY-MM-DDTHH>/bus.parquet      lmp, energy, congestion, load_mw per bus
                          branch.parquet   p, loading, mu (shadow price), on
                          gen.parquet      p, pmax (the hour's availability), on, fuel
                          pair.parquet     binding (element, contingency) pairs
                          sf.parquet       each binding pair's shift factor to each zone
    plan.json · job.json · result.json · frame.npz

Wind and solar come in two columns each. `wind_mw` and `solar_mw` are the MW **available** to the hour's dispatch
(the in-service units' Pmax for the hour, from the inputs' capacity factors); `wind_dispatch_mw` and
`solar_dispatch_mw` are the MW the dispatch took. They differ when the dispatch curtails: on Texas2k's bundled day
with every load at 60%, hour ending 3 has about twice as much wind available as dispatched. The UI's "Wind avail."
and "Solar avail." are the first pair.

In the per-hour files `branch` and `gen` are positions in the run's network (the UI's timeseries tool reads them so);
`key` beside them is each element's name and `row` its case row ([flexibility.md](flexibility.md), "Identity"), which
is what edits and the `timeseries` result's own tables use.

Hours are written as they land, so a cancelled run keeps them. DuckDB reads them directly, for example
`select ts, lambda from 'hours.parquet'`, or `hours/*/bus.parquet` with `filename=true`.

## Using it

- **UI:** Time series (J).
  - Pick the inputs: **Sample day** (the bundled synthetic day), **File…** (your inputs file), or a plug-in
    provider's own button, where one is installed (none in this repository). Then the number of days and the SCOPF
    options.
  - The scrubber (← → and Space to play) steps the map through the hours: LMP contour, flows, and binding branches
    in the highlight colour.
  - Beside the scrubber are the hour's stats and binding pairs (hover a pair for its shift factors by zone), charts
    of λ, zone prices, load, wind and solar, and the pairs that bind most over the run.
  - Edits made after a run mark it stale.
- **CLI / MCP:**

      chatlmp timeseries --case texas2k --inputs examples/timeseries/texas2k-day.csv
      chatlmp timeseries --case ieee118 --inputs examples/timeseries/texas2k-day.csv --hours 17 --detach
      chatlmp timeseries --case texas2k --inputs examples/timeseries/texas2k-day.csv \
          --edit "load_scale area=7 factor=1.1" \
          --outages '{"branch": 2947, "start": "2026-10-10T14:00", "end": "2026-10-10T20:00"}'

  The second runs one hour on a case whose areas the file does not name, so it follows the file's system total.
  `--outages` takes one window per flag (repeat it for more). It runs as a job whose id is its run hash, so asking for the same work again returns the stored run and its
  Parquet. `chatlmp schema timeseries` lists the options; sweeps can select
  `summary.lambda_mean`, `summary.binding_pair_hours`, `summary.production_cost`.
- **API:** `POST /api/sessions/{sid}/timeseries/jobs`, `GET|DELETE /api/timeseries/jobs/{job}`,
  `GET /api/timeseries/jobs/{job}/hours/{ts}`, `GET /api/timeseries/inputs` (the named providers and the bundled
  day), `POST /api/timeseries/inputs?name=` (store an inputs file sent as the body; its reply's `inputs` is what a run
  takes) ([api.md](api.md)); a plug-in's provider can add routes of its own.

## Validation

`tests/test_timeseries.py` runs on the bundled inputs file:
- the file's format and errors, and how it maps onto a case (areas, the system, wind and solar regions);
- every hour equals a direct SCOPF on that hour's own inputs and topology (no coupling);
- warm equals cold to 1e-9, and the pool equals serial;
- an outage window changes only its hours;
- the command writes Parquet per hour and caches by run hash, and an edited file is a new run;
- the API runs a session's network with its edits, and runs an uploaded file.

The lab entry above checks warm against cold on the same day.

## Limits

- No inter-period coupling: no ramps, storage state of charge or commitment.
- Wind and solar follow the inputs' regions; a unit follows the region that holds its area.
- The units and ratings are the case's own for every hour (no seasonal ratings).
- Outage schedules are not public: the list is yours to supply.
