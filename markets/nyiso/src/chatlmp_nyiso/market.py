"""The NYISO market definition: one `chatlmp_markets.Market`, built from the parameter tables.

    from chatlmp_nyiso.market import MARKET          # built from the tables at import
    market, reads = build_with_reads()               # the same, with every parameter key it read

What it holds (each part comes from the rule module named):

| Part | Contents | From |
|---|---|---|
| areas | NYCA (reference bus Marcy, posted as `NYISO_LBMP_REFERENCE`); external PJM, ISONE, IESO, HQ | here; `rules.proxy_external` |
| links | one `proxy` link per proxy generator bus, limits as published series | `rules.proxy_external` |
| locations | 11 internal zones, 4 external zones, 12 proxy buses (a row of kind `internal_bus` is none), the reference row | here; `rules.proxy_external` |
| weight sets | internal zones (load-weighted, weights unpublished); external zones (one proxy bus each) | here; `rules.proxy_external` |
| location sets | EAST ⊃ SENY ⊃ NYC, LI inside NYCA | `rules.reserves_nested` |
| products | 10-minute spinning, 10-minute non-synchronized, 30-minute, regulation (symmetric) | `rules.reserves_nested`, `rules.regulation` |
| requirements | 3 kinds × 5 regions plus regulation, each with its demand-curve reference | `rules.reserves_nested`, `rules.reserve_curves`, `rules.regulation` |
| penalty classes | six-step, Identified Facility and zero-margin, or the legacy curve before 2023-11-14 (dated keys) | `rules.tsc_graduated` |
| runs, DA passes | Passes 1, 2, 4, 5, 6; Pass 5 sets prices | `rules.dam_passes` |
| RT chain | RTC → RTD (process `rt`); RTD-CAM (process `rtd_cam`) | `rules.rtc_rtd` |
| components | energy, loss, congestion per price source, with NYISO's posted signs | `rules.components` |
| ladder | E0 to E3 | `backcast.ladder` |
| clock, time base | each process's interval and deadlines, EPT | `rules.rtc_rtd` |

**Every value comes from the tables.** Structural values are read on one day, `as_of` (default: the latest
`effective_from` in the tables, the day they describe the market most completely). **Markets by day:** `on(day)` is
the market as defined on an operating day (interface v2's `MARKET_ON`): the same structure, with the day's dated regime
(the penalty classes in force, and product response keys where they have a row that day). Dated regimes are read on
their own days. Fields the clearing packages resolve per interval hold a reference (interface v2's `model.refs`), all
checked by the tests through `resolver()`:
- a **parameter key** (`reserves.east.t10.mw`), read on the interval's operating day;
- a **series** (`series:<...>`, listed in `series()`): a published or fitted time series the data layer supplies;
- a **builder** (`builder:nyiso.<...>`, `rules.builders()`): a rule function that combines keys.
"""
from __future__ import annotations

from datetime import date

from chatlmp_markets import Area, Location, Market, Reference, WeightSet
from chatlmp_markets.model.refs import Resolver
from chatlmp_markets.params import ParamTable

from . import tables
from .backcast import ladder
from .rules import components, dam_passes, proxy_external, regulation, reserves_nested, rtc_rtd, tsc_graduated

ID = tables.MARKET_ID
TITLE = "NYISO (New York Independent System Operator)"
AREA = "NYCA"
ZONES = "ABCDEFGHIJK"
TIME_BASE = "EPT"  # timeline base id of `DISPLAY_TZ`
# The clock the posted files' stamps read in: this package's choice, unverified (no document in docs/sources.md states
# it), checked on the user's files by E0's interval coverage (a wrong zone shifts the DST days' hours).
DISPLAY_TZ = "America/New_York"
# No published load-bus weights were found: zone prices are fitted from bus prices and always marked inferred.
ZONE_WEIGHTS_PUBLISHED = False


