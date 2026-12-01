"""Zone weights are unpublished, so they are fitted, and every result of this module is marked inferred.

NYISO's internal zones (MST 17.1.5) are load-weighted averages of load-bus LBMPs, component by component. The weights
are not published, and neither are the load buses' prices. `fit_zone` regresses each zone's published components on
the published prices of the generator buses inside it (`generators`, the zone column of the generator list),
non-negatively and summing to one. The residual measures how well generator buses stand in for the load buses; it is
report-only (`ladder`: report-only). Every fit is `provenance="inferred"`.

External zones copy one proxy bus (a published fact) and are not fitted.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
import pandas as pd
from chatlmp_markets.backcast import Aggregate
from scipy.optimize import nnls

PROVENANCE = "inferred"
# `Aggregate.residual` for a fit: wide open, so a miss is reported (status "documented"). A check that cannot fail is
# no verdict, so `backcast.run` keeps the fitted zones out of the E0 check whose reasons are the rung's: it scores
# their recompute in a check of its own, report-only (`ladder`, "No bar that cannot fail").
REPORT_ONLY = 1e9
_SUM_WEIGHT = 1e4  # pulls Σ weights to one in the non-negative fit
COLUMNS = ("lmp", "loss", "congestion")


@dataclass(frozen=True)
class ZoneFit:
    """One zone's fit: members and weights (they sum to one), the held-out residual's stats (mean and max of
    |zone − Σ w·member| over `COLUMNS`), the training size, and `provenance` (always "inferred")."""

    zone: str
    weights: dict[str, float]
    n_train: int
    heldout_mae: float
    heldout_max: float
    provenance: str = PROVENANCE

    def aggregate(self) -> Aggregate:
        return Aggregate(self.zone, self.weights, residual=REPORT_ONLY,
                         reason=f"inferred: load-bus weights unpublished, fitted on generator buses (held-out MAE "
                                f"{self.heldout_mae:.4f}, max {self.heldout_max:.4f})")


def fit_zone(zone: pd.DataFrame, members: pd.DataFrame, holdout_every: int = 4) -> ZoneFit | None:
    """Fit one zone. `zone` is indexed by interval with `COLUMNS`; `members` likewise with columns (member, col). Every
    `holdout_every`-th interval is held out. None when there are fewer than two usable intervals or no members."""
    names = sorted({m for m, _ in members.columns})
    idx = zone.index.intersection(members.index)
    if len(idx) < 2 or not names:
        return None
    y = zone.loc[idx]
    x = members.loc[idx]
    rows = np.arange(len(idx))
    train = rows % holdout_every != holdout_every - 1
    held = ~train if (~train).any() else train

    def stack(mask):
        b = np.concatenate([y[c].to_numpy(float)[mask] for c in COLUMNS])
        a = np.column_stack([np.concatenate([x[(m, c)].to_numpy(float)[mask] for c in COLUMNS]) for m in names])
        return np.nan_to_num(a), np.nan_to_num(b)

    A, b = stack(train)
    w, _ = nnls(np.vstack([A, np.full(len(names), _SUM_WEIGHT)]), np.append(b, _SUM_WEIGHT))
    if w.sum() > 0:
        w = w / w.sum()
    Ah, bh = stack(held)
    res = np.abs(Ah @ w - bh)
    weights = {n: float(v) for n, v in zip(names, w) if v > 1e-9}
    return ZoneFit(str(zone.attrs.get("zone", "")), weights, int(train.sum()), float(res.mean()), float(res.max()))


def fit_zones(frame: pd.DataFrame, zones: Sequence[str], zone_of: dict[str, str]) -> dict[str, ZoneFit]:
    """Fit every zone in `zones`. `frame` has `interval_end`, `location`, `lmp`, `loss`, `congestion` (canonical sign)
    for the zones and generator buses; `zone_of` maps generator buses to their zone. Zones with no member or too few
    intervals are left out (`dict` has no entry)."""
    piv = frame.pivot_table(index="interval_end", columns="location", values=list(COLUMNS), aggfunc="first")
    out = {}
    for z in zones:
        if ("lmp", z) not in piv.columns:
            continue
        names = [g for g, zn in zone_of.items() if zn == z and ("lmp", g) in piv.columns]
        if not names:
            continue
        y = pd.DataFrame({c: piv[(c, z)] for c in COLUMNS})
        x = pd.DataFrame({(g, c): piv[(c, g)] for g in names for c in COLUMNS})
        x.columns = pd.MultiIndex.from_tuples(x.columns)
        keep = y.notna().all(axis=1) & x.notna().all(axis=1)
        y.attrs["zone"] = z
        fit = fit_zone(y[keep].copy(), x[keep], 4)
        if fit is not None:
            out[z] = ZoneFit(z, fit.weights, fit.n_train, fit.heldout_mae, fit.heldout_max)
    return out
