"""Malformed files: truncated, reordered columns, repeated or missing hours, the DST days, bad cells, and random
mutations. An adapter either returns records with the issues named, or raises `FormatError`; it never returns a
damaged file as clean, and never fails with another exception."""
from __future__ import annotations

import csv
import dataclasses
import io
import random
from pathlib import Path

import pytest

from chatlmp_markets import testing as kit
from chatlmp_spp import data
from chatlmp_spp.data import FormatError, names, offers

FIX = Path(__file__).resolve().parent / "fixtures" / "spp"
FILES = sorted(FIX.glob("*.csv"))  # every SPP file is a CSV; the folder also holds the engine's SYNTHETIC mark


def raw(name: str) -> str:
    return (FIX / name).read_text(encoding="utf-8")


def parse_text(name: str, text: str):
    f = names.identify(name)
    return data.parse(text, f.product, day=f.day, name=name, version=f.version)


def header_index(name: str) -> int:
    return 1 if name == "TTC_Updates.csv" else 0


def canon(records) -> list[str]:
    """Records compared without regard to column order: mapping-like tuples as sorted pairs, then sorted."""
    out = []
    for r in records:
        d = dataclasses.asdict(r)
        for k, v in d.items():
            if k == "values":
                d[k] = sorted(v)
        out.append(repr(sorted(d.items())))
    return sorted(out)


# ---- reordered columns -------------------------------------------------------------------------------------------
@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_reordered_columns_read_the_same(path):
    text = path.read_text(encoding="utf-8")
    lines = list(csv.reader(io.StringIO(text, newline="")))
    h = header_index(path.name)
    width = len(lines[h])
    trailing = lines[h][-1] == ""
    n = width - (1 if trailing else 0)
    perm = list(range(n))
    random.Random(path.name).shuffle(perm)
    if perm == sorted(perm) and n > 1:
        perm = perm[1:] + perm[:1]
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    end = next((i for i, row in enumerate(lines) if i > h and not row), len(lines))  # the TTC file's second table has its own header
    for i, row in enumerate(lines):
        if i < h or i >= end:
            w.writerow(row)
            continue
        row = row + [""] * (width - len(row))
        w.writerow([row[j] for j in perm] + ([""] if trailing else []))
    a, b = parse_text(path.name, text), parse_text(path.name, buf.getvalue())
    # the same issues as in file order: none, but for the fixture that holds the fall-back day's repeated hour
    assert b.issues == a.issues and (b.ok or path.name == "OPERATOR-INITIATED-COMMITMENTS-20261102.csv"), b.issues
    assert canon(a.records) == canon(b.records)


# ---- truncated ---------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("name", ["DA-LMP-SL-202611070100.csv", "RTBM-LMP-DAILY-SL-20261107.csv",
                                  "DA-LMP-B-202611070100.csv", "DA-MCP-202611070100.csv", "DA-MC-202611070100.csv",
                                  "SCARCITY-DEMAND-REGUP-20261107.csv", "DA-DC-TIEFLOW-20261107.csv",
                                  "DAILY_HOURLY_LOAD-20261107.csv"])
def test_a_truncated_day_file_is_never_clean(name):
    """Cut anywhere inside the data, a day file either fails to parse, reports what is missing or damaged, or (a cut
    that only drops a trailing zero or the line end) reads exactly as the whole file."""
    text = raw(name)
    whole = canon(parse_text(name, text).records)
    start = text.index("\n") + 1
    rng = random.Random(name)
    cuts = sorted({rng.randrange(start, len(text) - 2) for _ in range(40)} | {start, start + 1, len(text) - 3})
    for cut in cuts:
        try:
            r = parse_text(name, text[:cut])
        except FormatError:
            continue
        assert not r.ok or canon(r.records) == whole, f"cut at {cut} of {len(text)} parsed clean but lost data"


def test_a_truncated_row_names_its_line():
    text = raw("DA-LMP-SL-202611070100.csv")
    lines = text.splitlines(keepends=True)
    cut = "".join(lines[:5]) + lines[5][:20]
    with pytest.raises(FormatError, match=r"line 6 has \d+ of 9 cells"):
        parse_text("DA-LMP-SL-202611070100.csv", cut)


# ---- repeated and missing hours -----------------------------------------------------------------------------------
def test_a_repeated_hour_is_a_duplicate():
    text = raw("DA-LMP-SL-202611070100.csv")
    lines = text.splitlines(keepends=True)
    r = parse_text("DA-LMP-SL-202611070100.csv", "".join(lines[:10] + lines[7:10] + lines[10:]))
    dups = r.issues_of("duplicate")
    assert len(dups) == 3 and {d.key for d in dups} == {"SYN_EAST_A", "SYN_EAST_B", "SYN_WEST_C"}


