"""A small reader for the `.xlsx` workbooks PJM posts (bus model, hub, aggregate and interface definitions, model
update notes), with the standard library only: an `.xlsx` is a zip of XML parts.

It reads what those files use: shared strings, inline strings, numbers and booleans, cell references with gaps, and
the sheet names (PJM dates them: `<name>_MMDDYYYY`). Formulas are read as their cached value. Cells come
back as text exactly as stored (numbers as written in the XML, such as `3.3799999999999997E-2`), so the adapters
decide what is a number.
"""
from __future__ import annotations

import re
import zipfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

from .common import AdapterError

NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
RNS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
PKG = "{http://schemas.openxmlformats.org/package/2006/relationships}"
MAX_ROWS = 2_000_000


@dataclass(frozen=True)
class Sheet:
    name: str
    rows: tuple[tuple[str, ...], ...]  # every row up to the last used one; missing rows and cells are ""


def _col(ref: str) -> int:
    m = re.match(r"^([A-Z]+)\d*$", ref)
    if not m:
        raise ValueError(ref)
    n = 0
    for ch in m.group(1):
        n = n * 26 + (ord(ch) - 64)
    return n - 1


def _row(ref: str) -> int:
    m = re.match(r"^[A-Z]+(\d+)$", ref)
    if not m:
        raise ValueError(ref)
    return int(m.group(1)) - 1


def _text(el) -> str:
    return "".join(t.text or "" for t in el.iter(f"{NS}t"))


def read(src: Path | str | bytes) -> list[Sheet]:
    """Every sheet of a workbook, in workbook order."""
    import io
    where = Path(src).name if isinstance(src, (str, Path)) else "<xlsx>"
    try:
        z = zipfile.ZipFile(io.BytesIO(src) if isinstance(src, bytes) else src)
    except (zipfile.BadZipFile, OSError) as e:
        raise AdapterError(where, f"not an xlsx workbook ({e})") from e
    with z:
        try:
            names = set(z.namelist())
            shared: list[str] = []
            if "xl/sharedStrings.xml" in names:
                shared = [_text(si) for si in ET.fromstring(z.read("xl/sharedStrings.xml")).iter(f"{NS}si")]
            wb = ET.fromstring(z.read("xl/workbook.xml"))
            rels = {}
            if "xl/_rels/workbook.xml.rels" in names:
                for r in ET.fromstring(z.read("xl/_rels/workbook.xml.rels")).iter(f"{PKG}Relationship"):
                    t = r.get("Target", "")
                    rels[r.get("Id")] = t.lstrip("/") if t.startswith("/") else "xl/" + t
            out = []
            for i, s in enumerate(wb.iter(f"{NS}sheet")):
                part = rels.get(s.get(f"{RNS}id")) or f"xl/worksheets/sheet{i + 1}.xml"
                if part not in names:
                    raise AdapterError(where, f"sheet {s.get('name')!r} points at {part}, which is not in the file")
                out.append(Sheet(s.get("name", ""), _sheet(z.read(part), shared, where)))
            return out
        except (ET.ParseError, KeyError, ValueError, IndexError, zipfile.BadZipFile, EOFError) as e:
            if isinstance(e, AdapterError):
                raise
            raise AdapterError(where, f"unreadable workbook ({type(e).__name__}: {e})") from e


def _sheet(xml: bytes, shared: list[str], where: str) -> tuple[tuple[str, ...], ...]:
    root = ET.fromstring(xml)
    data = root.find(f"{NS}sheetData")
    grid: dict[int, dict[int, str]] = {}
    if data is None:
        return ()
    for n, row in enumerate(data.iter(f"{NS}row")):
        r = int(row.get("r")) - 1 if row.get("r") else n
        if r >= MAX_ROWS:
            raise AdapterError(where, f"more than {MAX_ROWS} rows")
        cells = grid.setdefault(r, {})
        for k, c in enumerate(row.iter(f"{NS}c")):
            ref = c.get("r")
            col = _col(ref) if ref else k
            t = c.get("t")
            v = c.find(f"{NS}v")
            if t == "s":
                val = shared[int(v.text)] if v is not None and v.text is not None else ""
            elif t == "inlineStr":
                is_ = c.find(f"{NS}is")
                val = _text(is_) if is_ is not None else ""
            elif t == "b":
                val = "TRUE" if v is not None and v.text == "1" else "FALSE"
            else:
                val = v.text if v is not None and v.text is not None else ""
            cells[col] = val
    if not grid:
        return ()
    last = max(grid)
    width = max((max(c) + 1 for c in grid.values() if c), default=0)
    return tuple(tuple(grid.get(r, {}).get(c, "") for c in range(width)) for r in range(last + 1))
