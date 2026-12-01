"""Rung E2 for NYISO: the copper-plate energy price from the masked bids, on inferred commitments.

NYISO publishes bids masked, four months late, with no unit, zone or schedule and no mitigation flag. Nothing here
infers which unit or location sits behind a masked ID (`masked-offer-identity-policy`, whose default holds): the
masked keys map only to `MaskedOffer`s of the one NYCA plate.

**The plate.** One area, NYCA. Masked supply clears against the day-ahead `bids` demand of the price-setting pass:
bid load plus virtual load minus virtual supply (P-59 zonal bid load), plus net exports held fixed (the external
schedules). Only the price-setting pass is priced (`E2Model`, the shared masked-supply mode), on commitments inferred
from the published aggregates, never from the price.

**Published aggregates** (`aggregates`): `demand` and `net_interchange` per hour, and `reserves:spin10`. NYISO publishes
neither generation nor capacity available nor cleared reserves, so the fit target is demand plus net interchange (the
`generation` column is that identity, named as such; `commitment.infer_commitment` reads `generation` directly) and the
spinning-reserve column is the NYCA requirement MW, which the market commits headroom for except in a shortage (a
requirement, not a published cleared quantity). Without it the MIP commits the least capacity that carries the energy
and the re-clear prices a false reserve shortage.

**Net interchange** is the hourly mean of the scheduled external interfaces' flows (interface name `SCH - ...`,
`interface-flows`), positive = into New York by the file's direction convention (unconfirmed against a real file:
AGENTS.md). It is a real-time proxy for the day-ahead schedule, which is not published. Each interface's mean is
weighted by time: a row's flow holds from its stamp until that interface's next stamp, at most its own five
minutes, so an off-grid RTD-CAM stamp counts for the minutes it covers and a hole is not filled; the hour's value is the
sum over interfaces of those means.

**Reserves.** Spinning reserve only (`spin10@NYCA`, online-only, requirement read from the tables). The 10- and 30-minute
requirements can be met by offline units the masked bids do not locate, so they are left out and not scored. The
masked supply has no placement, so the shared model clears it as one aggregate curve with no reserve offers of its own,
and spinning reserve is held on that curve's free headroom (chatlmp-markets `backcast/e2.py`, "Reserves"): the MW held
are scored (`reserves:spin10:NYCA`, fitted), the re-cleared price is an opportunity cost, not comparable with the
published MCP, so no `mcp:` metric is declared (`MCP_KEYS` is empty) and the published reserve prices are not read.

**Interval labels.** `hours(day)` numbers the day 1..23/24/25 sequentially (the day's `n`-th hour). A
`MaskedDay` needs consecutive labels.

**Missing inputs are never zero** (`E2Hour.missing`; the shared rule in `chatlmp_markets.backcast.e2`). An hour is not
cleared, and its row names what it lacks, when: one of the market's NYCA zones (`zones_of`, A to K) has no bid-load row
for it (`bid load: ...`, and the shared `demand:NYCA`), a scheduled interface of the day's flow file has no interval in
it (`net interchange: ...`), or the day has no day-ahead constraint report on file or it cannot be read
(`constraints: ...`: the hour class and the penalty-pricing flag come from it, and "no report" is not "nothing binds").
`aggregates` gives None for the same hours, so the commitment is not fitted to them either. No published list names the
scheduled interfaces, so one missing from the whole flow file cannot be seen here.

**The stamp.** The shared `E2Model.engine_sources` hashes every module this rung reaches by import and the parameter
tables inside the package; `engine_sources` here adds what that cannot see: the tables at the repository root
(`tables.params_dir()`, where a checkout keeps them). `inputs_key` names every per-day file by content (`Archive.content`),
so a re-posted file re-clears and the same bytes filed again do not.
"""
from __future__ import annotations

import datetime as dt
import functools
from collections import defaultdict

import pandas as pd
from chatlmp_markets import timeline as tl
from chatlmp_markets.backcast import MaskedDay, MaskedOffer
from chatlmp_markets.backcast.e2 import E2Hour, E2Model
from chatlmp_markets.clearing import AreaSpec, Curve, DemandCurve, ReserveRequirement
from chatlmp_markets.data import unread
from chatlmp_markets.params import MissingParam

