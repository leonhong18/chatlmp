"""Generation by fuel (products `spp.genmix-365`, `spp.genmix-365-swpw`; the annual `GenMix_YYYY.csv` files read the
same way).

- **East history**: `GMTTime, Coal, Diesel Fuel Oil, Hydro, Natural Gas, Nuclear, Solar, Waste Disposal Services,
  Wind` (ISO stamps with `Z`; later years add fuels). One total per fuel.
- **West, and East's newer rolling files**: `GMT MKT Interval, BAA, Coal Market, Coal Self, ..., Other Market, Other
  Self, Load`. Each fuel splits into market-dispatched and self-scheduled MW; `Load` is the area's load.

Records are one per (interval, area, fuel), with `market` and `self` MW where split and `total` always; the load
column becomes the fuel `load`. The 5-minute stamps are read as interval ends (unverified: `UNVERIFIED`).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

from ._read import FormatError, Issue, Parsed, area, norm, num, read_table, series_issues, text, timed

PRODUCTS = ("spp.genmix-365", "spp.genmix-365-swpw", "spp.genmix-annual")


@dataclass(frozen=True, slots=True)
class GenMixRecord:
    interval_end: datetime
    area: str
    fuel: str
    total: float | None
    market: float | None = None
    self_scheduled: float | None = None


def _fuel(h: str) -> str:
    return norm(h).replace(" ", "_")


def parse(source, product: str = "spp.genmix-365", *, day: date | None = None, name: str = "",
          version: str | None = None) -> Parsed[GenMixRecord]:
    if product not in PRODUCTS:
        raise FormatError(f"{product!r} is not a generation-mix product ({', '.join(PRODUCTS)})")
    try:
        t = read_table(source, ["GMTTime"], name=name)
    except FormatError:
        t = read_table(source, ["GMT MKT Interval"], name=name)
    gcol = "GMTTime" if t.has("GMTTime") else "GMT MKT Interval"
    cb = t.col("BAA") if t.has("BAA") else None
    skip = {norm(gcol), "baa"}
    split: dict[str, dict[str, int]] = {}
    plain: list[tuple[str, int]] = []
    for i, h in enumerate(t.header):
        n = norm(h)
        if n in skip:
            continue
        if n.endswith(" market"):
            split.setdefault(_fuel(h[: -len(" market")]), {})["market"] = i
        elif n.endswith(" self"):
            split.setdefault(_fuel(h[: -len(" self")]), {})["self"] = i
        else:
            plain.append((_fuel(h), i))
    if not split and not plain:
        raise FormatError(f"{t.name}: no fuel columns")
    issues: list[Issue] = []
    recs, keyed = [], []
    for ln, end, cells in timed(t, [gcol]):
        a = area(cells[cb], t.name, ln) if cb is not None and text(cells[cb]) else (
            "SWPW" if product.endswith("swpw") else "SWPP")
        for fuel, cs in split.items():
            mk = num(cells[cs["market"]], t.name, ln) if "market" in cs else None
            sf = num(cells[cs["self"]], t.name, ln) if "self" in cs else None
            tot = None if mk is None and sf is None else (mk or 0.0) + (sf or 0.0)
            recs.append(GenMixRecord(end, a, fuel, tot, mk, sf))
        for fuel, i in plain:
            recs.append(GenMixRecord(end, a, fuel, num(cells[i], t.name, ln)))
        keyed.append((a, end, ln))
    issues.extend(series_issues(keyed, 300))
    return Parsed(product, tuple(recs), tuple(issues), t.name, day, version)

