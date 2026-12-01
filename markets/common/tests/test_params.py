"""The parameter registry: the CSV format, the validator, lookup at boundaries and by interval, the diff and
the command line."""
from __future__ import annotations

import csv
import io
import json
from datetime import date, datetime, timezone

import pytest

from chatlmp_markets.params import COLUMNS, MissingParam, ParamError, load, parse_value, validate
from chatlmp_markets.params.__main__ import main
from chatlmp_markets.timeline import EPT, EST

HEADER = ",".join(COLUMNS)


def write(tmp_path, name, *rows, header=HEADER):
    p = tmp_path / name
    p.write_text("\n".join([header, *rows]) + "\n", encoding="utf-8")
    return p


def row(key, value, frm, to="", doc="Manual 11", version="rev 130 (2026-06-01)", section="§4.2", url="",
        conf="high", note="", unit="$/MWh"):
    buf = io.StringIO()
    csv.writer(buf, lineterminator="").writerow([key, value, unit, frm, to, doc, version, section, url, conf, note])
    return buf.getvalue()


@pytest.fixture
def tables(tmp_path):
    write(tmp_path, "caps.csv",
          row("caps.energy_offer.max", "1000", "2020-01-01"),
          row("caps.virtual.max", "2000", "2020-01-01", url="https://example.org/oa"))
    write(tmp_path, "reserves.csv",
          row("reserves.sync.requirement_pct", "130", "2023-05-19", "2026-01-08", unit="%"),
          row("reserves.sync.requirement_pct", "120", "2026-01-09", unit="%", conf="medium",
              note="verified, IMM 2026 Q2"),
          row("reserves.curve.steps", "[850, 300]", "2025-01-01"))
    return tmp_path


def test_load_a_directory(tables):
    t = load(tables, "pjm")
    assert len(t) == 5 and t.warnings == ()
    p = t.at("reserves.sync.requirement_pct", date(2026, 1, 9))
    assert (p.value, p.unit, p.confidence, p.note) == (120, "%", "medium", "verified, IMM 2026 Q2")
    assert p.cite.doc == "Manual 11" and p.cite.url is None
    assert t.value("caps.virtual.max", date(2026, 1, 1)) == 2000
    assert t.value("reserves.curve.steps", date(2026, 1, 1)) == (850, 300)  # frozen: a list becomes a tuple


def test_lookup_at_effective_date_boundaries(tables):
    t = load(tables, "pjm")
    k = "reserves.sync.requirement_pct"
    assert t.value(k, date(2023, 5, 19)) == 130
    assert t.value(k, date(2026, 1, 8)) == 130
    assert t.value(k, date(2026, 1, 9)) == 120
    assert t.value(k, date(2099, 1, 1)) == 120
    with pytest.raises(MissingParam, match="no value on 2023-05-18"):
        t.at(k, date(2023, 5, 18))
    with pytest.raises(MissingParam, match="has no parameter 'nope'"):
        t.at("nope", date(2023, 5, 18))
    assert t.value("nope", date(2023, 5, 18), None) is None
    with pytest.raises(TypeError, match="at_interval"):
        t.at(k, datetime(2026, 1, 9))


def test_lookup_by_interval_uses_the_operating_day(tables):
    t = load(tables, "pjm")
    k = "reserves.sync.requirement_pct"
    # the hour ending 00:00 EST on 2026-01-09 is HE24 of 2026-01-08: the old value
    end = datetime(2026, 1, 9, 5, tzinfo=timezone.utc)
    assert t.at_interval(k, end, EPT).value == 130
    assert t.at_interval(k, end.replace(hour=6), EPT).value == 120
    # a market on EST all year sees the same day boundary in July as in January
    assert t.at_interval(k, datetime(2026, 7, 9, 5, tzinfo=timezone.utc), EST).value == 120


def test_snapshot_and_diff(tables):
    t = load(tables, "pjm")
    assert set(t.snapshot(date(2024, 1, 1), "reserves.")) == {"reserves.sync.requirement_pct"}
    assert set(t.snapshot(date(2025, 1, 1), "reserves.")) == {"reserves.sync.requirement_pct",
                                                              "reserves.curve.steps"}
    ch = t.diff(date(2024, 1, 1), date(2026, 2, 1))
    assert [(c.key, c.kind) for c in ch] == [("reserves.curve.steps", "added"),
                                              ("reserves.sync.requirement_pct", "changed")]
    assert ch[1].before.value == 130 and ch[1].after.value == 120
    assert t.diff(date(2026, 2, 1), date(2024, 1, 1))[0].kind == "removed"
    assert t.diff(date(2024, 1, 1), date(2024, 6, 1)) == []


def test_recited_rows(tmp_path):
    write(tmp_path, "a.csv", row("k", "5", "2020-01-01", "2020-12-31", version="v1"),
          row("k", "5", "2021-01-01", version="v2"))
    ch = load(tmp_path, "m").diff(date(2020, 6, 1), date(2021, 6, 1))
    assert [(c.kind, c.before.cite.version, c.after.cite.version) for c in ch] == [("recited", "v1", "v2")]


