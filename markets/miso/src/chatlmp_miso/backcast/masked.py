"""The masked-supply package a day's E2 reads: MISO's cleared offers with only what they publish, and the published
aggregates by region.

**Why a package.** MISO's masked cleared-offer files have no parser: their file names are not confirmed and their
layouts are known only from MISO's Readers' Guide. A day's E2 therefore reads a small
folder of plain tables, written by whatever produces them (today the synthetic world; later the adapter of those
files), so nothing else in the rung depends on the file layout:

    <root>/<YYYY-MM-DD>/offers.csv       code, seq, hour, region, kind, points, eco_min, eco_max, status, virtual
    <root>/<YYYY-MM-DD>/aggregates.csv   hour, area, demand, capacity_available, generation, net_interchange
    <root>/<YYYY-MM-DD>/fleet.csv        optional: id, source, capacity_mw, area (public fleet data, for placement)

**The identity boundary.** `region` is the region the
file published, North, Central or South, or blank; it is never derived. There is no unit, plant, node or location
column. A blank region (storage, in MISO's file) is spread by the public fleet's shares or joins a pool; a code is
never placed, and nothing here looks a code up. `fleet.csv` has no code column.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
from pathlib import Path

import pandas as pd

from chatlmp_markets.backcast import FleetUnit, MaskedDay, MaskedError, MaskedOffer, Placement, place_fleet
from chatlmp_markets.clearing.curves import Curve

OFFERS, AGGREGATES, FLEET = "offers.csv", "aggregates.csv", "fleet.csv"
OFFER_COLUMNS = ("code", "seq", "hour", "region", "kind", "points", "eco_min", "eco_max", "status", "virtual")
AGGREGATE_COLUMNS = ("hour", "area", "demand", "capacity_available", "generation", "net_interchange")
FLEET_COLUMNS = ("id", "source", "capacity_mw", "area")


def day_dir(root: Path, day: dt.date) -> Path:
    return Path(root) / day.isoformat()


def days(root: Path | None) -> list[dt.date]:
    """The days with a package (both tables present), oldest first."""
    if root is None or not Path(root).is_dir():
        return []
    out = []
    for d in Path(root).iterdir():
        try:
            day = dt.date.fromisoformat(d.name)
        except ValueError:
            continue
        if (d / OFFERS).is_file() and (d / AGGREGATES).is_file():
            out.append(day)
    return sorted(out)


def package_id(root: Path, day: dt.date) -> str | None:
    """A hash of a day's package files (the stamp's inputs); None when the day has none."""
    folder = day_dir(root, day)
    if not ((folder / OFFERS).is_file() and (folder / AGGREGATES).is_file()):
        return None
    h = hashlib.sha256()
    for name in (OFFERS, AGGREGATES, FLEET):
        p = folder / name
        if p.is_file():
            h.update(name.encode())
            h.update(p.read_bytes())
    return h.hexdigest()[:16]


def _opt(v) -> float | None:
    return None if pd.isna(v) else float(v)


STATUSES = ("free", "must_run", "unavailable")  # `MaskedOffer.status`
_TRUE, _FALSE = ("true", "1"), ("false", "0")


def _virtual(v, day: dt.date, code: str, hour: int) -> bool:
    """The `virtual` cell, read strictly: true/false (or 1/0). A blank or other cell is refused, never guessed (a blank
    read as true would drop a physical unit from commitment)."""
    s = "" if v is None or (isinstance(v, float) and pd.isna(v)) else str(v).strip().lower()
    if s in _TRUE:
        return True
    if s in _FALSE:
        return False
    raise MaskedError(f"masked package {day}: offers.csv code {code!r} hour {hour}: virtual is {v!r}, not true or "
                      "false")


def _status(v, day: dt.date, code: str, hour: int) -> str:
    s = "" if v is None or (isinstance(v, float) and pd.isna(v)) else str(v).strip()
    if s not in STATUSES:
        raise MaskedError(f"masked package {day}: offers.csv code {code!r} hour {hour}: status is {v!r}, not one of "
                          f"{list(STATUSES)}")
    return s


def read_stack(root: Path, day: dt.date) -> MaskedDay:
    """One day's offers as a shared `MaskedDay`. A region is carried only as the file published it."""
    df = pd.read_csv(day_dir(root, day) / OFFERS, dtype={"code": str, "region": str, "kind": str, "points": str,
                                                         "status": str, "virtual": str}, keep_default_na=True)
    missing = [c for c in OFFER_COLUMNS if c not in df]
    if missing:
        raise MaskedError(f"masked package {day}: offers.csv lacks {missing}")
    bad = [c for c in df.columns if c not in OFFER_COLUMNS]
    if bad:
        raise MaskedError(f"masked package {day}: offers.csv has columns {bad} a masked offer does not carry")
    offers = []
    for r in df.itertuples(index=False):
        curve = Curve(tuple((float(q), float(p)) for q, p in json.loads(r.points)), r.kind)
        offers.append(MaskedOffer(r.code, int(r.hour), curve, seq=int(r.seq), area=None if pd.isna(r.region) else str(r.region),
                                  eco_min=_opt(r.eco_min), eco_max=_opt(r.eco_max),
                                  status=_status(r.status, day, r.code, int(r.hour)),
                                  virtual=_virtual(r.virtual, day, r.code, int(r.hour))))
    hours = tuple(sorted({int(h) for h in df["hour"]}))
    return MaskedDay(day, hours, tuple(offers))


