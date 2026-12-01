"""The first sheet of an `.xlsx` workbook as rows of text, with the standard library only.

SPP publishes one modeling report as a workbook (`SL_Station_BusNumber_Turbine_and_FuelType.xlsx`). One small reader
keeps a spreadsheet library out of the package's dependencies. It reads what that file holds: shared strings, inline
strings and numbers. It evaluates nothing, and a cell it does not know comes back as text.
"""
from __future__ import annotations

import io
import re
import zipfile
from pathlib import Path
from xml.etree import ElementTree

from ._read import zip_member

_MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_COLUMN = re.compile(r"[A-Z]+")
# Rows are dense lists up to their rightmost cell, so a cell reference far to the right would grow every row it sits in
# (300 rows with one cell at ZZZ would become 5.5 million cells). The station list the package reads has twelve columns.
MAX_COLUMNS = 256


def _index(reference: str) -> int:
    """The zero-based column of a cell reference: `A7` is 0, `AB7` is 27. Past `MAX_COLUMNS` it raises `ValueError`."""
    n = 0
    for ch in _COLUMN.match(reference).group(0):
        n = n * 26 + ord(ch) - 64
    if n > MAX_COLUMNS:
        raise ValueError(f"cell {reference} is past column {MAX_COLUMNS}: not a table this reader reads")
    return n - 1


def _strings(z: zipfile.ZipFile) -> list[str]:
    if "xl/sharedStrings.xml" not in z.namelist():
        return []
    root = ElementTree.fromstring(zip_member(z, "xl/sharedStrings.xml"))
    return ["".join(t.text or "" for t in si.iter(f"{_MAIN}t")) for si in root.findall(f"{_MAIN}si")]


def _cell(c, strings: list[str]) -> str:
    kind = c.attrib.get("t")
    if kind == "inlineStr":
        return "".join(t.text or "" for t in c.iter(f"{_MAIN}t"))
    v = c.find(f"{_MAIN}v")
    if v is None or v.text is None:
        return ""
    return strings[int(v.text)] if kind == "s" else v.text


def rows(source: Path | str | bytes) -> list[list[str]]:
    """Every row of the workbook's first sheet, as text; a cell the file leaves out is empty."""
    handle = io.BytesIO(source) if isinstance(source, bytes) else source
    with zipfile.ZipFile(handle) as z:
        sheets = sorted(n for n in z.namelist() if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n))
        if not sheets:
            raise ValueError("no worksheet in the workbook")
        strings = _strings(z)
        data = ElementTree.fromstring(zip_member(z, sheets[0])).find(f"{_MAIN}sheetData")
    out: list[list[str]] = []
    for r in data if data is not None else ():
        cells: dict[int, str] = {_index(c.attrib["r"]): _cell(c, strings) for c in r}
        out.append([cells.get(i, "") for i in range(max(cells) + 1)] if cells else [])
    return out
