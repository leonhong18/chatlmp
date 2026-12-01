"""Malformed files: truncated, reordered columns, repeated or missing hours, and files in prevailing time on the
daylight-saving days. An adapter either refuses a file with `FormatError`, or (only where a file legitimately
lists sparse rows) returns a subset of the full file's records; it never raises anything else and never invents a
row. Reordered columns parse to the same records."""
from __future__ import annotations

import io
import random
import zipfile
from collections import Counter

import miso_synth as S
import pytest
from biff import xls
from conftest import SYNTHETIC, fixture_files
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from chatlmp_miso import data
from chatlmp_miso.data import FormatError
from chatlmp_miso.data._read import read_xls, xlsx_book

FILES = [p.name for p in fixture_files()]
# rows that only appear when something binds; the hourly reserve CSVs, which have no fixed set of CPNodes, so a cut
# exactly at a row boundary in their CPNode section is a shorter, valid file; and every product read through a column
# mapping, whose reader knows no completeness rule for your layout (a cut mid-row is still refused)
SPARSE = {"da_bc", "rt_bc", "rt_bc_override", "da_bcsf", "da_pbc", "rt_pbc", "rt_irsf",
          "da_exante_asm_mcp", "da_expost_asm_mcp", "rt_asm_mcp", *data.MAPPED}


def blob(name: str) -> bytes:
    return (SYNTHETIC / name).read_bytes()


def outcome(b: bytes, name: str):
    try:
        return data.parse(b, name)
    except FormatError:
        return None


def check_cut(name: str, cut: int, full) -> None:
    got = outcome(blob(name)[:cut], name)
    if got is None:
        return
    product = data.product_of(name)
    if product in SPARSE:
        assert set(got.records) <= set(full.records), f"{name} cut at {cut} invented records"
    else:
        assert Counter(got.records) == Counter(full.records), f"{name} cut at {cut} parsed short without refusing"


