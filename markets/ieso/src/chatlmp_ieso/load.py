"""IESO's hourly demand reports and the L1 load check: an hour of Ontario's published demand put on a case's buses.

Two reports, both CSV files the user downloads from IESO's public reports site (nothing here fetches them):

| Report | File names | Columns after the `\\\\` header lines |
|---|---|---|
| Hourly Demand | `PUB_Demand.csv` (the current year), `PUB_Demand_<yyyy>.csv` | `Date`, `Hour`, `Market Demand`, `Ontario Demand` |
| Hourly Zonal Demand | `PUB_DemandZonal.csv`, `PUB_DemandZonal_<yyyy>.csv` | `Date`, `Hour`, `Ontario Demand`, the ten zones of `ZONES`, `Zone Total`, `Diff` |

**Time base.** `Hour` is hour-ending 1 to 24 in Eastern Standard Time all year, as IESO publishes every delivery hour:
no daylight-saving gap or repeated hour, so every day has 24 rows and hour h of day D ends at D 00:00 EST + h hours,
that is D 05:00 UTC + h hours. Every frame carries that end as a UTC `interval_end`.

**Which demand.** Ontario Demand is the load supplied from the IESO-administered grid inside Ontario; Market Demand is
Ontario Demand plus exports. Bus loads take Ontario Demand unless asked otherwise. The zonal report's zones sum to
`Zone Total`, which differs from Ontario Demand by `Diff` (`Zone Total - Ontario Demand`, a few tenths of a percent):
the zonal split is used as shares of Ontario Demand, so the zones' MW sum to Ontario Demand exactly.

**L1** (`l1`): an hour's demand allocated to a case's buses, with the method named and the balance checked. With a zone
label on every loaded bus, each zone's share goes to that zone's buses (method `zonal`); otherwise the whole demand goes
to the buses in proportion to the case's own bus loads (`proportional`), or equally when they are all zero (`uniform`),
and `zone_reason` says why zones were not used. Only the standard library, numpy and pandas are imported.
"""
from __future__ import annotations

import csv
import io
import math
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

EST = timezone(timedelta(hours=-5), "EST")
HOURS = range(1, 25)
# IESO's ten demand zones, as the zonal report's header names them (the frame's zone columns keep these names)
ZONES = ("Northwest", "Northeast", "Ottawa", "East", "Toronto", "Essa", "Bruce", "Southwest", "Niagara", "West")
DEMAND_COLUMNS = ("Date", "Hour", "Market Demand", "Ontario Demand")
ZONAL_COLUMNS = ("Date", "Hour", "Ontario Demand", *ZONES, "Zone Total", "Diff")
DEMAND_NAME = re.compile(r"^PUB_Demand(?:_(?P<year>\d{4}))?(?:_v(?P<version>\d+))?\.csv$", re.IGNORECASE)
ZONAL_NAME = re.compile(r"^PUB_DemandZonal(?:_(?P<year>\d{4}))?(?:_v(?P<version>\d+))?\.csv$", re.IGNORECASE)
DEMANDS = {"ontario": "ontario_demand_mw", "market": "market_demand_mw"}
RESIDUE_MW = 1e-6  # a bus load this close to zero is numerical residue (a reduced network leaves some): weight zero


class DemandFileError(ValueError):
    """A demand report that does not read as the published format; the message names the file and the problem."""


def hour_end(day: date, hour: int) -> datetime:
    """The UTC end of hour-ending `hour` (1 to 24, EST) of `day`."""
    if isinstance(hour, bool) or not isinstance(hour, (int, np.integer)) or not 1 <= int(hour) <= 24:
        raise ValueError(f"hour {hour!r} is outside 1..24 (IESO hours are EST hour-ending 1 to 24)")
    return (datetime(day.year, day.month, day.day, tzinfo=EST) + timedelta(hours=int(hour))).astimezone(timezone.utc)


def day_hour(interval_end: datetime | pd.Timestamp) -> tuple[date, int]:
    """(day, EST hour-ending) of an hour's UTC end: the inverse of `hour_end`."""
    end = pd.Timestamp(interval_end)
    if end.tzinfo is None:
        raise ValueError(f"interval end {interval_end!r} has no time zone (give it in UTC)")
    est = end.tz_convert(EST)
    if est.minute or est.second or est.microsecond or est.nanosecond:
        raise ValueError(f"interval end {interval_end!r} is not on an hour")
    if est.hour == 0:
        return (est - pd.Timedelta(days=1)).date(), 24
    return est.date(), est.hour


