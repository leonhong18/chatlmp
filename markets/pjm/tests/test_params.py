"""Checks every src/chatlmp_pjm/params/*.csv: columns, citations, dates, confidence, overlaps, key documentation."""

import csv
import re
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PARAMS = ROOT / "src" / "chatlmp_pjm" / "params"
COLUMNS = ["key", "value", "unit", "effective_from", "effective_to", "doc", "version", "section", "url", "confidence", "note"]
CONFIDENCE = {"high", "medium", "low"}
CSV_FILES = sorted(PARAMS.glob("*.csv"))
CITATION_FIELDS = ["doc", "version", "section", "url"]


def load(path):
    with path.open(newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        return reader.fieldnames, list(reader)


def parse_date(text):
    return date.fromisoformat(text)  # ISO only; raises on anything else


def all_rows():
    for path in CSV_FILES:
        _, rows = load(path)
        for i, row in enumerate(rows, start=2):
            yield path, i, row


def test_there_are_param_files():
    assert CSV_FILES, "params/*.csv is empty"


@pytest.mark.parametrize("path", CSV_FILES, ids=lambda p: p.name)
def test_columns_exact_and_in_order(path):
    fields, _ = load(path)
    assert fields == COLUMNS


@pytest.mark.parametrize("path", CSV_FILES, ids=lambda p: p.name)
def test_every_row_is_cited(path):
    _, rows = load(path)
    for i, row in enumerate(rows, start=2):
        for field in CITATION_FIELDS:
            assert (row[field] or "").strip(), f"{path.name}:{i} {row['key']}: empty {field}"
        assert row["url"].startswith("https://"), f"{path.name}:{i} {row['key']}: url must be https"
        assert (row["value"] or "").strip() != "", f"{path.name}:{i} {row['key']}: empty value"
        assert (row["unit"] or "").strip(), f"{path.name}:{i} {row['key']}: empty unit"
        assert row["key"] == row["key"].strip() and re.fullmatch(r"[A-Za-z0-9_.\-]+", row["key"]), f"{path.name}:{i}: bad key {row['key']!r}"


@pytest.mark.parametrize("path", CSV_FILES, ids=lambda p: p.name)
def test_dates_and_confidence_valid(path):
    _, rows = load(path)
    for i, row in enumerate(rows, start=2):
        where = f"{path.name}:{i} {row['key']}"
        start = parse_date(row["effective_from"])
        if row["effective_to"]:
            end = parse_date(row["effective_to"])
            assert end >= start, f"{where}: effective_to before effective_from"
        assert row["confidence"] in CONFIDENCE, f"{where}: confidence {row['confidence']!r}"
        if row["confidence"] == "low":
            assert "open" in row["note"].lower(), f"{where}: low confidence rows must name the open item in the note"


def test_no_overlapping_ranges_per_key():
    by_key = {}
    for path, i, row in all_rows():
        start = parse_date(row["effective_from"])
        end = parse_date(row["effective_to"]) if row["effective_to"] else date.max
        by_key.setdefault(row["key"], []).append((start, end, f"{path.name}:{i}"))
    for key, spans in by_key.items():
        spans.sort()
        for (s1, e1, w1), (s2, e2, w2) in zip(spans, spans[1:]):
            assert s2 > e1, f"{key}: {w1} [{s1}..{e1}] overlaps {w2} [{s2}..{e2}]"


def test_only_the_latest_span_per_key_is_open_ended():
    by_key = {}
    for path, i, row in all_rows():
        by_key.setdefault(row["key"], []).append((parse_date(row["effective_from"]), row["effective_to"]))
    for key, spans in by_key.items():
        spans.sort()
        for _, end in spans[:-1]:
            assert end, f"{key}: an earlier span has no effective_to"


def test_keys_are_unique_across_files():
    seen = {}
    for path, i, row in all_rows():
        seen.setdefault(row["key"], set()).add(path.name)
    for key, files in seen.items():
        assert len(files) == 1, f"{key} appears in several files: {sorted(files)}"


def keys_patterns():
    text = (PARAMS / "KEYS.md").read_text(encoding="utf-8")
    patterns = []
    for match in re.finditer(r"^\|\s*`([^`]+)`", text, flags=re.M):
        raw = match.group(1)
        regex = re.escape(raw)
        regex = re.sub(r"<[a-z_]+>", r"[A-Za-z0-9_\\-]+", regex.replace("\\<", "<").replace("\\>", ">"))
        patterns.append(re.compile(regex))
    return patterns


def test_every_key_is_documented_in_keys_md():
    patterns = keys_patterns()
    assert patterns, "params/KEYS.md has no key rows"
    missing = sorted({row["key"] for _, _, row in all_rows() if not any(p.fullmatch(row["key"]) for p in patterns)})
    assert not missing, f"keys missing from params/KEYS.md: {missing}"


def test_every_documented_key_is_used():
    used = {row["key"] for _, _, row in all_rows()}
    unused = []
    for p in keys_patterns():
        if not any(p.fullmatch(k) for k in used):
            unused.append(p.pattern)
    assert not unused, f"KEYS.md documents keys with no rows: {unused}"


def test_keys_md_names_a_feature_for_every_key():
    text = (PARAMS / "KEYS.md").read_text(encoding="utf-8")
    for line in text.splitlines():
        if re.match(r"^\|\s*`", line):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            assert len(cells) == 4, f"KEYS.md row needs 4 cells (key, meaning, unit, features): {line}"
            assert re.search(r"F\d+|none", cells[3]), f"KEYS.md row names no feature: {line}"


def test_no_private_paths_or_internal_names_in_tracked_text():
    """Home-folder paths always; any other word from the list kept outside the repository (`private_words.py`)."""
    from private_words import leaks

    for path in list(PARAMS.glob("*")) + sorted((ROOT / "src").rglob("*.py")) + [ROOT / "AGENTS.md", ROOT / "docs" / "sources.md"]:
        if not path.exists():
            continue
        assert not leaks(path.read_text(encoding="utf-8")), f"{path.name} contains {leaks(path.read_text(encoding='utf-8'))}"


# ---- document-date rows must say so -------------------------------------------------------------------------------------
# A row whose effective_from equals the revision or page stamp of the document it cites records "known true as of that
# date", not the start of the rule. Its note must say so, or a lookup for an earlier interval reads a start that was never
# established. Rows dated by a file's own as-of day or by an event are not stamp rows and the check leaves them alone
# (the stamp pattern is "Rev N, eff <date>" and "page eff <date>").
STAMP = re.compile(r"(?:Rev \d+, eff|page eff) (\d{4}-\d{2}-\d{2})")
DISCLOSURE = re.compile(r"start of (?:this )?(?:rule|list) not established|known true as of", re.IGNORECASE)

# The rows where effective_from equals the stamp and the note carries no disclosure, each with the reason the stamp IS the
# start. Keep this short: a stale entry fails the test below, and an undisclosed stamp row that is not listed fails the check.
STAMP_IS_THE_START = {
    "milestone.pjm_miso_cts_live|2017-10-03": (
        "the JOA page stamp 2017-10-03 (ER17-934-001) is the CTS go-live: IMM 2025 s.9 gives the same date as the implementation"),
}


def undisclosed_stamp_rows(rows):
    """`key|effective_from` of every row whose effective_from is its document's stamp and whose note does not say so."""
    found = []
    for row in rows:
        if row["effective_from"] in STAMP.findall(row["version"]) and not DISCLOSURE.search(row["note"]):
            found.append(f"{row['key']}|{row['effective_from']}")
    return found


def test_a_row_dated_by_the_document_stamp_discloses_it():
    rows = [row for _, _, row in all_rows()]
    undisclosed = set(undisclosed_stamp_rows(rows))
    assert not undisclosed - set(STAMP_IS_THE_START), (
        "effective_from equals the cited document's stamp but the note does not say the start is not established "
        f"(add 'Start of rule not established ... known true as of that date'): {sorted(undisclosed - set(STAMP_IS_THE_START))}")
    assert not set(STAMP_IS_THE_START) - undisclosed, (
        f"stale entries in STAMP_IS_THE_START (the row is gone, changed, or now carries a disclosure): "
        f"{sorted(set(STAMP_IS_THE_START) - undisclosed)}")


def test_the_stamp_check_catches_an_undisclosed_row():
    row = {"key": "x.y", "effective_from": "2026-07-28", "version": "Rev 137, eff 2026-07-28", "note": "Value read."}
    assert undisclosed_stamp_rows([row]) == ["x.y|2026-07-28"]
    assert undisclosed_stamp_rows([dict(row, note="Start of rule not established; effective_from is the date of the version.")]) == []
    assert undisclosed_stamp_rows([dict(row, note="Known true as of the stamp.")]) == []
    assert undisclosed_stamp_rows([dict(row, version="page eff 2023-06-01, ER23-1431-000; read 2026-11-07")]) == []
    assert undisclosed_stamp_rows([dict(row, version="page eff 2026-07-28, ER26-1-000; read 2026-11-07")]) == ["x.y|2026-07-28"]


def test_table_corrections_stay_applied():
    t = {(row["key"], row["effective_from"]): row for _, _, row in all_rows()}
    assert t[("offer.cost_based_price_setting_limit", "2015-12-14")]["value"] == "2000"
    assert t[("offer.market_offer_cap_when_cost_above_price_setting_limit", "2015-12-14")]["value"] == "2000"
    assert t[("loss.reference_weights_da", "2007-06-01")]["value"] == "day_ahead_firm_load"
    assert "2022-11-11" in t[("tcpf.da_dispatch_cut_to_2000_posted", "2022-11-12")]["section"]
    assert not [k for k, _ in t if k == "mitigation.forward_use_only"], "a modelling choice is code (rules/tps.py), not a market row"