@pytest.mark.parametrize("name", FILES)
def test_truncated_files_are_refused_or_lose_nothing(name):
    full = data.parse(SYNTHETIC / name)
    n = len(blob(name))
    rng = random.Random(name)
    cuts = sorted({0, 1, 7, n // 3, n // 2, n - 400, n - 60, n - 2, n - 1, *(rng.randrange(1, n) for _ in range(12))})
    for cut in (c for c in cuts if 0 <= c < n):
        check_cut(name, cut, full)


TEXT = [f for f in FILES if f.endswith((".csv", ".json"))]


@settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(st.sampled_from(TEXT), st.floats(0, 1, exclude_max=True))
def test_truncated_text_property(name, frac):
    full = data.parse(SYNTHETIC / name)
    check_cut(name, int(frac * len(blob(name))), full)


# ---- helpers: rewrite a file's rows ------------------------------------------------------------------------------
def csv_lines(b: bytes) -> tuple[list[str], str]:
    t = b.decode()
    nl = "\r\n" if "\r\n" in t else "\n"
    return t.split(nl), nl


def from_lines(lines: list[str], nl: str) -> bytes:
    return nl.join(lines).encode()


def permute_csv(b: bytes, header: int, perm: list[int], width: int) -> bytes:
    lines, nl = csv_lines(b)
    out = []
    for i, line in enumerate(lines):
        cells = line.split(",")
        if i >= header and len(cells) == width:
            cells = [cells[j] for j in perm]
        out.append(",".join(cells))
    return from_lines(out, nl)


def rezip(member_csv: bytes, name: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(name.replace(".zip", ".CSV"), member_csv)
    return buf.getvalue()


def unzip(b: bytes) -> bytes:
    with zipfile.ZipFile(io.BytesIO(b)) as z:
        return z.read(z.namelist()[0])


def permute_grid(grid, header: int, perm: list[int]):
    width = len(perm)
    out = []
    for i, row in enumerate(grid):
        row = list(row) + [None] * (width - len(row))
        out.append([row[j] for j in perm] if i >= header else row)
    return out


def same(a, b) -> None:
    assert Counter(a.records) == Counter(b.records)


def shuffled(n: int, seed: int, keep: int = 0) -> list[int]:
    p = list(range(keep, n))
    random.Random(seed).shuffle(p)
    return list(range(keep)) + p


# ---- reordered columns -------------------------------------------------------------------------------------------
@pytest.mark.parametrize("seed", range(3))
def test_reordered_columns_csv(seed):
    for name, header, width, keep in [("20260308_da_expost_lmp.csv", 4, 27, 0), ("20261101_rt_lmp_final.csv", 4, 27, 0),
                                      ("20260307_da_pbc.csv", 4, 14, 0), ("20261102_rt_irsf.csv", 1, 3, 0),
                                      ("2026_rt_bc_HIST.csv", 1, 8, 0), ("20261031_sr_la_rg.csv", 1, 5, 0),
                                      ("20261101_asm_rtmcp_final.csv", 4, 27, 3)]:
        full = data.parse(SYNTHETIC / name)
        b = permute_csv(blob(name), header, shuffled(width, seed, keep), width)
        same(data.parse(b, name), full)


def test_reordered_columns_five_minute_zip():
    name = "20260309_5MIN_LMP.zip"
    full = data.parse(SYNTHETIC / name)
    member = permute_csv(unzip(blob(name)), 1, [3, 1, 4, 0, 2], 5)
    same(data.parse(rezip(member, name), name), full)


@pytest.mark.parametrize("name,header", [("20260307_da_bc.xls", 3), ("20261102_rt_bc.xls", 3),
                                         ("20260307_DA_bcsf.xls", 3), ("20260309_df_al.xls", 3)])
def test_reordered_columns_xls(name, header):
    full = data.parse(SYNTHETIC / name)
    grid = read_xls(blob(name), name)
    width = max(len(r) for r in grid)
    rows = permute_grid(grid, header, shuffled(width, 7))
    same(data.parse(xls(rows), name), full)


def test_reordered_columns_xlsx():
    name = "20261102_5min_exante_mcp.xlsx"
    full = data.parse(SYNTHETIC / name)
    book = xlsx_book(blob(name), name)
    (sheet, grid), = book.items()
    rows = permute_grid(grid, 1, [2, 4, 0, 3, 1])
    same(data.parse(S._xlsx({sheet: rows}), name), full)


# ---- repeated and missing hours ----------------------------------------------------------------------------------
def refuse(b: bytes, name: str, *words: str) -> str:
    with pytest.raises(FormatError) as e:
        data.parse(b, name)
    msg = str(e.value)
    assert all(w in msg for w in words), msg
    return msg


def test_hourly_lmp_repeated_and_missing():
    name = "20260308_da_expost_lmp.csv"
    lines, nl = csv_lines(blob(name))
    refuse(from_lines(lines[:7] + [lines[6]] + lines[7:], nl), name, "repeated")
    no_he24 = [",".join(l.split(",")[:-1]) if i >= 4 and l.count(",") == 26 else l for i, l in enumerate(lines)]
    refuse(from_lines(no_he24, nl), name, "missing [24]")
    twice = [l.replace("HE 6,", "HE 5,") if i == 4 else l for i, l in enumerate(lines)]
    refuse(from_lines(twice, nl), name, "appears twice")
    no_mlc = [l for l in lines if ",MLC," not in l or "SYN.LZ" not in l]
    refuse(from_lines(no_mlc, nl), name, "MLC missing")
    wrong_day = [l.replace("3/8/2026", "3/9/2026") if i == 1 else l for i, l in enumerate(lines)]
    refuse(from_lines(wrong_day, nl), name, "file name says 2026-03-08")


def five_minute_variant(edit) -> tuple[bytes, str]:
    name = "20260309_5MIN_LMP.zip"
    lines, nl = csv_lines(unzip(blob(name)))
    return rezip(from_lines(edit(lines), nl), name), name


def test_five_minute_repeated_and_missing():
    """Read through the column mapping: a repeated row and a short row are refused; the generic reader knows no
    completeness rule for your layout, so a file missing rows reads as the rows it has, never more."""
    b, name = five_minute_variant(lambda L: L[:9] + [L[8]] + L[9:])
    refuse(b, name, "twice")
    b, name = five_minute_variant(lambda L: L[:5] + [L[5].rsplit(",", 1)[0]] + L[6:])
    refuse(b, name, "empty where a number is required")
    b, name = five_minute_variant(lambda L: [l for l in L if not l.startswith("2026-03-04 13:") or "SYN.HUB" not in l])
    fewer = data.parse(b, name)
    full = data.parse(SYNTHETIC / name)
    assert set(fewer.records) < set(full.records) and len(full.records) - len(fewer.records) == 12


@pytest.mark.parametrize("name,dup_at", [("20261101_asm_rtmcp_final.csv", 6), ("20261102_rt_irsf.csv", 6),
                                         ("20261031_sr_la_rg.csv", 5)])
def test_repeated_rows_csv(name, dup_at):
    lines, nl = csv_lines(blob(name))
    refuse(from_lines(lines[:dup_at + 1] + [lines[dup_at]] + lines[dup_at + 1:], nl), name, "twice")


@pytest.mark.parametrize("name,row", [("20260309_df_al.xls", 8), ("20261031_sr_nd_is.xls", 13)])
def test_repeated_and_missing_hour_rows_xls(name, row):
    grid = read_xls(blob(name), name)
    refuse(xls(grid[:row + 1] + [grid[row]] + grid[row + 1:]), name, "twice")
    refuse(xls(grid[:row] + grid[row + 1:]), name)


def test_repeated_and_missing_xlsx():
    for name in ("20261102_5min_exante_mcp.xlsx", "20260308_da_exante_str_mcp.xlsx"):
        (sheet, grid), = xlsx_book(blob(name), name).items()
        refuse(S._xlsx({sheet: grid[:10] + [grid[9]] + grid[10:]}), name, "twice")
        fewer = data.parse(S._xlsx({sheet: grid[:10] + grid[11:]}), name)  # a missing row: the rows it has
        assert len(fewer.records) == len(data.parse(SYNTHETIC / name).records) - 1


def test_repeated_interval_json():
    import json
    name = "20261101T1000_nsi_5min.json"
    obj = json.loads(blob(name))
    obj["example_rows"].append(obj["example_rows"][3])
    refuse(json.dumps(obj).encode(), name, "twice")


def test_binding_constraints_keep_rows_that_share_an_interval():
    """One constraint, two reserve-procurement reasons (Constraint Description), one hour: both kept. This test used
    an identical copy of the row as its second reason, which is a repeated row, not a second reason."""
    name = "20260307_da_bc.xls"
    grid = read_xls(blob(name), name)
    h = next(i for i, r in enumerate(grid) if "Constraint Description" in r)
    j = grid[h].index("Constraint Description")
    other = list(grid[h + 1])
    other[j] = f"{other[j] or ''} second reason".strip()
    p = data.parse(xls(grid[:h + 2] + [other] + grid[h + 2:]), name)
    assert len(p.records) == len(data.parse(SYNTHETIC / name).records) + 1


def test_a_repeated_binding_constraint_row_is_refused():
    """An identical second copy of a row was accepted (19 rows for 18), and the recorded-day E1 summed the
    two in its shadow-price pivot, halving that constraint's shift factors with ok true. It is now refused, naming
    the row it repeats; the RDT report's rows too."""
    name = "20260307_da_bc.xls"
    grid = read_xls(blob(name), name)
    h = next(i for i, r in enumerate(grid) if "Constraint Description" in r)
    refuse(xls(grid[:h + 2] + [grid[h + 1]] + grid[h + 2:]), name, "repeats row", "repeated row")
    name = "20260307_da_pbc.csv"
    lines, nl = csv_lines(blob(name))
    k = next(i for i, l in enumerate(lines) if "RDT_MW_SO" in l)
    refuse(from_lines(lines[:k + 1] + [lines[k]] + lines[k + 1:], nl), name, "repeated row")


# ---- the daylight-saving days in prevailing time -----------------------------------------------------------------
def test_hourly_file_with_23_or_25_hours_is_refused():
    name = "20260308_da_expost_lmp.csv"
    lines, nl = csv_lines(blob(name))
    short = []
    for i, l in enumerate(lines):
        cells = l.split(",")
        if i >= 4 and len(cells) == 27:
            cells = cells[:5] + cells[6:]  # drop the hour that the spring-forward clock skips
            if i == 4:
                cells = cells[:3] + [f"HE {h}" for h in range(1, 24)]
        short.append(",".join(cells))
    refuse(from_lines(short, nl), name, "EST", "missing [24]")
    name = "20261101_rt_lmp_final.csv"
    lines, nl = csv_lines(blob(name))
    long = [l + (",HE 25" if i == 4 else ",1.00") if i >= 4 and l.count(",") == 26 else l for i, l in enumerate(lines)]
    refuse(from_lines(long, nl), name, "unexpected [25]")


def test_five_minute_prevailing_time_fall_day_is_refused():
    # fall: a prevailing-time file repeats 01:00-01:55 on 2026-11-01, which reads as the same intervals twice
    name = "20261102_5min_exante_mcp.xlsx"
    (sheet, grid), = xlsx_book(blob(name), name).items()
    rep = [r for r in grid if isinstance(r[0], str) and r[0].startswith("2026-11-01 01:")]
    at = next(i for i, r in enumerate(grid) if r in rep) + len(rep)
    refuse(S._xlsx({sheet: grid[:at] + rep + grid[at:]}), name, "twice")


def test_load_report_hour_25_is_refused():
    name = "20260309_df_al.xls"
    grid = read_xls(blob(name), name)
    k = max(i for i, r in enumerate(grid) if r and r[0] == "03/08/2026" and r[1] == 24.0)
    extra = list(grid[k])
    extra[1] = 25.0
    refuse(xls(grid[:k + 1] + [extra] + grid[k + 1:]), name, "not 1..24")


def test_not_a_workbook_or_zip():
    refuse(b"not an excel file at all" * 20, "20260307_da_bc.xls", "not a readable .xls")
    refuse(b"PK\x03\x04garbage", "20261102_sr_gfm.xlsx", "not a readable .xlsx")
    refuse(b"garbage", "20260309_5MIN_LMP.zip", "zip")
    refuse(b"{\"example_rows\": [", "20261101T1000_nsi_5min.json", "JSON")
    refuse(b"", "20260308_da_expost_lmp.csv", "no header row")
    refuse(blob("20260308_da_expost_lmp.csv"), "20260308_da_exante_lmp.csv.bak")
