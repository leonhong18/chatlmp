"""What SPP gives the generic `markets.*` ops and the back-cast (`chatlmp_markets.data.MarketData`): SPP-format files found
by name under one folder, turned into the frames the shared rungs read.

**The folder.** Your SPP files folder (`chatlmp_spp.files.folder()`: `$CHATLMP_SPP_FILES`, else `<data>/spp/files`;
or `SppData(root)`): any tree holding SPP's files under their portal names (`data.names.identify` says which product
and day each file holds; `.part`, interval, monthly and annual-zip files are ignored; the newest file wins per product
and day). With no files there is no data, and every op refuses with that reason. You download SPP's files yourself; the
package never fetches anything (`chatlmp spp import --files PATH` copies them in). The back-cast's results and a copied
node registry sit under `<data>/spp/` too, never under `<data>/markets/spp/`, which a data-release fetch replaces whole.

**What each rung reads.**
- E0, E1: `prices(day, source)` (the settlement-location rows with the day's bus rows joined for location sources, so
  a hub's members are priced) and `constraints(day, price_source)` (the process of that price source), each row marked by
  `rules.vrl`: `penalty_class` `operating` or `operating_m2m`, `penalty_priced` true for a VRL-priced shadow price, `m2m`
  true on a market-to-market flowgate, `either_sign` true on a market-area or phase-shifter row (types MA, MCE: SPP posts
  those with either sign, so E1 keeps them in the fit and skips only their sign test). `aggregates(day)` gives the hubs from `Hub_Definitions.csv` with their documented
  residuals. Both reads return a `Read`, carrying what the adapter noticed in the files.
- E2: `hour_model()` over `backcast.e2.SppE2Source`.

Times are the files' GMT columns (`interval_end`, tz-aware UTC). A constraint key is the constraint name with its
contingency, because each contingency of a flowgate is its own row with its own shift factors.
"""
from __future__ import annotations

import datetime as dt
import os

import time
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import pandas as pd

from chatlmp_markets.backcast.e1 import EITHER_SIGN
from chatlmp_markets.data import TABLES, MarketData, Read

from chatlmp.agent.errors import AgentError

from chatlmp_markets.data import archive_mark

from .. import data as D
from .. import files as F
from .. import tables
from ..commands import facts
from ..data import constraints as C
from ..data import lmp as L
from ..data import names
from ..data import registry as R
from ..rules import vrl
from . import ladder as lad

ROOT_ENV = F.FILES_ENV
INDEX_TTL = 60.0  # seconds a file listing is reused, so a long-lived process sees new files
_SKIPPED_KINDS = ("interval", "latest", "monthly", "annual")
_LMP = {src: product for product, (src, _, _) in L.PRODUCTS.items()}  # price source -> product
_BUS_OF = {"da_lmp_by_location": "da_lmp_by_bus", "rtbm_lmp_by_location": "rtbm_lmp_by_bus"}
_CONSTRAINT_PRODUCT = {"da": "spp.da-bc", "rt": "spp.rtbm-bc"}
BOUND_STATES =("", "BINDING", "BREACHED")  # BREACHED: relaxed at its VRL, the rows a real-time VRL count is about
CONSTRAINT_COLUMNS = ["interval_end", "constraint", "shadow_price", "limit", "penalty_class", "penalty_priced", "m2m",
                      "monitored", "contingency", "type", EITHER_SIGN]
NO_ARCHIVE_FIX = ("download SPP's files yourself from its public Integrated Marketplace portal (SPP's terms apply) and "
                  "copy them in with `chatlmp spp import --files PATH`, or set "
                  f"${ROOT_ENV} to a folder holding them under their portal names (any tree); nothing here fetches")
HUBS_UNKNOWN = ("hub list unknown: no Hub_Definitions.csv in your SPP files folder, so no hub is recomputed (the package "
                "names no hub of its own; download the file from SPP's modeling-reports page and `chatlmp spp import --files` it)")
