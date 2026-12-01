"""PJM on the shared data model: the `Market` the `markets` registry serves as `pjm` (chatlmp_markets, interface
version 2).

    from chatlmp_pjm.market import MARKET, build
    MARKET.price_setter("da").runs        # ('da_rsc', 'da_spd', 'da_pricing')
    build(as_of=date(2026, 7, 14))        # the definition on another day (`MARKET_ON` in the plug-in)

**Every number comes from the parameter tables** (`params/*.csv`, `params/KEYS.md`), read by key: the code holds only
structure (which runs exist, what feeds what) and the file facts of PJM's published price files. Penalty bands and
product response times are dated keys (`band_keys`, `response_key`) that `chatlmp_markets.model.dated.resolve` fills
on a day; a day with no row is refused there, not guessed. What the definition needed and the tables lack is listed
under "Gaps" in `params/KEYS.md`.

**One definition per day.** `build(as_of=day)` is the plug-in's `MARKET_ON`. Before a day the tables have no row for
a structural key (many rows are dated by the document read), it takes that key's first row (`Reads.structure`, listed
by `structure_backfill`); before the dispatch and pricing split (2021-09-01) it refuses.

What is in it, and where each piece comes from:
- **One area, `PJM`** (one area with a load-weighted reference): a distributed load-weighted
  reference (`loss.reference_kind`), weighted by state-estimated load in real time and day-ahead firm load in the
  day-ahead market (`loss.reference_weights_rt`, `loss.reference_weights_da`; rule `load_same_interval`). No links:
  externals are modelled inside PJM's EMS and priced at interface points (`interchange.external_model`); CTS and M2M
  coordination with the neighbouring markets is not modelled here.
- **Locations:** none named here. PJM's hubs, zones and interface points, their ids, members and factors are read
  from the files a person saved (`locations.py`, `PjmData.aggregates`); the tables hold only the rules (hubs at fixed
  factors, interface points weighted by flow-impact sensitivity). Pnodes come from the node registry, never from here.
- **Reserves:** synchronized, non-synchronized and secondary reserve; requirement rows built from the cascade keys
  (`reserve.cascade_*_counts_toward`) over the RTO and the active sub-zone (`reserve.active_subzones_max`), the
  sub-zone's 30-minute row only when modelled (`reserve.subzone_30min_default`). Quantities and curves are
  `builder:pjm.reserves.<name>` references, resolved by `rules/reserves.py`; a sub-zone row names `<family>_subzone`,
  which has no reliability multiplier.
- **Penalties and runs:** DA dispatch $30,000 vs DA pricing $2,000 (`tcpf.*`, as `band_keys`); the DA chain RSC -> SPD
  -> pricing run (OA Sch.1 §2.6(a)); RAC and the intraday commitment runs; the RT chain ASO -> IT SCED -> RT SCED ->
  LPC (M11 §2.5, §2.7), with IT SCED honouring the day-ahead commitments (`Pass.carry_da`). Prices come from the
  pricing runs (`settlement.price_run_for_da`, `settlement.price_run_for_rt`). PJM has no adder run. `backcast/runs.py`
  puts these runs and passes on the clearing core.
- **Components:** system energy price + congestion price + loss price, all with sign +1, in the Data Miner feeds
  `da_hrl_lmps`, `rt_fivemin_hrl_lmps` and `rt_hrl_lmps` (column names: PJM Data Miner API Guide, rev 2.10.2026,
  "Search" field lists). `rt_unverified_fivemin_lmps` has no system energy price column, so it is not a source here.
- **Clock:** `Market.clock` with the settlement intervals and daily deadlines; `time_base` EPT.
- **Back-cast ladder** E0-E3: `backcast/ladder.py`.
"""
from __future__ import annotations

from datetime import date

from chatlmp_markets import (Area, Component, Location, LocationSet, Market, ModelError, Pass, PenaltyClass, Product,
                             Reference, Requirement, Run, WeightSet)
