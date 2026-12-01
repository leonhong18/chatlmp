"""What every SPP adapter shares: reading a portal CSV, finding its header, and turning its time columns into
canonical UTC interval ends.

**Reading.** `read_table(source, required)` takes a path (`.csv`, `.gz`, or a `.zip` with one CSV member), bytes or
text. It finds the header line (the first of the leading lines that holds every required column; the TTC file has a
title line above it), and normalizes the column names: SPP's headers carry stray spaces (`" Contingency Name"`,
`"Factor2, BreakPointMW2"`), quotes, a byte-order mark and sometimes a trailing comma. Columns are found **by name**,
so a file whose columns come in another order reads the same. A row with fewer cells than the header is a truncated
file and raises `FormatError` with its line; so does a row with extra non-empty cells.

**Times.** SPP publishes two clocks:
- the `GMT*` columns (`GMTIntervalEnd`, `GMTHourEnd`, `GMTINTVEND`, `GMTTime`, ...), which are UTC and unambiguous.
  They are the time base (`gmt`).
- the local columns (`Interval`, `CPTHourEnd`, `LocalOperatingHourEnd`, ...), Central Prevailing Time, for display.
  On the fall-back day the local 01:00 hour appears twice and only the GMT column tells them apart.

When a file has both, `check_local` checks that the local stamp is the CPT wall time of the GMT stamp (either pass on
the repeated hour), and an adapter reports a mismatch as an `Issue`. Files with only a local clock go through
`chatlmp_markets.timeline.to_utc` in base `CPT`; a repeated wall time there is an `Issue` unless row order settles it.

Parsing is cached per distinct stamp string, so a bus file with millions of rows and 288 stamps parses each once.
"""
from __future__ import annotations

import csv
import gzip
import io
import math
import zipfile
from collections import Counter
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Generic, TypeVar

from chatlmp_markets import timeline

UTC = timezone.utc
HEADER_SCAN = 5  # leading lines searched for the header
T = TypeVar("T")
# Issue kinds that can mean the file lacks something it should hold. The others (a row whose BAA disagrees with its price, a
# repeated row, a clock that disagrees) say something is odd about what is there, which does not make the file incomplete.
MISSING_KINDS = frozenset({"gap", "empty", "half_point"})


class FormatError(ValueError):
    """A file that is not in the product's format: what is wrong and where."""


@dataclass(frozen=True)
class Issue:
    """Something a parse found that does not stop it: a repeated or missing interval, a local stamp that disagrees
    with its GMT stamp, an ambiguous local time. `key` is the series it concerns (a location, a constraint, a zone)."""

    kind: str  # duplicate | gap | misaligned | time_mismatch | ambiguous_time | nonexistent_time | empty
    detail: str
    line: int | None = None
    key: str | None = None


@dataclass(frozen=True)
class Parsed(Generic[T]):
    """One file's typed records and what the parse noticed. `version` is `prelim` or `final` when the file name says
    (names.py), and `delivery` the operating day it holds, if it holds one."""

    product: str
    records: tuple[T, ...]
    issues: tuple[Issue, ...] = ()
    name: str = ""
    delivery: date | None = None
    version: str | None = None

    @property
    def ok(self) -> bool:
        return not self.issues

    def issues_of(self, kind: str) -> list[Issue]:
        return [i for i in self.issues if i.kind == kind]

    def findings(self) -> list[str]:
        """What the parse noticed, as one line for an op's result (`notes` on `spp.*`, `issues` on `markets.*`); [] when clean."""
        if not self.issues:
            return []
        kinds = Counter(i.kind for i in self.issues)
        listed = ", ".join(f"{k} {n}" for k, n in sorted(kinds.items()))
        says = "it may be incomplete" if MISSING_KINDS & kinds.keys() else "check those rows before relying on them"
        return [f"{self.name}: {len(self.issues)} issue(s) in the file ({listed}): what it holds is shown; {says}"]


