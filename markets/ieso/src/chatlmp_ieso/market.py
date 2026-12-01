"""The IESO `Market` (chatlmp_markets data model), built from the dated parameter tables.

`build(as_of, interties=...)` reads every value it needs from `params/*.csv` by key, as in force on the operating day
`as_of` (default: today), and returns a frozen `chatlmp_markets.Market`; its construction checks the shared invariants
2 to 4 and every cross-reference. Nothing here is a number of IESO's: the numbers are in the tables, the structure (what
is a pass, which run prices) is IESO's rules as cited in each docstring, and `rules/` holds the arithmetic. What IESO
publishes in its reports (the intertie pricing locations, limits, prices) never comes from the tables: the intertie
locations are passed in (`interties`), read from your own files.

What the Market holds (sources: MR Ch.7 App. 7.5, 7.5A, 7.6; MM 4.2, 4.3):

- **Currency.** Canadian dollars (`CURRENCY`), on every price and in every unit of the tables. Nothing is converted.
- **Areas.** Ontario (`ONT`), priced at one reference bus for DA and RT (`losses.reference_bus`, published as the
  row whose label ends in `.REFERENCE:LMP`; `build(reference=...)` takes the label your files use), and one radial
  intertie zone per zone code of the intertie pricing locations given as
  `interties` (`rules.interchange.zones`), each referenced at its own proxy location. Without them the Market has no
  intertie zone.
- **Links and the NISL.** One `radial_intertie` per zone, Ontario to zone, each limit a `builder:` reference resolved by
  `rules.interchange` (the hourly published limit from your own file, or one a what-if states). The net interchange
  scheduling limit is one `InjectionRow(kind="nisl", delta=True)` over every link (none without a link).
- **Locations.** The reference location, the Ontario Zonal Price, the nine virtual hubs and every intertie pricing
  location given. Resource nodes come with the node registry (`nodes/`, built on your machine), not from the tables.
- **Weight sets.** The OZP (non-dispatchable loads) and each virtual hub: renormalized load distribution factors,
  hourly and unpublished (`aggregates.zonal_weights.*`), so they are rule `input` (fitted weights given to the pricing
  step); E0 cannot recompute these aggregates without them.
- **Products and requirements.** 10S, 10N, 30R; the cascaded 10S, 10-minute and 30-minute requirements over Ontario
  and the regional minimum/maximum rows over ORREG (`rules.reserves`).
- **Penalty classes.** Scheduling-run (`sched.*`) and pricing-run (`pric.*`) tables (`rules.penalties`), each band a
  dated key; `resolve` fills the numbers on the day.
- **Runs and passes.** Every pass is a scheduling MIP (`dispatch`) and a pricing LP with the binaries fixed
  (`pricing`). DAM Pass 1 adds the reference-level and mitigated runs; Pass 3 sets the settled DA prices. The real-time
  chain is pre-dispatch (hourly, commits and schedules interties, honours Pass 3's commitments) and the 5-minute RT
  dispatch, which sets the RT prices. Look-ahead is a `Horizon` on the run. IESO has no adder run and no fast-start
  transform. `rules.passes` runs them on the shared `PassGraph`.
- **Components.** energy (PRef), loss and congestion in the DA and RT energy LMP files; the intertie file adds the
  external congestion and NISL components. Every sign is +1 (`rules.components`). PRef in the energy files is derived
  from the reference row (`Component.derived`); the intertie file has no such row, so its adapter joins PRef from the
  day's energy file (residual gap R1 of chatlmp-markets).
- **Ladder.** `backcast.ladder`: E0 exact decomposition, E1 network at the point, E2 the fundamental reference-price model
  (never a re-clear: offers are never public).

Reference forms (`chatlmp_markets.model.refs`): `series:<name>` is a published series (requirement MW, operating-reserve
regions), `registry:<name>` a node-registry table, `builder:<name>` a rule of this package.

**One Market per day.** `build(as_of)` is the plug-in's `MARKET_ON` (`data.market_data.market_on` passes the intertie
locations of your own files). The report format it names (the reference row's label, the Ontario Zonal Price row,
the column and component names) is not a parameter: it is the published format, held as constants in `data.prices`
and checked by the adapters on every file they read.
"""
from __future__ import annotations

from collections.abc import Iterable
from datetime import date

from chatlmp_markets import (Area, Component, Horizon, InjectionRow, Link, Location, LocationSet, Market, Pass,
                             ProcessClock, Product, Reference, Requirement, Run, WeightSet, dated_keys,
                             references, resolve)
