"""Checks every params/*.csv: columns, citations, dates, confidence, overlaps, key docs."""
from __future__ import annotations

import csv
import re
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PARAMS = ROOT / "src" / "chatlmp_ieso" / "params"
COLUMNS = ["key", "value", "unit", "effective_from", "effective_to", "doc", "version",
           "section", "url", "confidence", "note"]
CONFIDENCE = {"high", "medium", "low"}
# Units whose values are not plain numbers.
NON_NUMERIC_UNITS = {"text", "list", "bool", "date", "dates", "time", "EPT", "EST"}
CSV_FILES = sorted(PARAMS.glob("*.csv"))


def read(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def parse_date(s: str) -> date:
    return date.fromisoformat(s)


def all_rows() -> list[tuple[str, int, dict[str, str]]]:
    out = []
    for p in CSV_FILES:
        for i, r in enumerate(read(p), start=2):
            out.append((p.name, i, r))
    return out


def test_there_are_csv_files():
    assert CSV_FILES, "no params/*.csv found"


@pytest.mark.parametrize("path", CSV_FILES, ids=lambda p: p.name)
def test_columns_in_order_and_the_iesos_notice_in_the_header(path):
    """Every table restates IESO documents, so its header carries IESO's notice as a last cell (the shared reader keeps
    it as the table's notice, `ParamTable.notices`), never as a column of the rows."""
    from chatlmp_ieso.reports import ATTRIBUTION

    with path.open(newline="", encoding="utf-8") as fh:
        header = next(csv.reader(fh))
    assert header[: len(COLUMNS)] == COLUMNS
    assert header[len(COLUMNS):] == [f"notice: {ATTRIBUTION}"], path.name


def test_the_shared_reader_keeps_the_notice_and_names_no_absolute_path(capsys):
    """The shared reader takes the header's notice as the tables' notice, not as an ignored column: loading them warns
    of nothing about it, no warning names a path the reader made absolute, and the parameter script prints the notice
    with the rows it shows (first in text, as each row's `notice` in JSON)."""
    import json

    from chatlmp_markets.params import load
    from chatlmp_markets.params.__main__ import main

    from chatlmp_ieso.reports import ATTRIBUTION

    table = load(PARAMS, "ieso")
    assert table.notices == (ATTRIBUTION,)
    assert not [w for w in table.warnings if "extra columns" in w.message], table.warnings
    assert not [w for w in table.warnings if str(PARAMS) in str(w) or w.path.startswith("/")], table.warnings
    assert main(["at", str(PARAMS), "2026-11-30", "--prefix", "data_terms."]) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0] == f"notice: {ATTRIBUTION}" and "data_terms.attribution_notice" in out
    assert main(["--json", "at", str(PARAMS), "2026-11-30", "--prefix", "data_terms."]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert rows and all(r["notice"] == ATTRIBUTION for r in rows.values())


def test_the_key_list_and_the_source_list_carry_the_notice_and_the_licence_line():
    from chatlmp_ieso.reports import ATTRIBUTION

    for path in (PARAMS / "KEYS.md", ROOT / "docs" / "sources.md", ROOT / "NOTICE"):
        text = " ".join(path.read_text(encoding="utf-8").replace(">", " ").split())
        assert ATTRIBUTION in text and "non-sublicensable" in text and "Apache" in text, path.name


def test_every_row_is_cited_and_complete():
    for name, line, r in all_rows():
        where = f"{name}:{line} {r['key']}"
        for col in ("key", "value", "unit", "effective_from", "doc", "version", "section", "url", "confidence"):
            assert r[col].strip(), f"{where}: empty {col}"
        assert r["url"].startswith("https://"), f"{where}: url must be https"
        assert re.fullmatch(r"[a-z0-9_.\-]+(\.[A-Za-z0-9_+\-]+)*", r["key"]) or re.fullmatch(r"[A-Za-z0-9_.+\-]+", r["key"]), f"{where}: odd key"


def test_confidence_values():
    for name, line, r in all_rows():
        assert r["confidence"] in CONFIDENCE, f"{name}:{line} {r['key']}: confidence {r['confidence']!r}"


def test_dates_are_valid_and_ordered():
    for name, line, r in all_rows():
        where = f"{name}:{line} {r['key']}"
        start = parse_date(r["effective_from"])
        if r["effective_to"]:
            assert parse_date(r["effective_to"]) >= start, f"{where}: effective_to before effective_from"


def test_one_row_per_key_and_start():
    seen: dict[tuple[str, str], str] = {}
    for name, line, r in all_rows():
        k = (r["key"], r["effective_from"])
        assert k not in seen, f"{name}:{line} duplicates {seen[k]} for {k}"
        seen[k] = f"{name}:{line}"


def test_no_overlapping_ranges_per_key():
    by_key: dict[str, list[tuple[date, date, str]]] = defaultdict(list)
    for name, line, r in all_rows():
        end = parse_date(r["effective_to"]) if r["effective_to"] else date.max
        by_key[r["key"]].append((parse_date(r["effective_from"]), end, f"{name}:{line}"))
    for key, spans in by_key.items():
        spans.sort()
        for (s1, e1, w1), (s2, e2, w2) in zip(spans, spans[1:]):
            assert e1 < s2, f"{key}: {w1} ({s1}..{e1}) overlaps {w2} ({s2}..{e2})"


def test_a_key_lives_in_one_file():
    where: dict[str, str] = {}
    for name, _, r in all_rows():
        assert where.setdefault(r["key"], name) == name, f"{r['key']} appears in {where[r['key']]} and {name}"


def test_numeric_units_hold_numbers():
    for name, line, r in all_rows():
        if r["unit"] in NON_NUMERIC_UNITS or r["value"] == "unknown":
            continue
        try:
            float(r["value"])
        except ValueError:
            pytest.fail(f"{name}:{line} {r['key']}: unit {r['unit']!r} needs a number, got {r['value']!r}")


def test_open_items_are_low_confidence_and_named():
    for name, line, r in all_rows():
        where = f"{name}:{line} {r['key']}"
        if r["value"] == "unknown":
            assert r["confidence"] == "low", f"{where}: unknown must be low confidence"
        if r["confidence"] == "low":
            assert "open:" in r["note"], f"{where}: low-confidence rows must name the open item ('open: ...')"
        if "open:" in r["note"]:
            assert r["confidence"] != "high", f"{where}: an open item cannot be high confidence"


def test_keys_md_lists_every_key_exactly():
    text = (PARAMS / "KEYS.md").read_text(encoding="utf-8")
    listed = set(re.findall(r"^\| `([^`]+)` \|", text, flags=re.M))
    in_csv = {r["key"] for _, _, r in all_rows()}
    assert in_csv - listed == set(), f"keys missing from KEYS.md: {sorted(in_csv - listed)}"
    assert listed - in_csv == set(), f"KEYS.md lists keys no CSV has: {sorted(listed - in_csv)}"


def test_sources_doc_covers_every_cited_document():
    text = (ROOT / "docs" / "sources.md").read_text(encoding="utf-8")
    urls = {r["url"] for _, _, r in all_rows()}
    missing = sorted(u for u in urls if u not in text)
    assert not missing, f"docs/sources.md must list these cited urls: {missing}"


# ---- a date that only says when a value was seen ---------------------------------------------

DISCLOSURE = "known true as of"
# Rows whose effective_from equals the cited document's version stamp and that need no disclosure, each with the
# reason. Keep this list explicit: do not widen the check's match instead.
STAMP_EXCEPTIONS = {
    "data_terms.rate_limit_min_seconds": "a chosen policy, not an IESO value or a claim about when anything began; "
                                         "its row is dated by the Terms it stays inside, and its note says so",
}


def version_stamp(version: str) -> date | None:
    """The date a row's `version` carries: its first ISO date ('Issue 3.0, 2026-04-01', 'file for delivery date
    2026-11-06', 'listings captured 2026-11-08'), else the first day of a bare month ('April 2025'); None if neither."""
    m = re.search(r"\d{4}-\d{2}-\d{2}", version)
    if m:
        return date.fromisoformat(m.group(0))
    m = re.fullmatch(r"([A-Z][a-z]+) (\d{4})", version.strip())
    if m:
        try:
            return datetime.strptime(version.strip(), "%B %Y").date()
        except ValueError:
            return None
    return None


def undisclosed_stamp_dates(rows: list[dict[str, str]]) -> list[str]:
    """Keys of rows dated by their document's version stamp whose note does not say 'known true as of'."""
    return [r["key"] for r in rows
            if version_stamp(r["version"]) == parse_date(r["effective_from"])
            and r["key"] not in STAMP_EXCEPTIONS and DISCLOSURE not in r["note"].lower()]


def test_a_date_equal_to_the_version_stamp_says_it_is_only_known_true_as_of():
    rows = [r for _, _, r in all_rows()]
    missing = undisclosed_stamp_dates(rows)
    assert not missing, (f"effective_from equals the cited version stamp, so the note must say the value is "
                         f"'{DISCLOSURE}' that date, not the start of the rule: {missing}")


def test_the_stamp_exceptions_are_real_and_explained():
    by_key = {r["key"]: r for _, _, r in all_rows()}
    for key, reason in STAMP_EXCEPTIONS.items():
        assert key in by_key, f"{key}: an exception for a key no table has"
        r = by_key[key]
        assert version_stamp(r["version"]) == parse_date(r["effective_from"]), f"{key}: no longer matches the check, drop it"
        assert len(reason.split()) >= 8, f"{key}: say why in a sentence"


def test_the_stamp_check_catches_a_row_without_the_disclosure():
    row = {"key": "x.y", "version": "Issue 3.0, 2026-04-01", "effective_from": "2026-04-01", "note": "A value."}
    assert undisclosed_stamp_dates([row]) == ["x.y"]
    assert undisclosed_stamp_dates([{**row, "note": "A value. Known true as of 2026-04-01."}]) == []
    assert undisclosed_stamp_dates([{**row, "effective_from": "2025-05-01"}]) == []  # go-live dates are another matter
    month = {**row, "version": "April 2025", "effective_from": "2025-04-01"}
    assert undisclosed_stamp_dates([month]) == ["x.y"]


# ---- value-level sanity checks that would catch a transcription slip -------------------

def value(key: str, on: str | None = None) -> str:
    rows = [r for _, _, r in all_rows() if r["key"] == key]
    assert rows, key
    if on is None:
        return rows[-1]["value"]
    d = parse_date(on)
    for r in rows:
        end = parse_date(r["effective_to"]) if r["effective_to"] else date.max
        if parse_date(r["effective_from"]) <= d <= end:
            return r["value"]
    raise AssertionError(f"{key} has no value on {on}")


def test_price_bounds_are_sane():
    assert float(value("caps.settlement_floor")) < 0 < float(value("caps.mmcp"))
    assert float(value("caps.offer_floor_energy")) == -float(value("caps.mmcp"))


def test_pricing_penalties_sit_below_scheduling_penalties():
    assert float(value("penalties.pric.tx_security_major")) < float(value("penalties.sched.tx_security"))
    assert float(value("penalties.pric.energy_under")) < float(value("penalties.sched.energy_under"))
    assert float(value("penalties.pric.nisl")) < float(value("penalties.sched.nisl"))
    assert float(value("penalties.pric.intertie_limit")) < float(value("penalties.sched.intertie_limit"))
    assert float(value("penalties.pric.tx_security_minor")) < float(value("penalties.pric.tx_security_major"))


def test_demand_curve_cumulative_prices_are_consistent():
    def p(cls, n, fld):
        return float(value(f"demand_curves.{cls}.lam{n}.{fld}"))
    top30 = p("or_30t", 1, "cum_price")
    for n in (1, 2, 3):
        assert p("or_30t", n, "cum_price") == p("or_30t", n, "price")
        assert p("or_10t", n, "cum_price") == p("or_10t", n, "price") + top30
    top10 = p("or_10t", 1, "cum_price")
    for n in (1, 2):
        assert p("or_10s", n, "cum_price") == p("or_10s", n, "price") + top10
    assert float(value("demand_curves.or.max_cumulative_price")) == p("or_10s", 1, "cum_price")


def test_demand_curve_ranges_are_contiguous():
    for cls, n_lam in (("or_10s", 2), ("or_10t", 3), ("or_30t", 3)):
        prev_to = -1.0
        for n in range(1, n_lam + 1):
            lo = float(value(f"demand_curves.{cls}.lam{n}.mw_from"))
            hi = float(value(f"demand_curves.{cls}.lam{n}.mw_to"))
            assert lo == prev_to + 1 or (n == 1 and lo == 0)
            assert hi > lo
            prev_to = hi


def test_market_design_epochs_do_not_overlap_and_meet_at_go_live():
    assert value("timeline.market_design", "2025-04-30") == "hoep_two_schedule"
    assert value("timeline.market_design", "2025-05-01") == "lmp_single_schedule_dam_pd_rt"


def test_attribution_notice_matches_terms_wording():
    notice = value("data_terms.attribution_notice")
    assert notice == ("Copyright © 2004-2026 Independent Electricity System Operator, all rights reserved. This "
                      "information is subject to the Terms of Use set out in the IESO’s website (www.ieso.ca)")
    assert value("data_terms.attribution_notice", "2026-11-08").startswith("Copyright © 2004-2022 ")


def test_no_value_read_from_a_real_ieso_file_ships_in_the_tables():
    """This build ships no ISO-derived record: published values (pricing locations, intertie zones, limits, prices,
    counts, retention measured from the site's listings) are read from your own files or not given. No row cites a
    public report file or a directory listing: the report format lives in the adapters as constants."""
    gone = ("aggregates.intertie_pricing_locations", "aggregates.pricing_location_count_", "interchange.zones_observed",
            "interchange.limit.", "interchange.zone_limit_stems", "interchange.limit_seasons", "losses.observed_mlf_",
            "network.interface_limit.", "virtual.zonal_limit.", "virtual.energy_lamination_volume_limit",
            "data_terms.retention_days.", "data_terms.file_naming", "data_terms.api_key_required",
            "components.", "losses.reference_location", "aggregates.ozp.location", "interchange.icp_published_")
    keys = {r["key"] for _, _, r in all_rows()}
    assert not [k for k in keys if k.startswith(gone)]
    cited = [r["key"] for _, _, r in all_rows()
             if "public report" in r["doc"].lower() or "listing" in (r["doc"] + r["version"]).lower()
             or "reports-public" in r["url"]]
    assert not cited, cited

