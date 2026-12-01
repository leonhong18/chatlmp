"""Price adapters: nodal energy LMPs, operating-reserve LMPs, intertie LMPs and the Ontario zonal price.

| Adapter | Report (directory) | Format | Rows |
|---|---|---|---|
| `energy_lmp` | `DAHourlyEnergyLMP` (DA, hourly); `RealtimeEnergyLMP` (RT, one file per delivery hour, 12 intervals) | CSV | location × hour or interval |
| `reserve_lmp` | `DAHourlyORLMP`; `RealtimeORLMP` | CSV | location × hour or interval × 10S, 10N, 30R |
| `intertie_lmp` | `DAHourlyIntertieLMP` | XML | intertie location × hour |
| `zonal_price` | `DAHourlyOntarioZonalPrice` | XML | hour |

The published report formats (the constants below; no value from a report file is kept):
- energy CSV columns `Delivery Hour, [Interval,] Pricing Location, LMP, Energy Loss Price, Energy Congestion
  Price`; the real-time file adds `Interval` (1 to 12).
- reserve CSV columns `Delivery Hour, [Interval,] Pricing Location, LMP 10S, Congestion Price 10S, LMP 10N,
  Congestion Price 10N, LMP 30R, Congestion Price 30R`. The real-time reserve file's `Interval` column is inferred by
  analogy with the energy file (no real-time reserve file has been read yet).
- intertie XML: `IntertieLMPrice` per location (`IntertiePLName`), `Components` per `LMPComponent` name, each with
  `HourlyLMP` (`DeliveryHour`, `LMP`, optional `Flag`).
- zonal XML: `HourlyPriceComponents` (`PricingHour`, `ZonalPrice`, `LossPriceCapped`, `CongestionPriceCapped`,
  optional `Flag`).

**Signs.** Every IESO component is added (`rules/components.py`): LMP = reference + loss + congestion, and an
intertie LMP adds the external congestion and NISL prices. The adapters keep the published values and signs as they
are; `rows()` gives them under the file's own column names for the shared E0 check.

**The reference price.** The energy files carry the reference bus as a row whose location ends in
`.REFERENCE:LMP` (`REFERENCE_MARK`): the readers find it by that published suffix, never by a station's name, and
`reference_label` gives the label a file uses. Its LMP in an interval is that
interval's reference price PRef, which each record carries as `reference`. The Market derives the energy column of
these files from that row (`Component.derived`), so `NodalPrice.row` has no reference column. Files without the row
(intertie, zonal) take it from an energy file of the same day (`attach_reference`) and carry it as the Market's column
`Reference Price` (`market.REFERENCE_COLUMN`): residual gap R1 of chatlmp-markets.
"""
from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime
from pathlib import Path

from . import files as F
from .result import Parsed, finish

REFERENCE_COLUMN = "Reference Price"  # market.REFERENCE_COLUMN (a test keeps the two equal)
# The published report format: the reference row is the one whose label ends in this suffix, whatever station it names.
REFERENCE_MARK = ".REFERENCE:LMP"
# The label the Market names for the reference row until your own files give theirs (`data.market_data.market_on`
# reads it from your newest day-ahead energy file). An invented placeholder in the published format, not a real
# location; the invented test files use it too.
REFERENCE_PLACEHOLDER = "QUILLMERE-230.REFERENCE:LMP"
# The published report format: the row label of the Ontario Zonal Price in the energy LMP files.
OZP_LOCATION = "ONTARIO_ZONAL_PRICE"
_REFERENCE_IN_TEXT = re.compile(r"(?:^|[,\r\n])([^,\r\n]+" + re.escape(REFERENCE_MARK) + r")(?=,)")


def reference_label(text: str) -> str | None:
    """The reference row's label in an energy file's text (the first location ending in `REFERENCE_MARK`), or None."""
    m = _REFERENCE_IN_TEXT.search(text)
    return m.group(1).strip() if m else None