NO_ARCHIVE_REASON = (f"no SPP portal files in your SPP files folder (${ROOT_ENV}, else <data root>/spp/files), and the "
                     f"package fetches none: {NO_ARCHIVE_FIX}")


@dataclass(frozen=True)
class Found:
    product: str
    day: dt.date | None
    path: Path


class Files:
    """The SPP files under one root, by (product, operating day), with undated snapshots under day None."""

    def __init__(self, root: Path):
        self.root = root
        self._by: dict[tuple[str, dt.date | None], Found] = {}
        for p in sorted(root.rglob("*")) if root.is_dir() else ():
            if p.is_dir() or p.name.startswith(".") or not p.name.lower().endswith(".csv"):
                continue
            try:
                fn = names.identify(p.name)
            except ValueError:
                continue
            if fn.kind in _SKIPPED_KINDS:
                continue
            key = (fn.product, fn.day)
            prev = self._by.get(key)
            if prev is None or (p.stat().st_mtime, str(p)) >= (prev.path.stat().st_mtime, str(prev.path)):
                self._by[key] = Found(fn.product, fn.day, p)

    def at(self, product: str, day: dt.date) -> Path | None:
        """The product's file for the day, or None. A file deleted since the listing (a long-lived server's listing
        lives `INDEX_TTL`) counts as gone, so it cannot turn into an error further down."""
        f = self._by.get((product, day))
        return None if f is None or not f.path.is_file() else f.path

    def snapshot(self, product: str, day: dt.date | None = None) -> Path | None:
        """The product's undated snapshot, or its newest dated file on or before `day` (the newest of all without one)."""
        if (product, None) in self._by:
            return self._by[(product, None)].path
        dated = sorted((f.day, str(f.path)) for (p, d), f in self._by.items() if p == product and d is not None)
        if day is not None:
            dated = [x for x in dated if x[0] <= day] or dated
        return Path(dated[-1][1]) if dated else None

    def days(self, product: str) -> list[dt.date]:
        """The product's days with a file still there (a broken link or a file deleted since the listing is not a day)."""
        return sorted(d for (p, d), f in self._by.items() if p == product and d is not None and f.path.is_file())

    def any(self) -> bool:
        """Whether the folder holds any SPP file at all."""
        return bool(self._by)

    def products(self) -> set[str]:
        """The products the folder holds a file of."""
        return {p for (p, _d) in self._by}


@lru_cache(maxsize=8192)
def market_builds(day: dt.date) -> bool:
    """Whether SPP's market can be built on `day`: tables open-ended from their first document build only then."""
    from ..market import build

    try:
        build(day)
    except (tables.MissingParam, ValueError):
        return False
    return True


@lru_cache(maxsize=64)
def _parsed(path: str, mtime_ns: int, product: str, day: dt.date | None):
    return D.parse(Path(path), product, day=day, name=Path(path).name)


def parsed(path: Path, product: str, day: dt.date | None):
    return _parsed(str(path), path.stat().st_mtime_ns, product, day)


def checked(path: Path, product: str, day: dt.date | None):
    """`parsed`, with a file that is not in SPP's format (or vanished mid-read) refused as `unavailable` naming it: an
    op never turns a bad archive file into an internal error."""
    try:
        return parsed(path, product, day)
    except D.FormatError as e:
        raise AgentError("unavailable", f"market 'spp': {path.name} is not in SPP's format for {product}: {e}",
                         f"replace {path.name} with a fresh download (`chatlmp spp import --files`); no other file is "
                         "affected",
                         {"market": "spp", "file": path.name, "product": product}) from None
    except OSError as e:
        raise AgentError("unavailable", f"market 'spp': {path.name} cannot be read: {e}",
                         f"check ${ROOT_ENV}; the file may have been replaced while it was read",
                         {"market": "spp", "file": path.name, "product": product}) from None


def constraint_key(r: C.ConstraintRecord) -> str:
    """One shift-factor row per row the adapter calls distinct (`constraints.key`, without market and interval): name, then
    monitored facility, contingent facility and contingency. The shared ops refuse a day whose table repeats a
    constraint-interval, so a key that merged two distinct rows would refuse the whole day."""
    return "|".join(C.key(r)[1:5]).rstrip("|")