# ---- reading ---------------------------------------------------------------------------------------------------
def norm(name: str) -> str:
    """A column name as compared: no quotes or BOM, single spaces, lower case."""
    return " ".join(name.replace("﻿", "").strip().strip('"').split()).lower()


# What one compressed member may inflate to, so a small hostile archive cannot fill memory. The caps sit well above any
# daily portal file: a member past MAX_MEMBER_BYTES, or one past RATIO_FLOOR that inflates more than MAX_RATIO times its
# compressed size (far beyond what a CSV deflates to), is refused before it is held whole.
MAX_MEMBER_BYTES = 1 << 30
RATIO_FLOOR = 16 << 20
MAX_RATIO = 200
_CHUNK = 1 << 20


def _bounded(stream, compressed: int | None, label: str, declared: int | None = None) -> bytes:
    """The bytes of one compressed member, read in chunks and refused (`FormatError`) as soon as they pass the size cap or,
    past `RATIO_FLOOR`, inflate more than `MAX_RATIO` times `compressed`. A `declared` size (a zip header's) is checked
    first, but the cap holds on the bytes actually read, so a header that understates them changes nothing."""
    def check(n: int) -> None:
        if n > MAX_MEMBER_BYTES:
            raise FormatError(f"{label}: inflates to more than {MAX_MEMBER_BYTES} bytes, larger than any portal file "
                              "(a damaged or hostile archive?)")
        if compressed and n > RATIO_FLOOR and n > MAX_RATIO * compressed:
            raise FormatError(f"{label}: inflates more than {MAX_RATIO} times its {compressed} compressed bytes "
                              "(a damaged or hostile archive?)")

    if declared is not None:
        check(declared)
    buf = bytearray()
    while True:
        chunk = stream.read(_CHUNK)
        if not chunk:
            return bytes(buf)
        buf += chunk
        check(len(buf))


def zip_member(z: zipfile.ZipFile, name: str, label: str = "") -> bytes:
    """One member of an open zip, through `_bounded` (its declared size, its ratio and the bytes read)."""
    info = z.getinfo(name)
    with z.open(info) as f:
        return _bounded(f, info.compress_size, f"{label or name}: {name}", info.file_size)


def _text(source) -> tuple[str, str]:
    """(text, name) of a path, bytes or str. A zip must hold exactly one CSV; a `.gz` is decompressed. Both are read
    through `_bounded`, so neither is held whole past its cap."""
    if isinstance(source, (bytes, bytearray)):
        return bytes(source).decode("utf-8-sig", errors="strict"), ""
    if isinstance(source, str) and ("\n" in source or "," in source) and not Path(source).suffix.lower() in (
            ".csv", ".zip", ".gz"):
        return source.lstrip("﻿"), ""
    p = Path(source)
    low = p.name.lower()
    try:
        if low.endswith(".zip"):
            with zipfile.ZipFile(p) as z:
                members = [n for n in z.namelist() if n.lower().endswith(".csv")]
                if len(members) != 1:
                    raise FormatError(f"{p.name}: a zip read as one file holds one CSV, not {len(members)} "
                                      "(use members() for an annual zip)")
                return zip_member(z, members[0], p.name).decode("utf-8-sig"), members[0]
        if low.endswith(".gz"):
            with gzip.open(p, "rb") as g:
                return _bounded(g, p.stat().st_size, p.name).decode("utf-8-sig"), p.name[:-3]
        return p.read_bytes().decode("utf-8-sig"), p.name
    except (zipfile.BadZipFile, OSError, EOFError, UnicodeDecodeError) as e:
        raise FormatError(f"{p.name}: unreadable ({e})") from e


def members(path: Path | str) -> Iterator[tuple[str, bytes]]:
    """Every CSV member of an annual zip, as (name, bytes), in the zip's order, each through `zip_member`'s bounds."""
    try:
        with zipfile.ZipFile(path) as z:
            for n in z.namelist():
                if n.lower().endswith(".csv"):
                    yield Path(n).name, zip_member(z, n, Path(path).name)
    except zipfile.BadZipFile as e:
        raise FormatError(f"{Path(path).name}: not a whole zip ({e})") from e


