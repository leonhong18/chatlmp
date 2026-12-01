"""Reserve prices and cleared reserves by Reserve Zone (products `spp.da-mcp`, `spp.rtbm-mcp`,
`spp.rtbm-or-cleared`).

- **DA MCP**: `Interval, GMTIntervalEnd, Reserve Zone, RegUP, RegDN, Spin, Supp, RampUP, RampDN, UncUP`. No BAA
  column: a zone row's `area` is None (which area a zone is in is your registry file's to say; the package names no
  zone), and a balancing-area row is its area.
- **RTBM MCP**: `..., Reserve Zone, RegUPService, RegDNService, RegUpMile, RegDNMile, RampUP, RampDN, Spin, Supp,
  UncUP, BAA`. The mileage prices are separate products for settlement.
- **RTBM cleared**: `..., Reserve Zone, RegUP_Clr, RegDN_Clr, RampUP_Clr, RampDN_Clr, UncUP_Clr, STSUncUP_Clr,
  Spin_Clr, Supp_Clr, BAA`.

All three files also carry a row per balancing area besides the Reserve Zones: `Reserve Zone` is `SPP` or `SWPW` (in the
DA MCP file, which has no `BAA` column, that cell is the only way to place it). Those rows are marked `rollup`: on the
MCP files they repeat the zone price, on the cleared file they sum the zones, so never add them to their zones.

Column names map onto the market's product ids (`rules.products`: regup, regdn, spin, supp, ramp_up, ramp_dn,
uncertainty), plus `regup_mileage`, `regdn_mileage` and `sts_uncertainty` (short-term uncertainty, cleared only),
which are not market products. Prices are $/MW; an empty cell is None (the product was not cleared there).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

from ._read import AREA_OF_CODE, FormatError, Issue, Parsed, area, num, read_table, series_issues, text, timed

COLUMNS = {  # published column -> id
    "RegUP": "regup", "RegDN": "regdn", "Spin": "spin", "Supp": "supp", "RampUP": "ramp_up", "RampDN": "ramp_dn",
    "UncUP": "uncertainty", "RegUPService": "regup", "RegDNService": "regdn", "RegUpMile": "regup_mileage",
    "RegDNMile": "regdn_mileage",
    "RegUP_Clr": "regup", "RegDN_Clr": "regdn", "RampUP_Clr": "ramp_up", "RampDN_Clr": "ramp_dn",
    "UncUP_Clr": "uncertainty", "STSUncUP_Clr": "sts_uncertainty", "Spin_Clr": "spin", "Supp_Clr": "supp",
}
PRODUCTS = {"spp.da-mcp": ("price", 3600), "spp.rtbm-mcp": ("price", 300), "spp.rtbm-or-cleared": ("cleared_mw", 300)}


@dataclass(frozen=True, slots=True)
class ZoneValues:
    """One Reserve Zone's values in one interval: `what` is `price` ($/MW) or `cleared_mw`; `values` maps product
    id to value (None: empty cell)."""

    interval_end: datetime
    zone: str
    area: str | None  # None: a zone row in a file with no BAA column (the zone's area is in your registry file)
    what: str
    values: tuple[tuple[str, float | None], ...]
    rollup: bool = False  # a row for the whole balancing area (`Reserve Zone` is `SPP` or `SWPW`), not a Reserve Zone

    def get(self, product: str) -> float | None:
        return dict(self.values).get(product)


def parse(source, product: str, *, day: date | None = None, name: str = "", version: str | None = None
          ) -> Parsed[ZoneValues]:
    if product not in PRODUCTS:
        raise FormatError(f"{product!r} is not a reserve product ({', '.join(PRODUCTS)})")
    what, seconds = PRODUCTS[product]
    t = read_table(source, ["GMTIntervalEnd", "Reserve Zone"], name=name)
    cols = [(t.col(c), pid) for c, pid in COLUMNS.items() if t.has(c)]
    if not cols:
        raise FormatError(f"{t.name}: no reserve product columns")
    cz = t.col("Reserve Zone")
    cb = t.col("BAA") if t.has("BAA") else None
    issues: list[Issue] = []
    recs, keyed = [], []
    for ln, end, cells in timed(t, ["GMTIntervalEnd"], ["Interval"], issues, key=lambda c: text(c[cz])):
        z = text(cells[cz])
        if not z:
            raise FormatError(f"{t.name}: line {ln}: empty Reserve Zone")
        rollup = z in AREA_OF_CODE
        # A zone's area comes from the row's BAA cell when the file has one; otherwise it is unknown here (the package
        # names no zone: your registry file's RESZONE column says which area a zone is in). A rollup row is its area.
        a = area(cells[cb], t.name, ln) if cb is not None and text(cells[cb]) else AREA_OF_CODE[z] if rollup else None
        recs.append(ZoneValues(end, z, a, what, tuple((pid, num(cells[c], t.name, ln)) for c, pid in cols), rollup))
        keyed.append((f"{a or '?'}/{z}", end, ln))
    issues.extend(series_issues(keyed, seconds, day))
    return Parsed(product, tuple(recs), tuple(issues), t.name, day, version)


def key(r: ZoneValues):
    return (r.area, r.zone, r.interval_end)
