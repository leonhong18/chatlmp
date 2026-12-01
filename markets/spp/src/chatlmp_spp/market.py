"""SPP's `Market` (the chatlmp-markets data model), built from the parameter tables.

    from chatlmp_spp.market import build, MARKET
    m = build(date(2026, 11, 7))       # the market as the tables describe it on an operating day
    MARKET                             # built on today's date (the registry's market)

`build(day)` reads every value it needs from `params/*.csv` through `tables.Reader`, bound to `day`, and gives the
market's **structure on that day** (SWPW and the product set change by date): penalty bands and product response
times are parameter keys, so `on(day)` fills the numbers (`chatlmp_markets.resolve`) and a replay needs no rebuild. A key with no
row on that day raises `MissingParam`: many rules are dated at the document that was read (`open: onset`), so the
earliest day that builds is set by the tables, never backdated (AGENTS.md, "Parameter conventions").

What the definition holds:
- **Areas** (`rules.areas`): `area.ids` with `area.interconnections`, each priced at its own MEC against a
  Distributed Load Bus reference (a load-weighted `WeightSet` per area and process, weights not public).
- **Links**: one `dc` link per in-market West DC Tie (`dc_tie.in_market`), East to West, limited by its posted limit
  or nominal rating; no loss curve or ramp (not public).
- **Locations**: none. The hubs, nodes, load APNodes and interfaces are SPP's own identifiers, so they come from your
  registry files (`Hub_Definitions.csv` and the settlement-location registry), never from the tables: the back-cast
  takes the hubs and their weights from your file (`backcast.data.SppData.aggregates`).
- **Products, requirements** (`rules.products`): `reserve.products`, the seven nested families per balancing area
  (curves add). Reserve Zones are SPP's own identifiers too, so the definition names none (`location_sets` is empty).
- **Penalty classes** (`rules.vrl`): the operating-constraint VRL bands, M2M at MISO's shadow price, power balance,
  resource capacity and ramp, Reg-Up + Spin.
- **Runs and passes**: below. SPP has no adder run. Their transforms, penalty table and mitigation hook are wired onto
  the clearing core by `chatlmp_spp.clearing`.
- **Clock** (`clock`): each process's interval and daily deadlines as parameter keys (`Market.clock`), in `UTC`
  interval ends (`Market.time_base`; the tables' `*_cpt` deadlines are Central Prevailing Time).
- **Components**: MEC, MLC and MCC, all added, from `loss.lmp_formula`, under the column names of the four price
  files (the published format, `files.PRICE_COLUMNS`).
- **Ladder** (`backcast.ladder`): E0 to E3.
"""
from __future__ import annotations

import re
from datetime import date, time

from chatlmp_markets import Component, Market, Pass, ProcessClock, Run, resolve

from .backcast.ladder import ladder
from .rules import areas as _areas
from .rules import fast_start as _fast_start
from .rules import ilc as _ilc
from .rules import mitigation as _mitigation
from .rules import products as _products
from .rules import vrl as _vrl
from .files import FAMILIES, PRICE_COLUMNS
from .tables import MARKET_ID, Reader, table

TITLE = "SPP Integrated Marketplace"
DISPLAY_TZ = "America/Chicago"  # the CPT of the published local columns and of every time in the tables
# Price products whose rows carry the components: the source keys of `Component.source_names` (data/lmp.py maps
# the portal products onto them). Each carries the published `files.PRICE_COLUMNS`.
PRICE_SOURCES = ("da_lmp_by_location", "da_lmp_by_bus", "rtbm_lmp_by_location", "rtbm_lmp_by_bus")
# The portal folders the market's files come from (`files.py`: one per folder), as the `Market`'s source keys. No
# downloader stands behind them: you supply the files.
PORTAL_SOURCES = tuple(dict.fromkeys(f"spp-portal.{f.fs}" for f in FAMILIES))
DOCS = ("params/KEYS.md", "docs/guide/spp.md")
# The earliest operating day `build` succeeds on: rules read only in the current Protocols revision are dated at it
# (KEYS.md, "Gaps"), so this moves back only as those onsets are backfilled, and a test holds it to the tables.
FIRST_BUILT = date(2026, 11, 3)
# How the tables' aggregate weight rules map onto the shared WeightSet rules.
WEIGHT_RULES = {"fixed_equal": "fixed", "fixed_registry_weights": "fixed", "se_load_pattern": "load_lagged",
                "cleared_or_dispatched_mw": "in_opt"}