@dataclass
class Table:
    """A CSV with its header found: `index[norm(name)]` gives the column, `rows()` yields (line number, cells)."""

    name: str
    header: list[str]
    index: dict[str, int]
    lines: list[list[str]]
    first_line: int  # 1-based line number of the first data row
    _width: int = field(default=0)
    ended: bool = True  # whether the text ends with a line break (`rows` refuses a file that does not)

    def has(self, column: str) -> bool:
        return norm(column) in self.index

    def col(self, column: str) -> int:
        try:
            return self.index[norm(column)]
        except KeyError:
            raise FormatError(f"{self.name}: no column {column!r} (columns: {', '.join(self.header)})") from None

    def pick(self, *names: str) -> int:
        """The first of `names` the file has (a column renamed between file versions)."""
        for n in names:
            if self.has(n):
                return self.col(n)
        raise FormatError(f"{self.name}: none of the columns {', '.join(map(repr, names))}")

    def rows(self) -> Iterator[tuple[int, list[str]]]:
        w = len(self.header)
        for i, cells in enumerate(self.lines):
            ln = self.first_line + i
            if not cells or all(not c.strip() for c in cells):
                continue
            if len(cells) < w:
                raise FormatError(f"{self.name}: line {ln} has {len(cells)} of {w} cells (a truncated file?)")
            if len(cells) > w and any(c.strip() for c in cells[w:]):
                raise FormatError(f"{self.name}: line {ln} has {len(cells)} cells for a {w}-column header")
            yield ln, cells
        self.refuse_if_cut()

    def refuse_if_cut(self) -> None:
        """Every portal CSV ends with a line break. A download cut inside the last row can keep its cell count and leave
        the last cell short or empty, so a file without one is refused, never read as the day's data. `rows()` calls
        it after its own checks (a short row names its own line); a reader that walks `lines` itself calls it too."""
        if not self.ended:
            raise FormatError(f"{self.name}: line {self.first_line + len(self.lines) - 1} (the last) does not end with a "
                              "line break, so it may be cut (an interrupted download?)")


def read_table(source, required: Sequence[str], *, name: str = "", scan: int = HEADER_SCAN) -> Table:
    """The table of a portal CSV, with the header found among the first `scan` lines as the first line holding every
    `required` column."""
    text, inner = _text(source)
    label = name or inner or (Path(source).name if isinstance(source, (str, Path)) and "\n" not in str(source)
                              else "<text>")
    try:
        lines = list(csv.reader(io.StringIO(text, newline="")))
    except csv.Error as e:
        raise FormatError(f"{label}: not a CSV ({e})") from e
    want = [norm(c) for c in required]
    for h in range(min(scan, len(lines))):
        cells = [norm(c) for c in lines[h]]
        while cells and not cells[-1]:  # a trailing comma on the header line
            cells.pop()
        if all(w in cells for w in want):
            index: dict[str, int] = {}
            for i, c in enumerate(cells):
                index.setdefault(c, i)
            header = [c.strip().strip('"') for c in lines[h][:len(cells)]]
            return Table(label, header, index, lines[h + 1:], h + 2, ended=text.endswith(("\n", "\r")))
    if not lines:
        raise FormatError(f"{label}: empty file")
    raise FormatError(f"{label}: no header with the columns {', '.join(required)} in the first {scan} lines "
                      f"(line 1: {','.join(lines[0])[:200]})")


