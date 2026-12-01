"""Malformed files: truncated, reordered columns, repeated and missing hours, mislabelled DST hours, bad cells. An
adapter either refuses the file (`FormatError`, `OasisError`) or parses it and names every problem as an issue; it
never crashes and never returns wrong times silently."""
from __future__ import annotations

import csv
import io
import random
import zipfile

import pytest

from chatlmp_caiso.data import FormatError, OasisError, oasis
from chatlmp_caiso.data import bids, capacity, constraints, forecasts, interchange, lmp, outages, registry, reserves
from oasis_fixtures import build, folders

ADAPTERS = {
    "DAM_LMP_GRP": lmp.parse, "_PRC_LMP_DAM_": lmp.parse, "PRC_RTPD_LMP": lmp.parse, "PRC_INTVL_LMP": lmp.parse,
    "DAM_CAP_PRC_GRP": capacity.parse, "PRC_NOMOGRAM": constraints.parse, "PRC_AS_DAM": reserves.parse,
    "SLD_FCST": forecasts.parse, "ENE_EIM_TRANSFER": interchange.parse, "TRNS_OUTAGE": outages.parse,
    "PUB_DAM_GRP": bids.parse, "ATL_APNODE": registry.parse,
}
CSV_FIXTURES = [f.name for f in folders() if any(f.glob("*.csv"))]
# fixtures whose adapter checks complete days (a missing interval is reported)
COMPLETE = ("DAM_LMP_GRP", "_PRC_LMP_DAM_", "PRC_RTPD_LMP", "PRC_INTVL_LMP", "DAM_CAP_PRC_GRP", "SLD_FCST")
# fixtures whose adapter reports repeated rows (bids repeat legitimately: curve points)
DUPLICATES = tuple(k for k in ADAPTERS if k != "PUB_DAM_GRP")


def parser(name):
    (p,) = [v for k, v in ADAPTERS.items() if k in name]
    return p


def rows(text):
    return list(csv.reader(io.StringIO(text, newline="")))


def dump(table):
    b = io.StringIO()
    csv.writer(b, lineterminator="\n").writerows(table)
    return b.getvalue()


def first_member_only(fn):
    """Apply `fn` to the first CSV member of a download (group zips have several)."""
    done = []

    def t(name, text):
        if name.endswith(".csv") and not done:
            done.append(name)
            return fn(text)
        return text
    return t


def run(name, tmp_path, fn, tag="x"):
    d = tmp_path / tag
    d.mkdir(exist_ok=True)
    return parser(name)(build(name, d, transform=first_member_only(fn)))


@pytest.mark.parametrize("name", CSV_FIXTURES)
def test_truncation_anywhere(name, tmp_path):
    full = parser(name)(build(name, tmp_path)).records
    src = next(f for f in folders() if f.name == name)
    text = sorted(src.glob("*.csv"))[0].read_text()
    header_end = text.index("\n") + 1
    rng = random.Random(name)
    cuts = sorted({rng.randrange(1, len(text)) for _ in range(25)} | {header_end - 1, header_end + 5, len(text) - 2})
    for i, cut in enumerate(cuts):
        try:
            res = run(name, tmp_path, lambda t, c=cut: t[:c], tag=f"cut{i}")
        except FormatError:
            assert cut < header_end, f"cut at {cut} refused, but the header was whole"
            continue
        assert len(res.records) <= len(full)
        if cut >= header_end and text[cut - 1] != "\n":
            assert "truncated" in res.kinds(), (cut, res.kinds())


@pytest.mark.parametrize("name", CSV_FIXTURES)
def test_reordered_columns_parse_the_same(name, tmp_path):
    base = parser(name)(build(name, tmp_path)).records
    rng = random.Random(name)

    def shuffle(text):
        t = rows(text)
        order = list(range(len(t[0])))
        rng.shuffle(order)
        return dump([[r[i] for i in order] for r in t])
    res = run(name, tmp_path, shuffle)
    assert res.ok, [str(i) for i in res.issues][:5]
    assert res.records == base


@pytest.mark.parametrize("name", [n for n in CSV_FIXTURES if any(k in n for k in DUPLICATES)])
def test_repeated_rows_are_reported(name, tmp_path):
    def repeat(text):
        lines = text.splitlines(keepends=True)
        return "".join(lines[:2] + lines[1:2] + lines[2:])
    res = run(name, tmp_path, repeat)
    assert "duplicate" in res.kinds()


