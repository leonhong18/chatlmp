"""Two synthetic markets for the `markets.*` ops and the Markets view (no market's real data):

- **`fx_full`** (`fx_mkt_full`): PJM's component schema from `schemas.pjm()` (energy, loss, congestion; a weighted
  hub), two operating days of hourly prices and binding constraints, a penalty class whose band price one shadow
  price equals, a spinning-reserve requirement with dated parameters, a node registry with coordinates, terms codes
  for what each op reads (`MarketData.terms`: the files a user downloads, and a registry under its own terms), and an
  E2 hour model with its result store.
- **`fx_bare`** (`fx_mkt_bare`): a market definition with no data at all, so every data op refuses with the reason.

Files the tests write (the hour model's engine file, the result store, an archive) go under `$FX_MARKETS_ROOT`, else
`sandbox/pytest/fixture-markets` in the repository.
"""
from __future__ import annotations

import datetime as dt
import os
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path

import numpy as np

from chatlmp_markets.data import MarketData
from chatlmp_markets.model import PenaltyClass, Product, Requirement, Rung

import schemas
from toy_hours import ToyModel, setup

HERE = Path(__file__).resolve().parent
STATIC = HERE / "markets_full"
DAYS = (dt.date(2026, 1, 5), dt.date(2026, 1, 6))


def root() -> Path:
    v = os.environ.get("FX_MARKETS_ROOT", "").strip()
    return Path(v) if v else HERE.parents[1] / "sandbox" / "pytest" / "fixture-markets"


@lru_cache(maxsize=1)
def case() -> schemas.Case:
    return schemas.pjm()


def penalty_price() -> float:
    """A shadow price the world has, so the penalty class's band sets exactly one constraint's price that hour."""
    return float(np.max(case().world.mu))


@lru_cache(maxsize=1)
def full_market():
    base = case().market
    e0, e1 = (dict(r.config) for r in base.ladder)
    return replace(
        base, id="fx_full", title="Full synthetic market (PJM schema)",
        products=(Product("spin", "up", 10, True, False),),
        requirements=(Requirement("spin_rto", {"spin"}, "PJM", "min", "reserves.spin.requirement_mw", None),),
        penalty_classes=(PenaltyClass("vrl", ((0.0, penalty_price()),), "pct"),),
        sources=("fx_files", "fx_gated", "fx_inbox"),
        ladder=(Rung("E0", "decomposition residual", "within rounding", config=e0),
                Rung("E1", "held-out congestion and loss residual", "median $0.01, p99 $0.05", config=e1),
                Rung("E2", "copper-plate energy price", "median |Δλ| $1",
                     config={"bars": {"price": {"stat": "median", "le": 1.0, "min_n": 10}}})))


def dated_market():
    """`fx_full` written with interface version 2's forms; its penalty price is a parameter key (`DatedData`)."""
    return replace(full_market(), id="fx_dated", title="Dated synthetic market",
                   products=(Product("spin", "up", None, True, False),),
                   requirements=(Requirement("spin_rto", {"spin"}, "PJM", "min", "key:reserves.spin.requirement_mw", None),
                                 Requirement("spin_rule", {"spin"}, "PJM", "min", "builder:fx_spin", None)),
                   penalty_classes=(PenaltyClass("vrl", (), "pct", band_keys=((0.0, "penalty.vrl.price"),)),))


DATED_SINCE = dt.date(2025, 5, 1)  # the first day `dated_market_on` describes, as IESO's renewed market


def dated_market_on(day: dt.date):
    """From the second day the penalty class has another name, so a test can see which definition an op read. A day
    before `DATED_SINCE` is outside the definition: it raises the registry's refusal, as IESO does before its renewed
    market."""
    if day < DATED_SINCE:
        from chatlmp_markets.registry import NotDefinedOn

        raise NotDefinedOn(f"{day} is before the market design this definition describes", since=DATED_SINCE)
    m = dated_market()
    if day < DAYS[1]:
        return m
    return replace(m, penalty_classes=tuple(replace(c, id="vrl_new") for c in m.penalty_classes))


def bare_market():
    from samples import nyiso_like

    return nyiso_like(id="fx_bare", title="Bare synthetic market (no data)")


# ---- terms codes (MarketData.terms) ----------------------------------------------------------------------------------
FILES_CODE = "fx-user-files:allowed.attribution.allowed@2026-11-01"  # the files a user downloads for fx_full
REGISTRY_CODE = "fx-registry:allowed.attribution.allowed@2026-11-01"  # its node registry, under terms of its own


