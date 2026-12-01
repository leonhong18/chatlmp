"""Rung E2 for CAISO: masked offers, commitment inference against the published aggregates, and a
copper plate cleared through CAISO's scheduling and pricing runs (`clearing.graph`, the shared runs' chain).

**The offers.** `PUB_BID` (`data.bids`), day-ahead at the 90-day lag: masked, no location, no awards. Energy curves of
GENERATOR and INTERTIE resources become `MaskedOffer`s, a self-schedule a must-run floor; LOAD rows are not cleared (the
day's demand is the published forecast). **`MaskedOffer.area` is always None**: `PUB_BID` publishes no BAA, and a
masked code is never attributed to a unit or a location. Only code-blind shares may spread the stack: `provider.CaisoData(fleet=...)` gives public fleet rows, which
`place_fleet` turns into one set of per-BAA shares over the day's EDAM BAAs. With no fleet the supply is one pool. The
stack is ordered by masked code, then hour (`masked`), so between two keys with identical offers, which one the shared
commitment turns on follows their labels (the shared `backcast.commitment`, "The identity boundary"): the aggregates and
every score are the same either way, and a status says nothing about a key beyond its offers.

**How a curve reads** (`data.bids.BidCurve.segments`): each published point starts a segment, the last pair closes the
curve (Tariff App. A, "Energy Bid Curve"). The MW below the first point are priced at the first segment (PUB_BID
publishes no minimum-load cost), and the negative-MW part (storage charging) is not supply. A reserve curve gives one
price, its first segment's, for its closing MW.

**Curves that fall** (a stated policy; `data.bids` says why they exist). An Energy Bid Curve rises with MW (App. A),
but some published energy groups do not: several configurations' curves under one masked code, which no column
separates, and on interties export bids. Failing the day on them would leave E2 with no day to clear; dropping them
would take their offered MW out of the stack. So:
- an **INTERTIE curve whose price only falls** is an export (demand) bid: it is not supply, and the exports that cleared
  reach the plate through the published net interchange (`ENE_SLRS`), not through bids;
- **any other curve that is not non-decreasing** is offered at its non-decreasing upper envelope (`envelope`): each MW
  at the highest price published at or below it, keeping its MW. A configuration cannot be chosen on a copper plate,
  and the envelope never offers a MW cheaper than the resource asked for any MW on the way to it.
- a **flat INTERTIE curve** (one price) may be an import or an export: PUB_BID has no direction field, so it stays
  supply, as before, and is counted (`flat_interties`).
Each row counts all three, `offers_repaired`, `export_bids` and `flat_interties`, so a score can be read against them.

**The cap regime is the trading day's** (Tariff 27.4.3.3(a); `clearing.day_regime`): hard for every hour when any
hour's energy bid is above the soft cap (a bid accepted "pursuant to Section 30.7.12", bid validation) or the Maximum
Import Bid Price is. No file on hand publishes the MIBP (`CaisoE2Source.max_import_bid_price`), so rows carry
`cap_regime` and `mibp_read` (False: the import trigger was not read, and a day it alone would make hard shows soft).

**Dates.** The areas are the day's EDAM BAAs (`CaisoE2Source.active`): PGE from 2026-10-01. A day before the IFM penalty
rows' first date (2026-09-29, BPM-MO V107) fails with the key named (`MissingParam`), since the scheduling run's
energy-balance penalty then is not known: with the 90-day bid lag, that is every day the saved files hold today.

**The published table.** Per BAA and hour: `demand` (`SLD_FCST` DAM, the TAC area of each BAA; `files.CISO_TAC_LABEL`
names the CAISO BAA's), and where the `ENE_SLRS` report is on file `generation` (cleared generation **plus imports**, the
scope of the offers here, since interties clear as supply) and `net_interchange` (exports: what leaves the plate). Capacity
available is not published for CAISO, so `fit_capacity` is off. Without `ENE_SLRS` generation is left unpublished (the
shared inference then says what it lacks), never stood in for by demand. Reserve awards (`AS_RESULTS`) were not sampled:
not fitted yet, so a reserve offer on a key the inference left off is not there to clear in the hour.

**Missing inputs are never zero** (`E2Hour.missing`; the shared rule, `chatlmp_markets.backcast.e2`, "Missing
inputs"). An hour is not cleared, and its row names what it lacks, when an active BAA has no demand forecast
(`demand:<BAA>`) or no `ENE_SLRS` exports (`net_interchange:<BAA>`), when a reserve product has no requirement row in
`AS_REQ` (`reserve_requirement:<product>`), or when a supply resource's self-schedule MW is blank in `PUB_BID`
(`self_schedule_mw`): the plate would otherwise clear as if each were 0.

**Reserve regions** (`AS_REGIONS`). `AS_REQ` and `PRC_AS` name the region of each row (`ANC_REGION`). The plate reads
the two system-wide ones, `AS_CAISO_EXP` (the Expanded System Region) and `AS_CAISO` (the System Region, resources
inside the CAISO BAA): each requirement row becomes the Market's requirement of that region, and the published price
compared with the plate's is the System Region's where it is published (an internal resource is paid the sum of the
shadow prices of every region over it, `reserves.as.region_price_rule`), else the Expanded's. The two names are OASIS's
own codes, as the published files use them (a `PRC_AS` file can carry `AS_CAISO` only); the specification (v5.1.2)
lists no table of them. Sub-regions are not on a copper plate.

**What is scored.** `net_interchange` is an input here (the published exports, held fixed), so it is not a scored
metric: its error would be zero by construction. An MCP is reported only for a product whose own offers were on the
plate: never as $0 for a product nothing offered (pooled, no masked reserve offer enters the plate at all), nor for
one met only by free headroom or through the cascade by it (`meta["withheld"]`, an opportunity cost), nor for an
unmodelled one (`meta["unmodelled"]`).

**Hour classes.** CAISO's binding-constraint list is incomplete (H14; E0's `constraints_complete` is false), so an
hour's class reads the published congestion component as E0 does: an hour is congested when any node's MCC exceeds
`CONGESTED`, whatever `PRC_NOMOGRAM` lists, and with no `PRC_NOMOGRAM` on file the prices alone decide.

**Two-run pricing.** `E2Model` solves one interval in one LP. `CaisoE2Model` overrides only `run_hours`, the public
protocol method, and clears each hour through `PassGraph.backcast` (the IFM pass: the scheduling run, then the pricing
run on it), so a relaxed balance prices at the pricing parameter, not at the scheduling penalty. It keeps the shared
model's commitment cache (`E2Model._commitment`, keyed on the day's stamp), its missing-input rule (an hour with a
missing input takes the shared row) and its unscored hours (`InferredCommitment.missing`).

**The stamp.** The shared model hashes every module E2 reaches by import and the package's parameter tables;
`engine_sources()` adds the tables where this checkout keeps them (`CaisoData.params_dir()`, outside the package), and
`inputs_key` hashes the content of every file a day's clearing reads (bids, forecast, prices, `ENE_SLRS`, `AS_REQ`,
`PRC_AS`, `PRC_NOMOGRAM`) and the public fleet rows, so a corrected file or table re-clears the stored hours.

**What this cannot see.** Published MEC per BAA is scored against one plate per hour. Day-ahead transfer limits between
EDAM BAAs are not published, so MEC differences across BAAs (transfers at their limit) show up as error
in those hours rather than being modelled.
"""
from __future__ import annotations

