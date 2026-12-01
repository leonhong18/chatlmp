"""LBMP files: day-ahead (P-2A zonal, P-2B generator), real-time RTD intervals (P-24A, P-24B), time-weighted hourly
real time (P-4A, P-4B) and the day-ahead reference bus (P-28).

| Product | File (mis.nyiso.com name) | Stamp | Interval |
|---|---|---|---|
| `dam-lbmp-zone`, `dam-lbmp-gen` | `<day>damlbmp_{zone,gen}.csv` | hour beginning, no zone column | 3,600 s |
| `rt-lbmp-zone`, `rt-lbmp-gen` | `<day>realtime_{zone,gen}.csv` (gen also in `_hb00_hb07`-style blocks) | RTD interval end, 00:05 to 24:00, no zone column | 300 s nominal; RTD-CAM ends are irregular, so each interval's seconds come from the previous end |
| `rt-tw-lbmp-zone`, `rt-tw-lbmp-gen` | `<day>rtlbmp_{zone,gen}.csv` | hour beginning | 3,600 s |
| `dam-refbus` | `<day>damlbmp_gen_refbus.csv`, **no header**: time, name, PTID, LBMP, losses, congestion | hour beginning | 3,600 s |

Columns: `Time Stamp, Name, PTID, LBMP ($/MWHr), Marginal Cost Losses ($/MWHr), Marginal Cost Congestion ($/MWHr)`
(`rules.components`). The values are kept as posted: `congestion` is the posted column, the negative of the tariff
congestion component (`rules.components.POSTED_CONGESTION_SIGN`); `rules.components.tariff_congestion` converts.

**The energy component** is the reference row's LBMP at the same interval (`NYISO_LBMP_REFERENCE`,
`losses.reference_bus.posted_name`). The generator files carry that row and the market derives it (`Component.derived`,
`derive_columns`); the zonal files do not, so `e0_frame` joins it from a generator or reference-bus table of the same
process (residual gap R1).

**Advisory rows.** The current-day real-time file also holds RTC's advisory prices for intervals RTD has not run
yet; RTD rows replace them as the day goes on. Given the time a file was fetched (`as_of`), every row ending after it
is marked `advisory`. A file fetched after the day ends has none.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from ..rules.components import CONGESTION_COLUMN, ENERGY_COLUMN, LOSS_COLUMN, PRICE_COLUMN
from ._base import AdapterError, Table, integer, num, timed_rows

# NYISO's own name for the reference row (params: losses.reference_bus.posted_name), used only to read the user's files.
REFERENCE_NAME = "NYISO_LBMP_REFERENCE"


@dataclass(frozen=True, slots=True)
class PriceRecord:
    """One location-interval of a posted LBMP file, values as posted ($/MWh)."""

    interval_end: datetime  # canonical: UTC, timezone-aware
    seconds: int
    name: str
    ptid: int
    lbmp: float
    losses: float
    congestion: float  # posted sign: -γC
    process: Literal["da", "rt"]
    level: Literal["zone", "gen", "refbus"]
    advisory: bool = False


# product key -> (process, level, stamp, nominal seconds, irregular, components.SOURCES key or None)
PRODUCTS = {
    "dam-lbmp-zone": ("da", "zone", "begin", 3600, False, "damlbmp_zone"),
    "dam-lbmp-gen": ("da", "gen", "begin", 3600, False, "damlbmp_gen"),
    "rt-lbmp-zone": ("rt", "zone", "end", 300, True, "realtime_zone"),
    "rt-lbmp-gen": ("rt", "gen", "end", 300, True, "realtime_gen"),
    "rt-tw-lbmp-zone": ("rt", "zone", "begin", 3600, False, None),
    "rt-tw-lbmp-gen": ("rt", "gen", "begin", 3600, False, None),
    "dam-refbus": ("da", "refbus", "begin", 3600, False, None),
}

_WANT = {"name": "Name", "ptid": "PTID", "lbmp": PRICE_COLUMN, "losses": LOSS_COLUMN, "congestion": CONGESTION_COLUMN}
_POSITIONAL = ("time", "name", "ptid", "lbmp", "losses", "congestion")


def parse(product: str, source, *, as_of: datetime | None = None, name: str | None = None) -> Table:
    """Read an LBMP file as `product` (a key of `PRODUCTS`)."""
    try:
        process, level, stamp, seconds, irregular, _ = PRODUCTS[product]
    except KeyError:
        raise AdapterError(f"{product!r} is not an LBMP product ({', '.join(PRODUCTS)})") from None
    if as_of is not None and (as_of.tzinfo is None):
        raise AdapterError("as_of must be timezone-aware")
    rows, issues, fname = timed_rows(source, want=_WANT, stamp=stamp, seconds=seconds, key=("name",),
                                     irregular=irregular, positional=_POSITIONAL if level == "refbus" else None,
                                     name=name)
    recs = []
    for r in rows:
        f, w = r.f, r.where
        recs.append(PriceRecord(r.end, r.seconds, f["name"], integer(f["ptid"], f"{w} PTID"),
                                num(f["lbmp"], f"{w} LBMP"), num(f["losses"], f"{w} losses"),
                                num(f["congestion"], f"{w} congestion"), process, level,
                                advisory=as_of is not None and r.end > as_of))
    return Table(product, fname, tuple(recs), tuple(issues))


def reference(table: Table, ptid: int | None = None) -> dict[datetime, float]:
    """λ_R by interval end, from a generator or reference-bus table: the rows named `NYISO_LBMP_REFERENCE` (or with
    PTID `ptid`, when a caller knows the reference row's PTID from its own files)."""
    out = {}
    for r in table.records:
        if r.name == REFERENCE_NAME or (ptid is not None and r.ptid == ptid):
            out[r.interval_end] = r.lbmp
    if not out:
        raise AdapterError(f"{table.product}: no reference-bus row ({REFERENCE_NAME})")
    return out


def e0_rows(table: Table, *, include_advisory: bool = False) -> dict[str, list]:
    """A price table's rows in the source's own column names (docs/interfaces.md "E0"): `interval_end` canonical, no
    energy column. A generator source's `Component.derived` adds it (`derive_columns`); advisory rows are left out
    unless asked for."""
    cols: dict[str, list] = {"interval_end": [], "location": [], "seconds": [], PRICE_COLUMN: [], LOSS_COLUMN: [],
                             CONGESTION_COLUMN: []}
    for r in table.records:
        if r.advisory and not include_advisory:
            continue
        cols["interval_end"].append(r.interval_end)
        cols["location"].append(r.name)
        cols["seconds"].append(r.seconds)
        cols[PRICE_COLUMN].append(r.lbmp)
        cols[LOSS_COLUMN].append(r.losses)
        cols[CONGESTION_COLUMN].append(r.congestion)
    return cols


def e0_frame(table: Table, ref: Table | dict, *, ptid: int | None = None,
             include_advisory: bool = False) -> dict[str, list]:
    """`e0_rows` with `ENERGY_COLUMN` (λ_R) joined from `ref`, a generator or reference-bus table or a {interval_end:
    λ_R} map: the zonal sources, whose file has no reference row (residual gap R1). Rows whose interval has no
    reference price are left out."""
    lam = ref if isinstance(ref, dict) else reference(ref, ptid)
    rows = e0_rows(table, include_advisory=include_advisory)
    keep = [i for i, t in enumerate(rows["interval_end"]) if t in lam]
    cols = {k: [v[i] for i in keep] for k, v in rows.items()}
    cols[ENERGY_COLUMN] = [lam[t] for t in cols["interval_end"]]
    return cols


def source_key(product: str) -> str | None:
    """The `rules.components` price source of a product (None where the signs are not verified)."""
    return PRODUCTS[product][5]
