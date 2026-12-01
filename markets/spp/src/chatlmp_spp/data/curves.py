"""Scarcity demand curves per balancing area (products `spp.curve-or`, `spp.curve-regup`, `spp.curve-regdn`,
`spp.curve-uncup`, `spp.curve-ramp`).

- **OR**: `LocalOperatingHourEnd, GMTOperatingHourEnd, BAA, BreakPointMW1, Price1, ..., BreakPointMW3, Price3`.
- **REGUP, UNCUP** (and REGDN, assumed alike): `..., BAA, RequirementMW, Factor1, BreakPointMW1, Price1, ...` with up to
  six points; the factor is the share of the requirement at that breakpoint.
- **Ramp**: one row per point, `Effective Time, Termination Time, Product (RAMPUP or RAMPDN), Period Number,
  Breakpoint MW, Price, BAA`; the times are GMT and bound the curve's period. Points are grouped into one curve per
  (product, area, period); a point equal to one already in its curve is a `duplicate` issue and is left out.

A curve's points are (MW short of the requirement, $/MW) in file order, which is breakpoint order; the curve builders
in `rules.demand_curves` turn them into the market's curves.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

from ._read import (FormatError, Issue, Parsed, area, first_of_repeats, gmt, num, read_table, req, series_issues, text,
                    timed)

PRODUCTS = {"spp.curve-or": "or", "spp.curve-regup": "regup", "spp.curve-regdn": "regdn",
            "spp.curve-uncup": "uncertainty", "spp.curve-ramp": "ramp"}
MAX_POINTS = 10
RAMP_PRODUCTS = {"RAMPUP": "ramp_up", "RAMPDN": "ramp_dn"}


@dataclass(frozen=True, slots=True)
class Curve:
    """A demand curve in force over [start, end): for hourly files the hour ending at `end`."""

    start: datetime
    end: datetime
    product: str
    area: str
    points: tuple[tuple[float, float], ...]  # (breakpoint MW, price)
    factors: tuple[float | None, ...] = ()
    requirement_mw: float | None = None
    period: int | None = None


def _hourly(t, product, day, issues) -> list[Curve]:
    from datetime import timedelta
    cb = t.col("BAA")
    creq = t.col("RequirementMW") if t.has("RequirementMW") else None
    pts = []
    for i in range(1, MAX_POINTS + 1):
        if t.has(f"BreakPointMW{i}"):
            pts.append((t.col(f"BreakPointMW{i}"), t.col(f"Price{i}"),
                        t.col(f"Factor{i}") if t.has(f"Factor{i}") else None, i))
    if not pts:
        raise FormatError(f"{t.name}: no BreakPointMW columns")
    out, keyed = [], []
    for ln, end, cells in timed(t, ["GMTOperatingHourEnd"], ["LocalOperatingHourEnd"], issues,
                                key=lambda c: text(c[cb])):
        a = area(cells[cb], t.name, ln)
        points, factors = [], []
        for cm, cp, cf, i in pts:
            mw, pr = num(cells[cm], t.name, ln), num(cells[cp], t.name, ln)
            if mw is None and pr is None:
                continue
            if mw is None or pr is None:
                issues.append(Issue("half_point", f"point {i} has only one of MW and price", ln, a))
                continue
            points.append((mw, pr))
            factors.append(num(cells[cf], t.name, ln) if cf is not None else None)
        if any(b[0] < a_[0] for a_, b in zip(points, points[1:])):
            issues.append(Issue("unordered", "breakpoints decrease", ln, a))
        out.append(Curve(end - timedelta(hours=1), end, product, a, tuple(points),
                         tuple(factors) if creq is not None else (),
                         num(cells[creq], t.name, ln) if creq is not None else None))
        keyed.append((a, end, ln))
    issues.extend(series_issues(keyed, 3600, day))
    return out


def _ramp(t, issues) -> list[Curve]:
    cs, ce, cp, cn, cm, cpr, cb = (t.col(c) for c in ("Effective Time", "Termination Time", "Product",
                                                      "Period Number", "Breakpoint MW", "Price", "BAA"))
    groups: dict[tuple, list] = {}
    for ln, cells in t.rows():
        prod = text(cells[cp]).upper()
        if prod not in RAMP_PRODUCTS:
            raise FormatError(f"{t.name}: line {ln}: product {prod!r} is not RAMPUP or RAMPDN")
        try:
            start, end = gmt(cells[cs]), gmt(cells[ce])
        except FormatError as e:
            raise FormatError(f"{t.name}: line {ln}: {e}") from None
        if end <= start:
            raise FormatError(f"{t.name}: line {ln}: termination {end} is not after effective {start}")
        period = int(req(cells[cn], t.name, ln))
        k = (RAMP_PRODUCTS[prod], area(cells[cb], t.name, ln), period, start, end)
        groups.setdefault(k, []).append((ln, (req(cells[cm], t.name, ln), req(cells[cpr], t.name, ln))))
    # A point equal to one already in its curve is named and left out: kept, it would add a step to the curve.
    return [Curve(s, e, p, a, tuple(first_of_repeats(pts, issues, label=lambda _pt, a=a: a)), period=n)
            for (p, a, n, s, e), pts in groups.items()]


def parse(source, product: str, *, day: date | None = None, name: str = "", version: str | None = None
          ) -> Parsed[Curve]:
    if product not in PRODUCTS:
        raise FormatError(f"{product!r} is not a demand-curve product ({', '.join(PRODUCTS)})")
    issues: list[Issue] = []
    if product == "spp.curve-ramp":
        t = read_table(source, ["Effective Time", "Termination Time", "Product", "Breakpoint MW"], name=name)
        recs = _ramp(t, issues)
    else:
        t = read_table(source, ["GMTOperatingHourEnd", "BAA", "BreakPointMW1"], name=name)
        recs = _hourly(t, PRODUCTS[product], day, issues)
    if not recs and not any(i.kind == "empty" for i in issues):
        issues.append(Issue("empty", "no rows"))
    return Parsed(product, tuple(recs), tuple(issues), t.name, day, version)