# ---- components ----------------------------------------------------------------------------------------------
def _formula(text: str) -> tuple[str, list[tuple[int, str]]]:
    """`LMP=MEC+MLC+MCC` -> ("LMP", [(1, "MEC"), (1, "MLC"), (1, "MCC")])."""
    lhs, _, rhs = text.replace(" ", "").partition("=")
    terms = re.findall(r"([+-]?)([A-Za-z_][A-Za-z0-9_]*)", rhs)
    if not lhs or not terms or "".join(s + n for s, n in terms).lstrip("+") != rhs.lstrip("+"):
        raise ValueError(f"cannot read the formula {text!r}")
    return lhs, [(-1 if s == "-" else 1, n) for s, n in terms]


def components(r: Reader) -> tuple[Component, ...]:
    """energy, loss and congestion with the sign `loss.lmp_formula` gives each, in every price source."""
    total, terms = _formula(r.text("loss.lmp_formula"))
    names = [n for _, n in terms]
    energy = r.text("area.energy_name")
    loss = r.text("loss.mlc_formula").partition("=")[0].strip()  # MLC=-MLSF*MEC names the loss column
    rest = [n for n in names if n not in (energy, loss)]
    if energy not in names or loss not in names or len(rest) != 1:
        raise ValueError(f"spp tables on {r.day}: loss.lmp_formula {names} must hold the energy component "
                         f"({energy}), the loss component ({loss}) and one congestion component")
    role = {energy: "energy", loss: "loss", rest[0]: "congestion"}
    sign = {n: s for s, n in terms}
    cols = PRICE_COLUMNS  # the published file format, the same in every price source
    if cols[0] != total or sorted(cols[1:]) != sorted(names):
        raise ValueError(f"spp tables on {r.day}: the price files' columns {cols} do not match the formula "
                         f"{r.text('loss.lmp_formula')}")
    return tuple(Component(role[n], {s: n for s in PRICE_SOURCES}, {s: sign[n] for s in PRICE_SOURCES})
                 for n in names)


# ---- runs and passes -----------------------------------------------------------------------------------------
def runs(r: Reader, products: tuple[str, ...], comps: tuple[Component, ...]) -> tuple[Run, ...]:
    """SPP's runs (IMP §3.1.1, §4.3, §4.4; AE §3.3.1). DA: a SCUC that commits, a SCED on that commitment (the
    dispatch solution: MW and the DLMP, which settles nothing), and the pricing solution (every settled price).
    RUC (MDRA, DA RUC, ID-RUC) is a SCUC on the load forecast that minimizes commitment cost only. RT: the RTBM SCED
    and its pricing solution, with an advisory look-ahead SCED before each run. A chain is one pass, so a real-time SCED
    takes its commitment through the pass's carry-over from the Intra-Day RUC (`Pass.carry_from`), not `from_run`."""
    kinds = r.items("clearing.runs")
    if tuple(kinds) != ("dispatch", "pricing"):
        raise ValueError(f"spp tables on {r.day}: clearing.runs is {kinds}; expected a dispatch and a pricing solution")
    vrl_runs = set(_vrl.runs_using_vrls(r))
    if vrl_runs != {"dispatch", "pricing"}:
        raise ValueError(f"spp tables on {r.day}: VRLs apply in {sorted(vrl_runs)}; give each run its own table")
    r.text("clearing.da.structure")
    r.text("clearing.rt.structure")
    pen = _vrl.PENALTY_TABLE
    settled = frozenset({c.id for c in comps} | set(products))
    da_pricing = (*_fast_start.pricing_transforms(r, "da"), _vrl.RAISE_TO_FLOW)
    rt_pricing = (*_fast_start.pricing_transforms(r, "rt"), _vrl.RAISE_TO_FLOW)
    return (
        Run("da_scuc", "dispatch", (), pen, "free", None, frozenset()),
        Run("da_sced", "dispatch", (), pen, "fixed", "da_scuc", frozenset()),
        Run("da_pricing", "pricing", da_pricing, pen, "fixed", "da_sced", settled),
        Run("ruc_scuc", "dispatch", ("spp.ruc.commitment_cost_objective",), pen, "free", None, frozenset()),
        Run("rt_lookahead", "dispatch", ("spp.rt.advisory_lookahead",), pen, "fixed", None, frozenset()),
        Run("rt_sced", "dispatch", (), pen, "fixed", None, frozenset()),
        Run("rt_pricing", "pricing", rt_pricing, pen, "fixed", "rt_sced", settled),
    )


