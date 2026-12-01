# Sweeps and tuning

*Part of the [Chat LMP documentation](../../index.md).*

A **sweep** runs one command over many scenarios and stores every answer in Parquet. **Tuning** runs an optimiser
over the same kind of scenario until a metric hits a target. Both are agent commands (`sweep …`, `tune …`) that
run as jobs on the worker pool, and in both every scenario is a real solve of the edited network: tuning changes
inputs such as ratings, impedances, loads or transfers, never the shift factors.

## A sweep spec

A sweep is one YAML file. This is [examples/sweeps/corridor.yaml](../../examples/sweeps/corridor.yaml), without
its comments: it re-rates the line the base-case Texas2k OPF binds on while scaling West load.

```yaml
name: corridor-rating
case: texas2k
command: opf
inputs: {}
edits:
  - {op: branch_rating, branch: 2947, mva: $rating}
  - {op: load_scale, area: 5, factor: $west}
parameters:
  rating: {range: [340, 1020], steps: 5}     # 50% .. 150% of 681 MVA
  west: {range: [0.95, 1.10], steps: 4}
design: grid
metrics:
  - opf.lambda
  - summary.binding
  - summary.congestion_rent
  - branch.loading[2947]
  - bus.lmp[1891]
  - max(bus.lmp)
record: [bus.lmp, branch.loading]
```

- **`command` and `inputs`**: any targeted command (`dc`, `ac`, `opf`, `scopf`, `n1`, `ptdf`, `atc`, …) with
  its inputs as in `chatlmp schema <command>`.
- **`edits`** are applied after the case (or a `snapshot:`); `$name` is a parameter.
- **`parameters`** give values (`range` + `steps`, or `values`) or, for sampled designs, a distribution
  (`uniform`, `normal`, `lognormal`, `choice`).
- **`design`**: `grid` is the product of every parameter's values; `random` and `montecarlo` draw independently;
  `lhs` is a Latin hypercube. The sampled designs take `samples:` and `seed:`.
- **`metrics`** are selectors, one column each: a scalar (`opf.lambda`), an element (`bus.lmp[1891]` by bus
  number, `branch.loading[2947]` by row) or a reduction (`max(bus.lmp)`). Write them as a block list: YAML cannot
  parse `[` inside a flow list.
- **`record`** keeps whole columns per scenario, as long tables (scenario, element, value).