from .. import market as market_module
from .. import tables
from ..data import flows
from ..data import load as load_adapter
from ..data._base import AdapterError
from ..rules import reserve_curves
from ..rules.reserves_nested import requirement_mw
from . import provider as prov

AREA = prov.AREA
PRODUCTS = ("spin10",)
MCP_KEYS: tuple[str, ...] = ()  # no reserve price is scored (module docstring, "Reserves")
EXTERNAL_PREFIX = "SCH - "  # the scheduled external interfaces of P-32 (read from a real file on first use; see AGENTS.md)
BASE = "EPT"
RESERVE_FIELDS = {"spin10": "spin_10"}
# Every recorded file E2 reads for a day: (product, monthly file).
INPUTS = (("dam-lbmp-gen", False), ("zonal-bid-load", False), ("dam-constraints", False),
          ("interface-flows", False), ("bids-gen", True), ("bids-uc", True))
_MIN_MW = 1e-9
_TOL = 1e-9


def _day_start(day: dt.date) -> dt.datetime:
    return tl.to_utc(dt.datetime(day.year, day.month, day.day), BASE)


def hour_of(day: dt.date, interval_end: dt.datetime) -> int:
    return round((interval_end - _day_start(day)).total_seconds() / 3600)


def _end(day: dt.date, hour: int) -> dt.datetime:
    return _day_start(day) + dt.timedelta(hours=hour)


def _curve(points, fmt: str | None) -> Curve | None:
    """The bid's offer curve, keeping positive MW only (a storage bid's negative MW points are charging, not offered
    here), or None when nothing is offered. `Bid Curve Format` says CURVE (piecewise linear) or BLOCK."""
    kept = [(float(mw), float(p)) for mw, p in points if mw > 0]
    if not kept:
        return None
    kind = "block" if (fmt or "").upper().startswith("BLOCK") else "slope"
    return Curve(tuple(kept), kind)


