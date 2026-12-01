"""Rung E2 for SPP: the two-area copper plate on masked offers, with commitment inferred against the published
aggregates (shared method `chatlmp_markets.backcast.e2`).

- **Offers** (`spp.da-energy-offers`). Each `1_` code becomes `MaskedOffer`s (several curves in one hour are separate keys,
  by `seq`). A code carries nothing but its curve: no unit, location, area or limits, so `MaskedOffer.area` stays None and
  nothing here ever names what sits behind a code (a masked offer is never attributed to a unit, company or location). `0_`
  codes are bids; the demand the plate clears is the published per-BAA cleared total.
- **Virtual supply.** SPP's `1_` rows do not say which are virtual, so every `1_` row is treated as supply. The aggregate
  fitted and scored as `generation` is therefore the published cleared supply: Generation + Cleared DR + Cleared Virtual
  Offer. The same reason makes `capacity_available` read high against a stack of resources alone.
- **Areas.** Two balancing areas, two MECs: a `placement` is required so unattributed supply splits by the public fleet's
  area shares (`spp-fleet.csv`). With no placement the shared method would pool the areas into one price, which SPP
  must never do, so `days()` skips days without a fleet and `placement` refuses a fleet that misses an area.
- **Published aggregates** (`spp.da-market-clearing`): `capacity_available`, cleared supply, `net_interchange` (`NSI`, read
  as a net export: check against generation minus demand on the first recorded day), plate demand, and cleared reserve MW
  per product; `SMP` is the published `MEC`, kept for scoring only (it is never fitted).
- **Reserves.** The masked OR files publish prices without MW, so each product's published cleared MW is withheld
  from energy at no cost per area and no MCP is scored (the shared rung's rule); requirements are hard, so a day whose
  cleared reserves exceed the committed headroom reports a failed solve and no price for that hour.
- **Hour classes** come from published facts only: binding constraints and whether any was VRL-priced. Without the
  day's DA binding-constraint file every hour is a missing input (never uncongested), and it and the M2M list are in
  `inputs_key`, so a filed or corrected one re-clears the stored hours.
- **Missing inputs** are never read as 0 (`hour()`): a clearing row, a blank demand, NSI or reserve cell, or a DC-tie
  hour that is absent, lacks one tie row or repeats one with other MW is named in `E2Hour.missing`, and the shared rung
  leaves that hour uncleared with a reason. The plate's demand and fixed interchange are the published row's, so its
  cleared generation is an identity of them: `SppE2Model.balance_metrics` names it, so `markets.backcast` (and
  `run.scoreboard`) score it as `balance:generation:<area>`.
- **The stamp** is the shared one (`chatlmp_markets.backcast.e2`, "The stamp"): every module an hour reaches by import
  and the package's `params/*.csv`, so `engine_sources()` lists nothing by hand.
"""
from __future__ import annotations

import datetime as dt
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from chatlmp_markets.backcast import E2Hour, E2Model, MaskedDay, MaskedError, MaskedOffer, FleetUnit, place_fleet
from chatlmp_markets.backcast import content_hash
from chatlmp_markets.backcast.masked import Placement
from chatlmp_markets.clearing import AreaSpec, Curve
from chatlmp_markets.clearing.problem import links_from_market
from chatlmp_markets.clearing.reserves import ReserveRequirement
from chatlmp_markets.data import unread
from chatlmp_markets.params import MissingParam

from .. import tables
from ..data import _read as RD
from ..data import interchange as I
from ..data import offers as O
from ..market import on
from chatlmp.agent import testhooks

from .data import SppData, checked as parsed

AREAS = ("SWPP", "SWPW")
PRODUCTS = ("regup", "regdn", "ramp_up", "ramp_dn", "uncertainty", "spin", "supp")
MC_COLUMN = {"regup": "regup", "regdn": "regdn", "ramp_up": "rampup", "ramp_dn": "rampdn", "uncertainty": "uncup",
             "spin": "spin", "supp": "supp"}