HOUR, INTERVAL, LOCATION = "Delivery Hour", "Interval", "Pricing Location"
# The published report format: the price columns of the DA and RT energy LMP files.
ENERGY_COLUMNS = ("LMP", "Energy Loss Price", "Energy Congestion Price")
RESERVE_PRODUCTS = ("10S", "10N", "30R")  # reserves.classes
# The published report format: the component names of the DA intertie LMP report, in the file's order.
INTERTIE_COMPONENTS = ("Intertie LMP", "Energy Loss Price", "Energy Congestion Price", "External Congestion Price",
                       "Net Interchange Scheduling Limit (NISL) Price")

ENERGY_REPORTS = {"DAHourlyEnergyLMP": "da", "RealtimeEnergyLMP": "rt"}
RESERVE_REPORTS = {"DAHourlyORLMP": "da", "RealtimeORLMP": "rt"}
INTERTIE_REPORTS = {"DAHourlyIntertieLMP": "da"}  # Pass 1 and RT intertie files: format not yet read
ZONAL_REPORTS = {"DAHourlyOntarioZonalPrice": "da"}


@dataclass(frozen=True)
class NodalPrice:
    """One location-interval of an energy LMP file. `interval_end` is the canonical UTC end; `seconds` 3600 (DA) or
    300 (RT). `reference` is the same interval's reference price (None when the file has no reference row)."""

    interval_end: datetime
    seconds: int
    location: str
    lmp: float
    loss: float
    congestion: float
    reference: float | None = None

    def row(self) -> dict:
        return {"interval_end": self.interval_end, "location": self.location, "LMP": self.lmp,
                "Energy Loss Price": self.loss, "Energy Congestion Price": self.congestion}


@dataclass(frozen=True)
class ReservePrice:
    """One location-interval-product of an operating-reserve LMP file (product 10S, 10N or 30R)."""

    interval_end: datetime
    seconds: int
    location: str
    product: str
    lmp: float
    congestion: float


@dataclass(frozen=True)
class IntertiePrice:
    """One intertie location-hour: the intertie LMP and its components as published. `flags` are the hour's
    published flags (for example `DSO-RD`), one per component that carried one."""

    interval_end: datetime
    seconds: int
    location: str
    lmp: float
    loss: float
    congestion: float
    ext_congestion: float
    nisl: float
    flags: tuple[str, ...] = ()
    reference: float | None = None

    def row(self) -> dict:
        lmp, loss, cong, ext, nisl = INTERTIE_COMPONENTS
        return {"interval_end": self.interval_end, "location": self.location, lmp: self.lmp, loss: self.loss,
                cong: self.congestion, ext: self.ext_congestion, nisl: self.nisl, REFERENCE_COLUMN: self.reference}


@dataclass(frozen=True)
class ZonalPrice:
    """One hour of the Ontario Zonal Price, with its capped loss and congestion components."""

    interval_end: datetime
    seconds: int
    price: float
    loss: float
    congestion: float
    flag: str | None = None
    reference: float | None = None


def rows(records: Iterable) -> list[dict]:
    """The records as row mappings in the file's own column names, plus `interval_end` and `location` (and the joined
    `Reference Price` on intertie rows): the frame shape the shared E0 check reads, once the energy file's derived
    column is added (`chatlmp_markets.derive_columns`)."""
    return [r.row() for r in records]


def locations(records: Iterable) -> list[str]:
    """The distinct pricing locations, in first-seen order: what the node registry (`nodes/`) dates by file."""
    return list(dict.fromkeys(r.location for r in records))


def reference_series(records: Iterable[NodalPrice]) -> dict[datetime, float]:
    """{interval end: reference price} from parsed energy records."""
    return {r.interval_end: r.reference for r in records if r.reference is not None}


def attach_reference(records: Iterable, reference: Mapping[datetime, float]) -> list:
    """The records with `reference` set from a reference series (an energy file of the same day and market)."""
    return [replace(r, reference=reference.get(r.interval_end)) for r in records]


# ---- CSV: energy and reserve ----------------------------------------------------------------------------------------
def _stamps(rep: F.CsvReport, cells: tuple[str, ...], idx: Mapping[str, int], day: date, line: int,
            fname: F.FileName | None):
    where = f"{rep.name} line {line}"
    he = F.integer(cells[idx[HOUR]], where)
    if INTERVAL in idx:
        k = F.integer(cells[idx[INTERVAL]], where)
        if fname is not None and fname.hour is not None and he != fname.hour:
            raise F.ParseError(f"{where}: delivery hour {he} in the file for hour {fname.hour}")
        try:
            return (he, k), F.interval_end(day, he, k), F.INTERVAL_SECONDS
        except F.ParseError as e:
            raise F.ParseError(f"{where}: {e}") from e
    try:
        return (he,), F.hour_end(day, he), F.HOUR_SECONDS
    except F.ParseError as e:
        raise F.ParseError(f"{where}: {e}") from e


