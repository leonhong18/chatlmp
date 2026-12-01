"""A minimal writer of legacy Excel `.xls` files (BIFF8 in an OLE2 compound file), for the synthetic fixtures.

MISO's binding-constraint, load and interchange reports are `.xls`. No writer for the format ships with the test
dependencies, so this writes the smallest workbook `xlrd` (and Excel) read: workbook globals (BOF, CODEPAGE, one
FONT, one cell XF, BOUNDSHEET, EOF) and one worksheet (BOF, DIMENSIONS, LABEL and NUMBER cells, EOF), in a
compound file of FAT sectors, one directory sector and the `Workbook` stream (padded past the 4,096-byte
mini-stream cutoff). Cells are str (LABEL, UTF-16), int or float (NUMBER), bool or an `XlsError` (BOOLERR) or None
(absent). A date is written as its Excel serial number, as a number cell. `xls_sheets` writes several sheets.
"""
from __future__ import annotations

import struct
from collections.abc import Sequence

SECTOR = 512
FREESECT, ENDOFCHAIN, FATSECT, NOSTREAM = 0xFFFFFFFF, 0xFFFFFFFE, 0xFFFFFFFD, 0xFFFFFFFF


def _rec(rc: int, body: bytes) -> bytes:
    assert len(body) <= 8224, "BIFF8 records hold at most 8,224 bytes"
    return struct.pack("<HH", rc, len(body)) + body


def _ustr(s: str, lenlen: int) -> bytes:
    raw = s.encode("utf-16-le")
    return struct.pack("<B" if lenlen == 1 else "<H", len(s)) + b"\x01" + raw


def _bof(kind: int) -> bytes:
    return _rec(0x0809, struct.pack("<HHHHII", 0x0600, kind, 0x0DBB, 0x07CC, 0, 0x06))


def _globals(sheet_name: str, sheet_offset: int) -> bytes:
    return _globals_of([(sheet_name, sheet_offset)])


def _globals_of(sheets: Sequence[tuple[str, int]]) -> bytes:
    font = struct.pack("<HHHHHBBBB", 200, 0, 0x7FFF, 400, 0, 0, 0, 0, 0) + _ustr("Arial", 1)
    xf = struct.pack("<HHHBBBBIIH", 0, 0, 0x0001, 0x20, 0, 0, 0, 0, 0, 0x20C0)  # font 0, format 0 (General)
    out = _bof(0x0005) + _rec(0x0042, struct.pack("<H", 1200)) + _rec(0x0031, font)
    out += _rec(0x00E0, xf)
    for sheet_name, sheet_offset in sheets:
        out += _rec(0x0085, struct.pack("<IBB", sheet_offset, 0, 0) + _ustr(sheet_name, 1))
    return out + _rec(0x000A, b"")


class XlsError(int):
    """An Excel error cell for a test file: its BIFF code (0x2A is #N/A, 0x07 #DIV/0!), written as a BOOLERR record."""


NA, DIV0 = XlsError(0x2A), XlsError(0x07)


def _sheet(rows: Sequence[Sequence]) -> bytes:
    ncols = max((len(r) for r in rows), default=0)
    out = _bof(0x0010) + _rec(0x0200, struct.pack("<IIHHH", 0, len(rows), 0, ncols, 0))
    for r, row in enumerate(rows):
        for c, v in enumerate(row):
            if v is None:
                continue
            if isinstance(v, str):
                out += _rec(0x0204, struct.pack("<HHH", r, c, 0) + _ustr(v, 2))
            elif isinstance(v, XlsError):
                out += _rec(0x0205, struct.pack("<HHHBB", r, c, 0, int(v), 1))
            elif isinstance(v, bool):
                out += _rec(0x0205, struct.pack("<HHHBB", r, c, 0, int(v), 0))
            elif isinstance(v, (int, float)):
                out += _rec(0x0203, struct.pack("<HHHd", r, c, 0, float(v)))
            else:
                raise TypeError(f"cell {r},{c}: {type(v).__name__} is not str, int, float or None")
    return out + _rec(0x000A, b"")


def workbook_stream(rows: Sequence[Sequence], sheet_name: str = "Sheet1") -> bytes:
    probe = _globals(sheet_name, 0)
    return _globals(sheet_name, len(probe)) + _sheet(rows)


def workbook_of(sheets: Sequence[tuple[str, Sequence[Sequence]]]) -> bytes:
    """A workbook stream of several sheets, in order: [(name, rows), ...]."""
    head = len(_globals_of([(n, 0) for n, _ in sheets]))
    bodies = [_sheet(rows) for _, rows in sheets]
    offsets, at = [], head
    for b in bodies:
        offsets.append(at)
        at += len(b)
    return _globals_of([(n, o) for (n, _), o in zip(sheets, offsets)]) + b"".join(bodies)


def xls_sheets(sheets: Sequence[tuple[str, Sequence[Sequence]]]) -> bytes:
    return compound(workbook_of(sheets))


def _dir_entry(name: str, kind: int, child: int, start: int, size: int) -> bytes:
    if not name:  # an unused slot
        return b"\x00" * 64 + struct.pack("<HBBIII", 0, 0, 0, NOSTREAM, NOSTREAM, NOSTREAM) + b"\x00" * 48
    raw = (name + "\x00").encode("utf-16-le")
    return (raw.ljust(64, b"\x00") + struct.pack("<HBBIII", len(raw), kind, 1, NOSTREAM, NOSTREAM, child)
            + b"\x00" * 16 + b"\x00" * 4 + b"\x00" * 16 + struct.pack("<II", start, size) + b"\x00" * 4)


def compound(stream: bytes) -> bytes:
    """An OLE2 compound file holding `stream` as `Workbook`: the FAT sectors first, then the directory, then the
    stream (version 3, 512-byte sectors, the header's DIFAT only: up to 109 FAT sectors, about 6.9 MB)."""
    size = max(len(stream), 4096)
    data = stream.ljust(size, b"\x00")
    data = data.ljust(-(-len(data) // SECTOR) * SECTOR, b"\x00")
    n = len(data) // SECTOR
    per = SECTOR // 4
    f = 1
    while f * per < f + 1 + n:
        f += 1
    if f > 109:
        raise ValueError("stream too large for a header-only DIFAT")
    first = f + 1  # the stream's first sector
    fat = [FATSECT] * f + [ENDOFCHAIN] + [first + k + 1 if k < n - 1 else ENDOFCHAIN for k in range(n)]
    fat += [FREESECT] * (f * per - len(fat))
    difat = list(range(f)) + [FREESECT] * (109 - f)
    header = (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 16
              + struct.pack("<HHHHH", 0x003E, 0x0003, 0xFFFE, 9, 6) + b"\x00" * 6
              + struct.pack("<IIIIIIIII", 0, f, f, 0, 4096, ENDOFCHAIN, 0, ENDOFCHAIN, 0)
              + struct.pack("<109I", *difat))
    assert len(header) == SECTOR
    directory = (_dir_entry("Root Entry", 5, 1, ENDOFCHAIN, 0) + _dir_entry("Workbook", 2, NOSTREAM, first, size)
                 + _dir_entry("", 0, NOSTREAM, 0, 0) * 2)
    assert len(directory) == SECTOR, len(directory)
    return header + struct.pack(f"<{len(fat)}I", *fat) + directory + data


def xls(rows: Sequence[Sequence], sheet_name: str = "Sheet1") -> bytes:
    return compound(workbook_stream(rows, sheet_name))
