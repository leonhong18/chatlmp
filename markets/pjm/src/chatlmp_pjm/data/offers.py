"""Masked generator offers: `energy_market_offers`.

PJM posts every unit's hourly energy offer four months late, under a **masked unit code** (data-availability page;
`params/data_access.csv`). The record keeps the code exactly as published and nothing else about the unit:
- it is never joined to a unit, plant, pnode or location, and nothing here or downstream may try (the node matcher's
  `guard` refuses masked codes);
- `masked` is always True, so a consumer can refuse it by type.

**The curve.** Up to ten (MW, $/MWh) points, `mw1..mw10` and `bid1..bid10`. Blank points are dropped; the rest must
be non-decreasing in MW (a point out of order is refused). `bid_slope_flag` says whether PJM interpolates between
points (`slope`) or steps (`block`); it is kept as published.

**Time.** Hourly, beginning at `bid_datetime_beginning_*`.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .common import AdapterError, Parsed, flag, number, text
from .dataminer import read_rows, require

TERMS = ("no_load_cost", "cold_start_cost", "inter_start_cost", "hot_start_cost", "max_daily_starts", "min_runtime",
         "max_ecomax", "min_ecomax", "avg_ecomax", "max_ecomin", "min_ecomin", "avg_ecomin")


@dataclass(frozen=True)
class MaskedOffer:
    interval_end: datetime
    seconds: int
    unit_code: str  # masked: never attributed
    slope: bool | None
    points: tuple[tuple[float, float], ...]  # (MW, $/MWh), MW non-decreasing
    terms: tuple[tuple[str, float | None], ...]
    masked: bool = True

    def term(self, name: str) -> float | None:
        return dict(self.terms).get(name)


def parse(src: str | bytes | Path) -> Parsed:
    feed = "energy_market_offers"
    spec, rows, issues = read_rows(src, feed)
    out = []
    seen = {}
    for r in rows:
        w = f"{feed} line {r.line}"
        require(r.cells, ("unit_code",), w)
        pts = []
        for i in range(1, 11):
            m, b = r.get(f"mw{i}").strip(), r.get(f"bid{i}").strip()
            if not m and not b:
                continue
            if not m or not b:
                raise AdapterError(w, f"point {i} has only one of mw{i} and bid{i}")
            pts.append((number(m, f"{w} mw{i}"), number(b, f"{w} bid{i}")))
        for (m0, _), (m1, _) in zip(pts, pts[1:]):
            if m1 < m0:
                raise AdapterError(w, f"offer points are not in MW order ({m0} then {m1})")
        sf = r.get("bid_slope_flag").strip().upper()
        slope = True if sf in ("Y", "TRUE", "SLOPE", "1") else False if sf in ("N", "FALSE", "BLOCK", "0") else None
        if sf and slope is None:
            slope = flag(sf, f"{w} bid_slope_flag")
        rec = MaskedOffer(r.end, r.seconds, text(r.get("unit_code")), slope, tuple(pts),
                          tuple((t, number(r.get(t), f"{w} {t}", blank_ok=True)) for t in TERMS if t in r.cells))
        k = (rec.unit_code, rec.interval_end)
        if k in seen:
            if seen[k] != rec:
                raise AdapterError(w, f"masked unit {rec.unit_code} at {rec.interval_end.isoformat()} appears twice "
                                      "with different offers")
            issues.append(f"{feed} line {r.line}: exact duplicate row dropped")
            continue
        seen[k] = rec
        out.append(rec)
    return Parsed(feed, tuple(out), {"rows": len(rows), "masked": True}, tuple(issues))
