"""`MisoData`: what the generic `markets.*` ops read, from MISO's archive (`chatlmp_markets.data.MarketData`).

**The archive.** Files a person saved by hand and filed with `chatlmp miso import` (`files.py`), laid out as
`<root>/<product>/<YYYY-MM-DD>/<name>` (the name's day: the operating day for price files, the publish day for
`da_bc` and `da_pbc`). Read only, never written here. Root: `files.files_root()` (`$CHATLMP_MISO_ARCHIVE`, else
`<data dir>/miso/archive`; never inside the network release's `<data dir>/markets/miso`). Where a name was filed twice (`<stem>__<sha12>.<ext>`, `files.original_name` gives
the name back), the newest filing is in force (`_in_force`); the import never refiles bytes it already holds.

**Hub recomputes** read `<archive>/nodes/` (`nodes.registry.load`) when present: hub membership is not public, so
without that folder E0 recomputes no hub and says so.

**Terms.** Everything here is built from MISO's files, under MISO's terms (no redistribution, no derivative works).
Frames carry the terms code; never paste them into anything shared.

**Reads.** `prices` and `constraints` return a `chatlmp_markets.data.Read`: the frame and what was noticed reading its
files (a report filed twice, a parser's notes), which the generic ops put in `issues`; with one of the two constraint
reports missing, `constraints` is None and `no_data_reason` names the missing one. Code here that wants only the frame uses `price_frame` and `constraint_frame`.

**Sources.** Every price source reads its own file. Binding constraints exist for `ladder.SCORING_SOURCE` only: `da_bc`
and `da_pbc` are the day-ahead dispatch run's, so for any other source `constraints` is None and `no_data_reason` says why.
"""
from __future__ import annotations

import datetime as dt
import math
import os
from collections.abc import Sequence
from functools import lru_cache
from pathlib import Path
from typing import Any

import pandas as pd

from chatlmp.agent.errors import AgentError
from chatlmp_markets.backcast import Aggregate
from chatlmp_markets.backcast.masked import MaskedError
from chatlmp_markets.data import TABLES, MarketData, Read, archive_mark, unread
from chatlmp_markets.nodes.registry import NodeRegistry, load as load_registry
from .. import files as F
from ..data import lmp as lmp_files
from ..data import FormatError, parse
from ..commands import notes as N
from ..data._meta import TERMS_CODE, TERMS_NOTE
from ..data._time import day_of
from ..tables import PARAMS, latest
from . import ladder as L
from . import masked as M

MARKET_ID = "miso"
_PRODUCT = {"da_exante_lmp": "da_exante_lmp", "da_expost_lmp": "da_expost_lmp", "rt_lmp_prelim": "rt_lmp",
            "rt_lmp_final": "rt_lmp", "rt_5min_expost_lmp": "rt_5min_expost_lmp"}
_VERSION = {"rt_lmp_prelim": "prelim", "rt_lmp_final": "final"}
# DA reports are named by the day before the market day they hold; RT reports by the day after (published the next day).
_FILED = {"da_bc": dt.timedelta(days=-1), "da_pbc": dt.timedelta(days=-1),
          "rt_pbc": dt.timedelta(days=1), "rt_irsf": dt.timedelta(days=1)}


def data_root() -> Path:
    from chatlmp import config

    return Path(config.DATA)


def _archive_root() -> Path:
    return F.files_root()


def _is(product: str):
    """A match on a published name: whether it is one of `product`'s files."""
    return lambda n: F.product_of(n) == product


def _masked_root() -> Path:
    v = os.environ.get("CHATLMP_MISO_MASKED", "").strip()
    return Path(v) if v else F.data_home() / "masked-supply"


def _copies(path: Path) -> list[Path]:
    """Every filed copy of `path`'s report in its day folder (the same `original_name`)."""
    base = _published_name(path)
    return [p for p in path.parent.iterdir() if p.is_file() and not p.name.startswith(".") and _published_name(p) == base]


def _filed_twice(path: Path) -> list[str]:
    """A finding when other copies of `path`'s report sit beside it (`_in_force` read the newest filing)."""
    copies = _copies(path)
    if len(copies) < 2:
        return []
    return [f"{_published_name(path)} is filed {len(copies)} times; the newest filing ({path.name}) was read"]


def _published_name(path: Path) -> str:
    """The name MISO gave a report, without the `__<sha12>` suffix on a later version."""
    return F.original_name(path.name)


