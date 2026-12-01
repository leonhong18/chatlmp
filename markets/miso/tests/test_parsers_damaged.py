"""Damaged cells and layouts the MISO parsers could read as data: each is refused with the file and the place, never
read as a number or dropped. Built on the invented fixtures (`tests/fixtures/synthetic/`), changed one cell or one sheet
at a time; the `.xls` files are BIFF8 written by `tests/fixtures/biff.py` and read by xlrd."""
from __future__ import annotations

import io
import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from biff import DIV0, NA, xls, xls_sheets
from conftest import PLUGINS, SYNTHETIC, sandbox_env

from chatlmp_miso import data
from chatlmp_miso.data import FormatError
from chatlmp_miso.data._read import num, read_xls

LMP = "20260308_da_exante_lmp.csv"
CLI = Path(sys.executable).with_name("chatlmp")


def blob(name: str) -> bytes:
    return (SYNTHETIC / name).read_bytes()


def refused(b: bytes, name: str, *words: str) -> str:
    with pytest.raises(FormatError) as e:
        data.parse(b, name)
    msg = str(e.value)
    assert all(w in msg for w in words), msg
    return msg


def _lmp_with(cell: str, *, row: str = "SYN.ALPHA,Gennode,LMP", he: int = 1) -> bytes:
    lines = blob(LMP).decode().split("\n")
    i = next(k for k, l in enumerate(lines) if l.startswith(row))
    cells = lines[i].split(",")
    cells[2 + he] = cell
    lines[i] = ",".join(cells)
    return "\n".join(lines).encode()


# ---- numbers that are not finite --------------------------------------------------------------------------------------
@pytest.mark.parametrize("cell", ["nan", "NaN", "inf", "-Infinity", "1e999"])
def test_a_price_that_is_not_finite_is_refused(cell):
    """`num` returned float(cell) with no finite check, unlike the other six markets' readers: an
    HE 1 of `inf` parsed as lmp=inf, mec=inf, and a `nan` LMP passed E0 with ok true and no issue."""
    refused(_lmp_with(cell), LMP, "HE 1", "not a finite number")


def test_num_refuses_what_is_not_finite_and_keeps_what_is():
    assert num("1,234.56", "f", "x") == 1234.56 and num(" -.44", "f", "x") == -0.44 and num(12, "f", "x") == 12.0
    for bad in ("nan", "inf", float("nan"), float("inf"), "1e999"):
        with pytest.raises(FormatError, match="finite"):
            num(bad, "f", "x")


def test_the_five_minute_zip_refuses_an_infinite_price():
    """The same on the five-minute file, read through the column mapping."""
    name = "20260309_5MIN_LMP.zip"
    with zipfile.ZipFile(io.BytesIO(blob(name))) as z:
        member = next(n for n in z.namelist() if n.lower().endswith(".csv"))
        text = z.read(member).decode()
    lines = text.split("\n")
    i = next(k for k, l in enumerate(lines) if l.count(",") >= 4 and l[:2].isdigit())
    cells = lines[i].split(",")
    cells[2] = "inf"
    lines[i] = ",".join(cells)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr(member, "\n".join(lines))
    with pytest.raises(FormatError, match="not a finite number"):
        data.lmp.five_minute_frame(out.getvalue(), name)


# ---- a row wider than its header -------------------------------------------------------------------------------------
def test_an_unquoted_thousands_separator_is_refused_not_shifted():
    """The hourly parsers refused short rows only, so an unquoted 1,234.56 in HE 1 parsed as 1.0 and moved
    every later hour one column to the left, with the inbox saying well-formed."""
    refused(_lmp_with("1,234.56"), LMP, "cells, the header has", "stray comma")


def test_a_reserve_price_row_wider_than_its_header_is_refused():
    """The same in the hourly reserve-price CSV (asm.py), which had the same short-rows-only check."""
    name = "20260308_asm_exante_damcp.csv"
    lines = blob(name).decode().split("\n")
    i = next(k for k, l in enumerate(lines) if l.startswith("MISO Wide,-,DEMREGMCP"))
    lines[i] = lines[i].replace(",2.1,", ",2,1,", 1)
    refused("\n".join(lines).encode(), name, "stray comma")


# ---- Excel error and boolean cells -----------------------------------------------------------------------------------
def _bc_with(value):
    name = "20260307_da_bc.xls"
    grid = read_xls(blob(name), name)
    h = next(i for i, r in enumerate(grid) if "Shadow Price" in r)
    j = grid[h].index("Shadow Price")
    rows = [list(r) for r in grid]
    rows[h + 1][j] = value
    return xls(rows), name


