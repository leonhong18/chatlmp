"""What every PJM adapter shares: reading a CSV through its header, PJM's date-time formats, the EPT time adapter,
numbers, and the error and result types.

**Time base.** PJM publishes in Eastern Prevailing Time (EPT, `America/New_York`). Data Miner 2 rows carry the
interval's beginning twice: `datetime_beginning_utc` and `datetime_beginning_ept` (API Guide, "Date-time fields").
The canonical time of an interval is the UTC instant it **ends** at (`chatlmp_markets.timeline`), so:
- with the UTC column, `interval_end = begin_utc + length`; the EPT column must be the same instant's wall time
  (`timeline.from_utc`), or the file is refused;
- with only the EPT column, the fall-back day's repeated 1 AM hour is told apart by row order, per key
  (`timeline.flags_by_order`): the first pass is daylight time, the second standard time. A wall time that does not
  exist (the spring-forward day's 2 AM hour) is refused.
- An interval's length is the feed's (`FeedSpec.seconds`), or `datetime_ending_* - datetime_beginning_*` where the
  feed has ending columns.

**Date-time formats.** PJM writes `11/3/2024 1:00:00 AM` (Data Miner CSV), `2024-11-03T01:00:00` (the API's JSON
and ISO forms) and `2024-11-03 01:00:00`. All three are read; anything else is refused with the cell named.
"""
from __future__ import annotations

import csv
import io
import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from chatlmp_markets import timeline as tl

BASE = "EPT"  # PJM's time base (chatlmp_markets.timeline.BASES)
UTC = timezone.utc


class AdapterError(ValueError):
    """A file the adapter refuses: which file, where, and why."""

    def __init__(self, where: str, why: str):
        super().__init__(f"{where}: {why}")
        self.where = where
        self.why = why


@dataclass(frozen=True)
class Parsed:
    """What an adapter returns: the product (feed or file family), the typed records in file order, the facts read
    from the file itself (`meta`: as-of dates, posting dates, sheet names), and `issues`: what is odd but not fatal
    (gaps in a series, dropped exact duplicates, superseded versions)."""

    product: str
    records: tuple
    meta: Mapping[str, object] = field(default_factory=dict)
    issues: tuple[str, ...] = ()

    def __len__(self) -> int:
        return len(self.records)


# ---- reading text ----------------------------------------------------------------------------------------------
def read_text(src: str | bytes | Path) -> tuple[str, str]:
    """(text, name) of a file path, bytes or a string (UTF-8; a byte-order mark is dropped)."""
    if isinstance(src, Path):
        return src.read_bytes().decode("utf-8-sig"), src.name
    if isinstance(src, bytes):
        return src.decode("utf-8-sig"), "<bytes>"
    if isinstance(src, str) and "\n" not in src and len(src) < 4096 and Path(src).is_file():
        p = Path(src)
        return p.read_bytes().decode("utf-8-sig"), p.name
    return src.lstrip("﻿"), "<text>"


def norm(name: str) -> str:
    """A header cell as a comparable name: lower case, inner whitespace and newlines as one space."""
    return re.sub(r"\s+", " ", str(name or "")).strip().lower()


def find_header(rows: Sequence[Sequence[str]], required: Iterable[str], where: str, scan: int = 30) -> int:
    """The index of the first row (within the first `scan`) that holds every `required` column name (compared
    with `norm`). Title lines above the header (a "Date Posted - ..." line, a dated title) are skipped."""
    req = {norm(c) for c in required}
    for i, row in enumerate(rows[:scan]):
        if req <= {norm(c) for c in row}:
            return i
    raise AdapterError(where, f"no header row with the columns {sorted(req)} in the first {scan} lines")


def csv_rows(text: str) -> list[list[str]]:
    try:
        return [r for r in csv.reader(io.StringIO(text, newline=""))]
    except csv.Error as e:
        raise AdapterError("csv", str(e)) from e


