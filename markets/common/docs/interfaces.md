# Frozen interfaces

This page lists the interfaces of `chatlmp-markets` that every market package builds against (one package per market:
in this repository `chatlmp-pjm`, `chatlmp-miso`, `chatlmp-spp`, `chatlmp-nyiso`, `chatlmp-caiso` and `chatlmp-ieso`,
plus ERCOT's `chatlmp-market-ercot`, a case package that defines no `markets` market). They are frozen: a package may
rely on everything this page lists, and a change follows [Changing a frozen interface](#changing-a-frozen-interface).

The interface version is `chatlmp_markets.INTERFACE_VERSION` (now `5`). Version 2 is a superset of version 1: it
only adds names, trailing record fields with defaults, and allowed values ([Interface version 2](#interface-version-2)).
Version 3 removes and renames nothing of version 2 either, but it changes meanings and tightens checks, so it is
breaking by rule 2 of [Changing a frozen interface](#changing-a-frozen-interface). Version 4 changes meanings, tightens
checks, makes four kinds of call need an argument and returns no barred research row. In version 5 the network builds
read public inputs only. Each version's list is under [Changes](#changes).
`tests/frozen_surface.json` pins every exported name, every record field and every allowed value of a `Literal` field,
and `tests/test_frozen_surface.py` fails when one changes. Its `v1` section is version 1 as frozen, and
`tests/test_interface_v2.py` checks that the current surface only adds to it.

| Interface | Module | Section |
|---|---|---|
| Plug-in and market registry | `chatlmp_markets.plugin`, `chatlmp_markets.registry` | [Plug-in and registry](#plug-in-and-registry) |
| Data model | `chatlmp_markets.model` (re-exported as `chatlmp_markets.*`) | [Data model](#data-model) |
| Price components and the E0 check | `chatlmp_markets.model.components` | [Price components](#price-components) |
| Parameter tables | `chatlmp_markets.params` | [Parameter tables](#parameter-tables) |
| Timeline | `chatlmp_markets.timeline` | [Timeline](#timeline) |
| Clearing core | `chatlmp_markets.clearing`, `chatlmp_markets.losses` | [Clearing core](#clearing-core) |
| Reserve framework | `chatlmp_markets.clearing` (`clearing/reserves.py`) | [Reserve framework](#reserve-framework) |
| Look-ahead | `chatlmp_markets.clearing` (`clearing/lookahead.py`) | [Look-ahead](#look-ahead) |
| Runs and fast-start pricing | `chatlmp_markets.clearing` (`clearing/runs.py`, `clearing/fast_start.py`) | [Runs and fast-start pricing](#runs-and-fast-start-pricing) |
| Pass orchestration and external areas | `chatlmp_markets.clearing` (`clearing/passes.py`), `chatlmp_markets.externals` | [Passes and external areas](#passes-and-external-areas) |
| Back-cast harness and the market hour-model protocol | `chatlmp_markets.backcast` | [Back-cast harness](#back-cast-harness) |
| The exactness ladder, E0 and E1, and network-at-the-point inference | `chatlmp_markets.backcast`, `chatlmp_markets.infer` | [E0 and E1](#the-exactness-ladder-e0-and-e1) |
| Masked-supply back-cast, commitment inference and rung E2 | `chatlmp_markets.backcast` (`masked`, `commitment`, `e2`) | [Masked-supply back-cast](#masked-supply-back-cast) |
| Node matching | `chatlmp_markets.nodes` | [Node matching](#node-matching) |
| Market data for the generic ops | `chatlmp_markets.data` | [Market data and the generic ops](#market-data-and-the-generic-ops) |
| What every generic op's help states | `chatlmp_markets.commands.common` (`NOTE`, `notes`, `ALL_NOTES`) | [Market data and the generic ops](#market-data-and-the-generic-ops) |
| Mitigation steps (forward what-ifs only) | `chatlmp_markets.clearing.mitigation` | [Mitigation steps](#mitigation-steps) |
| Fundamental supply stack | `chatlmp_markets.backcast.fundamental` | [Fundamental supply stack](#fundamental-supply-stack) |
| Version 2: dated keys, references, derived columns, injection rows, the clock, markets by day | `chatlmp_markets.model` (`refs`, `dated`), `chatlmp_markets.registry`, `chatlmp_markets.clearing` | [Interface version 2](#interface-version-2) |
| Research records | `chatlmp_markets.research` | [Research records](#research-records) |
| Network calibration | `chatlmp_markets.network` | [Network calibration](#network-calibration) |
| Area assignment and the interconnection cores | `chatlmp_markets.network.assign`, `.east`, `.slices`, `.west` | [Area assignment](#area-assignment-and-the-interconnection-cores) |
| Shared test kit | `chatlmp_markets.testing` | [Shared test kit](#shared-test-kit) |

## Plug-in and registry

chatlmp-markets is the core plug-in `markets` (`chatlmp_markets/plugin.py`, entry point `markets =
"chatlmp_markets.plugin"` in the `chatlmp.plugins` group). It has `requires=()` and adds one doctor input
(`markets_packages`, plus one `<id>_archive` per loaded market that reads one) and one feature
(`markets.registry`). It also registers the generic `markets.*` ops and one route
([Market data and the generic ops](#market-data-and-the-generic-ops)), the network release's `markets.fetch` and
`markets.build` and the verifier `markets.verify`; it registers no case (each market package registers its own through
`release.cases.ReleaseCase`; the interconnection cores `east-osm` and `west-osm` are build inputs no package opens), and
no tool or session kind.

**The `market` session kind is not registered here.** Another plug-in may own it, and the core refuses two owners of
one session kind.

**A market package** is a plug-in named after the market, with `requires=("markets",)`, whose plug-in module has a
`MARKET` attribute: a `chatlmp_markets.Market`, or a function of no arguments returning one (called once, on the
registry's first use). Its id must equal the plug-in's name.

```python
# src/chatlmp_pjm/plugin.py
from chatlmp.plugins import Plugin

PLUGIN = Plugin(name="pjm", title="PJM", requires=("markets",))

def MARKET():
    from .market import MARKET
    return MARKET
```

```toml
# its pyproject.toml
[project.entry-points."chatlmp.plugins"]
pjm = "chatlmp_pjm.plugin"
```

**A market whose structure changes by date** (v2) may also define `MARKET_ON`, a function of one operating day
returning that day's `Market` ([Markets by day](#markets-by-day)).

**The registry** (`chatlmp_markets.registry`) walks the core's `plugins.loaded()` in load order and collects each
`MARKET` from the plug-ins that require `markets`. No new core hook is needed.

| Function | Returns |
|---|---|
| `markets()` | `{market id: Market}`, in plug-in load order |
| `ids()`, `get(id)` | the ids; one market (a `KeyError` names the loaded ones) |
| `owners()` | `{market id: plug-in name}` |
| `reset()` | forget the collected markets (tests; `chatlmp.plugins.reset()` also invalidates them) |
| `on(id, day)` (v2) | the market as defined on an operating day: its `MARKET_ON(day)` (once per day, cached), else its `MARKET` |
| `dated(id)` (v2) | whether the market defines `MARKET_ON` |

`MarketRegistryError` (a `chatlmp.plugins.PluginError`) refuses:
- a `MARKET` that is not a `Market`;
- a `MARKET()` that raises;
- a market whose id is not its plug-in's name;
- two plug-ins defining one market.

**Switching markets on and off** uses the core's own switch. `CHATLMP_PLUGINS=` (set and empty) loads no plug-in, so
no market. `CHATLMP_PLUGINS=chatlmp_markets.plugin,chatlmp_pjm.plugin` loads exactly those. Unset, every installed
plug-in loads through its entry point (`markets`, and each market package installed beside it).

`chatlmp doctor` lists the plug-in under `plugins`, and its inputs and features with `"plugin": "markets"`:
- **`markets_packages`** is missing until at least one market plug-in is loaded. It is needed for `markets.registry`.
- **`<id>_archive`** names the folder a market's files are read from (the ones you download yourself) and what is
  missing there.

## Data model

`chatlmp_markets.model` holds the records of the market data model. Every record is a frozen dataclass, and construction
freezes its containers: a list or tuple becomes a tuple, a set a `frozenset`, a dict a hashable `FrozenMap`. So a
`Market` cannot change after it is built, and two equal markets hash alike. `Literal` fields are checked on
construction, so a typo fails at the market package's import. A failure raises `ModelError`, naming the market, the
record and the rule.

| Record | Fields (defaults in brackets) |
|---|---|
| `Citation` | `doc, version, section, url [None]`; the first three non-empty |
| `Param` | `market, key, value, effective_from, effective_to, cite, confidence, note [""], unit [""]` |
| `Reference` | `kind ("bus" or "weights"), bus [None], weights [None]` (a WeightSet id) |
| `Area` | `id, interconnection, reference_da, reference_rt, energy_name`; v2: `active [None]` (a key), `balance [True]` |
| `Link` | `id, kind, a, b, limit_ab, limit_ba, loss [None], ramp [None], nisl [None]`; limits, ramp and NISL are parameter keys; v2: `turnaround [None]` (a key) |
| `Location` | `id, kind, area, weights [None]` |
| `LocationSet` | `id, within [()], relation ["nest"], members [None], title [""]`; v2: `family [False]` |
| `WeightSet` | `id, rule, members, lag [None]`; `load_lagged` needs `lag` (e.g. `"OD-7"`); v2 rules `load_same_interval`, `input` |
| `Product` | `id, direction, response_min, online, offline, duration_h [None], mileage [False]`; v2: direction `symmetric`, `response_min` may be None, `response_key [None], duration_key [None], durations [{}], duration_keys [{}]` |
| `Requirement` | `id, products, locations, sense, quantity, curve, kind ["cumulative"]`; v2 kind `mileage` |
| `PenaltyClass` | `id, bands, basis, collective [False], external [None]`; v2: `band_keys [()]` |
| `Run` | `id, role, transforms, penalties, integers, from_run, publishes`; v2: `horizon [None]` (a `Horizon`) |
| `Pass` | `id, demand, commitment, carry_from, runs, mitigation, sets_prices, process [None]`; v2: `carry_da [()], horizon [None]` |
| `Rung` | `id ("E0" to "E4"), metric, bar, needs [()], config [{}]` |
| `Component` | `id, source_names, sign` ([Price components](#price-components)); v2: `derived [{}]` |
| `Market` | `id, title, display_tz`, then every collection [()]: `areas, links, locations, weight_sets, products, requirements, penalty_classes, runs, da_passes, rt_chain, components, sources, ladder, docs, location_sets`; v2: `injection_rows [()], clock [()], time_base [None]` |
| `Horizon` (v2) | `key, unit ["intervals"]` (`intervals`, `min` or `h`) |
| `InjectionRow` (v2) | `id, kind, limit [None], reverse_limit [None], sets [{}], links [{}], members [None], delta [False], penalty [None], component ["congestion"], published [()], title [""]` |
| `ProcessClock` (v2) | `process, interval, cadence [None], deadlines [{}]` |
| `Dual` | `id, kind, value, penalty_priced`; v2: kind `unit_cap`, `in_lmp [True]` |
| `PriceOutput` | `market, run, interval_end, stamp, params_as_of, prices, duals [()]` |

**What was added to the original record set.** Every addition is backward compatible:
- **`Param.unit`**, the CSV's unit column.
- **`LocationSet` and `Market.location_sets`.** These form the reserve-location hierarchy that invariant 3 checks.
  - An area is an implicit root.
  - `within` names the parent sets.
  - `relation` is `"nest"` (the set's quantities are part of the parent's: NYISO's SENY in EAST, PJM's sub-zone in the
    RTO) or `"add"` (its requirement adds to the parent's: SPP's balancing-area and zone curves).
- **`Pass.process`** names the market process a pass belongs to. Unset, it is `"da"` for `da_passes` and `"rt"` for
  `rt_chain`. A real-time chain may hold several settling processes: CAISO's HASP, FMM and RTD.
- **`Rung`**, the type of `Market.ladder`. The back-cast harness reads its `config`.
- **`Dual` and `PriceOutput`**, the price output that invariant 5 checks.
- **Default `()` for every `Market` collection**, so a package can build a market up step by step.
- **Typed fields that the original record set left loose:**
  - `Market.sources` is the keys of the market's data sources (its published reports or hosts);
  - `Market.docs` is paths relative to the market's package;
  - `Market.rt_chain` holds `Pass` records.

**Values that change over time are keys, not numbers.** `Link.limit_ab`, `Requirement.quantity`, `WeightSet.members`
and the like hold a parameter key, which is resolved against the market's [parameter table](#parameter-tables) at the
interval being cleared. `Run.penalties` and `Requirement.curve` are ids that the clearing core resolves; the model
does not check them.

**Cross-references are checked when a `Market` is built:**
- unique ids in each collection;
- link ends and location areas are areas;
- weight-set references exist;
- requirement products exist;
- the runs a pass names exist;
- `carry_from` is a pass of the same chain;
- the `from_run` graph has no cycle;
- what a run publishes is a component id, a product id or `"lmp"`.

**Lookups:** `market.area(id)`, `run(id)`, `product(id)`, `component(id)`, `location(id)`; `market.processes()` (passes
grouped by process) and `market.price_setter(process)`.

### Invariants

The five invariants below hold for every market and table that can be built. `tests/test_invariants.py`
tests each one.

1. **Parameters.**
   - Every `Param` has a `Citation`, with doc, version and section.
   - Ranges for one key never overlap. `ParamTable` and `load` refuse an overlap and list every error.
2. **Components.**
   - Components sum to the LMP under each source's signs, within the stated rounding (`PriceSchema.check`).
   - Structurally, every component has a sign of +1 or −1 for each source it names.
   - No source reads one column for two components.
3. **Reserve sets.**
   - Every product sits in at least one requirement.
   - A requirement's location set is a `LocationSet` or an area.
   - The `within` graph has no cycle.
4. **Runs.**
   - A pricing run names its run in `from_run`, and that run's role is `dispatch`.
   - Exactly one pass per market process has `sets_prices`.
5. **Prices.** Every `PriceOutput` carries:
   - a non-empty `stamp`;
   - `params_as_of` (a day);
   - a canonical `interval_end` (timezone-aware UTC);
   - a bool `penalty_priced` on every dual. `PriceOutput.penalty_priced` gives `{(kind, id): bool}`.

## Price components

A published price is a sum of components, each under a source-specific column name and with a
source-specific sign. A "source" here is the key of a price product (a file family such as `da_lmp` or
`rt_lmp_5min`), not a host.

```python
Component("congestion", source_names={"da_lbmp": "Marginal Cost Congestion ($/MWHr)"}, sign={"da_lbmp": -1})
```

The canonical component ids are `energy`, `loss`, `congestion` and `ghg` (`model.STANDARD`). A market may add its
own.

**The E0 identity.** Build the check with `schema(market.components, source, price_column, rounding=0.01,
tolerance=None)`, which returns a `PriceSchema`. The identity is: the published total equals the sum, over the
components, of sign × column.
- **Default tolerance:** half a rounding step for each published value in the sum (the total and every component),
  plus 1e-9. Pass `tolerance` to state another.
- **`check(rows)`** takes row mappings; **`check_columns(columns)`** takes whole columns (a DataFrame, or a dict of
  arrays).
- Both return an `IdentityReport`: rows scored, failures, the largest absolute residual, the worst rows `(index,
  residual)`, and the rows skipped for a missing or non-numeric value.
- `ok` means at least one row was scored and none failed.

**Derived columns (v2).** `Component.derived` maps a source to how a column it does not publish is made:
`"remainder"` (the total minus the other components: MISO's MEC) or `"row:<location id>"` (the published total of
another row in the same interval: NYISO's reference-bus LBMP, IESO's reference price). `derive_columns(components,
source, price, frame, location=, interval=)` adds them to a frame, `row:` columns first; the market checks that a
`row:` location exists and that a source has at most one remainder.

Post-processing is not part of this interface. The back-cast adds a clip and re-split (`backcast.ieso_clip_resplit`)
and the de-energized rule of aggregates ([E0 and E1](#the-exactness-ladder-e0-and-e1)); VOLL caps belong to the
clearing core.

## Parameter tables

Each market package keeps `src/chatlmp_<m>/params/*.csv`. The format:

- **Columns**, exactly and in this order: `key, value, unit, effective_from, effective_to, doc, version, section, url,
  confidence, note`.
  - The file is UTF-8; a byte-order mark and CRLF line ends are accepted.
  - A header cell after those columns that starts `notice:` is the table's notice (a rights holder's notice that must
    travel with its content): no column, never filled by a row, kept and printed with the rows (`file_notices(path)`,
    `notices(source)`, `ParamTable.notices`, and the `notices` of a `markets params` result; interface v5, additive).
    Any other extra trailing column is ignored with a warning.
- **One row per `(key, effective_from)`**, across all of a market's files.
- **Dates.** `effective_from` and `effective_to` are ISO days (`YYYY-MM-DD`), the market's operating days.
  - `effective_to` is the **last day the value applies (inclusive)**. Empty means still in force.
  - A row may also end on the day the next one starts (`effective_to` equal to the next `effective_from`). The later
    row takes over that day. Either way of writing a boundary is accepted.
  - Any other overlap is refused. An open-ended row followed by a later one is an overlap, and the message says what
    `effective_to` to set.
  - A gap between rows is a warning: the key has no value on those days.
- **Citations.** `doc`, `version` and `section` are required; `url` is optional (a warning when it is not http(s)).
- **`confidence`** is `high`, `medium` or `low`.
- **`value` is parsed:**
  - `true`/`false` → bool;
  - an integer → int;
  - a decimal or exponent number → float;
  - a JSON array or object → its value, frozen (an array becomes a tuple);
  - anything else → the text as written ("no floor found").
  - Empty is allowed with a warning (None).
  - Text that looks like a number with thousands separators or a currency sign is a warning.
- **Units.** Rows of one key with different units are a warning.

```python
from chatlmp_markets.params import load
t = load("src/chatlmp_pjm/params", market="pjm")   # ParamError lists every error; t.warnings keeps the rest
t.value("reserves.sync.requirement_pct", date(2026, 1, 9))
t.at_interval(key, interval_end_utc, "EPT")        # the operating day the interval starts in
t.snapshot(day, prefix="reserves.")                # every key in force on a day
t.diff(date(2025, 12, 1), date(2026, 2, 1))        # Change(key, added | removed | changed | recited, before, after)
```

`at(key, day)` returns the `Param` (value, unit, citation, confidence, note). It raises `MissingParam` (a `KeyError`)
for an unknown key or a day with no row. `validate(source)` returns every issue without raising.

From the command line (nothing is written):

```sh
uv run python -m chatlmp_markets.params validate src/chatlmp_pjm/params      # exit 1 on an error
uv run python -m chatlmp_markets.params at src/chatlmp_pjm/params 2026-01-09 --prefix reserves.
uv run python -m chatlmp_markets.params --json diff src/chatlmp_pjm/params 2025-12-01 2026-02-01
```

## Timeline

**The canonical time of an interval is the UTC instant it ends at.** For one value it is a
timezone-aware `datetime` in UTC; for arrays it is int64 epoch seconds. Never order or join intervals by a local clock.

| Base | Zone | Used by |
|---|---|---|
| `UTC` | UTC | columns posted in GMT |
| `CPT` | America/Chicago | Central prevailing time (ERCOT's clock) |
| `EPT` | America/New_York | PJM, NYISO |
| `EST` | UTC−5 all year (`Etc/GMT+5`) | MISO |
| `PT` | America/Los_Angeles | Pacific prevailing time |

**Adapters:**
- **`to_utc(wall, base, repeated=None, nonexistent="raise")`**, with its inverse **`from_utc(t, base) -> (wall,
  repeated)`**.
  - `repeated=True` is the second, standard-time pass through a repeated wall time (ERCOT's flag "Y"). It is required
    there and ignored elsewhere.
  - A skipped wall time raises `NonexistentTime`, or with `nonexistent="shift_forward"` moves to the gap's end, as
    the core does.
- **`to_utc_abbrev(wall, base, "EDT")`**: the zone abbreviation picks the pass (NYISO's time zone column).
- **`flags_by_order(walls, base, keys)`**: flags from row order, per key, for stamps with no flag (NYISO's repeated
  1 AM hour).
- **`to_utc_array(walls, base, repeated, nonexistent)`**: the vectorized form. It gives the same answer as `to_utc`
  (tested).
- **Hour-ending labels:** `hour_ending_to_utc(day, he, base, numbering=...)` and its inverse `utc_to_hour_ending`.
  - **`clock`** numbering (ERCOT, NYISO, PJM): HE h is the hour that starts at wall D 00:00 + (h − 1) h, flagged when
    that start is repeated. On the spring-forward day the hour that would start in the gap (HE03) does not exist.
  - **`sequential`** numbering: HE n ends n elapsed hours after local midnight. A day has 23, 24 or 25 hours
    (`hours_in_day`). A market that labels the second pass of the repeated hour HE25 and lists it last, although it
    is the day's third hour, builds its own mapping on `to_utc`.
- **`operating_day(interval_end, base)`** is the local day an interval starts in. An interval ending at local
  midnight belongs to the day before. Parameter lookups by interval use it.
- **`interval_end(stamp, base, seconds, stamp_is="begin" | "end")`**: the end of an interval given by its beginning
  or end stamp.

**Interval kinds.** `FIVE_MIN` (300 s), `FIFTEEN_MIN` (900 s), `HOURLY` (3,600 s) and `IRREGULAR` (each interval
carries its length).
- `Interval(end, seconds)` is [end − seconds, end).
- Regular intervals end on epoch-aligned multiples of their length. For every zone in the wave (whole-hour offsets)
  these are the local boundaries too.
- `grid(start, end, kind)` gives the regular intervals over a span.
- `check_series(intervals, kind)` reports duplicates, overlaps, gaps and misalignment.

**Roll-ups**, both returning `RollUp(end, period, value, covered, count, complete)`:
- **`time_weighted(points, period)`** averages weighted by the seconds each interval spends in a bucket, splitting an
  interval that straddles a bucket boundary. Examples: ERCOT's 15-minute settlement price from SCED intervals; NYISO's
  seconds-weighted intervals.
- **`fixed_divisor(points, period, divisor)`** gives Σ / divisor, with a missing interval counting as 0. Example: an
  hourly value defined as the sum of its 5-minute values / 12. Overlapping inputs (an interval posted twice) are refused
  with `TimeError`, as `time_weighted` refuses them.

## Your own files

Nothing in this package downloads an ISO's data. A person saves each market's files by hand, under the ISO's terms,
and the market's own `import` op files them with `chatlmp_markets.files` (not frozen; its module docstring is the
reference): each file is copied, never moved or changed, to `<root>/<product>/<YYYY-MM-DD>/<name>`, where `<root>` is
the folder `$CHATLMP_<MARKET>_ARCHIVE` names (`files.archive_env`) or a folder under `<data>/<market>/`, never inside
the network release's asset folder `<data>/markets/<market>`. A market's `files.py` says which file names are its
products and which day each file is (`classify`); the shared module does the rest:

- **Versions.** One day folder keeps one file per name. Other bytes under a name already filed there are written
  beside it as `<stem>__<sha12>.<ext>` (`versioned_name`), so no version overwrites another; `original_name` takes the
  suffix off, and `in_force_files` picks, per folder and original name, the newest by modification time. A reader
  that matches file names matches `original_name(name)`.
- **Safety.** A copy is written as `.<name>.part`, flushed to disk and moved into place, so a reader never sees half a
  file. Each import reports one `ImportRow` per file: `filed`, `kept`, `versioned` or `skipped`, with the reason.

## Clearing core

One interval's clearing problem, built and solved on HiGHS, and its prices. Each module's docstring is the full reference; this section is what may be relied on.

```python
from chatlmp_markets.clearing import AreaSpec, Node, Offer, Curve, LinkSpec, Row, Problem, SolveOptions, assemble

p = Problem()                                   # hours=1: objective in $ per interval, prices in $/MWh
p.add_area(AreaSpec("SWPP")); p.add_area(AreaSpec("SWPW"))
p.add_node(Node("n1", "SWPP", loss=0.012, load=250.0))          # ℓ against the area's reference
p.add_offer(Offer("u1", "n1", Curve(((0, 18.0), (200, 31.0)), "slope")))
p.add_link(LinkSpec("west_dc", "dc", "SWPP", "SWPW", 310, 310, loss=((0, 0), (100, 2), (310, 9))))
p.add_row(Row("fg1", {"n1": -0.31}, 120.0, cls="base", kv=345))
s = p.solve(SolveOptions(penalties=table, classes=market.penalty_classes))
assemble(s)                                     # {node: {energy, loss, congestion, ..., lmp}}
```

**The problem** (`clearing.problem`).
- Inputs: `AreaSpec` (loss offset; optional `price_cap`/`price_floor` balance prices), `Node` (area, ℓ, fixed load),
  `Offer` (a `Curve` or pre-cut `Segment`s from a fixed minimum to a maximum; an optional `ThreePart`), `Bid`,
  fixed injections, `LinkSpec`, `Row`.
- Balance of area a: `Σ (1 − ℓ_i)·inj_i + links = offset_a` (dual λ_a). `losses.loss_offset` gives the offset.
- `LinkSpec` kinds `ac_transfer` (average loss rate), `dc` (directional limits, convex piecewise loss curve, `LinkRamp`,
  shadow price), `radial_intertie` and `proxy` (an internal node to an external zone area; `nisl_row` for NISL). A
  link joins at an area's balance or at a node (`at_a`, `at_b`). Its loss is taken at the receiving end. A lossy link
  the LP used to waste energy (both ways at once, or pieces out of order) is re-solved as a MIP (`exclusive="auto"`).
- `links_from_market(market, table, interval_end, base, ...)` resolves `model.Link` records against the dated
  parameter table.
- `Problem.solve(SolveOptions)` returns a `Solution`: dispatch, commitment, flows, link losses, injections, and the
  duals `lam` (per area), `mu` (constraint rows), `eta` (aggregate rows), `link_mu`, each ≥ 0 when the upper side
  binds, and `penalty_priced[(kind, id)]` for every dual. `Solution.duals()` gives `model.Dual` records.
- **The MIP dual convention:** the integers are fixed at the dispatch solution and the problem is re-solved as an LP;
  prices are that LP's duals.
- **The pricing run:** when a run has a pricing transform (laminations' eligibility, a pricing penalty table, a
  relaxation strategy), an LP on the dispatch solution sets the prices; quantities stay the dispatch run's.

**Curves** (`clearing.curves`). `Curve(points, kind="slope" | "block", side="offer" | "bid", eligibility)`:
slope curves interpolate between points (equal MW is a vertical jump), block curves price each block up to its point,
and both are flat beyond their ends. Eligibility per piece is `"yes"`, `"no"` or `"up_to_schedule"` (laminations).
Discretizers: `steps` (MISO's $0.10, at most 100), `average_blocks`, `uniform`, `from_quadratic`; the two-pass
`Cutter` cuts sloped pieces inside the LP (defaults as the ERCOT back-cast: $0.50 coarse, $0.01 fine within $2).

**Rows and penalties** (`clearing.constraints`). `Row(id, nodes, upper, lower, links, f0, kind, cls, kv, facility,
penalty, hard, component)`; `branch_rows` gives both directions of one element; `rows_from_matrix` builds rows from a
shift-factor matrix. `PenaltyTable(id, rules, tiers)` maps (class, kV tier) to a `model.PenaltyClass` id, first match
wins; `KvTiers` (`KV_TIERS_ERCOT` equals the core's `kv_band`). A row with no kV is refused when the first rule its
class reaches names a tier. Penalty classes give banded slacks (`bands`; each side of a row on its own limit,
`Row.side_limit`), a shared slack per facility (`collective`), or an external shadow price (`external`, valued by
`SolveOptions.external`: `"<series>@<row id>"`, built by `external_key`, prices one row, the bare `"<series>"` the rest).
`Relaxation("raise_to_flow" | "over_relax" | "bounded_slack")` is applied between the dispatch and pricing runs;
`over_of="violation"` sizes `over_relax` on the violation (MISO), the default `"flow"` on the flow.

**Prices** (`clearing.prices`). `assemble(sol, nodes, references)`: LMP_i = λ_a(1 − ℓ_i) − Σ SF·μ − Σ c·η,
split into `energy`, `loss`, `congestion` and each aggregate row's component; `references` re-expresses an area
against a bus or weights without changing any LMP. `aggregate`, `weights` (the `WeightSet` rules; `in_opt` is not implemented yet),
`clip_resplit` (IESO), `cap`, `fill`, `nearest_energized`, `intertie_split` (ExtLMP = IntLMP + ICP + the link's
hurdle in the direction it flows), and
`price_output(...)`, which returns a `model.PriceOutput` with every dual flagged (invariant 5).

**Losses** (`chatlmp_markets.losses`). `LossFactors` per node against a reference; `from_components` (ℓ =
−MLC/MEC), `from_delivery_factors` (ℓ = 1 − DF), `from_loss_price` (ℓ = −loss/PRef); `rereference`, `loss_offset`,
`linear_losses`. Factors computed from the core's AC solver are not implemented yet.

**Version 2** adds `injection_rows_from_market(market, table, interval_end, base, members=, coefficients=, prior=,
resolve=)`: the market's `InjectionRow`s as `Row(kind="aggregate")`s, limits from the table (`limit` above, `-reverse_limit`
below), node coefficients from the sets' `members` or `coefficients[row id]`, a `delta` row shifted by the prior link
flows as `nisl_row` is. `links_from_market` takes `resolve=` (a callable of the text and the interval end, for
`series:` or `builder:` limits) and reads a link's `turnaround` key when it is set. `weights` prices
`load_same_interval` (the interval's loads) and `input` (fitted weights, `values=`); `lag_day` reads v2's lags. A
`PenaltyClass` with only `band_keys` must be resolved on the day first (`bands` says so).

The pass graph adds to `injection_rows_from_market`: `floor` (a lower limit as it stands), a `members` reference read through
`resolve=` (it must give {id: coefficient}), `delta_rows=False` to leave `delta` rows out (the first hour of IESO's day
ahead), and `kind="capacity"` rows. A **capacity row** (`Row.capacity`, {offer: coefficient}, SPP's Instantaneous Load
Capacity) bounds Σ c·max·commitment; it has no nodes or links, `members` and `coefficients` hold offer ids, and its
dual is in no price (`Dual.in_lmp=False`).

Reserves, runs and passes are the next sections, then [Look-ahead](#look-ahead).

## Reserve framework

Reserves are part of the clearing problem: the same `Problem`, the same
runs (dispatch, the MIP dual convention, the pricing run), the same `Solution`. `clearing/reserves.py`'s docstring
is the full reference.

```python
from chatlmp_markets.clearing import DemandCurve, ReserveOffer, ReserveRequirement, Scenario
from chatlmp_markets.model import Product

p.add_product(Product("SR", "up", 10, True, False))              # products are model.Product records
p.add_product(Product("NSR", "up", 10, False, True))
p.add_reserve_offer(ReserveOffer("u1", "SR", 50, 2.0))            # on an offer or bid already added
p.add_reserve_offer(ReserveOffer("ct", "NSR", 0, 4.0, offline_mw=60))   # offline: a three-part offer
p.add_requirement(ReserveRequirement("rto_pr", {"SR", "NSR"}, "min", 225,
                                     DemandCurve(((math.inf, 850),), ((190, 300),))))
p.add_requirement(ReserveRequirement("mad_sr", {"SR"}, "min", 70, DemandCurve(((math.inf, 850),)),
                                     nodes=zone_nodes))
p.add_scenario(Scenario("iru_up", {"IRU"}, 0.45))                 # after the network rows it copies
s = p.solve(opts)
s.mcp("SR", "n3"), s.mcp_terms("SR", "n3"), s.sigma["rto_pr"], s.reserve[("u1", "SR")]
```

**Inputs** (all frozen records; a refusal raises `ReserveError`, a `ModelError`):
- **Products**: `model.Product` (direction, response time, online, offline, duration, mileage), added with
  `Problem.add_product`.
- **`ReserveOffer(resource, product, mw, price, offline_mw, mileage_price, mileage_ratio)`**: a resource is an offer
  or a bid of the problem. Online awards ≤ `mw` (× commitment), offline awards ≤ `offline_mw` × (1 − commitment)
  and need a three-part offer. A mileage product's cost is `price + mileage_price × mileage_ratio`.
- **`ReserveRequirement(id, products, sense, quantity, curve, nodes, location, share_cap, kind)`**: a row over a
  product set and a node set (`None`: every node), `"min"` or `"max"`, MW. `share_cap` caps each resource's part.
- **`DemandCurve(violation, beyond, basis)`**: `(width, $/MW)` steps around the quantity, in MW or shares of it.
  `violation` prices being short of a minimum (or over a maximum), prices not decreasing, the last width may be
  `inf`; `beyond` (minimums only) buys past the quantity, prices not increasing. MW no step covers are hard.
  `DemandCurve.from_demand(steps, quantity)` splits a demand-order curve (ERCOT's) at the quantity; the MW it does
  not reach are a $0 step.
- **`ResourceCap(id, resource, products, mw)`**, **`RampShare(id, resource, rate, products, share, direction,
  energy_minutes, prior)`** (SPP's ramp sharing: the energy move in the reserves' direction plus (1 − s) × Σ r/T
  within the ramp rate; a product with no response window needs its minutes given, and a symmetric product is
  refused), **`EnergyLimit(id, resource, mwh, direction, process)`** (Σ duration × award ≤ MWh, symmetric products in
  either direction; `process` reads `Product.duration_in`, and a product with only per-process durations needs it).
- **`Scenario(id, products, factor, rows, nodes, limits, cls, penalty)`**: copies of constraint rows
  (`<row>@<scenario>`, ordinary rows of the problem) in which the products' awards deploy at `factor`, up products
  injecting and down products withdrawing, against the row's shift factors. A symmetric product is refused (no one
  direction to deploy in).

**Formulation.** Online up awards share the headroom with the energy dispatch (`p + Σ up ≤ hi·u`), online down awards
the room above the minimum (`p − Σ down ≥ lo·u`), and a symmetric award (v2) counts in both; offline awards are not
coupled. A load resource gives up reserve by
consuming less. Every price is $/MW per hour (rates are multiplied by `Problem.hours`, duals divided by it).

**Prices.** `Solution.mcp(product, node or resource)` = Σ σ of the requirements whose product set and node set contain
it − Σ δ·dir·SF·μ of the scenario copies; `mcp_terms` lists the parts. A minimum's σ is ≥ 0, a maximum's ≤ 0. The
scenario copies' μ are in `Solution.mu` and enter every LMP's congestion like any row (CAISO's and MISO's MCC).

**Solution fields added** (after `problem`, so positional use of the clearing core's fields is unchanged): `reserve` {(resource,
product): MW}, `sigma` {requirement: $/MW}, `procured` {requirement: MW counted toward it}, `reserve_shortfall`
{requirement: MW on its violation steps}. `penalty_priced[("requirement", id)]` is true when violation steps are in
use or a partly bought `beyond` step sets the price; `Solution.duals()` adds `Dual(kind="requirement")` records.

**From the data model.**
- `location_nodes(market, problem, listed=, table=, interval_end=, base=, resolve=)`: every area and `LocationSet` as
  node sets. An area holds its nodes; a set holds the nodes listed for it (or its dated `members` value: a parameter
  key, or by `resolve(text, interval_end)` a v2 reference) and those of every set within it; a set within an area must
  stay inside it; a family of regions has no single node set and is left out unless listed. "nest" and "add" build the same rows (a zone row
  and its parent's row are separate rows over nested node sets, so their duals add); the relation says how the
  quantities were derived.
- `requirements_from_market(market, table, interval_end, base, nodes, curves=, share_caps=, resolve=)`: quantities from
  the parameter table (or `resolve(text, interval_end)`, for references); `Requirement.curve` ids resolved from
  `curves` (a `DemandCurve` or a builder called with the quantity); a `kind="scenario"` requirement becomes a `Scenario`
  with its quantity's value as the deployment factor. It refuses `kind="mileage"` (no mileage rows yet: mileage is the
  cost adder above) and a requirement over a family of regions (give each region a `ReserveRequirement`).
- `single_product(products, quantity, curves=, nodes=, location=)`: ERCOT's shape, one minimum per product.

**Gates.** `tests/test_reserves_ercot.py` (ERCOT-shaped single-product sets reproduce the core's
`engine/reserves.py` MCPCs and LMPs to 1e-6 on IEEE 118, six variants), `tests/test_reserves_cascade.py` (PJM,
NYISO, SPP and MISO structures: every MCP equals the sum of its containing duals and a forced 1 MW probe's value;
prices cascade and are uniform when no zonal row binds), `tests/test_reserves_scenario.py` (a CAISO-shaped
deployment scenario binds).

## Runs and fast-start pricing

The docstrings of `clearing/runs.py` and `clearing/fast_start.py` are the full reference.

```python
from chatlmp_markets.clearing import (Amortization, CapRegime, Chain, Eligibility, FastStartPricing, FastStartUnit,
                                      Relaxation)
from chatlmp_markets.model import Run

fs = FastStartPricing((FastStartUnit("ct1", start_min=10, min_run_min=26),), Eligibility(60, 60), "composite",
                      Amortization("twelfth_hour", floor_min=5))        # PJM real time
runs = [Run("dispatch", "dispatch", (), "da_dispatch", "free", None, set()),
        Run("pricing", "pricing", ("fast_start",), "da_pricing", "relaxed", "dispatch", {"lmp"})]
chain = Chain(runs, transforms={"fast_start": fs}, tables={"da_dispatch": t30000, "da_pricing": t2000},
              options=SolveOptions(classes=market.penalty_classes))   # or Chain.for_pass(market, "p5", ...)
res = chain.solve(problem)                                            # the problem is not changed
res.quantities.dispatch, res.prices()["n1"], res["pricing"].duals(), res.notes["pricing"]["fast_start"]
```

**A run** is a `model.Run`: its `transforms` and `penalties` are names the chain resolves (`Chain(transforms=,
tables=)`), so a market's data model stays free of code.
- **Transforms** are callables `(problem, RunContext) -> problem` applied in order to a copy of the base problem, or
  one `Relaxation` (the run's relaxation strategy). `RunContext(run, source, results, base, notes)`: `source` is the
  `from_run`'s `Solution`; a transform writes what it did into `notes`, kept in `ChainResult.notes[run]`.
- **Penalty tables**: a `PenaltyTable`, None (rows hard), or a `CapRegime(soft, hard, threshold, offers, area_caps,
  basis)`, CAISO's switch to the hard-cap parameters when a bid above $1,000 is submitted (`basis="submitted"`) or
  accepted in the `from_run` (`"accepted"`); `area_caps` sets the energy pricing parameter too. The chosen regime is
  in `notes[run]["regime"]`.
- **Integer policy**: `"free"` (its own MIP, then the MIP dual convention); `"fixed"` (every free commitment fixed
  at the `from_run`'s; IESO's pricing LP); `"relaxed"` (fixed, then the fast-start transform relaxes the eligible
  units; with no `from_run`, the LP relaxation).
- A run with a `from_run` and a fixed or relaxed policy is solved as a **pricing run on that run's solution**:
  `Problem.solve(opts, source=solution)`. Its relaxation strategy reads the source's violations and flows.

**Chains** (`Chain(runs, transforms=, tables=, options=, adders=, quantities=, mcp_caps=)`, `Chain.for_pass(market,
pass_id)`) order the runs by `from_run` and refuse: an unknown run, transform or table; a cycle; a pricing run not
taking from a dispatch run; an adder run without a `from_run`; two relaxation strategies in one run; no dispatch run; a
component published by two runs of the same role (a pricing run wins over a dispatch run); an MCP cap that is not a
finite number. `mcp_caps` {product: $/MW} (also `PassGraph(mcp_caps=)`, which gives it to every pass's chain) is a
market's post-solve cap on each published MCP: MISO caps every MCP at Pricing VOLL ("the sum of the following, but
capped at VOLL", BPM-002 r25 Att. B 9.2), which a cap on the demand curves cannot do without mispricing a partial
shortage. `RunError` is a `ModelError`.

**Results** (`ChainResult`): `res[run]` is a run's `Solution`; `quantities` is the quantity run's (default: the
dispatch run the price-setting run takes from); `publisher(c)` is the run whose price of a component or product is
published (the run listing it, else the run listing `"lmp"`); `prices(nodes, references=)` gives `{node: {component,
..., "lmp", <adder id>, ..., "total"}}`; `adder(run)` an adder run's max(floor, price − its `from_run`'s price) per
node (`Adder(basis="lambda" | "lmp", floor=0)`); `mcp(product, at, capped=True)` includes product adders and is at
most the chain's cap for the product (`capped=False`: the sum itself); `price_output(...)`
returns a `model.PriceOutput` with the price-setting run's duals and flags. A run whose `from_run` failed is not run
(`status` "not run: ...").

**Generic transforms** (`clearing.runs`): `ReleaseUnits(offers, drop_reserves)` (minimums to 0 MW, reserve offers
dropped: ERCOT's RTRDPA step 1), `SetLimits({offer: (lo, hi)})` (step 3), `AddDemand(bids, fixed)` (step 4),
`AreaPrices(cap, floor, areas)` (an energy pricing parameter), `RequirementCurves({requirement: DemandCurve})` (a
run's reserve pricing parameters).

**Fast-start pricing** (`clearing.fast_start`):
- `FastStartUnit(offer, start_min, min_run_min, notification_min, startup, no_load, eco_max, emergency_max,
  self_scheduled, market_committed, fuel_limited, excluded, elapsed_min)`: what the rules read; costs default to the
  offer's three-part costs, the maximum to the offer's.
- `Eligibility(max_start_min, max_min_run_min, with_notification, self_scheduled, market_committed_only,
  offline_max_start_min, offline_fuel_limited)`: `online(unit)`, `offline(unit)`.
- `Amortization(rounding, interval_min, floor_min, fixed_min, no_load, no_load_after_run, startup_after_run)`:
  `run_minutes`, `adders(startup, no_load, max_mw, min_run_min, elapsed_min)` → (start-up, no-load) $/MWh, and
  `hourly(...)` (ELMP's start-up/N + no-load, $/h). PJM real time `("twelfth_hour", floor_min=5)`, PJM day ahead
  `("hour", fixed_min=60)`, SPP `("interval", interval_min=60 or 5, no_load="per_mw_run", no_load_after_run=False)`,
  MISO `("hour")`.
- `composite(unit, offer, amortization, emergency=, cap=, cap_drop=)` → `Composite(offer, startup, no_load, dropped,
  cut)`: above the cap, the `cap_drop` parts are cut by the excess only (`cut` $/MWh in all; `dropped` the parts cut to
  zero), and each segment of the transformed offer is priced at min(price + uncut adder, cap);
  `composite_offer(offer, adder, relax=, cap=)` → the rewritten `Offer`.
- `FastStartPricing(units, eligibility, method, amortization, relax, offline, offline_rule, gsf, emergency, cap,
  cap_drop)`: the transform. `method` `"composite"` (PJM, SPP) or `"commitment"` (MISO's ELMP); `relax`
  `"integer"` or `"min_to_zero"`. **`offline` must be stated when the eligibility admits offline units** (an open
  question: MISO's BPM and its tariff redline differ on whether offline units set price); `offline_rule` `"always"` or `"shortage_or_gsf"` (|GSF| ≥ `gsf`, default 6%).
- `ProxyOffers({offer: from_mw}, floor, cap)`: MISO's emergency proxy offers. `FastStartError` is a `ModelError`.

**Problem-builder additions** (`clearing.problem`, all additive):
- `Problem.solve(opts, *, source=None)`; `Problem.copy()`, `replace_offer(offer)`, `remove_offer(id)`.
- `ThreePart.status` may be `"relaxed"`: a continuous commitment on [0, 1]. `Solution.commitment_level` (a new last
  field) holds every three-part offer's commitment value; for a relaxed unit `commitment` is 1 when it runs at all.
- `Relaxation` gains `also` (default empty): `Relaxation("bounded_slack", also={"balance", "requirement"})` treats
  the areas' shortage and surplus and the requirements' violation steps as it treats rows: each keeps the source's MW
  plus `delta`, and what the source relaxed is priced at this run's prices even where that range binds
  (`constraints.Relaxation`, as corrected in interface version 4: [Changes](#changes)); `Solution.info["bounded"]` lists what
  the source relaxed, `info["bounded_full"]` what used up its range and `info["bounded_at_parameter"]` what was priced
  with its range lifted.

**Not read by a chain:** `Run.horizon` and `Pass.horizon` (v2) are data for look-ahead, and `Pass.carry_da` is
read by the pass graph ([Passes and external areas](#passes-and-external-areas)); `Chain` solves one interval and
does not act on them. [Look-ahead](#look-ahead) reads `Run.horizon`.

**Gates**: `tests/test_fast_start.py` (the SPP IMP §3.1.1 worked example, $30 day ahead and
$45 in RTBM; the PJM composite energy offer by the M11 §2.7.1 and OA Sch.1 §2.4 rule; PJM and SPP pricing runs; a
MISO ELMP toy in which the fast-start unit sets the price at its amortized cost, $50; the `offline` flag),
`tests/test_runs.py` (a CAISO two-run toy in which the relaxed line is priced at the $1,000 pricing parameter, not
the $5,000 scheduling penalty; the cap regimes; IESO's fixed-binary convention; PJM's $30,000/$2,000 penalties; SPP's
raise-to-flow and MISO's over-relaxation as pricing-run transforms; ERCOT's adder run), and
`tests/test_clearing_pricing_source.py` (the pricing run on a source equals the clearing core's one-problem pricing
run).

## Passes and external areas

The docstrings of `clearing/passes.py` and `externals/__init__.py` are the full reference.

```python
from chatlmp_markets.clearing import Carry, Demand, Mitigated, PassGraph

graph = PassGraph(market, "da", tables=tables, transforms=transforms, options=options,
                  carry={"p5": Carry(exclude=fixed_blocks, others="p1")}, mitigations={"nyiso.amp.dam": amp})
res = graph.solve(problem, {"bids": Demand(bids=bids, offers=virtuals), "forecast_avg": Demand(fixed=forecast)})
res.prices()["n1"], res.quantities.dispatch, res["p2"].commitments, res.setter     # the price-setting pass
rt = PassGraph(market, "rt", tables=tables).solve(rt_problem, rt_demand, prior=res)  # Pass.carry_da
back = graph.backcast(problem, demand, commitments, provenance="inferred")          # only the price-setting pass
```

**`PassGraph(market, process, transforms=, tables=, options=, adders=, mitigations=, carry=, prepare=, chains=)`**: the
passes of one market process (`Market.processes()`), each a `Chain` of its `Pass.runs`, solved in carry order on copies
of the problem, which is not changed. One `solve` is one interval: a day is one solve per hour, and multi-interval
coupling is the look-ahead's. `RunError` refuses an unknown process, pass, mitigation, carry source or demand source, a cycle, and a
`fix` carry on a unit the source does not have.

- **Demand** (`Demand(fixed, bids, offers, reserve_offers)`), one per source a pass names. The base problem holds supply
  and network only.
- **Carry** (`Carry(mode, exclude, others)`) on a `commitment="carry"` pass. `"floor"` keeps the source's committed
  units on and lets the pass commit more; `"fix"` fixes every unit on or off. The default, `"inherit"`, follows the
  pass's first run: `integers="free"` is `"floor"`, otherwise `"fix"`. `exclude` units take `others`: `"free"`, `"off"`
  or a pass id. Only `free` three-part offers are touched.
- **`Pass.carry_da`**: a unit any named day-ahead pass committed is on, whatever `carry_from` said; other units follow
  the pass's own rule. `prior=` gives commitments of passes not solved here (a `GraphResult` or {pass: {offer: 0/1}}).
- **Mitigation.** `mitigations[Pass.mitigation](PassContext)` runs after the pass solves and returns a `Mitigated(offers,
  resolve, carry, notes)` or None. `resolve` re-solves the pass (`PassResult.unmitigated` keeps the first result),
  `carry` makes later passes clear on those offers. What it tests is the market's ([Mitigation steps](#mitigation-steps)).
- **`prepare`** {pass id: `(problem, PassContext) -> problem or None`}: a pass-specific adjustment.
- **Results.** `GraphResult`: `res[pass_id]` is a `PassResult` (`result`, `unmitigated`, `commitments`, `notes`, `status`,
  `ok`), `order`, `setter`, `commitments()`, and from the price-setting pass `result`, `quantities`, `prices()`,
  `price_output()`. A pass whose source failed is not run (`status` "not run: ...").
- **Back-cast mode** (`backcast(problem, demand, commitments, provenance=)`): only the price-setting pass, no carry and
  no mitigation. Every free unit needs a commitment; a commitment on an offer not in the problem is refused; one that
  disagrees with a status the problem fixes is kept in `notes["commitment_conflicts"]`.

**`chatlmp_markets.externals`**. `ExternalEquivalent(id, injections)` (`from_factors`, `scaled`), `LoopFlow(id,
injections, withdrawals)` (refused unless balanced), `ParallelFlow(id, flows)` (shifts each row's `f0`; a key may be an
element with `:+` and `:-` directions, and scenario copies follow) and `ExternalAsynchronousResource(id, node,
limit_import, limit_export, offer, bid, loss, ramp)` (an area and node `ear:<id>`, joined by a `dc` link of that id) are
transforms: `x(problem)`, or a `Chain` transform or `prepare`. `proxy_rows(market, links)` splits a `proxy` link whose
far area has `balance=False` into a limit row `proxy:<link>` on its attached node (upper into the market, lower out of
it). `proxy_prices(prices, rules)` applies `ProxyRule(node, import_floor, export_cap)` per direction, booking the change
to `into` (default congestion) and keeping `uncapped`. `ExternalError` is a `ModelError`.

**Gates**: `tests/test_passes.py` (a NYISO-shaped toy against a brute force of every pass's
commitments, the carry-over from the forecast pass into the pricing pass, the counterfactual without it, back-cast mode,
cross-chain carry, the mitigation hook), `tests/test_injection_rows.py` (the RDT three-region toy against a brute force,
its dual in every node's congestion against a load-weighted reference and through injection coefficients; IESO's
hour-to-hour NISL binding in both directions, and jointly over two hours; DNI; ILC), `tests/test_externals.py`.

## Look-ahead

Dispatch over a horizon of intervals of unequal
length, the first interval binding and the rest advisory, on the clearing core's problem builder. All additive;
`clearing/lookahead.py`'s docstring is the full reference and states the price definition.

```python
from chatlmp_markets.clearing import Lookahead, Ramp, Storage, Terminal, State, roll, solve_chain, plan, stages

la = Lookahead([p0, p1, p2],                                     # one `Problem` per interval, each with its own hours
               ramps=[Ramp("g1", up=2.0, down=3.0)],             # MW/min; kind "offer", "bid" or "link"; penalty softens it
               storage=[Storage("b1", 0, 400, "b1:d", "b1:c", eta_charge=0.9, eta_discharge=0.95)],
               terminal=[Terminal("b1", lo=100.0, value=30.0)],  # or kind="offer": a bound on the last interval's MW
               initial=State(dispatch={"g1": 80.0}, soc={"b1": 200.0}))
s = la.solve(opts)                                               # opts as for Problem.solve; source= makes a pricing run
s.binding; s.advisory                                            # the intervals' `Solution`s
s.prices()                                                       # binding interval: {node: {energy, loss, congestion, ..., lmp}}
s.state()                                                        # the carried state: the binding interval's MW and energy
```

**Rows across intervals** (m_t minutes, h_t hours, each column carrying its own interval's h_t, so the objective is $
over the horizon): ramp `−down·m_t ≤ p_t − p_(t−1) ≤ up·m_t`, from the carried MW in interval 0, built only between
intervals where the resource runs at both ends; state of charge `E_t = E_(t−1) + η_c·c_t·h_t − d_t·h_t/η_d`, discharge an
offer and charge a bid by id, `exclusive` forbidding both at once; terminal conditions on the last interval.

**Prices** are `assemble` on the binding interval's `Solution`: the same components and signs as one interval, from
that interval's own duals over h_0. A row that crosses intervals enters no node's balance, so it adds no component; its
effect is inside λ_0 and μ. It is read by stationarity: for a resource strictly inside a piece of its curve,
`LMP = price + Σ rent`, where `rent(resource, t)` is `ramp_mu[r, t] − ramp_mu[r, t+1]·h_(t+1)/h_t`, `soc_value[s, t]/η_d`
for a discharge offer, `η_c·soc_value[s, t]` for a charge bid, and a terminal dispatch bound's dual. `setters(t)` lists
each such resource with those terms. `ramp_mu` is $/MWh of its own interval (≥ 0 up, ≤ 0 down); `soc_value` is the
value of 1 MWh more in store, $/MWh, undivided by h. Several setters can carry different rents, so there is no single
"ramp component" of λ.

**Rolling** (`roll(window, n, initial, opts=, chain=, plan=, first_end=)`): `window(k, state, intervals)` builds run k,
which starts from the state of run k−1's binding interval.

**Runs:** `Lookahead.solve(opts, source=)` is a pricing run on a look-ahead dispatch; `solve_chain(chain, la)` runs a market's
chain interval by interval (`binding` and `step(t)` are `ChainResult`s). `Chain._prepare` is the one hook into runs.

**Interval structures are data.** `Horizon("key", "steps")` (a new allowed `unit`): the key's value is a list of
minutes per interval, binding first, for unequal intervals. `plan(run, clock, value_of)` reads a `Run.horizon` and its
`ProcessClock` into a `WindowPlan` (`minutes`, `advance_min`, `intervals(first_end)` as `timeline.Interval`s);
`stages(passes, runs, clocks, value_of)` reads a real-time chain with `carry_from` (RTC to RTD, FMM to RTD).

**Refused:** a `free` commitment in a horizon of more than one interval, and a `relaxed` one with an unpaid start-up
cost (multi-interval commitment is not modelled); a `Ramp(kind="link")` beside a one-interval `LinkRamp` on the same link.

**Gates** (`tests/test_lookahead.py`): ramp toys and seeded random horizons against
an exhaustive search of the same horizon (`tests/fixtures/lookahead_toys.py`: dispatch, objective, the binding price as
a finite difference, and each setter's identity); a storage toy in which the SOC shadow value sets the binding price
(against a finite difference of the optimum); a rolling horizon whose carried state is checked across runs and equals
the one-shot optimum with perfect foresight; and one-interval horizons equal to `Problem.solve` to 1e-9 for a network
with links and rows, a three-part MIP, reserves and a laminated pricing run.

## Back-cast harness

An additive change to interface version 1. `chatlmp_markets.backcast` re-clears planned hours through a market's
**hour model**, stamps each row, keeps the rows per day in a crash-safe store, and re-clears only what is missing or
stale.

### The market hour-model protocol

A market plugs its hour clearing in by implementing `backcast.HourModel` (a `typing.Protocol`;
`backcast.check_model(model)` lists what is missing). The harness never sees a market's files or rules.

| Member | Kind | What |
|---|---|---|
| `market` | attribute | the market id (the plug-in name) |
| `variants` | attribute | `{variant name: options}`; options are a dataclass or a mapping, and enter the stamp |
| `default_variant` | attribute | the variant `history()` and `day()` use |
| `engine_sources()` | method | `{name hashed: file}`, every file a stored row depends on: its code and its tables. A change to any re-clears every stored hour. Derive it (`stamps.module_sources`, `package_data`) rather than keep a list by hand: `E2Model` does |
| `days()` | method | the operating days with inputs, oldest first |
| `hours(day)` | method | the day's hour labels in the market's numbering (23, 24 or 25 of them) |
| `inputs_key(variant, day)` | method | what the variant reads that day, as stamp inputs (`{"package": id, "flags": hash}`); None when the day has no inputs (skipped) |
| `run_hours(variant, day, hours)` | method | re-clear and score some hours: one flat dict per hour asked, each with its hour label under the store's key. Runs in a worker process when the harness is given a pool, so the model must pickle |
| `prepare(day)` | optional | called once per day in the parent before its tasks run (parse a cold day once) |
| `finalize(day, rows, prev)` | optional | add columns that need the previous day's current rows (`prev`, or None); after a day is saved the next day is finalized again |
| `hour_class(row)` | optional | the row's hour class for the scoreboard |

**A market package's hour model** puts its own readers and clearing behind the protocol (a sketch: `days` and `hour`
stand for the package's own modules):

```python
# chatlmp_toy/backcast/model.py
from chatlmp.engine import parallel
from chatlmp_markets.backcast import Harness, ResultStore, module_sources, package_data
from chatlmp_toy import days, hour                    # the package's own readers and its hour clearing

class ToyHourModel:
    market, variants, default_variant = "toy", {"base": hour.Options()}, "base"

    def engine_sources(self):              # every file a stored row depends on: code reached by import, and the tables
        return {**module_sources("chatlmp_toy.hour", within=("chatlmp_toy", "chatlmp_markets", "chatlmp.engine")),
                **package_data("chatlmp_toy")}

    def days(self):                        return days.operating_days()
    def hours(self, day):                  return days.hours(day)

    def inputs_key(self, variant, day):    # what the variant reads that day; None skips the day
        package = days.package_id(day)
        return None if package is None else {"package": package}

    def run_hours(self, variant, day, hours):   # one flat dict per hour, its label under the store's key
        return [{"hour": h, **hour.clear(day, h, self.variants[variant])} for h in hours]

Harness(ToyHourModel(), ResultStore(days.RESULTS), map=parallel.pool().map)
```

The stamp encoding is `backcast.stamps`: with the same engine files, options and inputs the harness computes the same
stamp, so a stored row goes stale only when one of them changes. `ResultStore(day_col=, key=)` names the day column and
the per-row key of a store's files. `tests/test_backcast_harness.py` holds both on a synthetic fixture.

### Harness, store and stamps

| Name | What |
|---|---|
| `Harness(model, store, chunks=4, map=None)` | `stamp(variant, day)`; `todo(plan, variant, force)`; `run(plan, variant=None, force=False, log=None, progress=False)`; `history(variant)` (every hour of every day, resumable, with progress); `day(day, variant)`; `load(variant, days, current=True)`. `map` is the builtin by default, or a pool's `map` or `imap_unordered` |
| `ResultStore(root, day_col="day", key="hour", stamp_col="stamp", lock_timeout=600)` | `<root>/<variant>/<day>.parquet`, one row per key. `save(variant, day, rows, finalize=None)` merges under the folder's lock: rows of a stamp not among the new rows' are dropped, a new row replaces the stored row of its key. `load`, `read`, `days`, `current`, `sweep()` (removes temporary files of dead writers), `progress_path` |
| `write_atomic(path, write)`, `write_json(path, obj)`, `locked(folder, timeout)` | the atomic write and the `flock` lock the store uses |
| `stamps.source_hash(sources)`, `stamp(engine, options, inputs)`, `content_hash(path)`, `canonical(value)` | the encoding: SHA-256 over each source's name then bytes (12 hex); SHA-256 of the sorted-key JSON of `{"engine", "options", **inputs}` (16 hex), sets sorted |
| `module_sources(*modules, within=None)`, `package_data(package, folder="params", pattern="*.csv")`, `stamps.classifier_key(classifier, day)` | what a stamp covers (`backcast/stamps.py`): every source file the modules reach by import, read statically and transitively inside the top-level packages `within`, as `{"<package>/<path>": file}`; a package's data files (its parameter tables); an hour classifier as one day's rows see it (flagged windows touching the day) |
| `HarnessError`, `StoreError` | protocol and store failures, with the market and the rule in the message |

**Crash safety.** A day file is written to `.<name>.<pid>.<thread>.tmp` in its folder, flushed, renamed into place,
and the folder flushed. A writer killed mid-write leaves the old file whole and an orphan temporary file that no
reader opens; the kernel releases its `flock`, so the next writer proceeds. A run killed midway keeps every day it
finished: a day is saved as soon as all its tasks are back. `tests/test_backcast_store.py` kills a writer with
SIGKILL mid-write.

**Plans** (`backcast.plans`): `{operating day: hour labels}`; `sample_days(days)` is a fixed sample (two
consecutive days per month), `merge`, `select`, `full`.

### Scoreboard

`backcast.score(frame, market, bars)` scores a long frame of errors (`rung`, `metric`, `hour_class`, `error`) by rung
(E0 to E4), metric and hour class, plus an `all` row over every class but `flagged`, and checks the bars. The
`Scoreboard` writes Markdown and JSON atomically (`write(md, json)`). `from_rows(rows, rung, metrics, hour_class)`
turns stored E2 or E3 harness rows into that frame: a metric is an error column or a (model, published) column pair.
- **Hour classes:** `uncongested`, `normal`, `peak`, `scarcity`, `flagged` (`HOUR_CLASSES`). `HourClassifier(base,
  peak_hours, peak_days, scarcity_price, flagged)` assigns one with the precedence flagged > scarcity > uncongested >
  peak > normal. Flagged hours never enter a bar.
- **Bars** come from the ladder: `Rung.config["bars"] = {metric: {"stat": "median", "le": 0.05, "min_n": 100,
  "classes": [...]}}` (`bars_from_ladder(market)`); a metric ending in `*` matches by prefix; a `within_*` statistic
  is a minimum share, and a `bias` bar bounds |bias|. A failed bar's reason says which statistic, its value, the bar
  and n.
- **The verdict:** `Scoreboard.ok` is True when every bar passes, False when one fails, and **None when no bar applies**
  ("not checked", never a pass). `Scoreboard.ungated` names the scored metrics no bar covers. `from_rows` leaves out
  rows whose `solve_status` is not `Optimal`.

## The exactness ladder: E0 and E1

Rungs E0 and E1 of the exactness ladder, over published prices only (no re-clear). A market writes its reading of each source
into its ladder, and the checks return reports whose `reasons` say, in words, what failed and where (empty when the
rung passes); `summary()` prints them, and `rows_for_scoreboard(classifier, binding)` feeds the scoreboard.

```python
Rung("E0", "decomposition residual", "within rounding",
     config={"sources": [{"source": "damlbmp_gen", "price": "LBMP ($/MWHr)", "implied": "energy"}]})
Rung("E1", "held-out congestion and loss residual", "median $0.01, p99 $0.05", config={"shadow_sign": -1})

e0 = check_e0(market, e0_spec(market), frame, aggregates=aggregates_from_params(market, params, day),
              unconstrained=intervals_with_no_binding_constraint)
e1 = check_e1(market, e1_spec(market), e0, binding_constraints)
```

### E0: the exact decomposition

`E0Spec(source, price, rounding=0.01, tolerance=None, implied=None, energy="energy", bounds=None,
aggregate_tolerance=0.01, interval="interval_end", location="location", area=None, max_skipped=0.01,
unconstrained_exempt=(), constraints_complete=True, aggregate_min_share=1.0, interval_minutes=None, min_coverage=0.5,
aggregates_report_only=False)`, read from the E0 rung's config
by `E0Spec.from_rung` / `e0_spec(market, source)`. The frame has one row per location-interval in the source's own
column names; the interval column holds canonical UTC interval ends.

**A market with several price sources.** A call that names no source reads the rung's one `sources` entry, or the entry
its `default_source` names, so an unqualified call stays valid. Further sources are `extra_sources` (same fields), or more
`sources` beside a `default_source`; several `sources` with no `default_source` are still refused. Every source needs its
columns in `Component.source_names`. A source entry may carry `bars` and `classifier` of its own (real time's tolerance
is often wider), and the E1 rung's `by_source` maps a source to the `E1Spec` fields, `bars` and `classifier` that differ
for it (`e1_spec(market, source)`). `markets list` gives `price_sources` and `default_source`.

`check_e0` runs:

1. **Identity** (when nothing is implied): `PriceSchema.check` under the market's component signs. NYISO's congestion
   column has sign −1 (posted = −γC). When flipping one component's sign would make the rows add up, the reason says
   which.
2. **One energy price per area-interval**, published or implied. The area is `E0Spec.area` (a column), else the
   market's `Location.area`, else its one area (SPP: per balancing area; CAISO: per BAA).
3. **Implied components.** `implied` names a component with no column: NYISO's λ_R and IESO's PRef (`"energy"`),
   ERCOT's congestion (`"congestion"`, as LMP − λ). With `unconstrained` intervals the congestion must vanish there
   (ERCOT's λ identity). `unconstrained_exempt` names `Location.kind`s this does not hold (`["proxy"]`: their
   `Residuals.exempt` is counted and noted). `constraints_complete=False` says the market's list does not name everything
   that binds: the generic ops then pass no `unconstrained` and read the hour classes from the prices. Both may stand at the
   rung's top level for every source. A residual of exactly a tolerance passes (`TOLERANCE_SLACK`).
4. **Bounds** (`bounds=(floor, cap)`, IESO's [−100, 2,000]): the total and the energy lie within them. Rows at a bound
   are `E0Report.clipped`; E1 leaves them out. `ieso_clip_resplit(pref, loss, cong, floor, cap)` is IESO's rule
   (App. 7.5 §23.3.1.3–6 as read): clip PRef and the LMP, rescale the loss with a clipped PRef, congestion takes the
   remainder unless its sign would change, in which case it is 0 and the remainder goes to the loss.
5. **Aggregates**: `Aggregate(id, members={member: weight}, drop_deenergized=False, residual=None, reason="")`,
   recomputed component by component (published columns) within `aggregate_tolerance`, or within a documented
   `residual` (status `documented`, with its reason). Members may be aggregates (ERCOT: hub → hub buses → energized
   buses); `drop_deenergized` drops members priced exactly at the energy price. `aggregates_from_params(market,
   table, day)` builds them from each `Location`'s `WeightSet`: the members key holds a JSON array (equal weights)
   or object (weights), and a `load_lagged` set with lag `OD-n` is read n days earlier (v2: `same_interval` and
   `latest` read the day itself). **Missing members are never renormalised away:** an interval is compared only when
   the members with a price carry at least `aggregate_min_share` of the weight (1: every weighted member; a market whose
   files are known to omit members states its share, with its reason). `AggregateResult.present` is the fewest members
   present in a published interval (beside `members`, the defined count) and `unchecked` the published intervals left
   out; they are noted with the missing members, and an aggregate with none left fails, naming them. An aggregate the
   source does not publish is `unpublished` and noted as not checked. `e0.aggregate_coverage(canon, aggregates,
   min_share)` gives the presence per member and interval. `aggregates_report_only: true` (a hub recompute
   with no bar yet; in a source entry, or at the rung's top level for every source) keeps every aggregate
   recomputed, scored and listed with its status, but a miss is a note saying it is report-only, never a reason, and
   "aggregates" leaves `E0Report.checked` (`E0Report.report_only` is `("aggregates",)`), so its `aggregate:*` scores
   are ungated; the other E0 checks are enforced as before. A `report_only` key at the rung's top level is the
   market's own (MISO and NYISO keep a dict of their report-only bars there) and is not read here.
6. **Coverage** (with `check_e0(..., day=)`, as every generic op passes it): the day's intervals against those its
   length in the market's time base holds at `interval_minutes` (default: the commonest gap between the day's own
   stamps), and each interval's locations against the day's. Below `min_coverage` of either is a cut-off file and
   fails; one interval only fails (no length can be read from it); a short day is noted. `E0Report.coverage` holds the
   counts (not the aggregates' member presence, which is `e0.aggregate_coverage`).

`decompose(market, spec, frame)` gives the **canonical frame** (`interval_end, location, area, lmp`, then each
component in canonical sign, the implied one as the remainder) that E1 reads. `E0Report` holds `identity`,
`energy`, `unconstrained`, `bounds`, `aggregates`, `reasons`, `notes`, `canonical`, `energy_series` (per area and
interval), `clipped`, `errors` and `coverage`; `E0Report.checked` names the checks that ran on something.

### E1: the network at the point

**Canonical conventions** (`chatlmp_markets.infer.panel`): congestion `c_i = −Σ_k SF_ik μ_k` with μ ≥ 0; loss
`L_i = −ℓ_i · energy` with ℓ = ∂Losses/∂P. So ℓ = −MLC/MEC (MISO, SPP), 1 − DF (NYISO), −loss/PRef (IESO), −MCL/MCE
(CAISO).

`E1Spec(method="regress", offset=False, anchor=None, holdout_every=4, shadow_sign=1, min_mu=1.0, min_energy=1.0,
rounding=0.01, congestion_median=0.01, congestion_p99=0.05, losses=True, loss_median=0.01, loss_p99=0.05,
allow_unidentified=False, coverage_min=None, penalty_tolerance=0.005, report_only=(), pool_days=1)`, read from the E1
rung's config (`e1_spec(market)`; defaults when the ladder has no E1 rung). `check_e1(market, spec, e0, constraints,
prior=None, exclude=None, library=None, mapped=None, interval=, key=, shadow=, before=())` takes an E0 report (or a
canonical frame) and the binding-constraint table (one row per interval and binding constraint, μ in the market's
posted sign) and scores what follows. **Pooled days** (`pool_days` k > 1; `before`, the earlier days' (E0 report,
constraints) pairs, which `markets.sf` and `markets.backcast` pass as the k − 1 price days before the day): the earlier
intervals train the fit and are never held out or scored, so a day whose binding constraints outnumber its training
hours (MISO's congested days) is pinned. The verdict is the day's own: its residuals, its reasons (a repeat, a sign
fault, a hold-out too small, an unpinned constraint, each only for the rows and constraints of this day: a constraint
that binds only on an earlier day and is not pinned is a note), `intervals` and `congestion`'s counts
(`congestion["pooled_intervals"]` counts the rest). The fit's own fields describe the pooled fit: `constraints`,
`locations`, `identifiability`, the shift factors, and the notes on the rows it left out or kept. A day with too few
hours and no pool says so in its identifiability reason. Pooling assumes the shift factors held across the days; the
read-off note says when they moved.
- **congestion**: `regress` fits shift factors on the training intervals and scores the held-out residual. Every
  `holdout_every`-th interval is held out, counted separately among the intervals with a binding constraint and among
  those without; the residual is scored on the observations that carry congestion, published or predicted (beyond half
  the rounding), and `congestion` reports `binding_intervals`, `heldout_intervals` (held out with a binding
  constraint), `trivial` (zero against zero, not scored) and `unpredicted` (held-out values whose prediction needs a
  factor their location's own intervals do not identify: `Fit.unidentified_at` names those (location, constraint)
  pairs, whose `sf` is NaN, never the minimum-norm 0; a note names them, and when every held-out value carrying
  congestion is unpredicted, that is a reason). With `offset`, an interval-wide term is removed against
  `anchor` (default: the first area's single-bus reference), and shift factors are relative to it (ERCOT's reference
  drift). `projection` corrects a `prior` (a location × constraint table) by the minimum-norm change: the shipped fit
  reproduces every interval (exact when the intervals' shadow prices are independent: ERCOT's DAM, where constraints
  outnumber hours), and the residual scored is that of a projection fitted on the training intervals only, on the
  held-out ones. `Projection.left_at_prior` names the (location, constraint) factors a location's own intervals leave
  at the prior;
- **losses**: per-location ℓ from the training intervals and the held-out loss residual (`loss_insample` when
  nothing is held out; `losses=False` where the price has no loss term: ERCOT);
- **the verdict**: `E1Report.ok` is False with a reason, **None ("not checked") when the congestion check had nothing
  to test** (no constraint binds, nothing is held out where none was asked for, or it is `report_only`), else
  True; constraints that bind too few times to hold any of them out are a reason (too little to test is not a pass); `E1Report.checked` names the checks enforced with evidence. `report_only` ("congestion", "losses") scores a
  check and reports it in a note, never as a reason: for a market whose bars are not measured yet;
- **identifiability** (`infer.diagnose`): the constraints the intervals do not pin fail `regress` unless
  `allow_unidentified`; never-binding and collinear constraints are notes;
- **the single-constraint read-off** (`infer.readoff`) wherever one constraint binds alone, with each pair's
  consistency; an inconsistent read-off is named in a failing congestion reason (shift factors moved, or a binding
  constraint is missing);
- **coverage**: with a `ConstraintLibrary` and the `mapped` keys, the share of shadow-price mass mapped
  (`coverage_min` is its bar).

A negative canonical shadow price fails, naming the rows: a market not yet on `shadow_sign=-1` is told to set it
(NYISO posts −μ); one already on −1 is told so, and that a row type posting either sign by design is marked
`either_sign=true` (kept in the fit, passed by the sign test), never `sign_bearing=false`. A binding table that
repeats an interval and constraint (a second run, a file read twice) fails with a reason naming it; the repeats are
left out of the score, never summed.

**`chatlmp_markets.infer`** exports the primitives: `pivot`, `shadows` (the panels; it raises `ValueError` on a
repeated interval and constraint, which `infer.panel.repeated_shadows` lists), `readoff`, `regress` (`Fit`),
`project` (`Projection`), `holdout_mask`, `loss_factors`, `fit_losses` (`LossFit`), `diagnose` (`Identifiability`),
and `ConstraintLibrary` (`Entry`): `observe(rows)` folds binding rows in (bindings, shadow-price mass, the limit
history as dated changes; an interval counts once per constraint across calls and a save and load, `Entry.observed`), `limit_at(key, t)`, `history`, `set_sf`, `coverage(mapped)`, `candidates(flows, t)` (rows
a what-if adds), `save`/`load` as JSON written atomically.

`tests/test_ladder_e0_e1.py` runs both rungs on synthetic fixtures of every component schema the package covers (ERCOT,
PJM, MISO, SPP, NYISO, CAISO, IESO; `tests/fixtures/schemas.py`) and on 15 deliberately broken fixtures, each of
which must fail with a named reason.

## Masked-supply back-cast

An additive change to interface version 2. Each module's docstring is
the full reference: `backcast/masked.py` (the stack, placement, the aggregate curve), `backcast/commitment.py` (the
inference MIP and its scoring), `backcast/e2.py` (the rung).

**The identity boundary (the default policy for masked offers).** Nothing here infers which
unit or location sits behind a masked code. `MaskedOffer` and everything built on it have no unit, plant, node or
location field; `FleetUnit`, the public fleet, has no code field; `Placement` and `SupplyMap.shares_for` are code-blind
(`shares_for` takes only the area the market published). The inference's columns are ordered by offer content, so
relabelling codes relabels the answer. `tests/test_masked_supply.py` and `tests/test_commitment_inference.py` hold
these. **A market package must not add a resolver**, and sets `MaskedOffer.area` only from a published attribution.

| Name | What |
|---|---|
| `MaskedOffer(code, hour, curve, seq=0, area=None, eco_min=None, eco_max=None, no_load=None, start_up=None, min_up_h=None, min_down_h=None, status="free", virtual=False, reserve={}, reserve_mw={})` | one code's curve for one hour, with only what the market publishes; `key` is `(code, seq)`; `status`: `free`, `must_run`, `unavailable` |
| `MaskedDay(day, hours, offers, initial_on={})`; `code_days(stacks)` | one day's stack, its checks and lookups; how far each code persists |
| `FleetUnit(id, source, capacity_mw, area=None, node=None, status="operating")` | a public fleet row; `source` is `eia860` or `market_list` |
| `place_fleet(units, level="area", places=None) -> Placement \| None` | shares of operating capacity; None when none is placed |
| `SupplyMap.of(areas, placement, stack, areas_of=None)`, `shares_for(published_area)`, `mode(stack)`, `pooled`, `nodes` | attributed offers go to their area, unattributed ones by the shares; with no placement and several areas, everything goes to one pool (`POOL`) |
| `aggregate_curve(offers, on=None) -> AggregateSupply` | the exact horizontal sum of committed curves, with the minimums held |
| `infer_commitment(stack, published, supply, products=(), options=InferenceOptions()) -> InferredCommitment` | the day's on/off status per key and hour, and the aggregates it implies; `missing` maps each hour a fit group had no generation target to what was not published (a member's figure: the group's sum is never partial), and `notes` says so |
| `check_aggregates(frame, areas, hours, products)` | the published table: `hour`, `area`, `capacity_available`, `generation`, `net_interchange` (net export), `demand`, `reserves:<product>`; a missing value is not published |
| `score_aggregates(inferred, published, hour_class, rung="E2")`, `classify_hours(intervals, classifier, binding, energy, penalty_priced)` | errors per `<measure>:<area>` and hour class, for `score`; hour classes from published facts only |
| `recovery(inferred, truth, stack) -> Recovery` | agreement with a known commitment (synthetic cases) |
| `E2Hour`, `E2Source`, `E2Options(commitment="inferred" \| "all_on", inference, solve_time_limit)` | a market's copper-plate inputs and published values, the protocol it implements, and a variant. `E2Hour.missing` names each input the source could not read for the hour: never default one to 0 |
| `E2Model(source, variants=, default_variant=, classifier=, mcp_keys=)` | an `HourModel` for `Harness` and `markets.backcast`; `scored_metrics()` is what `MarketData.scored("E2")` returns. `engine_sources()` is derived: the modules the rung, the model's class and the source's class reach by import (this package, the market's package, the core's `chatlmp.engine` and `chatlmp.model`), the market's parameter CSVs (in its package, and where its `MarketData.params_dir()` reads them), and what the source's own `engine_sources()` adds; a subclass overriding `run_hours` must call `missing_inputs`, `_commitment` and `_unscored` itself; `inputs_key` adds `e2_model` (areas, products, `mcp_keys`, the classifier as the day sees it); `stamp(variant, day)` is the harness's stamp, and keys the commitment it keeps in a live process; `fitted_metrics(variant)` names the metrics an inferred commitment was fitted to (`markets.backcast` scores them as `fitted:<metric>`) and `balance_metrics(variant)` (default none; a package overrides it) those the model's own inputs fix whatever the commitment (`balance:<metric>`, ahead of `fitted:`) |
| `missing_inputs(hour)`, `MISSING_INPUT` | what an hour lacks (its `missing`, an area's absent or non-finite demand, a non-finite fixed schedule); such an hour, or one without a generation target, is not cleared: its row's `missing` says what it lacks, `solve_status` is `missing_input`, its model columns are missing, and `markets.backcast` gives the count and the inputs as a reason |
| `copper_plate(hour, stack, supply, on) -> (Problem, meta)` | one hour's clearing problem |

**What is fitted, what is scored.** Generation (or demand + net interchange) and cleared reserves of online-only
products are always fitted, capacity available unless `fit_capacity=False`; net interchange and the published price are
never fitted, so E2's λ is out of sample. Areas that share unattributed supply are one fit group: the group's total
is fitted and each area is its share, so per-area scores there measure the placement, not the commitment.

**The stated tolerance** (`tests/test_commitment_inference.py`; six seeds, capacity published with 1% noise, a hidden
commitment from a priority list with $6 of noise per unit). Limits, start-up and minimum run published and areas
attributed: at least 75% of code-hours correct and committed capacity within 3% of the fleet in every hour. Curves only,
attributed or not (a market whose file carries curves only): 75% and 3.5%. These hold on synthetic data only, and are modest: a price-sorted fill up
to the published capacity agrees with this truth about as well on code-hours, because aggregates do not say which keys
were on when commitment departs from merit order. `InferenceOptions.penalty_capacity`, `capacity_band`, `merit_weight`
and `mip_rel_gap` were chosen on those cases and must be re-checked on a market's real data.

**Limits.** Aggregates pin down a set of keys, not each key: keys with the same curve and limits are interchangeable. Cheap offers from units that were in fact off and carry no published flag are not found: committing the cheapest keys up to the published capacity clears the same cheap MW as a copper plate over every offer, so inference corrects the capacity, not that price error (the failure measured on SPP's peak hours). Flags, floors and attribution are what can narrow it.
Forced status (`must_run`, `unavailable`, a missing row) wins over minimum run and down times. A status from a solve stopped by `time_limit` is an incumbent, and its rows say so (`commitment_status`, with the relative gap when it stopped in `commitment_gap`; `InferredCommitment.mip_gap` and a note); `markets.backcast` gives a reason for those hours, with the largest gap. In aggregate
mode masked reserve offers are not cleared. Real-data runs wait for the maintainers' decisions on that data.

## Node matching

`chatlmp_markets.nodes` reads no market data and no
network: a market package supplies its rows, and the module docstrings give the detail.

**Registry by date** (`nodes.registry`). `Node`, `Aggregate` (kinds `hub`, `zone`, `interface`, ...; rules `fixed`,
`equal`, `load_weighted`, `sensitivity`, `generation`) and `Membership` (one node's weight in one aggregate). Rows are
dated as parameter rows are: `effective_to` inclusive, a row may end on the day its successor starts, any other
overlap of one key is refused. `load(dir, market)` reads `nodes.csv`, `aggregates.csv` and `memberships.csv` (columns
`NODE_COLUMNS`, `AGGREGATE_COLUMNS`, `MEMBERSHIP_COLUMNS`, exactly, each row with one cell per column; numbers finite;
`source` required); `RegistryError` lists every error.
`NodeRegistry.node(id, day)`, `nodes_on`, `aggregates_on`, `members`, `weights(aggregate, day)` (`equal` gives 1/n),
`containing`, `diff(d0, d1)`. A `WeightSet`'s members live here under the weight set's id.

**Lexicons** (`nodes.lexicon`). A `Lexicon` per owner (`drop` station words, `expand` abbreviations, code
`suffixes`, the bus-name `stem`); `Lexicons` picks one by owner prefix. `name_tier(c, n)`: 3 exact, 2 prefix,
1 abbreviation, 0 none. `code_side_names(...)` builds a code's names (code, bus stems, filings with swaps and
mis-attributions handled, decoder spellings).

**Graphs** (`nodes.graph`). `StationGraph`: the market's published station adjacency (PJM's contingency list,
ERCOT's binding elements) per kV class. `SiteGraph.reach(site, kV, free)`: the physical sites one hop away through
junctions, or two through a free site.

**Matcher** (`nodes.matcher`). `Target`, `Site`, `Anchor` (`site`, `position`, `locality`; `basis` names the targets
whose positions it was built from, and hides it wherever they are hidden) and `Placement`; the
evidence classes `name`, `anchor`, `adjacency`, `locality`, `position`; a conditional-logit `fit`; `grade` (the core
curation queue's `confidence()`); `Matcher.run`, `Matcher.holdout`. **The auto-accept rule** (since interface
version 4 its gate compares counts and a near miss is wrong: [Changes](#changes)):
p ≥ `ACCEPT` (0.97), grade high, a name or anchor plus adjacency or locality, no voltage contradiction, zone
consistency, and an open `gate` (blind holdout precision ≥ `PRECISION` (99%) on at least `MIN_SAMPLE` (50) accepts;
an accept is right on the reference's own site id, or within `right_km` only of a reference that names no site; a
different site within `right_km` is a near miss, wrong and counted in the report's `near`).
With the gate not open, nothing is placed. `place_anchored` (the decoder step), `locate_research` (the research step),
`apply` (placing with bars, held targets and the veto). **`guard` refuses masked offer codes**: a target
whose origin names masked data (`masked_offer`, `masked_bid`, ...), an id or name matching
`MatchConfig.masked_patterns` (which a market must declare: `()` when it has none), a name or anchor from a masked
source, an anchor keyed by a masked code, and curated or research ids matching the patterns.

**Areas and ties** (`nodes.areas`). `assign(...)`: curated, then records, then OSM `operator` tags (through the
market's operator → area table), then polygons (weak). Disagreement at the deciding tier is a conflict: unassigned,
never resolved by a lower tier. It runs on the one resolver, `network.assign.resolve`, under its strict policy; `from_decision`
gives a resolver `Decision` this module's form. `ties(branches, assignment)`: a branch whose ends sit in different areas;
`tie_counts` and `compare_counts` check them by kV against published tie lists.

**Curation** (`nodes.curation`). `CurationStore` per market, in `$CHATLMP_MARKETS_CURATION/<market>` or else
`$CHATLMP_DATA/<market>/curation` (`curation_root`: the market's own data, `own_root(market)`), never inside the release
folder `$CHATLMP_DATA/markets/<market>/` that `markets fetch` replaces whole. Actions `match`, `place`,
`not-in-source`, `reject`, `area`; journalled, undoable, exportable. Every write names its actor
(`decide(items, actor)`, `clear(targets, actor)`, `defer(target, actor)`, `import_(doc, actor)`: `owner` for the person
who owns the curation, else the agent's id), and a row's provenance follows its actor. `effective(decisions)` gives the curated
placements (`review` is the row's provenance), the barred sites, the held targets and the curated areas; only the
owner's placements (`review` `owner-curated`) are reference truth for `Matcher.truth` and the holdout.
`queue(...)` the review queue; `orphans(...)`.

## Market data and the generic ops

The generic ops `markets.*` and the Markets view read a market's data
through one optional attribute of its plug-in module, `DATA`, beside `MARKET`: a `chatlmp_markets.data.MarketData`,
or a function of no arguments returning one (called once, on first use). `data_for(market_id)` returns it, or `NONE`
(a market with no data) when the module defines none; `MarketRegistryError` refuses a `DATA` that is not a
`MarketData` or whose function raises.

```python
# a market package's plugin.py (PJM, for instance)
PLUGIN = Plugin(name="pjm", requires=("markets",))
def MARKET(): ...
def DATA():
    from .data import PjmData        # class PjmData(MarketData): override what the market has
    return PjmData()
```

**Every member is optional.** The default says the market has none of that data, and the op that needs it refuses
with `unavailable` (exit 4), naming what is missing and the member that would give it. So a market package ships its
`Market` first and its adapters as they land.

| Member | Gives | Read by |
|---|---|---|
| `params_dir()` | the folder of its parameter CSVs | `markets.params`; E0's aggregates by default |
| `archive()` | the folder of the market's files (the ones you download yourself), read without writing | the `<id>_archive` doctor input; the default `synthetic_mark` |
| `terms(what, sources)` | the terms codes of the data a result read: `what` is `prices`, `constraints`, `nodes`, `params`, `mitigation_cases` (or `data`, all of it), `sources` the price sources it came from when the op knows them; default none (interface v5, additive) | every result's `provenance.terms`; `markets.list` and `markets.guide` (with `data`) |
| `price_days(price_source)`, `prices(day, source)` | the days with prices (`price_source` optional: that source's days); one source's rows on a day in the source's own columns (the E0 rung's config), `interval_end` canonical UTC | `markets.decompose`, `losses`, `sf`, `backcast` (E0, E1) |
| `constraints(day, price_source)` | binding constraints: `interval_end`, `constraint`, `shadow_price` (posted sign); optional `limit`, `penalty_class`, `penalty_priced`, `m2m` (true, 1 or Y on a market-to-market row) | `markets.constraints`, `sf`, `backcast` (E1) |
| `aggregates(day)` | E0's aggregates; None (the default) builds them from the parameter table's weight sets | `markets.decompose` |
| `nodes_dir()` | the node registry folder | `markets.nodes`; coordinates for `markets.losses` |
| `hour_model()`, `results_root()`, `store_layout()` | the back-cast `HourModel`, its `ResultStore` root and keywords (`day_col`, `key`) | `markets.backcast` (E2, E3) |
| `scored(rung)` | `{metric: error column or (model, published) columns}` of the stored rows | `markets.backcast` (E2, E3) |
| `mitigation_cases()` | `{case id: WhatIfCase}`: forward what-ifs only, never a replayed day | `markets.mitigation` |
| `vintage(what, day, price_source)` | a stamp of what `prices`, `constraints` or `aggregates` read that day (`price_source` optional) | every op's `hash_extra` |
| `no_data_reason(what, day, source)` | the market's own words for why the member `what` has nothing (a build floor, a data decision); None keeps the shared wording | every refusal naming that member, `details.reason` |
| `notes(op)` | short statements about this market for one generic op | that op's help, MCP description and `schema`; its result's `market_notes`; `markets guide --market` |
| `credit()` | the one line the market's data terms require on whatever shows its data (a copyright notice, a "Source: ..." credit), verbatim; default None (interface v5, additive) | every result on that market: its top-level `credit`, which `--format table` prints whole |
| `next_steps(op)` | lines added to one generic op's `next`, as `for <id>: ...` | that op's `--help` and `schema` |
| `synthetic_mark(what)` | why the data `what` names is invented test data, in words, or None when real. Default (`archive_mark`): the first line of a `SYNTHETIC` file (`SYNTHETIC_FILE`) at the archive's root, for anything but the `TABLES` (`params`, `terms`) | every op's `provenance.synthetic` and `basis`, and the `synthetic` field leading its result |

A package writes what it knows about a generic op through `notes` and `next_steps`, and never edits the `Op` (a package
that still assigns to `op.next` or `op.summary` keeps working). Help shows a market's statements whole, up to 400
characters per op, then points at `markets guide --market <id>`, because every MCP tool listing repeats it; the result
and the guide carry them in full. A hook that raises costs its statements, never the help or the op.

**Several sources.** `price_days`, `constraints` and `vintage` may take `price_source`, read by that exact name (a package's
own `source` or `process` argument means something else); a subclass that leaves it out still loads. An op reads a named `--source` (or the default) as far as the provider can: when `constraints` takes no source, a
non-default source's binding constraints are refused (`unavailable`, naming `constraints(day, price_source)`) or, where E0 only
uses them as a check, skipped with a note, so another process's constraints are never scored against its prices.

**"No data" is not "no feature".** An `unavailable` refusal's `details.cause` is `no_member` (the package has no such
member; the fix is the developer's hint) or `no_data` (it has, and found nothing; `details.reason` is the market's
`no_data_reason`, when it gives one).

**Currency.** `Market.currency` (ISO 4217, default USD) is what every price and money figure of a market is in; nothing is
converted. `Market.currency_key` names a parameter key instead when the code changes by date: `dated.resolve` fills
`currency` from it and `dated.currency_on(market, table, day)` reads it alone. `markets.list` and every result that carries
money give `currency`, and the money in `reasons` and `notes` is written with `model.money(code, value, spec)`
(`$1.00`, `C$1.00`, `EUR 1.00`; `model.per_mwh(code)` for the unit).

**Findings.** `prices` and `constraints` may return a `Read(frame, issues)` in place of the frame, and the result's
`issues` lists them. Returning a value keeps a provider stateless, as MCP calls run on separate threads.

**Invented data.** `provenance.synthetic` is on every `markets.*` op: true with `synthetic_reason` when
`synthetic_mark` marks what the op read, false when not, null when the provider's check failed. A marked result leads with a
`synthetic` field and has `provenance.basis` `synthetic`. `K.provenance(..., reads=(...))` names what an op read. An op
over `params` or terms is unmarked by an invented archive, because those are cited
documents; `markets.list` gives each row's `synthetic` reason, and a market's guide brief carries it too. Every op's
`hash_extra` includes the mark, so a job's stored result cannot outlive it.

**What a result leads with.** `READ_FIRST` of `commands.common` (`synthetic`, `ok`, `partial`, `reasons`, `issues`,
`notes`, `market_notes`, `credit`) come ahead of every other field, because agents cut results with `head -c`. A market package's own op
gets this by registering a `ReadFirstOp` (a generic op is a `MarketOp`, which also adds each market's statements).

**The ops** (`chatlmp_markets.commands.markets`; not frozen beyond their names and `--market`). Each takes
`--market <id>`, declares `side_effects=False` (none writes beyond its result; `markets.backcast` saves E2/E3 rows to
the market's stamped result store, its cache, unless `--stored`), gives `hash_extra` (the market's definition and the
vintage of every file and source it read), and answers with a `provenance` block naming the market, what it read and
the terms codes of its sources. Unknown markets are `not_found`, naming the loaded ones and how to add a market
package; `ercot` is one, since ERCOT's package (`chatlmp-market-ercot`) adds a case, not a market.

| Op | Answers |
|---|---|
| `markets.list` | the loaded markets, their structure, `currency`, `display_tz_label`, `gives` (which members each package has) and `has` (which of them hold data) |
| `markets.decompose` | E0 on one day: the identity, one energy price per area, the aggregates, components per location at one interval |
| `markets.constraints` | a day's binding constraints, each shadow price flagged where a penalty band's price (within half a cent), or the published `penalty_priced` column, set it. `--interval` (an index counted from 0, as for `markets.decompose`, or an ISO UTC end) adds `interval`, `interval_index`, `intervals_in_day` and `at_interval`, what bound in that interval; the day's other fields keep describing the whole day |
| `markets.losses` | ℓ per location (median of −loss/energy over the training intervals), with coordinates from the node registry |
| `markets.sf` | E1 on one day: shift factors, identifiability, held-out residuals |
| `markets.nodes` | the node registry on a day |
| `markets.backcast` | a job: one rung's scoreboard over days, against the ladder's bars; `partial` when cancelled between days |
| `markets.params` | the parameters in force on a day, the reserve requirements resolved, a diff since another day |
| `markets.guide` | With `--market <id>`: that market's own brief, then its package's guide (`guide`: `docs/guide/<id>.md`, one `force-include` line in the package's `pyproject.toml` carries it into the wheel; `docs/guide/markets.md`, "How a package ships its guide"), then the shared method (`text`). With neither: the shared method and `loaded`. `--authoring` is the plug-in author's part (`commands.guide.AUTHOR_SECTIONS`) |
| `markets.mitigation` | one what-if case of the market's mitigation step: the tests, the offers rewritten, prices before and after. For forward what-if runs only; it takes no day |

**On version 2's forms.** Every op that reads one day uses the market in force that day: `registry.on`, then
`dated.resolve` when the market names dated penalty or product keys (a key with no row on the day is `unavailable`,
because the penalty-priced flag needs its band prices). `markets.params` takes only the day's definition, so a missing
key cannot hide the rest of the parameters, and reports each requirement's reference by its scheme. `markets.list`
gives each class's `band_keys` beside its `bands` (which are empty until resolved); `response_min` may be null.
`tests/test_markets_ops_v2.py` holds these.

`tests/test_markets_ops.py` holds them to the core's agent contract on two synthetic markets
(`tests/fixtures/markets_world.py`): `fx_full`, with every kind of data, and `fx_bare`, with none.

**The Markets view** (`frontend-ext/`) reads the same ops through one route,
`POST /api/markets/op/<name>` (`chatlmp_markets.api`). An expected refusal (`api.EXPECTED`) answers 200 with the error
document, so an ordinary day logs no browser console error: `api.view_status(code)` is the rule for any route the browser
calls, and `api.STATUS` keeps its meaning. A market adds sections to it through the core's
`registerPanelSection` with `tool: "markets"` and an id `<market>:<panel>:<name>`; `frontend-ext/README.md` has the
panels and the rules.

## Mitigation steps

`chatlmp_markets.clearing.mitigation` is the module and its
docstring the full reference. `chatlmp_markets.clearing` re-exports its public names, and the full path works too.

**For forward what-if runs only.** A replay or back-cast reads the published prices, which already carry whatever
mitigation the market applied, and never runs a step. `run(mode=...)` refuses anything but `"what_if"`, and the op's help
says so.

**Market values are inputs.** No threshold, cap, floor, reference level or owner is a default here; a market package reads
them from its dated tables and builds the step.

```python
from chatlmp_markets.clearing.mitigation import ConductImpact, Threshold

step = ConductImpact({"bca": Threshold(pct=3.0, adder=100.0)}, {"bca": Threshold(pct=2.0, adder=100.0)},
                     groups={"u1": "bca"}, references={"u1": 30.0}, scope="own_node")
res = step.run(problem)   # problem is left unchanged
res.tests, res.mitigated, res.offers, res.reference, res.final, res.state, res.prices(), res.summary()
```

| Shape (`step.shape`) | Record, parameters | For |
|---|---|---|
| `cct_two_step` | `TwoStepSCED(CCTParams, owners, moc, floors, available, keep_mw, rows, options)` | ERCOT |
| `three_pivotal_supplier` | `ThreePivotalSupplier(TPSParams, owners, cost_schedules, required, rows, options)` | PJM |
| `conduct_impact` | `ConductImpact(conduct, impact, groups, references, scope, mitigate_to, options)`, `Threshold(pct, adder, combine, exempt_below)` | MISO, SPP, NYISO, IESO |
| `dcpa` | `DynamicPathAssessment(DCPAParams, owners, debs, net_load, rows, options)` | CAISO |

- **`MitigationStep`** (a `Protocol`): `shape`, `run(problem, *, mode="what_if", state=None, clear=True)`, and the call
  `(problem, RunContext) -> problem`, so a step is a `clearing.runs` transform.
- **`MitigationResult`**: `tests` (`StepTest`: `subject`, `kind`, `passed`, `reasons`, `metrics`, `side`), `mitigated`
  (`MitigatedOffer`), `offers` (only those changed), `problem`, `reference` and `reference_run`, `final`, `state`, `notice`.
- **`HourState`** carries ERCOT's stickiness between intervals of an hour: pass `res.state` to the next interval.
- **`WhatIfCase(id, title, step, problem)`** is what `MarketData.mitigation_cases()` gives `markets.mitigation`.
- **A pass graph's hook** (`PassGraph(mitigations=)`) is `lambda ctx: Mitigated(step.run(ctx.problem).offers)`.
- **Not modelled:** reserve offers are not rewritten; start-up and no-load offers are not conduct-tested.

**Gates**: `tests/test_mitigation_ercot.py` (ERCOT's two-step mitigation over a
twelve-interval synthetic hour against a reference worked by hand and a merit-order oracle with no solver, including
stickiness), `tests/test_mitigation_shapes.py` (the PJM-shaped pivotal-supplier toy, conduct and impact with a failed and
a passed conduct test, the CAISO-shaped path assessment), and `tests/test_composition_passes_runs.py` (a step through a
pass graph's hook, and as a `Chain` transform by every route).

## Fundamental supply stack

`chatlmp_markets.backcast.fundamental`, whose public names `chatlmp_markets.backcast` re-exports.
A reference-price model for markets whose offers are never public: heat rate × public fuel price, published nuclear, hydro
and wind output, and intertie supply modelled from the neighbour's price.

**Provenance.** Every number is a `Sourced(value, basis, source)`; `inferred(v)` and `published(v, source)` build them. An
unlabelled number is inferred, and a published one must name its source. `StackPiece.basis` is inferred when any input is,
and always for an intertie (the response to a neighbour's price is modelled). `FundamentalResult` has `provenance`
{"<piece>.<input>": Sourced}, `inferred` (the keys of the inferred inputs) and `basis`, always `"inferred"`: the price is a
model's, whatever went in.

```python
from chatlmp_markets.backcast.fundamental import ThermalTranche, build_stack, inferred, published

stack = build_stack([ThermalTranche("cc", "gas", published(3000, "fleet"), inferred(7.0), inferred(3.0))], [], [],
                    {"gas": published(3.1, "gas hub")})
res = stack.clear(published(2500, "market demand"), price_floor=-100.0, price_cap=2000.0)
res.price, res.marginal, res.basis, res.inferred, res.row()
```

| Name | What |
|---|---|
| `ThermalTranche(id, fuel, capacity, heat_rate, vom, availability)` | MW of `capacity × availability` at `heat_rate × fuel + vom` |
| `PublishedOutput(id, kind, output, price=None)` | a fixed block, or offered at an assumed `price` |
| `IntertieModel(id, neighbour_price, hurdle, import_limit, export_limit, slope)` | an import offer and an export bid, each sloped |
| `build_stack(thermal, outputs, ties, fuels)` → `FundamentalStack` | `pieces`, `fixed`, `supply_curve()`, `problem(demand, ...)`, `clear(demand, ...)` |

A price set on a sloped piece is good to the LP cutter's step ($0.01 by default). A market's `HourModel` calls this per
hour and stores `FundamentalResult.row()`.

**Gate:** `tests/test_fundamental.py` recovers a known stack, written as a literal, in order and at prices worked by hand
and by a bisection on that literal; it tests the provenance flags input by input.

## Interface version 2

The additive changes the market packages asked for (`docs/interface-gaps.md` holds the evidence, the breaking
proposals and the migration notes). Every field below has a default, so a version-1 caller builds the same
records and the same markets, and `Market` construction checks a new field only when it is set.

### Dated values, one market for every day

- `PenaltyClass.band_keys`: the bands with each price a parameter key. `Product.response_key`, `duration_key` and
  `duration_keys` (per process): keys in minutes. `Product.durations` (hours per process) and `duration_in(process)`.
- **`resolve(market, table, day)`** (`model.dated`) returns the market with those numbers filled as in force on the
  day; a record without keys is kept. `dated_keys(market)` lists every key the dated fields name.
- `Area.active`: a key whose value is true, false, or the list of processes the area clears in; a day without a row
  means out. `active_areas(market, table, day, process=None)`; a key missing from the table is an error.
- `Product.direction="symmetric"`, `response_min=None` (no response window), `Requirement.kind="mileage"`.

### Markets by day

A plug-in module may define `MARKET_ON(day) -> Market` beside `MARKET`. `registry.on(id, day)` calls it once per day
(cached until `reset`) and refuses, as for `MARKET`, a result that is not a `Market` or carries another id, or a call
that raises. A market without it is the same on every day. Use it where structure, not only values, changes by date
(an area that joins the market on a given day). For a day its definition does not describe (before the market design it models),
`MARKET_ON` raises `registry.NotDefinedOn(message, since=, until=)`: `on` passes it through, and the ops answer
`unavailable` naming those days, not `internal`.

### References and lags

`model.refs`: a key field holds `<scheme>:<name>` with scheme `key`, `series`, `registry` or `builder`, or a bare
parameter key; text whose prefix is not a scheme is a bare key, so every v1 value keeps its meaning.
- `parse_ref(text) -> Ref`, `ref(scheme, name)`; `references(market)`: every field holding one (`RefUse`), with
  `Requirement.curve` only when it has a scheme.
- `Resolver(table, series=, registry=, builders=)`: `value(text, day, **kw)` (kw reach series and builders, e.g.
  `region=` for a family), `members(text, day)` as {member: weight} (dated membership through a `NodeRegistry`:
  `has_aggregate` is new there), `known(text)`, `unresolved(market, schemes)`.
- Lags: `parse_lag(text)` reads `OD-<n>`, `same_interval` and `latest` (a `Lag` with `day(d)`), else None;
  `refs.unparsed_lags(market)`. Construction does not enforce the grammar.
- `LocationSet.family=True`: `members` names the data giving {region: members}; a requirement over it stands for one
  row per region.

### Passes, runs and the clock

- `Pass.carry_da`: the day-ahead passes whose commitments a real-time pass honours; only on `rt_chain`, each a pass of
  `da_passes`.
- `Horizon(key, unit)` on `Run.horizon` (look-ahead) and `Pass.horizon` (study period). Unit `steps`: the value is
  a list of each interval's minutes ([Look-ahead](#look-ahead)).
- `ProcessClock(process, interval, cadence, deadlines)` in `Market.clock` (keys; minutes), `Market.time_base` (a
  timeline base id); `clock_on(market, table, day)`.

### Areas, links, rows and duals

- `Area.balance=False`: an external area with no balance row; only `proxy` and `radial_intertie` links may join it.
- `Link.turnaround`: the key of a DC tie's turn-around factor.
- `InjectionRow` and `Market.injection_rows`: kinds `transfer` (MISO's RDT), `nisl` (IESO's one system row,
  `delta=True`), `interchange` (NYISO's DNI), `capacity` (SPP's ILC: a `floor` on committed capacity), `other`; the
  market checks its sets, links and penalty class. `floor` (a key) is a lower limit as it stands.
  `Link.nisl` still works and still gives one row per key (`links_from_market`).
- `Dual.in_lmp` (default True) and kind `unit_cap`; `PriceOutput.outside_lmp`.

## Research records

`docs/research.md`. One record format (`COLUMNS`), `RecordRules` and `RankRule` as a market's data, `load_records`,
`read_elements(path, rules)` (only a dataset's `extract/elements.csv`; both drop barred rows, counted in
`attrs["barred"]`), `dataset_dirs`, `filed_rank`, `filed_mva`, `kv_levels`, `xfmr_pair`.
`tests/test_research_records.py` holds every rule on synthetic element files.

## Network calibration

The docstrings of `network/calibrate.py` and `network/targets.py` are the full reference. `calibrate(case, adapter)` with a `MarketAdapter` (a market package's registry mapping and its
`Reference`, per pair where needed), `Method`, `SignTest`, `TopologyEvent`, `Pair`, and the result `Calibration`; `setup`,
`fit`, `fit_identified`, `identified`, `sign_test`, `pair_metrics` for a market that composes the steps. `targets`:
`MarketTargets`, `Published`, `report`, `pairs_from_fit`, `shift_factor_residuals`, `ac_loss_factors`,
`loss_factor_residuals`, `limit_flow_residuals`, `tie_flow_residuals`, `Yardstick`, `yardstick_report`. The conductor
catalogue stays where it is; a `conductor-derived` tier takes its path.

## Area assignment and the interconnection cores

`network.assign.resolve(stations, evidence, *, polygons, positions, adjacency, barrier, policy, contains)` is the one
area-assignment resolver: every station's area comes from the first tier that answers (`curated`, `record`, `operator`,
`polygon`, `graph`), and each `Decision` keeps its tier, sources, confidence, conflicts and evidence. A region supplies
`Evidence` rows and a `Policy`:

| | East (`network.east_evidence`) | West (`network.west.assign`), `nodes.areas.assign` |
|---|---|---|
| Disagreement inside a tier | the heavier area wins at `dominance` (2×), otherwise the next tier | `Policy(stop_on_conflict=True)`: unassigned, areas listed, no lower tier asked |
| Polygons | shapely geometries; an overlap answers nothing | even-odd rings through `contains`; an overlap is a conflict |
| Last step | the graph tier, confidence-weighted, with `adjacency` | `west.propagate`, on `spread_majority`: most neighbours, and a tie waits |

The West's region-specific evidence stays in `network.west`: the operator rules (`operator_area`), `BA_EXTENT`, and
`plant_prior`. The East's stays in `network.east_evidence`. `network.east.build_core` and `network.west.build` write the
cores; the slices are `network.slices` (East) and `network.west.slice_case`; usage is in the docstrings of
`network/east_build.py` and `network/west/build.py`, and the repository's `docs/markets/data.md` describes the builds.
Nothing derived from OpenStreetMap goes in git.

## Shared test kit

`chatlmp_markets.testing` is for market packages' own tests; the package never imports it at run time. Its module
docstring is the usage note, and `docs/guide/markets.md`, "Hardening", lists the test-hook points.

- **Contract:** `ops_under(prefix, allow_empty=False)` (no op under the prefix raises LookupError), `check_op(op)`,
  `check_case_provider(provider)`, `recording(data, base=None)` (logs every `MarketData` member called, or `base`'s),
  `uncovered_reads(op, inputs, market_id)` (the reads a `hash_extra` does not stamp, found by running both).
- **Adapter fuzz:** `csv_variants(text, rng)`, `fuzz_parser(parse, texts, allowed=..., seed=..., n=...,
  stable=("repeated-rows",), invariant=None)`: a value parsed from a `stable` variant must equal the good text's, and
  `invariant(variant, value)` may return a message for a value that breaks the caller's rule.
- **Parameter tables:** `good_param_rows()`, `param_csv(rows)`, `param_mutations(rows)`.
- **Time:** `dst_days(year, base)`, `wall_stamp(rng, base)`.
- **Sandbox and the core's suites:** `sandbox_env(root, plugins)`, `core_clone(repo_root)`, `core_suite(repo_root, name)`.
- **A market:** `minimal_market(id, **over)`.

## What a market package may rely on

| A market package's work | Relies on |
|---|---|
| Parameters and its `Market` | the data model, its invariants checked on construction, the CSV format and `params.load`; `python -m chatlmp_markets.params validate` |
| Its file readers | the timeline adapters and bases; `PriceSchema` for E0 on synthetic fixtures; `chatlmp_markets.files` for filing what a person saved |
| Clearing an interval | `Area`, `Link`, `Location`, `WeightSet`, `PenaltyClass`, `Component`; `ParamTable.at_interval`; `PriceOutput` and `Dual` as its output; [Clearing core](#clearing-core): `Problem` and its inputs, `SolveOptions`, `Solution` and its dual signs, the pricing run, `Curve` semantics and `Cutter`, `Row`/`PenaltyTable`/`Relaxation`, `assemble` and the post-processing functions, `losses` |
| Reserves | `Product`, `Requirement`, `LocationSet` and the hierarchy rules; [Reserve framework](#reserve-framework): the input records, `Problem.add_*` for reserves, `Solution.reserve`/`sigma`/`mcp`/`mcp_terms` and their signs, `location_nodes`, `requirements_from_market`, `single_product`; `resolve` before a solve, `Product.duration_in`, symmetric products (mileage requirements and families of regions are valid data the reserve builder still refuses) |
| Runs and passes | `Run`, `Pass`, `Market.processes()`, `price_setter()`; [Runs and fast-start pricing](#runs-and-fast-start-pricing): `Chain`, `ChainResult` and its publishing rules, `RunContext` and the transform signature, the generic transforms, `CapRegime`, `Adder`, the fast-start records and `FastStartPricing`; `Problem.solve(source=)`, `copy`, `replace_offer`, `remove_offer`, the `relaxed` status, `Solution.commitment_level`; [Passes and external areas](#passes-and-external-areas): `PassGraph`, `Demand`, `Carry`, `Mitigated`, `GraphResult`, back-cast mode, `chatlmp_markets.externals`; `InjectionRow.floor` and `kind="capacity"`, `Row.capacity`, `Pass.carry_da`, `Horizon`, `injection_rows_from_market`, `Dual.in_lmp` |
| Real-time replay | [Look-ahead](#look-ahead): `Lookahead`, `State`, `Ramp`, `Storage`, `Terminal`, `LookaheadSolution` and its signs, `roll`, `solve_chain`, `WindowPlan`, `plan`, `stages`, `Horizon(unit="steps")` |
| Its back-cast ladder | `Rung`, `PriceSchema`/`IdentityReport` (E0), `PriceOutput.stamp`/`params_as_of`, the registry; `E0Spec` and `E1Spec` in its ladder's config, `check_e0`, `check_e1`, `aggregates_from_params`, `ieso_clip_resplit`, the canonical conventions, `ConstraintLibrary`, the scoreboard and its bars; `HourModel`, `Harness`, `ResultStore`, the stamp encoding |
| Rung E2 | [Masked-supply back-cast](#masked-supply-back-cast): `E2Source`, `E2Hour`, `E2Model`, `MaskedOffer`, `MaskedDay`, `FleetUnit`, `place_fleet`, the aggregates table of `check_aggregates`, `InferenceOptions` |
| What-ifs | [Mitigation steps](#mitigation-steps), `MarketData.mitigation_cases`; [Fundamental supply stack](#fundamental-supply-stack) for markets without public offers |
| Ops and panels | `MarketData` and `DATA` ([Market data and the generic ops](#market-data-and-the-generic-ops)); the registry (`markets.*` ops take `--market <id>` = the plug-in name), the doctor features; the `markets` panel-section ids |
| Node registry and matching | `nodes.registry.load` and the CSV format; `Lexicon` per owner; `Matcher`, its auto-accept rule and `holdout`/`gate`; `CurationStore.for_market` |
| Its network | `network.assign` (`Evidence`, `Decision`, `Policy`, `resolve`, `spread_majority`, `spread_subareas`); `nodes.areas` for `ties`, `tie_counts`, `compare_counts`; `decisions.parquet` (East) or `assignment.csv` (West), read for how weak each station's area is; `network.slices` and `network.west` for the slices; `chatlmp_markets.network` and `chatlmp_markets.research`, with the market's own `MarketAdapter`, `MarketTargets` and `RecordRules` |
| Version 2's forms | [Interface version 2](#interface-version-2): `resolve`, `MARKET_ON`/`registry.on`, the reference grammar and `Resolver`, `parse_lag`, `Component.derived`/`derive_columns`, `InjectionRow`, `Pass.carry_da`, `Horizon`, `ProcessClock`; their migration notes are in `docs/interface-gaps.md` |

Not frozen, and free to change: module-private names (leading underscore), error message wording, and anything not
exported in `__all__`.

## Changing a frozen interface

1. **Additive changes** may land in a normal change (version 2 gathered a set of them and bumped the version, so a
   package can require them with `INTERFACE_VERSION >= 2`; no package checks for equality with 1):
   - a new optional field with a default;
   - a new function or record;
   - a new allowed value of a `Literal`;
   - a looser check.

   Update this page and `tests/frozen_surface.json` in the same commit.
2. **Breaking changes** need a deliberate step. These are: renaming or removing a name or field, changing a field's
   meaning or units, a new required field, a stricter check, or a change to the CSV format or the canonical time.
   - Bump `INTERFACE_VERSION`.
   - Record the change and its reason under [Changes](#changes).
   - Update every package that builds against it in the same change.
   - Have the maintainers approve the change before it merges, because every market package depends on it.
3. **Never change behaviour silently under an unchanged name.** If a meaning must change, add a new name and
   deprecate the old one.

### Changes

Newest first. Each entry lists what a caller of the version before can notice.

- **Interface version 5.** Breaking by rule 2: the network builds read public inputs only.
  - **Added (additive):** `MarketData.terms(what, sources)` and `MarketData.credit()` (under
    [Market data and the generic ops](#market-data-and-the-generic-ops)); `commands.common.ReadFirstOp`;
    `release.cases` (`ReleaseCase`, `market_cases`, `built`, `released`), the one release-case provider a market
    package registers its `<m>-osm` and `<m>-ac-osm` cases with, whose notice quotes the verifier's one line
    (`verify.reader.verification_line`); `files` (`import_files`, `Target`, `Skip`, `Filing`), the one filing of a
    user's own downloaded files ([Your own files](#your-own-files)); `params.file_notices`, `params.notices` and
    `ParamTable.notices`, a parameter table's notice ([Parameter tables](#parameter-tables)); `network.west.INPUT_KEYS`,
    `ENRICH_KEYS`, `load_inputs` and `load_enrich`, and `network.east.ERCOT_YAML` and `ercot_polygon`.
  - **Changed:** `commands.common.terms_codes(d, sources, what)` asks the package's `terms`; `data.TABLES` is `params`
    and `terms`; each doctor input of this plug-in names its guide as a path from the repository's root
    (`markets/common/docs/guide/markets.md`, with the heading); the marks check stamps a `credit` too
    (`testing.marks_for`, `stamp_marks`, `MARK_CREDIT`, added), and `testing.missing_marks` requires every generic
    panel to show it (a package's sections still need only `synthetic` by default).
- **Interface version 4.** Breaking by rule 2. Every new field has a default and is trailing, except `State.hidden`
  (under "Moved positional parameters" below), and `tests/test_interface_v2.py` still holds the v1 surface.
  - **Removed or renamed:** nothing a market op returns.
  - **Calls that worked and now raise (4):** `CurationStore.decide`, `clear`, `defer` and `import_` take a required
    `actor` (`TypeError` without it; a blank or non-string actor `ValueError`), and the owner's re-import of rows
    credited to the owner needs `owner_rows=True`; a `Matcher` built with a `MatchConfig` whose `masked_patterns` is
    undeclared raises `MaskedCodeError` (declare `()` for a market with no masked codes); `east_evidence.province_of`
    needs the Ontario polygon and `collect_nyiso` needs `states=` or the NYISO polygon; `research.read_elements(path,
    rules)` takes the market's `RecordRules`, so it never returns a barred row.
  - **Rows no longer returned (1):** `research.load_records` and `read_elements` drop excluded and restricted rows (and a
    later dataset's re-quote of one) before any caller sees them, counting them in `attrs["barred"]`, where they came
    back flagged with a `skip` reason; an excluded id is matched without case or zero padding, a restricted token in
    every column of the row as filed.
  - **Moved positional parameters (1):** `nodes.matcher.State.__init__` gained `hidden: frozenset = frozenset()`
    ahead of its private `_ix` parameter, so its third positional argument is now `hidden`: a call that passed `_ix` by
    position now passes it as `hidden`. Pass `_ix` by name, or not at all (no package passes it).
  - **Changed shapes (2):** `markets list` without `--market` or `--full` gives one short row per market (`id`, `title`,
    `plugin`, `currency`, `display_tz`, `display_tz_label`, `price_sources`, `default_source`, `has`, `gives`,
    `price_days`, `synthetic`, `data_error`, and `areas` as ids); `--market <id>` and `--full` give the rows as before.
    An op's `--help --market <id>` shows that market's statements only.
  - **Changed meanings and corrected numbers under unchanged names:**
    1. an `--interval` end with no offset is UTC, not the machine's zone;
    2. `markets backcast --start D --days N` is the N calendar days from D, each without data in `days_without_data`
       with its reason (so the run is not ok), never replaced by a later day; a window with no day with data at all is
       `not_found` (exit 3) with the range, before a job exists;
    3. an exact tie at an area's balance is priced at its incremental price, the same whatever the input order or
       presolve, or at the last MW served when only a shortage could take the next (`Solution.info["incremental_areas"]`,
       `["incremental_infeasible"]`);
    4. a row, balance or requirement the scheduling run relaxed is priced at the pricing parameter in a `bounded_slack`
       pricing run (`info["bounded_at_parameter"]`, `["bounded_full"]`);
    5. a pricing run re-cuts every sloped piece around its own marginal values, and a solve with a binding row is
       polished until every marginal piece prices within a hundredth of a cutter step of its curve; an exclusive lossy
       link's binaries are continuous in the LP whose duals are the prices; `curves.steps` keeps to `max_steps`;
    6. `raise_to_flow`'s `penalty_priced` is the slack and the first band, and a collective facility with no overload of
       its own is not `relaxed`;
    7. `Fit.sf` is NaN (and `markets.sf`'s factor null), not 0, where a location's own values do not identify it
       (`Fit.unidentified_at`), and a `ConstraintLibrary` counts an interval once across calls and reloads;
    8. node matching: `matcher.gate` compares the floor with the counts (`right >= floor * accepted`), never with a
       rounded precision, and its `why` gives the counts; an accept on another site within `right_km` is a near miss,
       counted wrong and reported in the new `near` count; only the owner's curated rows (`review` `owner-curated`) are
       reference truth; an `Anchor(independent=False)` is no evidence and places nothing; a curated site id keeps its
       own type (`0042` stays `"0042"`) and site ids compare as text; names fold accents before keeping A-Z and digits,
       and the kV strip needs the tag to end its word;
    9. the network builds: plants at one station share one vote by MW, `spread_majority`/`propagate` spread to a fixed
       point by default, a graph tie is a conflict and a tie left standing is unassigned, a DC element matches a
       station within 5 km only, `(unassigned)` is never an area-graph node, `tie_table`'s `_a` columns describe
       `area_a`, and the evidence and slice corrections change what the builds write;
    10. every stored E2 row's stamp changes once, so each stored day is re-cleared on its next run;
    11. `MitigationResult.prices()`'s `reference` is deprecated for `tested`, the LMP of the run the tests read;
    12. `network.calibrate`'s held-out scores leave out a held-out pair whose contingency was inferred (it stays out of
        training too, with its group): its outage was chosen to fit that pair's own row, so it is no out-of-sample
        test; `holdout_split` returns only the scored ones, and the summary adds `heldout_pairs` and
        `heldout_inferred_unscored`.
  - **Stricter checks (input that passed is refused):** `markets backcast --rung E3` (E3 is not built), an E2 hour model
    with no day, a negative `--interval` index; `testing.ops_under` with no match (`allow_empty=True` allows it) and
    `testing.fuzz_parser`'s repeated-rows values (`stable=`, `invariant=`); `Segment` (a non-finite or negative piece,
    an unknown eligibility), an `Offer(segments=)` whose prices fall, `Bid` (non-finite quantities, a maximum below its
    minimum), a minimum requirement over no node, an unweighted membership during a fixed rule, a near-zero
    elimination pivot in the Western slice reduction; a `decisions.csv` row with an unknown action, no target, a
    placing row without its finite position, an area row without its area, or a provenance that is not its actor's;
    a node-registry row with a non-finite number or the wrong cells; the masked-offer guard (`nodes.matcher.guard`) on
    every way into placement: labels naming masked data, anchors and ids matching the market's masked patterns; a
    non-positive `Evidence` weight.
  - **Additive:** `Fit.unidentified_at`, `InferredCommitment.mip_gap`, `Entry.observed`, the `Solution.info` keys,
    `intertie_split`'s `hurdle`, `solve_chain(..., replay=)` and `roll(..., replay=)`; `markets list --full`;
    `tested` and `PassResult.notes["mitigated_offers"]`; the doctor's `<id>_archive` inputs and the view's marks;
    `Anchor.basis` (the targets whose positions an anchor was built from: hidden with them) and
    `Matcher(..., reference="all-curated")`, a diagnostic whose `gate` never opens; `testing.ui_marks`,
    `missing_marks`, `stamp_marks` and `MARK_*` (`frontend-ext/kit/marks.mjs`); `E0Spec.aggregates_report_only` and
    `E0Report.report_only`; `E2Model.balance_metrics(variant)` and `balance:<metric>`; E1's
    `congestion["unpredicted"]`; E2 rows' `commitment_gap`; `markets.sf`'s `unidentified_at`; `markets.nodes`' notes
    on a fixed hub not summing to 1; `network.west.slices.unassigned_inside` and the slice report's `unassigned`;
    `markets.list`'s `narrow=("market",)` (a listing cut by a server's size cap names `--market` in its fix);
    `markets backcast`'s `reasons` names every failed bar as `bar failed: ` and the bar's own reason, so `ok: false`
    never comes with an empty `reasons`; a `no_data` refusal's `fix` is the market's own reason when it gives one.
  - **The core requirement:** this package needs a core with `Op.narrow`; a piecewise-linear cost row is offered as the
    core offers it (`tests/test_clearing_ieee118.py`).
- **Interface version 3.** Breaking by rule 2: changed meanings and stricter checks; no name or field of version 2 is
  removed or renamed, every new field is trailing with a default, and `tests/test_interface_v2.py` still holds the v1
  surface. A package can tell the new meanings by `INTERFACE_VERSION >= 3`.
  - **Pass and fail made honest.** `Scoreboard.ok`, `E1Report.ok` and the `ok` of `markets.backcast` and `markets.sf`
    are `bool | None`, None when nothing was enforced, with a leading note. `markets.backcast` is also not `ok` when a
    day of the window was not scored, the job was cancelled, or an hour's commitment stopped short of optimality; a
    `bias` bar bounds |bias|; `from_rows` leaves out rows that did not solve; `Composite.dropped` lists only the parts
    cut to zero. E1 holds out binding and non-binding intervals separately, scores the congestion residual only where
    congestion is published or predicted, tests a projection out of sample, labels an in-sample loss residual
    `loss_insample`, and an E1 bar with a `min_n` fails a window with no congested held-out observation. An E0 day cut
    to a fraction of its intervals or locations fails (`check_e0(day=)`). E2 metrics the inference was fitted to are
    scored as `fitted:<metric>`. Calibration holds out by element and branch together, withholds the `calibrated` tier
    from a fit that did not converge, reads a correlation bar as a floor, and its `pair_rows` `rms_prior` and
    `rms_calibrated` are RMS errors. A package that reads `ok` treats None as not passed (`if ok is not True`) and
    states `report_only` instead of a bar of 1e9.
  - **A stored score is refreshed whenever anything it depends on changes:** `backcast.module_sources`, `package_data`
    and `stamps.classifier_key`; `E2Model.engine_sources()` is derived from the import graph plus the market's parameter
    CSVs; `E2Model.inputs_key` adds `e2_model`; `E2Model.stamp(variant, day)` keys the commitment kept in a live
    process.
  - **A missing input is never scored as if it were zero or present:** `E2Hour.missing`, `InferredCommitment.missing`,
    `backcast.missing_inputs` and `MISSING_INPUT`, `E0Spec.aggregate_min_share`, `AggregateResult.present` and
    `unchecked`, `e0.aggregate_coverage`, and `markets.decompose`'s `aggregates[].present` and `unchecked`. An E2 hour
    with a missing input, a non-finite demand or no generation target is not cleared; an aggregate missing a member in
    an interval is not compared there; a non-finite parameter value is a load error.
  - **Engine rules.** New: `Row.side_limit`, `clearing.external_key` and `bands(..., rows=)`, `Relaxation.over_of`,
    `Composite.cut`, `registry.NotDefinedOn`, and the optional `either_sign` constraint column. Corrected: each side of
    a two-sided row sizes its percentage bands on its own limit; a fast-start composite above `cap` has its `cap_drop`
    parts cut by the excess, and every segment is priced at min(price + adder, cap); an E2 requirement any of whose
    products is offered is met by those offers only; a row's penalty-priced flag compares its dual with the first band
    of the side that binds. Refused: a three-part `Offer` given as `segments` with a minimum above 0 and no
    `ThreePart.min_energy`; a row with no kV where the penalty table's first rule for its class names a tier.
  - **New, additive:** `Chain(mcp_caps=)`, `PassGraph(mcp_caps=)` and `ChainResult.mcp(..., capped=)`; `E1Spec.pool_days`
    and `check_e1(..., before=)`; `Scoreboard.ungated`; `E0Spec.interval_minutes` and `min_coverage`;
    `E0Report.coverage` and `checked`; `E1Spec.report_only`; `E1Report.checked`; `Projection.left_at_prior`;
    `InferredCommitment.ni_fitted`; `E2Model.fitted_metrics(variant)`; `markets.backcast`'s `checked` and `ungated`;
    `partial` in `READ_FIRST`; a dated key asked for before its first row is refused naming that first day.
- **Interface version 2**, additive over version 1 ([Interface version 2](#interface-version-2); the market packages'
  notes are in `docs/interface-gaps.md`). Nothing version 1 froze changed: no name or field removed or renamed, every
  new field has a default and comes after the v1 fields, every v1 `Literal` value is still allowed, and no check became
  stricter for a record that sets no new field. `tests/frozen_surface.json` pins `Literal` values too and keeps the v1
  surface. Added under version 2: the pass graph and `chatlmp_markets.externals`; `clearing.lookahead`; the
  masked-supply back-cast; `clearing.mitigation`, `backcast.fundamental`, `MarketData.mitigation_cases()` and
  `markets.mitigation`; the one-day ops reading the market in force that day; `MarketData.synthetic_mark`,
  `SYNTHETIC_FILE`, `TABLES`, `archive_mark`, `provenance.synthetic` and the `basis` value `synthetic`;
  `markets.constraints --interval`; `markets.guide` with `--authoring`, `guide` and `loaded`; `MarketData.notes`,
  `next_steps` and `no_data_reason`, `data.Read`, the optional `price_source`, `--source`; `Market.currency` and
  `currency_key`, `model.money` and `per_mwh`; `chatlmp_markets.testing`, `MarketData.offer_disclosure()`,
  `provenance.inferred` and `provenance.basis`. Also under version 2: a residual of exactly a tolerance passes; the
  view's route answers an expected refusal with 200; `market_stamp` digests a canonical form of the market
  (`definition_digest`); NaN in the clearing records, a duplicated or NaN constraint row and a duplicated
  location-interval are refused or reported.
- **Interface version 1**, the first freeze: the data model, price components, parameter tables, the timeline, the
  clearing core and loss factors, the reserve framework, runs and fast-start pricing, the back-cast harness, E0, E1 and
  `chatlmp_markets.infer`, node matching, `chatlmp_markets.data` and the generic `markets.*` ops. Added later without a
  version change: the interconnection cores (`network.assign`, `.east`, `.slices`, `.west`, `nodes.areas.from_decision`),
  network calibration and research records.
