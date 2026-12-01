"""`PjmData`, the plug-in's `DATA` (chatlmp-markets docs/interfaces.md, "Market data and the generic ops"): the generic
`markets.*` ops and the back-cast read PJM's files through it.

**The files** are the ones you saved yourself, in the folder `files.files_root()` names (`$CHATLMP_PJM_ARCHIVE`, else
`<CHATLMP_DATA>/pjm/files`; no such folder: the market has no data, and every data op refuses with that reason
and how to fill it). Two layouts are read, the filed one `chatlmp pjm import` writes and a plain folder of exports:
- `<root>/<product key>/<YYYY-MM-DD>/<file>` (`dm-<feed>`, `static-hub-definitions`, ...);
- `<root>/<feed>[_YYYYMMDD].csv`, and the pjm.com workbooks under their own names.

A feed's records are parsed once per process and kept by operating day. Overlapping files are allowed: a contradiction
inside one file is the adapter's refusal, and across files a price row's stated version decides (version_nbr where
both rows carry it, then row_is_current at one version where both carry it; a left-out older version is an issue of
that day), and otherwise the newest file's row wins, per key and interval. In the filed layout only the filing in force
of each original name is read (`files.in_force_files`); a plain folder's `<feed> (1).csv`, a browser's second download,
is an export of the feed like any other.

Locations: E0's frames use the market's location ids where it has them (`hub.<name>`, `zone.<name>`, `interface.<name>`),
matched by name and type (`locations.location_of`): a point's id is read from the definition files saved for the day,
else a price row's own name and type say it; the pnode id elsewhere. The package names no location. Zones are recomputed
only when Data Miner `agg_definitions` is recorded: the aggregate file posts membership with no factors, so a zone
without factors is left out of E0 rather than priced on placeholder weights.

Written results go to `$CHATLMP_PJM_RESULTS`, or `<CHATLMP_DATA>/pjm/backcast` by default; the files are read only.

**A saved file that does not parse** is a refusal naming the file and how to replace it (`_bad_file`), raised where
the file is read, so every path answers alike: the generic ops, the two PJM ops and a back-cast. A day's read is refused
only by a file that could hold that day: one named for a later first day (`<feed>_<YYYYMMDD>.csv`) cannot, so a broken
export of another day never blocks this one; an undated file could hold any day. The shared ops' guard lets
an `AgentError` through and turns any other exception into "report it against the package", which a truncated download is
not. The adapters themselves keep raising `AdapterError`.

**Sources.** `da_hrl_lmps` is the default (`ladder.DA_SOURCE`); `--source` reaches the real-time ones. `constraints` reads the
binding constraints of the source it is given (`constraint_feed`), and answers nothing for a source whose interval they do
not share, so PJM's five-minute `rt_marginal_value` is never read as if it were the hourly real-time prices' intervals.
With a real-time source, a constraint for which PJM posted its own penalty factor that day (`rt_default_mv_override`)
carries `penalty_priced` against that factor; the rest are matched against the default factors by the shared op.

**What an agent reads back.** `prices` and `constraints` return a `Read`: the frame, and the adapters' findings in the files
that gave that day's rows. `no_data_reason` says why PJM has nothing, `notes` and `next_steps` carry `guidance.py`.
"""
from __future__ import annotations

import datetime as dt
import os
import re
from collections import defaultdict
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

import pandas as pd
from chatlmp.agent.errors import AgentError
from chatlmp_markets.backcast import Aggregate
from chatlmp_markets.data import TABLES, MarketData, Read, archive_mark

from .. import data as adapters, guidance
from ..data.common import AdapterError, operating_day
from ..data.constraints import overrides_on
from ..data.contingencies import peek_as_of
from ..data.dataminer import FEEDS
from ..data.prices import e0_rows
from ..files import (ARCHIVE_ENV, STATIC as FILED_STATIC, TERMS_CODE, TERMS_NOTE, dm_product, files_root, in_force_files,
                     original_name, recognise)
