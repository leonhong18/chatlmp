"""The generator station list from the modeling reports (product `spp.sl-station`).

**`SL_Station_BusNumber_Turbine_and_FuelType.xlsx`**: one row per generating unit behind a settlement location, with
its EMS area, EMS station, EMS voltage, unit, maximum output and fuel. It is the only public file that gives a
generator's station and voltage directly.

**The PSS/E bus number is deliberately not read.** The design forbids combining SPP's published bus numbers with any
non-public model (§5.5), and nothing here needs them: the `PSSE_NUM` column never reaches a record, so no later step can
join on it. The bus *name* stays, because it is a spelling of the station.
"""
from __future__ import annotations

import zipfile
from dataclasses import dataclass
from datetime import date
from xml.etree import ElementTree

from . import _xlsx
from ._read import FormatError, Parsed, num, text

PRODUCT = "spp.sl-station"
REQUIRED = ("SETTLEMENTLOCATION", "EMS_AREA", "EMS_STATION", "EMS_KV")


@dataclass(frozen=True, slots=True)
class SettlementStation:
    settlement_location: str
    ems_area: str
    ems_station: str
    ems_kv: float | None
    ems_unit: str
    mw_max: float | None
    psse_name: str
    turbine: str
    fuel: str
    interconnect: str


def parse(source, product: str = PRODUCT, *, day: date | None = None, name: str = "",
          version: str | None = None) -> Parsed:
    if product != PRODUCT:
        raise FormatError(f"{product!r} is not the station list")
    label = name or (str(source) if not isinstance(source, bytes) else "workbook")
    try:
        table = _xlsx.rows(source)
    except (ValueError, KeyError, OSError, IndexError, zipfile.BadZipFile, ElementTree.ParseError) as e:
        raise FormatError(f"{label}: not a readable workbook: {e}") from None
    if not table:
        raise FormatError(f"{label}: empty workbook")
    head = [h.strip().upper() for h in table[0]]
    missing = [c for c in REQUIRED if c not in head]
    if missing:
        raise FormatError(f"{label}: missing column(s) {', '.join(missing)}")
    col = {h: i for i, h in enumerate(head)}

    def cell(row: list[str], column: str) -> str:
        i = col.get(column)
        return row[i] if i is not None and i < len(row) else ""

    records = []
    for line, row in enumerate(table[1:], 2):
        if not any(c.strip() for c in row):
            continue
        sl = text(cell(row, "SETTLEMENTLOCATION"))
        if not sl:
            raise FormatError(f"{label}: line {line}: empty SETTLEMENTLOCATION")
        records.append(SettlementStation(
            sl, text(cell(row, "EMS_AREA")), text(cell(row, "EMS_STATION")),
            num(cell(row, "EMS_KV"), label, line), text(cell(row, "EMS_UNIT")), num(cell(row, "EMS_MWMAX"), label, line),
            text(cell(row, "PSSE_NAME")), text(cell(row, "TURBINETYPE")), text(cell(row, "FUELTYPE1")),
            text(cell(row, "INTERCONNECT"))))
    return Parsed(PRODUCT, tuple(records), (), label, day, version)