from chatlmp_markets.params import ParamTable, load
from chatlmp_markets.registry import NotDefinedOn
from chatlmp_markets.timeline import BASES

from . import CURRENCY, MARKET_ID, PARAMS
from .backcast import ladder
from .data import prices as FORMAT  # the published report format: row labels, column and component names
from .rules import components as comp_rules
from .rules import interchange, penalties, reserves

ONT = "ONT"
SOURCES = ("ieso-reports-public",)  # IESO's public reports, https://reports-public.ieso.ca/public/ (`reports.SOURCE_KEY`)
REFERENCE_COLUMN = "Reference Price"  # the adapters' derived column: the reference location's LMP in the same hour
ORREG = "ORREG"
SERIES = "series:"
REGISTRY = "registry:"
NISL_KEY = "interchange.nisl_limit"
# Rows dated by an observation rather than by a rule: before their first day the first row is used. None remain: the
# report format the Market names (row labels, column and component names) is in `data.prices` as constants.
OBSERVED: frozenset[str] = frozenset()
# Run transforms that change a run's inputs (the offers it clears on, the intertie flows it must hold). A pricing run
# carries every one its scheduling run has (`_runs_and_passes`); the rest are a run's own pricing rules or notes.
INPUT_TRANSFORMS = frozenset({"reference_levels", "mitigated_offers", "fixed_intertie_schedules"})


def table() -> ParamTable:
    """The package's parameter tables (raises `ParamError` listing every error)."""
    return load(PARAMS, market=MARKET_ID)


class Reads:
    """A `ParamTable` view that records every key read, so tests can prove each one exists."""

    def __init__(self, t: ParamTable, day: date):
        self.t, self.day, self.keys = t, day, set()

    def __call__(self, key: str):
        return self.value(key, self.day)

    def has(self, key: str) -> None:
        """Record a key the Market names without reading it on the day (a dated event, an observed sample)."""
        self.keys.add(key)
        self.t.history(key)  # raises MissingParam for an unknown key

    def list(self, key: str) -> tuple[str, ...]:
        return tuple(x.strip() for x in str(self(key)).split("|"))

    # the subset of ParamTable that rules/ modules use, recorded
    def value(self, key: str, day: date):
        self.keys.add(key)
        if key in OBSERVED:
            day = max(day, self.t.history(key)[0].effective_from)
        return self.t.value(key, day)

    def rows(self, key: str):
        """Every dated row of `key` (a window's dates live in the row's effective range)."""
        self.keys.add(key)
        return self.t.history(key)

    def __contains__(self, key: str) -> bool:
        return key in self.t


def _time_base(value: str):
    head = str(value).split("_", 1)[0]
    if head not in BASES:
        raise ValueError(f"timeline.time_base {value!r}: no timeline base {head!r}")
    return BASES[head]


def _areas_links_locations(r: Reads, interties: Iterable[str] | None, reference: str):
    bus = r("losses.reference_bus")
    ref = Reference("bus", bus=bus)
    areas = [Area(ONT, "east", ref, ref, "SPL")]
    locations = [Location(reference, "node", ONT)]
    links = []
    r(NISL_KEY)
    if r("interchange.model") != "radial_intertie_zones":
        raise ValueError("interchange.model changed; the radial intertie zones of market.py no longer apply")
    for z in interchange.zones(interties or ()):
        zref = Reference("bus", bus=z.reference)
        areas.append(Area(z.id, z.interconnection, zref, zref, "Intertie LMP"))
        exp, imp = interchange.link_limit_refs(z)
        links.append(Link(f"{ONT}-{z.id}", "radial_intertie", ONT, z.id, limit_ab=exp, limit_ba=imp))
        locations += [Location(loc, "proxy", z.id) for loc in z.locations]
    # One system row over every intertie (never `Link.nisl` as well: links_from_market would add a second row); none
    # without an intertie.
    rows = (InjectionRow("nisl", "nisl", limit=NISL_KEY, reverse_limit=NISL_KEY, links={x.id: 1.0 for x in links},
                         delta=True, component="nisl", title="hour-to-hour change of Ontario's net interchange"),
            ) if links else ()
    return areas, links, locations, rows