from ..locations import location_of
from ..rules import penalties
from ..tables import PARAMS_DIR, Reads, table
from .ladder import DA_SOURCE, RT_SOURCES

RESULTS_ENV = "CHATLMP_PJM_RESULTS"
DA_CONSTRAINTS = "da_marginal_value"
RT_CONSTRAINTS = "rt_marginal_value"
OVERRIDES = "rt_default_mv_override"
PRICE_TOL = 0.005  # posted shadow prices are in cents
PRICE_FEEDS = (DA_SOURCE, *RT_SOURCES)
_BROWSER_COPY = re.compile(r" \(\d+\)$")  # a browser's name for a second download: `<feed> (1).csv`
STATIC = {**FILED_STATIC, "agg_definitions": dm_product("agg_definitions")}
CONTINGENCY_LIST = "pjm-contingency-list.xml"
RESERVE_FEEDS = {"da": "da_reserve_market_results", "rt": "reserve_market_results"}
E2_FEEDS = ("energy_market_offers", DA_SOURCE, "hrl_dmd_bids")  # what E2 re-clears from (`backcast/e2.py`)
FILL_FIX = ("download the feed yourself from PJM's Data Miner 2 website, under PJM's terms (the website saves "
            "`<feed>.csv`), then file it with `chatlmp pjm import --files <file or folder>`; nothing here fetches")
STATIC_FIX = ("download the file yourself from pjm.com (LMP Model Information page), under PJM's terms, then file it with "
              "`chatlmp pjm import --files <file or folder>`; nothing here fetches")


def constraint_feed(price_source: str | None) -> str:
    """The feed of binding constraints a price source is read with."""
    return DA_CONSTRAINTS if (price_source or DA_SOURCE) == DA_SOURCE else RT_CONSTRAINTS


def _other_interval(feed: str, recs: Sequence, price_source: str | None) -> str | None:
    """Why `recs` of a constraints feed cannot be read with a price source of another interval length, or None."""
    source = price_source or DA_SOURCE
    want = FEEDS[source].seconds
    if not recs or any(r.seconds == want for r in recs):
        return None
    same = sorted(s for s, f in FEEDS.items() if f.family == "lmp" and f.seconds == recs[0].seconds
                  and "system_energy_price_rt" in f.fields)  # the fix names the source to pass
    return (f"{feed} is published every {recs[0].seconds // 60} minutes and {source} every {want // 60}, so its binding "
            f"constraints cannot be read against those prices: use a source of {recs[0].seconds // 60}-minute prices"
            + (f", `--source {same[0]}`" if same else ""))


def _bad_file(name: str, where: str, why: str) -> AgentError:
    """The refusal for a saved file that does not parse (module docstring)."""
    fix = (f"replace that file: {STATIC_FIX}" if name.endswith((".xlsx", ".xml"))
           else f"replace that file with a fresh export: {FILL_FIX}")
    return AgentError("unavailable", f"market 'pjm': the saved {name} does not parse: {where}: {why}", fix,
                      {"market": "pjm", "needs": name})


