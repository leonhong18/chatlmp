"""The OASIS file layer shared by every adapter: file names, zips and error files, CSV tables, and the interval rows.

**File names.** OASIS names every zip and every member as
`<start YYYYMMDD>_<end YYYYMMDD>_<body>[_<generated YYYYMMDD_HH_MM_SS>]_v<N>[_csv].<ext>`:
- SingleZip: `20261001_20261001_PRC_LMP_DAM_20261002_01_00_00_v1.zip` holds one CSV of the same stem.
- GroupZip: `20261103_20261103_DAM_LMP_GRP_N_N_v1_csv.zip` holds one member per data item,
  `20261103_20261103_PRC_LMP_DAM_LMP_v1.csv` ... `_MGHG_v1.csv`; group members carry no generation stamp.
- `body` is the report (queryname or group id) followed by qualifiers: the market run (`DAM`, `RTM`, `HASP`), a data
  item (`LMP`, `MCE`), or `N` (no market run).
- `generated` is when OASIS built the file, in Pacific wall time.
- `_v<N>` is the **report version** asked for (the API's `version=` parameter; each report has its own). It is a
  format version, not a data revision.

**Versions of the data.** OASIS has no preliminary/final file pair. Prices are revised by price corrections
(`PRC_CORR_GRP`) and by re-publication, so the same report for the same day can be fetched again with other values.
The rule: latest wins, every version kept. `latest(names)` picks, per (report, qualifiers, days), the file with the
newest generation stamp, then the highest report version; a file without a stamp ranks by its position (the order
given).

**Errors.** A request that fails still returns a zip, holding an XML file with `ERR_CODE` and `ERR_DESC` (named
`INVALID_REQUEST.xml`, or for a day outside the history window, named like the report): 1000 = no data
(`NoData`), 1001 = bad parameters, 1004 = more than 31 days. `members()` raises them as `OasisError`.

**Tables.** `read_csv` parses one member: header first (cells stripped, a byte-order mark dropped), columns found by
name so a reordered file parses the same, required columns checked (`FormatError` names the missing ones). Row
problems are `Issue`s, not exceptions: a short last line or a missing final newline is `truncated`, a line with the
wrong cell count is `ragged_row`, both dropped. Callers decide whether issues are fatal (`ParseResult.strict()`).
"""
from __future__ import annotations

import csv
import io
import re
import zipfile
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Generic, TypeVar

from chatlmp_markets import timeline as tl

from . import clock

T = TypeVar("T")

# Report names (querynames, group ids and group-member stems) that the adapters know, longest first when splitting
# a file name's body into report and qualifiers.
REPORTS = (
    "PRC_LMP", "PRC_HASP_LMP", "PRC_RTPD_LMP", "PRC_INTVL_LMP", "PRC_SPTIE_LMP", "DAM_LMP_GRP",
    "DAM_CAP_PRC_GRP", "CAP_PRC_GRP",
    "PRC_NOMOGRAM", "PRC_RTM_NOMOGRAM", "PRC_RTM_FLOWGATE", "PRC_CNSTR",
    "PRC_AS", "PRC_INTVL_AS", "AS_REQ", "AS_RESULTS", "PRC_FLEX_RAMP", "ENE_FLEX_RAMP_REQT", "ENE_FLEX_RAMP_DC",
    "DAM_CAP_REQ_AWRD_GRP", "2DA_CAP_REQ_AWRD_GRP", "3DA_CAP_REQ_AWRD_GRP", "CAP_REQ_AWRD_GRP",
    "SLD_FCST", "SLD_REN_FCST", "EDAM_WND_SLR_FORECAST_GRP",
    "ENE_SLRS", "ENE_EIM_TRANSFER", "ENE_EIM_TRANSFER_TIE", "ENE_EIM_TRANSFER_LIMITS", "ENE_EIM_TRANSFER_LIMITS_TIE",
    "ENE_EIM_DYN_NSI", "DAM_ENE_SCH_BY_TIE_GRP", "RTM_ENE_SCH_BY_TIE_GRP", "TRNS_USAGE", "TRNS_ATC",
    "TRNS_OUTAGE", "AGGR_OUTAGE_SCH_GRP",
    "PUB_DAM_GRP", "PUB_RTM_GRP", "PUB_BID", "PUB_CB_BID",
    "ATL_PNODE", "ATL_APNODE", "ATL_PNODE_MAP", "ATL_RESOURCE", "ATL_GEN_CAP_LST",
    "PRC_GHG_ALLOWANCE", "PRC_FUEL", "PRC_CORR_GRP",
)
_BY_LENGTH = sorted(REPORTS, key=len, reverse=True)

