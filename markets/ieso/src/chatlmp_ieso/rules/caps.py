"""Price bounds and offer floors (features F1, F21).

Source: MR Ch.7 s.3.5 and s.1.6 (MMCP, offer floors set by the IESO Board), MM 4.3 App. C (settlement floor);
rows `caps.*`. Every value is looked up by operating day, so a Board change is a new dated row, not a code change.

The shared engine must provide: offer-curve validation against these bounds (F21, M1) and the LMP clip, which IESO
applies with its own re-split (`rules.clipping`).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class Bounds:
    floor: float  # lowest settled energy price, C$/MWh (caps.settlement_floor)
    cap: float  # MMCP, C$/MWh (caps.mmcp)
    offer_floor: float  # lowest energy offer price, C$/MWh (caps.offer_floor_energy)
    orp_floor: float  # floor on operating reserve prices, C$/MW (caps.orp_floor)
    morp: float | None  # maximum operating reserve price, C$/MW (caps.morp; unit unresolved); None if the table says unknown


def bounds(table, day: date) -> Bounds:
    morp = table.value("caps.morp", day)
    return Bounds(floor=float(table.value("caps.settlement_floor", day)), cap=float(table.value("caps.mmcp", day)),
                  offer_floor=float(table.value("caps.offer_floor_energy", day)),
                  orp_floor=float(table.value("caps.orp_floor", day)),
                  morp=None if morp == "unknown" else float(morp))


# offer-floor class -> its key (MM 4.1 s.2.1.1.1; MR Ch.7 s.3.5.5.1 for the general floor)
OFFER_FLOOR_KEYS = {"general": "caps.offer_floor_energy", "flexible_nuclear": "caps.offer_floor_flexible_nuclear",
                    "solar_wind": "caps.offer_floor_solar_wind", "wind_last10pct": "caps.offer_floor_wind_last10pct"}


def offer_floor(table, day: date, resource: str) -> float:
    """The lowest energy offer price for an offer-floor class (`OFFER_FLOOR_KEYS`): 'solar_wind' for a solar or wind
    resource, 'wind_last10pct' for the last 10% of a wind resource's available capacity, 'flexible_nuclear', and
    'general' for any other resource. Any other name is refused, never given the general floor."""
    key = OFFER_FLOOR_KEYS.get(resource)
    if key is None:
        raise ValueError(f"offer_floor: no offer-floor class {resource!r}; the classes are {', '.join(OFFER_FLOOR_KEYS)} "
                         "(a solar or wind resource is 'solar_wind', the last 10% of a wind resource's capacity "
                         "'wind_last10pct', any other resource 'general')")
    return float(table.value(key, day))
