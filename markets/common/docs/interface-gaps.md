# Interface gaps found by the market packages

The first market packages were built against interface version 1, and each reported the interface gaps it worked
around: in its `params/KEYS.md`, in its `market.py` and `rules/`, and in its `AGENTS.md`. This page collects those gaps,
the change made or proposed for each, and whether that change is additive or breaking under
[Changing a frozen interface](interfaces.md#changing-a-frozen-interface). The market packages in this repository are
PJM, MISO, SPP, NYISO, CAISO and IESO; this page records the gaps PJM, MISO and NYISO raised, and lists a gap another
market raised as "another market".

- **Additive changes are implemented** in interface version 2 ([Interface version 2](interfaces.md#interface-version-2)).
  Each has a test in `tests/test_interface_v2.py`.
- **Breaking changes are proposals only.** `docs/interfaces.md` lets a breaking change merge only with the
  maintainers' approval, so none is implemented. Each proposal gives the migration a market package would need.

**How v1 callers were checked.** `tests/test_interface_v2.py` holds the current surface against the v1 surface pinned
in `tests/frozen_surface.json`: no name or field removed, new fields only after the v1 fields and with defaults, every
v1 `Literal` value still allowed. Each market package's own suite ran against this package at version 1 and at version
2 with identical results.

## The gaps

"Also" lists markets that hit the gap without reporting it as an interface gap: they read the value on one build day.

| # | Gap | Markets | Workaround | Change | Kind | Status |
|---|---|---|---|---|---|---|
| G1 | `PenaltyClass.bands` hold numbers, not dated parameter keys | PJM, another market; also MISO, NYISO | **PJM:** `build(as_of)` reads `tcpf.*` on one day. **MISO** (`schedules.penalty_classes(day)`) and **NYISO** (`tsc_graduated`): read per build day. | `PenaltyClass.band_keys`: (from, key) pairs. `model.dated.resolve(market, table, day)` fills `bands` on a day, and `dated_keys` lists the keys. `clearing.bands` refuses an unresolved class. | additive | implemented |
| G2 | Product numbers are not keys (`response_min`, `duration_h`) | another market; also PJM, MISO, NYISO | Read on the build day. | `Product.response_key` and `duration_key` (minutes), filled by `resolve`. | additive | implemented |
| G3 | One duration per product | another market | A product whose duration differs between processes holds one of them. | `Product.durations` (hours per process), `duration_keys` (per process), `duration_in(process)`. | additive | implemented |
| G4 | A product must have a response window | another market | A stand-in value. | `response_min=None` is allowed (a looser check). | additive | implemented |
| G5 | A market's structure changes by date, but the registry serves one `MARKET` | PJM, MISO, NYISO, another market | **PJM:** `build(as_of)`, which refuses days before the fast-start split. **MISO, NYISO:** `build(as_of)`, with `MARKET` built on one day. | An optional `MARKET_ON(day)` in the plug-in module. `registry.on(id, day)` calls it (cached, checked) and `registry.dated(id)` says whether it exists. | additive | implemented |
| G6 | `Area` has no dated membership | another market | A date-free `Market` holding every area any row names. | `Area.active`: a key whose value is true, false, or the list of processes the area clears in. `active_areas(market, table, day, process)`; a day without a row means out. | additive | implemented |
| G7 | A product cannot be symmetric | MISO, NYISO | **MISO:** regulation is `"up"`, with the down obligation noted. **NYISO:** regulation is left out of the `Market`; `rules/regulation.py` holds its curve. | `Product.direction="symmetric"`. | additive | implemented |
| G8 | A pass cannot carry commitments across chains (day-ahead into real time) | MISO, NYISO, another market | **MISO:** LAC's commitment is `free` (it carries DA and RAC). **NYISO:** RTC is `free`, and DA commitments are fixed inputs. | `Pass.carry_da`: the DA passes whose commitments a real-time pass honours. Only `rt_chain` passes may set it, and each entry must be a DA pass. `clearing.PassGraph` reads it. | additive | implemented |
| G9 | No weight rule for same-interval load | PJM, NYISO | **PJM:** `load_lagged`, lag `"same_interval"`. **NYISO:** `load_lagged`, lag `"none (same interval)"`. | Rule `load_same_interval`, priced by `clearing.weights` on the interval's loads. | additive | implemented |
| G10 | No lag grammar | NYISO, PJM, another market | **NYISO:** `"none (same interval)"`. **PJM:** `"same_interval"`. v1's `aggregates_from_params` and `lag_day` refused anything but `OD-<n>`. | `refs.parse_lag`: `OD-<n>`, `same_interval`, `latest`. `lag_day` and `aggregates_from_params` accept all three; `refs.unparsed_lags` lists the rest. Enforcing the grammar is B1. | additive | implemented |
| G11 | No weight rule for hourly input weights the market does not publish | another market | A stand-in rule. | Rule `input`: fitted weights, given to `clearing.weights` as `values=`. | additive | implemented |
| G12 | A component cannot be derived from other columns or rows | MISO, NYISO, another market | **MISO:** the adapter adds `MEC` = LMP − MLC − MCC (`rules/decompose.py`). **NYISO:** the adapter adds the reference row's LBMP as `Reference Bus LBMP` (`rules/components.py`). | `Component.derived`: `"remainder"` or `"row:<location>"`. `derive_columns(...)` adds the columns. The market checks that a `row:` location exists and that each source has at most one remainder. | additive | implemented (a row in another source is R1) |
| G13 | No record for aggregate-injection rows | MISO, NYISO, another market | **MISO:** the RDT lives in `rules/rdt.py`, whose `aggregate_row` raises. **NYISO:** `proxy_external.dni_rows` raises. | `InjectionRow` (kinds `transfer`, `nisl`, `interchange`, `other`) and `Market.injection_rows`, checked against sets, links and penalty classes. `clearing.injection_rows_from_market` builds `Row(kind="aggregate")`s. | additive | implemented |
| G14 | `Link.nisl` is per link, while a net-interchange limit is one system row | another market | Every link names the shared key, and the engine merges them (`links_from_market` does). | One `InjectionRow(kind="nisl", delta=True)` over every intertie (G13). Retiring `Link.nisl` is B3. | additive | implemented |
| G15 | No defined form for series and builder references in key fields | PJM, MISO, NYISO, another market | Each wrote its own form and its own test. **PJM:** `pjm.reserves:<family>` (a key × MSSC builder). **MISO:** `series:`, `registry:`, with the `SERIES` and `REGISTRIES` catalogues. **NYISO:** `series.` and `nyiso.` builders. | `model.refs`: `key:`, `series:`, `registry:`, `builder:`, or a bare key (v1's meaning kept). `references(market)` lists them; `Resolver(table, series, registry, builders)` has `value`, `members`, `known` and `unresolved`. Enforcing the grammar is B2. | additive | implemented |
| G16 | No dated membership loader behind `LocationSet.members` and `WeightSet.members` | PJM, MISO, another market | **PJM:** `rules/subzones.members` raises `NeedsEngine`. **MISO** (`registry:`): names tables that nothing reads. | `Resolver.members(text, day)` reads a `registry:` reference through `nodes.NodeRegistry.weights` (new: `has_aggregate`), or a key's list or map. | additive | implemented |
| G17 | Link limits hold one key, but some limits are seasonal or published hourly | NYISO, another market | **NYISO:** `series.interface.<bus>.*` names that no v1 code resolves. | Limits may be references (G15). `links_from_market(..., resolve=)` resolves them through a `Resolver`. | additive | implemented |
| G18 | No market timeline fields | PJM, MISO, NYISO, another market | **PJM:** a `Timeline` dataclass and `timeline()`. **MISO:** a `TIMELINE` mapping. **NYISO:** `rtc_rtd.timing()`. | `ProcessClock(process, interval, cadence, deadlines)` in `Market.clock`, `Market.time_base`, `clock_on(market, table, day)`. | additive | implemented |
| G19 | No slot for a DC tie's turn-around factor | another market | The tie has no ramp and no turn-around. | `Link.turnaround` (a key), read by `links_from_market` when set. | additive | implemented |
| G20 | A proxy link's far area cannot say it has no balance row | NYISO | The external areas' `energy_name` says "no balance row of its own"; proxy locations sit in NYCA. | `Area.balance=False`. Only `proxy` and `radial_intertie` links may join such an area. | additive | implemented |
| G21 | No dual kind or flag for a dual outside the LMP | PJM | `rules/stability.generator_caps` raises; nothing marks a stability cap's dual as outside the LMP. | `Dual.in_lmp` (default True), kind `unit_cap`, `PriceOutput.outside_lmp`. The unit-cap row in the clearing engine is engine work, not interface. | additive | implemented |
| G22 | No mileage requirement kind | another market | The requirement raises `NeedsEngine`. | `Requirement.kind="mileage"`. Mileage rows in the engine are still to build: the reserve framework prices mileage as a cost adder (`ReserveOffer.mileage_price`), and `requirements_from_market` refuses this kind. | additive | implemented (record only) |
| G23 | No horizon on passes and runs | another market; also NYISO, MISO, PJM | Read the horizon keys but cannot place them. | `Horizon(key, unit)` on `Run.horizon` (look-ahead) and `Pass.horizon` (study period); unit `steps` (a list of minutes per interval) for unequal intervals. | additive | implemented |
| G24 | No requirement over a family of regions defined by data | another market | One generic set stands for several regions. | `LocationSet.family=True`: `members` names the data giving {region: members}. A requirement over a family is one row per region, its quantity resolved with `region=`. `requirements_from_market` refuses it for now; a market package builds each region's `ReserveRequirement`. | additive | implemented (record only) |

**Not interface gaps** (also reported by the packages, and kept in their own `KEYS.md`):
- **Missing or late-dated parameter rows**, which are each market's own data.
- **Engine features the packages wait for:**
  - reserve builders and per-product price caps on summed duals;
  - multi-interval look-ahead;
  - RTC's external interface congestion (a market package adds it to the proxy's components before
    `externals.proxy_prices`);
  - unit-cap rows;
  - mileage rows.

## Residual gaps (v2 narrows, does not close)

**R1. A derived row in another source.**
- **Where:** NYISO's zonal files take the reference LBMP from the generator file.
- **Why v2 does not close it:** `derive_columns` reads one frame.
- **Proposal (additive, for a later version):** `"row:<location>@<source>"`, with `derive_columns(..., others={source:
  frame})`.
- **Until then:** derive on the source that holds the row, and join.

**R2. An area whose membership differs by process.**
- **Where:** a market whose areas join the day-ahead and real-time processes separately keeps one key per process,
  while `Area.active` names one key.
- **Proposal:** a table row per area listing its processes (a parameter change, not an interface one). Or, additive,
  `Area.active` keys per process.

## Breaking changes: proposals awaiting the maintainers

Each of these would refuse markets the packages build today, so `docs/interfaces.md` keeps them out of version 2.
The compatibility path is the same for each: version 2 ships the reader and the report (`parse_lag`,
`unparsed_lags`, `Resolver.unresolved`, `InjectionRow`), packages migrate at their own pace, and a later version
enforces the rule once every package's `unresolved` list is empty.

### B1. Enforce the lag grammar when a `WeightSet` is built

**Why:** a lag outside the grammar fails only later, in `aggregates_from_params` or `lag_day`. The refusal should
come at the market package's import.

**Breaks:** a weight set whose lag is outside the grammar: NYISO's `"none (same interval)"`, for one.

**Migration:**

| Market | Change |
|---|---|
| NYISO | rule `load_same_interval` and no lag (or `load_lagged` with lag `"same_interval"`) |
| PJM, MISO | none |

### B2. Enforce the reference grammar

**Why:** every key field would be checked, in each package's tests or at registry load, against a resolver. Each
field must hold a key of the market's table or a `series:`, `registry:` or `builder:` reference that the package
declares.

**Breaks:** every package that writes dotted series or registry names.

**Migration:**

| Market | Change |
|---|---|
| NYISO | `series.<x>` → `series:<x>`; `nyiso.<x>` → `builder:nyiso.<x>` |
| PJM | `pjm.reserves:<family>` → `builder:pjm.reserves.<family>` (the same for its curve) |
| MISO | already in the grammar; it declares its catalogues to a `Resolver` |

### B3. Retire `Link.nisl` in favour of `InjectionRow(kind="nisl")`

**Why:** one form for one system row.

**Breaks:** a market whose links name a shared net-interchange limit key.

**Migration:** the market drops `nisl=` from its links and adds one row:

```python
InjectionRow("nisl", "nisl", limit="interchange.nisl_limit", reverse_limit="interchange.nisl_limit",
             links={link.id: 1.0 for link in links}, delta=True, component="nisl")
```

**Warning:** until B3, never use both `nisl=` on the links and the `InjectionRow`. `links_from_market` would add a
second, identical row.

### Breaking alternatives considered and rejected

- **Make `PenaltyClass.bands` and `Product.response_min` hold keys in place.** This changes a field's meaning under
  an unchanged name, which the rules forbid. `band_keys` and `response_key` are used instead.
- **Let `Pass.carry_from` name a pass of the other chain.** That changes `carry_from`'s meaning, and pass ids of the
  two chains are unique only together. It also allows one source only, while MISO's LAC carries two. `carry_da` is
  used instead.
- **Make aggregate-injection rows a `Link` kind.** A link joins two areas, and MISO's RDT sits inside one area.
  `InjectionRow` is used instead.

## Migration notes: what each market package can drop on v2

Nothing is required: every v1 workaround keeps working.

### PJM

- **Penalty classes:** `band_keys=((0, "tcpf.da_dispatch_run"),)` and so on for each class.
- **Products:** `response_key` = `reserve.sync_response_time` / `reserve.secondary_response_time`.
- **By day:** `MARKET_ON = build` replaces serving only `AS_OF`. `build` still refuses days before the dispatch and
  pricing split, and `registry.on` reports that refusal.
- **Reference weights:** rule `load_same_interval` instead of `load_lagged` + `"same_interval"`. The old lag already
  parses, so this is optional.
- **Reserve builders:** `Requirement.quantity` `builder:pjm.reserves.<family>` and curve
  `builder:pjm.reserves.two_step`.
- **Sub-zone:** `rules/subzones.members` becomes `Resolver.members` on the sub-zone list once the package's adapters
  supply it.
- **Stability caps:** they publish `Dual(kind="unit_cap", in_lmp=False)`. The row itself still waits for the engine.
- **Timeline:** `Timeline` and `timeline()` become `Market.clock` (`ProcessClock("da", "settlement.da_interval",
  deadlines={"bid_close": "clock.da_bid_close", ...})`) and `time_base="EPT"`.
- **Horizons:** `Run.horizon` from `clock.it_sced_horizon`; `Pass.horizon` from `clock.da_horizon_rsc`.

### MISO

- **Regulation:** `Product("reg", "symmetric", ...)`. Drop the "up, down noted" workaround.
- **MEC:** `Component("energy", ..., derived={s: "remainder" for s in PRICE_SOURCES})`, and adapters call
  `derive_columns` instead of `rules/decompose.derive_mec`. E0's one-energy-per-area check is MISO's constancy
  test, so `mec_check` is optional.
- **RDT:** `rules/rdt.aggregate_row` becomes a row in `Market.injection_rows`, built through
  `clearing.injection_rows_from_market`:

  ```python
  InjectionRow("rdt", "transfer", limit="rdt.limit.north_to_south", reverse_limit="rdt.limit.south_to_north",
               sets={"north_central": 1.0}, penalty="rdt", published=("RDT_MW_SO", "RDT_SO_MW"))
  ```

  Use `members="registry:region_membership"` with inferred per-node coefficients when they differ from 1.
- **LAC:** `Pass("lac", ..., carry_da=("da_market", "da_rac"))`.
- **Penalty classes:** `schedules.penalty_classes(day)` → `band_keys` + `resolve`.
- **Products:** `response_key` on each product.
- **By day:** `MARKET_ON = build`.
- **Timeline:** `TIMELINE` → `Market.clock` and `time_base="EST"`.
- **LAC horizon:** `Run("lac_scuc", horizon=Horizon("lac.horizon", ...))`.
- **References:** `SERIES` and `REGISTRIES` become a `Resolver(series=..., registry=...)`, and `Resolver.unresolved`
  replaces the package's own "every reference resolves" test.

### NYISO

- **Regulation:** `Product("regulation", "symmetric", ...)` in a requirement with the `rules/regulation` curve.
  Drop the "blocked" note.
- **Energy:** `derived={"damlbmp_gen": "row:NYISO_LBMP_REFERENCE", "realtime_gen": "row:NYISO_LBMP_REFERENCE"}`.
  The zonal sources still join the reference row from the generator file (R1).
- **RTC:** `Pass("rtc", ..., carry_da=(<the DA pass whose commitments RTC honours>,))`. Drop "DA commitments as
  fixed inputs".
- **Zone weights:** rule `load_same_interval`, with the lag `"none (same interval)"` dropped.
- **External areas:** `Area(..., balance=False)`. Drop the `energy_name` note.
- **DNI rows:** `InjectionRow(kind="interchange")` once their rows are sourced. `proxy_external.dni_rows` stays a
  stub until then.
- **Proxy links:** `externals.proxy_rows` turns the `proxy` links with `balance=False` far areas into limit rows on the
  proxy buses, and `externals.proxy_prices` applies the non-competitive floors.
- **Pass driver:** `clearing.PassGraph`, with `Carry(exclude=<Pass 2's fixed-block units>, others="p1")` on Pass 5.
- **References:** `series.*` → `series:*`; `nyiso.*` builders → `builder:nyiso.*`.
- **Horizons:** `Horizon("timeline.rtc.horizon_min", "min")` on RTC; RTD's from `timeline.rtd.horizon_min`.
- **Timeline:** `rtc_rtd.timing()` → `Market.clock`.
