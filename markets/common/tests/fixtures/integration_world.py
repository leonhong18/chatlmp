"""Synthetic markets for the shared rules that market packages rely on
(`tests/test_integration_shared.py`). No market's real data.

- **`fx_either`**: `fx_full` (markets_world.py) posting −μ on every binding row, as a market with `shadow_sign` −1
  does, except one constraint whose rows all post the other sign: a row type that posts either sign by design (a
  phase shifter's, say). Those rows carry `either_sign` true unless `FX_EITHER_MARK` is `0`. A
  constraint whose rows all post the other sign is fitted exactly by shift factors of the other sign, so E1 can pass.
- **`fx_congested`**: PJM's schema over two hourly days with 20 distinct binding constraints, more than one day's
  training hours (18 of 24 hold a binding constraint, and every fourth of those is held out) can pin; the prices
  are exact in the world's shift factors. `FX_E1_POOL` sets the E1 rung's `pool_days` (unset: not given), and
  `FX_CONGESTED_DAY2` thins the second day (`two`: only C0 and C1 bind; `quiet`: nothing binds).
"""
from __future__ import annotations

import os
from dataclasses import replace
from functools import lru_cache

import schemas
from markets_world import DAYS, FullData, case, full_market
from chatlmp_markets.model import Rung


def odd_constraint() -> str:
    """The constraint whose rows post the other sign."""
    return str(case().world.keys[0])


@lru_cache(maxsize=1)
def either_market():
    m = full_market()
    ladder = tuple(replace(r, config={**dict(r.config), "shadow_sign": -1}) if r.id == "E1" else r for r in m.ladder)
    return replace(m, id="fx_either", title="Synthetic market: one row type posts either sign", ladder=ladder)


class EitherData(FullData):
    def constraints(self, day):
        c = super().constraints(day)
        if c is None:
            return None
        odd = c["constraint"].astype(str) == odd_constraint()
        c = c.assign(shadow_price=c["shadow_price"].where(odd, -c["shadow_price"]))
        if os.environ.get("FX_EITHER_MARK", "1") != "0":
            c = c.assign(either_sign=odd)
        return c


# ---- fx_congested ----------------------------------------------------------------------------------------------------
def congested_case() -> schemas.Case:
    """`FX_CONGESTED_DAY2`: `two` keeps only C0 and C1 binding on the second day, `quiet` none (unset: all 20)."""
    return _congested(os.environ.get("FX_CONGESTED_DAY2", "").strip())


@lru_cache(maxsize=4)
def _congested(day2: str) -> schemas.Case:
    w = schemas.world(seed=31, k=20)
    if day2 == "two":
        w.mu[24:, 2:] = 0.0
    elif day2 == "quiet":
        w.mu[24:] = 0.0
    E, L, C = w.energy(), w.loss(), w.congestion()
    cols = {"system_energy_price_da": E, "marginal_loss_price_da": L, "congestion_price_da": C, "total_lmp_da": E + L + C}
    base = schemas.pjm()
    return schemas.Case("pjm-congested", base.market, base.source, schemas._frame(w, cols), schemas._constraints(w), w)


def congested_market():
    m = full_market()
    e0, e1 = (dict(r.config) for r in m.ladder if r.id in ("E0", "E1"))
    pool = os.environ.get("FX_E1_POOL", "").strip()
    if pool:
        e1["pool_days"] = int(pool)
    return replace(m, id="fx_congested", title="Synthetic market: more binding constraints than one day's hours",
                   ladder=(Rung("E0", "decomposition residual", "within rounding", config=e0),
                           Rung("E1", "held-out congestion and loss residual", "median $0.01, p99 $0.05", config=e1)))


class CongestedData(FullData):
    def _days(self, df):
        ivs = congested_case().world.intervals
        return {DAYS[0]: df[df["interval_end"].isin(ivs[:24])], DAYS[1]: df[df["interval_end"].isin(ivs[24:])]}

    def prices(self, day, source=None):
        if source not in (None, congested_case().source):
            return None
        return self._days(congested_case().frame).get(day)

    def constraints(self, day):
        return self._days(congested_case().constraints).get(day)

    def aggregates(self, day):
        return []

    def vintage(self, what, day=None):  # the variant is part of what was read, so a cached result follows it
        return {**super().vintage(what, day), "day2": os.environ.get("FX_CONGESTED_DAY2", "").strip()}
