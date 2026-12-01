"""MISO's data adapters: a reader for each product whose layout a MISO Readers' Guide documents, and one generic reader
for every other product, driven by a column mapping you supply. Records carry canonical UTC interval ends and
canonical signs.

**Read out of the box** (each reader reads what its guide documents and nothing else; the guide is named in the
module's docstring and in `docs/sources.md`):

| Module | Products (`files.PATTERNS` keys) | Records | Readers' Guide |
|---|---|---|---|
| `lmp` | `da_exante_lmp`, `da_expost_lmp`, `rt_lmp` (prelim, final) | `NodePrice` | MISO Pricing Reports Readers' Guide |
| `asm` | `da_exante_asm_mcp`, `da_expost_asm_mcp`, `rt_asm_mcp` | `ReservePrice` | MISO Pricing Reports Readers' Guide |
| `constraints` | `da_bc`, `rt_bc`, `rt_bc_override`; `da_bcsf`; `da_pbc`, `rt_pbc`; `rt_irsf` | `BindingConstraint`; `ConstraintInfo`; `ScheduledFlow` | the binding-constraint, supplemental, SRPB and scheduled-flow guides |
| `load` | `df_al` | `ZoneLoad` | Daily Forecast and Actual Load Report by Local Resource Zone Readers' Guide |
| `interchange` | `sr_nd_is` | `Interchange` | Next Day Net Scheduled Interchange (NSI) Report Readers' Guide |

**Read through your mapping** (`mapped`; no Readers' Guide this package names documents their layouts):
`rt_5min_expost_lmp` (`NodePrice`), `rt_5min_exante_asm_mcp`, `rt_5min_expost_asm_mcp`, `da_ex{ante,post}_str_mcp`,
`da_ex{ante,post}_ramp_mcp` (`ReservePrice`), `da_bc_hist`, `rt_bc_hist` (`BindingConstraint`), `sr_la_rg`
(`RegionForecast`), `sr_gfm` (`FuelMix`), `mom` (`OperatingMargin`), `nsi_5min`, `nai` (`Interchange`). Without a
mapping table for such a product, its file is refused with the reason (`mapped.missing`). A mapping table for a
product in the first table is refused: those are read in their guide's layout only.

`parse(path)` picks the product from the file name and returns a `Parsed` (`info`: a `FileInfo` with the terms code
for provenance; `records`; `notes`). A file that does not fit its layout raises `FormatError` naming the file and
the problem; nothing is defaulted or guessed. `inbox.validate` and `inbox.import_files` are the filing path for files
a person saved by hand (`chatlmp miso import`).

Time (`_time`): MISO's reports are EST all year (`time.base`), so every day has HE 1..24 and 288 five-minute
intervals, DST days included. Signs (`records`): price components +1 (MEC the `energy` component's derived column),
shadow prices posted as -mu.
"""
from __future__ import annotations

from collections.abc import Callable
from functools import partial
from pathlib import Path

from .. import files
from . import asm, constraints, interchange, lmp, load, mapped
from ._read import FormatError, invented, load_bytes
from .records import FileInfo, Parsed

# The readers of the products whose layouts a Readers' Guide documents.
ADAPTERS: dict[str, Callable[[bytes, str], Parsed]] = {
    "da_exante_lmp": partial(lmp.parse_hourly, product="da_exante_lmp"),
    "da_expost_lmp": partial(lmp.parse_hourly, product="da_expost_lmp"),
    "rt_lmp": partial(lmp.parse_hourly, product="rt_lmp"),
    "da_exante_asm_mcp": partial(asm.parse_hourly, product="da_exante_asm_mcp"),
    "da_expost_asm_mcp": partial(asm.parse_hourly, product="da_expost_asm_mcp"),
    "rt_asm_mcp": partial(asm.parse_hourly, product="rt_asm_mcp"),
    "da_bc": partial(constraints.parse_daily_bc, product="da_bc"),
    "rt_bc": partial(constraints.parse_daily_bc, product="rt_bc"),
    "rt_bc_override": partial(constraints.parse_daily_bc, product="rt_bc_override"),
    "da_bcsf": constraints.parse_bcsf,
    "da_pbc": partial(constraints.parse_pbc, product="da_pbc"),
    "rt_pbc": partial(constraints.parse_pbc, product="rt_pbc"),
    "rt_irsf": constraints.parse_irsf,
    "df_al": load.parse_df_al,
    "sr_nd_is": interchange.parse_next_day,
}
MAPPED = mapped.MAPPED  # the products read only through a column mapping


def product_of(name: str) -> str:
    p = files.product_of(name)
    if p is None:
        raise FormatError(name, "no MISO product's file-name pattern matches")
    return p


def read(data: bytes, name: str) -> Parsed:
    """One file's bytes, read under its MISO name: by its product's own reader (a guide-documented layout), else
    through the mapping table for its product; a mapped product without a table is refused (`mapped.missing`), and so
    is a table for a product that has its own reader."""
    product = product_of(name)
    table = mapped.table_for(product)
    if table is not None or product not in ADAPTERS:
        if table is None:
            raise FormatError(name, mapped.missing(product))
        return mapped.parse(data, name, product, table)
    return ADAPTERS[product](data, name)


def parse(source: Path | str | bytes, name: str | None = None) -> Parsed:
    """Parse one MISO file (a path, or bytes with its `name`): the product comes from the file name. A filed second
    version (`<stem>__<sha12>.<ext>`) is read under the name MISO gave it (`files.original_name`), so the newer copy of
    a one-name file (`2026_da_bc_HIST.csv`) parses. `info.invented` carries Chat LMP's invented-data mark when the file
    has it (`marked`)."""
    data, name = load_bytes(source, name)
    name = files.original_name(name)
    return marked(read(data, name), data)


def marked(parsed: Parsed, data: bytes) -> Parsed:
    """`parsed` with `info.invented` set from the file's bytes (`_read.invented`)."""
    from dataclasses import replace

    mark = invented(data, parsed.info.name)
    return replace(parsed, info=replace(parsed.info, invented=mark)) if mark else parsed


__all__ = ["ADAPTERS", "FileInfo", "FormatError", "MAPPED", "Parsed", "parse", "product_of", "read"]