from chatlmp_markets.model import Horizon, ProcessClock, resolve as _resolve
from chatlmp_markets.timeline import base

from .tables import MARKET_ID, Reads, as_reads, table, text_list

# The day the shipped definition is read at: the day the tables' documents were read (docs/sources.md).
AS_OF = date(2026, 11, 7)

AREA = "PJM"
TITLE = "PJM Interconnection"

# The published price files (Data Miner 2 feeds) and their columns. These are file facts, not parameters: PJM Data
# Miner API Guide (rev 2.10.2026), §III, the "fields" lists of da_hrl_lmps, rt_fivemin_hrl_lmps and rt_hrl_lmps.
PRICE_FILES: dict[str, dict[str, str]] = {
    "da_hrl_lmps": {"lmp": "total_lmp_da", "energy": "system_energy_price_da", "congestion": "congestion_price_da",
                    "loss": "marginal_loss_price_da"},
    "rt_fivemin_hrl_lmps": {"lmp": "total_lmp_rt", "energy": "system_energy_price_rt",
                            "congestion": "congestion_price_rt", "loss": "marginal_loss_price_rt"},
    "rt_hrl_lmps": {"lmp": "total_lmp_rt", "energy": "system_energy_price_rt", "congestion": "congestion_price_rt",
                    "loss": "marginal_loss_price_rt"},
}
# The tariff's component names (`loss.component_names`, OA Sch.1 §2.5(c)) and the shared model's ids for them.
COMPONENT_OF = {"system_energy_price": "energy", "congestion_price": "congestion", "loss_price": "loss"}
# LMP = System Energy Price + Congestion Price + Loss Price (OA Sch.1 §2.5(c)): every sign is +1. E0 confirms it on
# the first recorded file (open item in `loss.component_names`).
SIGN = 1

# Reserve products: id -> (response-time key, online, offline). Synchronized reserve is online by definition,
# non-synchronized (primary) offline; secondary (30-minute) reserve comes from both (M11 §4.4.3: offline units are
# used for primary and 30-minute reserve).
PRODUCTS = {
    "synchronized": ("reserve.sync_response_time", True, False),
    "nonsynchronized": ("reserve.sync_response_time", False, True),
    "secondary": ("reserve.secondary_response_time", True, True),
}
# Requirement families, in cascade order, as the cascade keys name them; each family's own product.
FAMILIES = {"synchronized": "synchronized", "primary": "nonsynchronized", "30min": "secondary"}
RESERVE_CURVE = "builder:pjm.reserves.two_step"  # rules/reserves.py

# The back-cast switch dates (milestone keys) a replay across them must honour.
SWITCH_KEYS = ("milestone.marginal_losses_live", "milestone.five_minute_settlement_live",
               "milestone.offer_verification_order_831", "milestone.tcpf_defaults_effective",
               "milestone.fast_start_pricing_live", "milestone.reserve_price_formation_live",
               "milestone.tcpf_modification_authority", "milestone.sync_reserve_adder_130",
               "milestone.sync_reserve_adder_120", "milestone.ngem_da_live", "milestone.regulation_phase1_live")


def _expect(r: Reads, key: str, day: date, want, why: str):
    got = r.structure(key, day)
    if got != want:
        raise ModelError(f"market {MARKET_ID!r}: {key} = {got!r} on {day}, but the definition is written for "
                         f"{want!r} ({why}); update chatlmp_pjm/market.py with the rule change")
    return got


# ---- areas and locations ---------------------------------------------------------------------------------------
def _area(r: Reads, day: date) -> tuple[Area, list[WeightSet], str]:
    _expect(r, "loss.reference_kind", day, "distributed_load_weighted", "a load-weighted reference, not a bus")
    names = text_list(r.structure("loss.component_names", day))
    if set(names) != set(COMPONENT_OF):
        raise ModelError(f"market {MARKET_ID!r}: loss.component_names = {names!r}; the definition maps "
                         f"{sorted(COMPONENT_OF)}")
    energy_name = names[0].replace("_", " ").title()  # "System Energy Price"
    weights = [WeightSet("reference.da", "load_same_interval", r.ref("loss.reference_weights_da")),
               WeightSet("reference.rt", "load_same_interval", r.ref("loss.reference_weights_rt"))]
    area = Area(AREA, "east", Reference("weights", weights="reference.da"), Reference("weights", weights="reference.rt"),
                energy_name)
    return area, weights, energy_name