def _table(path: Path, columns: tuple[str, ...]) -> list[dict[str, str]]:
    """The rows of one report CSV after its `\\\\` header lines, checked against the published columns."""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as e:
        raise DemandFileError(f"{path.name}: cannot read ({e})") from e
    lines = [ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("\\")]
    if not lines:
        raise DemandFileError(f"{path.name}: no header row after the \\\\ lines")
    reader = csv.reader(io.StringIO("\n".join(lines)))
    header = [h.strip() for h in next(reader)]
    while header and header[-1] == "":
        header.pop()
    missing = [c for c in columns if c not in header]
    if missing:
        raise DemandFileError(f"{path.name}: missing column(s) {missing}; the header is {header}")
    rows = []
    for row in reader:
        cells = [c.strip() for c in row]
        if not any(cells):
            continue
        rows.append({h: (cells[i] if i < len(cells) else "") for i, h in enumerate(header)})
    return rows


def _number(text: str, where: str) -> float:
    """A MW figure; an empty cell is missing (NaN), never zero."""
    if text == "":
        return math.nan
    try:
        return float(text.replace(",", ""))
    except ValueError as e:
        raise DemandFileError(f"{where}: {text!r} is not a number") from e


def _when(row: dict[str, str], where: str) -> tuple[date, int, datetime]:
    try:
        day = date.fromisoformat(row["Date"])
    except ValueError as e:
        raise DemandFileError(f"{where}: date {row['Date']!r} is not YYYY-MM-DD") from e
    try:
        hour = int(row["Hour"])
        return day, hour, hour_end(day, hour)
    except ValueError as e:
        raise DemandFileError(f"{where}: {e}") from e


def _paths(paths: Path | str | Iterable[Path | str]) -> list[Path]:
    if isinstance(paths, (str, Path)):
        return [Path(paths)]
    return [Path(p) for p in paths]


def _read(paths, columns: tuple[str, ...], numeric: dict[str, str]) -> pd.DataFrame:
    """Every file's rows; a (date, hour) repeated inside one file is an error, across files the later file wins."""
    frames = []
    for order, path in enumerate(_paths(paths)):
        seen: set[tuple[date, int]] = set()
        recs = []
        for i, row in enumerate(_table(path, columns), start=1):
            where = f"{path.name} row {i}"
            day, hour, end = _when(row, where)
            if (day, hour) in seen:
                raise DemandFileError(f"{where}: {day} hour {hour} repeated")
            seen.add((day, hour))
            rec = {"interval_end": end, "date": day, "hour": hour}
            rec.update({name: _number(row[col], f"{where} {col}") for col, name in numeric.items()})
            recs.append(rec)
        frame = pd.DataFrame.from_records(recs, columns=["interval_end", "date", "hour", *numeric.values()])
        frame["_order"] = order
        frames.append(frame)
    if not frames:
        raise DemandFileError("no demand file given")
    out = pd.concat(frames, ignore_index=True)
    out["interval_end"] = pd.to_datetime(out["interval_end"], utc=True)
    out = (out.sort_values(["interval_end", "_order"], kind="stable")
              .drop_duplicates("interval_end", keep="last")
              .drop(columns="_order")
              .reset_index(drop=True))
    out["hour"] = out["hour"].astype(int)
    return out


def read_demand(paths: Path | str | Iterable[Path | str]) -> pd.DataFrame:
    """Hourly Demand report(s) as one row per hour: `interval_end` (UTC), `date`, `hour` (EST hour-ending),
    `market_demand_mw`, `ontario_demand_mw`. Several files are read in the order given; an hour in more than one file
    takes the later file's figures (pass older files first: `demand_files` orders them so)."""
    return _read(paths, DEMAND_COLUMNS, {"Market Demand": "market_demand_mw", "Ontario Demand": "ontario_demand_mw"})


