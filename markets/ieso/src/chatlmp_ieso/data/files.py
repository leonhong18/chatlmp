"""What every IESO public report shares: the file name, the header, and the time adapters.

**File names** (the published report format, as `reports.NAME` matches it):
`PUB_<Report>[_<stamp>][_v<N>].<csv|xml>`.
- The stamp is the delivery day (`YYYYMMDD`), a delivery hour (`YYYYMMDDHH`, HE01 to HE24 of that day, for
  real-time and dispatch files), a month (`YYYYMM`), or a year (`YYYY`, the life-to-date reports). A file with no stamp
  is the report's "current" alias.
- `_v1`, `_v2`, ... are the versions as issued. The unversioned file is a copy of the latest version. What a version
  holds depends on the report: a whole re-issue (DA files), the hour so far (`RealtimeEnergyLMP`: v1 to v12, one
  interval more each, and rarely v13 to v18, re-issues of the whole hour), or one more hour of the day
  (`RealtimeConstrShadowPrices`: v1 to v24, one hour each). The readers pick versions per report accordingly.

**Headers.**
- CSV reports open with one title line, `CREATED AT YYYY/MM/DD HH:MM:SS FOR YYYY/MM/DD`, then the column header, then
  rows; lines end in CRLF.
- XML reports are `<Document docID=...>` (namespace `http://www.ieso.ca/schema`) with a `DocHeader` (title,
  revision, confidentiality class, `CreatedAt`) and a `DocBody`. Older reports (`GenOutputCapability`) use
  `<IMODocument>`, `IMODocHeader`, `IMODocBody` and the namespace `http://www.theIMO.com/schema`. Both are read here,
  namespace-blind.

**Time base.** Every delivery hour is EST hour-ending 1 to 24, all year (MM 4.2 §2.2): no daylight-saving gap and no
repeated hour, so a day always has 24 hours, and HE h of day D ends at D 00:00 EST + h hours. Real-time files number
the 5-minute intervals 1 to 12 inside a delivery hour; interval i of HE h ends at the start of HE h plus 5·i
minutes. The canonical time of an interval is its UTC end (`chatlmp_markets.timeline`, base `EST`).

**Creation stamps** (`CREATED AT`, `CreatedAt`) are kept as naive local wall times. No report states their base; the
day-ahead files read as EST all year (inferred: results are due by 13:30 EPT, and the stamps and the directory listing
sit near 12:35 before daylight saving ended on 2026-11-01 and near 13:35 after it). Nothing here orders or joins by them.
"""
from __future__ import annotations

import csv
import io
import math
import re
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from chatlmp_markets import timeline

from .. import reports as _RS

BASE = "EST"  # the time base of every IESO delivery hour
INTERVALS_PER_HOUR = 12
INTERVAL_SECONDS = 300
HOUR_SECONDS = 3600


class ParseError(ValueError):
    """A file that does not have the format its report promises: what is wrong and where (file, line or element)."""


# ---- file names ---------------------------------------------------------------------------------------------------
NAME = _RS.NAME  # one pattern, in the light `reports` module


@dataclass(frozen=True)
class FileName:
    """A parsed IESO report file name. `day` is the delivery day (None for a month or an alias), `hour` the delivery
    hour ending (1 to 24) of an hourly file, `month` the first day of a monthly file's month, `version` the issue
    number (None: the unversioned alias, a copy of the latest), `year` the year of a yearly file."""

    name: str
    report: str
    ext: str
    day: date | None = None
    hour: int | None = None
    month: date | None = None
    version: int | None = None
    year: int | None = None

    @property
    def label(self) -> str | None:
        """The version as IESO's file name writes it (`v3`), or None for the alias."""
        return None if self.version is None else f"v{self.version}"