@pytest.mark.parametrize("text, value", [("1000", 1000), ("-500", -500), ("0.25", 0.25), ("1e3", 1000.0),
                                         ("TRUE", True), ("false", False), ("[0.25, 0.5, 1]", [0.25, 0.5, 1]),
                                         ('{"a": 1}', {"a": 1}), ("no floor found", "no floor found"), ("", None),
                                         ("OD-7", "OD-7")])
def test_parse_value(text, value):
    v = parse_value(text)
    assert v == value and type(v) is type(value)


def issues_of(tmp_path, *rows, header=HEADER, name="t.csv"):
    write(tmp_path, name, *rows, header=header)
    return [(i.level, i.message) for i in validate(tmp_path, "m")]


@pytest.mark.parametrize("bad, match", [
    (row("", "1", "2020-01-01"), "empty key"),
    (row("a b", "1", "2020-01-01"), "whitespace"),
    (row("k", "1", "01/01/2020"), "not an ISO day"),
    (row("k", "1", "2020-1-1"), "not an ISO day"),
    (row("k", "1", "2020-01-01", "2019-12-31"), "before effective_from"),
    (row("k", "1", "2020-01-01", conf="certain"), "confidence"),
    (row("k", "1", "2020-01-01", doc=""), "doc is empty"),
    (row("k", "1", "2020-01-01", version=""), "version is empty"),
    (row("k", "1", "2020-01-01", section=""), "section is empty"),
    (row("k", "[1, 2", "2020-01-01"), "JSON"),
    ("k,1,$", "fields"),
])
def test_validator_errors(tmp_path, bad, match):
    found = issues_of(tmp_path, bad)
    assert any(level == "error" and match in msg for level, msg in found), found
    with pytest.raises(ParamError):
        load(tmp_path, "m")


@pytest.mark.parametrize("rows, match", [
    ((row("k", "", "2020-01-01"),), "empty value"),
    ((row("k", "$1,000", "2020-01-01"),), "thousands separators"),
    ((row("k", "-$500", "2020-01-01"),), "currency signs"),
    ((row("k", "1", "2020-01-01", url="example.org"),), "not http"),
    ((row("k", "1", "2020-01-01", "2020-01-31"), row("k", "2", "2020-03-01")), "a gap"),
    ((row("k", "1", "2020-01-01", "2020-01-31", unit="MW"), row("k", "2", "2020-02-01", unit="%")),
     "different units"),
])
def test_validator_warnings(tmp_path, rows, match):
    found = issues_of(tmp_path, *rows)
    assert any(level == "warning" and match in msg for level, msg in found), found
    assert not any(level == "error" for level, _ in found)
    load(tmp_path, "m")  # warnings do not refuse


def test_header_must_be_exact_and_ordered(tmp_path):
    cols = list(COLUMNS)
    cols[1], cols[2] = cols[2], cols[1]
    assert any("header must be exactly" in m for _, m in issues_of(tmp_path, header=",".join(cols)))
    assert any("extra columns ignored" in m for _, m in issues_of(tmp_path, row("k", "1", "2020-01-01") + ",x",
                                                                   header=HEADER + ",extra", name="t.csv"))


def test_bom_and_crlf_are_accepted(tmp_path):
    (tmp_path / "x.csv").write_bytes(("﻿" + HEADER + "\r\n" + row("k", "1", "2020-01-01") + "\r\n").encode())
    assert load(tmp_path, "m").value("k", date(2021, 1, 1)) == 1


def test_overlap_across_files_names_both(tmp_path):
    write(tmp_path, "a.csv", row("k", "1", "2020-01-01", "2020-12-31"))
    write(tmp_path, "b.csv", row("k", "2", "2020-06-01"))
    with pytest.raises(ParamError) as e:
        load(tmp_path, "m")
    msg = str(e.value)
    assert "b.csv:2" in msg and "a.csv:2" in msg


def test_an_empty_directory_is_an_error(tmp_path):
    assert validate(tmp_path)[0].message == "no parameter CSV files found"


def test_command_line(tables, capsys):
    assert main(["validate", str(tables)]) == 0
    assert "0 error(s), 0 warning(s)" in capsys.readouterr().out
    assert main(["--json", "at", str(tables), "2026-01-09", "--prefix", "reserves.sync"]) == 0
    got = json.loads(capsys.readouterr().out)
    assert got["reserves.sync.requirement_pct"]["value"] == 120
    assert main(["diff", str(tables), "2025-12-01", "2026-02-01"]) == 0
    assert "changed  reserves.sync.requirement_pct: 130 -> 120" in capsys.readouterr().out
    write(tables, "bad.csv", row("k", "1", "2020-01-01", conf="sure"))
    assert main(["validate", str(tables)]) == 1
    assert main(["at", str(tables), "2026-01-09"]) == 1
