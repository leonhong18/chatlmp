# ERCOT's day-ahead market from your own public reports: the back-cast and the forecast

This package's market tools read ERCOT's public reports from files **you** downloaded, on your machine. Nothing is
fetched, and no ERCOT report file ships with the package: there is no downloader. The repository's only values taken
from ERCOT's reports are the core's reserve defaults, which the back-cast's `inferred-asdc` uses: `PLAN_2026`, a
summary computed from ERCOT's posted Ancillary Service Plan, and `AORDC`, the four parameters of ERCOT's posted AORDC
workbook reproduced unmodified (ERCOT's content, under ERCOT's website Terms of Use, https://www.ercot.com/help/terms;
the repository's THIRD_PARTY.md lists both).

- **The DAM back-cast** re-clears a historical Day-Ahead Market hour on a copper plate from ERCOT's 60-Day DAM
  Disclosure and scores it against the prices ERCOT published (`chatlmp_market_ercot.backcast`).
- **The day-ahead forecast** forecasts the next DAM Operating Day, hour by hour, for System λ, the trading hubs, the
  load zones and four hub spreads, and scores every method on an as-of backtest (`chatlmp_market_ercot.forecast`).
  Beside it, a **constraint layer** forecasts which DAM constraints bind in each hour and how hard
  (`forecast/binding.py`), and a **physical simulation** dispatches the public `ercot-osm` case hour by hour with the
  day's forecasts and reads its prices at ERCOT's hubs (`forecast/physical.py`).

> **Not ERCOT's.** These are Chat LMP's own models over ERCOT's public reports, run on your machine. ERCOT has not
> reviewed or endorsed them. Do not use them for operational, planning, investment or trading decisions. Every result
> they print or save carries this notice.

## Your report files

Put the files in one or more folders and name them in `CHATLMP_MARKET_ERCOT_REPORTS` (several separated by `:`;
default `$CHATLMP_DATA/market-ercot/reports`). Any layout works: each file is recognised by the report token ERCOT
writes into its download name, so keep the names ERCOT gives them. What the tools derive goes in subfolders of this
package's own folder, `$CHATLMP_DATA/market-ercot` (`backcast/`, `forecast/`, `tables/`), never beside your files.

| Report | ERCOT id | File name holds | Read by |
|---|---|---|---|
| 60-Day DAM Disclosure Reports | NP3-966-ER | `60_Day_DAM_Disclosure` | back-cast: the offers, bids, awards and resource limits it re-clears |
| DAM Settlement Point Prices | NP4-190-CD | `DAMSPNP4190` | both: hub and load-zone prices (the forecast's recent days, the back-cast's HB_BUSAVG) |
| Historical DAM Load Zone and Hub Prices | NP4-180-ER | `DAMLZHBSPP_<year>` | both: the yearly history |
| DAM System Lambda | NP4-523-CD | `DAMSYSLAMBDANP4523` | both: the λ target and the back-cast's λ score. ERCOT keeps about a month online: keep every file |
| DAM Shadow Prices | NP4-191-CD | `DASPBCNP4191` | the constraint layer's history; the back-cast reports the count of binding constraints beside its scores |
| DAM Ancillary Service Plan | NP4-33-CD | `ASPLANNP433` | back-cast `inferred-asdc`: the AS demand curves' plan |
| DAM AS Demand Curves | NP4-212-CD | `ASDCNP4212` | back-cast `inferred-asdc` (optional: rebuilt from the plan without it) |
| AS quantities workbook | NP3-783-M | `AS Quantities` | back-cast `inferred-asdc` for days with no NP4-33-CD file (`backcast asplan WORKBOOK`) |
| Wind Power Production, hourly averaged actual and forecast | NP4-732-CD or NP4-742-CD | `WPPHRLYAVGACTNP4732`, `WPPHRLYAVGACTGEONP4742` | STWPF as of the issue: the physical simulation (either report) and the constraint layer (NP4-742-CD) |
| Solar Power Production, hourly averaged actual and forecast | NP4-737-CD or NP4-745-CD | `PVGRHRLYAVGACTNP4737`, `PVGRHRLYAVGACTGEONP4745` | STPPF as of the issue: the physical simulation (either report) and the constraint layer (NP4-745-CD) |
| Seven-Day Load Forecast by Weather Zone | NP3-561-CD | `LFCWEATHERNP3561` | constraint layer: the load forecast where EIA-930 has none, put on EIA-930's level over the days before that have both |
| Seven-Day Load Forecast by Forecast Zone | NP3-560-CD | `LFCCONGESTNP3560` | constraint layer: forecast-zone loads |
| Actual System Load by Forecast Zone | NP6-346-CD | `ACTUALSYSLOADFZNP6346` | constraint layer: zone shares where no NP3-560-CD vintage exists |
| Hourly Resource Outage Capacity | NP3-233-CD | `HRLYRESOUTCAPNP3233` | constraint layer: outage features |
| Settlement Points List and Electrical Buses Mapping | NP4-160-SG | `SP_List_and_EB_Mapping` | constraint layer: each station's load zone |
| EIA-930 BALANCE files | EIA | `EIA930_BALANCE_<year>_<half>.csv` | forecast `ridge_lf`, the physical simulation and the constraint layer: ERCOT's day-ahead load forecast as EIA archives it, and wind and solar generation (public domain); also read from `$CHATLMP_DATA/eia930` |
| Henry Hub daily spot | EIA | `RNGWHHDd.xls` | forecast (optional): the gas feature. EIA republishes it with its suppliers' permission: your own download, never redistributed |

**ERCOT's terms.** ERCOT's website Terms of Use (www.ercot.com/help/terms, item 5, quoted in the repository's
THIRD_PARTY.md) allow raw data from the public website to be used, reproduced and redistributed in compilations, charts
and analyses, and say ERCOT does not guarantee their accuracy. A note made when the package was written also says the
Data Access Portal's terms allow each report to be downloaded at most three times in 12 months; that part was not
checked against ercot.com, so read the current terms yourself before you download a report or publish a figure from
one. Nothing here downloads a report for you: download each by hand,
once, and keep it.

## The back-cast

```
uv run --package chatlmp-market-ercot python -m chatlmp_market_ercot.backcast reports   # what your folders hold
uv run --package chatlmp-market-ercot python -m chatlmp_market_ercot.backcast flags     # parse every package, infer AS headroom
uv run --package chatlmp-market-ercot python -m chatlmp_market_ercot.backcast day 2026-09-15 --hours 9-10
uv run --package chatlmp-market-ercot python -m chatlmp_market_ercot.backcast run --plan lambda   # every day with a published λ
uv run --package chatlmp-market-ercot python -m chatlmp_market_ercot.backcast score
```

A command whose files are missing says which and stops. `day` takes any Operating Day you have a package for.

- **What is re-cleared:** one energy balance per hour co-optimised with the five AS products (Reg-Up, Reg-Down, RRS,
  ECRS, Non-Spin), so the result is a System λ and five MCPCs. Commitments and blocks come from the disclosed awards;
  offer and bid curves are piecewise linear between the submitted points. There is no network: a copper plate.
- **Variants:** `curve` caps energy + up-AS at the energy curve's top, `hsl` at HSL, `inferred` (the default) uses HSL
  only for resources whose disclosed awards ever exceed the curve top (`flags`, over every package you have), and
  `inferred-asdc` buys AS against ERCOT's AS demand curves (from RTC+B, 2025-12-05).
- **The harness** is the shared markets layer's (`chatlmp_markets.backcast`): each stored hour carries a stamp of the
  code it depends on (derived from the import graph), the variant's options and the day's inputs, so a change re-clears
  exactly what it touches; days are stored crash-safe under `$CHATLMP_DATA/market-ercot/backcast/results/<variant>/`.
- **The ladder** (`backcast/ladder.py`):

  | Rung | Here |
  |---|---|
  | E0 | report-only: HB_BUSAVG against the published λ in hub-agree hours (the stand-in E2 uses where no λ is published) |
  | E1 | not built here (its inputs, DAM bus LMPs and shadow prices, are ERCOT public reports) |
  | E2 | the copper plate: λ against the published λ and against HB_BUSAVG in hub-agree hours, the MCPCs, dispatch against the awards, and two controls over every settlement-point price the disclosure carries for the hour (every point at λ; each point keeping last hour's or yesterday's congestion adder) |
  | E3 | **not available**: a nodal re-clear needs each published binding constraint mapped onto a network model's branches and each settlement point placed on a bus. The public `ercot-osm` case is built from OpenStreetMap and EIA data and carries no ERCOT station or bus identity to map them by |

  Hour classes: flagged (2025-12-05 to 2026-01-08, when ERCOT's own SCED was non-optimal), scarcity (λ or HB_BUSAVG at
  $1,000 or more, or an AS product short), uncongested (the five hubs within $0.10), peak (hours ending 17 to 21),
  normal. The bars hold λ to a median of $0.05 and an MAE of $0.15 in uncongested hours, each MCPC to an MAE of $0.50
  and dispatch to 0.5% of the awarded MW. In a congested hour the DAM's λ is not a copper plate's price, so λ is scored
  there too but without a bar.

## The forecast

```
uv run --package chatlmp-market-ercot python -m chatlmp_market_ercot.forecast build      # your files into tables (first)
uv run --package chatlmp-market-ercot python -m chatlmp_market_ercot.forecast backtest   # every method, every day since 2012
uv run --package chatlmp-market-ercot python -m chatlmp_market_ercot.forecast day        # the next Operating Day
uv run --package chatlmp-market-ercot python -m chatlmp_market_ercot.forecast day 2026-10-20   # a replay, beside the published DAM
```

- **As of the 09:00 issue on the day before:** DAM prices through the day before, Henry Hub (when you have EIA's file)
  for trade dates at least 8 days before the issue, ERCOT's day-ahead load forecast for the day and the day before
  (EIA-930), and the calendar. A test overwrites the target day and every later day with garbage and checks that no
  forecast up to it changes.
- **Methods:** yesterday's DAM, the same day last week, a ridge per series and hour on lagged prices, gas and the day
  of the week (364-day window, refit weekly), and the ridge with the load forecast. `--no-gas` leaves Henry Hub out.
  When EIA-930 has no load forecast for the target day yet, the ridge with load forecast has none for it.
- **System λ** is published only as far back as your NP4-523-CD files go. Before that the series is spliced with
  HB_NORTH for features and training, and only hours with a published λ on the day, the day before and a week before
  are scored.
- **The scoreboard** (`$CHATLMP_DATA/market-ercot/forecast/scoreboard.json`): MAE, RMSE, median error, bias, rMAE
  against last week, skill against yesterday and a Diebold-Mariano test, by window (since 2024, last 365 days,
  post-RTC+B, the days with a published λ, full history) and regime (normal hours, evening peak HE17-21, spike hours
  over $250).

## The constraint layer: which constraints bind tomorrow

```
uv run --package chatlmp-market-ercot python -m chatlmp_market_ercot.forecast constraints       # the backtest board
uv run --package chatlmp-market-ercot python -m chatlmp_market_ercot.forecast constraints-day   # the next Operating Day
```

Layer B forecasts which (monitored element, contingency) pairs bind in each hour of the next DAM day, and how hard,
from your NP4-191-CD history (merged into `$CHATLMP_DATA/market-ercot/forecast/constraints/`, so it outlives your
older files) and the day's as-of conditions: load, forecast-zone load, wind, solar, net load and outages, each the
newest vintage public at the 09:00 issue, with stated fallbacks where you kept no vintage (`forecast/conditions.py`).
A pooled logistic regression gives P(bind) and a ridge the shadow price given binding; pairs never seen binding
before are misses by construction. Both are refit for every test day on the days before it, and the board scores them
against persistence (the same hour yesterday) and recurrence on the same pair-hours, by regime (chronic, episodic, new
pairs; evening and other hours). Only days your files report are scored: a missing file is an unknown day, never a
day nothing bound. The board holds aggregates only; `constraints-day` prints the pairs by the names in your files
and stores none.

## The physical simulation on the public case

```
uv run --package chatlmp-market-ercot python -m chatlmp_market_ercot.forecast physical   # every day your wind files allow
```

Each hour of an Operating Day is dispatched by the `ercot-osm` case's DC-OPF with that hour's forecasts, as of the
09:00 issue the day before: ERCOT's day-ahead load forecast (EIA-930) spread over the case's load buses in its build
hour's proportions, and wind and solar at ERCOT's STWPF and STPPF from the newest posting before the issue. Everything
else is the case as built: EIA-860 units at fuel-based costs (no offers, no unit commitment, no ancillary services),
the DC ties at the build hour's schedules, typical ratings, no contingencies. Hub prices are this package's
approximation of ERCOT's hubs (the mean price of the case's 345 kV buses in each hub's region). The scores set the
case's hub prices against the published DAM, beside the price methods' errors on the same hours. An hour whose DC-OPF
relaxed branch limits says how many in its status, and the score counts those hours. It needs a case you built
(`python -m chatlmp_market_ercot build`, `docs/markets/ercot.md`); `--case DIR` names another case folder.

## Publishing a figure

Every figure these tools compute stays on your machine, and every board says `publishable: false`. Read ERCOT's
current terms before you publish one (the paragraph above says what is known of them, and that it is unverified); a
figure that also uses Henry Hub rests on EIA's supplier permission too. Publishing is a separate, deliberate step of
yours.

## What is not here

- **The nodal back-cast (E3)**, as above.
- **Bus prices from the forecast constraints.** Drawing them on the map needs ERCOT's settlement points placed on the
  network, which the public case cannot do.
- **Prediction bands and a UI.** The tools are command-line only.
