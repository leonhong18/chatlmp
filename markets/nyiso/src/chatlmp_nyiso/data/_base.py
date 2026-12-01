"""The shared machinery of NYISO's data adapters: file names, CSV reading, NYISO's time stamps, and series checks.

**File names.** One dataset reaches us under several names (`parse_name`):

| Form | Example | Host |
|---|---|---|
| daily | `20261105damlbmp_zone.csv` | mis.nyiso.com (`csv/<dir>/`); also a hand download |
| hour block | `20261105realtime_gen_hb08_hb15.csv` | mis.nyiso.com, the generator real-time file split in three |
| monthly | `20261101damlbmp_zone_csv.zip` | mis.nyiso.com archive (a zip of the month's daily files) |
| superseded | `19991201damlbmp_zone_csv_prev.zip` | mis.nyiso.com, the pre-correction prices of 1999-11 to 2000-03 |
| oasis | `damlbmp_zone-20261105.csv` | oasis-postings (`<FOLDER>/CSV/<YYYY>/<MM>/<DD>/`) |
| current | `currentLimitingConstraints.csv`, `current.csv` | either host: overwritten in place (snapshots) |
| snapshot | `generator.csv`, `generatorname.csv` | either host: overwritten in place |

**Reading.** `read_rows` takes a path (a CSV, or a zip of CSVs: every member is read in name order), bytes or text.
It strips a byte-order mark, CR line ends and the blank padding NYISO puts around cells (the bid files pad numbers to
fixed width). The header is found by name (`find_header`), so reordered columns read the same; a missing column, a
short row (a truncated file) or a cell that is not a number is an `AdapterError` naming the file, the line and the
column. Files with no header (the reference-bus file) are read by position.

**Time.** NYISO stamps local wall-clock times in Eastern prevailing time (timeline base `EPT`). Three cases:
- **A `Time Zone` column** (EST/EDT): the abbreviation picks the pass (`timeline.to_utc_abbrev`).
- **No zone column:** the fall-back day repeats the 1 AM hour and the second pass is told only by order, per
  location (`passes_by_order`: a wall time's second appearance, or any row after the wall time steps back inside the
  repeated hour, so a standard-time row whose daylight twin is missing is still standard time). Rows must stay in the
  file's own order.
- **UTC:** the masked bid files stamp hours in UTC (a daylight-time month's file runs from the 1st at 04:00 to the
  next month's 1st at 03:00).

A stamp is the interval's **begin** (hour-beginning files: DAM, time-weighted real time, zonal bid load), its **end**
(RTD files: real-time LBMP, real-time reserves, real-time constraints) or an **instant** (flows, load). Every record
carries the canonical UTC interval end (`interval_end`, timezone-aware) and the interval length (`seconds`). An
end-stamped file may label the spring-forward day's first EDT boundary by the skipped wall time 02:00; that one label
is read as the gap's end (the instant both clocks agree on). Any other skipped wall time is an error.

**Checks.** `series_issues` reports, per location, the intervals missing from the day's regular grid and the
off-grid ones; a repeated (location, interval) is an `AdapterError` (a third pass of the 1 AM hour, or a repeated
hour on an ordinary day). The checks that cannot fail a whole file are `Issue`s on the result. Three real-time products
(interface flows, PAR flows, real-time constraints) really do repeat a stamp around RTD-CAM runs, so they pass
`repeats="issue"`: every row is kept, in file order, with an Issue; `latest_per_stamp` gives the one row to use. A row
that is an exact copy of another (same series, end and cells) adds nothing and is read once, at its last place in the
file. Not on the fall-back day in a file with no zone column: there a copy of a repeated-hour row cannot be told from
the same cells in the other pass, so the passes are read by order first and a third appearance is refused. A keyless
instant series (Lake Erie in real time) is checked for repeated stamps too.
"""
from __future__ import annotations

import csv
import io
import math
import re
import zipfile
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Literal

from chatlmp_markets import timeline as tl

BASE = "EPT"  # timeline base of every NYISO file except the masked bids (UTC)
UTC = timezone.utc

Stamp = Literal["begin", "end", "instant"]
_KIND = {300: tl.FIVE_MIN, 900: tl.FIFTEEN_MIN, 3600: tl.HOURLY}


class AdapterError(ValueError):
    """A file that cannot be read as the product it claims to be: what, where, and why."""


