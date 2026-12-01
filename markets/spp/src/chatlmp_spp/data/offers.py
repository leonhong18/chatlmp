"""Masked offers and bids, released 90 days after the operating day (products `spp.da-energy-offers`,
`spp.rtbm-energy-offers`, `spp.da-or-offers`, `spp.rtbm-or-offers`).

- **Energy**: `CPTHourEnd, GMTHourEnd` (RT: `CPTINTVEND, GMTINTVEND`), `RCode`, `MW1, Price1, ..., MW10, Price10`, and
  in DA `Use_Bid_Slope` (1: the curve is sloped between points; 0: blocks).
- **Operating reserves**: `CPTHourEnd, GMTHourEnd, RCode, ASProduct, Price`; empty product and price cells occur.

An `RCode` is a **masked** code. A `1_` prefix marks an offer (a resource or a virtual offer), `0_` a bid (demand or
a virtual bid). The files carry no location, unit, company, area, limits, start-up costs, commitment or awards.
**Never infer what sits behind a code**: records keep the code as an opaque label and `side`, nothing
else. An RTBM file can carry rows with one MW and no price at all: that is a shape of the file, kept as `mw_only`, and
what such a row means is not stated by the file. Any other point with an MW but no price (or a price but no MW) is a `half_point` issue and is dropped.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

from ._read import FormatError, Issue, Parsed, num, read_table, series_issues, text, timed

PRODUCTS = {"spp.da-energy-offers": ("da", "energy", 3600), "spp.rtbm-energy-offers": ("rt", "energy", 300),
            "spp.da-or-offers": ("da", "reserve", 3600), "spp.rtbm-or-offers": ("rt", "reserve", 3600)}
POINTS = 10
_GMT = ["GMTHourEnd", "GMTINTVEND"]
_LOCAL = ["CPTHourEnd", "CPTINTVEND"]


@dataclass(frozen=True, slots=True)
class EnergyOffer:
    interval_end: datetime
    market: str
    rcode: str  # masked: an opaque label
    side: str  # offer (1_) | bid (0_) | unknown
    points: tuple[tuple[float, float], ...]  # (MW, $/MWh) in file order
    sloped: bool | None = None  # DA only
    mw_only: float | None = None  # RTBM: the row's one MW when it has no price anywhere (`points` is then empty)


@dataclass(frozen=True, slots=True)
class ReserveOffer:
    interval_end: datetime
    market: str
    rcode: str
    product: str  # as published (ASProduct); empty when the file leaves it empty
    price: float | None


def side(rcode: str) -> str:
    return "offer" if rcode.startswith("1_") else "bid" if rcode.startswith("0_") else "unknown"


def parse(source, product: str, *, day: date | None = None, name: str = "", version: str | None = None) -> Parsed:
    if product not in PRODUCTS:
        raise FormatError(f"{product!r} is not an offer product ({', '.join(PRODUCTS)})")
    market, kind, seconds = PRODUCTS[product]
    issues: list[Issue] = []
    recs, keyed = [], []
    if kind == "energy":
        t = read_table(source, ["RCode", "MW1", "Price1"], name=name)
        cr = t.col("RCode")
        pairs = [(t.col(f"MW{i}"), t.col(f"Price{i}")) for i in range(1, POINTS + 1) if t.has(f"MW{i}")]
        cslope = t.col("Use_Bid_Slope") if t.has("Use_Bid_Slope") else None
        for ln, end, cells in timed(t, _GMT, _LOCAL, issues, key=lambda c: text(c[cr])):
            code = text(cells[cr])
            if not code:
                raise FormatError(f"{t.name}: line {ln}: empty RCode")
            pts = []
            filled = [(i, num(cells[cm], t.name, ln), num(cells[cp], t.name, ln)) for i, (cm, cp) in enumerate(pairs, 1)]
            filled = [f for f in filled if f[1] is not None or f[2] is not None]
            alone = filled[0][1] if len(filled) == 1 and filled[0][0] == 1 and filled[0][2] is None else None
            for i, mw, pr in filled if alone is None else ():
                if mw is None or pr is None:
                    issues.append(Issue("half_point", f"point {i} has only one of MW and price", ln, code))
                    continue
                pts.append((mw, pr))
            sl = None
            if cslope is not None and text(cells[cslope]):
                v = text(cells[cslope])
                if v not in ("0", "1"):
                    raise FormatError(f"{t.name}: line {ln}: Use_Bid_Slope {v!r} is not 0 or 1")
                sl = v == "1"
            recs.append(EnergyOffer(end, market, code, side(code), tuple(pts), sl, alone))
            keyed.append((f"{code}#{ln}", end, ln))
    else:
        t = read_table(source, ["RCode", "ASProduct", "Price"], name=name)
        cr, ca, cp = t.col("RCode"), t.col("ASProduct"), t.col("Price")
        for ln, end, cells in timed(t, _GMT, _LOCAL, issues, key=lambda c: text(c[cr])):
            code = text(cells[cr])
            if not code:
                raise FormatError(f"{t.name}: line {ln}: empty RCode")
            prod = text(cells[ca])
            recs.append(ReserveOffer(end, market, code, prod, num(cells[cp], t.name, ln)))
            keyed.append((f"{code}|{prod}#{ln}", end, ln))
    # One code may carry several curves in one hour (a virtual code masks a settlement location shared by several
    # traders), so repeats are not issues; only stamps off the interval grid are.
    issues.extend(series_issues(keyed, seconds))
    return Parsed(product, tuple(recs), tuple(issues), t.name, day, version)
