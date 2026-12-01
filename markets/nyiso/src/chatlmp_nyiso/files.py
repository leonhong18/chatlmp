"""NYISO files you saved yourself: where they are kept, how a re-posted file is versioned, and how a download is filed.

This package fetches nothing. You download NYISO's public files yourself, under NYISO's terms, and file them:

    chatlmp nyiso import --files ~/Downloads/nyiso          # a folder (walked) or single files
    import_files(["~/Downloads/20261105damlbmp_gen.csv"])    # the same from Python: one ImportRow per file

**Layout.** `files_root()` is `$CHATLMP_NYISO_ARCHIVE` when set, else `<data>/nyiso/files` (`data_home()`, beside the
back-cast store and the node registry), `<data>` being the core's data directory (`chatlmp.config.DATA`). It is never
inside `<data>/markets/nyiso`, the network release's asset folder, which a fetch or a local build replaces whole. A file is kept at `<root>/<product>/<YYYY-MM-DD>/<name>`: `<product>` is
the folder the readers read (`data.ADAPTERS`), the day its delivery day. A daily product's monthly zip goes under
`<product>.month/<YYYY-MM-01>/`, the masked bid zips under their product and month, and a list that carries no date (a
snapshot: the generator, load and transmission-node lists, the subzone table) under the day it is imported, on the
Eastern prevailing time clock (`America/New_York`), NYISO's own.

**Names.** A daily file is recognised under either host's name: `20261105damlbmp_zone.csv` (mis.nyiso.com) or
`damlbmp_zone-20261105.csv` (the object store); a monthly zip as `20261101damlbmp_zone_csv.zip`; the bid zips as
`20260701biddata_genbids_csv.zip`; a snapshot by its file name. A file whose header does not start with the product's
columns, an empty file, a saved web page or a broken zip is skipped with the reason, and so is a name no product takes.

**A day in progress.** A real-time daily file (`IN_PROGRESS`) is posted as its day goes, so one saved before its
operating day ended (Eastern time; its modification time is when it was saved) holds only part of the day, and its
last rows are RTC advisory prices: it is skipped, with the reason. Download it again once the day is over.

**Versions.** NYISO corrects a posted file under the same name. New bytes under a name already filed for that day are
kept beside the old as `<stem>__<sha12>.<ext>` (`<stem>` is the name up to its first dot, `<sha12>` the first twelve hex
digits of the file's SHA-256), so no version overwrites another. `original_name` takes the suffix off again, and
`in_force_files` picks, per folder and original name, the newest by modification time (the suffixed name on a tie). A
filed copy keeps the modification time of the file you saved, so the newest download is the one in force, and the
readers take that time as when the file was fetched.

**Safety.** The file you give is only read: never modified, moved or deleted. A copy is written as `.<name>.part`,
flushed to disk and renamed into place, so a reader never sees half a file. Symbolic links are skipped. Nothing here
touches the network. This module names NYISO's products, days and checks; the filing itself (atomic copies, versions,
the walk) is the markets' shared `chatlmp_markets.files`. Standard library only, plus that module, the core's data
directory and its test-hook point (`nyiso.import.part`: the copy written, not yet in place).
"""
from __future__ import annotations

import csv
import datetime as dt
import re
import zipfile
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo

from chatlmp_markets import files as shared
from chatlmp_markets.files import STATUSES, ImportRow, in_force_files, original_name, versioned_name

ARCHIVE_ENV = shared.archive_env("nyiso")  # CHATLMP_NYISO_ARCHIVE
EASTERN = ZoneInfo("America/New_York")
# The terms of the files you downloaded from NYISO, as a result's `provenance.terms` names them (`NyisoData.terms`):
# NYISO's Legal Notice as read on the date given (`params/data_hosts.csv`), which licenses none of the site's content and
# leaves redistribution unsettled.
TERMS_CODE = "nyiso-user-files@2026-11-07"
# The same terms in words, on every result that may show figures read from those files (`NyisoData.credit`, the NYISO
# ops that read them).
TERMS_NOTE = ("Figures read from the NYISO files you downloaded are under NYISO's Legal Notice, which gives no licence "
              "in its site's content: treat redistributing them as unsettled.")
_sha256 = shared.sha256


def data_dir() -> Path:
    """The core's data directory, read when called through the core's own config (`$CHATLMP_DATA` as it is now, else
    `chatlmp.config.DATA`), so a process that points it elsewhere after import is followed. Never the working
    directory."""
    return shared.data_dir(follow_env=True)