def terms_of(what: str, sources=()) -> list[str]:
    """fx_full's codes: the node registry's for `nodes`, the files' for every other read, both for `data`."""
    if what == "nodes":
        return [REGISTRY_CODE]
    return [FILES_CODE, REGISTRY_CODE] if what == "data" else [FILES_CODE]


# ---- the hour model --------------------------------------------------------------------------------------------------
@dataclass
class FxModel(ToyModel):
    """The toy hour model with a published price beside each re-cleared one (E2's error is their difference)."""

    def run_hours(self, variant, day, hours):
        return [{**r, "published": r["price"] - 0.25} for r in super().run_hours(variant, day, hours)]


# ---- the data ----------------------------------------------------------------------------------------------------
def _split(df, col: str):
    ivs = case().world.intervals
    return {DAYS[0]: df[df[col].isin(ivs[:24])], DAYS[1]: df[df[col].isin(ivs[24:])]}


class FullData(MarketData):
    def params_dir(self):
        return STATIC / "params"

    def terms(self, what="data", sources=()):
        return terms_of(what, sources)

    def archive(self):
        a = root() / "archive"
        return a if a.is_dir() else None

    def price_days(self):
        return DAYS

    def prices(self, day, source=None):
        if source not in (None, case().source):
            return None
        return _split(case().frame, "interval_end").get(day)

    def constraints(self, day):
        return _split(case().constraints, "interval_end").get(day)

    def aggregates(self, day):
        return list(case().aggregates)

    def nodes_dir(self):
        return STATIC / "nodes"

    def hour_model(self):
        folder = root() / "model"
        if not (folder / "engine.py").is_file():
            setup(folder)
        return FxModel(str(folder), day_list=DAYS, market="fx_full")

    def results_root(self):
        return root() / "results"

    def scored(self, rung):
        return {"price": ("price", "published")} if rung == "E2" else None

    def mitigation_cases(self):
        from chatlmp_markets.clearing import AreaSpec, Curve, Node, Offer, Problem
        from chatlmp_markets.clearing.mitigation import ConductImpact, Threshold, WhatIfCase

        def world(load):
            p = Problem()
            p.add_area(AreaSpec("sys"))
            p.add_node(Node("n", "sys", load=load))
            p.add_offer(Offer("C", "n", Curve.blocks([(100.0, 20.0)])))
            p.add_offer(Offer("A", "n", Curve.blocks([(50.0, 150.0)])))
            return p

        step = ConductImpact({"bca": Threshold(pct=3.0, adder=100.0)}, {"bca": Threshold(pct=2.0, adder=100.0)},
                             {"A": "bca"}, {"A": 30.0}, "own_node")
        return {"peak": WhatIfCase("peak", "A at the margin", step, world(120.0)),
                "offpeak": WhatIfCase("offpeak", "A not needed", step, world(90.0))}

    def vintage(self, what, day=None):
        return {"what": what, "day": day.isoformat() if day else None, "fixture": "schemas.pjm(seed=12)"}


class DatedData(FullData):
    """`FullData`, with parameters written under the fixture root: the shared requirement rows and the penalty price
    the world's shadow price equals, in force from `FX_DATED_FROM` (default: before the price days) up to
    `FX_DATED_UNTIL` (default: open); with `FX_PARAMS_NOTICE`, the table carries that text as its `notice:` header."""

    def params_dir(self):
        folder = root() / "dated-params"
        folder.mkdir(parents=True, exist_ok=True)
        lines = (STATIC / "params" / "reserves.csv").read_text().splitlines()
        rows = [x for x in lines if not x.startswith("penalty.")]
        since = os.environ.get("FX_DATED_FROM", "2025-01-01")
        until = os.environ.get("FX_DATED_UNTIL", "")
        rows.append(f"penalty.vrl.price,{penalty_price()},$/MW,{since},{until},Synthetic manual,v1,§2.4,"
                    "https://example.org/manual,medium,synthetic fixture")
        notice = os.environ.get("FX_PARAMS_NOTICE")  # a `notice:` header cell, as a table quoting a rights holder has
        if notice:  # quoted, as a spreadsheet writes a cell holding commas
            cell = f"notice: {notice}".replace('"', '""')
            rows[0] = f'{rows[0]},"{cell}"'
        (folder / "reserves.csv").write_text("\n".join(rows) + "\n")
        return folder