def test_a_missing_hour_is_a_gap():
    text = raw("DA-LMP-SL-202611070100.csv")
    lines = text.splitlines(keepends=True)
    hour = lines[1].split(",")[1]
    kept = [ln for ln in lines if ln.split(",")[1:2] != [hour]]
    r = parse_text("DA-LMP-SL-202611070100.csv", "".join(kept))
    gaps = r.issues_of("gap")
    assert len(gaps) == 3 and all("1 of 24 intervals missing" in g.detail for g in gaps)


def test_a_missing_five_minute_interval_is_a_gap():
    text = raw("RTBM-LMP-DAILY-SL-20261107.csv")
    lines = text.splitlines(keepends=True)
    r = parse_text("RTBM-LMP-DAILY-SL-20261107.csv", "".join(lines[:100] + lines[101:]))
    assert [g.detail.split(",")[0] for g in r.issues_of("gap")] == ["1 of 288 intervals missing"]


def test_a_repeated_constraint_row_is_a_duplicate_but_contingencies_are_not():
    text = raw("DA-BC-202611070100.csv")
    lines = text.splitlines(keepends=True)
    r = parse_text("DA-BC-202611070100.csv", text + lines[1])
    assert len(r.issues_of("duplicate")) == 1
    assert parse_text("DA-BC-202611070100.csv", text).ok  # two constraints binding in one hour


def test_offers_may_repeat_a_code_in_an_hour():
    assert parse_text("DA-ENERGY-OFFERS-202608090100.csv", raw("DA-ENERGY-OFFERS-202608090100.csv")).ok


# ---- the DST days --------------------------------------------------------------------------------------------------
def test_dst_days_are_complete_with_23_and_25_hours():
    fall = data.read(FIX / "DA-LMP-SL-202611010100.csv")
    spring = data.read(FIX / "DA-LMP-SL-202603080100.csv")
    assert fall.ok and spring.ok
    assert len(fall.records) == 25 * 3 and len(spring.records) == 23 * 3
    rt = data.read(FIX / "RTBM-LMP-DAILY-SL-20261101.csv")
    assert rt.ok and len({r.interval_end for r in rt.records}) == 300


def test_dst_fall_back_repeated_local_hour_is_told_apart_by_gmt():
    text = raw("DA-LMP-SL-202611010100.csv")
    one = [ln for ln in text.splitlines() if ln.startswith("11/01/2026 01:00:00") and "SYN_EAST_A" in ln]
    assert len(one) == 2 and one[0].split(",")[1] != one[1].split(",")[1]


def test_dst_fall_back_missing_second_pass_is_a_gap():
    text = raw("DA-LMP-SL-202611010100.csv")
    kept = [ln for ln in text.splitlines(keepends=True) if ln.split(",")[1:2] != ["11/01/2026 07:00:00"]]
    r = parse_text("DA-LMP-SL-202611010100.csv", "".join(kept))
    assert len(r.issues_of("gap")) == 3 and "1 of 25" in r.issues_of("gap")[0].detail


def test_dst_spring_forward_nonexistent_local_hour_is_a_mismatch():
    """A row stamped 02:00 local on the spring-forward day (a wall time that does not occur) cannot agree with any
    GMT stamp: it is a time_mismatch, and its GMT stamp repeats an hour."""
    text = raw("DA-LMP-SL-202603080100.csv")
    lines = text.splitlines(keepends=True)
    row = lines[4].split(",")  # 03/08/2026 03:00:00 local, 08:00 GMT, first location
    assert row[0] == "03/08/2026 03:00:00"
    row[0] = "03/08/2026 02:00:00"
    r = parse_text("DA-LMP-SL-202603080100.csv", "".join(lines) + ",".join(row))
    assert len(r.issues_of("time_mismatch")) == 1 and len(r.issues_of("duplicate")) == 1


def test_a_shifted_local_column_is_a_mismatch_on_every_row():
    text = raw("DA-MCP-202611070100.csv")
    lines = text.splitlines(keepends=True)
    out = [lines[0]]
    for ln in lines[1:]:
        c = ln.split(",")
        c[0] = c[1]  # the GMT stamp written into the local column
        out.append(",".join(c))
    r = parse_text("DA-MCP-202611070100.csv", "".join(out))
    assert len(r.issues_of("time_mismatch")) == len(lines) - 1