def data_home() -> Path:
    """`<data>/nyiso`: everything this package keeps (`files/`, `backcast/`, `nodes/`). It is outside the network
    release's asset folder `<data>/markets/nyiso`, which `chatlmp markets fetch nyiso` or a local `markets build`
    replaces whole."""
    return data_dir() / "nyiso"


def files_root() -> Path:
    """Where your NYISO files are kept: `$CHATLMP_NYISO_ARCHIVE`, else `<data>/nyiso/files`."""
    return shared.env_root(ARCHIVE_ENV, lambda: data_home() / "files")


# ---- names (ported from the file names NYISO posts under) ----------------------------------------------------------
# product: (file stem, also posted under the object store's `<stem>-<YYYYMMDD>.csv` name, posted as its day goes,
# leading header columns)
DAILY: dict[str, tuple[str, bool, bool, tuple[str, ...]]] = {
    "dam-lbmp-zone": ("damlbmp_zone", True, False, ("Time Stamp", "Name", "PTID")),
    "dam-lbmp-gen": ("damlbmp_gen", True, False, ("Time Stamp", "Name", "PTID")),
    "rt-lbmp-zone": ("realtime_zone", True, True, ("Time Stamp", "Name", "PTID")),
    "rt-lbmp-gen": ("realtime_gen", True, True, ("Time Stamp", "Name", "PTID")),
    "rt-tw-lbmp-zone": ("rtlbmp_zone", True, True, ("Time Stamp", "Name", "PTID")),
    "rt-tw-lbmp-gen": ("rtlbmp_gen", True, True, ("Time Stamp", "Name", "PTID")),
    "dam-refbus": ("damlbmp_gen_refbus", False, False, ()),
    "dam-asp": ("damasp", True, False, ("Time Stamp", "Time Zone", "Name", "PTID")),
    "rt-asp": ("rtasp", True, True, ("Time Stamp", "Time Zone", "Name", "PTID")),
    "dam-constraints": ("DAMLimitingConstraints", True, False, ("Time Stamp", "Time Zone", "Limiting Facility")),
    "rt-constraints": ("LimitingConstraints", True, True, ("Time Stamp", "Time Zone", "Limiting Facility")),
    "interface-flows": ("ExternalLimitsFlows", True, True, ("Timestamp", "Interface Name", "Point ID")),
    "par-flows": ("ParFlows", False, True, ("Timestamp", "Point ID", "Flow (MWH)")),
    "erie-rt": ("ErieCirculationRT", True, True, ()),
    "erie-da": ("ErieCirculationDA", True, False, ()),
    "outages-da": ("outSched", False, False, ("Timestamp", "PTID", "Equipment Name")),
    "isolf": ("isolf", True, False, ("Time Stamp",)),
    "rt-load": ("pal", True, True, ("Time Stamp",)),
    "rt-load-hourly": ("palIntegrated", True, True, ("Time Stamp",)),
    "zonal-bid-load": ("zonalBidLoad", False, False, ("Time Stamp", "Time Zone", "Name", "PTID")),
    "btm-da-forecast": ("btmdaforecast", True, False, ("Time Stamp",)),
    "btm-actual": ("BTMEstimatedActual", True, True, ("Time Stamp",)),
    "fuel-mix": ("rtfuelmix", False, True, ("Time Stamp",)),
    "op-commitments": ("OpInCommit", False, True, ("Insert Time",)),
}
# The real-time daily products, posted as their day goes: a file saved before its day ended is partial.
IN_PROGRESS = tuple(k for k, v in DAILY.items() if v[2])
# product: (monthly zip name after its `YYYYMM01`, leading header columns of its first CSV member)
MONTHLY: dict[str, tuple[str, tuple[str, ...]]] = {
    "bids-gen": ("biddata_genbids_csv.zip", ("Masked Gen ID", "Date Time")),
    "bids-uc": ("biddata_ucdata_csv.zip", ("Masked Gen ID", "Min Run Time")),
    "bids-load": ("biddata_loadbids_csv.zip", ("Masked Sink ID", "Date Time")),
    "bids-transaction": ("biddata_tranbids_csv.zip", ("Date Time", "Masked Source ID")),
}
# product: (file names, leading header columns). A snapshot carries no date: it is kept under the day it is imported.
SNAPSHOTS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "generators": (("generatorname.csv", "generator.csv"), ("Generator Name", "Generator PTID")),
    "load-names": (("load.csv",), ("Load Name", "PTID")),
    "transmission-nodes": (("activetransmissionnodes.csv",), ("Node Name", "PTID")),
    "subzones": (("tp.csv",), ("Transmission Owner", "Subzone")),
}


