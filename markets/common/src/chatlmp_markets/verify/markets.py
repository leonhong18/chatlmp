"""The public identifiers `verify` needs: for each market, the area label its network gives the market's buses and its
balancing-authority code in EIA-860, EIA-861 and EIA-930; and for every other area of a network, the EIA codes it
stands for, so the generation and load layers can be applied to the whole interconnection.

These are public EIA codes and the network's own labels, never anything from an ISO's files. A market the EIA forms do
not cover (Ontario's IESO) has no code: its generator and load checks are "not measured", with the reason.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class MarketSpec:
    id: str
    name: str  # the operator, as the disclaimer names it
    area: str  # the network's area label for the market's own buses (`case.area_names`)
    ba: str | None  # the EIA balancing-authority code; None when EIA does not cover the market
    no_eia: str = ""  # why there is no code, for the "not measured" reasons
    no_prices: str = ""  # why P1 is never offered for this market (its terms), when it is not
    iso: str = ""  # the operator's short name, for "match <iso>'s" in the label's meaning
    network: str = "east-osm"  # the release case of the whole interconnection verify measures it on
    covers: str = ""  # what part of the operator's footprint the area is, where it is not all of it


SPECS: dict[str, MarketSpec] = {s.id: s for s in (
    MarketSpec("pjm", "PJM Interconnection", "PJM", "PJM", iso="PJM"),
    MarketSpec("miso", "Midcontinent ISO", "MISO", "MISO", iso="MISO",
               no_prices="MISO's terms forbid derivative works of its content, so no comparison with MISO's published "
                         "prices is offered"),
    MarketSpec("spp", "Southwest Power Pool", "SPP", "SWPP", iso="SPP",
               covers="SPP's Eastern Interconnection footprint only (EIA-930's SWPP): no check is judged on its "
                      "western footprint, which the solve, G1, L1 and L2 do not cover"),
    MarketSpec("nyiso", "New York ISO", "NYISO", "NYIS", iso="NYISO"),
    MarketSpec("caiso", "California ISO", "CISO", "CISO", iso="CAISO", network="west-osm",
               covers="CAISO's own balancing authority only (EIA-930's CISO), not the WEIM or EDAM participants"),
    MarketSpec("ieso", "Ontario's Independent Electricity System Operator", "IESO", None, iso="IESO",
               no_eia="EIA-860, EIA-861 and EIA-930 do not cover Ontario: the check needs IESO's own public generator "
                      "and demand reports, which are not an input yet"),
    MarketSpec("ercot", "Electric Reliability Council of Texas", "ERCOT", "ERCO", iso="ERCOT", network="ercot-osm"),
)}

# Area labels that are not themselves an EIA balancing-authority code, and the codes they stand for. Any other label
# that EIA-930 reports as a balancing authority maps to itself; a label EIA does not report (Canadian and Mexican
# areas, an unassigned remainder) maps to nothing, and its area keeps the network's own injections.
AREA_ALIASES: dict[str, tuple[str, ...]] = {
    "NYISO": ("NYIS",),
    "SPP": ("SWPP",),
    "ISONE": ("ISNE",),
    "ERCOT": ("ERCO",),
    # Florida's balancing authorities, where a network labels the region as one area
    "FRCC": ("FPL", "FPC", "TEC", "JEA", "FMPP", "TAL", "SEC", "GVL", "HST", "NSB"),
}


def spec(market: str) -> MarketSpec:
    """The market's identifiers, or a ValueError naming the markets `verify` knows."""
    s = SPECS.get(str(market).strip().lower())
    if s is None:
        raise ValueError(f"unknown market {market!r}: verify knows {', '.join(SPECS)}")
    return s


def area_codes(label: str, reported: set[str]) -> tuple[str, ...]:
    """The EIA codes an area label stands for: its alias, else the label itself when EIA-930 reports it (`reported`:
    the balancing authorities in the files), else none. Only codes EIA-930 reports are returned."""
    label = str(label).strip()
    codes = AREA_ALIASES.get(label.upper(), (label,))
    return tuple(c for c in codes if c in reported)


__all__ = ["MarketSpec", "SPECS", "AREA_ALIASES", "spec", "area_codes"]