@pytest.mark.parametrize("cell, code", [(NA, "#N/A"), (DIV0, "#DIV/0!")])
def test_an_excel_error_cell_is_refused(cell, code):
    """xlrd hands an error cell over as its integer code and `num` read it as a price: a #N/A shadow
    price became $42 (mu -42), #DIV/0! became 7. The reader now refuses the cell, naming it."""
    b, name = _bc_with(cell)
    refused(b, name, "Excel error cell", code)


def test_a_boolean_cell_where_a_number_is_published_is_refused():
    """A TRUE cell read as 1.0. It now reaches `num` as a bool, which is not a number."""
    b, name = _bc_with(True)
    refused(b, name, "shadow price", "not a number")


# ---- continuation sheets -------------------------------------------------------------------------------------------
def test_the_supplemental_report_reads_its_continuation_sheets():
    """`read_xls` read sheet 0 only, so a workbook that continues on a header-less second sheet (the
    report past 65,536 rows) was accepted holding only its first sheet: 12 constraints, 5 parsed, no note."""
    name = "20260307_DA_bcsf.xls"
    grid = read_xls(blob(name), name)
    h = next(i for i, r in enumerate(grid) if "Constraint ID" in r)
    body = [r for r in grid[h + 1:] if isinstance(r[0], float)]
    footer = grid[h + 1 + len(body):]
    more = [[float(200000 + k), f"SYNX{k} FLO SYNY", f"SYNCTGX{k}", *r[3:]] for k, r in enumerate(body * 3)]
    one = data.parse(blob(name), name)
    two = data.parse(xls_sheets([("Sheet1", grid[:h + 1] + body), ("Sheet2", more + footer)]), name)
    assert len(two.records) == len(one.records) + len(more)
    assert {r.constraint_id for r in two.records} >= {str(int(r[0])) for r in more}


# ---- whole days, totals and labels -----------------------------------------------------------------------------------
def test_a_load_report_missing_a_middle_day_is_refused():
    """Only the first and last day were compared with the reporting period, so a report with its middle day
    cut out was accepted with no note. Every day of the period is now required."""
    name = "20260309_df_al.xls"
    grid = read_xls(blob(name), name)
    rows = [r for r in grid if not (r and r[0] == "03/09/2026")]
    assert len(rows) == len(grid) - 24
    refused(xls(rows), name, "2026-03-09", "reporting period")


def test_a_row_after_the_table_is_refused_not_skipped():
    """The guides show no line after the rows, so a reader skips none: a stray line under the hourly prices is an
    error naming the line, never a footer passed over."""
    lines = blob(LMP).decode().rstrip("\n").split("\n") + ["an invented line under the table"]
    refused(("\n".join(lines) + "\n").encode(), LMP, "line")


# ---- through the op ----------------------------------------------------------------------------------------------------
def test_e0_and_e1_on_a_file_with_nan_prices_say_the_file_is_unreadable(tmp_path):
    """Where an agent meets them: A day-ahead file with `NaN` in every hour but HE 1 parsed, so E0
    scored it ok true and E1 crashed ('No objects to concatenate') with an `invalid_input` error whose fix pointed at
    the op's flags. The filed report is now unreadable, and both rungs say so for that day and name the file."""
    import miso_world as W

    w = W.build()
    root = tmp_path / "world"
    W.write(w, root / "archive", root / "masked")
    day = w.dates[0]
    f = next((root / "archive" / "da_exante_lmp" / day.isoformat()).glob("*.csv"))
    lines = f.read_text().split("\n")
    for k, l in enumerate(lines):
        c = l.split(",")
        if len(c) >= 27 and c[0].startswith("SYN.") and c[2] in ("LMP", "MCC", "MLC"):
            c[4:27] = ["NaN"] * 23
            lines[k] = ",".join(c)
    f.write_text("\n".join(lines))
    env = sandbox_env(CHATLMP_PLUGINS=PLUGINS, CHATLMP_MISO_ARCHIVE=str(root / "archive"),
                      CHATLMP_MISO_MASKED=str(root / "masked"), CHATLMP_DATA=str(tmp_path / "op-data"))
    for rung in ("E0", "E1"):
        p = subprocess.run([str(CLI), "markets", "backcast", "--market", "miso", "--rung", rung, "--start",
                            day.isoformat(), "--days", "1"], env=env, capture_output=True, text=True, timeout=600)
        out = json.loads(p.stdout)
        said = json.dumps(out)
        assert "invalid_input" not in said and "No objects to concatenate" not in said, out
        assert out.get("ok") is not True, out
        assert f.name in said and "finite" in said, out