ENERGY = "spp.da-energy-offers"
CLEARING = "spp.da-market-clearing"
TIES = "spp.dc-tie-da"
CONSTRAINTS = "spp.da-bc"
M2M_LIST = "spp.m2m-flowgates"
FLEET = "spp-fleet.csv"
DEMAND_COLUMNS = ("cleared_fixed_demand_bid", "cleared_demand_bid", "cleared_virtual_bid")  # the plate's demand per area
SUPPLY_COLUMNS = ("generation", "cleared_dr", "cleared_virtual_offer")  # cleared supply, fitted and scored as generation


class SppE2Model(E2Model):
    """The shared E2 model, stating what this rung infers (`markets.backcast` puts it in `provenance.inferred`)."""

    inferred_inputs = ("unit commitment, inferred against the published per-area aggregates (SPP publishes none)",
                       "resource limits, which the masked offers do not carry",
                       "each balancing area's share of the masked supply, from the public fleet's capacity shares (never by code)")

    def balance_metrics(self, variant: str) -> tuple[str, ...]:
        """The plate's demand and fixed interchange are the published row's, so its cleared generation is published demand
        plus net interchange whatever the commitment: `markets.backcast` scores it as `balance:generation:<area>`
        under every variant, and `run.scoreboard` names it the same way."""
        return ("generation:*",)


FLEET_COLUMNS = ("id", "source", "capacity_mw", "area", "status")


def read_fleet(path: Path) -> tuple[FleetUnit, ...]:
    """The public fleet (`id, source, capacity_mw, area, status`; `source` is `eia860` or `market_list`). Masked offers are
    never joined to it: it gives only each area's share of operating capacity. A column it does not read, or an id in the
    masked offer code's shape (`nodes.config.MASKED_CODE`), refuses the file (`MaskedError`): either is the first
    step of joining codes to units, so it is never read past in silence."""
    import csv
    import re

    from ..nodes.config import MASKED_CODE

    with path.open(newline="") as f:
        reader = csv.DictReader(f)
        rows = list(reader)
        extra = [c for c in reader.fieldnames or () if c not in FLEET_COLUMNS]
    if extra:
        raise MaskedError(f"{path.name}: column(s) {', '.join(map(repr, extra))} are not the fleet's "
                          f"({', '.join(FLEET_COLUMNS)}): a fleet carries no offer code, so the file is refused")
    coded = [r["id"] for r in rows if re.fullmatch(MASKED_CODE, (r.get("id") or "").strip())]
    if coded:
        raise MaskedError(f"{path.name}: id(s) {', '.join(coded[:3])} have the masked offer code's shape: a fleet row is a "
                          "public unit, never a code, so the file is refused")
    return tuple(FleetUnit(r["id"], r["source"], float(r["capacity_mw"]), r.get("area") or None,
                           status=r.get("status") or "operating") for r in rows)


def _curve(rec: O.EnergyOffer) -> Curve | None:
    """A masked code's curve, or None for one with no usable points."""
    if not rec.points:
        return None
    c = Curve(tuple(rec.points), "slope" if rec.sloped else "block")
    return c if not c.problems() and c.max_mw > 0 else None