class PjmFiles:
    """The files of one feed or workbook under a root (module docstring)."""

    def __init__(self, root: Path):
        self.root = Path(root)
        self._cache: dict[str, dict] = {}
        self._parsed_files: dict = {}
        self._shas: dict[Path, tuple[tuple[int, int], str]] = {}

    def paths(self, name: str) -> tuple[Path, ...]:
        """The files of `name`, oldest filing first. In the filed layout only the filing in force of each original
        name in a day folder (`files.in_force_files`: a second version is filed as `<stem>__<sha12>.<ext>`);
        in a plain folder every export of the feed, a browser's second download (`<feed> (1).csv`) included."""
        folders = [STATIC[name]] if name in STATIC else [dm_product(name)]
        found: list[Path] = []
        for f in folders:
            base = self.root / f
            if base.is_dir():
                found += in_force_files(p for p in sorted(base.glob("*/*")) if p.is_file() and not p.name.startswith("."))
        for p in sorted(self.root.glob(f"{name}*")):
            # a workbook or list under its own name, or a feed's `<feed>.csv` / `<feed>_<day>.csv`, either with a
            # browser's ` (n)`; never a `.bak`
            stem = _BROWSER_COPY.sub("", p.stem)
            feed_file = p.suffix == ".csv" and (stem == name or stem.startswith(f"{name}_"))
            if p.is_file() and not p.name.startswith(".") and (p.name == name or feed_file):
                found.append(p)
        return tuple(sorted(set(found), key=_filing_order))

    def has(self, name: str) -> bool:
        return bool(self.paths(name))

    def _parsed(self, name: str, path: Path):
        stamp = (path.stat().st_size, path.stat().st_mtime_ns)
        hit = self._parsed_files.get((name, path))
        if hit is None or hit[0] != stamp:
            try:
                hit = (stamp, adapters.parse(name, path))
            except AdapterError as e:  # name the saved file: several vintages share a base name
                raise _bad_file(name, str(path.relative_to(self.root)), e.why) from None
            self._parsed_files[(name, path)] = hit
        return hit[1]

    def records(self, name: str) -> tuple[tuple, list[str]]:
        """All records of `name` and the adapters' issues, newest file last. Cached by the files' sizes and times. Every
        day is read, so any saved file of `name` that does not parse is refused (`_bad_file`)."""
        c = self._load(name)
        if c["bad"]:
            raise next(iter(c["bad"].values()))
        return c["records"], c["issues"]

    @staticmethod
    def _first_day(p: Path) -> dt.date | None:
        """The first operating day a file's name gives (`<feed>_<YYYYMMDD>.csv`), None for an undated one."""
        return recognise(original_name(p.name))[1]

    def _refuse(self, name: str, day: dt.date) -> dict:
        """The cache of `name`, after refusing with the first saved file that does not parse and could hold `day` (an
        undated one, or one named for `day` or an earlier first day); a file named for a later day cannot."""
        c = self._load(name)
        for p, err in c["bad"].items():
            first = self._first_day(p)
            if first is None or first <= day:
                raise err
        return c

    def _load(self, name: str) -> dict:
        paths = self.paths(name)
        key = tuple((str(p), p.stat().st_size, p.stat().st_mtime_ns) for p in paths)
        hit = self._cache.get(name)
        if hit is not None and hit["key"] == key:
            return hit
        issues: list[str] = []
        latest: dict = {}
        found: dict[Path, tuple[str, ...]] = {}
        older: dict[tuple[dt.date | None, Path, Path], int] = defaultdict(int)  # (day, left-out file, kept file) -> rows
        spans: dict[Path, tuple[dt.date, dt.date]] = {}
        bad: dict[Path, AgentError] = {}
        for p in paths:  # oldest file first, so a later file's row replaces an earlier one of the same version
            try:
                parsed = self._parsed(name, p)
            except AgentError as e:  # kept, and raised only for a day the file could hold (`_refuse`)
                bad[p] = e
                continue
            issues += list(parsed.issues)
            found[p] = tuple(parsed.issues)
            own = [operating_day(r.interval_end) for r in parsed.records if hasattr(r, "interval_end")]
            if own:
                spans[p] = (min(own), max(own))
            for r in parsed.records:
                k = _identity(r)
                old = latest.get(k)
                order = _version_order(r, old[0]) if old is not None else 0
                if order:
                    # both rows state their versions: the later version wins whichever file came later
                    keep, drop = ((r, p), old) if order > 0 else (old, (r, p))
                    day = operating_day(r.interval_end) if hasattr(r, "interval_end") else None
                    older[(day, drop[1], keep[1])] += 1
                    latest[k] = keep
                    continue
                latest[k] = (r, p)  # else the newer file's row (the files are oldest first)
        recs = tuple(r for r, _ in latest.values())
        by_day: dict[dt.date, list] = defaultdict(list)
        day_files: dict[dt.date, set[Path]] = defaultdict(set)
        for r, p in latest.values():
            if hasattr(r, "interval_end"):
                by_day[operating_day(r.interval_end)].append(r)
                day_files[operating_day(r.interval_end)].add(p)
        cross: dict[dt.date | None, list[str]] = defaultdict(list)
        for (day, drop, keep), n in older.items():
            said = (f"{drop.relative_to(self.root)}: {n} row(s) superseded by a later version in "
                    f"{keep.relative_to(self.root)} (version_nbr, then row_is_current) were left out")
            cross[day].append(said)
            issues.append(said)
        self._cache[name] = {"key": key, "records": recs, "issues": issues, "by_day": by_day, "paths": paths,
                             "found": found, "day_files": day_files, "cross": cross, "spans": spans, "bad": bad}
        return self._cache[name]

    def on_day(self, name: str, day: dt.date) -> list:
        return list(self._refuse(name, day)["by_day"].get(day, []))

    def issues_on(self, name: str, day: dt.date) -> tuple[str, ...]:
        """The adapters' findings in the files that gave this day's rows, each naming its file: an old file whose rows were all
        replaced is not reported, and neither is another day's file."""
        c = self._refuse(name, day)
        used = c["day_files"].get(day, ())
        return (*(f"{p.relative_to(self.root)}: {i}" for p in c["paths"] if p in used for i in c["found"][p]),
                *c["cross"].get(day, ()))

    def covers(self, name: str, day: dt.date) -> bool:
        """Whether a saved file of `name` covers `day`, so that no row that day means nothing was posted: a file
        filed under that day in the filed layout (its day folder), or one whose own rows span the day. A day between
        two saved days with no file of its own is not covered (a missing file, never a quiet day)."""
        c = self._refuse(name, day)
        for p in c["paths"]:
            if p.parent.name == day.isoformat() and p.parent.parent.parent == self.root:
                return True
            lo_hi = c["spans"].get(p)
            if lo_hi is not None and lo_hi[0] <= day <= lo_hi[1]:
                return True
        return False

    def days(self, name: str) -> list[dt.date]:
        """The days the files of `name` hold, and the first day of each named file that does not parse (so asking for
        it gives the refusal, never a quiet gap). An undated file that does not parse is refused here."""
        c = self._load(name)
        named = set()
        for p, err in c["bad"].items():
            first = self._first_day(p)
            if first is None:
                raise err
            named.add(first)
        return sorted(set(c["by_day"]) | named)

    def content(self, name: str, day: dt.date) -> list[list[str]]:
        """[file, SHA-256] of each file that gave `day`'s rows of `name`: what the day's result depends on, by content
        (a re-export with the same size and time still counts), and nothing another day's file holds."""
        if not self.has(name):
            return []
        used = self._refuse(name, day)["day_files"].get(day, ())
        return [[str(p.relative_to(self.root)), self._sha(p)] for p in sorted(used)]

    def _sha(self, path: Path) -> str:
        import hashlib

        s = path.stat()
        key = (s.st_size, s.st_mtime_ns)
        hit = self._shas.get(path)
        if hit is None or hit[0] != key:
            h = hashlib.sha256()
            with open(path, "rb") as f:
                for block in iter(lambda: f.read(1 << 20), b""):
                    h.update(block)
            hit = (key, h.hexdigest())
            self._shas[path] = hit
        return hit[1]

    def stamp(self, *names: str) -> list:
        """What these feeds' files are (name, size, mtime): a day's vintage for a result's hash."""
        out = []
        for n in names:
            for p in self.paths(n):
                s = p.stat()
                out.append([n, p.name, s.st_size, s.st_mtime_ns])
        return out