def read_demand_zonal(paths: Path | str | Iterable[Path | str]) -> pd.DataFrame:
    """Hourly Zonal Demand report(s) as one row per hour: `interval_end` (UTC), `date`, `hour`, `ontario_demand_mw`,
    one column per zone named as in `ZONES` (MW), `zone_total_mw` and `diff_mw` (`Zone Total - Ontario Demand`, as
    published). Same file order rule as `read_demand`."""
    numeric = {"Ontario Demand": "ontario_demand_mw", **{z: z for z in ZONES},
               "Zone Total": "zone_total_mw", "Diff": "diff_mw"}
    return _read(paths, ZONAL_COLUMNS, numeric)


def _file_order(path: Path, pattern: re.Pattern) -> tuple:
    m = pattern.match(path.name)
    year = m.group("year")
    # yearly files first by year, then the current-year file (no year in its name); versions ascending; then the path
    return (int(year) if year else 10_000, int(m.group("version") or 0), str(path))


def demand_files(folder: Path | str) -> tuple[list[Path], list[Path]]:
    """(Hourly Demand files, Hourly Zonal Demand files) anywhere under `folder`, recognised by IESO's own file names,
    each list ordered so that `read_demand` / `read_demand_zonal` let the newest file win."""
    root = Path(folder)
    demand, zonal = [], []
    for p in sorted(root.rglob("*")) if root.is_dir() else []:
        if not p.is_file():
            continue
        if ZONAL_NAME.match(p.name):
            zonal.append(p)
        elif DEMAND_NAME.match(p.name):
            demand.append(p)
    return (sorted(demand, key=lambda p: _file_order(p, DEMAND_NAME)),
            sorted(zonal, key=lambda p: _file_order(p, ZONAL_NAME)))


@dataclass(frozen=True)
class HourDemand:
    """One hour's published demand. `zones` is None when no zonal row covers the hour; `issues` lists disagreements
    between the two reports (their Ontario Demand should be the same figure)."""
    interval_end: datetime
    day: date
    hour: int
    ontario_demand_mw: float
    market_demand_mw: float | None = None
    zones: dict[str, float] | None = None
    zone_total_mw: float | None = None
    diff_mw: float | None = None
    issues: tuple[str, ...] = ()

    def as_dict(self) -> dict:
        return {"interval_end": self.interval_end.isoformat(), "date": self.day.isoformat(),
                "hour_ending_est": self.hour, "ontario_demand_mw": self.ontario_demand_mw,
                "market_demand_mw": self.market_demand_mw,
                "zones": self.zones, "zone_total_mw": self.zone_total_mw, "diff_mw": self.diff_mw,
                "issues": list(self.issues)}


def _pick(frame: pd.DataFrame | None, end: pd.Timestamp) -> pd.Series | None:
    if frame is None or frame.empty:
        return None
    rows = frame[frame["interval_end"] == end]
    return None if rows.empty else rows.iloc[-1]


def _opt(v) -> float | None:
    return None if v is None or (isinstance(v, float) and math.isnan(v)) else float(v)


def hour_demand(demand: pd.DataFrame | None, zonal: pd.DataFrame | None = None, *,
                interval_end: datetime | pd.Timestamp | None = None, day: date | None = None,
                hour: int | None = None) -> HourDemand:
    """One hour's Ontario Demand (and Market Demand) with its zonal split, from frames of `read_demand` and
    `read_demand_zonal` (either may be None). Name the hour by its UTC `interval_end`, or by `day` and EST
    hour-ending `hour`. Raises LookupError when neither frame has the hour or its Ontario Demand is missing."""
    if interval_end is not None:
        if day is not None or hour is not None:
            raise ValueError("give interval_end, or day and hour, not both")
        day, hour = day_hour(interval_end)
    elif day is None or hour is None:
        raise ValueError("give interval_end, or both day and hour")
    end = pd.Timestamp(hour_end(day, hour))
    d, z = _pick(demand, end), _pick(zonal, end)
    issues = []
    ontario = _opt(d["ontario_demand_mw"]) if d is not None else None
    zone_ontario = _opt(z["ontario_demand_mw"]) if z is not None else None
    if ontario is None:
        ontario = zone_ontario
    elif zone_ontario is not None and abs(zone_ontario - ontario) > 0.5:
        issues.append(f"Ontario Demand differs between the reports: {ontario:g} MW (Hourly Demand) and "
                      f"{zone_ontario:g} MW (Zonal); the Hourly Demand figure is used")
    if ontario is None:
        raise LookupError(f"no Ontario Demand for {day} hour {hour} (EST hour-ending) in the files read")
    zones = None
    if z is not None:
        vals = {name: _opt(z[name]) for name in ZONES}
        missing = [k for k, v in vals.items() if v is None]
        if missing:
            issues.append(f"zonal row has no figure for {missing}: the zonal split is not used")
        else:
            zones = vals
    return HourDemand(interval_end=end.to_pydatetime(), day=day, hour=int(hour), ontario_demand_mw=ontario,
                      market_demand_mw=_opt(d["market_demand_mw"]) if d is not None else None,
                      zones=zones, zone_total_mw=_opt(z["zone_total_mw"]) if z is not None else None,
                      diff_mw=_opt(z["diff_mw"]) if z is not None else None, issues=tuple(issues))