@dataclass(frozen=True)
class Issue:
    """Something wrong with a file that does not stop it being read (a missing interval, an off-grid stamp)."""

    kind: str
    detail: str
    key: str | None = None


# ---- file names ------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class FileName:
    """What a file's name says: the dataset name, the delivery day (the month's first day for a monthly zip; None
    for a snapshot), the form (module docstring), the hour block, and the version (`"prev"` for superseded prices)."""

    name: str
    dataset: str
    day: date | None
    form: Literal["daily", "monthly", "oasis", "current", "snapshot"]
    block: tuple[int, int] | None = None
    version: str | None = None


_DAILY = re.compile(r"^(?P<day>\d{8})(?P<ds>[A-Za-z_]+?)(?:_hb(?P<b0>\d\d)_hb(?P<b1>\d\d))?\.(?:csv|txt)$")
_MONTHLY = re.compile(r"^(?P<day>\d{6}01)(?P<ds>[A-Za-z_]+?)(?:_hb(?P<b0>\d\d)_hb(?P<b1>\d\d))?_(?:csv|txt)"
                      r"(?P<prev>_prev)?\.zip$")
_OASIS = re.compile(r"^(?P<ds>[A-Za-z_]+)-(?P<day>\d{8})\.csv$")
_CURRENT = re.compile(r"^current(?P<ds>[A-Za-z_]*)\.csv$")
_SNAPSHOT = re.compile(r"^(?P<ds>[A-Za-z_\-]+)\.csv$")


def _ymd(s: str, name: str) -> date:
    try:
        return datetime.strptime(s, "%Y%m%d").date()
    except ValueError as e:
        raise AdapterError(f"{name}: {s!r} is not a YYYYMMDD day") from e


def parse_name(name: str) -> FileName:
    """The parts of a NYISO file name (module docstring, "File names"). An unrecognized name is an `AdapterError`."""
    base = Path(name).name
    for rx, form in ((_MONTHLY, "monthly"), (_DAILY, "daily"), (_OASIS, "oasis")):
        m = rx.match(base)
        if m:
            block = (int(m["b0"]), int(m["b1"])) if m.groupdict().get("b0") else None
            if block and not (0 <= block[0] <= block[1] <= 23):
                raise AdapterError(f"{base}: hour block hb{m['b0']}_hb{m['b1']} is not within 00..23")
            version = "prev" if m.groupdict().get("prev") else None
            return FileName(base, m["ds"], _ymd(m["day"], base), form, block, version)
    m = _CURRENT.match(base)
    if m:
        return FileName(base, m["ds"] or "current", None, "current")
    m = _SNAPSHOT.match(base)
    if m:
        return FileName(base, m["ds"], None, "snapshot")
    raise AdapterError(f"{base}: not a NYISO file name (daily, monthly zip, oasis, current or snapshot form)")


# ---- reading ---------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Raw:
    """A file's text members: (member name, text). A plain CSV has one member, named after the file."""

    name: str
    members: tuple[tuple[str, str], ...]


def load(source, name: str | None = None) -> Raw:
    """A path, bytes or text as `Raw`. A zip's CSV and TXT members are read in name order."""
    if isinstance(source, (str, Path)) and not (isinstance(source, str) and "\n" in source):
        p = Path(source)
        data = p.read_bytes()
        name = name or p.name
    elif isinstance(source, bytes):
        data = source
    elif isinstance(source, str):
        data = source.encode("utf-8")
    else:
        raise TypeError(f"read a path, bytes or text, not {type(source).__name__}")
    name = name or "<memory>"
    if data[:4] == b"PK\x03\x04":
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                bad = z.testzip()
                if bad is not None:
                    raise AdapterError(f"{name}: zip member {bad} is corrupt")
                members = tuple((n, _text(z.read(n), f"{name}:{n}")) for n in sorted(z.namelist())
                                if n.lower().endswith((".csv", ".txt")))
        except zipfile.BadZipFile as e:
            raise AdapterError(f"{name}: not a whole zip file ({e})") from e
        if not members:
            raise AdapterError(f"{name}: the zip holds no CSV member")
        return Raw(name, members)
    return Raw(name, ((name, _text(data, name)),))