# ---- bad cells and wrong files ------------------------------------------------------------------------------------
def test_bad_cells_raise_format_error():
    text = raw("DA-LMP-SL-202611070100.csv")
    lines = text.splitlines(keepends=True)
    bad_price = lines[1].replace(lines[1].split(",")[5], "N/A", 1)
    with pytest.raises(FormatError, match="not a number"):
        parse_text("DA-LMP-SL-202611070100.csv", lines[0] + bad_price)
    bad_baa = lines[1].replace(",SPP,", ",ERCO,", 1)
    with pytest.raises(FormatError, match="BAA"):
        parse_text("DA-LMP-SL-202611070100.csv", lines[0] + bad_baa)
    bad_time = lines[1].replace("11/07/2026 07:00:00", "2026-13-45 07:00", 1)
    with pytest.raises(FormatError, match="not a time"):
        parse_text("DA-LMP-SL-202611070100.csv", lines[0] + bad_time)


def test_an_identity_miss_is_reported():
    text = raw("DA-LMP-SL-202611070100.csv")
    lines = text.splitlines(keepends=True)
    c = lines[1].split(",")
    c[5] = f"{float(c[5]) + 0.01:.4f}"
    r = parse_text("DA-LMP-SL-202611070100.csv", "".join([lines[0], ",".join(c)] + lines[2:]))
    assert [i.kind for i in r.issues] == ["identity"]


def test_wrong_and_empty_files():
    with pytest.raises(FormatError, match="no header"):
        data.parse(raw("DA-MCP-202611070100.csv"), "spp.da-lmp-sl")
    with pytest.raises(FormatError, match="empty"):
        data.parse(b"", "spp.da-lmp-sl")
    header_only = raw("DA-LMP-SL-202611070100.csv").splitlines(keepends=True)[0]
    r = data.parse(header_only, "spp.da-lmp-sl")
    assert not r.ok and r.issues_of("empty")
    with pytest.raises(FormatError, match="no adapter"):
        data.parse(header_only, "spp.no-such-product")


def test_zip_and_gzip_inputs(tmp_path):
    import gzip
    import zipfile

    src = FIX / "DA-MCP-202611070100.csv"
    z = tmp_path / "DA-MCP-202611070100.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.write(src, src.name)
    g = tmp_path / "DA-MCP-202611070100.csv.gz"
    g.write_bytes(gzip.compress(src.read_bytes()))
    want = data.parse(src, "spp.da-mcp").records
    assert data.parse(z, "spp.da-mcp").records == want == data.parse(g, "spp.da-mcp").records
    bad = tmp_path / "bad.zip"
    bad.write_bytes(z.read_bytes()[:50])
    with pytest.raises(FormatError):
        data.parse(bad, "spp.da-mcp")
    two = tmp_path / "2024.zip"
    with zipfile.ZipFile(two, "w") as f:
        f.write(src, "a/" + src.name)
        f.write(FIX / "DA-MC-202611070100.csv", "a/DA-MC-202611070100.csv")
    assert [n for n, _ in data.members(two)] == [src.name, "DA-MC-202611070100.csv"]
    with pytest.raises(FormatError, match="holds one CSV"):
        data.parse(two, "spp.da-mcp")


def test_a_zip_or_gzip_that_inflates_far_beyond_its_size_is_refused(tmp_path):
    """`_text` and `members` read a zip member, and `_text` a gzip, whole with no limit, so a small archive from a
    public site could inflate into memory without bound (the finder's 119 KB zip gave 120 MB). Each is now read through
    one bounded reader that refuses a member past `MAX_MEMBER_BYTES`, or one that inflates more than `MAX_RATIO` times
    once past `RATIO_FLOOR`, naming the file, before it is held whole. A real portal file reads as before (above)."""
    import gzip
    import zipfile

    big = b"x" * (32 << 20)  # 32 MB of one byte: deflates about a thousandfold (past RATIO_FLOOR, 16 MB)
    z = tmp_path / "DA-MCP-202611070100.zip"
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as f:
        f.writestr("DA-MCP-202611070100.csv", big)
    with pytest.raises(FormatError, match="inflates"):
        data.parse(z, "spp.da-mcp")
    with pytest.raises(FormatError, match="inflates"):
        list(data.members(z))
    g = tmp_path / "DA-MCP-202611070100.csv.gz"
    g.write_bytes(gzip.compress(big))
    with pytest.raises(FormatError, match="inflates"):
        data.parse(g, "spp.da-mcp")