# ---- the published file format: your own files are checked against these when they are read ------------------------
# An error file's ERR_CODE: no data for the period, invalid request parameters, a range over 31 days.
ERR_NO_DATA, ERR_BAD_PARAMETERS, ERR_RANGE = 1000, 1001, 1004
# The LMP's published components (LMP_TYPE), each added with sign +1: LMP = MCE + MCC + MCL + MGHG (E0 checks it).
LMP_PARTS = ("MCE", "MCC", "MCL", "MGHG")
LMP_PART_SIGN = {p: 1 for p in LMP_PARTS}
# Prices are published to five decimals, so a published LMP and the sum of its four rounded parts can differ by up to
# four half-units of the fifth decimal: the E0 identity tolerance.
DECIMALS = 5
IDENTITY_TOLERANCE = 4 * 0.5 * 10 ** -DECIMALS

_NAME = re.compile(r"^(?P<start>\d{8})_(?P<end>\d{8})_(?P<body>.+?)"
                   r"(?:_(?P<gen>\d{8}_\d{2}_\d{2}_\d{2}))?_v(?P<version>\d+)(?P<csvzip>_csv)?\.(?P<ext>csv|xml|zip)$",
                   re.IGNORECASE)
_ERR = re.compile(r"<(?:\w+:)?ERR_CODE>\s*(\d+)\s*<")
_DESC = re.compile(r"<(?:\w+:)?ERR_DESC>\s*([^<]*)<")


class FormatError(ValueError):
    """A file that is not the format its adapter reads (wrong name, missing columns, not a CSV)."""


class OasisError(Exception):
    """An OASIS error file in place of data: `code` (1000 no data, 1001 bad parameters, 1004 over 31 days)."""

    def __init__(self, code: int, desc: str, name: str = ""):
        self.code, self.desc, self.name = code, desc, name
        super().__init__(f"{name}: OASIS error {code} {desc}".strip())


class NoData(OasisError):
    """OASIS error 1000: no data for the period (not a failure)."""


# ---- file names ---------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class FileName:
    """A parsed OASIS file name (module docstring)."""

    name: str
    start: date
    end: date
    body: str
    report: str
    qualifiers: tuple[str, ...]
    generated: datetime | None  # Pacific wall time, naive
    version: int
    ext: str

    @property
    def market_run(self) -> str | None:
        for q in self.qualifiers:
            if q in ("DAM", "RTM", "HASP", "RTPD", "RUC", "2DA", "7DA", "ACTUAL"):
                return q
        return None

    @property
    def days(self) -> list[date]:
        return [self.start + timedelta(days=i) for i in range((self.end - self.start).days + 1)]

    @property
    def series(self) -> tuple:
        """What two versions of one file share: report, qualifiers and days."""
        return (self.report, self.qualifiers, self.start, self.end)


def parse_name(name: str) -> FileName:
    """Parse an OASIS file name, or raise `FormatError`."""
    base = Path(name).name
    m = _NAME.match(base)
    if not m:
        raise FormatError(f"{base!r} is not an OASIS file name (<start>_<end>_<report>..._v<N>.<ext>)")
    try:
        start = datetime.strptime(m["start"], "%Y%m%d").date()
        end = datetime.strptime(m["end"], "%Y%m%d").date()
        gen = datetime.strptime(m["gen"], "%Y%m%d_%H_%M_%S") if m["gen"] else None
    except ValueError as e:
        raise FormatError(f"{base!r}: bad date in the name ({e})") from e
    if end < start:
        raise FormatError(f"{base!r}: the end day is before the start day")
    body = m["body"].upper()
    report, rest = body, ""
    for r in _BY_LENGTH:
        if body == r or body.startswith(r + "_"):
            report, rest = r, body[len(r) + 1:]
            break
    quals = tuple(q for q in rest.split("_") if q) if rest else ()
    return FileName(base, start, end, body, report, quals, gen, int(m["version"]), m["ext"].lower())


