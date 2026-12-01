"""The typed records the adapters return, the file metadata every parse carries, and the sign adapters.

Every record's time is `interval_end`, the canonical UTC instant its interval ends (`_time`), with `seconds` its
length where a product mixes lengths. Every number is in the canonical sign:

| Quantity | As MISO posts it | Canonical | Adapter |
|---|---|---|---|
| LMP, MCC, MLC | LMP = MEC + MLC + MCC, every sign +1 (parameter `lmp.identity`) | as posted; MEC is the `energy` component's derived column (interface v2 `Component.derived`, `derive_columns` in `Parsed.frame`) | `NodePrice.mec` |
| Binding-constraint shadow price | read as negative when the constraint binds (unverified) | `mu` = -posted, >= 0 when binding (chatlmp_markets.infer.panel: c_i = -sum SF_ik mu_k) | `SHADOW_SIGN` |
| Net interchange, next-day report | imports positive (the Next Day NSI Report Readers' Guide, section 3.3) | `net_import_mw`, imports positive | `NDI_SIGN` |
| NSI / NAI series (read through your mapping) | as your mapping's `net_import_sign` says | `net_import_mw` = sign x posted | `data/mapped.py` |

The shadow-price sign is not taken from a governing document: the E1 rung re-checks `SHADOW_SIGN` on filed files (a
wrong sign fails with the hint `shadow_sign`). Each interchange record says where its sign comes from (`sign`:
`guide` or `mapping`).
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, fields
from datetime import date, datetime
from typing import Generic, Literal, TypeVar

SHADOW_SIGN = -1  # posted shadow price = SHADOW_SIGN * mu
NDI_SIGN = 1  # next-day interchange report: net import = NDI_SIGN * posted (its Readers' Guide, section 3.3)

Evidence = Literal["guide", "mapping"]


@dataclass(frozen=True)
class FileInfo:
    """What a parsed file is: its product (a `files.PATTERNS` key), the price-source key the components are named
    under (`market.PRICE_SOURCES`) where it is a price file, its version (`prelim`/`final`, or None), the operating
    days it covers, the publish day its title states, and MISO's terms code (provenance: every result built from it
    carries this). `invented` is the text of Chat LMP's invented-data mark when the file carries it (`_read.INVENTED`:
    this package's own test files), else None: such a file is never MISO's (the import and the archive reader refuse
    it outside an archive marked invented)."""

    product: str
    name: str
    version: str | None
    days: tuple[date, ...]
    published: date | None
    terms_code: str
    price_source: str | None = None
    invented: str | None = None


R = TypeVar("R")


@dataclass(frozen=True)
class Parsed(Generic[R]):
    info: FileInfo
    records: tuple[R, ...]
    notes: tuple[str, ...] = ()

    def __len__(self) -> int:
        return len(self.records)

    def rows(self) -> list[dict]:
        return [r.row() if hasattr(r, "row") else asdict(r) for r in self.records]

    def frame(self):
        """The records as a pandas DataFrame (price files: in the source's own column names, with the derived MEC
        added through `derive_columns`, ready for E0)."""
        import pandas as pd

        cols = [f.name for f in fields(self.records[0])] if self.records else []
        df = pd.DataFrame(self.rows())
        if df.empty and cols:
            df = pd.DataFrame(columns=cols)
        if self.info.price_source is not None and not df.empty:
            from chatlmp_markets import derive_columns

            from ..market import MARKET, PRICE_SOURCES

            df = derive_columns(MARKET.components, self.info.price_source, PRICE_SOURCES[self.info.price_source][0], df)
        df.attrs["terms_code"] = self.info.terms_code
        df.attrs["product"] = self.info.product
        return df


# ---- prices ------------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class NodePrice:
    """One CPNode's price in one interval: LMP and its published components MCC (congestion) and MLC (loss). `mec`
    is the energy component, derived (MISO does not publish it)."""

    interval_end: datetime
    seconds: int
    node: str
    node_type: str | None  # Gennode, Hub, Loadzone, Interface (hourly files only)
    lmp: float
    mcc: float
    mlc: float
    price_source: str

    @property
    def mec(self) -> float:
        return round(self.lmp - self.mlc - self.mcc, 6)

    def row(self) -> dict:
        """In the price source's own column names (`market.PRICE_SOURCES`): the published LMP, MCC and MLC. The
        energy column is derived in `Parsed.frame` (`derive_columns`)."""
        from ..market import PRICE_SOURCES

        price, _energy, loss, congestion = PRICE_SOURCES[self.price_source]
        return {"interval_end": self.interval_end, "location": self.node, "node_type": self.node_type,
                price: self.lmp, congestion: self.mcc, loss: self.mlc}


@dataclass(frozen=True)
class ReservePrice:
    """A market clearing price for a reserve product. `location` is MISO-wide, a reserve zone or a resource CPNode;
    `zone` is the reserve zone where the file gives one; `mcp_type` is the file's own label (`GENSPINMCP` in the
    Pricing Reports Readers' Guide's figure), and `product` (reg, spin, supp, or what your mapping gives: str, ramp_up,
    ...) and `side` (gen, dem, ser, None) are parsed from it (`asm.mcp_type`) unless your mapping gives `product`."""

    interval_end: datetime
    seconds: int
    location: str
    zone: str | None
    mcp_type: str
    product: str
    side: str | None
    price: float


# ---- constraints -------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class BindingConstraint:
    """A binding transmission, reserve-procurement or sub-regional power-balance constraint in one interval. The
    posted shadow price is kept; `mu` is the canonical dual (`SHADOW_SIGN`). `curve` is the TCDC (or SRPB) demand
    curve as (breakpoint, price) steps; `curve_type` says whether breakpoints are percent or MW."""

    interval_end: datetime
    seconds: int
    constraint_id: str | None
    name: str
    branch: str | None
    contingency: str | None
    nerc_id: str | None
    shadow_price: float
    description: str | None
    override: bool | None
    curve_type: str | None
    curve: tuple[tuple[float, float | None], ...]
    reason: str | None
    kind: Literal["transmission", "reserve", "power_balance"]

    @property
    def mu(self) -> float:
        return self.shadow_price * SHADOW_SIGN or 0.0


@dataclass(frozen=True)
class ConstraintInfo:
    """One row of the Binding Constraints Supplemental file: a constraint id's monitored device and its ends (from
    and to station and kV), the key to matching constraints onto the reconstructed network."""

    day: date
    constraint_id: str
    name: str
    contingency: str | None
    constraint_type: str | None
    flowgate: str | None
    device_type: str | None
    key1: str | None
    key2: str | None
    key3: str | None
    direction: int | None
    from_area: str | None
    to_area: str | None
    from_station: str | None
    to_station: str | None
    from_kv: float | None
    to_kv: float | None


@dataclass(frozen=True)
class ScheduledFlow:
    """The RDT's real-time intraregional scheduled flow (MW) on one of the sub-regional constraints."""

    interval_end: datetime
    seconds: int
    constraint: str
    mw: float