def _text(data: bytes, name: str) -> str:
    if data.lstrip()[:15].lower().startswith((b"<!doctype", b"<html")):
        raise AdapterError(f"{name}: an HTML page, not a data file (a 404 page saved as the file?)")
    try:
        t = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        t = data.decode("latin-1")
    return t.replace("\r\n", "\n").replace("\r", "\n")


def cells(text: str, name: str = "<file>") -> Iterator[list[str]]:
    """CSV rows with every cell stripped of padding; blank lines skipped. A file the CSV reader cannot read (a field
    over its limit, say) is an `AdapterError` naming the file, like any other bad file."""
    try:
        for row in csv.reader(io.StringIO(text), skipinitialspace=True):
            if not row or all(not c.strip() for c in row):
                continue
            yield [c.strip() for c in row]
    except csv.Error as e:
        raise AdapterError(f"{name}: cannot be read as CSV ({e})") from e


def norm(h: str) -> str:
    """A header cell compared loosely: case, spacing and padding ignored."""
    return re.sub(r"\s+", " ", h.strip().strip('"')).lower()


@dataclass(frozen=True)
class Header:
    """Where each wanted field sits in a file's header row."""

    index: dict[str, int]
    width: int
    line: int


def find_header(rows: Sequence[list[str]], want: dict[str, Sequence[str] | str], optional: dict | None = None,
                name: str = "<file>", search: int = 5) -> Header:
    """Find the header row among the first `search` rows: the first row holding every wanted column (each field may
    accept several spellings). Raise `AdapterError` naming the columns that are missing."""
    optional = optional or {}
    best = None
    for li, row in enumerate(rows[:search]):
        normed = [norm(c) for c in row]
        idx, missing = {}, []
        for f, names in {**want, **optional}.items():
            names = (names,) if isinstance(names, str) else tuple(names)
            hit = next((normed.index(norm(n)) for n in names if norm(n) in normed), None)
            if hit is None:
                if f in want:
                    missing.append(names[0])
            else:
                idx[f] = hit
        if not missing:
            return Header(idx, len(row), li)
        if best is None or len(missing) < len(best[1]):
            best = (li, missing)
    raise AdapterError(f"{name}: no header row with the columns {', '.join(map(repr, best[1] if best else want))}")


@dataclass
class Rows:
    """A member's data rows as {field: cell}, each with its 1-based line number."""

    member: str
    header: Header
    rows: list[tuple[int, dict[str, str]]] = field(default_factory=list)


def table(raw: Raw, want: dict, optional: dict | None = None, *, positional: Sequence[str] | None = None) -> list[Rows]:
    """Every member of `raw` as `Rows`. With `positional` the file has no header and the fields sit in that order.
    A row shorter than the header (a truncated file) is an `AdapterError`."""
    out = []
    for member, text in raw.members:
        rows = list(cells(text, member))
        if not rows:
            raise AdapterError(f"{member}: empty file")
        if positional is not None:
            hdr = Header({f: i for i, f in enumerate(positional)}, len(positional), -1)
            if norm(rows[0][0]) in ("time stamp", "timestamp"):  # a header after all
                hdr = find_header(rows, {f: f for f in positional}, name=member)
        else:
            hdr = find_header(rows, want, optional, name=member)
        need = max(hdr.index.values()) + 1
        rs = Rows(member, hdr)
        for li, row in enumerate(rows[hdr.line + 1:], start=hdr.line + 2):
            if len(row) < need:
                raise AdapterError(f"{member} line {li}: {len(row)} cells where the header has {hdr.width} "
                                   "(a truncated file?)")
            rs.rows.append((li, {f: row[i] for f, i in hdr.index.items()}))
        if not rs.rows:
            raise AdapterError(f"{member}: a header but no data rows")
        out.append(rs)
    return out


def num(v: str, where: str, *, blank: bool = False) -> float | None:
    """A numeric cell; NYISO writes `.00` for zero in the bid files. Blank is None when allowed."""
    s = v.strip().strip('"')
    if s in ("", "-"):
        if blank:
            return None
        raise AdapterError(f"{where}: empty where a number is required")
    try:
        x = float(s.replace(",", ""))
    except ValueError as e:
        raise AdapterError(f"{where}: {v!r} is not a number") from e
    if not math.isfinite(x):  # `nan`, `inf`, or a cell like 1e999: never a priced value in a posted file
        raise AdapterError(f"{where}: {v!r} is not a finite number")
    return x