@dataclass(frozen=True)
class Rule:
    product: str
    pattern: re.Pattern
    header: tuple[str, ...]
    kind: str  # day | month | snapshot
    in_progress: bool = False


def _rules() -> tuple[Rule, ...]:
    out = []
    for key, (stem, store_name, going, header) in DAILY.items():
        s = re.escape(stem)
        forms = [rf"(?P<day>\d{{8}}){s}\.csv"] + ([rf"{s}-(?P<day2>\d{{8}})\.csv"] if store_name else [])
        out.append(Rule(key, re.compile("|".join(forms)), header, "day", going))
        out.append(Rule(f"{key}.month", re.compile(rf"(?P<day>\d{{6}})01{s}_csv\.zip"), header, "month"))
    for key, (tail, header) in MONTHLY.items():
        out.append(Rule(key, re.compile(rf"(?P<day>\d{{6}})01{re.escape(tail)}"), header, "month"))
    for key, (names, header) in SNAPSHOTS.items():
        out.append(Rule(key, re.compile("|".join(map(re.escape, names))), header, "snapshot"))
    return tuple(out)


RULES = _rules()


def recognise(name: str) -> tuple[Rule, dt.date | None] | None:
    """The product a file name belongs to and the delivery day it names (None for a snapshot), or None when no product
    takes the name. A monthly file's day is the first of its month."""
    hits = [(r, m) for r in RULES if (m := r.pattern.fullmatch(name))]
    if len(hits) != 1:
        return None
    rule, m = hits[0]
    if rule.kind == "snapshot":
        return rule, None
    g = m.group("day") or m.groupdict().get("day2")
    try:
        day = dt.datetime.strptime(g, "%Y%m" if rule.kind == "month" else "%Y%m%d").date()
    except (TypeError, ValueError):
        return None
    return rule, day


# ---- checks --------------------------------------------------------------------------------------------------------
def _first_line(path: Path) -> list[str] | None:
    """The cells of the CSV's first line (a zip's first CSV member), or None when there is none."""
    import io

    if path.name.lower().endswith(".zip"):
        with zipfile.ZipFile(path) as z:
            members = [n for n in z.namelist() if n.lower().endswith(".csv")]
            if not members:
                return None
            with z.open(members[0]) as f:
                return next(csv.reader(io.TextIOWrapper(f, encoding="utf-8-sig", errors="replace", newline="")), None)
    with open(path, encoding="utf-8-sig", errors="replace", newline="") as f:
        return next(csv.reader(f), None)


def _content_problem(path: Path, rule: Rule) -> str | None:
    """Why a file cannot be a whole NYISO file of `rule`'s product, or None."""
    size = path.stat().st_size
    if size == 0:
        return "the file is empty"
    with open(path, "rb") as f:
        head = f.read(512).lstrip().lower()
    if head.startswith((b"<!doctype html", b"<html")) or b"<html" in head[:200]:
        return "a saved web page (an error or login page), not a data file: download the file itself"
    if path.name.lower().endswith(".zip"):
        try:
            with zipfile.ZipFile(path) as z:
                bad = z.testzip()
        except (zipfile.BadZipFile, OSError) as e:
            return f"not a whole zip ({e}): download it again"
        if bad is not None:
            return f"a damaged zip (member {bad} fails its check): download it again"
    elif b"\x00" in head:
        return "binary bytes (NUL), not a CSV file"
    if rule.header:
        try:
            cells = _first_line(path)
        except (OSError, zipfile.BadZipFile, UnicodeError, ValueError, csv.Error) as e:
            return f"unreadable: {e}"
        if cells is None:
            return "no CSV line to read"
        want = list(rule.header)
        got = cells[:len(want)]
        if [c.strip() for c in got] != want:
            if any(_unprintable(c) for c in got):
                return f"its first line is not text (binary bytes), so not {rule.product}'s header {want}"
            shown = [c if len(c) <= 60 else c[:57] + "..." for c in got]
            return f"its header {shown} is not {rule.product}'s {want}"
    return None


def _unprintable(cell: str) -> bool:
    """Whether a decoded cell holds bytes that were not text: a replacement character or a control character."""
    return "�" in cell or any(ord(ch) < 32 and ch not in "\t\r\n" for ch in cell)


def _day_end(day: dt.date) -> dt.datetime:
    """When operating day `day` ends: the next midnight, Eastern prevailing time, as an aware time."""
    nxt = day + dt.timedelta(days=1)
    return dt.datetime(nxt.year, nxt.month, nxt.day, tzinfo=EASTERN)