The full grammar: [Sweeps](../../agents.md#sweeps) and [Metric selectors](../../agents.md#metric-selectors).

## Run it, then ask questions

```
$ uv run chatlmp sweep run examples/sweeps/corridor.yaml
{"command": "sweep.run", "run": "sw-d1e96a267efc", "name": "corridor-rating", "solve": "opf",
 "scenarios": 20, "done": 20, "ok": 20, "relaxed": 0, "diverged": 0, "failed": 0,
 "files": [".../runs/sw-d1e96a267efc/branch_loading.parquet", ".../bus_lmp.parquet", ".../scenarios.parquet", …],
 "columns": {"opf.lambda": "opf_lambda", …, "bus.lmp[1891]": "bus_lmp_1891", "max(bus.lmp)": "max_bus_lmp"},
 "elapsed_s": 3.1, "scenarios_per_s": 6.45, …}
```

The run id is a hash of the run (the spec, the case and the engine's code), so yours may differ: the commands below
take the one `sweep run` printed. `scenarios.parquet` has one row per scenario (parameter values, every metric,
status, the scenario's hash and solve time); each `record` becomes its own table. `columns` maps each selector to its column name.
An OPF scenario that balanced only by relaxing a branch limit at its penalty is `relaxed`, not `ok`: its prices carry
the penalty, so it is counted apart and `sweep summarize` leaves it out of its statistics (none here).

`sweep summarize` gives each metric's spread and an OLS slope and R² against each parameter, then the recorded
elements that move most:

```
$ uv run chatlmp sweep summarize sw-d1e96a267efc --format table
…
metric                   column                   n   min    max    mean   std
opf.lambda               opf_lambda               20  26.38  26.52  26.45  0.04811
summary.binding          summary_binding          20      1      2    1.3   0.4583
summary.congestion_rent  summary_congestion_rent  20    935  1,414  1,208    173.8
branch.loading[2947]     branch_loading_2947      20  72.63    100  92.34    10.48
bus.lmp[1891]            bus_lmp_1891             20  25.32  26.81  26.05   0.6321
…
```

(The `vs` column, cut here, holds the fits.) Houston 12's LMP has R² 0.89 against the rating and 0.0002 against
West load; λ moves only 14 cents. The record summary ranks Houston 12 and Houston 27 345 kV first, by $1.49 and
$1.41. This corridor is a Houston question.

`sweep results` runs DuckDB over the run's own Parquet files, with `scenarios` and each record as views:

```
$ uv run chatlmp sweep results sw-d1e96a267efc --sql "select rating, round(avg(bus_lmp_1891),2) as lmp,
    min(summary_binding) as bmin, max(summary_binding) as bmax from scenarios group by 1 order by 1" --format table
…
rating  lmp    bmin  bmax
   340  25.32     2     2
   510  25.53     1     2
   680  25.79     1     1
   850   26.8     1     1
 1,020   26.8     1     1
```

Above about 850 MVA the corridor stops binding and Houston 12 rejoins the system price; below 510 MVA a second
constraint binds. The query sandbox reads only that run's files, with no network and no extensions.

**Caching and resume.** The run id is a hash of the spec, the case and the engine, so running the same spec again
returns the stored result at once. A cancelled or lost sweep resumes (`jobs resume <id>`) and skips the scenarios
it has. Every scenario is also cached by its own hash, so another sweep that shares scenarios re-solves none of
them. `--no-cache` (or `cache: false`) forces every solve. Add `--detach` to get the job id back immediately.

## Tuning

A tune spec has the same `case`, `command`, `edits` and `$parameters` (with `bounds`, and `x0` where it helps),
plus an **objective** and a **method**:

| Objective | Asks |
|---|---|
| `match: [{metric, target, weight}]` | weighted least squares against targets (calibration) |
| `minimize: <metric>` / `maximize: <metric>` | the best value of one metric |
| `root: {metric, target}` | where the metric first reaches the target |

Methods are `least_squares`, `bounded`, `Powell`, `Nelder-Mead`, `L-BFGS-B`, `differential_evolution` (needs a
`seed`) and `brentq`. **`auto`** picks brentq for a root, least squares for a match, a bounded scalar search for
one parameter and Powell otherwise: OPF objectives are piecewise linear in their inputs, so derivative-free
methods are the default. Details: [Tuning](../../agents.md#tuning).

[examples/tune/first-overload.yaml](../../examples/tune/first-overload.yaml) finds the Coast → South transfer
that first loads branch 2947 to its rating, by bracketing and bisection on real DC solves:

```
$ uv run chatlmp tune run examples/tune/first-overload.yaml
{"command": "tune.run", "run": "tu-0e647dfe79c5", "name": "first-overload-coast-south",
 "method": "brentq", "status": "converged",
 "best": {"params": {"mw": 2806.943264091813}, "objective": 6.394884621840902e-13,
          "metrics": {"branch.loading[2947]": 100.00000000000064},
          "snapshot": "0c7826597546", …},
 "evaluations": 6, "elapsed_s": 0.12,
 "trace": [{"eval": 0, "mw": 0.0, "objective": -68.30…}, {"eval": 1, "mw": 5000.0, "objective": 102.89…}, …],
 "next": ["chatlmp opf --snapshot 0c7826597546", "chatlmp ui 0c7826597546"], …}
```

2,806.9 MW in 6 solves, the same as `ptdf --source area:7 --sink area:8`'s first-limit transfer (2,807 MW),
because DC is linear. Set `command: ac` and the same spec answers what no PTDF can. The best point is a snapshot
that opens in the UI, and every evaluation is in `evaluations.parquet`. The calibration example,
[fit-impedance.yaml](../../examples/tune/fit-impedance.yaml), finds the reactance scale (1.300) that makes
Eastland – Gordon carry an observed 551 MW, in 12 least-squares evaluations.

## See also

- [Chat LMP for agents](../../agents.md): jobs, the run hash, output conventions
- [Edits and snapshots](edits-and-snapshots.md): what a scenario is made of
- [Sensitivities](sensitivities.md): `sens fd` for one derivative instead of a whole range
- [Data and provenance](data-and-provenance.md): where runs and the cache live
- CLI: [`sweep run`](../../reference/cli.md#chatlmp-sweep-run),
  [`sweep summarize`](../../reference/cli.md#chatlmp-sweep-summarize),
  [`sweep results`](../../reference/cli.md#chatlmp-sweep-results), [`tune run`](../../reference/cli.md#chatlmp-tune-run);
  MCP [`sweep_run`](../../reference/mcp.md#sweep_run), [`tune_run`](../../reference/mcp.md#tune_run)
