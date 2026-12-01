"""Interchange: tie flows by interface and the West DC ties (products `spp.tie-flows`, `spp.dc-tie-da`,
`spp.dc-tie-rt`).

- **Tie flows** (monthly roll-up, 2014-04 to 2025-09): wide, `GMTTIME, SPP_NSI, SPP_NAI, AECI, AMRN, ..., OTP`, one
  column per interface, one-minute ISO stamps. The interface set changes over the years, so every column after the
  time is an interface. MW as published (SPP's sign: the file does not state it; NSI positive is net export by
  SPP's NSI convention, unverified here).
- **DC ties** (from 2026-04): `DC TIE NAME, HOUR END, MW, SHADOW PRICE, DIRECTION` (DA) and `..., INTERVAL END, ...`
  (RT). The stamps are GMT: a DA file for operating day D starts at D 06:00 in standard time, the end of HE01 CPT.
  Each tie has **two rows per interval, one per `DIRECTION`** (`EW`, `WE`), each with its own shadow price. On the real
  files an `EW` row's MW is zero or positive and a `WE` row's zero or negative, so the MW is already signed east to west:
  a tie's net flow is the sum of its two rows, with no flip. MILES_CITY and STEGALL are the in-market ties.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

from ._read import FormatError, Issue, Parsed, norm, num, read_table, req, series_issues, text, timed

PRODUCTS = {"spp.tie-flows": None, "spp.dc-tie-da": ("da", 3600, "HOUR END"),
            "spp.dc-tie-rt": ("rt", 300, "INTERVAL END")}
DIRECTIONS = {"EW", "WE"}


@dataclass(frozen=True, slots=True)
class TieFlow:
    time: datetime  # the one-minute stamp as published (UTC)
    interface: str
    mw: float | None


@dataclass(frozen=True, slots=True)
class DcTieFlow:
    interval_end: datetime
    market: str
    tie: str
    mw: float
    shadow_price: float | None
    direction: str


def in_force(recs) -> tuple[list[DcTieFlow], dict[datetime, str]]:
    """(rows, {interval end: why it is left out}): one row per tie, direction and interval. A row repeated with the same
    MW and shadow price counts once (the adapter still reports the repeat); an interval where a repeat posts other MW or
    another shadow price, or which lacks a
    tie and direction that `recs` post in other intervals, is left out with the reason, never summed as it stands (a
    repeat would double the tie's flow; a missing row would read as 0 MW)."""
    first: dict[tuple[datetime, str, str], DcTieFlow] = {}
    bad: dict[datetime, str] = {}
    for r in recs:
        k = (r.interval_end, r.tie, r.direction)
        if k in first and (first[k].mw, first[k].shadow_price) != (r.mw, r.shadow_price) and r.interval_end not in bad:
            bad[r.interval_end] = (f"{r.tie} {r.direction} is posted twice with different MW or shadow price "
                                   f"({first[k].mw:g} MW at {first[k].shadow_price}, {r.mw:g} MW at {r.shadow_price})")
        first.setdefault(k, r)
    posted = {(t, d) for (_, t, d) in first}
    have: dict[datetime, set[tuple[str, str]]] = {}
    for (end, t, d) in first:
        have.setdefault(end, set()).add((t, d))
    for end, got in have.items():
        lack = sorted(posted - got)
        if lack and end not in bad:
            bad[end] = "no row for " + ", ".join(f"{t} {d}" for t, d in lack)
    return [r for (end, _, _), r in first.items() if end not in bad], bad


def net_east_to_west(rows) -> dict[datetime, float]:
    """{interval end: net MW east to west} over `in_force` rows: each row's MW is already signed east to west."""
    out: dict[datetime, float] = {}
    for r in rows:
        out[r.interval_end] = out.get(r.interval_end, 0.0) + r.mw
    return out


def parse(source, product: str, *, day: date | None = None, name: str = "", version: str | None = None) -> Parsed:
    if product not in PRODUCTS:
        raise FormatError(f"{product!r} is not an interchange product ({', '.join(PRODUCTS)})")
    issues: list[Issue] = []
    recs, keyed = [], []
    if product == "spp.tie-flows":
        t = read_table(source, ["GMTTIME"], name=name)
        cols = [(i, text(h)) for i, h in enumerate(t.header) if norm(h) != "gmttime"]
        if not cols:
            raise FormatError(f"{t.name}: no interface columns")
        for ln, end, cells in timed(t, ["GMTTIME"]):
            for i, iface in cols:
                recs.append(TieFlow(end, iface, num(cells[i], t.name, ln)))
            keyed.append(("tie-flows", end, ln))
        issues.extend(series_issues(keyed, 60))
        return Parsed(product, tuple(recs), tuple(issues), t.name, day, version)
    market, seconds, tcol = PRODUCTS[product]
    t = read_table(source, ["DC TIE NAME", tcol, "MW", "DIRECTION"], name=name)
    cn, cm, cs, cd = (t.col(c) for c in ("DC TIE NAME", "MW", "SHADOW PRICE", "DIRECTION"))
    for ln, end, cells in timed(t, [tcol]):
        d = text(cells[cd]).upper()
        if d not in DIRECTIONS:
            raise FormatError(f"{t.name}: line {ln}: DIRECTION {cells[cd]!r} is not EW or WE")
        tie = text(cells[cn])
        recs.append(DcTieFlow(end, market, tie, req(cells[cm], t.name, ln), num(cells[cs], t.name, ln), d))
        keyed.append((f"{tie}|{d}", end, ln))
    issues.extend(series_issues(keyed, seconds, day))
    return Parsed(product, tuple(recs), tuple(issues), t.name, day, version)