def _coverage(name: str, seen: Mapping[str, set], realtime: bool, fname: F.FileName | None) -> tuple[list, bool]:
    """Issues for missing hours (DA: 1 to 24 for every location) or intervals (RT: 1 to k for every location, the
    same k everywhere; k < 12 is a partial version)."""
    issues, partial = [], False
    if not seen:
        return [f"{name}: no rows"], False
    if not realtime:
        want = {(h,) for h in range(1, 25)}
        for loc, got in seen.items():
            if got != want:
                missing = sorted(h for (h,) in want - got)
                issues.append(f"{name}: {loc} is missing hour(s) {missing}")
        return issues, False
    counts = {}
    for loc, got in seen.items():
        ks = sorted(k for (_, k) in got)
        if ks != list(range(1, len(ks) + 1)):
            issues.append(f"{name}: {loc} has intervals {ks}, not 1..{len(ks)}")
        counts[loc] = len(ks)
    if len(set(counts.values())) > 1:
        lo = min(counts.values())
        short = sorted(loc for loc, n in counts.items() if n == lo)[:5]
        issues.append(f"{name}: locations have different interval counts ({sorted(set(counts.values()))}); "
                      f"for example {short} have {lo}")
    partial = max(counts.values()) < F.INTERVALS_PER_HOUR
    return issues, partial


def _reference_by_interval(name: str, ref_rows: Mapping[datetime, list], stamps: Iterable[datetime],
                           issues: list) -> dict[datetime, float]:
    out = {}
    for t in sorted(set(stamps)):
        got = ref_rows.get(t, [])
        if not got:
            issues.append(f"{name}: no reference row (*{REFERENCE_MARK}) for the interval ending {t:%Y-%m-%d %H:%M}Z")
        elif len({loc for loc, _ in got}) > 1:
            issues.append(f"{name}: several reference rows ({sorted({loc for loc, _ in got})})")
        else:
            out[t] = got[0][1]
    return out


def energy_lmp(path: Path | str, strict: bool = True) -> Parsed:
    """Parse a DA or RT energy LMP CSV (module docstring). Checks: the title line and the delivery day against the
    file name, every column present (in any order), every row complete and numeric, no repeated location-interval,
    every hour present (DA) or the intervals 1..k present (RT; k < 12 marks a partial version), one reference row
    per interval. Records carry the reference price."""
    rep = F.read_csv(path)
    fname = _fname(path)
    report = fname.report if fname else _guess(rep, ENERGY_REPORTS, INTERVAL)
    F.check_day(rep.name, rep.header.day, fname.day if fname else None)
    realtime = INTERVAL in rep.columns
    if fname and ENERGY_REPORTS.get(fname.report) == "rt" and not realtime:
        raise F.ParseError(f"{rep.name}: a real-time file without an {INTERVAL!r} column")
    idx = rep.index(HOUR, LOCATION, *ENERGY_COLUMNS, *((INTERVAL,) if realtime else ()))
    day = rep.header.day
    seen: dict[str, set] = defaultdict(set)
    raw, refs = [], defaultdict(list)
    for line, cells in rep.rows:
        key, end, secs = _stamps(rep, cells, idx, day, line, fname)
        loc = cells[idx[LOCATION]]
        if not loc:
            raise F.ParseError(f"{rep.name} line {line}: empty {LOCATION}")
        if key in seen[loc]:
            raise F.ParseError(f"{rep.name} line {line}: {loc} repeats {'interval' if realtime else 'hour'} "
                               f"{'/'.join(map(str, key))}")
        seen[loc].add(key)
        where = f"{rep.name} line {line}"
        lmp, loss, cong = (F.number(cells[idx[c]], f"{where} {c}") for c in ENERGY_COLUMNS)
        if None in (lmp, loss, cong):
            raise F.ParseError(f"{where}: an empty price cell")
        raw.append((end, secs, loc, lmp, loss, cong))
        if loc.endswith(REFERENCE_MARK):
            refs[end].append((loc, lmp))
    issues, partial = _coverage(rep.name, seen, realtime, fname)
    if seen and all(loc.endswith(REFERENCE_MARK) for loc in seen):
        # the reference row's identity is zero by construction, so a file of it alone tests nothing: a cut file
        issues.append(f"{rep.name}: no pricing location besides the reference row (*{REFERENCE_MARK}): the file is cut "
                      "and its prices test nothing")
    ref = _reference_by_interval(rep.name, refs, (r[0] for r in raw), issues)
    records = [NodalPrice(e, s, loc, lmp, loss, cong, ref.get(e)) for e, s, loc, lmp, loss, cong in raw]
    return finish(path, report, rep.header, records, issues, strict, partial, reports=ENERGY_REPORTS,
                  reference_location=next(iter({loc for v in refs.values() for loc, _ in v}), None))