DEFINITIONS = ("lmp-hub-definitions.xlsx", "lmp-interface-definitions.xlsx")  # the files that post factors
NAMED = (*DEFINITIONS, "lmp-aggregate-definitions.xlsx")  # every file that names hubs, zones and interface points


def _pnode_locations(f: "PjmFiles", day: dt.date) -> dict[int, str]:
    """Hub, zone and interface pricing-point ids -> locations, from the definition files saved for `day` (their own
    names and types: `locations.location_of`). A definitions file that does not parse gives nothing here: the aggregates
    refuse it."""
    out: dict[int, str] = {}
    for name in NAMED:
        try:
            members = PjmData._members(f, name, day)
        except AgentError:
            continue
        for m in members:
            loc = location_of(m.aggregate, m.kind)
            if loc is not None:
                out[m.aggregate_id] = loc
    return out


def _price_points(f: "PjmFiles", day: dt.date) -> dict[int, str]:
    """Pricing-point ids -> locations from the day's own price rows (their names and types), the first price feed saved
    for the day: how a zone is found when no aggregate definitions file is saved."""
    for feed in PRICE_FEEDS:
        recs = f.on_day(feed, day) if f.has(feed) else []
        if recs:
            return {r.pnode_id: loc for r in recs if (loc := location_of(r.pnode_name, r.type)) is not None}
    return {}


