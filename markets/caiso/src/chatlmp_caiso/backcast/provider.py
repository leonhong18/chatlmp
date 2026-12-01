"""What CAISO gives the generic `markets.*` ops and the ladder: prices, binding constraints, masked bids and the rest,
read from the OASIS files you downloaded, with the adapters (`MarketData`, chatlmp-markets' docs/interfaces.md).

**Where the data is.** The files folder (`files.files_root()`: `$CHATLMP_CAISO_FILES`, else `<data>/caiso/files`). Any
tree under it is read; each file is known by its own OASIS name (`files.identify`: its product and operating day).
Nothing here downloads, and a day with no files is "no data" (the rung skips it with that reason). `chatlmp caiso import
--files PATH` copies downloads in. Re-cleared rows go to `results_root()` (`<data>/caiso/backcast`) and a node registry to
`nodes_root()` (`<data>/caiso/nodes`): everything the package keeps is under `<data>/caiso/`, never in the release
asset's folder `<data>/markets/caiso/`, which a fetch or build of the asset replaces whole.

**Versions.** Of two files of one report and day, the newest generation stamp wins (`oasis.latest`), the others are named
among the read's findings as set aside. The real-time all-node price reports (`files.HOURLY`) come one hour per download,
so all of a day's files are read together; E0's shared coverage rule fails a day with fewer than half its intervals
(`E0Spec.min_coverage`) and notes a shorter shortfall.

**Rows.** `prices(day, source)` gives one row per node and interval in OASIS's data-item names, plus `area`.

**Areas.** A node's name does not always say its BAA (a prefix like `PACW_...` can also name an unpriced transfer node).
What does say it is the published energy price, one value per BAA and interval. So `area` is the Market's location where
the node has one, else the BAA whose located nodes have this node's energy price in every interval, else the BAA id the
name starts with, else CISO. The located nodes are the ELAPs (`ELAP_<BAA>-APND`) and DLAPs listed in your own
`ATL_APNODE` file when one is in the folder (`located`); no node list ships with the package. A node that matches none
stays on its name and is named among the read's findings. Where a BAA's price ties another's all day, the name decides,
then CISO. The energy check is therefore report-only: it holds by construction for matched nodes.

**Zero nodes.** A node whose every item is $0 in every interval of a day-ahead file is not priced there, whatever its name
(WEIM-only BAAs and transfer nodes named `<BAA>_...`): it is dropped. A BAA outside the day's EDAM area with a nonzero item is kept and named among the findings: the footprint
would be stale.

The fall-back hour (HE25) is normal: every time is the file's GMT interval end.

**Constraints.** `constraints(day)` keys a binding constraint by id and cause together: one constraint can bind under
several contingencies in an hour, each with its own shadow price and shift factors (`data.constraints`). `shadow_price` is
the canonical μ ≥ 0, the magnitude in the constraint's limiting direction, and `posted_shadow_price` the published value:
published files post branch constraints positive and nomograms (`_NG`) negative, one sign per constraint and day. A key posted
with both signs in a day keeps them, and the read's findings name it.

**Aggregates.** Hub and LAP weights are not published, so `aggregates(day)` is empty unless the provider is given
weights (`weights=`); a recompute from published weights runs when they exist and reports its residual.

**Findings travel with the read.** `prices`, `constraints` and `parsed` return a `chatlmp_markets.data.Read(value,
issues)`: what the adapter and the footprint check noticed, or `Read(None, (why,))` when the files cannot be read. None
means no file. The provider keeps no findings between calls, since MCP calls run on separate threads.

**Sources.** `prices`, `price_days` and `vintage` read any of `PRICE_PRODUCTS`, the day-ahead one by default. `constraints`
takes no source on purpose: it reads the day-ahead report, the one layout sampled, so the generic ops refuse a real-time
source's binding constraints rather than score them against another process's.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import os
import csv
import zipfile
import zlib
from collections.abc import Callable, Sequence
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from chatlmp.agent import testhooks
from chatlmp_markets import active_areas
from chatlmp_markets.backcast import Aggregate
from chatlmp_markets.data import TABLES, MarketData, Read, archive_mark, unread

from .. import data as adapters
from .. import files as F
from ..commands import notes as agent_notes
from ..data import bids as bid_data
from ..data import constraints as cons_data
from ..data import lmp as lmp_data
from ..data import oasis as O
from ..data import reserves as reserve_data
from ..rules import reader
from ..tables import table
from . import ladder

FILES_ENV = F.FILES_ENV
RESULTS_ENV = "CHATLMP_CAISO_BACKCAST"
NODES_ENV = "CHATLMP_CAISO_NODES"
PRICE_PRODUCTS = dict(ladder.SOURCE_PRODUCTS)
E0_SOURCES = tuple(PRICE_PRODUCTS)
CONSTRAINT_PRODUCT = "dam-nomogram"
BID_PRODUCT = "pub-bid-dam"
ATL_PRODUCT = "atl-apnode"
FRAMES_KEPT = 8
data_root = F.data_root
files_root = F.files_root


def _root(env: str, leaf: str) -> Path:
    """`$<env>`, else `<data>/caiso/<leaf>` (`files.own_root`: outside the release asset's folder)."""
    if os.environ.get(env, "").strip():
        return Path(os.environ[env]).expanduser()
    return F.own_root() / leaf


def results_root() -> Path:
    return _root(RESULTS_ENV, "backcast")


def nodes_root() -> Path:
    return _root(NODES_ENV, "nodes")


def no_files_reason(product: str) -> str:
    """Why the files folder holds nothing of `product`: the one sentence every refusal of it uses."""
    p = F.BY_KEY.get(product)
    what = f"{product} ({p.report}{'' if p.group else ' ' + p.qualifier}) files" if p else f"{product} files"
    return (f"your CAISO files folder holds no {what}: no op here fetches anything from OASIS or any CAISO API; "
            f"download them yourself from {F.DOWNLOAD_PAGE}, under CAISO's terms, and add them with "
            f"`chatlmp caiso import --files PATH` (folder ${FILES_ENV}, else <data>/caiso/files)")


def scan(root: Path) -> tuple[dict[str, dict[dt.date, list[Path]]], list[Path]]:
    """({product: {day: [files]}}, the files whose name no product knows) for every file under `root`. Hidden files
    and folders, and the `SYNTHETIC` mark, are skipped."""
    index: dict[str, dict[dt.date, list[Path]]] = {}
    unknown: list[Path] = []
    if not root.is_dir():
        return index, unknown
    for f in sorted(root.rglob("*")):
        rel = f.relative_to(root)
        if any(part.startswith(".") for part in rel.parts) or f.name == "SYNTHETIC" or not f.is_file():
            continue
        hit = F.identify(f.name)
        if hit is None:
            unknown.append(f)
            continue
        index.setdefault(hit.product, {}).setdefault(hit.day, []).append(f)
    return index, unknown


def node_area(location: str, areas: Sequence[str], known: dict[str, str]) -> str:
    """The BAA of a node: the Market's location, else the longest BAA id the name starts with, else CISO."""
    if location in known:
        return known[location]
    best = None
    for a in areas:
        if location.startswith(f"{a}_") and (best is None or len(a) > len(best)):
            best = a
    return best or areas[0]


def energy_areas(frame: pd.DataFrame, energy: str, areas: Sequence[str], known: dict[str, str],
                 tolerance: float = 2 * ladder.ROUNDING) -> tuple[dict[str, str], set[str]]:
    """({location: BAA}, the nodes whose energy price matches no BAA) for one file's priced rows (module docstring,
    "Areas"). A BAA's reference is the energy price of one of its located nodes; a BAA with no located node in the file has
    no reference, so its named nodes stay on their names."""
    series = frame.pivot_table(index="interval_end", columns="location", values=energy, aggfunc="first")
    refs: dict[str, np.ndarray] = {}
    for loc in series.columns:
        a = known.get(loc)
        if a is not None and a not in refs:
            refs[a] = series[loc].to_numpy(dtype=float)
    out: dict[str, str] = {}
    unmatched: set[str] = set()
    for loc in series.columns:
        if loc in known:
            out[loc] = known[loc]
            continue
        named = node_area(loc, areas, known)
        values = series[loc].to_numpy(dtype=float)
        matches = [a for a, ref in refs.items() if _same(values, ref, tolerance)]
        if named in matches or named not in refs:
            out[loc] = named
        elif matches:
            out[loc] = areas[0] if areas[0] in matches else sorted(matches)[0]
        else:
            out[loc] = named
            unmatched.add(loc)
    return out, unmatched


def _same(a: np.ndarray, b: np.ndarray, tolerance: float) -> bool:
    both = np.isfinite(a) & np.isfinite(b)
    return bool(both.any()) and bool((np.abs(a[both] - b[both]) <= tolerance + 1e-9).all())


class CaisoData(MarketData):
    """The provider. `root` and `results` default to the environment (module docstring); `weights(day)` gives
    {aggregate location: {member location: weight}} where published weights exist; `fleet` is the public fleet rows E2
    may spread unattributed offers by (`chatlmp_markets.backcast.FleetUnit`, never joined to a masked code)."""

    def __init__(self, root: Path | str | None = None, results: Path | str | None = None,
                 weights: Callable[[dt.date], dict[str, dict[str, float]]] | None = None, fleet: Sequence[Any] = ()):
        self._root = Path(root) if root is not None else None
        self._results = Path(results) if results is not None else None
        self._weights = weights
        self.fleet = tuple(fleet)
        self._frames: dict[tuple, Read] = {}

    # -- the files folder -------------------------------------------------------------------------------------------
    # No `archive()`: the package downloads nothing. The files folder is `files_dir()`, filled by `import_files` (the
    # import hook: `caiso.import` calls it; there is no shared `markets import` command yet).
    def files_dir(self) -> Path:
        """The folder of the user's OASIS files (`files.files_root()`, or the folder this provider was given)."""
        return self._root if self._root is not None else files_root()

    def import_files(self, paths: Sequence[str | Path]) -> dict[str, Any]:
        """Copy OASIS files the user downloaded (or folders of them) into `files_dir()` (`importer`, which says how):
        {folder, imported, unchanged, refused, hidden, files: [{path, name, status, product, day, reason, stored}]}.
        Never contacts a host and never overwrites a different file the readers can read."""
        from .. import importer

        root, outcomes, hidden = importer.run([str(p) for p in paths], self.files_dir())
        count = {s: sum(o.status == s for o in outcomes) for s in ("imported", "unchanged", "refused")}
        return {"folder": str(root), **count, "hidden": hidden, "files": [o.row() for o in outcomes]}

    def synthetic_mark(self, what: str = "data") -> str | None:
        """The shared mark read at the files folder's root (a `SYNTHETIC` file there: invented test data)."""
        return archive_mark(self.files_dir(), what)

    def terms(self, what: str = "data", sources: Sequence[str] = ()) -> Sequence[str]:
        """The terms code of the OASIS files you downloaded (`files.TERMS_CODE`, the one every `caiso.*` result and
        parse carries), for everything read from them, whatever the source; none for the parameter tables, which cite
        CAISO's public tariff, manuals and specification."""
        return () if what in TABLES else (F.TERMS_CODE,)

    def credit(self) -> str:
        """The credit CAISO's terms ask for (`files.MARKET_CREDIT`): the shared layer puts it at the top of every
        `markets.*` result on CAISO. It names the California ISO without "(OASIS)", because such a result may show only
        the parameter tables (`markets params`), which restate the tariff and manuals; the `caiso.*` ops over your
        OASIS files carry `files.CREDIT`."""
        return F.MARKET_CREDIT

    def results_root(self) -> Path:
        return self._results if self._results is not None else results_root()

    def params_dir(self) -> Path:
        from ..tables import params_dir

        return params_dir()

    def nodes_dir(self) -> Path | None:
        """The folder `nodes.run` wrote (`nodes.csv`, `aggregates.csv`, `memberships.csv`): None until one exists."""
        d = nodes_root()
        return d if (d / "nodes.csv").is_file() else None

    def offer_disclosure(self) -> dict[str, Any]:
        """What `markets guide --market caiso` says about offers: the T+90 rule (`data.pub_bid.lag_days`)."""
        days = int(float(table().at("data.pub_bid.lag_days", dt.date.today()).value))
        return {"lag": f"{days} days", "masked": True,
                "note": f"public bids (PUB_BID) appear {days} days after the operating day (T+{days}), masked, with no "
                        "location and no awards; a masked id is never attributed to a unit or a location"}

    # -- what the generic ops say about CAISO -------------------------------------------------------------------------
    def notes(self, op: str) -> Sequence[str]:
        return agent_notes.facts(agent_notes.GENERIC.get(op, ()))

    def next_steps(self, op: str) -> Sequence[str]:
        return (*agent_notes.NEXT, *agent_notes.NEXT_BY_OP.get(op, ())) if op in agent_notes.GENERIC else ()

    def no_data_reason(self, what: str, day: dt.date | None = None, source: str | None = None) -> str | None:
        """Why `what` has nothing: that no op fetches and how to import, when the folder holds none of its product, else
        what reading the day's files found, else that the day has no file."""
        if what == "nodes_dir":
            return (f"the node registry is not built here: run chatlmp_caiso.nodes.run and point ${NODES_ENV} at its registry "
                    "folder. Without it, a node's prices and its inferred BAA are in `markets decompose --location <id>`; "
                    "a registry would not name a unit either")
        if what == "prices":
            src = source or ladder.E0_SOURCE
            product = PRICE_PRODUCTS.get(src)
            return None if product is None else self._why_none(product, day, lambda: self.prices(day, src))
        if what == "constraints":
            return self._why_none(CONSTRAINT_PRODUCT, day, lambda: self.constraints(day))
        if what == "hour_model":
            return self._why_no_hour_model(day)
        return None

    def _why_no_hour_model(self, day: dt.date | None) -> str:
        """Why E2 has no day (or not `day`), naming the remedy: the products it clears from, on the same day."""
        from .e2 import NEEDED, READ

        need = (f"E2 clears a day only where your files folder holds {', '.join(NEEDED)} on that day (and "
                f"{', '.join(READ[:2])}, or each hour names what it lacks)")
        if day is None:
            absent = [p for p in NEEDED if not self._days(p)]
            lacks = f"it holds no {', '.join(absent)} at all" if absent else "they are never all on one day"
        else:
            absent = [p for p in NEEDED if not self.files(p, day)]
            if not absent:
                return f"{need}; all of them are on file for {day}, so its hours say what each lacks"
            lacks = f"it holds no {', '.join(absent)} for {day}"
        return (f"{need}; {lacks}. No op here fetches anything: download those reports yourself "
                f"from {F.DOWNLOAD_PAGE} and add them with `chatlmp caiso import --files PATH` (folder ${FILES_ENV})")

    def _why_none(self, product: str, day: dt.date | None, read: Callable[[], Any]) -> str | None:
        if not self._days(product):
            return no_files_reason(product)
        if day is None:
            return None
        if not self.files(product, day):
            return f"your files folder has no {product} files for {day}"
        found = "; ".join(unread(read())[1][:5])
        if not found:
            return None
        return (f"{found}. The {product} file for {day} in your files folder does not read: download it again from "
                f"{F.DOWNLOAD_PAGE} and add it with `chatlmp caiso import --files PATH`, which replaces a copy the "
                "readers cannot read")

    def files(self, product: str, day: dt.date) -> list[Path]:
        """The files `product` reads on `day` (module docstring, "Versions"): the newest version of each report and day
        (`oasis.latest`), or every file of the day for the hour-by-hour real-time reports (`files.HOURLY`)."""
        found = self._index().get(product, {}).get(day, [])
        if not found or product in F.HOURLY:
            return sorted(found, key=lambda p: p.name)
        names: dict[O.FileName, Path] = {}
        for f in found:
            try:
                names[O.parse_name(f.name)] = f
            except O.FormatError:  # matched a product's pattern but not OASIS's name rule: not read
                continue
        return sorted((names[fn] for fn in O.latest(list(names)).values()), key=lambda p: p.name)

    def set_aside(self, product: str, day: dt.date) -> list[Path]:
        """The day's files of `product` that `files` does not read: older versions of the same report and day."""
        read = set(self.files(product, day))
        return sorted((f for f in self._index().get(product, {}).get(day, []) if f not in read), key=lambda p: p.name)

    def _index(self) -> dict[str, dict[dt.date, list[Path]]]:
        return scan(self.files_dir())[0]

    def aside_note(self, product: str, day: dt.date) -> str | None:
        """The older versions of a day set aside, in words (None when there are none)."""
        aside = self.set_aside(product, day)
        if not aside:
            return None
        shown = ", ".join(f.name for f in aside[:4]) + (f" and {len(aside) - 4} more" if len(aside) > 4 else "")
        return (f"{product} on {day}: {len(aside)} older versions of the day set aside, not read ({shown}): the newest "
                "generation stamp is read alone")

    def days(self, product: str) -> list[dt.date]:
        """The days of `product` with at least one file in the folder, oldest first."""
        return self._days(product)

    def stamp(self, product: str, day: dt.date | None) -> list[tuple[str, int, int]]:
        """(name, size, mtime_ns) of each file `product` reads on `day` (hash_extra of the CAISO ops): any new or changed
        file changes the stamp."""
        return [] if day is None else [(f.name, f.stat().st_size, f.stat().st_mtime_ns) for f in self.files(product, day)]

    def _days(self, product: str) -> list[dt.date]:
        return sorted(self._index().get(product, {}))

    def located(self, day: dt.date | None = None) -> dict[str, str]:
        """{location: BAA} of the aggregate nodes your newest `ATL_APNODE` file (on or before `day`) lists whose BAA its
        id names: each ELAP (`ELAP_<BAA>-APND`) of a BAA in the footprint, and each DLAP (`DLAP_*-APND`) as CISO. Empty
        without such a file: no node list ships with the package."""
        from ..data import registry
        from ..market import MARKET

        days = [x for x in self._days(ATL_PRODUCT) if day is None or x <= day]
        if not days:
            return {}
        try:
            rows = registry.parse(self.files(ATL_PRODUCT, max(days))).records
        except (O.FormatError, O.OasisError, OSError, ValueError, zipfile.BadZipFile):
            return {}
        areas = {a.id for a in MARKET.areas}
        out: dict[str, str] = {}
        for r in rows:
            loc = r.id.removesuffix("-APND")
            if loc.startswith("ELAP_") and loc[5:] in areas:
                out[loc] = loc[5:]
            elif loc.startswith("DLAP_"):
                out[loc] = "CISO"
        return out

    def price_days(self, price_source: str | None = None) -> list[dt.date]:
        product = PRICE_PRODUCTS.get(price_source or ladder.E0_SOURCE)
        return self._days(product) if product is not None else []

    def vintage(self, what: str, day: dt.date | None = None, price_source: str | None = None) -> Any:
        if day is None:
            return None
        product = {"prices": PRICE_PRODUCTS.get(price_source or ladder.E0_SOURCE), "constraints": CONSTRAINT_PRODUCT}.get(what)
        if product is None:
            return None
        return [(f.name, f.stat().st_size, f.stat().st_mtime_ns) for f in self.files(product, day)]

    def package_id(self, day: dt.date, products: Sequence[str]) -> str | None:
        """A stamp of the files a day's back-cast reads: None unless every product has a file that day."""
        h = hashlib.sha256()
        for p in products:
            files = self.files(p, day)
            if not files:
                return None
            for f in files:
                h.update(f"{p}/{f.name}/{f.stat().st_size}/{f.stat().st_mtime_ns}".encode())
        return h.hexdigest()[:16]

    # -- prices and constraints -------------------------------------------------------------------------------------
    def prices(self, day: dt.date, source: str | None = None):
        src = source or ladder.E0_SOURCE
        product = PRICE_PRODUCTS.get(src)
        if product is None:
            return None
        files = self.files(product, day)
        if not files:
            return None
        testhooks.at("caiso.prices")  # a back-cast's runner can be held or killed mid-window (tests only)
        key = ("prices", src, tuple((f.name, f.stat().st_mtime_ns) for f in files))
        if key in self._frames:
            return self._frames[key]
        res, why = self._read(product, day, lambda: lmp_data.parse(files))
        told = [x for x in (self.aside_note(product, day),) if x]
        if res is None:
            return Read(None, (why, *told))
        msgs = [str(i) for i in res.issues] + told
        if not res.records:
            return Read(None, tuple(msgs))
        from ..market import MARKET

        areas = tuple(a.id for a in MARKET.areas)
        known = {**{loc.id: loc.area for loc in MARKET.locations}, **self.located(day)}
        items = lmp_data.items()
        by_item = {f: item for item, f in items.items()}
        energy = next(i for i, f in items.items() if f == "energy")
        dam = src == ladder.E0_SOURCE
        frame = pd.DataFrame([{"interval_end": r.interval_end, "location": r.location,
                               **{by_item[f]: getattr(r, f) for f in lmp_data.FIELDS}} for r in res.records])
        frame["interval_end"] = pd.to_datetime(frame["interval_end"], utc=True)
        if dam:  # a node at $0 in every item and interval is not priced in the day-ahead market
            priced = frame[list(items)].fillna(0.0).ne(0.0).any(axis=1).groupby(frame["location"]).transform("any")
            if (~priced).any():
                zero = sorted(frame.loc[~priced, "location"].unique())
                named = ", ".join(zero[:5]) + (f" and {len(zero) - 5} more" if len(zero) > 5 else "")
                msgs.append(f"{len(zero)} nodes ({int((~priced).sum())} node-hours) at $0 in every item of the day-ahead "
                            f"file dropped: WEIM-only BAAs and transfer nodes, not priced there ({named})")
                frame = frame[priced].reset_index(drop=True)
        if not len(frame):
            return Read(None, tuple(msgs))
        area_of, unmatched = energy_areas(frame, energy, areas, known)
        frame.insert(2, "area", frame["location"].map(area_of))
        if unmatched:
            msgs.append(f"{len(unmatched)} nodes match no BAA's energy price, read from their names instead: "
                        f"{sorted(unmatched)[:5]}")
        active = set(active_areas(MARKET, table(), day, "da")) if dam else set(areas)
        if dam:
            outside = sorted(set(frame["area"]) - active)
            if outside:
                msgs.append(f"BAAs {outside} are outside the day's EDAM area but carry nonzero day-ahead prices: check "
                            "the footprint rows (area.active.*)")
        read = Read(frame, tuple(msgs))
        while len(self._frames) >= FRAMES_KEPT:  # a long window of all-node files must not grow without limit
            self._frames.pop(next(iter(self._frames)))
        self._frames[key] = read
        return read

    def constraints(self, day: dt.date):
        files = self.files(CONSTRAINT_PRODUCT, day)
        if not files:
            return None
        res, why = self._read(CONSTRAINT_PRODUCT, day, lambda: cons_data.parse(files))
        if res is None:
            return Read(None, (why,))
        rows = [{"interval_end": r.interval_end, "constraint": f"{r.constraint}|{r.cause}", "posted_shadow_price": r.price}
                for r in res.records if r.market_run == "DAM" and r.price is not None]
        frame = pd.DataFrame(rows, columns=["interval_end", "constraint", "posted_shadow_price"])
        msgs = [str(i) for i in res.issues]
        if len(frame):
            frame["interval_end"] = pd.to_datetime(frame["interval_end"], utc=True)
            g = frame.groupby("constraint")["posted_shadow_price"]
            mixed = sorted(g.min()[(g.min() < 0) & (g.max() > 0)].index)
            if mixed:
                msgs.append(f"{len(mixed)} constraints are posted with both signs in a day, so their shadow prices are left "
                            f"as posted: {mixed[:5]}")
            posted = frame["posted_shadow_price"]
            frame["shadow_price"] = posted.where(frame["constraint"].isin(mixed), posted.abs())
        else:
            frame["shadow_price"] = pd.Series(dtype=float)
        return Read(frame, tuple(msgs))

    def node_areas(self, day: dt.date) -> dict[str, str]:
        """{location: BAA} from `day`'s day-ahead prices (module docstring, "Areas"); empty without a readable file."""
        frame = unread(self.prices(day, ladder.E0_SOURCE))[0]
        if frame is None:
            return {}
        return dict(zip(frame["location"].astype(str), frame["area"].astype(str)))

    def aggregates(self, day: dt.date):
        if self._weights is None:
            return []
        return [Aggregate(a, m) for a, m in self._weights(day).items()]

    def bid_rows(self, day: dt.date) -> list[bid_data.BidRow]:
        files = self.files(BID_PRODUCT, day)
        if not files:
            return []
        res, _ = self._read(BID_PRODUCT, day, lambda: bid_data.parse(files))
        return [] if res is None else res.records

    def parsed(self, product: str, day: dt.date) -> Read | None:
        """One product's records on a day through its adapter, with what it noticed; None when no file, and
        `Read(None, (why,))` when the files cannot be read."""
        files = self.files(product, day)
        if not files:
            return None
        res, why = self._read(product, day, lambda: adapters.parse_product(product, files))
        if res is None:
            return Read(None, (why,))
        return Read(res.records, tuple(str(i) for i in res.issues[:20]))

    def records(self, product: str, day: dt.date) -> list:
        """`parsed` for a caller with nowhere to report findings: the records, or nothing."""
        return unread(self.parsed(product, day))[0] or []

    def _read(self, product: str, day: dt.date, parse: Callable[[], Any]) -> tuple[Any, str | None]:
        """(an adapter's parse, None), or (None, why) when the day's files are not readable: a malformed or error file
        on a day is "no data that day" with the reason, never a crash of the op that asked."""
        try:
            return parse(), None
        except (O.FormatError, O.OasisError, zipfile.BadZipFile, zlib.error, csv.Error, EOFError, NotImplementedError,
                OSError, UnicodeError, ValueError) as e:
            return None, f"{product} on {day} is not readable: {type(e).__name__}: {e}"

    def reserve_values(self, product: str, day: dt.date) -> list[reserve_data.ReserveValue]:
        return self.records(product, day)

    # -- the back-cast ---------------------------------------------------------------------------------------------
    def hour_model(self):
        from .e2 import model

        return model(self)

    def scored(self, rung: str):
        if rung != "E2":
            return None
        return self.hour_model().scored_metrics()


@lru_cache(maxsize=1)
def provider() -> CaisoData:
    """The plug-in's provider (`DATA`), reading the files folder named by the environment."""
    reader()  # the tables must load
    return CaisoData()


__all__ = ["ATL_PRODUCT", "BID_PRODUCT", "CONSTRAINT_PRODUCT", "CaisoData", "E0_SOURCES", "FILES_ENV",
           "PRICE_PRODUCTS", "RESULTS_ENV", "energy_areas", "files_root", "no_files_reason", "node_area", "provider",
           "results_root", "scan"]