import dataclasses
import datetime as dt
import hashlib
import json
import math
from functools import lru_cache
from pathlib import Path

import pandas as pd
from chatlmp.agent import testhooks
from chatlmp_markets.backcast import (POOL, E2Hour, E2Model, E2Options, HourClassifier, InferenceOptions, MaskedDay,
                                      MaskedOffer, SupplyMap, copper_plate, missing_inputs, place_fleet)
from chatlmp_markets.clearing import AreaSpec, Curve, Demand, LinkSpec, ReserveRequirement
from chatlmp_markets.data import unread
from chatlmp_markets.model.dated import resolve

from ..data import bids as bid_data
from ..data import clock
from ..files import CISO_TAC_LABEL
from ..market import CISO, MARKET, REGION_SETS, build_on
from ..rules import penalties, reader
from ..rules import interchange, reserves as reserve_rules
from ..tables import table
from . import clearing
from .provider import BID_PRODUCT, CONSTRAINT_PRODUCT, PRICE_PRODUCTS, CaisoData

FORECAST_PRODUCT, SLRS_PRODUCT = "load-forecast-dam", "dam-slrs"
AS_REQ_PRODUCT, AS_PRICE_PRODUCT = "dam-as-req", "dam-as-prices"
NEEDED = (BID_PRODUCT, PRICE_PRODUCTS["dam_lmp"], FORECAST_PRODUCT)
# Every other file a day's clearing or its hour classes read: absent, the hours say what they lack (module docstring).
READ = (SLRS_PRODUCT, AS_REQ_PRODUCT, AS_PRICE_PRODUCT, CONSTRAINT_PRODUCT)
# OASIS's codes for the two system-wide AS regions (module docstring, "Reserve regions"), as the Market's location
# sets, the System Region's price first (the one an internal resource is paid).
AS_REGIONS = {"AS_CAISO": REGION_SETS["system_region"], "AS_CAISO_EXP": REGION_SETS["expanded_system_region"]}
# An hour is congested when a node's published MCC exceeds this, as the shared E0 classes an interval with no
# complete constraint list (`chatlmp_markets.backcast.e0`, `_score_rows`).
CONGESTED = 0.011
# CAISO's AS product codes on PUB_BID and AS_REQ, the ones the plate clears.
AS_CODES = {"RU": "reg_up", "RD": "reg_down", "SR": "spin", "NR": "non_spin"}
# Their data-item prefixes in AS_REQ and PRC_AS (OASIS Interface Specification v5.1.2 §5): spin SP_, non-spin NS_.
AS_ITEMS = {"RU": "reg_up", "RD": "reg_down", "SP": "spin", "NS": "non_spin"}
ITEM_REQ = {f"{code}_REQ_MIN_MW": pid for code, pid in AS_ITEMS.items()}
ITEM_CLR = {f"{code}_CLR_PRC": pid for code, pid in AS_ITEMS.items()}
_FORECAST_ITEM = "SYS_FCST_DA_MW"
NO_COUNTS = {"offers_repaired": 0, "export_bids": 0, "flat_interties": 0}  # per-hour curve counts (module docstring)