class PjmData(MarketData):
    """Module docstring. `root` overrides `files.files_root()` (tests)."""

    def __init__(self, root: Path | str | None = None):
        self._root = root
        self._files: PjmFiles | None = None
        self._model = None

    # -- where the files are -----------------------------------------------------------------------------------------
    def root(self) -> Path | None:
        p = Path(self._root) if self._root is not None else files_root()
        return p if p.is_dir() else None

    def files(self) -> PjmFiles | None:
        r = self.root()
        if r is None:
            return None
        if self._files is None or self._files.root != r:
            self._files = PjmFiles(r)
        return self._files

    # -- MarketData --------------------------------------------------------------------------------------------------
    def params_dir(self) -> Path:
        return PARAMS_DIR

    def nodes_dir(self) -> Path | None:
        """The registry folder `$CHATLMP_PJM_NODES` names (`nodes/registry.py`), built on this machine from your own
        files; its coordinates are empty."""
        from ..nodes.registry import nodes_dir

        return nodes_dir()

    def synthetic_mark(self, what: str = "data") -> str | None:
        """The engine's mark, read at the files folder's root (a synthetic world carries one there)."""
        return archive_mark(self.root(), what)

    def terms(self, what: str = "data", sources: Sequence[str] = ()) -> Sequence[str]:
        """The terms code of the files you saved from PJM (`files.TERMS_CODE`), for everything read from them, whatever
        the source; none for the parameter tables, which cite PJM's public documents."""
        return () if what in TABLES else (TERMS_CODE,)

    def credit(self) -> str:
        """The terms of the files you saved, in words (`files.TERMS_NOTE`): the shared layer puts it at the top of every
        `markets.*` result on PJM, beside the code `provenance.terms` gives."""
        return TERMS_NOTE

    def price_days(self, price_source: str | None = None) -> Sequence[dt.date]:
        f = self.files()
        source = price_source or DA_SOURCE
        return f.days(source) if f is not None and f.has(source) else ()

    def prices(self, day: dt.date, source: str | None = None):
        f = self.files()
        if f is None:
            return None
        source = source or DA_SOURCE
        recs = f.on_day(source, day) if f.has(source) else []
        if not recs:
            return None
        loc = self._locations(f, day)
        rows = e0_rows(recs)
        for row, rec in zip(rows, recs):
            row["location"] = loc(rec)
        return Read(pd.DataFrame(rows), (*f.issues_on(source, day), *self._later_definitions(f, day)))

    def _locations(self, f: PjmFiles, day: dt.date):
        by_id = _pnode_locations(f, day)

        def of(rec) -> str:
            if rec.pnode_id in by_id:
                return by_id[rec.pnode_id]
            return location_of(rec.pnode_name, rec.type) or str(rec.pnode_id)

        return of

    def constraints(self, day: dt.date, price_source: str | None = None):
        f = self.files()
        feed = constraint_feed(price_source)
        if f is None or not f.has(feed):
            return None
        recs = f.on_day(feed, day)
        if not recs and not f.covers(feed, day):
            return None  # no file covers the day: unknown, not "nothing bound" (`PjmFiles.covers`)
        other = _other_interval(feed, recs, price_source)
        if other is not None:
            return Read(None, (other,))
        want = FEEDS[price_source or DA_SOURCE].seconds
        kept = [r for r in recs if r.seconds == want]
        rows = [{"interval_end": r.interval_end, "constraint": f"{r.monitored} | {r.contingency}",
                 "shadow_price": r.shadow_price} for r in kept]
        frame = pd.DataFrame(rows, columns=["interval_end", "constraint", "shadow_price"])
        posted = self._overrides(f, feed, day)
        if posted:
            # a row whose constraint has a posted factor that day is flagged against it; the others are left blank,
            # so the shared op matches them against the market's default factors as before
            r0 = Reads()
            frame["penalty_priced"] = pd.Series(
                [penalties.penalty_priced(r0, day, r.shadow_price, posted[r.key], tol=PRICE_TOL) if r.key in posted
                 else None for r in kept], index=frame.index, dtype=object)
        return Read(frame, f.issues_on(feed, day))

    @staticmethod
    def _overrides(f: PjmFiles, feed: str, day: dt.date) -> dict[tuple[str, str], float]:
        """The real-time penalty factors PJM posted for `day` (`rt_default_mv_override`, by operating day; OA Sch.1
        §5.6.3), by (constraint, contingency) as the shadow-price feed names them. Day ahead PJM posts no such feed
        (its dispatch-run cuts are notices, kept as `tcpf.da_dispatch_cut_to_2000_posted`)."""
        if feed != RT_CONSTRAINTS or not f.has(OVERRIDES):
            return {}
        return overrides_on(list(f.records(OVERRIDES)[0]), day)

    def aggregates(self, day: dt.date) -> list[Aggregate]:
        f = self.files()
        if f is None:
            return []
        out: dict[str, dict[str, float]] = {}
        for name in DEFINITIONS:
            for m in self._members(f, name, day):
                loc = location_of(m.aggregate, m.kind)
                if loc is not None and m.factor is not None:
                    out.setdefault(loc, {})[str(m.bus_id)] = float(m.factor)
        published = set(out)  # the definition files' hubs and interfaces win over agg_definitions
        if f.has("agg_definitions"):
            # which aggregate is a zone, hub or interface point: the definition files' own types, else the day's price rows
            by_id = {**_price_points(f, day), **_pnode_locations(f, day)}
            for m in f.records("agg_definitions")[0]:
                if m.factor is None or not _in_force(m, day):
                    continue
                loc = by_id.get(m.aggregate_id)
                if loc is not None and loc not in published:
                    out.setdefault(loc, {})[str(m.bus_id)] = float(m.factor)
        return [Aggregate(loc, members) for loc, members in out.items() if members]

    @staticmethod
    def _members(f: PjmFiles, name: str, day: dt.date) -> Iterable:
        """The members of the newest definitions file dated on or before `day` (the earliest file if none is)."""
        got = PjmData._definition(f, name, day)
        return got[1].records if got is not None else ()

    @staticmethod
    def _definition(f: PjmFiles, name: str, day: dt.date) -> tuple[dt.date | None, Any] | None:
        """(as of, parsed) of the definitions file `_members` reads on `day`, or None when none is recorded."""
        if not f.has(name):
            return None
        by_file: list[tuple[dt.date | None, Any]] = []
        for p in f.paths(name):
            parsed = f._parsed(name, p)
            by_file.append((parsed.meta.get("as_of"), parsed))
        by_file.sort(key=lambda x: (x[0] is None, x[0] or dt.date.min))
        pick = None
        for asof, parsed in by_file:
            if asof is None or asof <= day:
                pick = (asof, parsed)
        return pick or by_file[0]

    @staticmethod
    def _later_definitions(f: PjmFiles, day: dt.date) -> list[str]:
        """The hub and interface definitions recomputed on `day` from a file dated after it (no file is dated on
        or before it), as issues of the day's prices, which E0 and `markets decompose` report: the aggregates carry no
        date, and a definition can change between the day and the file."""
        out = []
        for name, what in (("lmp-hub-definitions.xlsx", "hubs"), ("lmp-interface-definitions.xlsx", "interfaces")):
            try:
                got = PjmData._definition(f, name, day)
            except AgentError:  # a workbook that does not parse is the aggregates' refusal, never the prices'
                continue
            if got is not None and got[0] is not None and got[0] > day:
                out.append(f"{name}: no file dated on or before {day}, so the {what} are recomputed from the one dated "
                           f"after it, as of {got[0]}: a member or factor that changed in between is not that day's")
        return out

    # -- the PJM-only ops (commands/pjm.py) ------------------------------------------------------------------------------
    def contingency_list(self, on: dt.date | None = None):
        """(the parsed newest contingency list dated on or before `on` (the newest of all when None), its file), or
        None when no list is recorded. A file that does not parse is refused (`_bad_file`)."""
        f = self.files()
        if f is None or not f.has(CONTINGENCY_LIST):
            return None
        dated = sorted(((peek_as_of(p), p.stat().st_mtime_ns, p) for p in f.paths(CONTINGENCY_LIST)),
                       key=lambda x: (x[0] is not None, x[0] or dt.datetime.min, x[1]))
        pick = dated[-1] if on is None else next((x for x in reversed(dated) if x[0] is not None and x[0].date() <= on), None)
        if pick is None:
            return None
        return f._parsed(CONTINGENCY_LIST, pick[2]), pick[2]  # only the vintage asked for: an old bad file cannot block it

    def reserve_days(self, run: str = "da") -> list[dt.date]:
        f = self.files()
        feed = RESERVE_FEEDS[run]
        return f.days(feed) if f is not None and f.has(feed) else []

    def reserve_results(self, day: dt.date, run: str = "da") -> list:
        f = self.files()
        feed = RESERVE_FEEDS[run]
        return f.on_day(feed, day) if f is not None and f.has(feed) else []

    def _e2_missing(self) -> list[str]:
        """The feeds E2 needs that the archive does not record (none of them: no day can be re-cleared)."""
        f = self.files()
        return [n for n in E2_FEEDS if f is None or not f.has(n)]

    def hour_model(self):
        """The E2 model, or None when the archive does not record what E2 re-clears from (`E2_FEEDS`), so
        `markets backcast --rung E2` refuses as E0 and E1 do, naming the feeds (`no_data_reason`), never an empty pass."""
        if self.files() is None or self._e2_missing():
            return None
        if self._model is None:
            from .e2 import PjmE2Model, PjmE2Source

            self._model = PjmE2Model(PjmE2Source(self))
        return self._model

    def results_root(self) -> Path | None:
        if self.files() is None:
            return None
        v = os.environ.get(RESULTS_ENV, "").strip()
        if v:
            return Path(v)
        from chatlmp.config import DATA

        return Path(DATA) / "pjm" / "backcast"

    def scored(self, rung: str):
        if rung != "E2" or self.hour_model() is None:
            return None
        return self.hour_model().scored_metrics()

    def offer_disclosure(self) -> dict:
        """The offer-disclosure lag `markets guide --market pjm` prints, from `access.masked_offer_lag`."""
        lag = str(table().history("access.masked_offer_lag")[-1].value).replace("_", " ")
        return {"lag": lag, "masked": True,
                "note": f"energy_market_offers carries masked codes, published {lag} after delivery: no location, no awards, "
                        "no unit, and this package never attributes one"}

    def no_data_reason(self, what: str, day: dt.date | None = None, source: str | None = None) -> str | None:
        """Why PJM has nothing for `what`, in PJM's own terms; None keeps the shared wording. The fill path is in the reason
        because the shared refusal's fix speaks to a package author, and what an agent needs here is how the data gets in."""
        if what == "nodes_dir":
            from ..nodes.registry import NODES_ENV

            return (f"${NODES_ENV} is unset or holds no node registry: build one on this machine from PJM's model files "
                    "you saved yourself with `python -m chatlmp_pjm.nodes.build` (its rows are derived from PJM's files: "
                    "keep them to yourself); `chatlmp pjm contingency-graph` answers the station graph the contingency "
                    "list implies")
        if what not in ("prices", "constraints", "hour_model", "results_root", "scored"):
            return None
        f = self.files()
        if f is None:
            return (f"no folder of PJM files at {files_root()} (${ARCHIVE_ENV}, else <CHATLMP_DATA>/pjm/files): "
                    f"{FILL_FIX}")
        if what in ("hour_model", "results_root", "scored") and (missing := self._e2_missing()):
            return f"E2 re-clears from {', '.join(missing)}, not among the PJM files at {f.root}: {FILL_FIX}"
        if what not in ("prices", "constraints"):
            return None
        feed = source or DA_SOURCE if what == "prices" else constraint_feed(source)
        if not f.has(feed):
            return f"{feed} is not among the PJM files at {f.root}: {FILL_FIX}"
        if day is None:
            return None
        if what == "constraints" and (other := _other_interval(feed, f.on_day(feed, day), source)) is not None:
            return other
        days = f.days(feed)
        return f"{feed} has no rows for {day}" + (f": it runs from {days[0]} to {days[-1]}" if days else "")

    def notes(self, op: str) -> Sequence[str]:
        return guidance.op_notes(op)

    def next_steps(self, op: str) -> Sequence[str]:
        return guidance.op_next(op)

    def vintage(self, what: str, day: dt.date | None = None, price_source: str | None = None):
        f = self.files()
        if f is None:
            return None
        names = {"prices": (price_source or DA_SOURCE,), "constraints": (constraint_feed(price_source),),
                 "aggregates": ("lmp-hub-definitions.xlsx", "lmp-interface-definitions.xlsx", "agg_definitions"),
                 "contingencies": (CONTINGENCY_LIST,), "reserves": tuple(RESERVE_FEEDS.values())}
        return f.stamp(*names.get(what, ()))