def _aggregates(r: Reads):
    rule = r("aggregates.zonal_weights.rule")
    if rule != "renormalized_load_distribution_factors":
        raise ValueError(f"aggregates.zonal_weights.rule is {rule!r}; market.py builds LDF weight sets")
    r("aggregates.zonal_weights.published")
    weights = [WeightSet("ozp", "input", f"{REGISTRY}ozp.ndl")]
    locations = [Location(FORMAT.OZP_LOCATION, "zone", ONT, weights="ozp")]
    fmt = r("aggregates.virtual_hub_location_format")
    hubs = r.list("aggregates.virtual_hubs")
    if len(hubs) != int(r("aggregates.virtual_hub_count")):
        raise ValueError("aggregates.virtual_hubs and aggregates.virtual_hub_count disagree")
    for h in hubs:
        wid = f"hub.{h.lower()}"
        weights.append(WeightSet(wid, "input", f"{REGISTRY}{wid}"))
        locations.append(Location(fmt.replace("<ZONE>", h), "virtual_hub", ONT, weights=wid))
    return weights, locations


def _reserves(r: Reads):
    specs = reserves.product_specs(r, r.day)
    products = tuple(Product(s.id, "up", s.response_min, s.online, s.offline) for s in specs)
    ids = [p.id for p in products]
    if len(ids) != 3:
        raise ValueError(f"reserves.classes {ids}: market.py builds the three-class cascade 10S, 10N, 30R")
    sync, nonsync, thirty = ids
    r("reserves.flexibility_30r")  # flexibility 30R prices on the 30-minute curve: folded into that requirement
    for k in ("reserves.price.l10s", "reserves.price.l10n", "reserves.price.l30r", "demand_curves.or.scaling"):
        r(k)
    for c in reserves.CURVES:
        reserves.laminations(c, r, r.day)
    requirements = [
        Requirement("tot10s", {sync}, ONT, "min", reserves.QUANTITY_KEYS["or_10s"], "or_10s"),
        Requirement("tot10r", {sync, nonsync}, ONT, "min", reserves.QUANTITY_KEYS["or_10t"], "or_10t"),
        Requirement("tot30r", {sync, nonsync, thirty}, ONT, "min", reserves.QUANTITY_KEYS["or_30t"], "or_30t"),
    ]
    for k in reserves.QUANTITY_KEYS.values():
        r(k)
    ten, thirty_set = {sync, nonsync}, {sync, nonsync, thirty}
    for row in r.list("reserves.regional_rows"):  # REGMin10R, REGMin30R, REGMax10R, REGMax30R
        sense = "min" if row.startswith("REGMin") else "max" if row.startswith("REGMax") else None
        if sense is None or row[-3:] not in ("10R", "30R"):
            raise ValueError(f"reserves.regional_rows: cannot read the row {row!r}")
        prods = ten if row.endswith("10R") else thirty_set
        requirements.append(Requirement(row.lower(), prods, ORREG, sense, f"{SERIES}{ORREG}.{row}",
                                        f"area_or_{sense}", kind="zonal"))
    sets = (LocationSet(ORREG, within=(ONT,), relation="nest", members=f"{SERIES}{ORREG}", family=True,
                        title="each operating-reserve region of ORREG (named in the area reserve constraint reports)"),)
    return products, tuple(requirements), sets