def parse_name(name: str) -> FileName:
    """The parts of an IESO report file name (just the name, not a path). Raises `ParseError` when it is not one. A
    second copy kept beside a name (`<stem>__<sha12>.<ext>`, `data.imports`) is read as its original name
    (`reports.original_name`), so every reader sees the file."""
    name = _RS.original_name(name)
    m = NAME.match(name)
    if not m:
        raise ParseError(f"{name!r} is not an IESO report file name (PUB_<Report>[_<stamp>][_v<N>].<csv|xml>)")
    stamp, version = m.group("stamp"), m.group("version")
    day = hour = month = year = None
    try:
        if stamp and len(stamp) == 4:
            year = datetime.strptime(stamp, "%Y").year
        elif stamp and len(stamp) == 6:
            month = datetime.strptime(stamp, "%Y%m").date()
        elif stamp and len(stamp) == 8:
            day = datetime.strptime(stamp, "%Y%m%d").date()
        elif stamp:
            day = datetime.strptime(stamp[:8], "%Y%m%d").date()
            hour = int(stamp[8:])
    except ValueError as e:
        raise ParseError(f"{name!r}: stamp {stamp!r} is not a date ({e})") from e
    if hour is not None and not 1 <= hour <= 24:
        raise ParseError(f"{name!r}: hour {hour} is outside HE01..HE24")
    return FileName(name, m.group("report"), m.group("ext"), day, hour, month,
                    int(version) if version is not None else None, year)


def file_name(report: str, ext: str, day: date | None = None, hour: int | None = None, month: date | None = None,
              version: int | None = None, year: int | None = None) -> str:
    """The file name IESO gives a report's file (the inverse of `parse_name`)."""
    stamp = ""
    if year is not None:
        stamp = f"_{year:04d}"
    elif month is not None:
        stamp = f"_{month:%Y%m}"
    elif day is not None:
        stamp = f"_{day:%Y%m%d}" + (f"{hour:02d}" if hour is not None else "")
    return f"PUB_{report}{stamp}" + (f"_v{version}" if version is not None else "") + f".{ext}"


# ---- time adapters ------------------------------------------------------------------------------------------------
def hour_end(day: date, he: int) -> datetime:
    """The UTC end of delivery hour HE `he` (1 to 24, EST) of `day`."""
    if not isinstance(he, int) or isinstance(he, bool) or not 1 <= he <= 24:
        raise ParseError(f"delivery hour {he!r} is outside 1..24 (IESO hours are EST hour-ending 1 to 24)")
    return timeline.hour_ending_to_utc(day, he, BASE)


def interval_end(day: date, he: int, interval: int) -> datetime:
    """The UTC end of 5-minute interval `interval` (1 to 12) of delivery hour `he` of `day`."""
    if not isinstance(interval, int) or isinstance(interval, bool) or not 1 <= interval <= INTERVALS_PER_HOUR:
        raise ParseError(f"interval {interval!r} is outside 1..12")
    return hour_end(day, he) - timedelta(seconds=INTERVAL_SECONDS * (INTERVALS_PER_HOUR - interval))


def delivery_hour(end: datetime) -> tuple[date, int]:
    """(delivery day, HE) of an hour's UTC end: the inverse of `hour_end`."""
    day, he, _ = timeline.utc_to_hour_ending(end, BASE)
    return day, he


