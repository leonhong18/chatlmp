"""Settlement: the Ontario Electricity Market Price and the out-of-market Global Adjustment (feature F16).

Sources: MR Ch.9 s.3 (load pays the DA Ontario Zonal Price plus the load forecast deviation adjustment; virtuals
settle at the DA then RT virtual zonal price; DAM make-whole), IESO "Prices in Ontario's Electricity Markets"
training (OEMP), the IESO Global Adjustment page. Rows `settlement.*`.

The Global Adjustment is outside market clearing and outside every LMP (`settlement.global_adjustment`): an all-in
cost always shows it as its own, out-of-market line.

The shared engine must provide: settlement intervals and roll-ups (F16; chatlmp_markets.timeline) and, for the
LFDA, DA and RT volumes per load, which are not public.
"""
from __future__ import annotations

from datetime import date

from . import NotYet


def oemp(da_ozp: float, lfda: float) -> float:
    """OEMP = DA OZP + LFDA (`settlement.ndl_price` = da_ozp_plus_lfda), C$/MWh."""
    return da_ozp + lfda


def all_in(table, day: date, da_ozp: float, lfda: float, global_adjustment: float, other: float = 0.0) -> dict:
    """The all-in cost of non-dispatchable load, by line, with the Global Adjustment labelled out of market."""
    if table.value("settlement.ndl_price", day) != "da_ozp_plus_lfda":
        raise ValueError("settlement.ndl_price changed; update rules/settlement.py")
    e = oemp(da_ozp, lfda)
    return {"oemp": e, "global_adjustment": global_adjustment, "other": other, "total": e + global_adjustment + other,
            "out_of_market": ("global_adjustment",)}


def lfda(*_, **__) -> float:
    raise NotYet("the LFDA (settlement.lfda) needs the DAM volume factor and the RT purchase cost of load, which are "
                 "settlement data, not public; the published hourly and monthly LFDA files are the input instead")
