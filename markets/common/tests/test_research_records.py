"""The research-record framework: every rule on synthetic element files and the refusals."""
from __future__ import annotations

import csv
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from chatlmp_markets import research as rs

BASE = dict(record_id="r1", element_type="line", from_station="A", to_station="B", kv="345", circuit_id="L1",
            length_mi="10", rating_normal_mva="900", rating_basis="stated rating", status="existing",
            source_kind="other", source_url="https://example.invalid/doc.pdf", source_title="A filing", quote="",
            confidence="high")
RULES = rs.RecordRules(market="toy", excluded={"held-1": "held by the collection rules"},
                       restricted=("restricted-doc.pdf", "99999_1"), echo=r"constraint limit|shadow.price",
                       floor_mva=(1792.0,), floor_amps=(2000.0,),
                       rank=(rs.RankRule(rank=3, label="nameplate", kinds=("ferc_form1",), element_types=("transformer",)),
                             rs.RankRule(rank=4, label="study", basis=r"planning.case"),
                             rs.RankRule(rank=1, label="filing", kinds=("ccn",), statuses=("existing",),
                                         confidences=("high",)),
                             rs.RankRule(rank=2, label="filing, built", kinds=("ccn",), statuses=("existing", "unknown"))))


def row(**kw) -> dict:
    return {**BASE, **kw}