def passes(r: Reader) -> tuple[tuple[Pass, ...], tuple[Pass, ...]]:
    """(DA passes, RT chain). DA: the Multi-Day Reliability Assessment, the DA Market (bid-in demand; sets prices),
    then DA RUC on the Mid-Term Load Forecast carrying the DA commitment. RT: Intra-Day RUC, the 15-minute short-term
    ID-RUC, the advisory look-ahead, and the RTBM on the Short-Term Load Forecast (sets prices)."""
    step = _mitigation.STEP if _mitigation.applies_in(r) == "pricing_solution" else None
    if step is None:
        raise ValueError(f"spp tables on {r.day}: mitigation.applied_in is {r.value('mitigation.applied_in')!r}")
    da = (
        Pass("mdra", "forecast_avg", "free", None, ("ruc_scuc",), None, False),
        Pass("da_market", "bids", "free", None, ("da_scuc", "da_sced", "da_pricing"), step, True),
        Pass("da_ruc", "forecast_avg", "carry", "da_market", ("ruc_scuc",), None, False),
    )
    rt = (
        Pass("id_ruc", "forecast_avg", "free", None, ("ruc_scuc",), None, False, carry_da=("da_market", "da_ruc")),
        Pass("st_ruc", "forecast_avg", "carry", "id_ruc", ("ruc_scuc",), None, False),
        Pass("lookahead", "forecast_avg", "carry", "st_ruc", ("rt_lookahead",), None, False),
        Pass("rtbm", "forecast_avg", "carry", "st_ruc", ("rt_sced", "rt_pricing"), step, True),
    )
    return da, rt


def clock(r: Reader) -> tuple[ProcessClock, ...]:
    """The market's daily timeline (IMP §4.1.3(4), §4.3.1, §4.3.2, §4.4.1; AE §9) as parameter keys. The tables' times are
    CPT; intervals are joined on the files' GMT interval-end columns (`files.TIME_COLUMN`)."""
    for key in ("reserve.requirement.post_deadline_cpt", "timeline.da.offer_close_cpt", "timeline.da.dispatch_results_cpt",
                "clearing.ruc.da_start_cpt", "clearing.ruc.intraday_cadence_hours", "settlement.da_interval_min",
                "settlement.rt_interval_min", "data.offer_disclosure_lag_days"):
        r.value(key)
    return (
        ProcessClock("da", "settlement.da_interval_min", deadlines={
            "reserve_requirements_by": "reserve.requirement.post_deadline_cpt",
            "offer_close": "timeline.da.offer_close_cpt",
            "dispatch_results_by": "timeline.da.dispatch_results_cpt",
            "da_ruc_start": "clearing.ruc.da_start_cpt"}),
        ProcessClock("rt", "settlement.rt_interval_min", deadlines={
            "id_ruc_every_hours": "clearing.ruc.intraday_cadence_hours"}),
    )


# ---- the market ----------------------------------------------------------------------------------------------
def build_with(r: Reader) -> Market:
    """The market on `r.day`, recording in `r.read` every key it read."""
    if not r.flag("timeline.integrated_marketplace_live"):
        raise ValueError(f"the SPP Integrated Marketplace is not live on {r.day}")
    comps = components(r)
    prods = _products.products(r)
    da, rt = passes(r)
    return Market(
        id=MARKET_ID, title=TITLE, display_tz=DISPLAY_TZ,
        areas=_areas.areas(r), links=_areas.links(r), locations=(),
        weight_sets=_areas.reference_weight_sets(r),
        products=prods, requirements=_products.requirements(r), location_sets=_products.location_sets(r),
        penalty_classes=_vrl.penalty_classes(r), runs=runs(r, tuple(p.id for p in prods), comps),
        da_passes=da, rt_chain=rt, components=comps, sources=PORTAL_SOURCES,
        ladder=ladder(r, comps, ()), docs=DOCS,
        clock=clock(r), time_base="UTC", injection_rows=_ilc.ilc_rows(r),
    )


def build(day: date) -> Market:
    """SPP's market structure as the tables describe it on operating day `day` (the registry's `MARKET_ON`)."""
    return build_with(Reader(day))


def on(day: date, *, built: date | None = None) -> Market:
    """The market in force on `day`: `build(built or day)` with the dated penalty and product numbers of `day` filled.
    `built` is the day whose structure to use, for a replay on a day the tables cannot build whole (`build` refuses days
    before 2026-11-07 for now: KEYS.md, "Gaps")."""
    return resolve(build(built or day), table(), day)


def current() -> Market:
    """The market on today's date (local clock; the tables' days are SPP operating days)."""
    return build(date.today())


def __getattr__(name: str):
    if name == "MARKET":  # built on first use, so importing this module reads no table
        global MARKET
        MARKET = current()
        return MARKET
    raise AttributeError(name)


__all__ = ["DISPLAY_TZ", "PORTAL_SOURCES", "PRICE_SOURCES", "TITLE", "build", "build_with", "clock", "components",
           "current", "hubs", "on", "passes", "runs"]
