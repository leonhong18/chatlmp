"""The Western Interconnection region: the seed outline, the voltage classes and the converter stations the build keeps.

`west_config()` is the `RegionConfig` for `chatlmp.osm_region`. Everything here is geography and public fact; the
network comes from OpenStreetMap at build time. The one exception is the DC-link end positions, which are converter
stations' positions in OpenStreetMap (`DcLink`; docs/osm-region.md names this use).

**The outline is a seed, not a boundary.** It says which ways to read: the Western Interconnection's
states and provinces, and it is drawn so that its eastern edge passes just east of each East-West DC tie, so the AC
lines on the far side of a tie fall outside it. The boundary between areas comes from the assignment (`assign.py`).
No published WECC polygon was used; the vertices are a hand-drawn generous outline.

**Voltage classes.** The public typical table has no 60, 100 or 287 kV row, and those are real Western classes: PG&E's
60 kV, and 287 kV out of Hoover and Boulder. `WestParameters` adds them, each borrowing the nearest table row's
conductor, with the rating rescaled to the class's voltage, and says so in its labels.

**Converters.** The builder refuses to snap to a station near a converter, so a trace cannot cross a DC tie. That is the
right rule for the East-West ties and the wrong one for the DC links inside the West, whose AC ends are major stations
(Celilo, Sylmar, Adelanto, Intermountain). `prepare_extract` marks every converter yard to be kept, and each DC link
is then listed once, in `DC_LINKS`.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import re

import pandas as pd
from shapely.geometry import Polygon

from chatlmp.osm_region.params import LineType, TypicalParameters
from chatlmp.osm_region.region import Extract, RegionConfig

# lon, lat; counter-clockwise from the northwest corner; closes on itself
OUTLINE: tuple[tuple[float, float], ...] = (
    (-139.5, 60.0), (-109.99, 60.0), (-109.99, 49.0), (-106.0, 49.0), (-106.0, 47.0),
    (-105.65, 46.45),  # just east of the Miles City tie
    (-104.05, 45.2), (-103.05, 44.6), (-103.05, 43.5),  # just east of the Rapid City tie
    (-104.05, 42.6), (-103.85, 42.0), (-103.85, 41.5),  # just east of Stegall
    (-102.9, 41.35), (-102.9, 40.9),  # just east of Sidney
    (-102.05, 40.0), (-102.05, 38.7), (-102.4, 38.0), (-102.4, 37.0),  # just east of Lamar
    (-103.0, 36.5), (-103.08, 35.0), (-103.08, 33.8),  # just east of Blackwater
    (-104.15, 33.2), (-104.15, 32.4),  # just east of Eddy County
    (-104.0, 32.0), (-104.5, 30.4), (-104.9, 30.6), (-106.4, 31.7), (-106.55, 31.8), (-108.2, 31.8), (-108.2, 31.33),
    (-111.07, 31.33), (-114.75, 32.49), (-114.75, 30.0), (-118.5, 30.0), (-124.5, 32.0), (-126.5, 40.0), (-130.5, 48.0), (-139.5, 60.0),
)

MIN_KV = 60.0
# the classes the West carries, highest first; a class the public table lacks borrows a row (see `WestParameters`)
KV_CLASSES = (500.0, 345.0, 287.0, 230.0, 161.0, 138.0, 115.0, 100.0, 69.0, 60.0)
BORROWED_ROW = {60.0: 69.0, 100.0: 115.0, 287.0: 345.0}

# Converter yards. The core's rule drops a yard tagged with a non-60 Hz frequency or an HVDC name before it looks at the
# keep list, so `prepare_extract` first makes every converter yard an ordinary AC yard: the West's internal HVDC ends are
# real 500 kV stations, and the outline, not an exclusion zone, is what keeps the East out.
CONVERTER_TAG = "converter"
CONVERTER_RX = re.compile(r"dc tie|converter|hvdc|back.to.back|static inverter", re.I)


@dataclass(frozen=True)
class DcEnd:
    label: str
    lon: float
    lat: float
    area: str | None = None  # the Western side's BA where a station here cannot say (an East-West tie's yard is shared)


@dataclass(frozen=True)
class DcLink:
    """A controllable DC link. `kind`: `east_west_tie` (one Western end; the far end is the Eastern
    Interconnection) or `internal` (both ends in the West). The rating is nominal, not a current limit or status, and
    `LINK_RATING_SOURCE` says where it is stated: `wapa-faq` (the Western Area Power Administration's transmission FAQ,
    a U.S. Government page, as archived at
    https://webarchive.library.unt.edu/eot2008/20090114200239/http://www.wapa.gov/about/faqtrans.htm); a link it does
    not name is `unverified` (a commonly published figure this
    project has not checked against a document). No operator's operations page or data file is read: outages and
    derates are left out.

    Each end's position is the position, rounded to 0.001°, of the converter station OpenStreetMap maps there (a point
    inside its outline), used only to find the nearest station bus (docs/osm-region.md names this use of OpenStreetMap)."""

    name: str
    kind: str
    rating_mw: float
    ends: tuple[DcEnd, ...]
    east: str | None = None  # the Eastern BA an East-West tie reaches
    note: str = ""


DC_LINKS: tuple[DcLink, ...] = (
    DcLink("Miles City", "east_west_tie", 200.0, (DcEnd("Miles City", -105.794, 46.409, "WAUW"),), "SWPP", "WAPA; WAUW to the East"),
    DcLink("Rapid City", "east_west_tie", 200.0, (DcEnd("Rapid City", -103.165, 44.011, "BHBA"),), "SWPP", "Basin / Black Hills"),
    DcLink("Stegall", "east_west_tie", 110.0, (DcEnd("David A. Hamil", -103.942, 41.821, "WACM"),), "SWPP", "Tri-State"),
    DcLink("Sidney", "east_west_tie", 200.0, (DcEnd("Virginia Smith", -102.988, 41.164, "WACM"),), "SWPP", "WAPA"),
    DcLink("Lamar", "east_west_tie", 210.0, (DcEnd("Lamar", -102.529, 38.207, "PSCO"),), "SWPP", "SPP-adjacent interface"),
    DcLink("Blackwater", "east_west_tie", 200.0, (DcEnd("Blackwater", -103.175, 34.301, "PNM"),), "SWPP", "SPP-adjacent interface"),
    DcLink("Eddy County", "east_west_tie", 200.0, (DcEnd("Eddy", -104.240, 32.814, "PNM"),), "SWPP", "SPP-adjacent interface"),
    DcLink("McNeill", "east_west_tie", 150.0, (DcEnd("McNeill", -110.024, 50.599, "AESO"),), "SPC", "Alberta to Saskatchewan"),
    DcLink("Pacific DC Intertie", "internal", 3220.0, (DcEnd("Celilo", -121.114, 45.596), DcEnd("Sylmar", -118.481, 34.312))),
    DcLink("Intermountain", "internal", 2400.0, (DcEnd("Intermountain", -112.581, 39.499), DcEnd("Adelanto", -117.436, 34.551))),
    DcLink("Trans Bay Cable", "internal", 400.0, (DcEnd("Pittsburg", -121.897, 38.030), DcEnd("Potrero", -122.386, 37.755))),
    DcLink("SunZia", "internal", 3000.0, (DcEnd("Corona", -105.592, 34.350), DcEnd("Pinal", -111.544, 32.867))),
    DcLink("Alberta West", "internal", 1000.0, (DcEnd("Sunnybrook", -114.311, 53.353), DcEnd("Langdon", -113.720, 50.960))),
    DcLink("Alberta East", "internal", 1000.0, (DcEnd("Heathfield", -113.207, 53.851), DcEnd("Newell", -112.015, 50.507))),
)
LINK_RATING_SOURCE: dict[str, str] = {"Miles City": "wapa-faq", "Rapid City": "wapa-faq", "Stegall": "wapa-faq",
                                      "Sidney": "wapa-faq"}

# balancing areas, grouped by the market that detail-models them (EDAM's members and the 24 WEIM BAAs)
EDAM = frozenset({"CISO", "PACE", "PACW", "PGE"})
WEIM = frozenset({"AVA", "AZPS", "BANC", "BCHA", "BHBA", "BPAT", "EPE", "IPCO", "LDWP", "NEVP", "NWMT", "PNM", "PSEI", "SCL",
                  "SRP", "TEPC", "TIDC", "TPWR", "WALC"})
MARKET_AREA = EDAM | WEIM
SPP_WEST = frozenset({"WACM", "WAUW"})


class WestParameters(TypicalParameters):
    """The public typical table plus the Western classes it lacks. A borrowed class takes the row named in
    `BORROWED_ROW`, with its rating rescaled by voltage (same current) and its label saying which row it borrowed."""

    def __init__(self, classes: tuple[float, ...] = KV_CLASSES, tolerance: float = 0.12):
        table_classes = tuple(c for c in classes if c not in BORROWED_ROW)
        super().__init__(table_classes, tolerance)
        self.classes = tuple(classes)
        for kv, row in BORROWED_ROW.items():
            if kv in self.classes:
                self.lines[kv] = _rescaled(self.lines[row], kv, row)
                self.cables[kv] = _rescaled(self.cables[row], kv, row)


def _rescaled(t: LineType, kv: float, row: float) -> LineType:
    return replace(t, mva=round(t.mva * kv / row, 1), label=f"{t.label} ({row:g} kV row at {kv:g} kV)")


def west_polygon() -> Polygon:
    return Polygon(OUTLINE)


def prepare_extract(ext: Extract) -> tuple[Extract, frozenset[int]]:
    """Every converter yard as an ordinary AC yard, and their OSM ids (for `converter_keep_osm_ids`). See `CONVERTER_RX`."""
    S = ext.substations.copy()
    is_conv = S["substation"].fillna("").str.contains(CONVERTER_TAG) | S["name"].fillna("").str.contains(CONVERTER_RX)
    S.loc[is_conv, "frequency"] = None
    S.loc[is_conv, "name"] = S.loc[is_conv, "name"].str.replace(r"(?i)\bhvdc\b", "DC", regex=True)
    return replace(ext, substations=S), frozenset(int(i) for i in S.loc[is_conv, "osm_id"])


def west_config(keep_osm_ids: frozenset[int] = frozenset(), **overrides) -> RegionConfig:
    """The region's build config. `keep_osm_ids`: the converters to snap to (`prepare_extract`)."""
    settings = {"name": "western-interconnection", "polygon": west_polygon(), "min_kv": MIN_KV, "params": WestParameters(),
                "converter_keep_osm_ids": keep_osm_ids, **overrides}
    return RegionConfig(**settings)


__all__ = ["OUTLINE", "MIN_KV", "KV_CLASSES", "BORROWED_ROW", "WestParameters", "west_polygon",
           "prepare_extract", "west_config", "DC_LINKS", "DcLink", "DcEnd", "EDAM", "WEIM", "MARKET_AREA", "SPP_WEST"]