def write(root: Path, name: str, rows: list[dict], columns=None) -> Path:
    d = root / name / "extract"
    d.mkdir(parents=True, exist_ok=True)
    cols = columns or rs.COLUMNS
    with open(d / "elements.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(cols)
        for r in rows:
            w.writerow([r.get(c, "") for c in cols])
    return root / name


def one(tmp_path, rules=RULES, **kw):
    df = rs.load_records([write(tmp_path, "ds", [row(**kw)])], rules)
    assert len(df) == 1
    return df.iloc[0]


def test_a_plain_row_is_applied(tmp_path):
    r = one(tmp_path)
    assert r.applied and r.skip == "" and not r.floor and not r.minimum and r.kv_hi == 345.0


def barred(tmp_path, rules=RULES, **kw):
    """The frame of one barred row: it must be absent, counted by its reason (the core's rule: a barred row never
    leaves the reader, so no caller sees its names, codes or quotes)."""
    df = rs.load_records([write(tmp_path, "ds", [row(**kw)])], rules)
    assert df.empty, df
    return df.attrs["barred"]


@pytest.mark.parametrize("rid", ["held-1", "HELD-1", "held-01", "Held-001"])
def test_excluded_rows_are_dropped_and_only_counted(tmp_path, rid):
    """An excluded id is matched whatever its case or zero padding; the row is dropped, its count kept (it used to come
    back flagged `excluded: <reason>`, which every caller that ignored the flag still read)."""
    assert barred(tmp_path, record_id=rid) == {"ds": {"excluded": 1}}
    df = rs.read_elements(write(tmp_path, "ds2", [row(record_id=rid), row(record_id="kept")]) / "extract" / "elements.csv",
                          RULES)
    assert list(df.record_id) == ["kept"] and df.attrs["barred"] == {"excluded": 1}


@pytest.mark.parametrize("field", ["source_url", "source_locator", "source_title"])
def test_a_restricted_source_is_never_re_admitted(tmp_path, field):
    other = "see restricted-doc.pdf" if field != "source_url" else "https://x.invalid/restricted-doc.pdf"
    assert barred(tmp_path, **{field: other}) == {"ds": {"restricted": 1}}


def test_a_restricted_source_in_a_later_dataset_is_not_a_way_back_in(tmp_path):
    a = write(tmp_path, "a", [row(record_id="a1")])
    b = write(tmp_path, "b", [row(record_id="b1", source_locator="99999_1")])
    df = rs.load_records([a, b], RULES).set_index("record_id")
    assert df.loc["a1"].applied and "b1" not in df.index and df.attrs["barred"] == {"b": {"restricted": 1}}


def test_a_restricted_token_in_a_column_outside_the_format_is_caught(tmp_path):
    """The token is looked for in every column of the file as written, so a row whose free text spilled into
    a column the format does not have (an unquoted comma) is still barred."""
    d = tmp_path / "ds" / "extract"
    d.mkdir(parents=True)
    with open(d / "elements.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow([*rs.COLUMNS, "spill"])
        w.writerow([*[row(record_id="sp").get(c, "") for c in rs.COLUMNS], "from RESTRICTED-DOC.pdf"])
    df = rs.load_records([tmp_path / "ds"], RULES)
    assert df.empty and df.attrs["barred"] == {"ds": {"restricted": 1}}


def test_a_later_datasets_requote_of_a_barred_row_is_barred_too(tmp_path):
    """A re-quoting source kind's row in a later dataset that quotes the same element as a barred row (same
    circuit, kV and length) carries the barred row's values, so it is barred with it, whatever its own id; a re-quote
    of a kept row is a duplicate, as before."""
    a = write(tmp_path, "a", [row(record_id="held-1", source_kind="ferc_form1", circuit_id="77", kv="138", length_mi="4.2"),
                              row(record_id="ok", source_kind="ferc_form1", circuit_id="78", kv="138", length_mi="5")])
    b = write(tmp_path, "b", [row(record_id="b1", source_kind="ferc_form1", circuit_id="77", kv="138", length_mi="4.20"),
                              row(record_id="b2", source_kind="ferc_form1", circuit_id="78", kv="138", length_mi="5")])
    df = rs.load_records([a, b], RULES).set_index("record_id")
    assert sorted(df.index) == ["b2", "ok"] and df.loc["b2"].dup_of == "ok"
    assert df.attrs["barred"] == {"a": {"excluded": 1}, "b": {"excluded": 1}}


def test_a_barred_transformer_requote_still_takes_the_unit_it_requotes(tmp_path):
    """Transformer re-quotes pair one for one in file order (a station's equal units are separate
    rows). Dataset a has one unit; dataset b quotes it twice, its first row from a restricted document. The barred row
    is b's re-quote of a's unit, so b's second row is a second unit, applied with no `dup_of` (the core's reader pairs
    over every row before it drops the barred ones; dropping first made b2 a duplicate of a1)."""
    unit = dict(element_type="transformer", source_kind="ferc_form1", kv="345/138", xfmr_mva="600", quote="SUB A | x",
                circuit_id="")
    a = write(tmp_path, "a", [row(record_id="a1", **unit)])
    b = write(tmp_path, "b", [row(record_id="b1", **unit, source_locator="restricted-doc.pdf"), row(record_id="b2", **unit)])
    df = rs.load_records([a, b], RULES).set_index("record_id")
    assert sorted(df.index) == ["a1", "b2"] and df.loc["b2"].dup_of == "" and df.loc["b2"].applied
    assert df.attrs["barred"] == {"b": {"restricted": 1}}


@pytest.mark.parametrize("status,applied", [("existing", True), ("unknown", True), ("", True), ("planned", False),
                                            ("Under Construction", False), ("retired", False)])
def test_only_the_network_shown_is_applied(tmp_path, status, applied):
    r = one(tmp_path, status=status)
    assert r.applied == applied
    if not applied:
        assert r.skip == f"status {status.lower()}"


@pytest.mark.parametrize("field", ["rating_basis", "source_url", "source_title"])
def test_echoes_of_the_markets_reports_are_skipped(tmp_path, field):
    r = one(tmp_path, **{field: "the shadow-price report"})
    assert not r.applied and r.skip == rs.records.ECHO_REASON


def test_echo_needs_a_market_pattern(tmp_path):
    rules = rs.RecordRules(market="toy", excluded={}, restricted=(), echo=None)
    r = one(tmp_path, rules=rules, rating_basis="the shadow-price report")
    assert r.applied


def test_derived_ratings_are_skipped(tmp_path):
    r = one(tmp_path, rating_basis="DERIVED from conductor, not a stated rating")
    assert not r.applied and r.skip.startswith("derived:")
    assert one(tmp_path, rating_basis="DERIVED", rating_normal_mva="", rating_emergency_mva="", rating_amps="").applied


def test_a_stated_minimum_is_a_lower_bound_on_an_existing_element(tmp_path):
    r = one(tmp_path, rating_basis="at least 900 MVA")
    assert r.applied and r.minimum
    r = one(tmp_path, rating_basis="unknown", quote="a capacity of no less than 900 MVA")
    assert r.applied and r.minimum
    r = one(tmp_path, status="unknown", rating_basis="minimum 900 MVA")
    assert not r.applied and r.skip.startswith("minimum:") and r.minimum
    r = one(tmp_path, rating_basis="stated rating", quote="at least 900 MVA in the same filing")
    assert r.applied and not r.minimum


def test_requoted_lines_are_deduplicated_across_datasets(tmp_path):
    a = write(tmp_path, "a", [row(record_id="a1", source_kind="ferc_form1", circuit_id="L1", kv="345", length_mi="10.004")])
    b = write(tmp_path, "b", [row(record_id="b1", source_kind="ferc_form1", circuit_id="l1", kv="345", length_mi="10.00"),
                              row(record_id="b2", source_kind="ferc_form1", circuit_id="L2", kv="345", length_mi="10")])
    df = rs.load_records([a, b], RULES).set_index("record_id")
    assert df.loc["a1"].applied and df.loc["b1"].dup_of == "a1" and not df.loc["b1"].applied
    assert df.loc["b1"].skip == "duplicate: re-quotes a1"
    assert df.loc["b2"].applied


def test_requoted_transformers_match_one_for_one(tmp_path):
    t = dict(element_type="transformer", source_kind="ferc_form1", kv="345/138", xfmr_mva="600", rating_normal_mva="",
             quote="STATION A | bank", circuit_id="")
    a = write(tmp_path, "a", [row(record_id="a1", **t), row(record_id="a2", **t)])
    b = write(tmp_path, "b", [row(record_id="b1", **t), row(record_id="b2", **t), row(record_id="b3", **t)])
    df = rs.load_records([a, b], RULES).set_index("record_id")
    assert df.loc["b1"].dup_of == "a1" and df.loc["b2"].dup_of == "a2" and df.loc["b3"].dup_of == ""
    assert df.loc["a1"].applied and df.loc["b3"].applied


def test_within_one_dataset_rows_are_not_compared(tmp_path):
    df = rs.load_records([write(tmp_path, "a", [row(record_id="a1", source_kind="ferc_form1"),
                                                row(record_id="a2", source_kind="ferc_form1")])], RULES).set_index("record_id")
    assert df.loc["a2"].dup_of == "" and df.loc["a2"].applied


def test_requoting_is_only_for_the_rules_kinds(tmp_path):
    a = write(tmp_path, "a", [row(record_id="a1", source_kind="other")])
    b = write(tmp_path, "b", [row(record_id="b1", source_kind="other")])
    assert rs.load_records([a, b], RULES).set_index("record_id").loc["b1"].applied


def test_malformed_rows_are_skipped(tmp_path):
    r = one(tmp_path, confidence="see the appendix, table 3")
    assert not r.applied and r.skip.startswith("malformed:")
    assert one(tmp_path, confidence="MEDIUM").applied and one(tmp_path, confidence="").applied


def test_round_design_floors_are_flagged_and_applied(tmp_path):
    r = one(tmp_path, rating_normal_mva="1,792")
    assert r.applied and r.floor and r.rating_normal_mva == 1792.0
    r = one(tmp_path, rating_normal_mva="", rating_emergency_mva="1791.6")
    assert r.floor
    r = one(tmp_path, rating_normal_mva="", rating_amps="2000")
    assert r.floor
    assert not one(tmp_path, rating_normal_mva="1800").floor
    empty = rs.RecordRules(market="toy", excluded={}, restricted=())
    assert not one(tmp_path, rules=empty, rating_normal_mva="1792").floor


def test_the_rules_are_ordered(tmp_path):
    # an excluded malformed row is counted excluded; a restricted planned row is counted restricted; a malformed
    # planned row says malformed
    assert barred(tmp_path / "a", record_id="held-1", confidence="x y") == {"ds": {"excluded": 1}}
    assert barred(tmp_path / "b", status="planned", source_url="restricted-doc.pdf") == {"ds": {"restricted": 1}}
    assert one(tmp_path / "c", status="planned", confidence="x y").skip.startswith("malformed")


def test_only_a_datasets_extract_is_read(tmp_path):
    ok = write(tmp_path, "ds", [row()]) / "extract" / "elements.csv"
    assert len(rs.read_elements(ok, RULES)) == 1
    for bad in [tmp_path / "ds" / "extract" / "sources.csv", tmp_path / "ds" / "elements.csv",
                tmp_path / "ds" / "other" / "elements.csv", Path("elements.csv")]:
        with pytest.raises(PermissionError, match="extract/elements.csv"):
            rs.read_elements(bad, RULES)


def test_a_symlink_named_as_the_extract_is_judged_by_its_target(tmp_path):
    held = tmp_path / "held" / "confidential.csv"
    held.parent.mkdir()
    held.write_text("record_id\nsecret\n")
    d = tmp_path / "ds" / "extract"
    d.mkdir(parents=True)
    (d / "elements.csv").symlink_to(held)
    with pytest.raises(PermissionError):
        rs.read_elements(d / "elements.csv", RULES)


def test_load_records_reads_only_extracts(tmp_path):
    d = tmp_path / "ds"
    (d / "extract").mkdir(parents=True)
    (d / "extract" / "elements.csv").write_text("record_id\nr1\n")
    (d / "held.csv").write_text("record_id\nsecret\n")
    assert list(rs.load_records([d], RULES).record_id) == ["r1"]


def test_a_partial_tail_is_tolerated(tmp_path):
    p = write(tmp_path, "ds", [row(record_id="a"), row(record_id="b")]) / "extract" / "elements.csv"
    text = p.read_text()
    p.write_text(text + "c,line,unfinished")  # a short final row
    assert list(rs.read_elements(p, RULES).record_id) == ["a", "b"]
    p.write_text(text + 'd,line,"an unterminated quote')  # a final row the writer has not closed
    assert list(rs.read_elements(p, RULES).record_id) == ["a", "b"]


def test_missing_columns_and_empty_files(tmp_path):
    p = write(tmp_path, "ds", [row(record_id="x", kv="138")], columns=["record_id", "kv", "element_type"])
    df = rs.read_elements(p / "extract" / "elements.csv", RULES)
    assert list(df.columns) == rs.COLUMNS and df.iloc[0].status == "" and np.isnan(df.iloc[0].length_mi)
    (tmp_path / "e" / "extract").mkdir(parents=True)
    (tmp_path / "e" / "extract" / "elements.csv").write_text("")
    assert rs.read_elements(tmp_path / "e" / "extract" / "elements.csv", RULES).empty


def test_blank_ids_are_dropped_and_the_last_copy_wins(tmp_path):
    df = rs.read_elements(write(tmp_path, "ds", [row(record_id=""), row(record_id="x", kv="138"), row(record_id="x", kv="345")])
                          / "extract" / "elements.csv", RULES)
    assert list(df.record_id) == ["x"] and df.iloc[0].kv == "345"


def test_no_datasets_is_an_empty_typed_frame():
    df = rs.load_records([], RULES)
    assert df.empty and df.applied.dtype == bool and df.kv_hi.dtype == float and "skip" in df.columns


def test_dataset_dirs_are_in_precedence_order(tmp_path):
    a, b = write(tmp_path, "a", [row()]), write(tmp_path, "b", [row()])
    (tmp_path / "c").mkdir()  # no extract: not found
    extra = write(tmp_path, "z", [row()])
    assert rs.dataset_dirs(tmp_path, ["b", "a", "c"], extra=[extra]) == [extra, b, a]
    assert rs.dataset_dirs(None, ["a"]) == []


def test_rules_must_be_stated():
    with pytest.raises(TypeError):
        rs.RecordRules(market="toy", restricted=())
    with pytest.raises(TypeError):
        rs.RecordRules(market="toy", excluded={})
    with pytest.raises(ValueError, match="non-empty"):
        rs.RecordRules(market="toy", excluded={}, restricted=("",))
    with pytest.raises(ValueError, match="reason"):
        rs.RecordRules(market="toy", excluded={"a": " "}, restricted=())


def test_kv_levels():
    assert rs.kv_levels("345") == (345.0,) and rs.kv_levels("345/138kV") == (345.0, 138.0) and rs.kv_levels("n/a") == ()


def _r(**kw):
    return pd.Series({"rating_normal_mva": np.nan, "rating_emergency_mva": np.nan, "rating_amps": np.nan, "rating_basis": "",
                      "kv_hi": 345.0, "circuits": np.nan, **kw})


def test_filed_mva():
    assert rs.filed_mva(_r(rating_normal_mva=900.0))[0] == 900.0
    n, e, _ = rs.filed_mva(_r(rating_amps=2000.0))
    assert abs(n - np.sqrt(3) * 345 * 2) < 1e-9 and e is None
    n, e, _ = rs.filed_mva(_r(rating_amps=2000.0, rating_basis="2-hour emergency"))
    assert n is None and e is not None
    n, _, _ = rs.filed_mva(_r(rating_normal_mva=1000.0, rating_basis="total of both circuits"))
    assert n == 500.0
    n, _, basis = rs.filed_mva(_r(rating_normal_mva=900.0, rating_basis="combined capacity", circuits=3.0))
    assert n == 300.0 and "over 3 circuits" in basis


def test_filed_rank_follows_the_markets_rules():
    def rec(**kw):
        return pd.Series({"source_kind": "x", "element_type": "line", "status": "existing", "confidence": "high",
                          "rating_basis": "", **kw})

    assert rs.filed_rank(rec(source_kind="ferc_form1", element_type="transformer"), RULES) == (3, "nameplate")
    assert rs.filed_rank(rec(source_kind="ccn", rating_basis="planning-case rate"), RULES) == (4, "study")
    assert rs.filed_rank(rec(source_kind="ccn"), RULES) == (1, "filing")
    assert rs.filed_rank(rec(source_kind="ccn", confidence="low"), RULES) == (2, "filing, built")
    assert rs.filed_rank(rec(source_kind="other"), RULES) == (4, "other document")


def test_xfmr_pair():
    cls = {345000.0: 345.0, 138000.0: 138.0, 69300.0: 69.0}
    kv_class = lambda v: cls.get(v)  # noqa: E731
    assert rs.xfmr_pair("345/138/12", kv_class) == (345.0, 138.0)
    assert rs.xfmr_pair("345/345", kv_class) is None and rs.xfmr_pair("345", kv_class) is None
    assert rs.xfmr_pair("345/99", kv_class) is None