def table(text: str, required: Iterable[str], where: str) -> tuple[dict[str, int], list[tuple[int, list[str]]]]:
    """Header map {normalized name: column} and the data rows as (1-based line, cells), for a CSV whose header may
    sit below title lines. Blank lines are skipped. A row with fewer cells than the header (a truncated file) is
    refused; a row with more is refused unless the extra cells are empty."""
    rows = csv_rows(text)
    h = find_header(rows, required, where)
    header = [norm(c) for c in rows[h]]
    cols: dict[str, int] = {}
    for j, c in enumerate(header):
        if c and c in cols:
            raise AdapterError(where, f"column {c!r} appears twice in the header (line {h + 1})")
        if c:
            cols[c] = j
    width = len(header)
    out = []
    for i, r in enumerate(rows[h + 1:], start=h + 2):
        if not any(c.strip() for c in r):
            continue
        if len(r) < width:
            raise AdapterError(f"{where} line {i}", f"{len(r)} cells, the header has {width} (truncated file?)")
        if len(r) > width and any(c.strip() for c in r[width:]):
            raise AdapterError(f"{where} line {i}", f"{len(r)} cells, the header has {width}")
        out.append((i, r))
    return cols, out


# ---- cells -----------------------------------------------------------------------------------------------------
_NUM = re.compile(r"^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$")


def number(cell: str, where: str, *, blank_ok: bool = False) -> float | None:
    s = str(cell).strip()
    if s == "":
        if blank_ok:
            return None
        raise AdapterError(where, "empty number")
    if not _NUM.match(s):
        raise AdapterError(where, f"{s!r} is not a number")
    v = float(s)
    if not math.isfinite(v):
        raise AdapterError(where, f"{s!r} is not finite")
    return v


def integer(cell: str, where: str, *, blank_ok: bool = False) -> int | None:
    v = number(cell, where, blank_ok=blank_ok)
    if v is None:
        return None
    if v != int(v):
        raise AdapterError(where, f"{cell!r} is not a whole number")
    return int(v)


def text(cell: str) -> str:
    return str(cell).strip()


def flag(cell: str, where: str) -> bool | None:
    s = str(cell).strip().upper()
    if s in ("TRUE", "T", "Y", "YES", "1"):
        return True
    if s in ("FALSE", "F", "N", "NO", "0"):
        return False
    if s == "":
        return None
    raise AdapterError(where, f"{cell!r} is not TRUE or FALSE")


_US = re.compile(r"^(\d{1,2})/(\d{1,2})/(\d{4})(?:\s+(\d{1,2}):(\d{2})(?::(\d{2}))?\s*([AaPp][Mm])?)?$")
_ISO = re.compile(r"^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2})(?:\.\d+)?)?)?(Z|[+-]00:?00)?$")


def stamp(cell: str, where: str) -> datetime:
    """A naive date-time from PJM's formats (module docstring). An ISO stamp with `Z` or `+00:00` is accepted and
    returned naive (the caller knows which column it came from)."""
    s = str(cell).strip()
    m = _US.match(s)
    if m:
        mo, d, y, hh, mm, ss, ap = m.groups()
        h = int(hh or 0)
        if ap:
            if not 1 <= h <= 12:
                raise AdapterError(where, f"{s!r}: hour {h} with AM/PM")
            h = h % 12 + (12 if ap.upper() == "PM" else 0)
        try:
            return datetime(int(y), int(mo), int(d), h, int(mm or 0), int(ss or 0))
        except ValueError as e:
            raise AdapterError(where, f"{s!r}: {e}") from e
    m = _ISO.match(s)
    if m:
        y, mo, d, hh, mm, ss, _z = m.groups()
        try:
            return datetime(int(y), int(mo), int(d), int(hh or 0), int(mm or 0), int(ss or 0))
        except ValueError as e:
            raise AdapterError(where, f"{s!r}: {e}") from e
    raise AdapterError(where, f"{s!r} is not a PJM date-time (M/D/YYYY h:mm:ss AM, or ISO)")


