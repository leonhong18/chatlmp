"""NYISO's `MarketData` (chatlmp-markets docs/interfaces.md "Market data and the generic ops"): what the generic
`markets.*` ops and the back-cast rungs read, from recorded files.

Prices and constraints come in NYISO's own columns with `interval_end` canonical UTC. Records are posted values, so
posted signs stay posted: the E0 `Component` signs, E1's `shadow_sign` (`rules.components`) turn them canonical. A
generator source's reference price is derived (`derive_columns`); a zonal source joins it from the generator file of
the same process (residual gap R1), so it has a day only when both files do. A call that names no source reads
`ladder.PRIMARY_SOURCE`. `constraints(day, price_source)` gives the binding constraints of that source's process; a DNI
row is `sign_bearing` false, so E1 leaves it out (its posted cost has no fixed sign: `data/constraints.py`).

`prices` and `constraints` return a `Read`: the frame with what the adapters noticed in its files (or None: no data).
What NYISO's package says about each generic op (`notes`, `next_steps`) lives in `commands/facts.py`.
"""
from __future__ import annotations

import datetime as dt
from pathlib import Path

import pandas as pd
from chatlmp_markets.data import TABLES, MarketData, Read
from chatlmp_markets.model.components import derive_columns

from .. import market as market_module
from .. import tables
from ..commands import facts
from ..data import constraints as constraint_files
from ..files import TERMS_CODE, TERMS_NOTE, data_home
from ..data import lbmp
from ..rules import components as comps
from ..rules import tsc_graduated as tsc
from . import archive as arc
from .ladder import PRIMARY_SOURCE

# price source -> (recorded product, process)
PRODUCT = {"damlbmp_gen": "dam-lbmp-gen", "damlbmp_zone": "dam-lbmp-zone", "realtime_gen": "rt-lbmp-gen",
           "realtime_zone": "rt-lbmp-zone"}
CONSTRAINTS = {"da": "dam-constraints", "rt": "rt-constraints"}
AREA = "NYCA"


def _needs(source: str) -> tuple[str, ...]:
    """The price sources whose files `source` reads: itself, and for a zonal one the generator file of its process."""
    return (source,) if source in comps.DERIVED_SOURCES else (source, source.replace("zone", "gen"))


def _findings(*read) -> tuple[str, ...]:
    """What the adapters noticed in these tables, one line each."""
    lines = (f"{t.product}: {i.kind}: {i.detail}" + (f" ({i.key})" if i.key else "") for t in read for i in t.issues)
    return tuple(dict.fromkeys(lines))