def _in_force(folder: Path, match) -> Path | None:
    """The file in force in a day folder among those `match` accepts (on the published name): one per name, the
    newest filing (`files.in_force_files`: a file's modification time is its filing time); among several names, the
    newest filing. MISO's titles carry the publish day only, which is the name's own day, so no copy says it was
    published after another; the import never refiles bytes it already holds."""
    if not folder.is_dir():
        return None
    found = [p for p in folder.iterdir() if p.is_file() and not p.name.startswith(".") and match(_published_name(p))]
    return max(F.in_force_files(found), key=lambda p: (p.stat().st_mtime_ns, p.name)) if found else None


@lru_cache(maxsize=256)
def _parsed(path: str, _stamp: tuple[int, int]):
    return parse(Path(path).read_bytes(), _published_name(Path(path)))


@lru_cache(maxsize=8)
def _five_minute_cached(path: str, _stamp: tuple[int, int]):
    return lmp_files.five_minute_frame(Path(path).read_bytes(), _published_name(Path(path)))


def _parse(path: Path):
    """A filed report, parsed. One that cannot be read is an `unavailable` refusal naming it, so an op reports that
    day and goes on (never an error blaming the caller's inputs); so is an invented file in a real archive (`_genuine`)."""
    try:
        st = path.stat()
        parsed = _parsed(str(path), (st.st_size, st.st_mtime_ns))
    except (FormatError, OSError) as e:
        raise _unreadable(path, getattr(e, "why", None) or str(e)) from None
    _genuine(path, parsed.info)
    return parsed


def _genuine(path: Path, info) -> None:
    """Refuse a file carrying Chat LMP's invented-data mark (`FileInfo.invented`: this package's own test files) in an
    archive not marked invented, however it got there: its prices would be read as MISO's published ones. The archive is
    the folder three levels up (`<archive>/<product>/<day>/<name>`), which the import files under and `_file` reads."""
    if info.invented and archive_mark(path.parents[2]) is None:
        raise _unreadable(path, f"it is an invented test file, not a MISO download (it carries Chat LMP's invented-data "
                                f"mark: {info.invented!r}) in an archive not marked invented; remove it")


def _unreadable(path: Path, why: str) -> AgentError:
    return AgentError("unavailable", f"market 'miso': the filed report {path.name} cannot be read: {why}",
                      "download it again by hand in a browser and file it with `chatlmp miso import --files <file>`, "
                      "or remove the bad copy from the archive",
                      {"market": MARKET_ID, "file": path.name})


MIN_LOCATIONS = 2  # the least a price file must price in an interval for "one MEC per interval" to test anything


def _testable(frame: pd.DataFrame, path: Path) -> pd.DataFrame:
    """A price frame with at least `MIN_LOCATIONS` locations in every interval, else the file is unreadable: MEC is
    the remainder LMP - MLC - MCC, so with one location an interval's MEC is one value whatever the file says, and
    E0 would pass anything. A MISO price file prices every hub, interface and CPNode."""
    if len(frame):
        per = frame.groupby("interval_end")["location"].nunique()
        if int(per.min()) < MIN_LOCATIONS:
            t = per.idxmin()
            raise _unreadable(path, f"it prices {int(per.min())} location(s) at {t}; one MEC per interval needs at "
                                    f"least {MIN_LOCATIONS} to compare (a MISO price file prices every CPNode)")
    return frame


def _north_central_share(demand: dict) -> float | None:
    """The North/Central share of {north, central, south: MW}, or None when a value is not published."""
    from ..rules.rdt import weights_of

    values = list(demand.values())
    if len(values) != 3 or not all(v is not None and math.isfinite(float(v)) for v in values) or sum(values) <= 0:
        return None
    return weights_of(demand)


def rdt_key(name: str) -> str:
    """The RDT's key: the published constraint name without the padding the file may add."""
    return str(name).split()[0]


def constraint_key(rec) -> str:
    """A binding constraint's key in the E1 panel: the constraint id; a reserve-procurement row keeps its reason, since
    one constraint can post several reasons with different deployment factors; the RDT's name."""
    if rec.kind == "power_balance":
        return rdt_key(rec.name)
    base = rec.constraint_id or rec.name
    return f"{base}|{rec.description}" if rec.description else base