def test_a_member_past_the_size_cap_is_refused(tmp_path, monkeypatch):
    """The size cap, on a zip member's declared size and on the bytes a gzip (which declares none) gives."""
    import gzip
    import zipfile

    from chatlmp_spp.data import _read

    src = FIX / "DA-MCP-202611070100.csv"
    z = tmp_path / "DA-MCP-202611070100.zip"
    with zipfile.ZipFile(z, "w", zipfile.ZIP_STORED) as f:
        f.write(src, src.name)
    g = tmp_path / "DA-MCP-202611070100.csv.gz"
    g.write_bytes(gzip.compress(src.read_bytes()))
    assert data.parse(z, "spp.da-mcp").records == data.parse(g, "spp.da-mcp").records
    monkeypatch.setattr(_read, "MAX_MEMBER_BYTES", src.stat().st_size // 2, raising=False)
    monkeypatch.setattr(_read, "_CHUNK", 1024, raising=False)
    for path in (z, g):
        with pytest.raises(FormatError, match="larger than"):
            data.parse(path, "spp.da-mcp")
    with pytest.raises(FormatError, match="larger than"):
        list(data.members(z))


# ---- random mutations ----------------------------------------------------------------------------------------------
def _mutate(text: str, rng: random.Random) -> str:
    lines = text.splitlines(keepends=True)
    op = rng.randrange(6)
    i = rng.randrange(len(lines))
    if op == 0 and len(text) > 1:
        k = rng.randrange(len(text))
        return text[:k] + text[k + 1:]
    if op == 1:
        k = rng.randrange(len(text))
        return text[:k] + rng.choice([",", '"', "\n", "x", "-", "."]) + text[k:]
    if op == 2:
        return "".join(lines[:i] + [lines[i]] + lines[i:])
    if op == 3 and len(lines) > 2:
        j = rng.randrange(len(lines))
        lines[i], lines[j] = lines[j], lines[i]
        return "".join(lines)
    if op == 4:
        return "".join(lines[:i] + lines[i + 1:])
    return text[: rng.randrange(len(text))]


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_random_mutations_raise_only_format_error(path):
    text = path.read_text(encoding="utf-8")
    rng = random.Random(f"mutate:{path.name}")
    for _ in range(60):
        m = _mutate(text, rng)
        try:
            parse_text(path.name, m)
        except FormatError:
            pass


def _repeats_are_named(good):
    """The kit's `invariant` for SPP's rule on repeated rows: a file whose rows repeat is never returned clean. The interval
    files keep every repeat and name it (an E0 run then fails on the shared duplicates reason, and `spp dc-ties` and E2
    leave a conflicting interval out); the files with no interval stamp (outage margin, flowgates, TTC, ramp curves,
    settlement locations) keep the first and name each repeat, as the hub and M2M readers do. None refuses the file, until
    the one damaged- and duplicate-file policy for every market is set (the shared guide's section 7). So the
    kit's default check, which wants the good text's value back with no issue, is replaced by this one (`stable=()`). The masked offer files
    are the exception, by their meaning: one code may carry several curves in one hour (a virtual code masks a settlement
    location several traders share), so a repeated offer row is another curve, kept (`data/offers.py`)."""
    def check(variant: str, got) -> str | None:
        if variant != "repeated-rows" or not got.records or got.product in offers.PRODUCTS:
            return None
        if got.ok and len(got.records) != len(good.records):
            return f"{len(got.records)} records for {len(good.records)} with no issue: repeated rows kept silently"
        if got.ok and canon(got.records) != canon(good.records):
            return "a value different from the good text's with no issue"
        return None
    return check


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_the_shared_csv_damage_raises_only_format_error(path):
    """The shared kit's damage (columns, BOM, NUL, delimiters, bad cells) beside `_mutate`'s (stray quotes and single lines),
    and its repeated-rows variant held to SPP's rule (`_repeats_are_named`)."""
    text = path.read_text(encoding="utf-8")
    bad = kit.fuzz_parser(lambda t: parse_text(path.name, t), [text], allowed=(FormatError,), seed=20261108, n=60,
                          stable=(), invariant=_repeats_are_named(parse_text(path.name, text)))
    assert not bad, bad[:5]


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_every_file_with_its_rows_repeated_is_refused_or_names_the_repeats(path):
    """The repeated-rows variant on its own, every file (the random draw above may not reach it): read with an issue, or
    refused; never the doubled rows returned as a clean file."""
    text = path.read_text(encoding="utf-8")
    good = parse_text(path.name, text)
    rows = list(csv.reader(io.StringIO(text, newline="")))
    h = header_index(path.name)
    end = next((i for i, row in enumerate(rows) if i > h and not row), len(rows))
    buf = io.StringIO()
    csv.writer(buf, lineterminator="\n").writerows(rows[:end] + rows[h + 1:end] + rows[end:])
    try:
        got = parse_text(path.name, buf.getvalue())
    except FormatError:
        return
    assert _repeats_are_named(good)("repeated-rows", got) is None
