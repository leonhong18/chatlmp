"""Reading the NYISO files you saved and filed (`chatlmp nyiso import`, `files.py`): `<root>/<product>/<YYYY-MM-DD>/<name>`,
read and never written. A product's day is that folder; a monthly zip is `<root>/<product>.month/<YYYY-MM-01>/<name>`.
Hour blocks of one day are read together.

    a = Archive(root)
    a.days("dam-lbmp-gen")                  # days with files
    a.table("dam-lbmp-gen", day)            # the Table of that day (None when there is no file), or the monthly zip's
    a.month_table("bids-gen", day)          # the bid-file month that holds `day`, records kept whole

**One version per file.** NYISO corrects a posted file under the same name, and the import keeps the new bytes
beside the old as `<stem>__<sha12>.<ext>` (`files.py`), so no version overwrites another. A day folder is read one file
per original name (`files.original_name`): the newest (`files.in_force_files`, by modification time, never by a time
stamp inside the file, which a repeated fall-back hour would collapse). The copies left out are an `Issue` of kind
`superseded` on the table. Hour-block files keep their own names, so a day's blocks are all read.

**A day's rows by its operating day.** A product's day is the operating day its records' interval ends fall in (an end
at local midnight belongs to the day before), on the daily path as on the monthly one. Every daily file holds exactly
its own day except the real-time constraints (`NEXT_DAY_END`): NYISO stamps them 00:00 to 23:55 as interval ends
(`data/constraints.py`), so day D's file starts with the day before's last interval and D's own last interval, ending at
its midnight, is the first row of D+1's file. `table` reads D's file (or its month zip) by operating day and takes from
D+1's file only the rows ending at D's midnight; a month zip that already holds D+1's member gives them itself. With D+1
not recorded yet, or not readable, an Issue "missing" says the last interval is unread (D+1's damage never fails D).

**Real-time advisory rows.** A real-time LBMP file downloaded during its operating day holds RTC advisory prices for
the intervals after the download. A kept file's modification time is when it was saved (`files.py` keeps it), so the
RTD files are read with it as `as_of` (`data.lbmp`): the rows after it are `advisory`, which every reader of prices
leaves out. (The import already skips a daily real-time file saved before its day ended; this still matters for the
monthly zip of a month in progress.)

`root` defaults to `files.files_root()`: `$CHATLMP_NYISO_ARCHIVE`, else `<data>/nyiso/files`.
"""
from __future__ import annotations

import datetime as dt
import functools
import re
import zipfile
from pathlib import Path

from chatlmp_markets import timeline as tl
from chatlmp_markets.backcast.stamps import content_hash

from .. import data
from .. import files as _files
from ..data._base import AdapterError, Issue, Table
from ..files import ARCHIVE_ENV, files_root, in_force_files, original_name

__all__ = ["ADVISORY_PRODUCTS", "ARCHIVE_ENV", "Archive", "NEXT_DAY_END", "data_dir", "default_root"]
# The RTD products whose file carries RTC advisory rows after its fetch time (`data.lbmp`): the daily file, and the
# monthly zip of a month still in progress.
ADVISORY_PRODUCTS = ("rt-lbmp-zone", "rt-lbmp-gen", "rt-lbmp-zone.month", "rt-lbmp-gen.month")
# The products whose day file of D holds the previous day's last interval and not D's own (module docstring).
NEXT_DAY_END = ("rt-constraints",)


def data_dir() -> Path:
    """Chat LMP's data folder (`files.data_dir`)."""
    return _files.data_dir()


def default_root() -> Path:
    """Where the filed files are read from (`files.files_root`)."""
    return files_root()


def _day_dir(path: Path) -> dt.date | None:
    try:
        return dt.date.fromisoformat(path.name)
    except ValueError:
        return None