def reserve_lmp(path: Path | str, strict: bool = True) -> Parsed:
    """Parse a DA or RT operating-reserve LMP CSV into one record per location, interval and product. The same
    checks as `energy_lmp`, without the reference row (reserve files have none)."""
    rep = F.read_csv(path)
    fname = _fname(path)
    report = fname.report if fname else _guess(rep, RESERVE_REPORTS, INTERVAL)
    F.check_day(rep.name, rep.header.day, fname.day if fname else None)
    realtime = INTERVAL in rep.columns
    cols = [c for p in RESERVE_PRODUCTS for c in (f"LMP {p}", f"Congestion Price {p}")]
    idx = rep.index(HOUR, LOCATION, *cols, *((INTERVAL,) if realtime else ()))
    day = rep.header.day
    seen: dict[str, set] = defaultdict(set)
    records = []
    for line, cells in rep.rows:
        key, end, secs = _stamps(rep, cells, idx, day, line, fname)
        loc = cells[idx[LOCATION]]
        if not loc:
            raise F.ParseError(f"{rep.name} line {line}: empty {LOCATION}")
        if key in seen[loc]:
            raise F.ParseError(f"{rep.name} line {line}: {loc} repeats {'/'.join(map(str, key))}")
        seen[loc].add(key)
        for p in RESERVE_PRODUCTS:
            where = f"{rep.name} line {line}"
            lmp = F.number(cells[idx[f"LMP {p}"]], f"{where} LMP {p}")
            cong = F.number(cells[idx[f"Congestion Price {p}"]], f"{where} Congestion Price {p}")
            if lmp is None or cong is None:
                raise F.ParseError(f"{where}: an empty {p} price cell")
            records.append(ReservePrice(end, secs, loc, p, lmp, cong))
    issues, partial = _coverage(rep.name, seen, realtime, fname)
    return finish(path, report, rep.header, records, issues, strict, partial, reports=RESERVE_REPORTS)


# ---- XML: intertie and zonal --------------------------------------------------------------------------------------
def _hour_values(e, tag_hour: str, tag_value: str, where: str):
    he = F.integer(F.text(e, tag_hour, where), f"{where} <{tag_hour}>")
    v = F.number(F.opt_text(e, tag_value), f"{where} <{tag_value}>")
    return he, v, F.opt_text(e, "Flag")