def latest(names: Iterable[str | FileName]) -> dict[tuple, FileName]:
    """Per series (report, qualifiers, days), the version in force: newest generation stamp, then the highest
    report version, then the last given (module docstring)."""
    best: dict[tuple, tuple] = {}
    for i, n in enumerate(names):
        f = n if isinstance(n, FileName) else parse_name(n)
        rank = (f.generated or datetime.min, f.version, i)
        if f.series not in best or rank >= best[f.series][0]:
            best[f.series] = (rank, f)
    return {k: v[1] for k, v in best.items()}


# ---- members of a zip ---------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Member:
    """One CSV of a download: its name (parsed when it is an OASIS name) and text."""

    name: str
    text: str

    @property
    def filename(self) -> FileName | None:
        try:
            return parse_name(self.name)
        except FormatError:
            return None


def _error(body: str, name: str) -> OasisError | None:
    m = _ERR.search(body)
    if not m:
        return None
    code = int(m.group(1))
    d = _DESC.search(body)
    desc = d.group(1).strip() if d else ""
    return (NoData if code == ERR_NO_DATA else OasisError)(code, desc, name)


def members(path: Path | str) -> list[Member]:
    """The CSV members of a download (a zip, or a bare CSV). An OASIS error file raises `OasisError` (`NoData` for
    1000); a zip with neither CSV nor error raises `FormatError`."""
    p = Path(path)
    if p.suffix.lower() != ".zip":
        raw = p.read_bytes()
        if p.suffix.lower() == ".xml":
            err = _error(raw.decode("utf-8", "replace"), p.name)
            raise err or FormatError(f"{p.name}: an XML file that is not an OASIS error")
        return [Member(p.name, raw.decode("utf-8-sig"))]
    try:
        z = zipfile.ZipFile(p)
    except zipfile.BadZipFile as e:
        raise FormatError(f"{p.name}: not a zip file ({e})") from e
    with z:
        out = []
        for info in z.infolist():
            if info.is_dir():
                continue
            try:
                raw = z.read(info)
            except (zipfile.BadZipFile, OSError, EOFError) as e:
                raise FormatError(f"{p.name}: member {info.filename} is corrupt ({e})") from e
            low = info.filename.lower()
            if low.endswith(".xml"):
                err = _error(raw.decode("utf-8", "replace"), info.filename)
                if err is not None:
                    raise err
            elif low.endswith(".csv"):
                out.append(Member(Path(info.filename).name, raw.decode("utf-8-sig")))
        if not out:
            raise FormatError(f"{p.name}: no CSV member and no OASIS error file")
        return out


# ---- tables -------------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Issue:
    """A problem found while parsing: `kind`, the 1-based line (None for file-level), and what."""

    kind: str  # truncated, ragged_row, bad_number, bad_time, interval_length, hour_label, duplicate, missing, ...
    file: str
    line: int | None
    detail: str

    def __str__(self) -> str:
        at = f"{self.file}:{self.line}" if self.line else self.file
        return f"{at}: {self.kind}: {self.detail}"


@dataclass
class Table:
    """One CSV: its header (stripped) and its rows as {column: cell}, with the line each came from."""

    name: str
    header: list[str]
    rows: list[tuple[int, dict[str, str]]]
    issues: list[Issue] = field(default_factory=list)

    def column(self, *candidates: str) -> str | None:
        """The first of `candidates` that the header has."""
        return next((c for c in candidates if c in self.header), None)