class Archive:
    """The recorded files of one root (module docstring)."""

    def __init__(self, root: str | Path | None = None):
        self.root = Path(root) if root is not None else default_root()

    def days(self, product: str) -> list[dt.date]:
        """The days with at least one usable file of `product`, or that a recorded monthly zip holds, oldest first."""
        base = self.root / product
        out = self._month_days(product)
        if base.is_dir():
            out |= {d for d in (_day_dir(p) for p in base.iterdir() if p.is_dir())
                    if d is not None and self._files(product, d)}
        return sorted(out)

    def _month_days(self, product: str) -> set[dt.date]:
        """The days a `<product>.month` zip holds, from its member names (`YYYYMMDD<name>.csv`): nothing is parsed."""
        base = self.root / f"{product}.month"
        if not base.is_dir():
            return set()
        out: set[dt.date] = set()
        for month in filter(None, (_day_dir(p) for p in base.iterdir() if p.is_dir())):
            for f in self._files(f"{product}.month", month):
                try:
                    with zipfile.ZipFile(f) as z:
                        names = z.namelist()
                except (zipfile.BadZipFile, OSError):
                    continue
                for name in names:
                    hit = re.match(r"(\d{4})(\d{2})(\d{2})", Path(name).name)
                    if hit:
                        try:
                            out.add(dt.date(*map(int, hit.groups())))
                        except ValueError:
                            continue
        return out

    def _files(self, product: str, day: dt.date) -> tuple[Path, ...]:
        """The files in force: one per original name, the newest filing (module docstring)."""
        return tuple(in_force_files(_filed(self.root / product / day.isoformat())))

    def _parse(self, product: str, files: tuple[Path, ...]) -> Table | None:
        if not files:
            return None
        tables = [_read(product, f) for f in files]
        records = tuple(r for t in tables for r in t.records)
        issues = tuple(i for t in tables for i in t.issues) + _superseded(files)
        return Table(product, tables[0].file, records, issues, tables[0].evidence)

    def _read_files(self, product: str, day: dt.date, month: bool = False) -> tuple[Path, ...]:
        """The files behind `table` (`month`: `month_table`): the day's, else its month's zip; for a `NEXT_DAY_END`
        product the next day's too."""
        files = self._files(product, day.replace(day=1) if month else day)
        if not files and not month:
            files = self._files(f"{product}.month", day.replace(day=1))
        if product in NEXT_DAY_END and not month and files:
            nxt = day + dt.timedelta(days=1)
            more = self._files(product, nxt) or self._files(f"{product}.month", nxt.replace(day=1))
            files += tuple(f for f in more if f not in files)
        return files

    def content(self, product: str, day: dt.date, *, month: bool = False) -> list:
        """(original name, content hash) of the files `table` or `month_table` reads: what a stored result was computed
        from, by content, so the same bytes filed again are the same input."""
        return [[original_name(f.name), content_hash(f)] for f in self._read_files(product, day, month)]

    def _holding(self, product: str, day: dt.date) -> tuple[Table | None, tuple[Path, ...]]:
        """The table of the files filed for `day` (else its month's zip, whole) and those files, nothing filtered."""
        files = self._files(product, day)
        if not files:
            files = self._files(f"{product}.month", day.replace(day=1))
            return self._parse(f"{product}.month", files), files
        return self._parse(product, files), files

    def table(self, product: str, day: dt.date) -> Table | None:
        """`product`'s records of operating day `day`: the day's files, else that day's records of the monthly zip; for
        a `NEXT_DAY_END` product, the day's rows of its own file and of the next day's (module docstring)."""
        if product in NEXT_DAY_END:
            return self._spanning(product, day)
        got = self._parse(product, self._files(product, day))
        if got is not None:
            return got
        month = day.replace(day=1)
        whole = self._parse(f"{product}.month", self._files(f"{product}.month", month))
        if whole is None:
            return None
        kept = tuple(r for r in whole.records if tl.operating_day(r.interval_end, "EPT") == day)
        return Table(product, whole.file, kept, whole.issues, whole.evidence)

    def _spanning(self, product: str, day: dt.date) -> Table | None:
        """Day D's rows: its own file's (or its month zip's) by operating day, and the rows ending at D's midnight
        from D+1's file, unless D's month zip already holds D+1's file. D+1 not recorded, or not readable, is an
        Issue on D (its last interval is unread), never D's failure."""
        own, files = self._holding(product, day)
        if own is None:
            return None
        nxt_day = day + dt.timedelta(days=1)
        kept = [r for r in own.records if tl.operating_day(r.interval_end, "EPT") == day]
        issues = own.issues
        from_month = not self._files(product, day)
        if not (from_month and nxt_day.month == day.month and nxt_day in self._month_days(product)):
            end = tl.day_start(nxt_day, "EPT")
            why = None
            try:
                nxt, nxt_files = self._holding(product, nxt_day)
            except AdapterError as e:
                nxt, why = None, f"cannot be read ({e})"
            if nxt is None or nxt_files == files:  # the same month zip, which does not hold D+1 yet
                why = why or "is not recorded"
            else:
                kept += [r for r in nxt.records if r.interval_end == end]
            if why:
                issues += (Issue("missing", f"the interval ending at the day's midnight is the first row of {nxt_day}'s "
                                            f"file, which {why}: a constraint binding in the day's last interval is not "
                                            "read", product),)
        return Table(product, own.file, tuple(kept), issues, own.evidence)

    def month_table(self, product: str, day: dt.date) -> Table | None:
        """A monthly product (the masked bids) for the month holding `day`, read whole."""
        return self._parse(product, self._files(product, day.replace(day=1)))

    def snapshot(self, product: str, day: dt.date | None = None) -> Table | None:
        """The snapshot of `product` on or before `day` (default: the latest one recorded)."""
        days = [d for d in self.days(product) if day is None or d <= day]
        return self._parse(product, self._files(product, days[-1])) if days else None

    def stamp(self, product: str, day: dt.date, *, month: bool = False) -> list:
        """(name, size, mtime) of the files behind `table` or `month_table`, for the stamp of what a rung read."""
        return [[f.name, f.stat().st_size, f.stat().st_mtime_ns] for f in self._read_files(product, day, month)]