# ---- cells -----------------------------------------------------------------------------------------------------
def num(cell: str, label: str = "", line: int | None = None) -> float | None:
    """A number cell; empty is None. Anything else that is not a finite number raises `FormatError`."""
    s = cell.strip().strip('"')
    if not s:
        return None
    try:
        v = float(s.replace(",", ""))
    except ValueError:
        raise FormatError(f"{label}: line {line}: {cell!r} is not a number") from None
    if not math.isfinite(v):
        raise FormatError(f"{label}: line {line}: {cell!r} is not a finite number")
    return v


def req(cell: str, label: str = "", line: int | None = None) -> float:
    v = num(cell, label, line)
    if v is None:
        raise FormatError(f"{label}: line {line}: a required number is empty")
    return v


def text(cell: str) -> str:
    return cell.strip().strip('"').strip()


# ---- times -----------------------------------------------------------------------------------------------------
_FORMATS = ("%m/%d/%Y %H:%M:%S", "%m/%d/%Y %H:%M:%S.%f", "%m/%d/%Y %H:%M", "%m/%d/%Y %I:%M:%S %p",
            "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%m/%d/%Y")


@lru_cache(maxsize=65536)
def wall(stamp: str) -> datetime:
    """A naive wall time from any of SPP's stamp spellings."""
    s = stamp.strip().strip('"')
    for f in _FORMATS:
        try:
            return datetime.strptime(s, f)
        except ValueError:
            pass
    raise FormatError(f"{stamp!r} is not a time SPP writes")


@lru_cache(maxsize=65536)
def gmt(stamp: str) -> datetime:
    """A GMT column's stamp as a timezone-aware UTC instant (the canonical interval end when it is an end stamp)."""
    return timeline.to_utc(wall(stamp), timeline.UTC)


@lru_cache(maxsize=65536)
def check_local(local: str, utc_end: datetime) -> bool:
    """Whether `local` is the CPT wall time of `utc_end` (either pass on the repeated hour)."""
    w, _ = timeline.from_utc(utc_end, timeline.CPT)
    return w.replace(tzinfo=None) == wall(local)


def cpt(stamp: str, repeated: bool | None = None) -> datetime:
    """A local (CPT) stamp as UTC. Raises `timeline.AmbiguousTime` on the repeated hour without `repeated`, and
    `timeline.NonexistentTime` in the spring-forward gap."""
    return timeline.to_utc(wall(stamp), timeline.CPT, repeated=repeated)


def cpt_rows(stamps: Sequence[str], keys: Sequence | None = None) -> list[datetime]:
    """Local stamps in file order, the repeated hour settled by row order per key (the first pass is daylight
    time): for files with no GMT column."""
    walls = [wall(s) for s in stamps]
    flags = timeline.flags_by_order(walls, timeline.CPT, keys)
    return [timeline.to_utc(w, timeline.CPT, repeated=f) for w, f in zip(walls, flags)]


def local_day(utc_instant: datetime) -> date:
    """The CPT calendar day of an instant."""
    w, _ = timeline.from_utc(utc_instant, timeline.CPT)
    return w.date()


def day_grid(day: date, seconds: int) -> list[datetime]:
    """Every interval end of operating day `day` (CPT) at `seconds` spacing: 23, 24 or 25 hours of them."""
    start = timeline.day_start(day, timeline.CPT)
    end = timeline.day_start(day + timedelta(days=1), timeline.CPT)
    out, t = [], start + timedelta(seconds=seconds)
    while t <= end:
        out.append(t)
        t += timedelta(seconds=seconds)
    return out