def _runs_and_passes(r: Reads, products: tuple[str, ...]):
    prices = frozenset({"energy", "loss", "congestion", "ext_congestion", "nisl", *products})
    # The pricing rules that are not transforms of the problem: the fixed commitment is the run's integer policy, the
    # fixed loss factors are the problem's own, and the clip runs after the solve (rules.passes). Each run prices
    # energy and reserve shortfalls on its own table (`energy_penalties`, `reserve_curves`).
    run_tf = ("energy_penalties", "reserve_curves")

    def pair(pid: str, sched_tf: tuple[str, ...], integers: str, publishes=prices, horizon: Horizon | None = None):
        # The pricing run solves the scheduling run's problem with its commitments fixed (App. 7.5 s.9.3.1, s.21.1.1),
        # so it takes the same inputs: the offers the scheduling run cleared on and its fixed intertie schedules.
        inputs = tuple(t for t in sched_tf if t in INPUT_TRANSFORMS)
        return [Run(f"{pid}.sched", "dispatch", (*run_tf, *sched_tf), "sched", integers, None, frozenset(),
                    horizon=horizon),
                Run(f"{pid}.pric", "pricing", (*run_tf, *inputs, "lamination_eligibility"), "pric", "fixed",
                    f"{pid}.sched", publishes, horizon=horizon)]

    demands = []
    n = int(r("timeline.dam.passes"))
    for i in range(1, n + 1):
        demands.append(r(f"timeline.dam.pass{i}.demand"))
    setter = int(r("timeline.dam.price_setting_pass"))
    if n != 3 or not 1 <= setter <= n:
        raise ValueError(f"timeline.dam.passes = {n}, price_setting_pass = {setter}: market.py builds IESO's three "
                         "passes (App. 7.5 s.2.1)")
    runs: list[Run] = []
    # Pass 1: as offered, then reference levels, then mitigated (App. 7.5 s.10-16). The mitigated pricing run is the one
    # that publishes (a pass has one publisher); its prices do not settle.
    none: frozenset[str] = frozenset()
    runs += pair("dam.p1", (), "free", none)
    runs += pair("dam.p1.ref", ("reference_levels",), "free", none)
    runs += pair("dam.p1.mit", ("mitigated_offers",), "free")
    # Pass 2: reliability scheduling on the peak forecast, at least Pass 1's commitments (s.18).
    runs += pair("dam.p2", ("reliability_commitment",), "free")
    # Pass 3: commitments fixed from Pass 2, mitigated offers where Pass 1 failed (s.20-21).
    runs += pair("dam.p3", ("mitigated_offers",), "fixed")
    da = (
        Pass("p1", demands[0], "free", None, tuple(f"dam.p1{s}.{k}" for s in ("", ".ref", ".mit")
                                                   for k in ("sched", "pric")),
             "ieso.mitigation.dam", setter == 1),
        Pass("p2", demands[1], "carry", "p1", ("dam.p2.sched", "dam.p2.pric"), None, setter == 2),
        Pass("p3", demands[2], "carry", "p2", ("dam.p3.sched", "dam.p3.pric"), None, setter == 3),
    )
    # Pre-dispatch: hourly, one pass with mitigation, commits non-quick-start units and schedules interties, on top of
    # the day-ahead commitments (App. 7.5A). Real time: 5-minute multi-interval dispatch on PD's commitments and intertie
    # schedules (App. 7.6). The PD row's look-ahead depends on the run's hour (`rules.passes.pd_lookahead_hours`).
    for k in ("timeline.pd.cadence", "timeline.pd.lookahead_late_runs", "timeline.rt.interval", "timeline.rt.passes",
              "interchange.schedule_interval", "losses.pricing_run_mlf"):
        r(k)
    pd = Horizon(_read(r, "timeline.pd.lookahead_early_runs"), "h")
    rt_h = Horizon(_read(r, "timeline.rt.lookahead_intervals"))
    runs += pair("pd", ("schedule_interties",), "free", horizon=pd)
    runs += pair("rt", ("fixed_intertie_schedules", "pd_icp"), "fixed", horizon=rt_h)
    rt = (Pass("pd", "forecast_avg", "free", None, ("pd.sched", "pd.pric"), "ieso.mitigation.pd", False, carry_da=("p3",)),
          Pass("rt", "forecast_avg", "carry", "pd", ("rt.sched", "rt.pric"), None, True))
    return tuple(runs), da, rt


def _read(r: Reads, key: str) -> str:
    r(key)
    return key


def _clock(r: Reads):
    deadlines = {"adequacy": "timeline.dam.adequacy_report", "window_open": "timeline.dam.window_open",
                 "limits": "timeline.dam.limits_publication", "window_close": "timeline.dam.window_close",
                 "results_typical": "timeline.dam.results_typical", "results_deadline": "timeline.dam.results_deadline"}
    for k in (*deadlines.values(), "settlement.da_interval", "timeline.rt.interval"):
        r(k)
    return (ProcessClock("da", "settlement.da_interval", deadlines=deadlines), ProcessClock("rt", "timeline.rt.interval"))


def _components(r: Reads, reference: str = FORMAT.REFERENCE_PLACEHOLDER):
    nodal = comp_rules.lmp_signs(r("losses.lmp_formula"))
    inter = comp_rules.intertie_signs(r("losses.lmp_formula"), r("interchange.icp_formula"))
    files = {}
    for src in ("da_lmp", "rt_lmp"):
        total, loss, cong = FORMAT.ENERGY_COLUMNS  # the published report format (`data.prices`)
        files[src] = (total, {"energy": REFERENCE_COLUMN, "loss": loss, "congestion": cong}, nodal)
    total, loss, cong, ext, nisl = FORMAT.INTERTIE_COMPONENTS
    files["da_intertie_lmp"] = (total, {"energy": REFERENCE_COLUMN, "loss": loss, "congestion": cong,
                                        "ext_congestion": ext, "nisl": nisl}, inter)
    ref_row = f"row:{reference}"
    out = []
    for cid in ("energy", "loss", "congestion", "ext_congestion", "nisl"):
        names = {s: cols[cid] for s, (_, cols, _) in files.items() if cid in cols}
        derived = {"da_lmp": ref_row, "rt_lmp": ref_row} if cid == "energy" else {}  # the intertie file joins it (R1)
        out.append(Component(cid, names, {s: files[s][2][cid] for s in names}, derived))
    return tuple(out), {s: f[0] for s, f in files.items()}