def _filed(folder: Path) -> tuple[Path, ...]:
    """Every filed file of a day folder, superseded versions included (no hidden, `.part` or `.tmp` file)."""
    if not folder.is_dir():
        return ()
    return tuple(sorted(f for f in folder.iterdir() if f.is_file() and not f.name.startswith(".")
                        and not f.name.endswith((".part", ".tmp"))))


def _superseded(files: tuple[Path, ...]) -> tuple[Issue, ...]:
    """One `superseded` issue per original name whose earlier filings `files` (the ones in force) leave out."""
    kept = set(files)
    by: dict[str, list[str]] = {}
    for f in _filed(files[0].parent):
        if f not in kept:
            by.setdefault(original_name(f.name), []).append(f.name)
    return tuple(Issue("superseded", f"{len(names)} earlier filing(s) of {name} left out ({', '.join(sorted(names))}): "
                                     "the newest filing is read", name) for name, names in sorted(by.items()))


@functools.lru_cache(maxsize=256)
def _parsed(product: str, path: Path, stamp: tuple[int, int]) -> Table:
    kw = {"name": original_name(path.name)}
    if product in ADVISORY_PRODUCTS:  # the filing time is when the file was fetched (module docstring)
        kw["as_of"] = dt.datetime.fromtimestamp(stamp[1] / 1e9, dt.timezone.utc)
    return data.parse(product, path, **kw)


def _read(product: str, path: Path) -> Table:
    """A recorded file, parsed once per version: a file replaced in place has a new size or mtime, so a long-lived server
    reads it again."""
    st = path.stat()
    return _parsed(product, path, (st.st_size, st.st_mtime_ns))