@pytest.mark.parametrize("name", [n for n in CSV_FIXTURES if any(k in n for k in COMPLETE)])
def test_missing_hours_are_reported(name, tmp_path):
    def drop_one_interval(text):
        t = rows(text)
        h = t[0]
        col = h.index("INTERVALENDTIME_GMT") if "INTERVALENDTIME_GMT" in h else h.index("INTERVAL_END_GMT")
        gone = t[len(t) // 2][col]
        return dump([r for r in t if r[col] != gone])
    res = run(name, tmp_path, drop_one_interval)
    assert "missing" in res.kinds() or "incomplete" in res.kinds(), res.kinds()


def test_a_whole_missing_hour_of_the_dam_group(tmp_path):
    def drop(name, text):
        t = rows(text)
        return dump([r for r in t if r[1] != "2026-11-01T10:00:00-00:00"])  # HE25 in every member
    res = lmp.parse(build("DAM_LMP_GRP", tmp_path, transform=drop))
    assert {r.opr_hour for r in res.records} == set(range(1, 25))
    assert sum("missing" == i.kind for i in res.issues) == 3  # one per node


def test_fall_back_numbered_sequentially_is_flagged_but_times_hold(tmp_path):
    """A file numbering the fall-back day's hours by elapsed hours (HE3 = the repeated 01:00) is not how OASIS
    numbers them: every relabelled row is an hour_label issue, and the GMT ends still give 25 distinct hours."""
    def renumber(name, text):
        t = rows(text)
        h = t[0]
        s, hr = h.index("INTERVALSTARTTIME_GMT"), h.index("OPR_HR")
        starts = sorted({r[s] for r in t[1:]})
        for r in t[1:]:
            r[hr] = str(starts.index(r[s]) + 1)
        return dump(t)
    res = lmp.parse(build("DAM_LMP_GRP", tmp_path, transform=renumber))
    assert res.kinds() == {"hour_label"}
    assert len({r.interval_end for r in res.records}) == 25
    assert len(res.records) == 75


@pytest.mark.parametrize("name", [n for n in CSV_FIXTURES if any(k in n for k in ("_LMP", "PRC_AS", "SLD", "NOMOGRAM"))])
def test_a_wrong_hour_label_is_reported(name, tmp_path):
    def bump(text):
        t = rows(text)
        i = t[0].index("OPR_HR")
        t[1][i] = str(int(t[1][i]) % 22 + 1 if t[1][i] != "25" else 7)
        return dump(t)
    assert "hour_label" in run(name, tmp_path, bump).kinds()


def test_spring_forward_he3_is_reported(tmp_path):
    def he3(text):
        t = rows(text)
        i = t[0].index("OPR_HR")
        for r in t[1:]:
            if r[i] == "4":
                r[i] = "3"
        return dump(t)
    res = run("20260308_20260308_PRC_LMP_DAM_20260307_13_31_02_v1", tmp_path, he3)
    assert res.kinds() == {"hour_label"} and len(res.records) == 23


@pytest.mark.parametrize("cell,kind", [("abc", "bad_number"), ("nan", "bad_number"), ("1,234.5", "ragged_row")])
def test_bad_value_cells(cell, kind, tmp_path):
    def spoil(text):
        lines = text.splitlines(keepends=True)
        head = lines[1].rsplit(",", 2)
        lines[1] = f"{head[0]},{cell},{head[2]}"
        return "".join(lines)
    assert kind in run("20261001_20261001_PRC_LMP_DAM_20260930_13_34_10_v1", tmp_path, spoil).kinds()


def test_bad_time_cells(tmp_path):
    def spoil(text):
        lines = text.splitlines(keepends=True)
        lines[1] = lines[1].replace("-00:00", "", 2)
        lines[2] = lines[2].replace("T", " X ", 1)
        return "".join(lines)
    res = run("20261001_20261001_PRC_LMP_DAM_20260930_13_34_10_v1", tmp_path, spoil)
    assert {"bad_time", "incomplete"} <= res.kinds()  # the dropped rows leave those node-hours short


@pytest.mark.parametrize("name", CSV_FIXTURES)
def test_missing_required_columns_refuse_the_file(name, tmp_path):
    def drop_time(text):
        t = rows(text)
        h = t[0]
        col = next(c for c in ("INTERVALENDTIME_GMT", "INTERVAL_END_GMT", "EFF_START_DT", "STARTTIME_GMT") if c in h)
        i = h.index(col)
        return dump([r[:i] + r[i + 1:] for r in t])
    with pytest.raises(FormatError):
        run(name, tmp_path, drop_time)


@pytest.mark.parametrize("text", ["", "\n\n", "just one line with no commas\n"])
def test_empty_or_headerless_files_are_refused(text, tmp_path):
    with pytest.raises(FormatError):
        run("20261001_20261001_PRC_LMP_DAM_20260930_13_34_10_v1", tmp_path, lambda _t: text)


def test_not_a_zip_and_a_zip_without_data(tmp_path):
    bad = tmp_path / "20261001_20261001_PRC_LMP_DAM_20261012_09_31_15_v1.zip"
    bad.write_bytes(b"PK\x03\x04 not really")
    with pytest.raises(FormatError):
        lmp.parse(bad)
    empty = tmp_path / "20261002_20261002_PRC_LMP_DAM_20261012_09_31_15_v1.zip"
    with zipfile.ZipFile(empty, "w") as z:
        z.writestr("readme.txt", "nothing")
    with pytest.raises(FormatError):
        lmp.parse(empty)


def test_an_error_file_named_like_the_report(tmp_path):
    with pytest.raises(OasisError) as e:
        lmp.parse(build("20140115_20140115_PRC_LMP_DAM", tmp_path))
    assert e.value.code == 1000


def test_random_byte_damage_never_crashes(tmp_path):
    """Seeded random corruption of cells: the adapter refuses or reports, never raises anything else."""
    src = next(f for f in folders() if "20261001_20261001_PRC_LMP_DAM" in f.name)
    text = next(src.glob("*.csv")).read_text()
    rng = random.Random(7)
    for i in range(60):
        b = list(text)
        for _ in range(rng.randrange(1, 6)):
            j = rng.randrange(len(b))
            b[j] = rng.choice([",", "\n", '"', "x", "", "9", "-", ":"])
        try:
            res = run(src.name, tmp_path, lambda _t, s="".join(b): s, tag=f"r{i}")
        except FormatError:
            continue
        for r in res.records:
            assert r.interval_end.utcoffset().total_seconds() == 0