def read_aggregates(root: Path, day: dt.date) -> pd.DataFrame:
    """The published aggregates by region and hour: `demand`, `capacity_available`, `generation` and
    `net_interchange` (net export). A missing value means not published."""
    df = pd.read_csv(day_dir(root, day) / AGGREGATES)
    bad = [c for c in df.columns if c not in AGGREGATE_COLUMNS]
    if bad:
        raise MaskedError(f"masked package {day}: aggregates.csv has unknown columns {bad}")
    return df


def read_placement(root: Path, day: dt.date, areas: tuple[str, ...]) -> Placement | None:
    """Where the public fleet puts supply (shares by region), or None when the day has no fleet table."""
    p = day_dir(root, day) / FLEET
    if not p.is_file():
        return None
    df = pd.read_csv(p, dtype={"id": str, "source": str, "area": str})
    bad = [c for c in df.columns if c not in FLEET_COLUMNS]
    if bad:
        raise MaskedError(f"masked package {day}: fleet.csv has columns {bad}; the public fleet carries no code")
    units = [FleetUnit(r.id, r.source, float(r.capacity_mw), area=None if pd.isna(r.area) else r.area)
             for r in df.itertuples(index=False)]
    return place_fleet(units, places=areas)


def write_day(root: Path, stack: MaskedDay, aggregates: pd.DataFrame, fleet: tuple[FleetUnit, ...] = ()) -> Path:
    """Write one day's package (the synthetic world's path; a future file adapter's path too)."""
    folder = day_dir(root, stack.day)
    folder.mkdir(parents=True, exist_ok=True)
    rows = [{"code": o.code, "seq": o.seq, "hour": o.hour, "region": o.area, "kind": o.curve.kind,
             "points": json.dumps([list(p) for p in o.curve.points]), "eco_min": o.eco_min, "eco_max": o.eco_max,
             "status": o.status, "virtual": o.virtual} for o in stack.offers]
    pd.DataFrame(rows, columns=list(OFFER_COLUMNS)).to_csv(folder / OFFERS, index=False)
    aggregates.to_csv(folder / AGGREGATES, index=False)
    if fleet:
        pd.DataFrame([{"id": f.id, "source": f.source, "capacity_mw": f.capacity_mw, "area": f.area} for f in fleet],
                     columns=list(FLEET_COLUMNS)).to_csv(folder / FLEET, index=False)
    return folder


__all__ = ["AGGREGATES", "AGGREGATE_COLUMNS", "FLEET", "FLEET_COLUMNS", "OFFERS", "OFFER_COLUMNS", "day_dir", "days",
           "package_id", "read_aggregates", "read_placement", "read_stack", "write_day"]