def read_csv(text: str, name: str, required: Sequence[str] = (), one_of: Sequence[Sequence[str]] = ()) -> Table:
    """Parse one OASIS CSV (module docstring). `required`: columns that must be present; `one_of`: groups of which
    at least one column must be present (a value column that differs by report)."""
    if text.startswith("﻿"):
        text = text[1:]
    if not text.strip():
        raise FormatError(f"{name}: empty file")
    lines = list(csv.reader(io.StringIO(text, newline="")))
    if not lines:
        raise FormatError(f"{name}: empty file")
    header = [c.strip() for c in lines[0]]
    if len(header) < 2:
        raise FormatError(f"{name}: the first line is not a CSV header ({lines[0]!r})")
    dup = sorted({c for c in header if header.count(c) > 1})
    if dup:
        raise FormatError(f"{name}: duplicate header columns {dup}")
    missing = [c for c in required if c not in header]
    for group in one_of:
        if not any(c in header for c in group):
            missing.append(" or ".join(group))
    if missing:
        raise FormatError(f"{name}: missing columns {missing} (header {header})")
    t = Table(name, header, [])
    n = len(header)
    complete_end = text.endswith(("\n", "\r"))
    last = len(lines) - 1
    for i, cells in enumerate(lines[1:], start=1):
        line = i + 1
        if not cells or all(not c.strip() for c in cells):
            continue
        if i == last and (len(cells) < n or not complete_end):
            t.issues.append(Issue("truncated", name, line, f"last line has {len(cells)} of {n} cells"
                                  + ("" if complete_end else " and no final newline")))
            continue
        if len(cells) != n:
            t.issues.append(Issue("ragged_row", name, line, f"{len(cells)} cells, header has {n}"))
            continue
        t.rows.append((line, {h: c.strip() for h, c in zip(header, cells)}))
    return t


def number(cell: str, issues: list[Issue], file: str, line: int, column: str) -> float | None:
    """A numeric cell: empty is None; anything unparseable is an issue and None."""
    s = (cell or "").strip()
    if not s:
        return None
    try:
        v = float(s)
    except ValueError:
        issues.append(Issue("bad_number", file, line, f"{column} = {cell!r}"))
        return None
    if v != v or v in (float("inf"), float("-inf")):
        issues.append(Issue("bad_number", file, line, f"{column} = {cell!r} is not finite"))
        return None
    return v


# ---- interval rows ------------------------------------------------------------------------------------------------
START, END = "INTERVALSTARTTIME_GMT", "INTERVALENDTIME_GMT"
OPR_DT, OPR_HR, OPR_INTERVAL = "OPR_DT", "OPR_HR", "OPR_INTERVAL"


@dataclass(frozen=True)
class Stamp:
    """The canonical time of one row: the UTC end, the length, and the Pacific labels as published."""

    end: datetime
    seconds: int
    opr_day: date | None = None
    opr_hour: int | None = None
    opr_interval: int | None = None


def stamp(row: dict[str, str], issues: list[Issue], file: str, line: int, *, start: str = START, end: str = END,
          seconds: int | None = None, labels: bool = True) -> Stamp | None:
    """The row's `Stamp` from its GMT columns, with the published labels checked against CAISO's clock (an
    `hour_label` issue when they disagree; the GMT stamps win). None, with a `bad_time` issue, when the GMT stamps
    do not parse or are not a positive interval."""
    try:
        a, b = clock.gmt(row[start]), clock.gmt(row[end])
    except (clock.ClockError, KeyError) as e:
        issues.append(Issue("bad_time", file, line, str(e)))
        return None
    sec = int((b - a).total_seconds())
    if sec <= 0:
        issues.append(Issue("bad_time", file, line, f"interval {row[start]} .. {row[end]} is not positive"))
        return None
    if seconds is not None and sec != seconds:
        issues.append(Issue("interval_length", file, line, f"{sec} s, expected {seconds} s"))
    day = hr = iv = None
    if labels and sec <= 3600 and OPR_DT in row and OPR_HR in row:  # longer rows (daily prices) have no hour
        try:
            day = clock.opr_day(row[OPR_DT])
            hr = int(row[OPR_HR])
            iv = int(row.get(OPR_INTERVAL) or 0)
        except (clock.ClockError, ValueError) as e:
            issues.append(Issue("bad_time", file, line, f"labels: {e}"))
        else:
            want = clock.interval_of(b, sec)  # OPR_INTERVAL is 0 in hourly rows and ignored there
            got = (day, hr, iv if sec < 3600 else 0)
            if got != want:
                issues.append(Issue("hour_label", file, line,
                                    f"OPR_DT/OPR_HR/OPR_INTERVAL {got[0]}/{got[1]}/{got[2]} but the GMT end {b:%Y-%m-%dT%H:%M}Z "
                                    f"is {want[0]}/{want[1]}/{want[2]}"))
    return Stamp(b, sec, day, hr, iv)


