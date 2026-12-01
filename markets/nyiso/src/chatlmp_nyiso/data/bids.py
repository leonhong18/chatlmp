"""The masked bid data (P-27), released for month M on the first business day of month M+4
(`timeline.bid_disclosure.posting_rule`): `<YYYYMM01>biddata_{genbids,ucdata,loadbids,tranbids}_csv.zip`, each a zip
of one CSV named like the zip (`20260701biddata_genbids.csv`). Formats: NYISO's 3 Month Bid Data Release
Description V1, confirmed on posted files.

**Masked.** Generator, sink, source, PSE and bidder IDs are masked but stable over time. Nothing here, or anywhere,
may infer which unit or location sits behind a masked ID: the records keep them as opaque strings (`masked_*`), and
the node matcher's guard refuses them. No file carries a PTID, zone, schedule or mitigation flag.

**Time is UTC.** `Date Time` (`01JUL2026:04:00:00`) is the hour's beginning in UTC: a month's file covers the month in
Eastern time, so a daylight-time month such as July runs from the 1st at 04:00 to the next month's 1st at 03:00 UTC.
A row's `interval_end` is that plus `Duration`
hours (gen bids; one hour for load bids). A transaction row's interval is its `Curve Start Time` to `Curve End Time`
window when it has one (the end is the window's last second): the real-time (HAM) rows are quarter hours, several
per `Date Time`, and a window outside its hour, or half given, is an error; with no window it is the hour.
Rows whose hour is outside the file's delivery month (in Eastern time) are an Issue.

| Product | Record | Notes |
|---|---|---|
| `bids-gen` | `GenBidRecord` | `Market` is `DAM` or `HAM` (real time); a 12-point dispatch curve (MW, $/MW); reserve and regulation offers; negative curve MW (storage) kept |
| `bids-uc` | `UnitCommitmentRecord` | one row per masked gen: run and down times, stops, a six-step start-up time and cost table |
| `bids-load` | `LoadBidRecord` | forecast and fixed MW, three price-capped segments; virtual-bid sinks are among the sinks |
| `bids-transaction` | `TransactionBidRecord` | source and sink, sending and receiving control areas by name, NERC priority, a 12-point curve |

Padded cells (`      7.0`), `.00` for zero and blank cells for absent curve points are all read.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from chatlmp_markets import timeline as tl

from ._base import AdapterError, Issue, Table, file_name, integer, load, num, table, wall

UTC_BASE = "UTC"
CURVE_POINTS = 12


@dataclass(frozen=True, slots=True)
class GenBidRecord:
    masked_gen: str
    masked_bidder: str
    interval_end: datetime
    seconds: int
    market: str  # DAM or HAM
    upper_limit_mw: float | None
    emergency_limit_mw: float | None
    fixed_min_gen_mw: float | None
    fixed_min_gen_cost: float | None
    curve: tuple[tuple[float, float], ...]  # (MW, $/MW)
    self_commit_mw: tuple[float, ...]
    reserves: tuple[tuple[str, float | None, float | None], ...]  # (product, MW, $/MW)
    regulation_mw: float | None
    regulation_cost: float | None
    regulation_movement_cost: float | None
    curve_format: str | None = None  # `Bid Curve Format`: CURVE (piecewise linear) or BLOCK


@dataclass(frozen=True, slots=True)
class UnitCommitmentRecord:
    masked_gen: str
    masked_bidder: str | None
    min_run_h: float | None
    min_down_h: float | None
    max_stops_per_day: int | None
    startup: tuple[tuple[float, float | None], ...]  # (hours offline, cost)


@dataclass(frozen=True, slots=True)
class LoadBidRecord:
    masked_sink: str
    masked_bidder: str
    interval_end: datetime
    seconds: int
    forecast_mw: float | None
    fixed_mw: float | None
    price_caps: tuple[tuple[float, float], ...]  # (MW, $/MW)


@dataclass(frozen=True, slots=True)
class TransactionBidRecord:
    masked_source: str
    masked_sink: str
    masked_bidder: str
    interval_end: datetime
    seconds: int
    market: str
    sending_area: str
    receiving_area: str
    nerc_priority: str
    energy_mw: float | None
    curve: tuple[tuple[float, float], ...]


PRODUCTS = ("bids-gen", "bids-uc", "bids-load", "bids-transaction")

_RESERVES = (("nonsync_10", "10 Min Non-Synch"), ("spin_10", "10 Min Spin"), ("nonsync_30", "30 Min Non-Synch"),
             ("spin_30", "30 Min Spin"))


def _hour(v: str, where: str) -> datetime:
    return wall(v, where).replace(tzinfo=tl.base(UTC_BASE).tz)


def _pairs(f: dict, a: str, b: str, n: int, where: str) -> tuple[tuple[float, float], ...]:
    out = []
    for i in range(1, n + 1):
        mw, px = num(f.get(f"{a}{i}", ""), where, blank=True), num(f.get(f"{b}{i}", ""), where, blank=True)
        if mw is None and px is None:
            continue
        if mw is None or px is None:
            raise AdapterError(f"{where}: curve point {i} has one of MW and price only")
        out.append((mw, px))
    return tuple(out)


def _curve_window(hour: datetime, start: str, end: str, where: str) -> tuple[datetime, int]:
    """A transaction row's interval (end, seconds): its `Curve Start Time` to `Curve End Time` window, the end being the
    window's last second (04:15:00 to 04:29:59 is a quarter hour ending 04:30), inside its `Date Time` hour; with no
    window, the whole hour. Day-ahead rows carry the hour or nothing; real-time (HAM) rows carry quarter hours."""
    if not start.strip() and not end.strip():
        return hour + timedelta(hours=1), 3600
    if not start.strip() or not end.strip():
        raise AdapterError(f"{where}: a curve window needs both its start and its end ({start!r}, {end!r})")
    a, b = _hour(start, f"{where} curve start"), _hour(end, f"{where} curve end") + timedelta(seconds=1)
    if not hour <= a < b <= hour + timedelta(hours=1):
        raise AdapterError(f"{where}: curve window {start.strip()} to {end.strip()} is not inside its Date Time hour "
                           f"(beginning {hour:%Y-%m-%d %H:%M} UTC)")
    return b, int((b - a).total_seconds())


def _month_issues(product: str, ends: list[datetime], month: date | None) -> list[Issue]:
    if month is None or not ends:
        return []
    out = [e for e in ends if tl.operating_day(e, "EPT").replace(day=1) != month]
    if out:
        return [Issue("outside_month", f"{len(out)} row(s) outside {month:%Y-%m} in Eastern time, first ending "
                                       f"{min(out).isoformat()}")]
    return []


def parse(product: str, source, *, name: str | None = None) -> Table:
    raw = load(source, name)
    fname = file_name(raw)
    month = fname.day.replace(day=1) if fname and fname.day else None
    recs: list = []
    ends: list[datetime] = []
    if product == "bids-gen":
        want = {"gen": "Masked Gen ID", "time": "Date Time", "dur": "Duration", "market": "Market",
                "uol": "Upper Oper Limit", "eol": "Emer Oper Limit", "fmg_mw": "Fixed Min Gen MW",
                "fmg_cost": "Fixed Min Gen Cost", "bidder": "Masked Bidder ID"}
        want.update({f"mw{i}": f"Dispatch MW{i}" for i in range(1, CURVE_POINTS + 1)})
        want.update({f"px{i}": f"Dispatch $/MW{i}" for i in range(1, CURVE_POINTS + 1)})
        opt = {f"sc{i}": f"Self Commit MW{i}" for i in range(1, 5)}
        for k, label in _RESERVES:
            opt[f"{k}_mw"], opt[f"{k}_cost"] = f"{label} MW", f"{label} Cost"
        opt.update({"reg_mw": "Regulation MW", "reg_cost": "Regulation Cost", "mov": "Regulation Movement Cost",
                    "fmt": "Bid Curve Format"})
        for rs in table(raw, want, opt):
            for li, f in rs.rows:
                w = f"{rs.member} line {li}"
                start = _hour(f["time"], w)
                hours = num(f["dur"], f"{w} duration", blank=True) or 1
                end = start + timedelta(hours=hours)
                ends.append(end)
                sc = tuple(x for x in (num(f.get(f"sc{i}", ""), w, blank=True) for i in range(1, 5)) if x is not None)
                res = tuple((k, num(f.get(f"{k}_mw", ""), w, blank=True), num(f.get(f"{k}_cost", ""), w, blank=True))
                            for k, _ in _RESERVES)
                recs.append(GenBidRecord(
                    f["gen"], f["bidder"], end, int(hours * 3600), f["market"],
                    num(f["uol"], w, blank=True), num(f["eol"], w, blank=True), num(f["fmg_mw"], w, blank=True),
                    num(f["fmg_cost"], w, blank=True), _pairs(f, "mw", "px", CURVE_POINTS, w), sc, res,
                    num(f.get("reg_mw", ""), w, blank=True), num(f.get("reg_cost", ""), w, blank=True),
                    num(f.get("mov", ""), w, blank=True), (f.get("fmt") or "").strip() or None))
    elif product == "bids-uc":
        want = {"gen": "Masked Gen ID", "run": "Min Run Time", "down": "Min Down Time", "stops": "Max Stops per Day"}
        opt = {"bidder": "Masked Bidder ID"}
        opt.update({f"t{i}": f"Start Up bid Time {i}" for i in range(1, 7)})
        opt.update({f"c{i}": f"Start Up bid Cost {i}" for i in range(1, 7)})
        for rs in table(raw, want, opt):
            for li, f in rs.rows:
                w = f"{rs.member} line {li}"
                steps = []
                for i in range(1, 7):
                    t = num(f.get(f"t{i}", ""), w, blank=True)
                    if t is not None:
                        steps.append((t, num(f.get(f"c{i}", ""), w, blank=True)))
                recs.append(UnitCommitmentRecord(f["gen"], f.get("bidder") or None, num(f["run"], w, blank=True),
                                                 num(f["down"], w, blank=True), integer(f["stops"], w, blank=True),
                                                 tuple(steps)))
    elif product == "bids-load":
        want = {"sink": "Masked Sink ID", "time": "Date Time", "fc": "Forecast MW", "fixed": "Fixed MW",
                "bidder": "Masked Bidder ID"}
        for i in range(1, 4):
            want[f"cmw{i}"], want[f"cpx{i}"] = f"Price cap {i} MW", f"Price cap {i} dollar"
        for rs in table(raw, want):
            for li, f in rs.rows:
                w = f"{rs.member} line {li}"
                end = _hour(f["time"], w) + timedelta(hours=1)
                ends.append(end)
                recs.append(LoadBidRecord(f["sink"], f["bidder"], end, 3600, num(f["fc"], w, blank=True),
                                          num(f["fixed"], w, blank=True), _pairs(f, "cmw", "cpx", 3, w)))
    elif product == "bids-transaction":
        want = {"time": "Date Time", "src": "Masked Source ID", "sink": "Masked Sink ID", "market": "Market",
                "send": "Sending Control Area", "recv": "Receiving Control Area", "prio": "Nerc Priority",
                "mw": "Bid Energy MW", "bidder": "Masked Bidder ID"}
        want.update({f"mw{i}": f"Dispatch MW{i}" for i in range(1, CURVE_POINTS + 1)})
        want.update({f"px{i}": f"Dispatch $/MW{i}" for i in range(1, CURVE_POINTS + 1)})
        opt = {"cs": "Curve Start Time", "ce": "Curve End Time"}
        for rs in table(raw, want, opt):
            for li, f in rs.rows:
                w = f"{rs.member} line {li}"
                end, secs = _curve_window(_hour(f["time"], w), f.get("cs", ""), f.get("ce", ""), w)
                ends.append(end)
                recs.append(TransactionBidRecord(f["src"], f["sink"], f["bidder"], end, secs, f["market"],
                                                 f["send"], f["recv"], f["prio"], num(f["mw"], w, blank=True),
                                                 _pairs(f, "mw", "px", CURVE_POINTS, w)))
    else:
        raise AdapterError(f"{product!r} is not a bid product ({', '.join(PRODUCTS)})")
    issues = _month_issues(product, ends, month) + (_uc_repeats(recs) if product == "bids-uc" else [])
    return Table(product, fname, tuple(recs), tuple(issues))


def _uc_repeats(recs) -> list[Issue]:
    """The unit-commitment file has no date column, so a masked ID's rows that differ cannot be told apart by day: one
    `repeated` issue names how many IDs do, so a reader knows its start-up and run times are uncertain for them."""
    seen: dict[str, set] = {}
    for r in recs:
        seen.setdefault(r.masked_gen, set()).add((r.min_run_h, r.min_down_h, r.max_stops_per_day, r.startup))
    differ = sorted(g for g, v in seen.items() if len(v) > 1)
    if not differ:
        return []
    return [Issue("repeated", f"{len(differ)} masked generator ID(s) carry differing unit-commitment rows and the file has "
                              f"no date to tell them apart (first: {', '.join(differ[:5])}): readers keep the last row")]