def integer(v: str, where: str, *, blank: bool = False) -> int | None:
    x = num(v, where, blank=blank)
    if x is None:
        return None
    if x != int(x):
        raise AdapterError(f"{where}: {v!r} is not a whole number")
    return int(x)


# ---- time ------------------------------------------------------------------------------------------------------
_FORMATS = ("%m/%d/%Y %H:%M:%S", "%m/%d/%Y %H:%M", "%d-%b-%Y %H:%M", "%d-%b-%Y %H:%M:%S", "%d%b%Y:%H:%M:%S",
            "%m/%d/%Y")


def wall(v: str, where: str) -> datetime:
    """A NYISO wall-clock stamp as a naive datetime (the formats of every product this package reads)."""
    s = v.strip().strip('"')
    for f in _FORMATS:
        try:
            return datetime.strptime(s, f)
        except ValueError:
            pass
    raise AdapterError(f"{where}: {v!r} is not a NYISO time stamp")


def _gap_start(w: datetime) -> bool:
    """Whether `w` is exactly the first skipped wall time of a spring-forward day."""
    return tl.classify(w, BASE) == "nonexistent" and tl.classify(w - timedelta(seconds=1), BASE) == "unique"


def passes_by_order(walls: Sequence[datetime], base: str, keys: Sequence | None) -> list[bool]:
    """`repeated` flags (True: the standard-time pass) of a file with no zone column, from its rows' own order per key:
    the shared rule (`timeline.flags_by_order`: a wall time's second appearance is the second pass), and a wall time
    that steps back inside the repeated hour starts the second pass, so every later row of that hour in the series is
    standard time. The step matters where a series lacks a daylight row (the flow files miss stamps): its lone
    standard-time twin would otherwise be the wall time's first appearance, read as daylight time, an hour early."""
    flags = tl.flags_by_order(list(walls), base, list(keys) if keys is not None else None)
    latest: dict = {}  # per key: the latest wall time of the repeated hour seen in the first pass
    second: set = set()
    kinds: dict[datetime, str] = {}
    for i, w in enumerate(walls):
        if (kinds.get(w) or kinds.setdefault(w, tl.classify(w, base))) != "ambiguous":
            continue
        k = keys[i] if keys is not None else None
        if k not in second and k in latest and w < latest[k]:
            second.add(k)
        if k in second:
            flags[i] = True
        else:
            latest[k] = max(w, latest.get(k, w))
    return flags


def instants(walls: Sequence[datetime], keys: Sequence | None, zones: Sequence[str] | None, *, end_stamped: bool,
             where: Sequence[str], base: str = BASE) -> list[datetime]:
    """The UTC instants of a file's stamps, in file order: by the zone column when there is one, else by order per
    key on the repeated hour. Errors name the line."""
    out: list[datetime] = []
    if base == "UTC":
        return [w.replace(tzinfo=UTC) for w in walls]
    flags = None
    if zones is None:
        try:
            flags = passes_by_order(walls, base, keys)
        except tl.TimeError as e:
            raise AdapterError(f"{where[0].split(' line')[0]}: {e}") from e
    for i, w in enumerate(walls):
        try:
            if end_stamped and _gap_start(w):
                out.append(tl.to_utc(w, base, nonexistent="shift_forward"))
            elif zones is not None:
                out.append(tl.to_utc_abbrev(w, base, zones[i]))
            else:
                out.append(tl.to_utc(w, base, repeated=flags[i]))
        except tl.TimeError as e:
            raise AdapterError(f"{where[i]}: {e}") from e
    return out


def day_bounds(day: date, base: str = BASE) -> tuple[datetime, datetime]:
    """UTC start and end of an operating day."""
    return tl.day_start(day, base), tl.day_start(day + timedelta(days=1), base)