def price_columns(t: ParamTable | None = None, as_of: date | None = None) -> dict[str, str]:
    """{source: the column of the published total}, for `chatlmp_markets.model.components.schema`."""
    day = as_of or date.today()
    return _components(Reads(t or table(), day))[1]


RENEWED = "lmp_single_schedule_dam_pd_rt"  # `timeline.market_design` of the renewed market this definition describes


def renewed_start(t: ParamTable | None = None) -> date:
    """The first day of the renewed market: the `timeline.market_design` row that describes it."""
    return next(p.effective_from for p in (t or table()).history("timeline.market_design") if p.value == RENEWED)


def not_defined_on(day: date, t: ParamTable | None = None) -> NotDefinedOn | None:
    """The refusal for a day this definition does not describe (before the renewed market), or None. It is a
    `chatlmp_markets.registry.NotDefinedOn`, so the `markets.*` ops answer `unavailable`, "ask for a day from <start>"."""
    start = renewed_start(t)
    if day >= start:
        return None
    return NotDefinedOn(f"{day} is before the renewed IESO market: the renewed market (LMPs, from {start}) is the only "
                        "one this definition describes", since=start)


def build_with_reads(as_of: date | None = None, t: ParamTable | None = None, *,
                     interties: Iterable[str] | None = None,
                     reference: str | None = None) -> tuple[Market, set[str]]:
    """The Market as of `as_of` and the set of parameter keys read to build it. `interties`: the intertie pricing
    locations, read from your own `DAHourlyIntertieLMP` file (None: no intertie zone). `reference`: the reference
    row's label, read from your own energy file by its published suffix (None: `data.prices.REFERENCE_PLACEHOLDER`, an
    invented label). A day before the renewed market is refused with `NotDefinedOn` before any other table is read."""
    ref_label = reference or FORMAT.REFERENCE_PLACEHOLDER
    if not ref_label.endswith(FORMAT.REFERENCE_MARK):
        raise ValueError(f"reference row {ref_label!r} does not end in {FORMAT.REFERENCE_MARK!r}")
    day = as_of or date.today()
    early = not_defined_on(day, t)
    if early is not None:
        raise early
    r = Reads(t or table(), day)
    design = r("timeline.market_design")
    if design != RENEWED:
        raise ValueError(f"{day} is in the market design {design!r}: the renewed IESO market (LMPs, from "
                         f"{renewed_start(t)}) is the only one this definition describes")
    base = _time_base(r("timeline.time_base"))
    areas, links, locs, inj = _areas_links_locations(r, interties, ref_label)
    weights, agg = _aggregates(r)
    products, requirements, sets = _reserves(r)
    runs, da, rt = _runs_and_passes(r, tuple(p.id for p in products))
    comps, totals = _components(r, ref_label)
    m = Market(
        id=MARKET_ID, title="IESO (Ontario)", display_tz=base.zone, currency=CURRENCY,
        areas=tuple(areas), links=tuple(links), locations=tuple(locs + agg), weight_sets=tuple(weights),
        products=products, requirements=requirements, penalty_classes=penalties.penalty_classes(r, day),
        runs=runs, da_passes=da, rt_chain=rt, components=comps, sources=SOURCES, ladder=ladder.rungs(r, totals),
        location_sets=sets, injection_rows=inj, clock=_clock(r), time_base=base.id,
        docs=("AGENTS.md", "docs/guide/ieso.md"),
    )
    r.keys |= set(dated_keys(m))
    return resolve(m, r.t, day), set(r.keys)


def build(as_of: date | None = None, t: ParamTable | None = None, *,
          interties: Iterable[str] | None = None, reference: str | None = None) -> Market:
    """The IESO Market with the parameters in force on `as_of` (default: today), the intertie zones of the intertie
    pricing locations `interties` and the reference row `reference` (both read from your own files; see
    `build_with_reads`)."""
    return build_with_reads(as_of, t, interties=interties, reference=reference)[0]


def referenced(m: Market) -> dict[str, set[str]]:
    """Every reference the Market holds, by scheme: `keys` (parameter keys), `series`, `registry`, `builder`, plus
    the ladder's keys (under `keys`)."""
    out: dict[str, set[str]] = {"keys": set(), "series": set(), "registry": set(), "builder": set()}
    for use in references(m):
        s = use.ref.scheme
        out["keys" if s == "key" else s].add(use.text)
    for rung in m.ladder:
        out["keys"] |= ladder.keys_named(rung)
    return out