def series_issues(file: str, keyed: dict, seconds: int, days: Iterable[date] | None = None) -> list[Issue]:
    """Repeated and missing intervals per key. `keyed`: {key: [UTC ends]}. A repeated end is `duplicate`; with
    `days` (the Pacific operating days the file covers), every interval of those days a key lacks is `missing`."""
    out: list[Issue] = []
    grid = None
    if days is not None:
        days = sorted(set(days))
        if days and seconds in (300, 900, 3600):
            kind = {300: tl.FIVE_MIN, 900: tl.FIFTEEN_MIN, 3600: tl.HOURLY}[seconds]
            grid = {i.end for i in tl.grid(tl.day_start(days[0], clock.BASE),
                                         tl.day_start(days[-1] + timedelta(days=1), clock.BASE), kind)}
    for key, ends in keyed.items():
        seen: set = set()
        for e in ends:
            if e in seen:
                out.append(Issue("duplicate", file, None, f"{key}: interval ending {e:%Y-%m-%dT%H:%M}Z appears twice"))
            seen.add(e)
        if grid is not None:
            lost = sorted(grid - seen)
            if lost:
                show = ", ".join(f"{e:%m-%dT%H:%M}Z" for e in lost[:6]) + (" ..." if len(lost) > 6 else "")
                out.append(Issue("missing", file, None, f"{key}: {len(lost)} interval(s) missing ({show})"))
    return out


# ---- results ------------------------------------------------------------------------------------------------------
class IssuesError(ValueError):
    def __init__(self, issues: Sequence[Issue]):
        self.issues = list(issues)
        super().__init__(f"{len(issues)} issue(s):\n  " + "\n  ".join(map(str, issues[:30])))


@dataclass
class ParseResult(Generic[T]):
    """What an adapter returns: typed records, the issues found, and the files read (with the source's terms code,
    which every result built from OASIS carries)."""

    records: list[T]
    issues: list[Issue]
    files: list[str]
    terms_code: str

    @property
    def ok(self) -> bool:
        return not self.issues

    def strict(self) -> "ParseResult[T]":
        """Self, or `IssuesError` when anything was found."""
        if self.issues:
            raise IssuesError(self.issues)
        return self

    def kinds(self) -> set[str]:
        return {i.kind for i in self.issues}


def terms_code() -> str:
    """The OASIS source's terms code (`files.TERMS_CODE`), carried by every parse result."""
    from ..files import TERMS_CODE
    return TERMS_CODE


def tables(path: Path | str, required: Sequence[str] = (), one_of: Sequence[Sequence[str]] = (),
           accept: Callable[[Member], bool] | None = None) -> list[Table]:
    """Every CSV member of a download as a `Table` (`accept` filters members)."""
    return [read_csv(m.text, m.name, required, one_of) for m in members(path) if accept is None or accept(m)]


__all__ = ["REPORTS", "FormatError", "OasisError", "NoData", "FileName", "parse_name", "latest", "Member", "members",
           "Issue", "Table", "read_csv", "number", "Stamp", "stamp", "series_issues", "IssuesError", "ParseResult",
           "terms_code", "tables", "START", "END", "OPR_DT", "OPR_HR", "OPR_INTERVAL", "ERR_NO_DATA", "ERR_BAD_PARAMETERS",
           "ERR_RANGE", "LMP_PARTS", "LMP_PART_SIGN", "DECIMALS", "IDENTITY_TOLERANCE"]
