"""Energy prices: the hourly LMP files (read out of the box) and the five-minute LMP file (read through your mapping).

**Hourly** (`YYYYMMDD_da_exante_lmp.csv`, `_da_expost_lmp.csv`, `_rt_lmp_prelim.csv`, `_rt_lmp_final.csv`). The layout
is the one the MISO Pricing Reports Readers' Guide (version 3.0 of April 2015 and 3.1 of March 2016) shows in section
4.4, "Report Layout" (Figure 1): title lines (the report name, the operating day, "All Hours-Ending are Eastern
Standard Time (EST)") above the header `Node, Type, Value, HE 1 .. HE 24`; one row per node and value, where Value is
LMP or one of its published components (the guide, sections 3 and 4.1: the energy, congestion and loss components at
pnode level and by Type; MCC and MLC are BPM-002's names for the congestion and loss components). The reader finds the
header by its column names, so the number of title lines does not matter. The file name's day is the operating day.
- Checks: the operating day in the title lines equals the name's day; HE 1..24 exactly (EST: no 23- or 25-hour day);
  every node has LMP, MCC and MLC, once each (a truncated file loses the last nodes' rows and is refused); a node
  keeps one type.
- Records: `NodePrice` per node and hour, ending at `he_end(day, he)`; `mec` = LMP - MLC - MCC. The price source
  is the product (`da_exante_lmp`, `da_expost_lmp`) or, for RT, `rt_lmp_prelim` / `rt_lmp_final` by the version
  in the name (`market.PRICE_SOURCES`).

**Five-minute** (`YYYYMMDD_5MIN_LMP.zip`, the zip holding one CSV). The Pricing Reports Readers' Guide lists the weekly
real-time five-minute LMP report (section 4.1) but shows no layout for it, so it is read only through your column
mapping (`data/mapped.py`, product `rt_5min_expost_lmp`: fields `node`, `lmp`, `mcc`, `mlc` and the interval's time).
`five_minute_frame` gives it as the frame the back-cast reads; `parse` gives `NodePrice` records.
"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import replace

from ._meta import info, match, name_day, same_day
from ._read import (Columns, FormatError, data_rows, dates_in, find_header, hour_columns, invented, num, read_csv, text,
                    too_wide)
from ._time import HOUR, he_end
from .records import NodePrice, Parsed

VALUES = ("LMP", "MCC", "MLC")
HOURLY = ("da_exante_lmp", "da_expost_lmp", "rt_lmp")


def parse_hourly(data: bytes, name: str, product: str) -> Parsed[NodePrice]:
    m = match(product, name)
    version = m.groupdict().get("version")
    source = f"rt_lmp_{version}" if product == "rt_lmp" else product
    grid = read_csv(data, name)
    h = find_header(grid, ("Node", "Type", "Value"), name)
    header = grid[h]
    cols = Columns.of(header, {"node": ["Node"], "type": ["Type"], "value": ["Value"]}, ("node", "type", "value"),
                      name)
    hours = hour_columns(header, name)
    days = [d for row in grid[:h] for c in row for d in dates_in(c)]
    if not days:
        raise FormatError(name, "no operating day in the title lines")
    day = days[0]
    same_day(name, "operating day", name_day(m), day)
    width = max(max(hours.values()), *cols.index.values()) + 1
    vals: OrderedDict[str, dict[str, list[float]]] = OrderedDict()
    types: dict[str, str] = {}
    for i, row in data_rows(grid, h):
        where = f"line {i + 1}"
        if len(row) < width:
            raise FormatError(name, f"{where}: {len(row)} cells, the header has {width} (truncated row)")
        too_wide(row, header, name, where)
        node, typ, value = text(cols.get(row, "node")), text(cols.get(row, "type")), text(cols.get(row, "value"))
        if not node:
            raise FormatError(name, f"{where}: no node name")
        if value not in VALUES:
            raise FormatError(name, f"{where}: Value {value!r} is not one of {VALUES}")
        if types.setdefault(node, typ) != typ:
            raise FormatError(name, f"{where}: node {node} is {typ!r} here and {types[node]!r} above")
        slot = vals.setdefault(node, {})
        if value in slot:
            raise FormatError(name, f"{where}: node {node} has a second {value} row (repeated)")
        slot[value] = [num(row[hours[he]], name, f"{where} HE {he}") for he in range(1, 25)]
    if not vals:
        raise FormatError(name, "no price rows")
    short = {v: [n for n, s in vals.items() if v not in s] for v in VALUES}
    short = {v: n for v, n in short.items() if n}
    if short:
        detail = "; ".join(f"{v} missing for {len(n)} node(s), e.g. {n[0]}" for v, n in short.items())
        raise FormatError(name, f"incomplete file (truncated?): {detail}")
    ends = [he_end(day, he, name) for he in range(1, 25)]
    recs = tuple(NodePrice(ends[k], HOUR, node, types[node] or None, s["LMP"][k], s["MCC"][k], s["MLC"][k], source)
                 for node, s in vals.items() for k in range(24))
    return Parsed(info(product, name, version, [day], None, source), recs)


FIVE_SOURCE = "rt_5min_expost_lmp"


def five_minute_frame(data: bytes, name: str):
    """(FileInfo, frame) of a five-minute LMP file read through your mapping (`data/mapped.py`): columns
    `interval_end` (UTC), `location` and the source's own LMP, MCC and MLC (`market.PRICE_SOURCES`), plus the derived
    MEC (`derive_columns`). A file with no mapping is refused with the reason (`mapped.missing`)."""
    import pandas as pd

    from . import read

    parsed = read(data, name)
    if parsed.info.product != FIVE_SOURCE or parsed.info.price_source != FIVE_SOURCE:
        raise FormatError(name, f"not a {FIVE_SOURCE} file")
    fi = replace(parsed.info, invented=invented(data, name))
    if not parsed.records:
        raise FormatError(name, "no price rows")
    from ..market import PRICE_SOURCES

    price, _energy, loss, congestion = PRICE_SOURCES[FIVE_SOURCE]
    out = pd.DataFrame({"interval_end": pd.to_datetime([r.interval_end for r in parsed.records], utc=True),
                        "location": [r.node for r in parsed.records],
                        price: [r.lmp for r in parsed.records], congestion: [r.mcc for r in parsed.records],
                        loss: [r.mlc for r in parsed.records]})
    from chatlmp_markets import derive_columns

    from ..market import MARKET

    out = derive_columns(MARKET.components, FIVE_SOURCE, price, out)
    out.attrs["terms_code"] = fi.terms_code
    out.attrs["product"] = fi.product
    return fi, out