class NyisoData(MarketData):
    """(module docstring)"""

    def __init__(self, root: str | Path | None = None):
        self._root = root
        self._model = None

    @property
    def files(self) -> arc.Archive:
        return arc.Archive(self._root if self._root is not None else arc.default_root())

    # ---- what the generic ops ask ---------------------------------------------------------------------------------
    def params_dir(self) -> Path:
        return tables.params_dir()

    def archive(self) -> Path:
        return self.files.root

    def terms(self, what: str = "data", sources=()) -> tuple[str, ...]:
        """The terms code of the files you downloaded from NYISO (`files.TERMS_CODE`), for everything read from them,
        whatever the source; none for the parameter tables, which cite NYISO's public tariff and manuals."""
        return () if what in TABLES else (TERMS_CODE,)

    def credit(self) -> str:
        """The terms of the files you downloaded, in words (`files.TERMS_NOTE`): the shared layer puts it at the top of
        every `markets.*` result on NYISO, beside the code `provenance.terms` gives."""
        return TERMS_NOTE

    def price_days(self, price_source: str | None = None) -> list[dt.date]:
        source = price_source or PRIMARY_SOURCE
        if source not in PRODUCT:
            return []
        return sorted(set.intersection(*(set(self.files.days(PRODUCT[s])) for s in _needs(source))))

    def _table(self, source: str, day: dt.date):
        return self.files.table(PRODUCT[source], day)

    def prices(self, day: dt.date, source: str | None = None) -> Read | None:
        source = source or PRIMARY_SOURCE
        if source not in PRODUCT:
            return None
        t = self._table(source, day)
        if t is None or not len(t):
            return None
        if source in comps.DERIVED_SOURCES:
            f = pd.DataFrame(lbmp.e0_rows(t))
            f = derive_columns(market_module.on(day).components, source, comps.PRICE_COLUMN, f)
            read = (t,)
        else:
            gen = self._table(source.replace("zone", "gen"), day)
            if gen is None:
                return None
            f = pd.DataFrame(lbmp.e0_frame(t, gen))
            read = (t, gen)
        if not len(f):
            return None
        f["area"] = AREA
        f["interval_end"] = pd.to_datetime(f["interval_end"], utc=True)
        return Read(f, _findings(*read))

    def constraints(self, day: dt.date, price_source: str | None = None) -> Read | None:
        source = price_source or PRIMARY_SOURCE
        if source not in comps.SOURCES:
            return None
        t = self.files.table(CONSTRAINTS[comps.SOURCES[source][1]], day)
        if t is None:
            return None
        table = tables.table()
        prices = _penalty_prices(table, day)
        rows = [{"interval_end": r.interval_end, "constraint": r.key, "shadow_price": r.posted_cost,
                 "penalty_priced": round(abs(r.posted_cost), 2) in prices,
                 "penalty_class": prices.get(round(abs(r.posted_cost), 2)),
                 "sign_bearing": not r.is_dni} for r in constraint_files.latest(t.records)]
        f = pd.DataFrame(rows, columns=["interval_end", "constraint", "shadow_price", "penalty_priced", "penalty_class",
                                        "sign_bearing"])
        if len(f):
            f["interval_end"] = pd.to_datetime(f["interval_end"], utc=True)
        return Read(f, _findings(t))

    def aggregates(self, day: dt.date):
        # the zones need a frame with the zone and generator rows together: `backcast.run` does that; the op's single
        # generator source has no zone row to compare
        return []

    # ---- the back-cast -----------------------------------------------------------------------------------------------
    def hour_model(self):
        if self._model is None:
            from chatlmp_markets.backcast import HourClassifier
            from chatlmp_markets.backcast.commitment import InferenceOptions
            from chatlmp_markets.backcast.e2 import E2Options

            from .e2 import MCP_KEYS, NyisoE2Model, NyisoE2Source

            source = NyisoE2Source(self)
            clf = next(HourClassifier.from_config(r.config["classifier"]) for r in market_module.MARKET.ladder
                       if r.id == "E2")
            infer = InferenceOptions(fit_capacity=False)  # NYISO publishes no capacity available
            self._model = NyisoE2Model(source, variants={"inferred": E2Options(inference=infer),
                                                    "all_on": E2Options(commitment="all_on", inference=infer)},
                                  default_variant="inferred", classifier=clf, mcp_keys=MCP_KEYS)
        return self._model

    def results_root(self) -> Path:
        """The back-cast store, `<data>/nyiso/backcast` (`files.data_home()`, outside the release's asset folder)."""
        return data_home() / "backcast"

    def nodes_dir(self) -> Path | None:
        """The dated node registry `python -m chatlmp_nyiso.nodes --install` built from the saved lists (nothing is
        shipped: the lists are market files), at `<data>/nyiso/nodes`. None when none is installed."""
        d = data_home() / "nodes"
        return d if (d / "nodes.csv").is_file() else None

    def scored(self, rung: str):
        return self.hour_model().scored_metrics() if rung == "E2" else None

    def offer_disclosure(self) -> dict:
        """The lag and masking `markets guide --market nyiso` prints, read from the dated tables."""
        t = tables.table()
        day = tables.latest_day(t)
        months = t.value("timeline.bid_disclosure.tariff_lag_months", day)
        return {"lag": str(t.value("timeline.bid_disclosure.posting_rule", day)),
                "masked": bool(t.value("timeline.bid_disclosure.masked", day)),
                "note": f"the tariff's lag is {months} months (MST 6.3); generator, sink and bidder IDs are masked but "
                        "stable, with no PTID, zone, per-unit schedule or mitigation flag, and the bid files are in UTC"}

    def vintage(self, what: str, day: dt.date | None = None, price_source: str | None = None):
        source = price_source or PRIMARY_SOURCE
        if day is None or source not in PRODUCT:
            return None
        if what == "prices":
            return {s: self.files.stamp(PRODUCT[s], day) for s in _needs(source)}
        if what == "constraints":
            return {source: self.files.stamp(CONSTRAINTS[comps.SOURCES[source][1]], day)}
        return None

    # ---- what the generic ops say for this market ------------------------------------------------------------------
    def notes(self, op: str) -> tuple[str, ...]:
        return facts.op_notes(op)

    def next_steps(self, op: str) -> tuple[str, ...]:
        return facts.OP_NEXT.get(op, ())

    def no_data_reason(self, what: str, day: dt.date | None = None, source: str | None = None) -> str | None:
        """Why `what` has nothing: no file filed at all, a filed zone file with no generator file to join, or a day with
        no file (the markets ops add the day and the source's name around this)."""
        if what == "nodes_dir":
            return ("no node registry is installed: `python -m chatlmp_nyiso.nodes --inputs <inputs.json> --out <folder> --install` "
                    "builds it from NYISO's saved public lists (nothing is fetched and no market file is shipped)")
        source = source or PRIMARY_SOURCE
        if what == "constraints" and source in comps.SOURCES:
            products = (CONSTRAINTS[comps.SOURCES[source][1]],)
        elif what == "prices" and source in PRODUCT:
            products = tuple(PRODUCT[s] for s in _needs(source))
        else:
            return None
        recorded = {p: self.files.days(p) for p in products}
        absent = [p for p, days in recorded.items() if not days]
        if absent:
            return (f"no {', '.join(absent)} file is filed: this package fetches nothing; download NYISO's public files "
                    "yourself under its terms, then `chatlmp nyiso import --files <folder>` (CHATLMP_NYISO_ARCHIVE names "
                    "another folder of filed files)")
        missing = [p for p, days in recorded.items() if day is not None and day not in days]
        if not missing:
            return None
        joined = "" if missing[0] == products[0] else "; a zonal source takes the reference price from it"
        return (f"no {missing[0]} file is filed for {day}{joined} (NYISO's monthly zip of that month fills a missing day: "
                f"import it with `chatlmp nyiso import --files <zip>`)")


def _penalty_prices(table, day: dt.date) -> dict[float, str]:
    """Every transmission-shortage band price in force on `day`, with its class: a posted cost equal to one is
    penalty-priced. A price two classes share is named for the first."""
    out: dict[float, str] = {}
    for fn in (lambda: tsc.class_for(table, day), lambda: tsc.class_for(table, day, "identified"),
               lambda: tsc.class_for(table, day, "zero")):
        try:
            cls = fn()
        except Exception:  # a class with no row on that day: it cannot have set the price
            continue
        for _, p in cls.bands:
            out.setdefault(round(float(p), 2), cls.id)
    return out