@dataclass(frozen=True)
class L1Result:
    """An hour's demand on the buses. `bus_load_mw` has the input's index; `balance_mw` = allocated - target;
    `passes` is the L1 bar: the buses carry the published demand (within `tolerance_mw`) and the method is named."""
    method: str
    demand: str
    interval_end: datetime
    target_mw: float
    allocated_mw: float
    balance_mw: float
    tolerance_mw: float
    passes: bool
    zones_used: bool
    zone_reason: str | None
    bus_load_mw: pd.Series
    zones: pd.DataFrame | None = None
    notes: tuple[str, ...] = ()

    def as_dict(self) -> dict:
        s = self.bus_load_mw
        return {"method": self.method, "demand": self.demand, "interval_end": self.interval_end.isoformat(),
                "target_mw": self.target_mw, "allocated_mw": self.allocated_mw, "balance_mw": self.balance_mw,
                "tolerance_mw": self.tolerance_mw, "passes": self.passes, "zones_used": self.zones_used,
                "zone_reason": self.zone_reason, "buses": int(len(s)), "buses_with_load": int((s > 0).sum()),
                "largest_bus_mw": float(s.max()) if len(s) else 0.0,
                "zones": None if self.zones is None else self.zones.to_dict(orient="records"),
                "notes": list(self.notes)}


def _series(values, name: str) -> pd.Series:
    if isinstance(values, pd.Series):
        return values.copy()
    if isinstance(values, Mapping):
        return pd.Series(dict(values), name=name)
    return pd.Series(np.asarray(values), name=name)


def _spread(target: float, weights: pd.Series) -> tuple[pd.Series, str]:
    """`target` over the weights' index in proportion to them, or equally when they are all zero."""
    total = float(weights.sum())
    if total > 0:
        return weights * (target / total), "proportional"
    return pd.Series(target / len(weights), index=weights.index), "uniform"


def _zone_problem(weights: pd.Series, zone: pd.Series | None, hour: HourDemand) -> str | None:
    """Why the zonal split cannot be used for these buses, or None when it can."""
    if hour.zones is None:
        return "no zonal demand row for this hour (Hourly Zonal Demand report not given or incomplete)"
    if zone is None:
        return "the case's buses carry no IESO zone label"
    labelled = zone.notna() & (zone.astype(str).str.strip() != "")
    if not labelled.any():
        return "the case's buses carry no IESO zone label"
    unknown = sorted(set(zone[labelled].astype(str)) - set(ZONES))
    if unknown:
        return f"zone label(s) {unknown} are not IESO zones {list(ZONES)}"
    loaded_unlabelled = (~labelled) & (weights > 0)
    if loaded_unlabelled.any():
        return (f"{int(loaded_unlabelled.sum())} loaded bus(es) carrying {float(weights[loaded_unlabelled].sum()):.1f} "
                f"MW have no zone label")
    present = set(zone[labelled].astype(str))
    empty = [z for z in ZONES if hour.zones[z] > 0 and z not in present]
    if empty:
        return f"zone(s) {empty} have demand but no bus in the case"
    if not hour.zone_total_mw or hour.zone_total_mw <= 0:
        return "the zonal row's Zone Total is not positive"
    return None