def delivery_interval(end: datetime) -> tuple[date, int, int]:
    """(delivery day, HE, interval) of a 5-minute interval's UTC end: the inverse of `interval_end`."""
    e = end.astimezone(timezone.utc)
    if e.minute % 5 or e.second or e.microsecond:
        raise ParseError(f"{end} is not on a 5-minute boundary")
    k = (e.minute // 5) or INTERVALS_PER_HOUR  # :05 ends interval 1, :00 ends interval 12 of the hour before
    hour_end_utc = e + timedelta(seconds=INTERVAL_SECONDS * (INTERVALS_PER_HOUR - k))
    day, he = delivery_hour(hour_end_utc)
    return day, he, k


# ---- headers ------------------------------------------------------------------------------------------------------
CSV_TITLE = re.compile(r"^CREATED AT (?P<created>\d{4}/\d{2}/\d{2} \d{2}:\d{2}:\d{2}) FOR (?P<day>\d{4}/\d{2}/\d{2})$")


@dataclass(frozen=True)
class Header:
    """What a report says about itself: its id (the XML `docID`, or the report of a CSV's file name), the title, the
    revision, the confidentiality class, the creation wall time (base unstated; see the module docstring) and the
    delivery day (or the month's first day, or a date range's start)."""

    report: str
    created: datetime | None
    day: date | None
    title: str = ""
    revision: str = ""
    conf_class: str = ""


def read_text(path: Path | str) -> str:
    """A report file's text (UTF-8, a byte-order mark tolerated). Raises `ParseError` when it cannot be decoded."""
    p = Path(path)
    try:
        return p.read_bytes().decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise ParseError(f"{p.name}: not UTF-8 text ({e})") from e


@dataclass(frozen=True)
class CsvReport:
    """A CSV report: its header, its column names, and its rows as (line number, cells)."""

    name: str
    header: Header
    columns: tuple[str, ...]
    rows: tuple[tuple[int, tuple[str, ...]], ...]

    def index(self, *wanted: str) -> dict[str, int]:
        """{column: position} for the columns asked for, wherever they sit (the reader does not trust column order).
        Raises `ParseError` naming the columns that are missing."""
        pos = {c: i for i, c in enumerate(self.columns)}
        missing = [c for c in wanted if c not in pos]
        if missing:
            raise ParseError(f"{self.name}: missing column(s) {missing}; the header is {list(self.columns)}")
        return {c: pos[c] for c in wanted}


def read_csv(path: Path | str, report: str | None = None) -> CsvReport:
    """Read a CSV report: the `CREATED AT ... FOR ...` title line, the column header, and the rows. Raises
    `ParseError` for a missing or malformed title, a duplicated or empty column name, or a row whose cell count is
    not the header's (a truncated last line among them)."""
    p = Path(path)
    text = read_text(p)
    if not text.strip():
        raise ParseError(f"{p.name}: empty file")
    try:
        lines = list(csv.reader(io.StringIO(text, newline="")))
    except csv.Error as e:
        raise ParseError(f"{p.name}: not a readable CSV ({e})") from e
    title = (lines[0][0] if lines and lines[0] else "").strip() if lines and len(lines[0]) == 1 else ""
    m = CSV_TITLE.match(title)
    if not m:
        raise ParseError(f"{p.name} line 1: expected 'CREATED AT YYYY/MM/DD HH:MM:SS FOR YYYY/MM/DD', got "
                         f"{','.join(lines[0]) if lines else ''!r}")
    try:  # the title matched digit patterns only: a month 13 or an hour 99 is no date
        created = datetime.strptime(m.group("created"), "%Y/%m/%d %H:%M:%S")
        day = datetime.strptime(m.group("day"), "%Y/%m/%d").date()
    except ValueError as e:
        raise ParseError(f"{p.name} line 1: {title!r} does not hold a real date and time ({e})") from e
    if len(lines) < 2 or not lines[1]:
        raise ParseError(f"{p.name}: no column header on line 2")
    cols = tuple(c.strip() for c in lines[1])
    if any(not c for c in cols) or len(set(cols)) != len(cols):
        raise ParseError(f"{p.name} line 2: empty or repeated column names in {list(cols)}")
    rows = []
    for i, cells in enumerate(lines[2:], start=3):
        if not cells or all(not c.strip() for c in cells):
            continue
        if len(cells) != len(cols):
            raise ParseError(f"{p.name} line {i}: {len(cells)} cells where the header has {len(cols)} "
                             "(a truncated or malformed row)")
        rows.append((i, tuple(c.strip() for c in cells)))
    if not text.endswith(("\n", "\r")):
        raise ParseError(f"{p.name}: the last line has no line end (a truncated file)")
    rep = report or _report_of(p.name)
    return CsvReport(p.name, Header(rep, created, day), cols, tuple(rows))


def _report_of(name: str) -> str:
    try:
        return parse_name(name).report
    except ParseError:
        return ""


def local(tag: str) -> str:
    """An element's tag without its namespace."""
    return tag.rpartition("}")[2]


def children(e: ET.Element, tag: str) -> Iterator[ET.Element]:
    for c in e:
        if local(c.tag) == tag:
            yield c


def child(e: ET.Element, tag: str, where: str = "") -> ET.Element:
    """The one child `tag` of `e` (namespace-blind). Raises `ParseError` when it is absent or repeated."""
    found = list(children(e, tag))
    if len(found) != 1:
        raise ParseError(f"{where or local(e.tag)}: expected one <{tag}> in <{local(e.tag)}>, found {len(found)}")
    return found[0]


def opt_text(e: ET.Element, tag: str) -> str | None:
    """The text of the one child `tag`, or None when it is absent (IESO omits elements for missing values)."""
    found = list(children(e, tag))
    if not found:
        return None
    if len(found) > 1:
        raise ParseError(f"<{local(e.tag)}>: <{tag}> appears {len(found)} times")
    return (found[0].text or "").strip()


def text(e: ET.Element, tag: str, where: str = "") -> str:
    v = (child(e, tag, where).text or "").strip()
    if not v:
        raise ParseError(f"{where or local(e.tag)}: <{tag}> is empty")
    return v


@dataclass(frozen=True)
class XmlReport:
    name: str
    header: Header
    body: ET.Element


def read_xml(path: Path | str, doc_id: str | None = None, day_tags: tuple[str, ...] = ("DeliveryDate",)) -> XmlReport:
    """Parse an XML report and its header. `doc_id`, when given, must equal the document's `docID`; the delivery day
    is read from the first of `day_tags` present in the body (None when none is). Raises `ParseError` for malformed
    XML (a truncated file among them), a wrong document, or a missing header."""
    p = Path(path)
    try:
        root = ET.fromstring(read_text(p))
    except ET.ParseError as e:
        raise ParseError(f"{p.name}: not well-formed XML ({e})") from e
    if local(root.tag) not in ("Document", "IMODocument"):
        raise ParseError(f"{p.name}: root is <{local(root.tag)}>, not an IESO <Document>")
    got = root.get("docID", "")
    if doc_id is not None and got != doc_id:
        raise ParseError(f"{p.name}: docID {got!r} where {doc_id!r} was expected")
    prefix = "IMO" if local(root.tag) == "IMODocument" else ""
    head = child(root, f"{prefix}DocHeader", p.name)
    body = child(root, f"{prefix}DocBody", p.name)
    created_s = opt_text(head, "CreatedAt")
    try:
        created = datetime.fromisoformat(created_s) if created_s else None
    except ValueError as e:
        raise ParseError(f"{p.name}: CreatedAt {created_s!r} is not a timestamp") from e
    conf = list(children(head, "DocConfidentiality"))
    day = None
    for t in day_tags:
        v = opt_text(body, t)
        if v:
            day = parse_day(v, f"{p.name} <{t}>")
            break
    hdr = Header(got, created, day, title=opt_text(head, "DocTitle") or "",
                 revision=opt_text(head, "DocRevision") or "",
                 conf_class=(opt_text(conf[0], "DocConfClass") or "") if conf else "")
    return XmlReport(p.name, hdr, body)


def parse_day(v: str, where: str) -> date:
    try:
        if len(v) == 7:
            return datetime.strptime(v, "%Y-%m").date()
        return date.fromisoformat(v[:10])
    except ValueError as e:
        raise ParseError(f"{where}: {v!r} is not a date") from e


def number(v: str | None, where: str) -> float | None:
    """A published number; None for an empty cell. Raises `ParseError` for anything else that is not a number."""
    if v is None:
        return None
    s = v.strip()
    if not s:
        return None
    try:
        x = float(s)
    except ValueError as e:
        raise ParseError(f"{where}: {v!r} is not a number") from e
    if not math.isfinite(x):
        raise ParseError(f"{where}: {v!r} is not a finite number")
    return x


def integer(v: str | None, where: str) -> int:
    try:
        return int(str(v).strip())
    except (TypeError, ValueError) as e:
        raise ParseError(f"{where}: {v!r} is not an integer") from e


def check_day(name: str, header_day: date | None, fname_day: date | None) -> None:
    """The delivery day inside a file must agree with the day in its name (when both are known)."""
    if header_day and fname_day and header_day != fname_day:
        raise ParseError(f"{name}: the file is for {header_day} but its name says {fname_day}")