class SppE2Source:
    """`chatlmp_markets.backcast.E2Source` for SPP (module docstring). Holds only the archive root, so it pickles."""

    market = "spp"
    areas = AREAS
    products = PRODUCTS

    def __init__(self, root: str | None = None):
        self.root = root
        self._data: SppData | None = None

    def __getstate__(self):
        return {"root": self.root}

    def __setstate__(self, state):
        self.root, self._data = state["root"], None

    @property
    def data(self) -> SppData:
        if self._data is None:
            self._data = SppData(self.root)
        return self._data

    def engine_sources(self) -> Mapping[str, str | Path]:
        """Nothing beyond what the shared stamp derives: every module this rung reaches by import (this package's rules,
        adapters and back-cast) and the package's `params/*.csv` (`chatlmp_markets.backcast.e2`, "The stamp")."""
        return {}

    # -- what a day needs -----------------------------------------------------------------------------------------
    def _paths(self, day: dt.date) -> dict[str, Path | None]:
        """The files a day needs to run at all."""
        f = self.data.files()
        root = self.data.root()
        fleet = root / FLEET if root is not None and (root / FLEET).is_file() else None
        return {"offers": f.at(ENERGY, day), "clearing": f.at(CLEARING, day), "ties": f.at(TIES, day), "fleet": fleet}

    def _optional(self, day: dt.date) -> dict[str, Path | None]:
        """What else a stored hour depends on, keyed (absent as None) so filing or correcting one re-clears the day: the
        day-ahead binding constraints, which set each hour's class (without them `hour()` names every hour a missing
        input, never uncongested), and the M2M flowgate list in force (which constraints are market-to-market, so not
        VRL-priced)."""
        f = self.data.files()
        return {"constraints": f.at(CONSTRAINTS, day), "m2m_list": f.snapshot(M2M_LIST, day)}

    def missing(self, day: dt.date) -> list[str]:
        """Why a day cannot run: which of offers, clearing, DC tie flows, fleet are absent, or that the market refuses."""
        out = [k for k, p in self._paths(day).items() if p is None]
        try:
            on(day)
        except MissingParam as e:
            out.append(f"market parameters on the day: {e}")
        return out

    def days(self) -> Sequence[dt.date]:
        return [d for d in self.data.files().days(ENERGY) if not self.missing(d)]

    def inputs_key(self, day: dt.date) -> Mapping[str, Any] | None:
        if self.missing(day):
            return None
        files = {**self._paths(day), **self._optional(day)}
        return {"package": {k: (content_hash(p) if p is not None else None) for k, p in files.items()}}

    def hours(self, day: dt.date) -> list[int]:
        return list(range(1, len(RD.day_grid(day, 3600)) + 1))

    def _hour_of(self, day: dt.date) -> dict[dt.datetime, int]:
        return {t: i + 1 for i, t in enumerate(RD.day_grid(day, 3600))}

    # -- the source protocol ---------------------------------------------------------------------------------------
    def masked(self, day: dt.date) -> MaskedDay:
        """The masked stack: curves only, under each code's `(code, seq)` key. Nothing else is attached to a code."""
        hour_of = self._hour_of(day)
        seq: dict[tuple[str, int], int] = {}
        out: list[MaskedOffer] = []
        for rec in parsed(self._paths(day)["offers"], ENERGY, day).records:
            h = hour_of.get(rec.interval_end)
            curve = _curve(rec)
            if rec.side != "offer" or h is None or curve is None:
                continue
            k = seq.get((rec.rcode, h), 0)
            seq[(rec.rcode, h)] = k + 1
            out.append(MaskedOffer(rec.rcode, h, curve, seq=k))
        return MaskedDay(day, tuple(self.hours(day)), tuple(out))

    def placement(self, day: dt.date) -> Placement:
        """Each area's share of public operating capacity; refuses a fleet that misses an area, so prices never pool."""
        fleet = self._paths(day)["fleet"]
        place = None if fleet is None else place_fleet(read_fleet(fleet), places=AREAS)
        if place is None or set(dict(place.shares)) != set(AREAS):
            raise MaskedError(f"E2 spp {day}: the fleet must place capacity in both balancing areas; a single pooled "
                              "price is never produced for SPP")
        return place

    def _clearing(self, day: dt.date):
        hour_of = self._hour_of(day)
        return {(hour_of[r.interval_end], r.area): r for r in parsed(self._paths(day)["clearing"], CLEARING, day).records
                if r.interval_end in hour_of}

    def _net_ew(self, day: dt.date) -> tuple[dict[int, float], dict[int, str]]:
        """({hour: published East-to-West MW over the West DC Ties}, {hour: why it has none}): the sum of each tie's two
        rows, whose MW is already signed east to west (`data.interchange`), one row per tie, direction and hour
        (`interchange.in_force`). An hour with no row, a missing tie row or a conflicting repeat has no flow, never 0 MW."""
        hour_of = self._hour_of(day)
        kept, bad = I.in_force(parsed(self._paths(day)["ties"], TIES, day).records)
        flows = {hour_of[t]: mw for t, mw in I.net_east_to_west(kept).items() if t in hour_of}
        return flows, {hour_of[t]: why for t, why in bad.items() if t in hour_of}

    @staticmethod
    def _plate_demand(rec) -> float | None:
        """The area's cleared demand (fixed, price-sensitive and virtual bids), or None when a cell is blank: a blank is
        not 0 MW (the published format writes a zero as `0.000`)."""
        vals = [rec.get(c) for c in DEMAND_COLUMNS]
        return None if any(v is None for v in vals) else sum(float(v) for v in vals)

    @staticmethod
    def _cleared_supply(rec) -> float | None:
        """Cleared supply (Generation + Cleared DR + Cleared Virtual Offer), or None when a cell is blank."""
        vals = [rec.get(c) for c in SUPPLY_COLUMNS]
        return None if any(v is None for v in vals) else sum(float(v) for v in vals)

    def aggregates(self, day: dt.date):
        import pandas as pd

        rows = []
        for (h, a), r in sorted(self._clearing(day).items()):
            row: dict[str, Any] = {"hour": h, "area": a, "capacity_available": r.get("capacity_available"),
                                   "generation": self._cleared_supply(r), "net_interchange": r.get("nsi"),
                                   "demand": self._plate_demand(r)}
            for p in PRODUCTS:
                row[f"reserves:{p}"] = r.get(MC_COLUMN[p])
            rows.append(row)
        return pd.DataFrame(rows)

    def hour(self, day: dt.date, hour: int) -> E2Hour:
        """One hour's plate. An input the files do not give is named in `E2Hour.missing` (the hour is then not cleared
        and its row says what it lacks), never read as 0: a clearing row, a blank demand, NSI or reserve cell, or the DC
        tie flow of the hour."""
        testhooks.at("spp.e2.hour")  # a named point for the crash tests (chatlmp.agent.testhooks)
        cell = self._clearing(day)
        lacking: list[str] = [f"clearing row:{a}: the clearing summary has no row for HE{hour:02d}"
                              for a in AREAS if (hour, a) not in cell]
        interval_end = {i + 1: t for i, t in enumerate(RD.day_grid(day, 3600))}[hour]
        market = on(day)
        r = tables.Reader(day)
        cap, floor = r.number("caps.energy_offer.verified_clearing_max"), r.number("caps.energy_offer.floor")
        specs = tuple(AreaSpec(a, price_cap=float(cap), price_floor=float(floor)) for a in AREAS)
        flows, no_flow = self._net_ew(day)
        ew = flows.get(hour)
        if ew is None:
            lacking.append(f"dc ties: {no_flow.get(hour, f'no row for HE{hour:02d}')}")
        out_of = {} if ew is None else {"SWPP": ew, "SWPW": -ew}
        recs = {a: cell[(hour, a)] for a in AREAS if (hour, a) in cell}
        demand: dict[str, float] = {}
        fixed: dict[str, float] = {}
        for a, rec in recs.items():
            d = self._plate_demand(rec)
            if d is None:  # the shared rule's own name for it, so the two never list it twice
                lacking.append(f"demand:{a}")
            else:
                demand[a] = d
            nsi = rec.get("nsi")
            if nsi is None:
                lacking.append(f"net interchange:{a}: NSI is blank")
            elif a in out_of:
                fixed[a] = float(nsi) - out_of[a]  # NSI less the West DC Ties, which clear
            for p in PRODUCTS:
                if rec.get(MC_COLUMN[p]) is None:
                    lacking.append(f"reserves:{p}:{a}: the cleared MW is blank")
        lambdas = {a: rec.smp for a, rec in recs.items() if rec.smp is not None}
        links = tuple(links_from_market(market, tables.table(), interval_end, "CPT")[0])  # SPP's operating day, in its local time
        requirements = tuple(ReserveRequirement(f"{p}.{a.lower()}", frozenset({p}), "min", float(mw), None, frozenset({a}))
                             for p in PRODUCTS for a, rec in recs.items() if (mw := rec.get(MC_COLUMN[p])) and mw > 0)
        cons = unread(self.data.constraints(day))[0]
        if cons is None:  # every hour's class would read uncongested
            lacking.append("binding constraints: no day-ahead binding-constraint file for the day")
        at = cons[cons["interval_end"] == interval_end] if cons is not None and len(cons) else None
        binding = 0 if at is None else int(at["constraint"].nunique())
        priced = False if at is None else bool(at["penalty_priced"].any())
        return E2Hour(hour, interval_end, specs, demand, links=links, fixed=fixed, products=market.products,
                      requirements=requirements, published_lambda=lambdas, binding=binding, penalty_priced=priced,
                      missing=tuple(lacking))


__all__ = ["AREAS", "FLEET", "PRODUCTS", "SppE2Source", "read_fleet"]
