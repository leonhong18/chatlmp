"""Load and wind/solar forecasts, and actual hourly load (products `spp.mtlf`, `spp.stlf`, `spp.mtrf`, `spp.strf`,
`spp.rf-reserve-zone`, `spp.hourly-load`).

- **MTLF**: `Interval, GMTIntervalEnd, MTLF, Averaged Actual, BAA`; one file per issue hour, a week ahead.
- **STLF**: `Interval, GMTInterval, STLF, Actual, BAA`; one file per 5-minute issue. `GMTInterval` is read as the
  interval end, as SPP's other 5-minute stamps are.
- **MTRF**: `Interval, GMTIntervalEnd, Wind Forecast MW, Solar Forecast MW, BAA`.
- **STRF**: `Interval, GMTInterval, Wind Forecast MW, Actual Wind MW, Solar Forecast MW, Actual Solar MW, BAA`.
- **By Reserve Zone**: `IntervalEnd, GMTIntervalEnd, BAA, ReserveZone, WindForecastMW, WindActualMW, SolarForecastMW,
  SolarActualMW`.
- **Hourly load**: `Market Hour, Balancing Area Name, Control Zone Name, Forecast Area Type, Load MW`. `Market Hour`
  is read as the GMT hour end (inferred: a month file starts at 06:00 on the 1st in daylight time, 05:00 UTC being
  the local midnight). Unverified: `files.UNVERIFIED`.

Forecast files carry placeholder rows for hours not yet forecast (every value empty, sometimes the BAA too); they are
skipped. The issue time of a forecast file is in its name (`issued`, CPT wall time as written).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime

from ._read import FormatError, Issue, Parsed, area, num, read_table, series_issues, text, timed

PRODUCTS = {
    "spp.mtlf": ("load", 3600, ["GMTIntervalEnd"], ["Interval"], {"forecast": "MTLF", "actual": "Averaged Actual"}),
    "spp.stlf": ("load", 300, ["GMTInterval"], ["Interval"], {"forecast": "STLF", "actual": "Actual"}),
    "spp.mtrf": ("resource", 3600, ["GMTIntervalEnd"], ["Interval"],
                 {"wind_forecast": "Wind Forecast MW", "solar_forecast": "Solar Forecast MW"}),
    "spp.strf": ("resource", 300, ["GMTInterval"], ["Interval"],
                 {"wind_forecast": "Wind Forecast MW", "wind_actual": "Actual Wind MW",
                  "solar_forecast": "Solar Forecast MW", "solar_actual": "Actual Solar MW"}),
    "spp.rf-reserve-zone": ("resource", 3600, ["GMTIntervalEnd"], ["IntervalEnd"],
                            {"wind_forecast": "WindForecastMW", "wind_actual": "WindActualMW",
                             "solar_forecast": "SolarForecastMW", "solar_actual": "SolarActualMW"}),
}
_ISSUED = re.compile(r"-(\d{12})\.csv$")


@dataclass(frozen=True, slots=True)
class ForecastRecord:
    interval_end: datetime
    kind: str  # load | resource
    area: str
    values: tuple[tuple[str, float | None], ...]
    zone: str | None = None
    issued: datetime | None = None

    def get(self, k: str) -> float | None:
        return dict(self.values).get(k)


@dataclass(frozen=True, slots=True)
class LoadActual:
    interval_end: datetime
    area: str
    zone: str
    area_type: str
    mw: float | None


def parse(source, product: str, *, day: date | None = None, name: str = "", version: str | None = None) -> Parsed:
    if product == "spp.hourly-load":
        return _hourly_load(source, product, day, name, version)
    if product not in PRODUCTS:
        raise FormatError(f"{product!r} is not a forecast product ({', '.join(PRODUCTS)}, spp.hourly-load)")
    kind, seconds, g, loc, cols = PRODUCTS[product]
    t = read_table(source, [g[0], *cols.values()], name=name)
    cv = [(k, t.col(c)) for k, c in cols.items()]
    cb = t.col("BAA") if t.has("BAA") else None
    cz = t.col("ReserveZone") if t.has("ReserveZone") else None
    m = _ISSUED.search(t.name or name or "")
    issued = datetime.strptime(m.group(1), "%Y%m%d%H%M") if m else None
    issues: list[Issue] = []
    recs, keyed = [], []
    for ln, end, cells in timed(t, g, loc, issues):
        vals = tuple((k, num(cells[c], t.name, ln)) for k, c in cv)
        baa = text(cells[cb]) if cb is not None else ""
        if all(v is None for _, v in vals) and not baa:
            continue  # a placeholder for an hour not yet forecast
        a = area(baa if cb is not None else None, t.name, ln) if baa or cb is None else None
        if a is None:
            if cz is not None:  # zone rows with values but no BAA: the zone says the area
                a = "SWPW" if text(cells[cz]) == "21" else "SWPP"
            else:
                raise FormatError(f"{t.name}: line {ln}: values without a BAA")
        z = text(cells[cz]) if cz is not None else None
        recs.append(ForecastRecord(end, kind, a, vals, z, issued))
        keyed.append((f"{a}/{z}", end, ln))
    issues.extend(series_issues(keyed, seconds))
    return Parsed(product, tuple(recs), tuple(issues), t.name, day, version)


def _hourly_load(source, product, day, name, version) -> Parsed[LoadActual]:
    t = read_table(source, ["Market Hour", "Balancing Area Name", "Control Zone Name", "Load MW"], name=name)
    cb, cz, ct, cm = (t.col(c) for c in ("Balancing Area Name", "Control Zone Name", "Forecast Area Type", "Load MW"))
    issues: list[Issue] = []
    recs, keyed = [], []
    for ln, end, cells in timed(t, ["Market Hour"]):
        a = area(cells[cb], t.name, ln)
        z = text(cells[cz])
        kind = text(cells[ct])
        recs.append(LoadActual(end, a, z, kind, num(cells[cm], t.name, ln)))
        keyed.append((f"{a}/{z}/{kind}", end, ln))  # a control zone can have a row per area type (CF, NC)
    issues.extend(series_issues(keyed, 3600, day))
    return Parsed(product, tuple(recs), tuple(issues), t.name, day, version)