def l1(bus_load_mw, hour: HourDemand, bus_zone=None, *, demand: str = "ontario",
       tolerance_mw: float = 0.5) -> L1Result:
    """Allocate one hour's published demand to buses and check the balance.

    `bus_load_mw`: the case's current load per bus in MW (a Series, a mapping bus -> MW or an array), used only as
    weights (a negative value, net generation, and anything within `RESIDUE_MW` of zero weigh zero); give the buses
    of the market's footprint only. The result replaces the case's load: it is the load to set, not an addition.
    `bus_zone`: optional IESO zone name per bus (same index; None or empty = unlabelled).
    `demand`: "ontario" (Ontario Demand, the default) or "market" (Market Demand, which includes exports).

    Method: `zonal` when every loaded bus has a valid zone label and every zone with demand has a bus: zone z gets
    demand x Zone_z / Zone Total, spread over its buses in proportion to their weights (equally when a zone's weights
    are all zero). Otherwise `proportional` (the whole demand in proportion to the weights) or `uniform` (equal shares,
    when every weight is zero), with `zone_reason` saying why zones were not used."""
    if demand not in DEMANDS:
        raise ValueError(f"demand must be one of {sorted(DEMANDS)}, not {demand!r}")
    target = hour.ontario_demand_mw if demand == "ontario" else hour.market_demand_mw
    if target is None or not math.isfinite(target):
        raise LookupError(f"no {demand} demand for {hour.day} hour {hour.hour}")
    w = _series(bus_load_mw, "bus_load_mw").astype(float)
    if w.empty:
        raise ValueError("no buses to allocate the demand to")
    notes = []
    bad = ~np.isfinite(w.to_numpy())
    if bad.any():
        notes.append(f"{int(bad.sum())} bus load(s) not finite: weighed as zero")
    residue = (w.abs() <= RESIDUE_MW) & (w != 0) & ~bad
    if residue.any():
        notes.append(f"{int(residue.sum())} bus load(s) within {RESIDUE_MW:g} MW of zero (rounding residue) weighed "
                     f"as zero")
    negative = (w < -RESIDUE_MW) & ~bad
    if negative.any():
        notes.append(f"{int(negative.sum())} negative bus load(s) (net generation, "
                     f"{float(w[negative].sum()):.1f} MW) weighed as zero")
    w = w.where(np.isfinite(w) & (w > RESIDUE_MW), 0.0)
    zone = None
    if bus_zone is not None:
        zone = _series(bus_zone, "zone").reindex(w.index)
    reason = _zone_problem(w, zone, hour)
    zones_frame = None
    if reason is None:
        out = pd.Series(0.0, index=w.index)
        rows = []
        for z in ZONES:
            share = hour.zones[z] / hour.zone_total_mw
            members = zone.astype(str) == z
            zt = target * share
            if members.any():
                part, how = _spread(zt, w[members])
                out[members] = part
            else:
                how = "no bus (zone has no demand)"
            rows.append({"zone": z, "published_mw": hour.zones[z], "share": share, "target_mw": zt,
                         "buses": int(members.sum()), "weight_mw": float(w[members].sum()),
                         "allocated_mw": float(out[members].sum()), "within_zone": how})
        zones_frame = pd.DataFrame(rows)
        method = "zonal"
        if hour.diff_mw:
            notes.append(f"zones sum to Zone Total {hour.zone_total_mw:g} MW, {hour.diff_mw:+g} MW from Ontario "
                         f"Demand: used as shares of the {demand} demand")
    else:
        out, method = _spread(target, w)
    allocated = float(out.sum())
    balance = allocated - target
    if demand == "market":
        notes.append("Market Demand includes exports: the buses also carry the exported energy")
    return L1Result(method=method, demand=demand, interval_end=hour.interval_end, target_mw=float(target),
                    allocated_mw=allocated, balance_mw=balance, tolerance_mw=tolerance_mw,
                    passes=bool(abs(balance) <= tolerance_mw), zones_used=reason is None, zone_reason=reason,
                    bus_load_mw=out.rename("bus_load_mw"), zones=zones_frame, notes=tuple(notes + list(hour.issues)))