def _process(price_source: str | None) -> str:
    """The market process a price source belongs to, so its prices are read with that process's constraints."""
    return "rt" if (price_source or "").startswith("rtbm") else "da"


# The portal products the other kinds of data are read from (`read_products`): the hubs E0 recomputes, and the modeling
# reports `nodes.registry` builds the node registry from.
_READS = {"aggregates": ("spp.hub-definitions",),
          "nodes": ("spp.sl-pnode-registry", "spp.hub-definitions", "spp.interface-definitions")}


def read_products(what: str, sources: Sequence[str] = ()) -> list[str]:
    """The portal products `what` is read from with these price sources (the default source when none is named; every
    source for `data`, which is all of it): a location source's prices come with its bus file, constraints with the
    market-to-market flowgate list. Empty for anything not read from your files (the parameter tables)."""
    srcs = [s for s in sources if s]
    if what == "data":
        every = srcs or list(_LMP)
        return list(dict.fromkeys(p for w in ("prices", "constraints", *_READS) for p in read_products(w, every)))
    srcs = srcs or [lad.DEFAULT_SOURCE]
    if what == "prices":
        return [p for s in srcs if s in _LMP for p in (_LMP[s], *([_LMP[_BUS_OF[s]]] if s in _BUS_OF else []))]
    if what == "constraints":
        return [*(_CONSTRAINT_PRODUCT[_process(s)] for s in srcs), "spp.m2m-flowgates"]
    return list(_READS.get(what, ()))


def _m2m(files: Files, day: dt.date) -> tuple[set[str], list[str]]:
    """(flowgate ids and names under market-to-market coordination on the day, the list file's findings); empty when no list
    is on file."""
    p = files.snapshot("spp.m2m-flowgates", day)
    if p is None:
        return set(), []
    read = checked(p, "spp.m2m-flowgates", None)
    out = set()
    for f in read.records:
        out |= {f.nerc_id, f.name}
    return {x for x in out if x}, read.findings()


