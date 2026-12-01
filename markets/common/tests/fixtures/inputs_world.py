"""Synthetic worlds with one input missing, for the shared rule that a missing or unreadable input is never scored as
if it were zero or present (tests/test_missing_inputs.py). Invented data only.

- **`fx_holes`** (`fx_mkt_holes`): `fx_full` (markets_world.py, PJM's schema with the weighted WESTERN HUB). `FX_HOLES`
  names what is missing from its prices: `hub` (the hub's rows), `member` (the hub's heaviest member, N02, with the hub's
  published price rewritten to the average of the members left, so a renormalised recompute would match it).
- **`fx_holes_masked`** (`fx_mkt_holes_masked`): the masked case (masked_world.py) with no attribution, so both areas
  are one fit group, and area S's generation, demand, net interchange and capacity unpublished in hour 14.
"""
from __future__ import annotations

import math
import os
from dataclasses import replace

import pandas as pd

import markets_world as MW
import masked_world as W
from chatlmp_markets.backcast.e2 import E2Model
from chatlmp_markets.model import Area, Market, Reference, Rung

HUB = "WESTERN HUB"
DROPPED = "N02"


def _holes(var: str) -> set[str]:
    return {x.strip() for x in os.environ.get(var, "").split(",") if x.strip()}


# ---- E0: an aggregate or a member missing from the prices -----------------------------------------------------------
def holes_market() -> Market:
    return replace(MW.full_market(), id="fx_holes", title="Full synthetic market with holes")


def _member_dropped(f: pd.DataFrame) -> pd.DataFrame:
    """N02's rows gone, and the hub published as the weighted average of the members left: the mistake a recompute
    renormalised over the members present cannot see."""
    hub = next(a for a in MW.case().aggregates if a.id == HUB)
    left = {m: w for m, w in hub.members.items() if m != DROPPED}
    cols = [c for c in f.columns if c not in ("interval_end", "location")]
    out = f[f.location != DROPPED].copy()
    members = out[out.location.isin(list(left))]
    for c in cols:
        piv = members.pivot_table(index="interval_end", columns="location", values=c, aggfunc="first")
        value = sum(piv[m] * w for m, w in left.items()) / sum(left.values())
        rows = out.location == HUB
        out.loc[rows, c] = out.loc[rows, "interval_end"].map(value.round(2)).to_numpy(float)
    return out


class HolesData(MW.FullData):
    def vintage(self, what, day=None):
        return {**super().vintage(what, day), "holes": sorted(_holes("FX_HOLES"))}  # another file: another run

    def prices(self, day, source=None):
        f = super().prices(day, source)
        if f is None:
            return f
        holes = _holes("FX_HOLES")
        if "hub" in holes:
            f = f[f.location != HUB]
        if "member" in holes:
            f = _member_dropped(f)
        return f


# ---- E2: a group member's aggregates unpublished for one hour --------------------------------------------------------
TARGET_HOUR = 14


class TargetHoleSource(W.MaskedSource):
    """Area S publishes nothing for hour 14, so the fit group {N, S} has no generation target that hour."""

    market = "fx_holes_masked"

    def aggregates(self, day):
        pub = super().aggregates(day).copy()
        hole = (pub.hour == TARGET_HOUR) & (pub.area == "S")
        for c in ("capacity_available", "generation", "net_interchange", "demand"):
            pub.loc[hole, c] = math.nan
        return pub


def target_hole_case():
    return W.masked_case(attribution="none")


def holes_masked_market() -> Market:
    ref = Reference("bus", bus="R")
    return Market(id="fx_holes_masked", title="Masked synthetic market with a hole", display_tz="UTC",
                  areas=tuple(Area(a, "east", ref, ref, "energy") for a in ("N", "S")),
                  ladder=(Rung("E2", "copper-plate energy price", "median |Δλ| $2",
                               config={"bars": {"lambda:*": {"stat": "median", "le": 1e9, "min_n": 1}}}),))


class HolesMaskedData(W._Data):
    mid = "fx_holes_masked"

    def hour_model(self):
        return E2Model(TargetHoleSource(target_hole_case()))