def _too_early(path: Path, day: dt.date, now: dt.datetime) -> str | None:
    """Why a real-time daily file of `day` holds only part of its day, or None (module docstring, "A day in progress")."""
    ends = _day_end(day)
    saved = dt.datetime.fromtimestamp(path.stat().st_mtime, dt.timezone.utc)
    if now < ends:
        return (f"its operating day {day} has not ended (it ends {ends:%Y-%m-%d %H:%M %Z}): a real-time file of a day in "
                "progress holds only part of it; download it once the day is over")
    if saved < ends:
        return (f"saved {saved.astimezone(EASTERN):%Y-%m-%d %H:%M %Z}, before its operating day {day} ended: it holds "
                "only part of the day; download it again now that the day is over")
    return None


# ---- filing --------------------------------------------------------------------------------------------------------
def _classify(src: Path, now: dt.datetime) -> shared.Target | shared.Skip:
    """What `src` is: where it is kept, or why it is skipped (module docstring, "Names" and "A day in progress")."""
    if src.is_symlink():
        return shared.Skip("a symbolic link: give the file itself")
    if not src.is_file():
        return shared.Skip("not a file" if src.exists() else "no such file")
    hit = recognise(src.name)
    if hit is None:
        if original_name(src.name) != src.name:
            return shared.Skip("a kept version's name (`__<sha12>`): give the file under the name NYISO posted it")
        return shared.Skip("not a NYISO file name this package reads (see `chatlmp nyiso import --help` for the names)")
    rule, day = hit
    try:
        if rule.in_progress and day is not None:
            early = _too_early(src, day, now)
            if early:
                return shared.Skip(early, rule.product, day)
        bad = _content_problem(src, rule)
    except OSError as e:
        return shared.Skip(f"cannot be read: {e}", rule.product, day)
    if bad:
        return shared.Skip(bad, rule.product, day)
    if day is None:  # a snapshot: kept under the day it is imported (Eastern time)
        day = shared.day_on(EASTERN, now)
    return shared.Target(rule.product, day, src.name)


def _words(t: shared.Target, o: shared.Outcome) -> str:
    if o.status == "kept":
        note = "" if o.path == o.in_force else f"; {o.in_force.name} (newer) is in force"
        return f"the same bytes are already kept as {o.path.name}{note}"
    if o.status == "versioned":
        return f"{t.name} was already kept for {t.day} with other bytes: this version is kept beside it as {o.path.name}"
    return f"filed as {t.product} of {t.day}"


# A copy keeps the saved file's modification time (the newest download is in force, and the readers take that time as
# when the file was fetched); a symbolic link is never followed; an unreadable file is skipped with the reason.
FILING = shared.Filing(words=_words, links=False, keep_mtime=True)
_HOOK = shared.named_points(part="nyiso.import.part")


def import_files(paths: Iterable[str | Path], root: str | Path | None = None,
                 now: dt.datetime | None = None) -> list[ImportRow]:
    """File the NYISO files in `paths` (files, or folders walked) under `root` (default `files_root()`), one `ImportRow`
    per file, in the order found. `now` (aware; default the current time) is the clock for a day in progress and for a
    snapshot's day. Your files are only read (module docstring)."""
    root = Path(root).expanduser() if root is not None else files_root()
    now = now or dt.datetime.now(dt.timezone.utc)
    if now.tzinfo is None:
        raise ValueError("now must be an aware datetime")
    return shared.import_files(paths, root, lambda src: _classify(src, now), FILING, hook=_HOOK)


def names_help() -> str:
    """The file names `import_files` recognises, one line per product family, for help text."""
    daily = ", ".join(f"{k} ({v[0]})" for k, v in DAILY.items())
    return (f"Daily products, as YYYYMMDD<stem>.csv or <stem>-YYYYMMDD.csv, or a month as YYYYMM01<stem>_csv.zip: {daily}. "
            f"Masked bids: YYYYMM01biddata_{{genbids,ucdata,loadbids,tranbids}}_csv.zip. Lists: "
            + ", ".join(n for names, _ in SNAPSHOTS.values() for n in names) + ".")


__all__ = ["ARCHIVE_ENV", "DAILY", "IN_PROGRESS", "ImportRow", "MONTHLY", "RULES", "SNAPSHOTS", "STATUSES", "TERMS_CODE",
           "data_dir", "data_home", "files_root", "import_files", "in_force_files", "names_help", "original_name", "recognise",
           "versioned_name"]
