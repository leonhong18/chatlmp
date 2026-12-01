"""The visibility gap of rung E1 (H14 in docs/sources.md): shadow prices of constraints inside EDAM BAAs are
not all published, so a congestion the published shadow prices do not explain is expected there.

`visibility(report)` reads an `E1Report`: the held-out congestion residual per BAA, and which BAAs of the EDAM area
it flags. A BAA is flagged when its held-out residual exceeds the E1 target and it is not CISO; a flagged BAA is
evidence of a hidden constraint (or of a topology change, which the read-off notes separately), not a model failure.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from chatlmp_markets.backcast import E1Report
from chatlmp_markets.infer import holdout_mask

from ..market import CISO

WHY = ("the published shadow prices do not explain this BAA's held-out congestion: constraints inside EDAM BAAs are "
       "not all published (H14), so a hidden constraint is the likely cause")


@dataclass(frozen=True)
class AreaGap:
    area: str
    n: int
    median: float
    p99: float
    flagged: bool
    why: str = ""


def visibility(report: E1Report, *, target: float = 0.05, holdout_every: int = 4) -> tuple[AreaGap, ...]:
    """The held-out congestion residual per BAA (the worst first), flagging every non-CISO BAA above `target` at the p99."""
    fit = report.fit
    residual = np.asarray(fit.residual, dtype=float)
    train = holdout_mask(residual.shape[0], holdout_every)
    held = residual[~train] if (~train).any() else residual
    areas = report.canonical.drop_duplicates("location").set_index("location")["area"].to_dict()
    out = []
    locs = np.array(fit.locations, dtype=object)
    by_area: dict[str, list[int]] = {}
    for j, loc in enumerate(locs):
        by_area.setdefault(str(areas.get(str(loc), CISO)), []).append(j)
    for a, cols in sorted(by_area.items()):
        v = np.abs(held[:, cols])
        v = v[np.isfinite(v)]
        if not len(v):
            continue
        median, p99 = float(np.median(v)), float(np.percentile(v, 99))
        flagged = a != CISO and p99 > target
        out.append(AreaGap(a, int(len(v)), median, p99, flagged, WHY if flagged else ""))
    return tuple(sorted(out, key=lambda g: -g.p99))


__all__ = ["AreaGap", "visibility"]