def _shape(blocks) -> str:
    """"rising" (prices never fall as MW rises; flat counts), "falling" (never rise, fall at least once) or "mixed"."""
    up = any(b[1] > a[1] + 1e-9 for a, b in zip(blocks, blocks[1:]))
    down = any(b[1] < a[1] - 1e-9 for a, b in zip(blocks, blocks[1:]))
    return "mixed" if up and down else "falling" if down else "rising"


def envelope(blocks) -> tuple[tuple[float, float], ...]:
    """The non-decreasing upper envelope of `(end MW, price)` blocks: each block at the highest price published at or
    below its MW, so no MW is offered cheaper than any MW on the way to it (module docstring, "Curves that fall")."""
    out, top = [], -math.inf
    for x, p in blocks:
        top = max(top, p)
        out.append((x, top))
    return tuple(out)


def _edam_areas() -> tuple[str, ...]:
    r = reader()
    ids = [k.rsplit(".", 1)[1] for k in r.under("edam.member.")]
    return tuple([CISO] + sorted(a for a in ids if a != CISO))


class CaisoE2Source:
    """CAISO's `E2Source` over a `provider.CaisoData` (module docstring)."""

    market = MARKET.id

    def __init__(self, data: CaisoData):
        self.data = data
        self.areas = _edam_areas()
        self.products: tuple[str, ...] = ()  # no published award is fitted yet (module docstring)

    def engine_sources(self):
        """What the shared stamp cannot see by import (module docstring, "The stamp"): the parameter tables where this
        checkout keeps them, outside the package. The modules E2 reaches are the shared model's own."""
        folder = Path(self.data.params_dir())
        return {f"caiso:params/{p.name}": p for p in sorted(folder.glob("*.csv")) if p.is_file()}

    def days(self) -> list[dt.date]:
        sets = [set(self.data._days(p)) for p in NEEDED]
        return sorted(set.intersection(*sets)) if sets else []

    def hours(self, day):
        return clock.hour_labels(day)

    def inputs_key(self, day):
        """The content of every file the day's clearing reads, by product (None unless the needed ones are all on
        file), and the public fleet rows a placement spreads the stack by."""
        if any(not self.data.files(p, day) for p in NEEDED):
            return None
        files = {p: [[f.name, _content(f)] for f in self.data.files(p, day)]
                 for p in (*NEEDED, *READ)}
        fleet = [dataclasses.asdict(u) if dataclasses.is_dataclass(u) else repr(u) for u in self.data.fleet]
        return {"files": files, "fleet": json.loads(json.dumps(fleet, default=str))}

    # -- the stack ---------------------------------------------------------------------------------------------------
    def masked(self, day) -> MaskedDay:
        hours = tuple(clock.hour_labels(day))
        rows = self.data.bid_rows(day)
        floor_price = reader(day).number("bid.energy.floor")
        offers: dict[tuple[str, int], dict] = {}

        def cell(code: str, hour: int) -> dict:
            return offers.setdefault((code, hour), {"curve": None, "self_mw": 0.0, "reserve": {}, "reserve_mw": {}})

        def label(end: dt.datetime) -> int | None:
            d, he = clock.hour_of(end)
            return he if d == day else None

        blank: dict[int, int] = {}
        for r in rows:
            if r.kind != "self_schedule" or r.product != "EN" or r.resource_type == "LOAD":
                continue
            if r.self_schedule_mw is None:  # published blank: the must-run floor is unknown, not 0 MW
                he = label(r.interval_end)
                if he is not None:
                    blank[he] = blank.get(he, 0) + 1
                continue
            if not r.self_schedule_mw:
                continue
            he = label(r.interval_end)
            if he is not None and r.self_schedule_mw > 0:
                c = cell(f"{r.sc}:{r.resource}", he)
                c["self_mw"] += float(r.self_schedule_mw)
        counts: dict[int, dict[str, int]] = {he: dict(NO_COUNTS) for he in hours}
        for b in bid_data.curves(rows):
            if b.resource_type == "LOAD":
                continue
            he = label(b.interval_end)
            pts = tuple((x, p) for x, p in b.segments() if x > 0)  # the generating MW (module docstring)
            if he is None or not pts:
                continue
            code = f"{b.sc}:{b.resource}"
            if b.product == "EN":
                shape = _shape(pts)
                if shape == "falling" and b.resource_type == "INTERTIE":
                    counts[he]["export_bids"] += 1  # an export bid, not supply (module docstring)
                    continue
                if shape != "rising":
                    counts[he]["offers_repaired"] += 1
                    pts = envelope(pts)
                elif b.resource_type == "INTERTIE" and len({p for _, p in pts}) == 1:
                    counts[he]["flat_interties"] += 1  # import or export: a flat curve does not say (docstring)
                cell(code, he)["curve"] = Curve(pts, "block")
            elif b.product in AS_CODES:
                pid = AS_CODES[b.product]
                c = cell(code, he)
                c["reserve"][pid], c["reserve_mw"][pid] = pts[0][1], pts[-1][0]
        out = []
        for (code, he), c in sorted(offers.items(), key=lambda kv: (kv[0][0], hours.index(kv[0][1]))):
            mw = c["self_mw"]
            curve = c["curve"] if c["curve"] is not None else Curve(((max(mw, 1e-6), floor_price),), "block")
            eco_min = min(mw, curve.max_mw) if mw > 0 else None
            out.append(MaskedOffer(code, he, curve, status="must_run" if mw > 0 else "free", eco_min=eco_min,
                                   reserve=c["reserve"] if c["curve"] is not None else {},
                                   reserve_mw=c["reserve_mw"] if c["curve"] is not None else {}))
        self._counts = (self._on_file(day), counts, blank)
        return MaskedDay(day, hours, tuple(out))

    def curve_counts(self, day) -> dict[int, dict[str, int]]:
        """{hour: {"offers_repaired": n, "export_bids": n, "flat_interties": n}}: the day's energy curves E2 offered at
        their envelope, the intertie curves it read as export bids, and the flat intertie curves it kept as supply
        without knowing their direction (module docstring)."""
        if getattr(self, "_counts", (None,))[0] != self._on_file(day):
            self.masked(day)
        return self._counts[1]

    def blank_self_schedules(self, day) -> dict[int, int]:
        """{hour: the supply self-schedule rows whose MW `PUB_BID` publishes blank}: those hours' must-run floor is
        unknown (module docstring, "Missing inputs")."""
        if getattr(self, "_counts", (None,))[0] != self._on_file(day):
            self.masked(day)
        return self._counts[2]

    def max_import_bid_price(self, day) -> float | None:
        """The day's highest Maximum Import Bid Price in the IFM, the second hard-cap trigger (Tariff 27.4.3.3(a);
        30.7.12.5.3). No file on hand publishes it, so None: the regime is decided from the bids alone, and each row
        says so (`mibp_read`)."""
        return None

    def active(self, day) -> tuple[str, ...]:
        """The day's EDAM BAAs (`interchange.market_area(day, "da")`), CISO first: the areas that clear that day.
        `areas` stays every member at any date, so the scored columns do not change with the day."""
        return tuple(a for a in interchange.market_area(day, "da") if a in self.areas)

    def placement(self, day):
        return place_fleet(self.data.fleet, places=self.active(day)) if self.data.fleet else None

    # -- published values --------------------------------------------------------------------------------------------
    def _area_of_tac(self, name: str, active: tuple[str, ...]) -> str | None:
        """The day's EDAM BAA a TAC name stands for, else None. SLD_FCST forecasts WEIM BAAs too (PGE before it joined
        the EDAM on 2026-10-01): those rows are not the plate's."""
        a = CISO if name == CISO_TAC_LABEL else name
        return a if a in active else None

    def aggregates(self, day):
        rows: dict[tuple[int, str], dict] = {}
        active = self.active(day)

        def cell(he, a):
            return rows.setdefault((he, a), {"hour": he, "area": a})

        for f in self.data.records(FORECAST_PRODUCT, day):
            a = self._area_of_tac(f.area, active)
            if f.item == _FORECAST_ITEM and f.vintage == "DAM" and a is not None and f.mw is not None:
                cell(clock.hour_of(f.interval_end)[1], a)["demand"] = float(f.mw)
        by: dict[tuple[int, str], dict] = {}
        for x in self.data.records(SLRS_PRODUCT, day):
            a = self._area_of_tac(dict(x.keys).get("TAC_AREA_NAME", ""), active)
            if a is None or x.mw is None or x.market_run not in (None, "DAM"):
                continue
            by.setdefault((clock.hour_of(x.interval_end)[1], a), {})[x.item] = float(x.mw)
        for (he, a), it in by.items():
            if {"ISO_TOT_GEN_MW", "ISO_TOT_IMP_MW", "ISO_TOT_EXP_MW"} <= set(it):
                c = cell(he, a)
                c["generation"] = it["ISO_TOT_GEN_MW"] + it["ISO_TOT_IMP_MW"]
                c["net_interchange"] = it["ISO_TOT_EXP_MW"]
        # no ENE_SLRS row for a BAA and hour: its generation and exports stay unpublished, never stood in for by demand
        frame = pd.DataFrame(list(rows.values()))
        if len(frame):
            frame = frame[frame.hour.isin(self.hours(day))].sort_values(["hour", "area"], ignore_index=True)
        return frame

    def _prices(self, day) -> tuple[dict[tuple[str, int], float], dict[int, bool]]:
        """({(BAA, hour): published MEC}, {hour: congested}) from the day-ahead price file: an hour is congested when
        any node's published MCC exceeds `CONGESTED` (module docstring, "Hour classes")."""
        frame = unread(self.data.prices(day, "dam_lmp"))[0]
        energy: dict[tuple[str, int], float] = {}
        congested: dict[int, bool] = {}
        if frame is None or not len(frame):
            return energy, congested
        grp = frame.groupby(["area", "interval_end"])["LMP_ENE_PRC"]
        for (a, t), v in ((grp.min() + grp.max()) / 2).items():
            d, he = clock.hour_of(pd.Timestamp(t).to_pydatetime())
            if d == day:
                energy[(str(a), he)] = float(v)
        if "LMP_CONG_PRC" in frame:
            hot = frame.assign(_c=frame["LMP_CONG_PRC"].abs() > CONGESTED).groupby("interval_end")["_c"].any()
            for t, v in hot.items():
                d, he = clock.hour_of(pd.Timestamp(t).to_pydatetime())
                if d == day:
                    congested[he] = bool(v)
        return energy, congested

    def _binding(self, day, congested: dict[int, bool]) -> dict[int, tuple[int, bool]]:
        """{hour: (binding count, penalty-priced)}: the constraints `PRC_NOMOGRAM` lists, and at least one where the
        published congestion says the hour is congested, listed or not (module docstring, "Hour classes")."""
        cons = unread(self.data.constraints(day))[0]
        out: dict[int, tuple[int, bool]] = {he: (1, False) for he, hot in congested.items() if hot}
        if cons is None or not len(cons):
            return out
        params = [penalties.penalty("ifm", "transmission_branch_corridor_nomogram", "pricing", w, day)
                  for w in ("soft", "hard")]
        for t, g in cons.groupby("interval_end"):
            d, he = clock.hour_of(pd.Timestamp(t).to_pydatetime())
            if d == day:
                priced = any(abs(abs(float(v)) - p) < 0.005 for v in g["shadow_price"] for p in params)
                out[he] = (max(len(g), out.get(he, (0, False))[0]), priced)
        return out

    def _requirements(self, day) -> tuple[dict[tuple[str, str, int], float], tuple[str, ...]]:
        """({(product, AS region, hour): MW}, the regions the file holds) from `AS_REQ` DAM, in `AS_REGIONS`."""
        qty: dict[tuple[str, str, int], float] = {}
        seen: set[str] = set()
        for v in self.data.reserve_values(AS_REQ_PRODUCT, day):
            pid = ITEM_REQ.get(v.item)
            if pid is None or v.market_run != "DAM":
                continue
            seen.add(str(v.region))
            if v.region in AS_REGIONS and v.value is not None:
                d, he = clock.hour_of(v.interval_end)
                if d == day:
                    qty[(pid, v.region, he)] = float(v.value)
        return qty, tuple(sorted(seen))

    def _as_prices(self, day) -> dict[tuple[str, int], float]:
        """{(product, hour): published price}: the System Region's where published, else the Expanded's (module
        docstring, "Reserve regions")."""
        by: dict[tuple[str, int], dict[str, float]] = {}
        for v in self.data.reserve_values(AS_PRICE_PRODUCT, day):
            pid = ITEM_CLR.get(v.item)
            if pid and v.region in AS_REGIONS and v.value is not None and v.market_run == "DAM":
                d, he = clock.hour_of(v.interval_end)
                if d == day:
                    by.setdefault((pid, he), {})[v.region] = float(v.value)
        return {k: next(regions[r] for r in AS_REGIONS if r in regions) for k, regions in by.items()}

    def _on_file(self, day) -> tuple:
        """What the day's files are now, by content as the stamp reads them (`_content`): the per-day caches hold only
        while it holds, so a live process never clears old inputs under a new stamp."""
        return day, tuple((p, tuple((f.name, _content(f)) for f in self.data.files(p, day))) for p in (*NEEDED, *READ))

    def hour(self, day, hour) -> E2Hour:
        cached = getattr(self, "_hour_cache", None)
        if cached is None or cached["day"] != self._on_file(day):
            forecast = {(r["hour"], r["area"]): r for r in self.aggregates(day).to_dict("records")}
            m = resolve(build_on(day), table(), day)
            active = list(self.active(day))
            qty, regions = self._requirements(day)
            energy, congested = self._prices(day)
            cached = {"day": self._on_file(day), "forecast": forecast, "market": m, "active": active, "energy": energy,
                      "binding": self._binding(day, congested), "qty": qty, "regions": regions,
                      "as": self._as_prices(day), "blank": self.blank_self_schedules(day),
                      "market_reqs": {r.id for r in m.requirements},
                      "cap": reader(day).number("bid.energy.soft_cap"), "floor": reader(day).number("bid.energy.floor")}
            self._hour_cache = cached
        c = cached
        m, active = c["market"], c["active"]
        spec = [AreaSpec(a, 0.0, c["cap"], c["floor"]) for a in active]
        links = tuple(LinkSpec(f"plate:{CISO}:{a}", "ac_transfer", CISO, a, 1e6, 1e6) for a in active[1:])

        def cell(a: str, name: str) -> float | None:
            v = c["forecast"].get((hour, a), {}).get(name)
            return None if v is None or pd.isna(v) else float(v)

        # a value the files do not give is left out and named, never read as 0 (module docstring, "Missing inputs")
        missing: list[str] = []
        demand, fixed = {}, {}
        for a in active:
            d, x = cell(a, "demand"), cell(a, "net_interchange")
            if d is None:
                missing.append(f"demand:{a}")
            else:
                demand[a] = d
            if x is None:
                missing.append(f"net_interchange:{a}")
            else:
                fixed[a] = x
        products = [m.product(pid) for pid in AS_CODES.values()]  # every product a masked reserve offer may name
        reqs = []
        for pid in AS_CODES.values():
            rows = [(region, c["qty"][(pid, region, hour)]) for region in AS_REGIONS
                    if (pid, region, hour) in c["qty"] and f"{pid}.min.{AS_REGIONS[region]}" in c["market_reqs"]]
            if not rows:  # refused visibly: the plate would otherwise clear with no requirement (module docstring)
                unmapped = [r for r in AS_REGIONS if (pid, r, hour) in c["qty"]]  # a row the Market has no requirement for
                held = [r for r in c["regions"] if r not in AS_REGIONS]
                why = (f" (AS_REQ gives it in {unmapped} only, where the Market has no {pid} requirement)" if unmapped
                       else f" (AS_REQ holds only {held})" if held else "")
                missing.append(f"reserve_requirement:{pid}{why}")
            reqs.extend(ReserveRequirement(f"{pid}.min.{AS_REGIONS[region]}", frozenset(reserve_rules.served_by(pid, day)),
                                           "min", mw, None, frozenset({CISO}), region) for region, mw in rows)
        if c["blank"].get(hour):
            missing.append("self_schedule_mw")
        published = {a: c["energy"].get((a, hour)) for a in active}
        mcp = {f"{pid}@{CISO}": c["as"].get((pid, hour)) for pid in AS_CODES.values()}
        n, priced = c["binding"].get(hour, (0, False))
        return E2Hour(hour, clock.hour_end(day, hour), tuple(spec), demand, (), links, fixed, (), tuple(products),
                      tuple(reqs), (), {a: v for a, v in published.items() if v is not None},
                      {k: v for k, v in mcp.items() if v is not None}, n, priced, tuple(missing))

    def requirement_regions(self, day) -> tuple[str, ...]:
        """The AS regions `AS_REQ` holds on `day` (the ones outside `AS_REGIONS` are not on the plate)."""
        return self._requirements(day)[1]