def series(t: ParamTable | None = None) -> dict[str, str]:
    """Every series the market names (its name under `series:`), with what it is."""
    r = tables.Reads(t or tables.table(), date.max)
    out = {f"zone_load_buses.{z}": f"load buses of zone {z} and their MW weights (P-20 names only; the weights are "
                                   "unpublished and fitted)" for z in ZONES}
    out[regulation.TARGET_SERIES.partition(":")[2]] = "hourly NYCA regulation target MW"
    out.update(proxy_external.series(r))
    return out


def resolver(t: ParamTable | None = None, series_fn=None) -> Resolver:
    """A `model.refs.Resolver` for the market's references: `series_fn(name, day, **kw)` supplies each series (default:
    none known; the data layer gives the real one), the builders are `rules.builders()`."""
    from .rules import builders

    def fn(name):
        return (lambda day, **kw: series_fn(name, day, **kw)) if series_fn else (lambda day, **kw: None)

    return Resolver(t or tables.table(), series={n: fn(n) for n in series(t)},
                    builders={k: b.fn for k, b in builders().items()})


def _zones(r) -> tuple[tuple[Location, ...], tuple[WeightSet, ...]]:
    r.v("aggregates.zone.rule")
    locs, ws = [], []
    for z in ZONES:
        wid = f"zone.{z}"
        # Load-weighted by the same interval's load-bus MW (MST 17.1.5). The weights are not published.
        ws.append(WeightSet(wid, "load_same_interval", f"series:zone_load_buses.{z}"))
        locs.append(Location(r.v(f"aggregates.zone.{z}.name"), "zone", AREA, weights=wid))
    return tuple(locs), tuple(ws)


def build_with_reads(t: ParamTable | None = None, as_of: date | None = None,
                     day: date | None = None) -> tuple[Market, frozenset[str]]:
    """The NYISO `Market` from table `t` (default: the package's tables) read on `as_of`, defined for operating day
    `day` (default `as_of`: `on` sets it), and every key it read."""
    t = t or tables.table()
    as_of = as_of or tables.latest_day(t)
    r = tables.Reads(t, as_of, day or as_of)

    tz = DISPLAY_TZ
    ref = Reference("bus", bus=r.v("losses.reference_bus.posted_name"))
    r.v("losses.reference_bus.name")
    nyca = Area(AREA, "east", ref, ref, "LBMP_ref")
    ext_areas, ext_locs, ext_weights, links = proxy_external.build(r)
    zone_locs, zone_weights = _zones(r)
    reference_row = Location(ref.bus, "node", AREA)

    products = reserves_nested.products(r)
    product_ids = tuple(p.id for p in products)
    da_runs, da_passes = dam_passes.build(r, product_ids)
    rt_runs, rt_passes = rtc_rtd.build(r, product_ids, next(p.id for p in da_passes if p.sets_prices))

    market = Market(
        id=ID, title=TITLE, display_tz=tz,
        areas=(nyca, *ext_areas),
        links=links,
        locations=(reference_row, *zone_locs, *ext_locs),
        weight_sets=(*zone_weights, *ext_weights),
        location_sets=reserves_nested.location_sets(r),
        products=products,
        requirements=reserves_nested.requirements(r),
        penalty_classes=tsc_graduated.penalty_classes(r, r.day),
        runs=(*da_runs, *rt_runs),
        da_passes=da_passes,
        rt_chain=rt_passes,
        components=components.components(r),
        sources=(),  # this package fetches nothing: your saved files are filed by `chatlmp nyiso import`
        ladder=ladder.rungs(r),
        docs=("docs/guide/nyiso.md",),
        clock=rtc_rtd.clock(r),
        time_base=TIME_BASE,
    )
    return market, frozenset(r.keys)


def build(t: ParamTable | None = None, as_of: date | None = None, day: date | None = None) -> Market:
    return build_with_reads(t, as_of, day)[0]


def on(day: date, t: ParamTable | None = None) -> Market:
    """The market as defined on operating day `day` (interface v2's `MARKET_ON`): the tables' structure with the day's
    regime."""
    t = t or tables.table()
    return build(t, tables.latest_day(t), day)


MARKET = build()