# ---- series checks ---------------------------------------------------------------------------------------------
def series_issues(keyed_ends: Iterable[tuple[str, datetime, int]], seconds: int, day: date | None = None,
                  limit: int = 50) -> list[Issue]:
    """Repeated, misaligned and (with `day`) missing interval ends per key. `keyed_ends` is (key, end, line)."""
    seen: dict[tuple[str, datetime], int] = {}
    by_key: dict[str, set[datetime]] = {}
    out: list[Issue] = []
    for key, end, line in keyed_ends:
        k = (key, end)
        if k in seen:
            if len(out) < limit:
                out.append(Issue("duplicate", f"{end.isoformat()} repeats line {seen[k]}", line, key))
            continue
        seen[k] = line
        by_key.setdefault(key, set()).add(end)
        if int(end.timestamp()) % seconds and len(out) < limit:
            out.append(Issue("misaligned", f"{end.isoformat()} is not on a {seconds}-second boundary", line, key))
    if not seen:
        out.append(Issue("empty", "no rows"))
    elif day is not None:
        grid = day_grid(day, seconds)
        gs = set(grid)
        for key, ends in by_key.items():
            missing = [t for t in grid if t not in ends]
            if missing and len(out) < limit:
                out.append(Issue("gap", f"{len(missing)} of {len(grid)} intervals missing, first "
                                 f"{missing[0].isoformat()}", None, key))
            extra = sorted(t for t in ends if t not in gs)
            if extra and len(out) < limit:
                out.append(Issue("gap", f"{len(extra)} interval(s) outside operating day {day}, first "
                                 f"{extra[0].isoformat()}", None, key))
    return out


def first_of_repeats(rows: Iterable[tuple[int, T]], issues: list[Issue], key=None, label=None,
                     limit: int = 50) -> list[T]:
    """The records of `rows` ((line, record) pairs) with each one equal to an earlier one (by `key(record)`, else the
    whole record) left out and named as a `duplicate` issue (`label(record)` is its key), as the hub-definition and
    M2M readers do: for the files that have no interval stamp for `series_issues` to check. A repeat is never kept
    silently (it would double a flowgate's elements or a curve's points)."""
    seen: dict = {}
    out: list[T] = []
    n = 0
    for ln, rec in rows:
        k = key(rec) if key else rec
        if k in seen:
            n += 1
            if n <= limit:
                issues.append(Issue("duplicate", f"repeats line {seen[k]}", ln, label(rec) if label else None))
            continue
        seen[k] = ln
        out.append(rec)
    return out


# ---- rows with their times -------------------------------------------------------------------------------------
# BAA codes in the files -> the market's area ids (`area.ids`): the published file format, which each file you supply is
# checked against as it is read (an unknown code is an issue). Files from before 2026-04-01 have no BAA column: one area.
AREA_OF_CODE = {"SPP": "SWPP", "SWPW": "SWPW"}
DEFAULT_AREA = "SWPP"


def area(cell: str | None, label: str = "", line: int | None = None) -> str:
    """The market's area id for a file's BAA cell (none: the one area before 2026-04-01)."""
    if cell is None:
        return DEFAULT_AREA
    c = text(cell)
    if c in AREA_OF_CODE:
        return AREA_OF_CODE[c]
    raise FormatError(f"{label}: line {line}: BAA {cell!r} is not SPP or SWPW")


def timed(t: Table, gmt_cols: Sequence[str], local_cols: Sequence[str] = (), issues: list[Issue] | None = None,
          key=None) -> Iterator[tuple[int, datetime, list[str]]]:
    """(line, UTC end, cells) for every row, from the first GMT column the file has. With a local column, a local
    stamp that is not the CPT wall time of the GMT stamp is a `time_mismatch` issue (`key(cells)` labels it)."""
    g = t.pick(*gmt_cols)
    loc = next((t.col(c) for c in local_cols if t.has(c)), None)
    for ln, cells in t.rows():
        try:
            end = gmt(cells[g])
        except FormatError as e:
            raise FormatError(f"{t.name}: line {ln}: {e}") from None
        if loc is not None and issues is not None and cells[loc].strip():
            try:
                same = check_local(cells[loc], end)
            except FormatError as e:
                raise FormatError(f"{t.name}: line {ln}: {e}") from None
            if not same:
                issues.append(Issue("time_mismatch", f"local {cells[loc].strip()!r} is not the CPT time of GMT "
                                    f"{end.isoformat()}", ln, key(cells) if key else None))
        yield ln, end, cells