# ---- load, generation, margin, interchange -----------------------------------------------------------------------
@dataclass(frozen=True)
class ZoneLoad:
    """Hourly medium-term load forecast and actual load by local resource zone (or `MISO`). Actual is None for
    hours not yet past when the report was published."""

    interval_end: datetime
    zone: str
    mtlf_mw: float | None
    actual_mw: float | None


@dataclass(frozen=True)
class RegionForecast:
    """The look-ahead report: MTLF and capacity on outage (MW; your mapping's `scale` converts a column in another
    unit) by region, per hour, as published on `published` (the mapped column, else the file name's day)."""

    interval_end: datetime
    region: str
    mtlf_mw: float
    outage_mw: float | None
    published: date


@dataclass(frozen=True)
class FuelMix:
    """Hourly generation by fuel and region, real-time (state estimator) or day-ahead cleared."""

    interval_end: datetime
    market: Literal["rt", "da"]
    region: str
    fuel: str
    mw: float


@dataclass(frozen=True)
class OperatingMargin:
    """One line of the multi-day operating margin forecast for a region and an hour, as your mapping reads it."""

    published: date
    region: str
    section: str | None  # the heading the item sits under, when your file gives one
    interval_end: datetime  # the end of the hour the value is for
    item: str
    mw: float
    flag: str | None  # a marker your file gives the value, when it gives one


@dataclass(frozen=True)
class Interchange:
    """Net scheduled or actual interchange with a counterparty (or `MISO` total), canonical sign: imports
    positive. `posted` keeps the file's own value."""

    interval_end: datetime
    seconds: int
    counterparty: str
    net_import_mw: float
    posted: float
    kind: Literal["next_day_scheduled", "nsi_5min", "nai"]
    sign: Evidence


def by_type(records, t) -> list:
    return [r for r in records if isinstance(r, t)]


def as_mapping(r) -> Mapping:
    return r.row() if hasattr(r, "row") else asdict(r)