class NyisoE2Source:
    """The masked-supply inputs of `chatlmp_markets.backcast.e2.E2Model` (module docstring)."""

    market = "nyiso"
    areas = (AREA,)
    products = PRODUCTS

    def __init__(self, data: prov.NyisoData):
        self.data = data
        self._masked: dict[dt.date, MaskedDay | None] = {}

    # ---- the protocol ---------------------------------------------------------------------------------------------
    def engine_sources(self):
        """What the import graph cannot see (module docstring, "The stamp"): the parameter tables where this package
        reads them."""
        return {f"nyiso:params/{p.name}": p for p in sorted(tables.params_dir().glob("*.csv")) if p.is_file()}

    def _have(self, day: dt.date) -> bool:
        """Every file E2 needs is recorded and readable (`unreadable` says why one is not)."""
        f = self.data.files
        try:
            return bool(f.table("dam-lbmp-gen", day) is not None and f.table("zonal-bid-load", day) is not None
                        and f.month_table("bids-gen", day) is not None and f.table("interface-flows", day) is not None)
        except AdapterError:
            return False

    def unreadable(self, day: dt.date) -> str | None:
        """Why a recorded file E2 reads for `day` cannot be read, or None."""
        f = self.data.files
        for p, month in INPUTS:
            try:
                f.month_table(p, day) if month else f.table(p, day)
            except AdapterError as e:
                return f"{p}: {e}"
        return None

    def days(self):
        return [d for d in self.data.price_days() if self._have(d)]

    def hours(self, day: dt.date):
        return list(range(1, tl.hours_in_day(day, BASE) + 1))

    def inputs_key(self, day: dt.date):
        if not self._have(day):
            return None
        f = self.data.files
        return {"package": _stamp([[p, f.content(p, day, month=m)] for p, m in INPUTS])}

    def findings(self, day: dt.date) -> list[str]:
        """What the adapters noticed in the files E2 reads for `day`, one line each (unreadable files included)."""
        f = self.data.files
        out = []
        for p, month in INPUTS:
            try:
                t = f.month_table(p, day) if month else f.table(p, day)
            except AdapterError as e:
                out.append(f"{day} {p}: cannot read: {e}")
                continue
            if t is not None:
                out += [f"{day} {p}: {i.kind}: {i.detail}" for i in t.issues]
        return out

    def masked(self, day: dt.date) -> MaskedDay | None:
        if day not in self._masked:
            self._masked[day] = self._read_masked(day)
        return self._masked[day]

    def aggregates(self, day: dt.date) -> pd.DataFrame:
        demand, net = self._demand(day)[0], self._net_interchange(day)[0]
        table = tables.table()
        spin = next(r for r in market_module.on(day).requirements if r.id == "spin10.nyca")
        rows = []
        for h in self.hours(day):
            d, n = demand.get(h), net.get(h)
            rows.append({"hour": h, "area": AREA, "demand": d, "net_interchange": n,
                         "generation": None if d is None or n is None else d + n,
                         "reserves:spin10": _requirement_mw(table, spin, day, h - 1)})
        return pd.DataFrame(rows)

    def missing(self, day: dt.date, hour: int) -> tuple[str, ...]:
        """What `hour` lacks (module docstring, "Missing inputs are never zero"), as `E2Hour.missing` names it."""
        out = []
        demand, short = self._demand(day)
        if hour in short:  # the shared rule adds "demand:NYCA" for the absent demand itself
            out.append(f"bid load: no row for {', '.join(short[hour])} in HE{hour}")
        elif hour not in demand:
            out.append(f"bid load: no row in HE{hour}")
        net, gone = self._net_interchange(day)
        if hour in gone:
            out.append(f"net interchange: the flow file has no interval of {', '.join(gone[hour])} in HE{hour}")
        elif hour not in net:
            out.append(f"net interchange: the flow file has no scheduled-interface row in HE{hour}")
        cons = self._constraint_report(day)
        if isinstance(cons, str):
            out.append(f"constraints: {cons}")
        return tuple(out)

    def hour(self, day: dt.date, hour: int) -> E2Hour:
        table = tables.table()
        interval_end = _end(day, hour)
        missing = self.missing(day, hour)
        demand = self._demand(day)[0].get(hour)
        net = self._net_interchange(day)[0].get(hour)
        product = market_module.on(day).product("spin10")
        req = next(r for r in market_module.on(day).requirements if r.id == "spin10.nyca")
        mw = _requirement_mw(table, req, day, hour - 1)
        shortfall = reserve_curves.curve(table, req.curve, day)
        violation = tuple((float("inf") if w is None else w, p) for w, p in shortfall.steps)
        requirements = (ReserveRequirement("spin10.nyca", frozenset({"spin10"}), "min", mw, DemandCurve(violation)),)
        return E2Hour(hour=hour, interval_end=interval_end,
                      areas=(AreaSpec(AREA, price_cap=_cap(table, "max_pricing", day),
                                      price_floor=_cap(table, "min", day)),),
                      demand={AREA: demand} if demand is not None else {}, fixed={AREA: net} if net is not None else {},
                      products=(product,), requirements=requirements,
                      published_lambda=_opt_map({AREA: self._lambda(day).get(hour)}),
                      binding=self._binding(day).get(hour, 0), penalty_priced=self._priced(day).get(hour, False),
                      missing=missing)

    # ---- readers ----------------------------------------------------------------------------------------------------
    def _lambda(self, day: dt.date) -> dict[int, float]:
        t = self.data.files.table("dam-lbmp-gen", day)
        return {hour_of(day, r.interval_end): r.lbmp for r in t.records if r.name == "NYISO_LBMP_REFERENCE"}

    def _constraint_report(self, day: dt.date) -> pd.DataFrame | str:
        """The day's binding constraints, or why there is no report to read (never an empty frame for "no file")."""
        try:
            f = unread(self.data.constraints(day))[0]
        except AdapterError as e:
            return f"the day-ahead constraint file cannot be read ({e})"
        if f is None:
            return f"no {prov.CONSTRAINTS['da']} file is recorded for the day"
        return f

    def _binding(self, day: dt.date) -> dict[int, int]:
        f = self._constraint_report(day)
        if isinstance(f, str) or not len(f):
            return {}  # with no report, every hour is a missing-input hour (`missing`)
        return {hour_of(day, _py(t)): int(n) for t, n in f.groupby("interval_end").size().items()}

    def _priced(self, day: dt.date) -> dict[int, bool]:
        f = self._constraint_report(day)
        if isinstance(f, str) or not len(f):
            return {}
        return {hour_of(day, _py(t)): bool(v) for t, v in f.groupby("interval_end")["penalty_priced"].any().items()}

    @functools.lru_cache(maxsize=32)
    def _demand(self, day: dt.date) -> tuple[dict[int, float], dict[int, tuple[str, ...]]]:
        """Bid-load demand per hour, and per hour the NYCA zones with no row in it (that hour's sum would be short, so it
        has no demand: `missing`). The zones are the market's (`ZONES_OF`), so a zone missing all day is named too."""
        t = self.data.files.table("zonal-bid-load", day)
        out: dict[int, float] = defaultdict(float)
        zones: dict[int, set[str]] = defaultdict(set)
        for r in t.records:
            if not isinstance(r, load_adapter.BidLoadRecord):
                continue
            h = hour_of(day, r.interval_end)
            zones[h].add(r.zone)
            out[h] += (r.energy_bid_mw + r.bilateral_mw + r.price_cap_mw + r.virtual_load_mw
                       + r.virtual_supply_mw)  # virtual supply is posted negative
        every = set(zones_of(day))
        short = {h: tuple(sorted(every - zones[h])) for h in self.hours(day) if h in zones and every - zones[h]}
        return {h: v for h, v in out.items() if h not in short}, short

    @functools.lru_cache(maxsize=32)
    def _net_interchange(self, day: dt.date) -> tuple[dict[int, float], dict[int, tuple[str, ...]]]:
        """Net exports per hour: minus the sum over the scheduled interfaces of each one's time-weighted mean flow into
        New York over the hour (module docstring, "Net interchange"); and per hour the interfaces of the day's file with
        no time in it (no value: `missing`)."""
        t = self.data.files.table("interface-flows", day)
        rows: dict[str, list] = defaultdict(list)
        for r in flows.latest(t.records):
            if r.interface.startswith(EXTERNAL_PREFIX):
                rows[r.interface].append(r)
        start = _day_start(day)
        by: dict[int, dict[str, list[float]]] = defaultdict(lambda: defaultdict(lambda: [0.0, 0.0]))  # [MW·s, s]
        for name, rs in rows.items():
            rs.sort(key=lambda r: r.interval_end)
            for i, r in enumerate(rs):
                a = r.interval_end - dt.timedelta(seconds=r.seconds)  # the snapshot's stamp
                b = r.interval_end if i + 1 == len(rs) else min(r.interval_end, rs[i + 1].interval_end
                                                                 - dt.timedelta(seconds=rs[i + 1].seconds))
                while a < b:  # the time it holds, split at the hours
                    h = int((a - start).total_seconds() // 3600) + 1
                    cut = min(b, start + dt.timedelta(hours=h))
                    s = (cut - a).total_seconds()
                    by[h][name][0] += r.flow_mw * s
                    by[h][name][1] += s
                    a = cut
        every = set(rows)
        gone = {h: tuple(sorted(every - set(v))) for h, v in by.items() if set(v) != every}
        return {h: -sum(x / s for x, s in v.values()) for h, v in by.items() if h not in gone}, gone

    def _read_masked(self, day: dt.date) -> MaskedDay | None:
        f = self.data.files
        gen, uc = f.month_table("bids-gen", day), f.month_table("bids-uc", day)
        if gen is None:
            return None
        hours = self.hours(day)
        ucs = {r.masked_gen: r for r in (uc.records if uc is not None else ())}
        offers = []
        for r in gen.records:
            if r.market != "DAM" or tl.operating_day(r.interval_end, BASE) != day:
                continue
            h = hour_of(day, r.interval_end)
            if h not in hours:
                continue
            o = _offer(r, h, ucs.get(r.masked_gen))
            if o is not None:
                offers.append(o)
        return MaskedDay(day, tuple(hours), tuple(offers)) if offers else None


class NyisoE2Model(E2Model):
    """The shared masked-supply model, saying what NYISO's E2 infers (`provenance.inferred` of `markets.backcast`)."""

    inferred_inputs = (
        "the day-ahead commitment: Pass 2's is not published, so it is fitted to published demand and net interchange "
        "(variant inferred) or taken as every block on (variant all_on); never attributed to a unit or location",
        "supply: masked offers on one NYCA copper plate, with no network and no location",
        "net interchange: real-time flows on the scheduled interfaces (`SCH - ...`, positive into New York) stand in "
        "for the unpublished day-ahead schedule",
        "the spinning-reserve requirement MW stands in for the unpublished cleared reserve",
        "demand: bid load plus virtual load minus virtual supply, price-capped bid load held fixed, with no loss-MW term",
        "start-up costs and minimum run and down times: the unit-commitment file has no date column, so a masked ID "
        "with several differing rows in the month takes its last row for every day (the bid-file reader reports how "
        "many IDs do: a `repeated` issue of bids-uc)",
    )


def zones_of(day: dt.date) -> tuple[str, ...]:
    """The NYCA load zones a day's bid-load file must name (the market's internal zones, A to K, MST 17.1.5): a complete
    file names exactly these eleven."""
    return tuple(l.id for l in market_module.on(day).locations
                 if l.kind == "zone" and l.weights and l.weights.startswith("zone."))


def _requirement_mw(table, req, day: dt.date, hour: int) -> float:
    """The requirement's MW on `day`; a key whose first row is later (the structural rows start the day their source
    was read: `params/KEYS.md`, "Gaps") reads on the table's latest day."""
    try:
        return requirement_mw(table, req, day, hour, "da")
    except MissingParam:
        return requirement_mw(table, req, tables.latest_day(table), hour, "da")


def _opt_map(values: dict[str, float | None]) -> dict[str, float]:
    return {k: float(v) for k, v in values.items() if v is not None}


def _py(t) -> dt.datetime:
    return t.to_pydatetime() if hasattr(t, "to_pydatetime") else t


def _cap(table, key: str, day: dt.date) -> float:
    return float(table.value({"max_pricing": "caps.energy_offer.max_pricing_usd_mwh",
                              "min": "caps.energy_offer.min_usd_mwh"}[key], day))


def _offer(r, hour: int, uc) -> MaskedOffer | None:
    """One masked hour's bid as a `MaskedOffer`: masked ids only, no unit or location (module docstring)."""
    curve = _curve(r.curve, r.curve_format)
    hi = r.upper_limit_mw
    if curve is None or hi is None or hi <= 0:
        return None
    if curve.problems():
        return None  # a bid out of price order is not offered as such; its masked ID is left out for the hour
    hi = min(float(hi), curve.max_mw)  # MPUG: the MIS uses the lower of the Bid Upper Limit and the last curve point
    if hi <= 0:
        return None
    floor = r.fixed_min_gen_mw if r.fixed_min_gen_mw and r.fixed_min_gen_mw > 0 else None
    if floor is not None and floor >= hi:
        floor = None  # a minimum generation block above the operating limit carries nothing usable
    status = "must_run" if any(x and x > 0 for x in r.self_commit_mw) else "free"
    # MPUG: Fixed Min Gen Cost is the unit's whole cost at its minimum. The shared commitment charges `no_load` plus
    # the curve's cost from 0 to the minimum, so the curve's part is taken out here and the total stays the bid's.
    no_load = float(r.fixed_min_gen_cost) if r.fixed_min_gen_cost is not None else None  # a stated $0 is a value
    if no_load is not None and floor is not None:
        no_load -= curve.cost(0.0, float(floor))
    reserve, reserve_mw = {}, {}
    for key, field_name in RESERVE_FIELDS.items():
        for name, mw, cost in r.reserves:
            if name == field_name and mw and mw > 0 and cost is not None and cost >= 0:
                reserve[key] = float(cost)
                reserve_mw[key] = float(mw)
    return MaskedOffer(r.masked_gen, hour, curve, eco_min=floor, eco_max=float(hi), no_load=no_load,
                       start_up=float(uc.startup[0][1]) if uc is not None and uc.startup and uc.startup[0][1] else None,
                       min_up_h=float(uc.min_run_h) if uc is not None and uc.min_run_h else None,
                       min_down_h=float(uc.min_down_h) if uc is not None and uc.min_down_h else None,
                       status=status, reserve=reserve, reserve_mw=reserve_mw)


def _stamp(obj) -> str:
    import hashlib
    import json

    from chatlmp_markets.backcast.stamps import canonical

    return hashlib.sha256(json.dumps(canonical(obj), sort_keys=True, default=str).encode()).hexdigest()[:16]
