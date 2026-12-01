"""SPP's Instantaneous Load Capacity (ILC): a per-BAA intra-hour ramp-coverage requirement in DA and RUC, not priced.

Sources: IMP Rev 121 §4.1.3.2 (intra-hour peak minus average load per BAA; up to 100% of it in the DA Market),
§4.3.1 (enforced in the DA SCUC and SCED), §4.3.2 (RUC).

One aggregate-injection row per area (feature F22; `InjectionRow(kind="capacity")`): Σ capacity of committed resources
≥ the ILC requirement, with no product and no price, in the DA and RUC passes only (`applies`). The requirement is not
published anywhere public that this package knows of, so the rows' `floor` is a `series:` reference nothing supplies yet
(`chatlmp_spp.references`), and no run enforces them. Implemented: where it applies, its share and the rows.
"""
from __future__ import annotations

from chatlmp_markets.model import InjectionRow

from ..tables import Reader
from . import areas as _areas


def applies(r: Reader, process: str) -> bool:
    """ILC binds in the DA Market and RUC, never in the RTBM."""
    return process == "da" and r.flag("clearing.da.ilc_in_scuc")


def da_share(r: Reader) -> float:
    """The share of the calculated requirement SPP may include in the DA Market."""
    if r.flag("reserve.ilc.priced"):
        raise ValueError(f"spp tables on {r.day}: ILC is now priced; model it as a product")
    return r.number("reserve.ilc.in_dam_share_max") / 100.0


def floor_reference(area: str) -> str:
    """The reference of an area's ILC requirement (not published: `chatlmp_spp.references`)."""
    return f"series:ilc.requirement.{area.lower()}"


def ilc_rows(r: Reader) -> tuple[InjectionRow, ...]:
    """One capacity row per area, its coefficient 1 over the area's resources (offer ids, so virtual offers do not
    count), its floor the unpublished requirement."""
    da_share(r)  # refuses a day on which ILC has become a priced product
    return tuple(InjectionRow(f"ilc.{a.lower()}", "capacity", floor=floor_reference(a), sets={a: 1.0},
                              title=f"Instantaneous Load Capacity, {a}") for a in _areas.area_ids(r))


__all__ = ["applies", "da_share", "floor_reference", "ilc_rows"]