def series_issues(points: Iterable[tuple[str, datetime]], day: date | None, seconds: int, *,
                  base: str = BASE, irregular: bool = False, name: str = "<file>",
                  repeats: Literal["error", "issue"] = "error") -> list[Issue]:
    """Per key: a repeated interval end is an `AdapterError` (with `repeats="issue"`, an `Issue` "repeated", for the
    products that really repeat a stamp); intervals of the day's regular grid that are missing are an `Issue`
    ("missing"), as are off-grid ends of a regular product ("off_grid"). Irregular products (RTD with its RTD-CAM
    intervals) are checked for the grid points only, since the CAM ends are extra."""
    by: dict[str, list[datetime]] = {}
    for k, t in points:
        by.setdefault(k, []).append(t)
    issues: list[Issue] = []
    grid = None
    if day is not None and seconds:
        a, b = day_bounds(day, base)
        grid = {iv.end for iv in tl.grid(a, b, _KIND[seconds])}
    for k, ts in by.items():
        seen: set[datetime] = set()
        again: list[datetime] = []
        for t in ts:
            if t in seen:
                if repeats == "error":
                    raise AdapterError(f"{name}: {k!r} has interval ending {t.isoformat()} twice (a repeated hour?)")
                again.append(t)
            seen.add(t)
        if again:
            issues.append(Issue("repeated", f"{len(again)} stamp(s) posted more than once, first ending "
                                            f"{min(again).isoformat()}", k))
        if grid is None:
            continue
        miss = sorted(grid - seen)
        if miss:
            issues.append(Issue("missing", f"{len(miss)} interval(s) missing, first ending {miss[0].isoformat()}",
                                k))
        if not irregular:
            off = sorted(seen - grid)
            if off:
                issues.append(Issue("off_grid", f"{len(off)} interval end(s) outside the day's grid, first "
                                                f"{off[0].isoformat()}", k))
    return issues


def collapse_issues(issues: Iterable[Issue]) -> list[Issue]:
    """One Issue per (kind, detail) where many keys say the same thing (the flow files lose the same stamps at every
    interface), its key naming how many and the first. Issues with a detail of their own pass through."""
    groups: dict[tuple[str, str], list[Issue]] = {}
    for i in issues:
        groups.setdefault((i.kind, i.detail), []).append(i)
    return [g[0] if len(g) == 1 else Issue(g[0].kind, g[0].detail, f"{len(g)} series, first {g[0].key}")
            for g in groups.values()]


def latest_per_stamp(records: Iterable, key) -> tuple:
    """The file's last row of each (`key(record)`, interval end): the one row to use where a product repeats a stamp
    (`repeats="issue"`). Order of first appearance."""
    out: dict = {}
    for r in records:
        out[(key(r), r.interval_end)] = r
    return tuple(out.values())


def irregular_seconds(ends: Sequence[datetime], start: datetime, nominal: int, name: str,
                      key: str) -> tuple[list[int], list[Issue]]:
    """The length of each interval of an end-stamped irregular series (RTD with RTD-CAM): from the previous end, the
    first from the day's start. A step over 1.5 × nominal is a missing interval: it gets the nominal length and an
    Issue, so a hole never stretches a price over time it did not cover."""
    out, issues, prev = [], [], start
    for t in ends:
        s = int((t - prev).total_seconds())
        if s <= 0:
            raise AdapterError(f"{name}: {key!r} interval ending {t.isoformat()} is not after the one before")
        if s > 1.5 * nominal:
            issues.append(Issue("gap", f"{s} s between interval ends at {t.isoformat()}: an interval is missing",
                                key))
            s = nominal
        out.append(s)
        prev = t
    return out, issues


@dataclass(frozen=True)
class Table:
    """An adapter's result: the product, the file name parts, the typed records in file order, the issues, and
    where the format knowledge comes from (`"file"`: the layout of NYISO's posted files; `"reference-client"`: the
    column names of a public client's code, not yet seen in a file)."""

    product: str
    file: FileName | None
    records: tuple
    issues: tuple[Issue, ...] = ()
    evidence: Literal["file", "reference-client"] = "file"

    @property
    def ok(self) -> bool:
        return not self.issues

    def __len__(self) -> int:
        return len(self.records)


def file_name(raw: Raw) -> FileName | None:
    """What the file's name says; for a zip whose own name is not NYISO's (saved under another name), its one
    member's name."""
    for candidate in (raw.name, *(m for m, _ in raw.members[:1] if len(raw.members) == 1)):
        try:
            return parse_name(candidate)
        except AdapterError:
            continue
    return None


# ---- timed rows: the common path of every time-stamped product --------------------------------------------------
@dataclass(frozen=True)
class Timed:
    """One data row with its canonical interval end, its length in seconds (0 for an instant), its series key, and
    where it came from (`member line n`)."""

    f: dict[str, str]
    end: datetime
    seconds: int
    key: str
    where: str