def _finite(values) -> float | None:
    v = [float(x) for x in values if x is not None and math.isfinite(float(x))]
    return max(v) if v else None


def _content(path: Path) -> str:
    """The sha256 of a file's bytes. Cached by what the file system says changed (path, inode, size, modification and
    change times): a rewrite always moves the change time, even when the modification time is set back."""
    st = path.stat()
    return _hashed(path, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


@lru_cache(maxsize=256)
def _hashed(path: Path, ino: int, size: int, mtime_ns: int, ctime_ns: int) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class CaisoE2Model(E2Model):
    """`E2Model` with CAISO's two runs: the clearing of an hour goes through `clearing.graph` (module docstring)."""

    def run_hours(self, variant, day, hours):
        testhooks.at("caiso.e2.hours")  # the re-clear's write path (`markets.backcast` E2): tests kill the runner here
        opt = self.variants[variant]
        stack = self.source.masked(day)
        pub = self.source.aggregates(day)
        supply = SupplyMap.of(self.source.active(day), self.source.placement(day), stack)
        # the shared cache, keyed on the day's stamp: changed inputs, tables or code are inferred again. A day
        # none of whose hours has its inputs is not inferred: there is nothing to fit, and no hour is cleared
        cleared = any(not missing_inputs(self.source.hour(day, x)) for x in self.source.hours(day))
        inferred = self._commitment(variant, opt, day, stack, pub, supply) if cleared else None
        lost = getattr(inferred, "missing", None) or {}
        # the IFM's regime is the trading day's, from every hour's bids and the import-price trigger (27.4.3.3(a))
        mibp = self.source.max_import_bid_price(day)
        regime = clearing.day_regime(day, [o.curve for o in stack.offers if not o.virtual], mibp)
        graph = clearing.graph(resolve(build_on(day), table(), day), "da", day, regime=regime)
        counts = self.source.curve_counts(day)
        day_cols = {"cap_regime": regime, "mibp_read": mibp is not None}
        rows = []
        for h in hours:
            inp = self.source.hour(day, h)
            if missing_inputs(inp):  # never cleared as if the input were zero: the shared row says what it lacks
                self._inp = (day, h, inp)
                try:
                    row = E2Model._row(self, opt, day, h, stack, supply, inferred, pub)
                finally:
                    self._inp = None
            else:
                row = self._cleared(graph, opt, day, h, stack, supply, inferred, pub, inp)
            if h in lost:  # the inference had no generation target for the hour
                row = self._unscored(row, lost[h])
            rows.append({**row, **day_cols, **counts.get(h, NO_COUNTS)})
        return rows

    def scored_metrics(self) -> dict[str, tuple[str, str]]:
        """The shared metrics less `net_interchange`: here it is the published exports held fixed, an input whose
        error is zero by construction (module docstring, "What is scored")."""
        return {k: v for k, v in super().scored_metrics().items() if not k.startswith("net_interchange:")}

    def _cleared(self, graph, opt, day, h, stack, supply, inferred, pub, inp) -> dict:
        on = inferred.on(h) if inferred is not None else None
        problem, meta = copper_plate(inp, stack, supply, on)
        result = graph.backcast(problem, {"bids": Demand()}, {}, provenance="inferred")
        done = result[graph.setter]
        chain = done.result
        pricing = chain[graph.chains[graph.setter].price_run()] if chain is not None else None
        ok = pricing is not None and pricing.ok
        energy = _finite(inp.published_lambda.values())
        row = {"hour": h, "solve_status": done.status,
               "supply_mode": meta["mode"], "hour_class": self.classifier.classify(
                   inp.interval_end, binding=inp.binding, energy=energy, penalty_priced=inp.penalty_priced),
               "commitment_status": inferred.solver_status if inferred is not None else "", "missing": ""}
        pooled = supply.pooled
        at = POOL if pooled else None
        caps = {x.id: x.price_cap for x in inp.areas}
        for a in self.source.areas:  # an area outside the day's EDAM has no price on the plate
            priced = ok and a in inp.area_ids and (at or a) in pricing.lam
            row[f"lam:{a}"] = float(pricing.lam[at or a]) if priced else math.nan
            row[f"pub_lam:{a}"] = float(inp.published_lambda[a]) if a in inp.published_lambda else math.nan
            cap = caps.get(a) if not pooled else next((x for x in caps.values() if x is not None), None)
            row[f"at_cap:{a}"] = float(cap is not None and math.isfinite(row[f"lam:{a}"])
                                       and row[f"lam:{a}"] >= cap - 1e-6)
        # a product's MCP is a cleared price only where its own offers were on the plate: free headroom (withheld) and a
        # cascade met by it price an opportunity cost, and an unmodelled product nothing (module docstring)
        offered = {pid for (_, pid) in problem.reserves.offers} - set(meta["withheld"])
        for key in self.mcp_keys:
            pid, _, area = key.partition("@")
            node = POOL if pooled else area
            priced = (ok and pid in offered and pid not in meta.get("unmodelled", ())
                      and node in problem.nodes and any(pid in r.products for r in inp.requirements))
            row[f"mcp:{key}"] = float(chain.mcp(pid, node)) if priced else math.nan
            row[f"pub_mcp:{key}"] = float(inp.published_mcp[key]) if key in inp.published_mcp else math.nan
        self._aggregate_cols(row, inp, chain, meta, pub, pooled, ok)
        return row

    def _aggregate_cols(self, row, inp, chain, meta, pub, pooled, ok):
        names = ("capacity_available", "generation", "net_interchange")
        nodes = (POOL,) if pooled else inp.area_ids
        for a in (*self.source.areas, POOL):
            for m in names:
                row[f"{m}:{a}"], row[f"pub:{m}:{a}"] = math.nan, math.nan
        if not ok:
            return
        gen = {a: 0.0 for a in nodes}
        for oid, a in meta["generators"].items():
            gen[a] = gen.get(a, 0.0) + chain.quantities.dispatch.get(oid, 0.0)
        flows = {a: float(inp.fixed.get(a, 0.0)) for a in nodes} if not pooled else \
            {POOL: float(sum(inp.fixed.values()))}
        for a in nodes:
            row[f"capacity_available:{a}"] = meta["capacity"].get(a, math.nan)
            row[f"generation:{a}"], row[f"net_interchange:{a}"] = gen.get(a, math.nan), flows.get(a, math.nan)
        if pub is None or not len(pub):
            return
        here = pub[pub.hour == inp.hour]
        for m in names:
            if m not in here:
                continue
            if pooled:
                vals = here.set_index("area")[m].reindex(inp.area_ids)
                row[f"pub:{m}:{POOL}"] = float(vals.sum()) if vals.notna().all() else math.nan
            else:
                for a, v in here.set_index("area")[m].items():
                    if not pd.isna(v):
                        row[f"pub:{m}:{a}"] = float(v)


def model(data: CaisoData) -> CaisoE2Model:
    """E2 as a back-cast `HourModel` (`markets.backcast --rung E2`): inferred commitment, and a control with every
    offer available."""
    src = CaisoE2Source(data)
    # CAISO publishes no capacity available, so there is no capacity target; `merit_weight` only buys that fit (with
    # no target it just favours a smaller committed fleet at the marginal block's expense) and goes to zero here.
    inf = InferenceOptions(fit_capacity=False, merit_weight=0.0)
    variants = {"inferred": E2Options(inference=inf), "all_on": E2Options(commitment="all_on", inference=inf)}
    clf = HourClassifier.from_config(next(r.config for r in MARKET.ladder if r.id == "E2")["classifier"])
    return CaisoE2Model(src, variants=variants, default_variant="inferred", classifier=clf,
                        mcp_keys=tuple(f"{p}@{CISO}" for p in AS_CODES.values()))


__all__ = ["CaisoE2Model", "CaisoE2Source", "FORECAST_PRODUCT", "SLRS_PRODUCT", "model"]
