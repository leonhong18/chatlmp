# Time series (J)

*Part of the [Chat LMP documentation](../../index.md).*

> **Engine:** Chat LMP's own kernels solve this, on the case's PyPSA Network ([pypsa.md](../../pypsa.md#the-end-state)).

**What it answers:** how do prices and binding constraints move through a day, hour by hour, given each hour's load,
wind and solar and the topology in force? Time series runs one security-constrained dispatch per hour of one or more
Operating Days, each on that hour's own topology with its shift factors solved from it, then lets you scrub the map
through the hours. The hours' load, wind and solar come from an inputs file:
the sample day bundled with Chat LMP, or your own. A plug-in package can add a provider of its own
([extending.md](../../extending.md#plug-ins)); none in this repository does.

## Steps

1. Press **J**. Under **Inputs**, **Sample day** is picked: a synthetic Texas2k day bundled with Chat LMP
   (`examples/timeseries/texas2k-day.csv`), and **Operating Day** is set to its day, 2026-10-10. **File…** takes your
   own hourly zone load and wind and solar availability instead (CSV or Parquet, in the format of
   [the inputs file](../../timeseries.md#the-inputs-file)); it is stored, named by its content, under
   `$CHATLMP_DATA/timeseries/inputs/`, and **Change…** picks another. A line under the inputs names the file, its hours
   and how many load zones it has.
2. Set **Days** (**1**, **2**, **3** or **7**, within the days the file covers; the sample has one).
3. Set the SCOPF options: **Monitored** (**≥ 345 kV**, the default, or **Every rated**), **Contingencies** (**N-1**
   or **None**), **Reserves** (**Off**, **Fixed**, **Demand curves**) and **Violation price** (**Att. P** or
   **$5,000**). λ uses the load-weighted reference, ERCOT's convention.
4. Press **Run the day** (**Run 3 days**, …). Progress reads "Hour N of M · about … left", with **Cancel**; a
   cancelled run keeps the hours it solved. The sample day on Texas2k takes a few seconds.
5. Use the **Timeline**: ← and → step an hour, Space plays and pauses, or drag the slider. The map shows that hour's
   LMP contour and flows, with its binding branches in the highlight colour. Clicking an hour on a chart jumps to it.
6. Under **Hour**, click a binding pair to fly to its branch; hover it for its shift factor to each zone.

## Reading the result

- **Run stats:** **λ average** and **λ range** ($/MWh), **Binding pair-hours**, **Certified** (hours whose SCOPF is
  certified secure, of all hours), **Topologies** (distinct topologies across the hours) and **Run** time.
- **Charts:** λ with each zone's load-weighted LMP (with eight zones, the highest and lowest zone instead), and load,
  wind and solar availability in GW.
- **Hour card:** λ, **Median LMP** (over buses with load), LMP range, load, wind and solar availability (MW), binding
  pairs and the solve time ("warm" when the previous hour's rows seeded it). The footer gives each input's source
  ("Load file · wind file · solar file" from an inputs file) and any branches out that hour.
- **Most binding over the run:** pairs by Σ shadow price over the hours, with the hours each bound.
- **The run's footer** says how the load follows the file ("Areas follow the file's zones (scaled to the case)"), the
  monitored voltage, the inputs file and the run's id, with the command that reads it back
  (`chatlmp jobs results ts-…`).

## Caveats

- **No coupling between hours.** Each hour is an independent dispatch: no ramps, no storage state of charge, no
  unit commitment. The panel says so, and so does every result (`notes.coupling`).
- **345 kV is monitored by default**, unlike the OPF tool. Below 345 kV the public models are not N-1 secure, and
  their penalty-priced pockets would set a load-weighted λ in the tens of thousands of $/MWh. When any hour still
  has unenforceable rows, a banner says how much load is priced beyond $5,000 and the chart switches to the median
  LMP.
- **The sample day is synthetic**: made-up load shapes by Texas2k area, three wind groups and system solar, not
  measured data. A file has one value per hour, so every hour's sources read `file`; actual and forecast vintages
  (`--source`, `--as-of`) and published de-energized points (`--no-deenergized`) come only from a plug-in's
  provider, and no package in this repository registers one. A CLI run needs `--inputs`: without it the run stops
  with an error that names the bundled file.
- **A file keeps the case's own size** (`load_basis: shape`): when the file's zones name every area of the case, each
  area follows its own zone's hourly shape, else the case follows the system total. `--load-basis absolute` sets each
  zone to the file's MW instead. Texas2k's 2016 fleet has no solar units, so solar availability reads 0 MW.
- No outages are scheduled unless you supply them (CLI `--outages`).
- **Edits made after a run mark it stale** ("The network has changed since this run"): run it again to include them.

## From an agent

The bundled sample day, from the CLI (on the core alone a run names its inputs with `--inputs`):

```
$ uv run chatlmp timeseries --case texas2k --inputs examples/timeseries/texas2k-day.csv --start 2026-10-10 --limit 4 \
    | jq -c '.summary | {hours, certified, lambda_mean, lambda_min, lambda_max, binding_pair_hours, topologies, penalty_hours, wall_s}'
{"hours":24,"certified":24,"lambda_mean":26.094401555903886,"lambda_min":24.591288559194517,"lambda_max":27.02630388193095,"binding_pair_hours":91,"topologies":1,"penalty_hours":0,"wall_s":4.04}
$ uv run chatlmp timeseries --case texas2k --inputs examples/timeseries/texas2k-day.csv --start 2026-10-10 --limit 4 \
    | jq -c '.notes | {monitor_min_kv, load_basis, inputs_file, sources}'
{"monitor_min_kv":345.0,"load_basis":"shape","inputs_file":"texas2k-day.csv","sources":{"load: file":24,"wind: file":24,"solar: file":24}}
$ uv run chatlmp timeseries --case texas2k --inputs examples/timeseries/texas2k-day.csv --start 2026-10-10 --limit 24 \
    | jq -c '.hours[16:19][] | {ts, lambda, lmp_median, load_mw, wind_mw, solar_mw, binding_pairs, seeded}'
{"ts":"2026-10-10T17","lambda":27.0005,"lmp_median":27.3285,"load_mw":58224.7,"wind_mw":3220.9,"solar_mw":0.0,"binding_pairs":4,"seeded":3}
{"ts":"2026-10-10T18","lambda":26.9721,"lmp_median":27.2943,"load_mw":58391.2,"wind_mw":3842.3,"solar_mw":0.0,"binding_pairs":5,"seeded":4}
{"ts":"2026-10-10T19","lambda":26.9204,"lmp_median":27.0726,"load_mw":58224.7,"wind_mw":4509.2,"solar_mw":0.0,"binding_pairs":5,"seeded":0}
```

The run is a job whose id is its run hash (`ts-62a3c3dcb9c0` here), so asking again returns the stored run. It
writes `hours.parquet` and per-hour bus, branch, gen, pair and sf Parquet under the job directory; DuckDB reads them
directly. `--start` defaults to the file's first day. `--days`, `--hours`, `--outages '{"branch": …, "start": …,
"end": …}'` (one window per flag; repeat it for more) and `--edit` match the panel and go beyond it. References:
[`chatlmp timeseries`](../../reference/cli.md#chatlmp-timeseries); MCP tool
[`timeseries`](../../reference/mcp.md#timeseries).

## See also

- [timeseries.md](../../timeseries.md): each hour's topology and inputs, the inputs file, warm starts and the Parquet
  layout
- [OPF](opf.md): the security-constrained dispatch for a single state
- [OPF and SCOPF](../concepts/opf-and-scopf.md)
- [System λ in the glossary](../glossary.md#system-lambda)
