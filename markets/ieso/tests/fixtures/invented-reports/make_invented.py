"""Write the invented IESO-format reports of this folder: `python tests/fixtures/invented-reports/make_invented.py`.

Every station name and number here is invented (no IESO file was copied); the files follow the published formats of
`PUB_GenOutputCapability_<yyyymmdd>.xml`, `PUB_Demand[_<yyyy>].csv` and `PUB_DemandZonal.csv` so the readers of
`chatlmp_ieso.fleet` and `chatlmp_ieso.load` meet them as they would a user's download. The days straddle both 2026
daylight-saving changes (2026-03-08, 2026-11-01), which IESO's EST hours ignore. `tests/test_fleet_load.py` holds
the files equal to what this script writes.
"""
from __future__ import annotations

import sys
from datetime import date, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
MARK = ("Invented files: every name and number in this folder is made up for tests (make_invented.py writes them).\n"
        "They are in IESO's published report formats but are not IESO data.\n")
GEN_DAY = date(2026, 3, 8)
# (name, fuel, available MW (nameplate proxy), capability is forecast for wind/solar, outage, a missing output hour)
UNITS = [
    ("ALDERBROOKA-G1", "NUCLEAR", 850, False, False, None),
    ("ALDERBROOKA-G2", "NUCLEAR", 850, False, True, None),  # out all day: proxy 0 MW
    ("QUILLMERE-G1", "GAS", 300, False, False, None),
    ("QUILLMERE-G2", "GAS", 310, False, False, None),
    ("ORLEN VASTMOOR-G11", "GAS", 400, False, False, None),
    ("COBBLEFORD", "GAS", 75, False, False, None),
    ("FERNHOLLOW", "HYDRO", 120, False, False, 7),  # hour 7 has no EnergyMW in Outputs
    ("STRATHVLE", "HYDRO", 60, False, False, None),
    ("TALLPINEWF", "WIND", 99, True, False, None),
    ("NORTH LAKE", "WIND", 40, True, False, None),
    ("MARSHGATE SF", "SOLAR", 50, True, False, None),
    ("BIRCHWICK", "BIOFUEL", 20, False, False, None),
    ("WRENFIELD BESS", "OTHER", 50, False, False, None),
]
DEMAND_DAYS = [date(2026, 3, 7) + timedelta(days=i) for i in range(3)] + \
              [date(2026, 10, 31) + timedelta(days=i) for i in range(3)]
YEAR_FILE_DAYS = [date(2025, 12, 31)]
ZONES = ("Northwest", "Northeast", "Ottawa", "East", "Toronto", "Essa", "Bruce", "Southwest", "Niagara", "West")
ZONE_WEIGHTS = (4, 9, 7, 6, 33, 7, 1, 18, 3, 12)  # invented shares, percent


def _series(name: str, fuel: str, avail: int, forecast: bool, outage: bool, hour: int) -> tuple[int, int, int]:
    """(output, capability, available capacity) of an invented unit in hour `hour`."""
    if outage:
        return 0, 0, 0
    if forecast:  # wind and solar: capability is a forecast below the available capacity
        shape = (hour * 7 + len(name)) % 10 if fuel == "WIND" else max(0, 6 - abs(hour - 13))
        cap = round(avail * shape / 12)
        return max(cap - 1, 0), cap, avail
    out = round(avail * (0.55 + 0.03 * ((hour + len(name)) % 10)))
    return min(out, avail), avail, avail


def gen_xml(day: date = GEN_DAY, hours=range(1, 25)) -> str:
    lines = ['<?xml version="1.0" encoding="UTF-8"?>',
             '<IMODocument docID="GenOutputCapability" xmlns="http://www.theIMO.com/schema">',
             "<IMODocHeader>", "<DocTitle>Generators Output and Capability Report</DocTitle>",
             "<DocRevision>4</DocRevision>", "<DocConfidentiality>", "<DocConfClass>PUB</DocConfClass>",
             "</DocConfidentiality>", "<CreatedAt>2000-01-01T00:00:00</CreatedAt>", "</IMODocHeader>",
             "<IMODocBody>", f"<Date>{day.isoformat()}</Date>", "<Generators>"]
    for name, fuel, avail, forecast, outage, gap in UNITS:
        vals = {h: _series(name, fuel, avail, forecast, outage, h) for h in hours}
        lines += ["<Generator>", f"<GeneratorName>{name}</GeneratorName>", f"<FuelType>{fuel}</FuelType>"]
        for i, (outer, inner) in enumerate((("Outputs", "Output"), ("Capabilities", "Capability"),
                                            ("Capacities", "AvailCapacity"))):
            lines.append(f"<{outer}>")
            for h in hours:
                lines += [f"<{inner}>", f"<Hour>{h}</Hour>"]
                if not (i == 0 and gap == h):
                    lines.append(f"<EnergyMW>{vals[h][i]}</EnergyMW>")
                lines.append(f"</{inner}>")
            lines.append(f"</{outer}>")
        lines.append("</Generator>")
    lines += ["</Generators>", "</IMODocBody>", "</IMODocument>"]
    return "\n".join(lines) + "\n"


def ontario(day: date, hour: int) -> int:
    return 13000 + 150 * hour + 37 * (day.toordinal() % 11)


def demand_csv(days, year: int) -> str:
    lines = ["\\\\Hourly Demand Report,,,", "\\\\Created at 2000-01-01 00:00:00,,,", f"\\\\For {year},,,",
             "Date,Hour,Market Demand,Ontario Demand"]
    for d in days:
        for h in range(1, 25):
            o = ontario(d, h)
            lines.append(f"{d.isoformat()},{h},{o + 1800 + 10 * h},{o}")
    return "\n".join(lines) + "\n"


def zonal_csv(days, year: int) -> str:
    pad = "," * 14
    lines = [f"\\\\Hourly Zonal Demand Report{pad}", f"\\\\Created at 2000-01-01 00:00:00{pad}",
             f"\\\\For {year}{pad}", "Date,Hour,Ontario Demand," + ",".join(ZONES) + ",Zone Total,Diff"]
    for d in days:
        for h in range(1, 25):
            o = ontario(d, h)
            zones = [o * w // 100 + (h % 3) * 5 for w in ZONE_WEIGHTS]
            total = sum(zones)
            lines.append(f"{d.isoformat()},{h},{o}," + ",".join(map(str, zones)) + f",{total},{total - o}")
    return "\n".join(lines) + "\n"


def files() -> dict[str, str]:
    return {
        "SYNTHETIC": MARK,
        f"PUB_GenOutputCapability_{GEN_DAY:%Y%m%d}.xml": gen_xml(),
        "PUB_Demand.csv": demand_csv(DEMAND_DAYS, 2026),
        "PUB_Demand_2025.csv": demand_csv(YEAR_FILE_DAYS, 2025),
        "PUB_DemandZonal.csv": zonal_csv(DEMAND_DAYS, 2026),
    }


def write(folder: Path = HERE) -> None:
    for name, text in files().items():
        (folder / name).write_text(text, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    write(Path(sys.argv[1]) if len(sys.argv) > 1 else HERE)
