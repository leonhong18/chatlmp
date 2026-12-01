"""Structural checks on every src/chatlmp_miso/params/*.csv file.

The parameter tables are data, so these tests check shape and discipline, not
market truth: required columns in order, every row cited, ISO dates, valid
confidence, no overlapping date ranges for one key, and that KEYS.md covers
every key.
"""

from __future__ import annotations

import csv
import re
from collections import defaultdict
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PARAMS = ROOT / "src" / "chatlmp_miso" / "params"

COLUMNS = [
    "key",
    "value",
    "unit",
    "effective_from",
    "effective_to",
    "doc",
    "version",
    "section",
    "url",
    "confidence",
    "note",
]
CONFIDENCE = {"high", "medium", "low"}
CITED = ("doc", "version", "section", "url")
KEY_RE = re.compile(r"^[a-z0-9_]+(\.[a-z0-9_]+)+$")
# Rows below "high" confidence must say why (an open item or a source limit).
NOTE_REQUIRED_BELOW = {"medium", "low"}

CSV_FILES = sorted(PARAMS.glob("*.csv"))


def _rows(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def _iso(text: str) -> date:
    return date.fromisoformat(text)  # raises ValueError on anything but YYYY-MM-DD


def test_there_are_param_files() -> None:
    assert CSV_FILES, "params/ has no CSV files"


@pytest.mark.parametrize("path", CSV_FILES, ids=lambda p: p.name)
def test_columns_exact_and_in_order(path: Path) -> None:
    with path.open(newline="", encoding="utf-8") as fh:
        header = next(csv.reader(fh))
    assert header == COLUMNS


@pytest.mark.parametrize("path", CSV_FILES, ids=lambda p: p.name)
def test_rows_are_complete_and_cited(path: Path) -> None:
    for n, row in enumerate(_rows(path), start=2):
        where = f"{path.name}:{n} ({row.get('key')})"
        assert None not in row, f"{where}: too many fields"
        assert all(v is not None for v in row.values()), f"{where}: too few fields"
        assert KEY_RE.match(row["key"]), f"{where}: bad key"
        assert row["value"].strip() != "", f"{where}: empty value"
        assert row["unit"].strip() != "", f"{where}: empty unit"
        for col in ("doc", "version", "section"):
            assert row[col].strip() != "", f"{where}: empty {col}"
        if row["url"] == "":  # only a Readers' Guide cited by its own title, with no URL recorded for it
            assert "Readers' Guide" in row["doc"] and "no URL recorded" in row["version"], f"{where}: empty url"
        else:
            assert row["url"].startswith("https://"), f"{where}: url must be https"
        assert "market-reports" not in row["url"], f"{where}: cite the guide, not the page that lists data files"
        if row["confidence"] in NOTE_REQUIRED_BELOW:
            assert row["note"].strip() != "", f"{where}: {row['confidence']} row needs a note"


@pytest.mark.parametrize("path", CSV_FILES, ids=lambda p: p.name)
def test_dates_and_confidence_valid(path: Path) -> None:
    for n, row in enumerate(_rows(path), start=2):
        where = f"{path.name}:{n} ({row['key']})"
        start = _iso(row["effective_from"])  # required
        if row["effective_to"]:
            end = _iso(row["effective_to"])
            assert end >= start, f"{where}: effective_to before effective_from"
        assert row["confidence"] in CONFIDENCE, f"{where}: bad confidence {row['confidence']!r}"


def test_no_overlapping_ranges_and_unique_start_per_key() -> None:
    by_key: dict[str, list[tuple[date, date | None, str]]] = defaultdict(list)
    for path in CSV_FILES:
        for n, row in enumerate(_rows(path), start=2):
            end = _iso(row["effective_to"]) if row["effective_to"] else None
            by_key[row["key"]].append((_iso(row["effective_from"]), end, f"{path.name}:{n}"))
    for key, spans in by_key.items():
        spans.sort(key=lambda s: s[0])
        for (s1, e1, w1), (s2, _e2, w2) in zip(spans, spans[1:]):
            assert s1 != s2, f"{key}: two rows start {s1} ({w1}, {w2})"
            assert e1 is not None, f"{key}: open-ended row {w1} is followed by {w2}"
            assert e1 < s2, f"{key}: {w1} ({s1}..{e1}) overlaps {w2} (starts {s2})"


def test_a_key_lives_in_one_file() -> None:
    seen: dict[str, str] = {}
    for path in CSV_FILES:
        for row in _rows(path):
            assert seen.setdefault(row["key"], path.name) == path.name, (
                f"{row['key']} appears in {seen[row['key']]} and {path.name}"
            )


def test_keys_md_documents_every_key() -> None:
    keys_md = (PARAMS / "KEYS.md").read_text(encoding="utf-8")
    documented = set(re.findall(r"`([a-z0-9_]+(?:\.[a-z0-9_]+)+)`", keys_md))
    missing = set()
    for path in CSV_FILES:
        for row in _rows(path):
            if row["key"] not in documented:
                missing.add(row["key"])
    assert not missing, f"keys missing from params/KEYS.md: {sorted(missing)}"


# ---- a date that is only a document's version stamp -------------------------------------------------------------
# A row whose `effective_from` equals the cited document's version stamp is "known true as of" that date: the rule
# may be older. Its note must say so. One-day snapshots are exempt by shape. These rows are exempt by name, because
# their date is a dated rule change that a source states, not just a stamp (keep this list explicit; do not widen it).
ER25_579 = "tariff revisions accepted effective 2025-09-30 (ER25-579 order, 191 FERC 61,019); BPM-002 r26 takes effect the same day"
STAMP_EXCEPTIONS = {
    ("price_sensitive_bid.price_max", "2025-09-30"): ER25_579,
    ("virtual_demand_bid.price_max", "2025-09-30"): ER25_579,
    ("ordc.cap", "2025-09-30"): ER25_579,
    ("ordc.market_wide.curve", "2025-09-30"): ER25_579,
    ("ordc.floor_below_mssc", "2025-09-30"): ER25_579,
    ("ordc.floor_economic", "2025-09-30"): ER25_579,
    ("voll.circuit_breaker.da_close_pricing_voll", "2025-09-30"): ER25_579,
    ("voll.circuit_breaker.extended_pricing_voll", "2025-09-30"): ER25_579,
    ("voll.circuit_breaker.rt_pricing_voll", "2025-09-30"): ER25_579,
    ("voll.circuit_breaker.rt_trigger_hours", "2025-09-30"): ER25_579,
    ("voll.pricing", "2025-09-30"): ER25_579,
    ("voll.system", "2025-09-30"): ER25_579,
    ("cts.pjm.available", "2017-10-03"): "JOA filing ER17-934-001 accepted effective 2017-10-03; the monitor's report dates it the same day",
}
DISCLOSURE = re.compile(r"known true as of (\d{4}-\d{2}-\d{2})", re.IGNORECASE)


def _stamped_rows() -> list[tuple[str, dict[str, str]]]:
    """Rows whose effective_from equals a date in their version stamp and that are not one-day snapshots."""
    out = []
    for path in CSV_FILES:
        for row in _rows(path):
            stamps = re.findall(r"\d{4}-\d{2}-\d{2}", row["version"])
            if row["effective_from"] in stamps and row["effective_to"] != row["effective_from"]:
                out.append((path.name, row))
    return out


def test_a_date_that_is_only_the_version_stamp_says_so() -> None:
    bad = []
    for name, row in _stamped_rows():
        if (row["key"], row["effective_from"]) in STAMP_EXCEPTIONS:
            continue
        if row["effective_from"] not in DISCLOSURE.findall(row["note"]):
            bad.append(f"{name}: {row['key']} {row['effective_from']}")
    assert not bad, "effective_from equals the cited version stamp but the note lacks 'Known true as of <date>':\n" + "\n".join(bad)


def test_stamp_exceptions_are_real_and_still_needed() -> None:
    stamped = {(row["key"], row["effective_from"]): row for _, row in _stamped_rows()}
    for pair, reason in STAMP_EXCEPTIONS.items():
        assert pair in stamped, f"{pair} is no longer a row whose date equals its version stamp: drop the exception"
        assert reason.strip()
        assert not DISCLOSURE.search(stamped[pair]["note"]), f"{pair} carries the disclosure: drop the exception"


# ---- corrections the tables hold -------------------------------------------------------------------------------------
def _all_rows() -> list[dict[str, str]]:
    return [row for path in CSV_FILES for row in _rows(path)]


def test_no_modelling_choice_is_recorded_as_a_market_fact() -> None:
    keys = {row["key"] for row in _all_rows()}
    assert "terms.miso.gate_decision_key" not in keys
    for row in _all_rows():
        assert "decision" not in row["key"], row["key"]
        note = row["note"].lower()
        assert not any(p in note for p in ("decided here", "chosen here", "we chose")), \
            f"{row['key']}: this package's own choice in a market row"


def test_no_row_comes_from_a_market_data_file() -> None:
    """Every row cites a governing document, a monitor report or a deck: none is read off one of MISO's data files
    (prices, constraints, node lists), which this package neither ships nor derives values from."""
    file_name = re.compile(r"\b\d{8}_\w+\.(csv|xls|xlsx|zip|json)\b")
    for row in _all_rows():
        cited = " ".join((row["doc"], row["version"], row["section"], row["note"]))
        assert not file_name.search(cited), f"{row['key']}: cites a MISO data file"
        assert "not committed" not in cited.lower(), f"{row['key']}: cites a file not in the repository"


def test_the_removed_200_dollar_step_is_not_in_the_tables() -> None:
    keys = {row["key"] for row in _all_rows()}
    assert not {"ordc.legacy.top_step_price", "ordc.legacy.top_step_floor_fraction"} & keys


def test_hub_rows_carry_the_dates_their_sources_support() -> None:
    rows = [r for r in _all_rows() if r["key"].startswith("hub.trading.")]
    by = {(r["key"], r["effective_from"]): r for r in rows}
    equal = by[("hub.trading.weight_rule", "2025-03-31")]
    assert equal["value"] == "equal" and equal["doc"].startswith("BPM-010") and equal["version"].startswith("r21")
    assert by[("hub.trading.weight_rule", "2024-09-30")]["effective_to"] == "2025-03-30"
