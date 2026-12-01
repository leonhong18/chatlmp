"""Load, load forecast, bid load, behind-the-meter solar and fuel mix.

| Product | File | Shape | Stamp | Evidence |
|---|---|---|---|---|
| `isolf` | `<issue day>isolf.csv` | wide: `Time Stamp`, one column per zone (`Capitl` ... `West`), `NYISO` | hour beginning; six or seven days from the issue day (the product is described as a seven-day forecast, and a posted file can hold one day fewer; either is accepted) | file |
| `zonal-bid-load` | `<day>zonalBidLoad.csv` | `Time Stamp, Time Zone, Name, PTID, Energy Bid Load, Bilateral Load, Price Cap Load, Virtual Load, Virtual Supply` | hour beginning | file |
| `rt-load` | `<day>pal.csv` | `Time Stamp, Time Zone, Name, PTID, Load` | an instant (about 5 minutes) | reference client |
| `rt-load-hourly` | `<day>palIntegrated.csv` | `Time Stamp, Time Zone, Name, PTID, Integrated Load` | hour beginning | reference client |
| `btm-da-forecast`, `btm-actual` | `<day>btmdaforecast.csv`, `<day>BTMEstimatedActual.csv` | `Time Stamp, Zone Name, MW Value` | hour beginning | reference client |
| `fuel-mix` | `<day>rtfuelmix.csv` | `Time Stamp, Time Zone, Fuel Category, Gen MW` | an instant (about 5 minutes) | reference client |

The load forecast's zone headers are short forms of the zone names (`Hud Vl`, `N.Y.C.`); `ISOLF_ZONES` maps them to
the posted LBMP zone names. The forecast file is keyed by its issue day (`LoadForecastRecord.issued`): a forecast for
hour h exists in one file per issue day, and every vintage is kept. Virtual supply is posted negative.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

from datetime import timedelta

from chatlmp_markets import timeline as tl

from ._base import (TIME, AdapterError, Issue, Table, cells, day_bounds, find_header, instants, integer, norm, num,
                    parse_name, timed_rows, wall)
from ._base import load as load_raw

ISOLF_HORIZON_DAYS = (6, 7)  # 7 by the product's description; a posted file can hold one day fewer
# NYISO's own zone names (params: aggregates.zone.*.name), used only to read the user's own forecast files.
ISOLF_ZONES = {"capitl": "CAPITL", "centrl": "CENTRL", "dunwod": "DUNWOD", "genese": "GENESE", "hud vl": "HUD VL",
               "longil": "LONGIL", "mhk vl": "MHK VL", "millwd": "MILLWD", "n.y.c.": "N.Y.C.", "north": "NORTH",
               "west": "WEST", "nyiso": "NYISO"}


@dataclass(frozen=True, slots=True)
class LoadForecastRecord:
    issued: date
    interval_end: datetime
    seconds: int
    zone: str  # a posted LBMP zone name, or NYISO for the total
    mw: float


@dataclass(frozen=True, slots=True)
class BidLoadRecord:
    interval_end: datetime
    seconds: int
    zone: str
    ptid: int
    energy_bid_mw: float
    bilateral_mw: float
    price_cap_mw: float
    virtual_load_mw: float
    virtual_supply_mw: float  # posted negative


@dataclass(frozen=True, slots=True)
class LoadRecord:
    interval_end: datetime  # the instant for 5-minute load
    seconds: int
    zone: str
    ptid: int | None
    mw: float


@dataclass(frozen=True, slots=True)
class FuelMixRecord:
    interval_end: datetime  # an instant
    fuel: str
    mw: float


PRODUCTS = ("isolf", "zonal-bid-load", "rt-load", "rt-load-hourly", "btm-da-forecast", "btm-actual", "fuel-mix")


def parse(product: str, source, *, name: str | None = None) -> Table:
    if product == "isolf":
        return _isolf(source, name)
    if product == "zonal-bid-load":
        want = {"name": "Name", "ptid": "PTID", "bid": "Energy Bid Load", "bil": "Bilateral Load",
                "cap": "Price Cap Load", "vl": "Virtual Load", "vs": "Virtual Supply"}
        rows, issues, fname = timed_rows(source, want=want, stamp="begin", seconds=3600, key=("name",), name=name)
        recs = tuple(BidLoadRecord(r.end, r.seconds, r.f["name"], integer(r.f["ptid"], r.where),
                                   *(num(r.f[k], f"{r.where} {k}") for k in ("bid", "bil", "cap", "vl", "vs")))
                     for r in rows)
        return Table(product, fname, recs, tuple(issues))
    if product in ("rt-load", "rt-load-hourly"):
        hourly = product == "rt-load-hourly"
        col = "Integrated Load" if hourly else "Load"
        rows, issues, fname = timed_rows(source, want={"name": "Name", "mw": col}, optional={"ptid": "PTID"},
                                         stamp="begin" if hourly else "instant", seconds=3600 if hourly else 0,
                                         key=("name",), name=name)
        recs = tuple(LoadRecord(r.end, r.seconds, r.f["name"], integer(r.f.get("ptid", ""), r.where, blank=True),
                                num(r.f["mw"], r.where)) for r in rows)
        return Table(product, fname, recs, tuple(issues), evidence="reference-client")
    if product in ("btm-da-forecast", "btm-actual"):
        rows, issues, fname = timed_rows(source, want={"name": "Zone Name", "mw": "MW Value"}, stamp="begin",
                                         seconds=3600, key=("name",), name=name)
        recs = tuple(LoadRecord(r.end, r.seconds, r.f["name"], None, num(r.f["mw"], r.where)) for r in rows)
        return Table(product, fname, recs, tuple(issues), evidence="reference-client")
    if product == "fuel-mix":
        rows, issues, fname = timed_rows(source, want={"fuel": "Fuel Category", "mw": "Gen MW"}, stamp="instant",
                                         seconds=0, key=("fuel",), name=name)
        recs = tuple(FuelMixRecord(r.end, r.f["fuel"], num(r.f["mw"], r.where)) for r in rows)
        return Table(product, fname, recs, tuple(issues), evidence="reference-client")
    raise AdapterError(f"{product!r} is not a load product ({', '.join(PRODUCTS)})")


def _isolf(source, name: str | None) -> Table:
    raw = load_raw(source, name)
    recs, issues, fname = [], [], None
    for member, text in raw.members:
        try:
            fn = parse_name(member)
        except AdapterError:
            fn = None
        fname = fname or fn
        rows = list(cells(text, member))
        if not rows:
            raise AdapterError(f"{member}: empty file")
        hdr = find_header(rows, {"time": TIME}, name=member)
        zones: dict[int, str] = {}
        for i, c in enumerate(rows[hdr.line]):
            if i == hdr.index["time"]:
                continue
            z = ISOLF_ZONES.get(norm(c))
            if z is None:
                raise AdapterError(f"{member}: unknown load-forecast zone column {c!r}")
            zones[i] = z
        if "NYISO" not in zones.values():
            raise AdapterError(f"{member}: no NYISO total column")
        data = list(enumerate(rows[hdr.line + 1:], start=hdr.line + 2))
        if not data:
            raise AdapterError(f"{member}: a header but no data rows")
        need = max([hdr.index["time"], *zones]) + 1
        for li, row in data:
            if len(row) < need:
                raise AdapterError(f"{member} line {li}: {len(row)} cells where the header has "
                                   f"{len(rows[hdr.line])} (a truncated file?)")
        where = [f"{member} line {li}" for li, _ in data]
        walls = [wall(row[hdr.index["time"]], w) for (li, row), w in zip(data, where)]
        inst = instants(walls, None, None, end_stamped=False, where=where)
        ends = [t + timedelta(hours=1) for t in inst]
        if len(set(ends)) != len(ends):
            raise AdapterError(f"{member}: an hour appears twice (a repeated hour?)")
        issued = fn.day if fn and fn.day else walls[0].date()
        days = sorted({w.date() for w in walls})
        if len(days) not in ISOLF_HORIZON_DAYS:
            issues.append(Issue("horizon", f"{len(days)} forecast days where NYISO issues six or seven"))
        for d in days:
            a, b = day_bounds(d)
            want = {iv.end for iv in tl.grid(a, b, tl.HOURLY)}
            miss = want - set(ends)
            if miss:
                issues.append(Issue("missing", f"{len(miss)} hour(s) of {d} missing, first ending "
                                               f"{min(miss).isoformat()}"))
        for (li, row), e, w in zip(data, ends, where):
            for i, z in zones.items():
                recs.append(LoadForecastRecord(issued, e, 3600, z, num(row[i], f"{w} {z}")))
    return Table("isolf", fname, tuple(recs), tuple(issues))
