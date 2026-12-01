"""Synthetic markets for the pass-or-fail checks of the `markets.*` ops (`tests/test_verdicts.py`): each one is
`fx_full` (markets_world.py) with one thing changed, so a check that cannot fail shows. No market's real data.

- **`fx_vquiet`**: PJM's schema over two days. On the first no constraint binds and no price carries congestion. On
  the second constraints bind only in hours E1's fixed hold-out never picks (every fourth interval from the fourth),
  and the published congestion in those hours is noise no shift factor explains, so a fit can only be tested on the
  binding hours.
- **`fx_vcut`**: the first day's price file is cut to its first row.
- **`fx_vflaky`**: the second day's prices fail in the provider.
- **`fx_vnobar`**: an E2 rung with no bar, an hour model off by 100 in every hour, and on the second day a commitment
  that stopped at its time limit in some hours.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from functools import lru_cache

import numpy as np

import schemas
from chatlmp_markets.model import Rung
from markets_world import DAYS, FullData, FxModel, full_market, root
from toy_hours import setup

TIME_LIMITED = (3, 4, 5)  # fx_vnobar: the hours whose commitment stopped at its time limit


# ---- fx_vquiet -------------------------------------------------------------------------------------------------------
@lru_cache(maxsize=1)
def quiet_case() -> schemas.Case:
    w = schemas.world(seed=21)
    rng = np.random.default_rng(21)
    T = len(w.intervals)
    mu = w.mu.copy()
    mu[:24] = 0.0                                   # day one: nothing binds
    for t in range(24, T):
        if (t - 24) % 4 == 3:                       # day two: the fixed hold-out's hours never bind
            mu[t] = 0.0
    w.mu = mu
    binding = mu.any(axis=1)
    noise = np.round(rng.uniform(-40, 40, (T, len(w.locations))), 2)
    noise[:, 0] = 0.0                               # the reference location
    cong = np.where(binding[:, None], noise, 0.0)  # what no shift factor explains
    E, L = w.energy(), w.loss()
    s = "da_hrl_lmps"
    cols = {"system_energy_price_da": E, "marginal_loss_price_da": L, "congestion_price_da": cong,
            "total_lmp_da": E + L + cong}
    m = schemas.pjm().market
    return schemas.Case("pjm-quiet", m, s, schemas._frame(w, cols), schemas._constraints(w), w)


def quiet_market():
    return replace(full_market(), id="fx_vquiet", title="Synthetic market: a quiet day and congestion off the hold-out",
                   ladder=tuple(r for r in full_market().ladder if r.id in ("E0", "E1")))


class QuietData(FullData):
    def _split(self, df):
        ivs = quiet_case().world.intervals
        return {DAYS[0]: df[df["interval_end"].isin(ivs[:24])], DAYS[1]: df[df["interval_end"].isin(ivs[24:])]}

    def prices(self, day, source=None):
        return self._split(quiet_case().frame).get(day)

    def constraints(self, day):
        return self._split(quiet_case().constraints).get(day)

    def aggregates(self, day):
        return []

    def hour_model(self):
        return None


# ---- fx_vcut and fx_vflaky -------------------------------------------------------------------------------------------
def cut_market():
    return replace(full_market(), id="fx_vcut", title="Synthetic market: a price file cut to one row")


class CutData(FullData):
    def prices(self, day, source=None):
        got = super().prices(day, source)
        return got.head(1) if got is not None and day == DAYS[0] else got


def flaky_market():
    return replace(full_market(), id="fx_vflaky", title="Synthetic market: one day's prices fail in the provider")


class FlakyData(FullData):
    def prices(self, day, source=None):
        if day == DAYS[1]:
            raise RuntimeError("the provider could not read the file")
        return super().prices(day, source)


# ---- fx_vnobar -------------------------------------------------------------------------------------------------------
def nobar_market():
    m = full_market()
    ladder = tuple(Rung(r.id, r.metric, r.bar, config={**r.config, "bars": {}}) if r.id == "E2" else r for r in m.ladder)
    return replace(m, id="fx_vnobar", title="Synthetic market: an E2 rung with no bar", ladder=ladder)


@dataclass
class FarModel(FxModel):
    """Off by 100 in every hour; on the second day its commitment stopped at the time limit in `TIME_LIMITED` hours."""

    def run_hours(self, variant, day, hours):
        rows = super().run_hours(variant, day, hours)
        stopped = TIME_LIMITED if day == DAYS[1] else ()
        return [{**r, "published": r["price"] - 100.0, "solve_status": "Optimal",
                 "commitment_status": "Time limit reached" if r["hour"] in stopped else "Optimal"} for r in rows]


class NobarData(FullData):
    def hour_model(self):
        folder = root() / "vnobar-model"
        if not (folder / "engine.py").is_file():
            setup(folder)
        return FarModel(str(folder), day_list=DAYS, market="fx_vnobar")

    def results_root(self):
        return root() / "vnobar-results"


__all__ = ["CutData", "FlakyData", "NobarData", "QuietData", "TIME_LIMITED", "cut_market", "flaky_market", "nobar_market",
           "quiet_case", "quiet_market"]