def _penalty_priced(rec) -> bool:
    """Whether the posted shadow price equals one of the row's demand-curve steps (a penalty set the price)."""
    return any(p is not None and abs(abs(rec.shadow_price) - abs(p)) <= 0.005 for _, p in rec.curve)


class MisoData(MarketData):
    """MISO's archive for the generic ops (module docstring). `root` and `masked_root` default from the environment;
    the instance holds paths only, so it pickles for a process pool."""

    def __init__(self, root: Path | str | None = None, masked_root: Path | str | None = None,
                 results: Path | str | None = None):
        self._root = Path(root) if root is not None else None
        self._masked = Path(masked_root) if masked_root is not None else None
        self._results = Path(results) if results is not None else None

    # -- where things are --------------------------------------------------------------------------------------------
    def root(self) -> Path:
        return self._root if self._root is not None else _archive_root()

    def masked_root(self) -> Path:
        return self._masked if self._masked is not None else _masked_root()

    def params_dir(self) -> Path:
        return PARAMS

    def archive(self) -> Path:
        """The folder MISO's files are read from, whether or not anything is filed yet (`$CHATLMP_MISO_ARCHIVE`, else
        `<data dir>/miso/archive`): `doctor`'s `miso_archive` input names it, and says nothing is there,
        rather than that MISO names no archive. Read only, never created here."""
        return self.root()

    def nodes_dir(self) -> Path | None:
        p = self.root() / "nodes"
        return p if (p / "aggregates.csv").is_file() else None

    def terms(self, what: str = "data", sources: Sequence[str] = ()) -> Sequence[str]:
        """The terms code of the MISO files you saved by hand (`data._meta.TERMS_CODE`, the one every parse carries), for
        everything read from them, whatever the source; none for the parameter tables, which cite MISO's public
        governing documents."""
        return () if what in TABLES else (TERMS_CODE,)

    def credit(self) -> str:
        """The terms of the files you saved, in words (`data._meta.TERMS_NOTE`): the shared layer puts it at the top of
        every `markets.*` result on MISO, beside the code `provenance.terms` gives."""
        return TERMS_NOTE

    # -- files -------------------------------------------------------------------------------------------------------
    def _file(self, product: str, day: dt.date, version: str | None = None) -> Path | None:
        folder = self.root() / product / (day + _FILED.get(product, dt.timedelta())).isoformat()
        suffix = f"_{version}." if version else None
        return _in_force(folder, lambda n: F.product_of(n) == product and (suffix is None or suffix in n))

    def _five_minute_all(self) -> list[Path]:
        """Every five-minute LMP file in force in the archive, oldest filing day first. A file's name day says nothing
        this package can rely on about the days it holds, so the days are read from the file (`_five_minute_read`)."""
        base = self.root() / "rt_5min_expost_lmp"
        if not base.is_dir():
            return []
        found = (_in_force(d, lambda n: n.endswith("_5MIN_LMP.zip")) for d in sorted(base.iterdir()) if d.is_dir())
        return [f for f in found if f is not None]

    def _five_minute_read(self, f: Path):
        """(FileInfo, frame) of one five-minute file (read through your column mapping), or an `unavailable` refusal."""
        try:
            st = f.stat()
            info, df = _five_minute_cached(str(f), (st.st_size, st.st_mtime_ns))
        except (FormatError, OSError) as e:
            raise _unreadable(f, getattr(e, "why", None) or str(e)) from None
        _genuine(f, info)
        return info, df

    def _five_minute_files(self, day: dt.date) -> list[Path]:
        """The five-minute files whose rows hold `day`."""
        return [f for f in self._five_minute_all() if day in self._five_minute_read(f)[0].days]

    def _five_minute(self, day: dt.date) -> Read | None:
        """The day's rows of the five-minute file that holds it."""
        for f in self._five_minute_files(day):
            _info, df = self._five_minute_read(f)
            keep = df[df["interval_end"].map(day_of) == day].copy()
            keep.attrs.update(df.attrs)
            return Read(_testable(keep, f), tuple(_filed_twice(f)))
        return None

    def _price_file(self, source: str, day: dt.date) -> Path | None:
        """The file `prices` reads for one source on `day`. For the five-minute source, the file that holds the day."""
        if source == "rt_5min_expost_lmp":
            return next(iter(self._five_minute_files(day)), None)
        return self._file(_PRODUCT[source], day, _VERSION.get(source))

    # -- MarketData --------------------------------------------------------------------------------------------------
    def price_days(self, price_source: str | None = None) -> list[dt.date]:
        """The operating days of a source's filed reports. For the five-minute source, the days its files' rows hold
        (each file is read once through your column mapping; one that cannot be read is an `unavailable` refusal)."""
        source = price_source or L.SCORING_SOURCE
        folder = self.root() / _PRODUCT[source]
        if not folder.is_dir():
            return []
        out = set()
        if source == "rt_5min_expost_lmp":
            for f in self._five_minute_all():
                out |= set(self._five_minute_read(f)[0].days)
            return sorted(out)
        for d in folder.iterdir():
            try:
                day = dt.date.fromisoformat(d.name)
            except ValueError:
                continue
            if self._file(_PRODUCT[source], day, _VERSION.get(source)) is not None:
                out.add(day)
        return sorted(out)

    def prices(self, day: dt.date, source: str | None = None) -> Read | None:
        source = source or L.SCORING_SOURCE
        if source not in _PRODUCT:
            raise KeyError(f"no MISO price source {source!r}; known: {', '.join(_PRODUCT)}")
        if source == "rt_5min_expost_lmp":
            return self._five_minute(day)
        f = self._price_file(source, day)
        if f is None:
            return None
        parsed = _parse(f)
        return Read(_testable(parsed.frame(), f), (*_filed_twice(f), *parsed.notes))

    def price_frame(self, day: dt.date, source: str | None = None) -> pd.DataFrame | None:
        """`prices` without its findings."""
        return unread(self.prices(day, source))[0]

    def constraints(self, day: dt.date, price_source: str | None = None) -> Read | None:
        """The day-ahead binding constraints and RDT rows of `day` (posted sign), None when either report is not filed
        or `price_source` is one they do not apply to (module docstring). The list is the two reports together: with
        one missing, an interval where only the other's constraints bound would read as unconstrained (E0 would call
        MISO's prices inconsistent) and E1 would fit the shift factors without them, so a half list is never served;
        `no_data_reason` names the missing report."""
        if price_source not in (None, L.SCORING_SOURCE):
            return None
        by_product = {p: self._file(p, day) for p in ("da_bc", "da_pbc")}
        files = [p for p in by_product.values() if p is not None]
        if len(files) < len(by_product):
            return None
        issues = []
        rows = []
        for path in files:
            parsed = _parse(path)
            issues += [*_filed_twice(path), *parsed.notes]
            for rec in parsed.records:
                if day_of(rec.interval_end) != day:
                    continue
                if rec.kind == "power_balance" and rec.shadow_price > 0:
                    issues.append(f"RDT row {rec.name} at {rec.interval_end} posted a positive shadow price "
                                  f"({rec.shadow_price}), the opposite of MISO's usual sign; E2 and miso.rdt read its "
                                  "magnitude (the sign on RDT rows is unverified)")
                rows.append({"interval_end": rec.interval_end, "constraint": constraint_key(rec),
                             "shadow_price": rec.shadow_price, "penalty_priced": _penalty_priced(rec),
                             "kind": rec.kind, "name": rec.name})
        columns = ["interval_end", "constraint", "shadow_price", "penalty_priced", "kind", "name"]
        frame = pd.DataFrame(rows, columns=columns)
        frame["interval_end"] = pd.to_datetime(frame["interval_end"], utc=True)
        return Read(frame, tuple(issues))

    def constraint_frame(self, day: dt.date, price_source: str | None = None) -> pd.DataFrame | None:
        """`constraints` without its findings."""
        return unread(self.constraints(day, price_source))[0]

    def power_balance(self, day: dt.date, run: str) -> list | None:
        """The RDT rows of `day` in the DA (`da_pbc`) or RT (`rt_pbc`) power-balance report; [] when the filed report has
        none (the RDT did not bind), None when no report for `day` is filed."""
        f = self._covering(f"{run}_pbc", day)
        if f is None:
            return None
        return [r for r in _parse(f).records if r.kind == "power_balance" and day_of(r.interval_end) == day]

    def scheduled_flows(self, day: dt.date) -> dict | None:
        """{(interval end, constraint name): MW} from `rt_irsf`, or None when no report for `day` is filed."""
        f = self._covering("rt_irsf", day)
        if f is None:
            return None
        return {(r.interval_end, rdt_key(r.constraint)): r.mw for r in _parse(f).records if day_of(r.interval_end) == day}

    def region_shares(self, day: dt.date) -> tuple[dict | None, str | None]:
        """({hour end: North/Central share of load}, where it came from): the published regional look-ahead, else a
        masked-supply package's aggregates. (None, None) when neither has the day."""
        f = self._look_ahead(day)
        if f is not None:
            hours: dict = {}
            for r in _parse(f).records:
                if day_of(r.interval_end) == day and r.region.lower() in ("north", "central", "south"):
                    hours.setdefault(r.interval_end, {})[r.region.lower()] = r.mtlf_mw
            shares = {t: s for t, v in hours.items() if (s := _north_central_share(v)) is not None}
            if shares:
                return shares, "sr_la_rg (published regional load forecast)"
        masked = self.masked_root()
        if M.package_id(masked, day) is not None:
            from ..data._time import he_end

            try:
                frame = M.read_aggregates(masked, day)
                shares = {}
                for hour, g in frame.groupby("hour"):
                    demand = {str(a).lower(): float(v) for a, v in zip(g["area"], g["demand"])}
                    share = _north_central_share({k: demand.get(k) for k in ("north", "central", "south")})
                    if share is not None:
                        shares[he_end(day, int(hour))] = share
            except (MaskedError, KeyError, ValueError, OSError) as e:
                return None, f"the masked-supply package could not be read ({type(e).__name__}: {e})"
            if shares:
                return shares, "the masked-supply package's published regional aggregates"
        return None, None

    def _covering(self, product: str, day: dt.date) -> Path | None:
        """The report of `product` that holds market day `day`: the expected filing day first, then a day either side
        (a report's name is its publish day, and the convention is unverified for some products)."""
        base = _FILED.get(product, dt.timedelta())
        for off in (dt.timedelta(), dt.timedelta(days=-1), dt.timedelta(days=1)):
            folder = self.root() / product / (day + base + off).isoformat()
            f = _in_force(folder, _is(product))
            if f is None:
                continue
            try:
                if day in _parse(f).info.days:
                    return f
            except AgentError:
                if not off:  # the expected report is damaged: hand it back, so reading it refuses with why
                    return f
        return None

    def has_report(self, product: str, day: dt.date) -> bool:
        return self._covering(product, day) is not None

    def _look_ahead(self, day: dt.date) -> Path | None:
        """The newest `sr_la_rg` report (a look-ahead, named by publish day; publish days up to a week back are tried)
        that holds `day` and was published on or before it, so the share is one a person had that morning, or None."""
        for k in range(0, 8):
            f = _in_force(self.root() / "sr_la_rg" / (day - dt.timedelta(days=k)).isoformat(), _is("sr_la_rg"))
            try:
                if f is not None and day in _parse(f).info.days:
                    return f
            except AgentError:
                continue
        return None

    def _registry(self) -> NodeRegistry | None:
        d = self.nodes_dir()
        return load_registry(d, market=MARKET_ID) if d is not None else None

    def aggregates(self, day: dt.date) -> list[Aggregate]:
        """The trading hubs as equal-weight aggregates of their members, from the node registry a person supplied (its
        aggregates of kind `hub`). No registry: no aggregate (hub membership is not public, and this package names no
        hub); E0 says so through `aggregate_note`."""
        reg = self._registry()
        if reg is None:
            return []
        return [Aggregate.equal(a.id, reg.weights(a.id, day)) for a in sorted(reg.aggregates_on(day, kind="hub"),
                                                                                key=lambda a: a.id)]

    def aggregate_note(self) -> str | None:
        return None if self.nodes_dir() is not None else ("E0 aggregates: no node registry at <archive>/nodes; hub "
                                                          "membership is not public, so no hub was recomputed")

    def hour_model(self) -> Any:
        from . import e2

        return e2.model(self)

    def results_root(self) -> Path:
        return self._results if self._results is not None else F.data_home() / "backcast"

    def scored(self, rung: str):
        return self.hour_model().scored_metrics() if rung == "E2" else None

    def offer_disclosure(self) -> dict:
        """What `markets guide --market miso` says about offers. The lag is the parameter table's."""
        months = latest("data.offer_posting_delay_months").value
        return {"lag": f"{months} months", "masked": True,
                "note": "cleared offers and bids post masked, with the region only; a code is never attributed to a "
                        "unit or a location"}

    def no_data_reason(self, what: str, day: dt.date | None = None, source: str | None = None) -> str | None:
        """MISO's own words for what a generic op finds missing: why the files are not there, or why they do not apply."""
        filing = ("MISO's terms forbid automated access, so nothing downloads them: save MISO's reports by hand from "
                  "its public site and file them with `chatlmp miso import --files <folder>`")
        if what == "prices":
            source = source or L.SCORING_SOURCE
            if not (self.root().is_dir() and any(p.is_dir() for p in self.root().iterdir())):
                return f"nothing is filed in {self.root()}; {filing}"
            if not self.price_days(source):
                return f"no {source} reports are filed in {self.root()}{self._on_file_instead(source, None)}; {filing}"
            if day is None:
                return None
            return f"no {source} report is filed for {day}{self._on_file_instead(source, day)}; {filing}"
        if what == "constraints":
            if source not in (None, L.SCORING_SOURCE):
                return (f"the binding-constraint reports (da_bc, da_pbc) are the day-ahead dispatch run's: they apply to "
                        f"{L.SCORING_SOURCE}, not to {source}")
            if day is None:
                return None
            gone = self.missing_constraint_reports(day)
            if len(gone) == 1:
                have = "da_pbc" if gone == ("da_bc",) else "da_bc"
                return (f"no {gone[0]} report is filed for {day} (its {have} report is): the binding constraints are "
                        f"the two reports together, and half the list would read the other half's intervals as "
                        f"unconstrained; {filing}")
            return f"no da_bc or da_pbc report is filed for {day}; {filing}"
        if what == "nodes_dir":
            return "no node registry in <archive>/nodes: hub membership is not public"
        return None

    def _on_file_instead(self, source: str, day: dt.date | None) -> str:
        """The other price sources filed (for `day`, or at all), as a pointer to `--source`, or "" when there are none."""
        have = []
        for other in L.ALL_SOURCES:
            if other == source:
                continue
            try:
                days = self.price_days(other)
            except Exception:  # noqa: BLE001 - a source that cannot be listed (no mapping) is simply not offered
                continue
            if days and (day is None or day in days):
                have.append(other)
        if not have:
            return ""
        when = f" for {day}" if day is not None else ""
        return f" ({', '.join(have)} {'is' if len(have) == 1 else 'are'} filed{when}: pass `--source {have[0]}`)"

    def notes(self, op: str) -> tuple[str, ...]:
        return N.statements_for(op)

    def next_steps(self, op: str) -> tuple[str, ...]:
        return N.NEXT_STEPS.get(op, ())

    def missing_constraint_reports(self, day: dt.date) -> tuple[str, ...]:
        """The day-ahead constraint reports (`da_bc`, `da_pbc`) not filed for `day`: empty when both are."""
        return tuple(p for p in ("da_bc", "da_pbc") if self._file(p, day) is None)

    def files(self, what: str, day: dt.date, price_source: str | None = None) -> list[Path]:
        """The files in force that `vintage(what, day)` describes (what a stamp keys by content)."""
        out = self._vintage_files(what, day, price_source)
        return [] if out is None else [p for p in out if p is not None]

    def vintage(self, what: str, day: dt.date | None = None, price_source: str | None = None) -> Any:
        if day is None:
            return None
        if what == "masked":
            return M.package_id(self.masked_root(), day)
        return [(p.name, p.stat().st_size, p.stat().st_mtime_ns) for p in self.files(what, day, price_source)]

    def _vintage_files(self, what: str, day: dt.date, price_source: str | None = None) -> list[Path | None] | None:
        files: list[Path | None]
        if what == "prices":
            files = [self._price_file(price_source or L.SCORING_SOURCE, day)]
        elif what.startswith("prices:"):
            files = [self._price_file(what.split(":", 1)[1], day)]
        elif what == "constraints":
            files = [self._file("da_bc", day), self._file("da_pbc", day)] if price_source in (None, L.SCORING_SOURCE) else []
        elif what.startswith("pbc:"):
            files = [self._covering(f"{what.split(':', 1)[1]}_pbc", day)]
        elif what == "irsf":
            files = [self._covering("rt_irsf", day)]
        elif what == "load":
            files = [self._look_ahead(day)]
        elif what == "aggregates":  # the hubs' members come from the node registry (`aggregates`)
            root = self.nodes_dir()
            files = sorted(p for p in root.rglob("*") if p.is_file()) if root is not None else []
        else:
            files = []
        return files


__all__ = ["MisoData", "constraint_key", "data_root", "rdt_key"]