TIME = ("Time Stamp", "Timestamp")
ZONE = ("Time Zone",)


def timed_rows(source, *, want: dict, optional: dict | None = None, stamp: Stamp, seconds: int,
               key: Sequence[str] = (), irregular: bool = False, base: str = BASE,
               positional: Sequence[str] | None = None, grid: bool = True, name: str | None = None,
               repeats: Literal["error", "issue"] = "error") -> tuple[list[Timed], list[Issue], FileName | None]:
    """Read a time-stamped NYISO file: the `time` field (and an optional `Time Zone` column) becomes canonical UTC
    interval ends, per `stamp` and `seconds` (module docstring, "Time"). `key` names the fields one series is keyed
    by (a location, a constraint). With `grid`, each member covering one day is checked against the day's grid."""
    raw = source if isinstance(source, Raw) else load(source, name)
    fname = file_name(raw)
    want = {"time": TIME, **want}
    optional = {"tz": ZONE, **(optional or {})}
    out: list[Timed] = []
    issues: list[Issue] = []
    for rs in table(raw, want, optional, positional=positional):
        mname = parse_name(rs.member) if _named(rs.member) else fname
        walls, keys, zones, wheres = [], [], [], []
        for li, f in rs.rows:
            w = f"{rs.member} line {li}"
            walls.append(wall(f["time"], w))
            keys.append("|".join(f[k] for k in key) if key else "")
            zones.append(f.get("tz", ""))
            wheres.append(w)
        has_zone = "tz" in rs.header.index and all(z.strip() for z in zones)
        inst = instants(walls, keys, zones if has_zone else None, end_stamped=stamp == "end", where=wheres,
                        base=base)
        if stamp == "begin":
            ends = [t + timedelta(seconds=seconds) for t in inst]
        else:
            ends = inst
        day = mname.day if mname and mname.form in ("daily", "oasis") and mname.block is None else None
        if day is None and ends:
            day = tl.operating_day(ends[0], base) if stamp != "instant" else \
                (ends[0].astimezone(tl.base(base).tz).date())
        if repeats == "issue":  # an exact copy of another row (same series, end and cells) says nothing new: the
            seen_rows: set = set()  # file's last copy is kept, so `latest_per_stamp` still reads the file's last row
            keep = []
            for i in range(len(ends) - 1, -1, -1):
                sig = (keys[i], ends[i], tuple(sorted(rs.rows[i][1].items())))
                if sig not in seen_rows:
                    seen_rows.add(sig)
                    keep.append(i)
            keep.reverse()
            if len(keep) < len(ends):
                rs.rows = [rs.rows[i] for i in keep]
                ends, keys, wheres = [ends[i] for i in keep], [keys[i] for i in keep], [wheres[i] for i in keep]
        lens = [seconds if stamp != "instant" else 0] * len(ends)
        if irregular and stamp == "end":
            block = mname is not None and mname.block is not None
            pos: dict[str, list[int]] = {}
            for i, k in enumerate(keys):
                pos.setdefault(k, []).append(i)
            for k, idx in pos.items():
                # a day file starts at local midnight; an hour block's first interval is taken as nominal
                start = ends[idx[0]] - timedelta(seconds=seconds) if block else tl.day_start(day, base)
                ls, iss = irregular_seconds([ends[i] for i in idx], start, seconds, rs.member, k or "<all>")
                issues.extend(iss)
                for i, s in zip(idx, ls):
                    lens[i] = s
        if grid and stamp != "instant" and (mname is None or mname.block is None):
            issues.extend(series_issues(zip((k or "<all>" for k in keys), ends), day, seconds, base=base,
                                        irregular=irregular, name=rs.member, repeats=repeats))
        else:  # no grid: a repeated stamp of one series is still checked (an instant series too)
            issues.extend(series_issues(zip((k or "<all>" for k in keys), ends), None, 0, base=base, name=rs.member,
                                        repeats=repeats))
        out.extend(Timed(f, e, s, k, w) for (li, f), e, s, k, w in zip(rs.rows, ends, lens, keys, wheres))
    return out, issues, fname


def _named(member: str) -> bool:
    try:
        parse_name(member)
        return True
    except AdapterError:
        return False