def day_of(cell: str, where: str) -> date:
    return stamp(cell, where).date()


# ---- the EPT time adapter --------------------------------------------------------------------------------------
def utc_from_columns(begin_utc: datetime | None, begin_ept: datetime | None, where: str,
                     repeated: bool | None = None) -> datetime:
    """The UTC instant an interval begins at, from PJM's paired columns (module docstring). `begin_utc` is a naive
    UTC stamp; `begin_ept` a naive EPT wall time; `repeated` the pass of an ambiguous EPT wall time (only used when
    there is no UTC column)."""
    if begin_utc is not None:
        t = begin_utc.replace(tzinfo=UTC)
        if begin_ept is not None:
            wall, _rep = tl.from_utc(t, BASE)
            if wall != begin_ept:
                raise AdapterError(where, f"the UTC stamp {begin_utc} is {wall} EPT, but the EPT column says "
                                          f"{begin_ept}")
        return t
    if begin_ept is None:
        raise AdapterError(where, "no beginning time (neither the UTC nor the EPT column)")
    try:
        return tl.to_utc(begin_ept, BASE, repeated=repeated)
    except tl.NonexistentTime as e:
        raise AdapterError(where, f"{begin_ept} does not exist in EPT (the spring-forward hour)") from e
    except tl.AmbiguousTime as e:
        raise AdapterError(where, str(e)) from e


def ept_wall(t: datetime) -> datetime:
    """The naive EPT wall time of a UTC instant."""
    return tl.from_utc(t, BASE)[0]


def operating_day(interval_end: datetime) -> date:
    """PJM's operating day (EPT) of the interval ending at `interval_end`."""
    return tl.operating_day(interval_end, BASE)


def series_issues(product: str, keyed: Mapping[object, list[tuple[datetime, int]]], kind: str | None) -> list[str]:
    """Gaps, overlaps and misaligned intervals per key, from `{key: [(interval_end, seconds), ...]}`; as text."""
    out = []
    if kind is None:
        return out
    for key, xs in keyed.items():
        ivs = [tl.Interval(e, s) for e, s in xs]
        for iss in tl.check_series(ivs, kind):
            out.append(f"{product} {key}: {iss.kind} at {iss.at.isoformat()} ({iss.detail})")
    return out


def as_of_from_title(cells: Iterable[str]) -> date | None:
    """The first date written `<Month D, YYYY>` in the title lines (an invented example: "Synthetic bus list, as of
    September 16, 2026"); the wording around it does not matter."""
    for c in cells:
        m = re.search(r"([A-Z][a-z]+ \d{1,2}, \d{4})", str(c or ""))
        if m:
            try:
                return datetime.strptime(m.group(1), "%B %d, %Y").date()
            except ValueError:
                continue
    return None


def kv(cell: str) -> float | None:
    """"138 KV  " -> 138.0; "34.5 KV" -> 34.5; anything else None."""
    m = re.match(r"^\s*(\d+(?:\.\d+)?)\s*KV\s*$", str(cell or ""), re.I)
    return float(m.group(1)) if m else None


def utc_iso(t: datetime) -> str:
    return t.astimezone(UTC).isoformat()


def plus(t: datetime, seconds: int) -> datetime:
    return t + timedelta(seconds=seconds)


def dedupe(product: str, records: Iterable, key, lines: Iterable[int] | None = None) -> tuple[tuple, list[str]]:
    """Records with exact repeats dropped (reported) and conflicting repeats of one key refused."""
    kept: dict = {}
    dupes = 0
    for rec, ln in zip(records, lines if lines is not None else iter(int, 1)):
        k = key(rec)
        if k in kept:
            if kept[k] != rec:
                raise AdapterError(f"{product} line {ln}", f"{k} appears twice with different values")
            dupes += 1
            continue
        kept[k] = rec
    return tuple(kept.values()), ([f"{product}: {dupes} exact duplicate row(s) dropped"] if dupes else [])