def _identity(r) -> tuple:
    """What makes two records of one feed the same row: the identifying fields of each record kind."""
    for fields in (("pnode_id", "interval_end"), ("unit_code", "interval_end"), ("locale", "service", "interval_end"),
                   ("aggregate_id", "bus_id", "effective_from"), ("constraint", "contingency", "effective_from")):
        if all(hasattr(r, f) for f in fields):
            return tuple(getattr(r, f) for f in fields)
    return (getattr(r, "key", None), getattr(r, "interval_end", None), getattr(r, "vintage", None), getattr(r, "feed", None))


def _filing_order(p: Path) -> tuple:
    """Oldest filing first: by modification time, then, on a tie (a copy that reset the times), a browser's later
    download (`<feed> (2).csv` after `<feed> (1).csv` after `<feed>.csv`) after the earlier one."""
    m = _BROWSER_COPY.search(p.stem)
    return (p.stat().st_mtime_ns, _BROWSER_COPY.sub("", p.stem), int(m.group(0).strip(" ()")) if m else 0, p.name)


def _version_order(new, old) -> int:
    """+1 when `new` (from a newer file) is a later version than `old`, -1 when it is an earlier one, 0 when the rows
    do not say (the newer file then wins). Across files only what both rows state is compared: `version_nbr` when both
    carry it, then, at one version, `row_is_current` when both carry it. A blank or absent column says nothing, since a
    flag means something only inside the export it came from (an export without the columns is never older for it)."""
    if not hasattr(new, "version") or not hasattr(old, "version"):
        return 0
    if new.version is not None and old.version is not None and new.version != old.version:
        return 1 if new.version > old.version else -1
    if new.version == old.version and new.current is not None and old.current is not None and new.current != old.current:
        return 1 if new.current else -1
    return 0


def _in_force(m, day: dt.date) -> bool:
    if m.effective_from is not None and m.effective_from > day:
        return False
    return m.effective_to is None or day <= m.effective_to


__all__ = ["ARCHIVE_ENV", "AdapterError", "CONTINGENCY_LIST", "FILL_FIX", "PjmData", "PjmFiles", "RESERVE_FEEDS", "RESULTS_ENV",
           "STATIC_FIX", "constraint_feed"]