def _locations(r: Reads, day: date) -> tuple[list[Location], list[WeightSet]]:
    """No named location: the definition lists no hub, zone or interface point. They are PJM's own, read from the files a
    person saved (the definitions files and the price rows, `locations.location_of`), and `PjmData.aggregates` gives
    their members and factors for a day. What the tables do state is the rule: hubs at fixed factors, interface points
    weighted by flow-impact sensitivity (OA Sch.1 2.6A)."""
    _expect(r, "interface.weight_basis", day, "flow_impact_sensitivity", "interface points weighted by sensitivity")
    for key in ("model_file.hub_definitions", "model_file.aggregate_definitions", "model_file.interface_definitions"):
        r.ref(key)
    return [], []


# ---- reserves --------------------------------------------------------------------------------------------------
def _product(r: Reads, pid: str, key: str, online: bool, offline: bool, day: date) -> Product:
    """A product with its response time as a dated key. Before the key's first row (dated by the document read, so
    nothing was checked for earlier days) `resolve` would refuse the day; the response time prices nothing in the
    ladder, so that day keeps the first row's number, listed by `structure_backfill`."""
    if r.covers(key, day):
        r.ref(key)
        return Product(pid, "up", None, online, offline, response_key=key)
    return Product(pid, "up", float(r.structure(key, day)), online, offline)


def _reserves(r: Reads, day: date) -> tuple[list[Product], list[LocationSet], list[Requirement]]:
    products = [_product(r, p, key, online, offline, day) for p, (key, online, offline) in PRODUCTS.items()]
    counts = {p: set(text_list(r.structure(f"reserve.cascade_{p}_counts_toward", day))) for p in PRODUCTS}
    members = {fam: frozenset({own} | {p for p, to in counts.items() if fam in to}) for fam, own in FAMILIES.items()}

    if r.structure("reserve.rto_zone_count", day) != 1:
        raise ModelError(f"market {MARKET_ID!r}: reserve.rto_zone_count is not 1; the RTO reserve zone is the area")
    n_sub = r.structure("reserve.active_subzones_max", day)
    sub_ids = ["subzone"] if n_sub == 1 else [f"subzone{i + 1}" for i in range(n_sub)]
    r.ref("model_file.reserve_subzone_buses")
    r.ref("reserve.subzone_list_update")
    sub_members = "registry:reserve.subzone"  # rules/subzones.py
    sets = [LocationSet(s, within=(AREA,), relation="nest", members=sub_members,
                        title="active reserve sub-zone (its MW count toward the RTO)") for s in sub_ids]
    sub_30 = r.structure("reserve.subzone_30min_default", day) != "not_modelled"

    reqs: list[Requirement] = []
    for fam, prods in members.items():
        where = [("rto", AREA)] + [(s, s) for s in sub_ids if fam != "30min" or sub_30]
        for tag, loc in where:
            builder = fam if tag == "rto" else f"{fam}_subzone"  # the sub-zone carries no reliability multiplier
            reqs.append(Requirement(f"{fam}.{tag}", prods, loc, "min", f"builder:pjm.reserves.{builder}", RESERVE_CURVE))
    return products, sets, reqs


# ---- penalties, runs, passes -----------------------------------------------------------------------------------
PENALTY_KEYS = {"da_dispatch": "tcpf.da_dispatch_run", "da_pricing": "tcpf.da_pricing_run",
                "rt_internal": "tcpf.rt_internal", "rt_m2m": "tcpf.rt_m2m_oa_default"}


