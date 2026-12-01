"""The four-component price identity (rung E0) and loss factors.

**Sources.** Tariff 27.1.1 and App. C A.1 to A.5 (`LMP = MEC + MCC + MCL + MGHG`, MEC per BAA, MCL = −MEC·∂L/∂P at
the distributed-load reference); OASIS Interface Specification v5.1.2 §5 (the data items of PRC_LMP, PRC_HASP_LMP,
PRC_RTPD_LMP and PRC_INTVL_LMP). Keys: `component.*`, `losses.*`.

**OASIS files are long format:** one row per node, interval and data item (`XML_DATA_ITEM`), the value in `MW`. The
data adapter pivots them to one column per data item; the Market's components then name those columns
(`component.oasis_item.*`) and `price_schema` checks the identity.

**What the shared engine must provide:** nothing more for E0 (`chatlmp_markets.schema` is frozen). The clearing core's losses mode A
uses `loss_factor`.

**Implemented here:** the price schema of a source, and the marginal loss factor of a node from its published parts.
"""
from __future__ import annotations

from chatlmp_markets import Market, PriceSchema, schema

from . import reader


def price_schema(market: Market, source: str) -> PriceSchema:
    """The E0 identity of one CAISO price source (dam_lmp, hasp_lmp, fmm_lmp, rtd_lmp), with the tolerance of
    `data.oasis.IDENTITY_TOLERANCE` (the parts are published to five decimals)."""
    from ..data.oasis import IDENTITY_TOLERANCE

    r = reader()
    return schema(market.components, source, r.text("component.oasis_item.lmp"), tolerance=IDENTITY_TOLERANCE)


def loss_factor(mcl: float, mce: float) -> float:
    """A node's marginal loss factor against the reference: MCL / MCE (MCL = −MEC·∂L/∂P, `losses.mcl.formula`)."""
    reader().key("losses.mcl.formula")
    if mce == 0:
        raise ZeroDivisionError("MCE is zero (a WEIM-only node in a DAM file, or a zero-price interval)")
    return mcl / mce