class SppData(MarketData):
    """`chatlmp_markets.data.MarketData` for SPP (module docstring)."""

    def __init__(self, root: str | Path | None = None):
        self._root = None if root is None else str(root)
        self._files: Files | None = None
        self._files_at = 0.0

    # -- where things are ------------------------------------------------------------------------------------------
    def root(self) -> Path | None:
        """`SppData(root)`, else your SPP files folder (`files.folder()`), which need not exist yet."""
        if self._root is not None:
            return Path(self._root).expanduser() if self._root.strip() else None
        return F.folder()

    def files(self) -> Files:
        root = self.root()
        if root is None:
            return Files(Path("/nonexistent"))
        if self._files is None or self._files.root != root or time.monotonic() - self._files_at > INDEX_TTL:
            self._files = Files(root)
            self._files_at = time.monotonic()
        return self._files

    def params_dir(self):
        return tables.PARAMS

    def nodes_dir(self) -> Path | None:
        """The built node registry, `<data root>/spp/nodes` (`files.nodes_folder`), when a run has been copied there.
        Generated from your SPP files and the network, so it lives with your data, never in this repository, and never
        in the release's asset folder (`<data root>/markets/spp`, which a fetch replaces whole)."""
        folder = F.nodes_folder()
        return folder if (folder / "nodes.csv").is_file() else None

    # No `archive()`: the package ships no downloader. Your files folder is `root()`; the invented-data mark is there.
    def synthetic_mark(self, what: str = "data") -> str | None:
        return archive_mark(self.root(), what)

    def terms(self, what: str = "data", sources: Sequence[str] = ()) -> Sequence[str]:
        """The terms codes of the portal files `what` is read from (`read_products`), as a `spp.*` result names them
        (`files.terms_code`: one per portal page, all under SPP's one terms page). For one kind of data a result read
        (`prices`, `constraints`, ...) only the products your files folder holds are named: a product with no file there
        was not read. `data`, everything the market reads (what `markets guide` lists), names every product. None for
        the parameter tables, which cite SPP's public documents."""
        if what in TABLES:
            return ()
        products = read_products(what, sources)
        if what != "data":
            have = self.files().products()
            products = [p for p in products if p in have]
        return tuple(dict.fromkeys(c for c in map(F.terms_code, products) if c))

    def credit(self) -> str | None:
        """The citation SPP's terms ask for, carried at the top of every `markets.*` result on SPP (`files.CREDIT`)."""
        return F.CREDIT

    # -- your own files: the import hook (`spp.import`; a shared `markets import`, which does not exist yet, would call it)
    def files_dir(self) -> Path:
        """Where your SPP files live and where an import writes: `SppData(root)`, else `$CHATLMP_SPP_FILES`, else
        `<data root>/spp/files`. It need not exist yet."""
        return self.root() or F.folder()

    def import_files(self, paths, cancelled=None) -> dict:
        """Copy SPP files you downloaded (files or folders) into `files_dir()`: names the package reads only, each
        `imported`, `unchanged` or `refused`, never a silent overwrite, nothing fetched (`chatlmp_spp.importing`)."""
        from ..importing import import_paths

        out = import_paths(paths, root=self.files_dir(), cancelled=cancelled)
        self._files = None  # the next read lists the folder again
        return out

    # -- prices ----------------------------------------------------------------------------------------------------
    def _no_archive(self) -> bool:
        return self.root() is None or not self.files().any()

    def no_data_reason(self, what: str, day: dt.date | None = None, source: str | None = None) -> str | None:
        """Why `what` has nothing, in SPP's words: no folder of its files (and SPP's terms, under which you download them), a day before
        the market definition builds (the rules are dated at the documents read, never backdated), or the node registry
        not built. None keeps the shared wording, for instance for one missing day inside the files on hand."""
        if what == "nodes_dir":
            return ("the node registry is not built for SPP here yet (`python -m chatlmp_spp.nodes.run`, then its `registry/` "
                    "folder copied to `<data root>/spp/nodes`); `chatlmp spp areas` lists the balancing areas meanwhile")
        if what not in ("prices", "constraints", "aggregates", "hour_model"):
            return None
        if self._no_archive():
            return ("E2 re-clears from masked offers, clearing summaries, DC-tie flows and spp-fleet.csv in that folder. "
                    if what == "hour_model" else "") + NO_ARCHIVE_REASON
        if what == "hour_model":
            return None
        from ..market import FIRST_BUILT

        floor = (f"{FIRST_BUILT} is the first day the market definition builds (rules read in the current documents are dated "
                 "there and never backdated)")
        if day is not None and not market_builds(day):
            return f"{day} is before the floor: {floor}; `chatlmp spp areas --day {day}` still reads that day's published MECs"
        if what == "prices":
            on_file = self.files().days(_LMP.get(source or lad.DEFAULT_SOURCE, ""))
            if on_file and not any(market_builds(d) for d in on_file):
                return (f"its price files run from {on_file[0]} to {on_file[-1]}, all before the floor: {floor}. Add a price file "
                        "from that day on; `chatlmp spp areas --day <day>` still reads an earlier day's published MECs")
        return None

    def notes(self, op: str) -> Sequence[str]:
        return facts.notes_for(op)

    def next_steps(self, op: str) -> Sequence[str]:
        return facts.OP_NEXT.get(op, ())

    def price_days(self, price_source: str | None = None) -> Sequence[dt.date]:
        """Days with published prices from one source (default: `ladder.DEFAULT_SOURCE`) that the market can build. A day
        before the tables' open onsets is left out, and `no_data_reason` says why (AGENTS.md, "How the `Market` is built")."""
        return tuple(d for d in self.files().days(_LMP.get(price_source or lad.DEFAULT_SOURCE, "")) if market_builds(d))

    def _lmp(self, source: str, day: dt.date):
        p = self.files().at(_LMP[source], day)
        return None if p is None else checked(p, _LMP[source], day)

    def read(self, path: Path, product: str, day: dt.date | None):
        """One file's `Parsed` (records and issues; the `spp.*` ops), refused by name when it is not in SPP's format."""
        return checked(path, product, day)

    def prices(self, day: dt.date, source: str | None = None):
        """One source's published rows on `day`: `interval_end`, `location`, `area`, then LMP, MEC, MLC, MCC, as a `Read` with
        what the adapter noticed in the files; None when the day has no file. A location source has the day's bus rows joined,
        so an aggregate's member pnodes are priced beside it."""
        source = source or lad.DEFAULT_SOURCE
        if source not in _LMP:
            return None
        read = self._lmp(source, day)
        if read is None:
            return None
        frame, found = L.frame(read.records), read.findings()
        if source in _BUS_OF and self.files().snapshot("spp.hub-definitions", day) is None:
            found.append(HUBS_UNKNOWN)
        buses = self._lmp(_BUS_OF[source], day) if source in _BUS_OF else None
        if buses is not None:
            bus_rows = L.frame(buses.records)
            frame = pd.concat([frame, bus_rows[~bus_rows["location"].isin(set(frame["location"]))]], ignore_index=True)
            found += buses.findings()
        return Read(frame, tuple(found))

    def constraints(self, day: dt.date, price_source: str | None = None):
        """The binding constraints read with a price source (its process's file: day-ahead by default, what E1 pairs with DA
        prices), each row marked by `rules.vrl`, as a `Read` with what the adapter noticed. None when the day's file is not
        there; empty when it is and nothing bound."""
        product = _CONSTRAINT_PRODUCT[_process(price_source)]
        p = self.files().at(product, day)
        if p is None:
            return None
        r = tables.Reader(day)
        m2m, found = _m2m(self.files(), day)
        read = checked(p, product, day)
        rows = []
        for c in read.records:
            if c.shadow_price is None or c.state.upper() not in BOUND_STATES:
                continue
            on_m2m = c.nerc_id in m2m or c.name in m2m or c.type.upper() == "M2M"  # RTBM names these rows itself
            rows.append((c.interval_end, constraint_key(c), c.shadow_price,
                         c.rt_effective_limit if c.rt_effective_limit is not None else float("nan"),
                         "operating_m2m" if on_m2m else "operating", vrl.is_vrl_priced(c.shadow_price, r, m2m=on_m2m), on_m2m,
                         c.monitored, c.contingency or c.contingent, c.type,
                         (c.type or "").upper() in lad.EITHER_SIGN_TYPES))
        return Read(pd.DataFrame(rows, columns=CONSTRAINT_COLUMNS), tuple([*read.findings(), *found]))

    def hubs(self, day: dt.date) -> list:
        """The registry's hub weights (`Weight`) on the day (a snapshot: `Hub_Definitions.csv` is not dated)."""
        p = self.files().snapshot("spp.hub-definitions", day)
        return [] if p is None else list(checked(p, "spp.hub-definitions", None).records)

    def aggregates(self, day: dt.date):
        """The hubs of your own `Hub_Definitions.csv`, each with its member pnodes at the file's weights, for E0 to
        recompute (report-only: `ladder.AGGREGATES_REPORT_ONLY`). The package names no hub of its own: without the file
        there is none to recompute, and the result says nothing about hubs."""
        from chatlmp_markets.backcast import Aggregate

        members: dict[str, dict[str, float]] = {}
        for w in self.hubs(day):
            members.setdefault(w.settlement_location, {})[w.child_pnode] = w.weight
        return [Aggregate(h, m, residual=lad.HUB_RESIDUAL.get(h), reason=lad.HUB_RESIDUAL_REASON)
                for h, m in sorted(members.items())]

    def requirement(self, day: dt.date, product: str, area: str) -> dict[dt.datetime, float]:
        """{interval end: RequirementMW} of a product's posted scarcity curve (`regup`, `uncertainty`), or {}."""
        key = {"regup": "spp.curve-regup", "uncertainty": "spp.curve-uncup"}.get(product)
        p = None if key is None else self.files().at(key, day)
        if p is None:
            return {}
        return {c.end: c.requirement_mw for c in checked(p, key, day).records
                if c.area == area and c.requirement_mw is not None}

    def series(self) -> dict[str, Any]:
        """The `series:` references the data layer supplies (`references.DECLARED`, kind published)."""
        out = {}
        for prod in ("regup", "uncertainty"):
            for a in ("SWPP", "SWPW"):
                out[f"requirement.{prod}.{a.lower()}"] = (lambda day, p=prod, x=a, **_: self.requirement(day, p, x))
        return out

    def registry(self, day: dt.date):
        """The node registry on `day` (hubs and Reserve Zones), or None when its files are not on file."""
        from chatlmp_markets.nodes.registry import NodeRegistry

        sl = self.files().snapshot("spp.sl-pnode-registry", day)
        hubs = self.files().snapshot("spp.hub-definitions", day)
        if sl is None or hubs is None:
            return None
        nodes, aggs, mems = R.to_registry(parsed(sl, "spp.sl-pnode-registry", None).records,
                                          parsed(hubs, "spp.hub-definitions", None).records, as_of=day)
        return NodeRegistry("spp", nodes, aggs, mems)

    def offer_disclosure(self):
        """What `markets guide --market spp` tells an agent about offers."""
        r = tables.Reader(dt.date.today())
        return {"lag": f"{r.number('data.offer_disclosure_lag_days'):g} days after the operating day",
                "masked": r.flag("data.offer_disclosure_masked"),
                "note": "A rule, not a date. Each released offer carries only a masked code and its curve: no unit, company, "
                        "location, balancing area, limits, start-up costs or commitment."}

    # -- the back-cast ---------------------------------------------------------------------------------------------
    def hour_model(self):
        from chatlmp_markets.backcast import HourClassifier

        from .e2 import SppE2Model, SppE2Source

        if self._no_archive():  # no files: the shared refusal gives `no_data_reason`
            return None
        return SppE2Model(SppE2Source(self._root), classifier=HourClassifier.from_config(lad.classifier_config()))

    def results_root(self):
        """`<data root>/spp/backcast` (`files.results_dir`): never the shared default inside the release's asset
        folder, which a fetch replaces whole."""
        return F.results_dir()

    def scored(self, rung: str):
        """E2's metrics, under the shared names. `generation:<area>` is an identity of the plate's published demand and
        fixed interchange, so the hour model names it in `balance_metrics` and `markets.backcast` scores it as
        `balance:generation:<area>` (`facts.BALANCE_NOTE`; `run.scoreboard` labels it the same way)."""
        model = self.hour_model() if rung == "E2" else None
        if model is None:
            return None
        return {k: v for k, v in model.scored_metrics().items() if not k.endswith(":pool")}

    def vintage(self, what: str, day: dt.date | None = None, price_source: str | None = None):
        if day is None:
            return {"what": what}
        source = price_source or lad.DEFAULT_SOURCE
        at = self.files().at
        paths = {"prices": [at(_LMP.get(source, ""), day), at(_LMP[_BUS_OF[source]], day) if source in _BUS_OF else None],
                 "constraints": [at(_CONSTRAINT_PRODUCT[_process(source)], day), self.files().snapshot("spp.m2m-flowgates", day)],
                 "aggregates": [self.files().snapshot("spp.hub-definitions", day)]}.get(what, [])
        out = []
        for p in paths:
            if p is None:
                continue
            try:
                st = p.stat()
            except OSError:
                continue
            out.append({"file": p.name, "bytes": st.st_size, "mtime_ns": st.st_mtime_ns})
        return out


__all__ = ["CONSTRAINT_COLUMNS", "Files", "ROOT_ENV", "SppData", "constraint_key", "market_builds", "parsed"]