def _penalties(r: Reads, day: date) -> list[PenaltyClass]:
    # One band from 0 % overload at the penalty factor: PJM's factors are flat (OA Sch.1 §5.6). The number is the key's
    # on the day: `resolve` fills `bands`.
    return [PenaltyClass(cid, (), "pct", band_keys=((0, r.ref(key)),)) for cid, key in PENALTY_KEYS.items()]


def _runs(r: Reads, day: date, products: list[Product]) -> tuple[list[Run], tuple[Pass, ...], tuple[Pass, ...]]:
    split = date.fromisoformat(str(r.structure("milestone.fast_start_pricing_live", day)))
    if day < split:
        raise ModelError(f"market {MARKET_ID!r}: before {split} PJM had no dispatch/pricing split; that structure "
                         "is not defined yet")
    _expect(r, "fast_start.integer_relaxation", day, "pricing_run_only", "fast-start relaxation in the pricing run")
    _expect(r, "settlement.price_run_for_da", day, "pricing_run", "DA prices from the pricing run")
    _expect(r, "settlement.price_run_for_rt", day, "lpc_pricing_run", "RT prices from LPC")
    r.ref("clock.da_stages")
    prices = {"energy", "congestion", "loss", "lmp"}
    reserve_prices = {p.id for p in products}
    da_prices = prices | (reserve_prices if r.structure("reserve.da_clearing_prices_from", day) == "pricing_run" else set())
    relax = ("fast_start_integer_relaxation",)
    runs = [
        # Day-ahead (OA Sch.1 §2.6(a); M11 §5.2.6-5.2.7): RSC commits, SPD dispatches the commitment with the AC SFT
        # contingency loop, and the pricing run re-solves SPD with fast-start integer relaxation.
        Run("da_rsc", "dispatch", ("security_constrained_commitment",), "da_dispatch", "free", None, frozenset()),
        Run("da_spd", "dispatch", ("ac_sft_contingency_loop",), "da_dispatch", "fixed", "da_rsc", frozenset()),
        Run("da_pricing", "pricing", relax, "da_pricing", "relaxed", "da_spd", frozenset(da_prices)),
        # RAC and the intraday runs: RSC on PJM's load forecast, minimizing additional start-up and no-load cost.
        Run("rac", "dispatch", ("forecast_demand", "min_additional_startup_noload"), "rac", "free", None,
            frozenset()),
        # Real time (M11 §2.5, §2.7): ASO commits regulation and inflexible reserves; IT SCED looks ahead and commits;
        # RT SCED dispatches 8-10 minutes ahead; LPC re-solves the approved case with relaxation and sets prices.
        Run("aso", "dispatch", ("regulation_and_inflexible_reserve_commitment",), "rt", "free", None, frozenset()),
        Run("it_sced", "dispatch", ("multi_interval_lookahead",), "rt", "free", None, frozenset(),
            horizon=Horizon(r.ref("clock.it_sced_horizon"), "h")),
        # RT SCED's commitment comes through its pass (carry from IT SCED); a run's `from_run` stays inside its pass.
        Run("rt_sced", "dispatch", ("achievable_target_ramp", "load_bias_cases"), "rt", "fixed", None, frozenset()),
        Run("lpc", "pricing", relax, "rt", "relaxed", "rt_sced", frozenset(prices | reserve_prices)),
    ]
    for k in ("clock.rt_sced_target_ahead_min", "clock.rt_sced_target_ahead_max",
              "clock.rt_sced_ramp_window", "clock.aso_cadence", "clock.lpc_interval", "clock.intraday_commitment_runs",
              "clock.rac_run_start"):
        r.ref(k)

    where = set(text_list(r.structure("mitigation.where_run", day)))

    def tps(stage: str) -> str | None:
        return f"pjm.tps:{stage}" if stage in where else None

    da = (Pass("da_market", "bids", "free", None, ("da_rsc", "da_spd", "da_pricing"), tps("DA_stage2"), True,
               horizon=Horizon(r.ref("clock.da_horizon_rsc"), "h")),
          Pass("rac", "forecast_avg", "carry", "da_market", ("rac",), None, False),
          Pass("intraday_rac", "forecast_avg", "carry", "rac", ("rac",), None, False))
    # IT SCED commits on top of what the day-ahead market and the reliability runs committed (M11 §2.5.2, §2.3.1).
    rt = (Pass("aso", "forecast_avg", "free", None, ("aso",), tps("ASO_regulation"), False),
          Pass("it_sced", "forecast_avg", "carry", "aso", ("it_sced",), tps("IT_SCED"), False,
               carry_da=("da_market", "rac", "intraday_rac")),
          Pass("rt_sced", "forecast_avg", "carry", "it_sced", ("rt_sced", "lpc"), None, True))
    return runs, da, rt