def intertie_lmp(path: Path | str, strict: bool = True) -> Parsed:
    """Parse a DA intertie LMP XML. Each location must carry all five
    components (`INTERTIE_COMPONENTS`) for every hour 1 to 24, once each."""
    fname = _fname(path)
    rep = F.read_xml(path, doc_id=fname.report if fname else None)
    report = rep.header.report
    F.check_day(rep.name, rep.header.day, fname.day if fname else None)
    day = _need_day(rep)
    lmp_c, loss_c, cong_c, ext_c, nisl_c = INTERTIE_COMPONENTS
    records, issues, locations = [], [], set()
    for loc_e in F.children(rep.body, "IntertieLMPrice"):
        loc = F.text(loc_e, "IntertiePLName", rep.name)
        if loc in locations:  # a repeated block would double the location's hours
            raise F.ParseError(f"{rep.name}: location {loc!r} repeated")
        locations.add(loc)
        vals: dict[str, dict[int, float]] = {}
        flags: dict[int, list[str]] = defaultdict(list)
        for comp in F.children(loc_e, "Components"):
            cname = F.text(comp, "LMPComponent", f"{rep.name} {loc}")
            if cname in vals:
                raise F.ParseError(f"{rep.name}: {loc} repeats component {cname!r}")
            if cname not in INTERTIE_COMPONENTS:
                issues.append(f"{rep.name}: {loc} has an unknown component {cname!r}")
                continue
            per = vals[cname] = {}
            for h in F.children(comp, "HourlyLMP"):
                where = f"{rep.name} {loc} {cname}"
                he, v, flag = _hour_values(h, "DeliveryHour", "LMP", where)
                if he in per:
                    raise F.ParseError(f"{where}: hour {he} repeated")
                if v is None:
                    raise F.ParseError(f"{where}: hour {he} has no value")
                per[he] = v
                if flag:
                    flags[he].append(flag)
        missing = [c for c in INTERTIE_COMPONENTS if c not in vals]
        if missing:
            issues.append(f"{rep.name}: {loc} is missing component(s) {missing}")
            continue
        hours = set(range(1, 25))
        for c in INTERTIE_COMPONENTS:
            if set(vals[c]) != hours:
                issues.append(f"{rep.name}: {loc} {c} is missing hour(s) {sorted(hours - set(vals[c]))}")
        for he in sorted(set.intersection(*(set(vals[c]) for c in INTERTIE_COMPONENTS))):
            records.append(IntertiePrice(F.hour_end(day, he), F.HOUR_SECONDS, loc, vals[lmp_c][he],
                                         vals[loss_c][he], vals[cong_c][he], vals[ext_c][he], vals[nisl_c][he],
                                         tuple(dict.fromkeys(flags[he]))))
    if not records and not issues:
        issues.append(f"{rep.name}: no intertie locations")
    return finish(path, report, rep.header, records, issues, strict, reports=INTERTIE_REPORTS)


def zonal_price(path: Path | str, strict: bool = True) -> Parsed:
    """Parse the DA Ontario Zonal Price XML: one record per hour 1 to 24."""
    fname = _fname(path)
    rep = F.read_xml(path, doc_id=fname.report if fname else None)
    F.check_day(rep.name, rep.header.day, fname.day if fname else None)
    day = _need_day(rep)
    records, seen, issues = [], set(), []
    for h in F.children(rep.body, "HourlyPriceComponents"):
        where = f"{rep.name} HourlyPriceComponents"
        he = F.integer(F.text(h, "PricingHour", where), f"{where} <PricingHour>")
        if he in seen:
            raise F.ParseError(f"{where}: hour {he} repeated")
        seen.add(he)
        vals = [F.number(F.opt_text(h, t), f"{where} hour {he} <{t}>")
                for t in ("ZonalPrice", "LossPriceCapped", "CongestionPriceCapped")]
        if None in vals:
            raise F.ParseError(f"{where}: hour {he} lacks a price")
        records.append(ZonalPrice(F.hour_end(day, he), F.HOUR_SECONDS, *vals, flag=F.opt_text(h, "Flag")))
    if seen != set(range(1, 25)):
        issues.append(f"{rep.name}: missing hour(s) {sorted(set(range(1, 25)) - seen)}")
    return finish(path, rep.header.report, rep.header, records, issues, strict, reports=ZONAL_REPORTS)


# ---- helpers ------------------------------------------------------------------------------------------------------
def _fname(path) -> F.FileName | None:
    try:
        return F.parse_name(Path(path).name)
    except F.ParseError:
        return None


def _guess(rep: F.CsvReport, reports: Mapping[str, str], rt_column: str) -> str:
    """The report of a CSV whose name is not IESO's (a renamed download): by whether it has the RT column."""
    want = "rt" if rt_column in rep.columns else "da"
    return next(r for r, k in reports.items() if k == want)


def _need_day(rep: F.XmlReport) -> date:
    if rep.header.day is None:
        raise F.ParseError(f"{rep.name}: no delivery date in the body")
    return rep.header.day