# ---- components and the ladder ---------------------------------------------------------------------------------
def _components() -> list[Component]:
    out = []
    for cid in COMPONENT_OF.values():
        cols = {src: cols[cid] for src, cols in PRICE_FILES.items()}
        out.append(Component(cid, cols, {src: SIGN for src in cols}))
    return out


def _clock(r: Reads) -> tuple[ProcessClock, ...]:
    return (ProcessClock("da", r.ref("settlement.da_interval"), None, {
                "bid_close": r.ref("clock.da_bid_close"), "results_posted_by": r.ref("clock.da_results_posted_by"),
                "rac_start": r.ref("clock.rac_run_start"),
                "intraday_commitment_runs": r.ref("clock.intraday_commitment_runs"),
                "offer_revision_reopens": r.ref("clock.offer_revision_reopens")}),
            ProcessClock("rt", r.ref("settlement.rt_interval"), r.ref("clock.lpc_interval")))


# ---- the market ------------------------------------------------------------------------------------------------
def build(t=None, as_of: date = AS_OF) -> Market:
    """The PJM `Market` with every value read from the tables at `as_of` (a `ParamTable`, a `Reads`, or None for the
    package's tables; pass a `Reads` to see the keys read)."""
    r = as_reads(t)
    from .backcast.ladder import rungs  # the back-cast config; imports nothing from this module

    area, ref_weights, _ = _area(r, as_of)
    locs, loc_weights = _locations(r, as_of)
    products, sets, reqs = _reserves(r, as_of)
    runs, da, rt = _runs(r, as_of, products)
    basis = r.structure("clock.price_basis", as_of)
    tz = base(basis).zone
    return Market(
        id=MARKET_ID, title=TITLE, display_tz=tz,
        areas=(area,), locations=tuple(locs), weight_sets=tuple(ref_weights + loc_weights),
        location_sets=tuple(sets), products=tuple(products), requirements=tuple(reqs),
        penalty_classes=tuple(_penalties(r, as_of)), runs=tuple(runs), da_passes=da, rt_chain=rt,
        components=tuple(_components()), ladder=rungs(r, as_of, tuple(PRICE_FILES), SWITCH_KEYS),
        clock=_clock(r), time_base=basis,
    )


def structure_backfill(t=None, as_of: date = AS_OF) -> frozenset[str]:
    """The structural keys `build(as_of=...)` read from their first row because that day is before it (see
    `Reads.structure`). Empty from the day the document-dated rows start."""
    r = as_reads(t)
    build(r, as_of)
    return frozenset(r.backfilled)


def on_day(day: date, t=None) -> Market:
    """The definition in force on `day` with its dated penalty and product numbers filled (the `resolve` every clearing
    needs). A key with no row that day raises `MissingParam`."""
    return _resolve(build(as_of=day) if t is None else build(t, day), table() if t is None else as_reads(t).base, day)


MARKET = build()

__all__ = ["AREA", "AS_OF", "COMPONENT_OF", "MARKET", "PENALTY_KEYS", "PRICE_FILES", "PRODUCTS", "SWITCH_KEYS",
           "build", "on_day", "structure_backfill"]
