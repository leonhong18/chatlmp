"""Structural checks on every params/*.csv (the shared registry invariant: cited, dated, non-overlapping)."""
import csv
import re
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PARAMS = ROOT / "src" / "chatlmp_caiso" / "params"
COLUMNS = ["key", "value", "unit", "effective_from", "effective_to", "doc", "version", "section",
           "url", "confidence", "note"]
CONFIDENCE = {"high", "medium", "low"}
CSV_FILES = sorted(PARAMS.glob("*.csv"))


def rows_of(path):
    with open(path, newline="") as fh:
        reader = csv.reader(fh)
        header = next(reader)
        return header, [dict(zip(header, r)) | {"_cells": len(r), "_line": i + 2} for i, r in enumerate(reader)]


def parse_date(s):
    return date.fromisoformat(s)  # strict YYYY-MM-DD


def test_there_are_param_files():
    assert CSV_FILES, "no params/*.csv found"


@pytest.mark.parametrize("path", CSV_FILES, ids=lambda p: p.name)
def test_required_columns_in_order(path):
    header, _ = rows_of(path)
    assert header == COLUMNS


@pytest.mark.parametrize("path", CSV_FILES, ids=lambda p: p.name)
def test_rows_are_well_formed_and_cited(path):
    _, rows = rows_of(path)
    assert rows, f"{path.name} is empty"
    for r in rows:
        where = f"{path.name}:{r['_line']} {r['key']!r}"
        assert r["_cells"] == len(COLUMNS), f"{where}: wrong number of cells"
        assert re.fullmatch(r"[a-z0-9_.]+(\.[A-Za-z0-9_+-]+)*", r["key"]), f"{where}: bad key"
        assert r["value"] != "", f"{where}: empty value"
        assert r["unit"] != "", f"{where}: empty unit"
        for col in ("doc", "version", "section", "url"):
            assert r[col].strip(), f"{where}: no {col} (every row must cite its primary source)"
        assert r["url"].startswith("https://"), f"{where}: url must be https"
        assert r["note"] == r["note"].strip()


@pytest.mark.parametrize("path", CSV_FILES, ids=lambda p: p.name)
def test_dates_and_confidence(path):
    _, rows = rows_of(path)
    for r in rows:
        where = f"{path.name}:{r['_line']} {r['key']!r}"
        start = parse_date(r["effective_from"])
        if r["effective_to"]:
            end = parse_date(r["effective_to"])
            assert end >= start, f"{where}: effective_to before effective_from"
        assert r["confidence"] in CONFIDENCE, f"{where}: bad confidence {r['confidence']!r}"
        if r["confidence"] != "high":
            assert r["note"], f"{where}: non-high confidence needs a note naming what is unconfirmed"


def test_no_duplicate_key_and_start_across_files():
    seen = {}
    for path in CSV_FILES:
        _, rows = rows_of(path)
        for r in rows:
            k = (r["key"], r["effective_from"])
            assert k not in seen, f"{path.name}:{r['_line']} repeats {k} (first in {seen[k]})"
            seen[k] = path.name


def test_no_overlapping_ranges_per_key():
    by_key = {}
    for path in CSV_FILES:
        _, rows = rows_of(path)
        for r in rows:
            start = parse_date(r["effective_from"])
            end = parse_date(r["effective_to"]) if r["effective_to"] else date.max
            by_key.setdefault(r["key"], []).append((start, end, path.name, r["_line"]))
    for key, spans in by_key.items():
        spans.sort()
        for (s1, e1, f1, l1), (s2, e2, f2, l2) in zip(spans, spans[1:]):
            assert e1 < s2, f"{key}: {f1}:{l1} [{s1}..{e1}] overlaps {f2}:{l2} [{s2}..{e2}]"


def test_every_key_is_documented_in_keys_md():
    text = (PARAMS / "KEYS.md").read_text()
    documented = set(re.findall(r"^\| `([^`]+)` \|", text, flags=re.M))
    in_csv = set()
    for path in CSV_FILES:
        _, rows = rows_of(path)
        in_csv |= {r["key"] for r in rows}
    assert not (in_csv - documented), f"keys missing from KEYS.md: {sorted(in_csv - documented)[:10]}"
    assert not (documented - in_csv), f"KEYS.md lists keys absent from the CSVs: {sorted(documented - in_csv)[:10]}"


def test_known_anchor_values():
    """A few load-bearing values, pinned so a transcription slip fails loudly."""
    values = {}
    for path in CSV_FILES:
        _, rows = rows_of(path)
        for r in rows:
            values.setdefault(r["key"], []).append(r["value"])
    assert values["bid.energy.soft_cap"] == ["1000"]
    assert values["bid.energy.hard_cap"] == ["2000"]
    assert values["bid.energy.floor"] == ["-150"]
    assert values["ir.deployment_factor"] == ["0.45"]
    assert values["ir.procurement_curve.upper_bound"] == ["55"]
    assert values["penalty.ifm.transmission_branch_corridor_nomogram.scheduling.cap1000"] == ["5000"]
    assert values["penalty.rtm.transmission_branch_corridor_nomogram.scheduling.cap1000"] == ["1500"]
    assert values["penalty.rtm.intertie_scheduling.scheduling.cap2000"] == ["5800"]
    assert values["scarcity.non_spin.tier3.pct_of_cap"] == ["70"]
    # Tariff 31: "the IFM MPM, IFM, RUC MPM, and RUC" in sequence, the EDAM RSE ahead of them (33.31.1).
    assert values["dam.passes"] == ["edam_rse>ifm_mpm>ifm>ruc_mpm>ruc"]


# Nothing in the tables is taken from CAISO's data: no measurement on real files and no registry id. A row whose
# evidence is a CAISO file that was read (a layout seen in a download, a value observed in one, a listing of node ids)
# is derived from ISO data: the readers' format constants live in the adapters (`data/oasis.py`, `data/lmp.py`,
# `data/clock.py`), and node and hub ids come from the user's own files.
ISO_DERIVED = re.compile(r"ATL_APNODE listing|live download|^observed\.|format observation|file layout|layout fact|"
                         r"seen in|sample|^aggregate\.(dlap|elap|zone_hub|ir_point)\.|^weim\.elap_start\.", re.I)


def test_no_row_is_taken_from_caisos_data():
    hits = []
    for path in CSV_FILES:
        _, rows = rows_of(path)
        for r in rows:
            for field in ("key", "doc", "section", "note"):
                if ISO_DERIVED.search(r[field]):
                    hits.append(f"{path.name} {r['key']} ({field})")
    assert not hits, hits[:10]
    baa_hubs = [r["key"] for p in CSV_FILES for r in rows_of(p)[1]
                if r["key"].startswith("aggregate.baa_hub.") and not r["key"].endswith(".weight_rule")]
    assert not baa_hubs, baa_hubs


# A row dated on its cited document's version stamp is only known true as of that stamp.
# `effective_from` is the earliest date verified in force (KEYS.md), and a document dated D shows the value in force on
# D, not that the rule began on D. Such a row must say so in its note, in one of these two forms.
DISCLOSURE = re.compile(r"Earliest verified date|Known true as of")
ISO_DATE = r"\d{4}-\d{2}-\d{2}"
# `version` is a document version carrying a date ("V107 (revised 2026-09-29)", "as of 2026-05-01", "v5.1.2
# (2017-10-27)", "last updated 2019-08-22"), a dated release or page ("2026-10-01" on a news release), or the date of
# Chat LMP's own policy or of a reading of a public page ("read 2026-11-07"). Such a date is the date the policy or page
# was seen, which is exactly what `effective_from` means for it, so those rows are outside this check; every other bare
# date is a document's own date. A form with no date fails the test until it is classified here.
MEASUREMENT = re.compile(r"Chat LMP policy")
# The check has no row-level exceptions: every row dated on its document's stamp discloses it. A row that truly had
# its start established by the document would be listed here, keyed (key, effective_from) with the reason.
STAMP_EXCEPTIONS: dict[tuple[str, str], str] = {}


def version_stamp(row):
    """The date of the cited document's version, or None for a measurement or a reading. Raises on an unclassified form."""
    version = row["version"]
    if re.fullmatch(rf"read {ISO_DATE}", version):
        return None
    if re.fullmatch(ISO_DATE, version):
        return None if MEASUREMENT.search(row["doc"]) else version
    dates = re.findall(ISO_DATE, version)
    assert len(dates) == 1, f"version {version!r} carries no single date: classify its form in test_params.py"
    return dates[0]


def test_version_forms_are_all_classified():
    for path in CSV_FILES:
        _, rows = rows_of(path)
        for r in rows:
            version_stamp(r)


def undisclosed(rows, exceptions=STAMP_EXCEPTIONS):
    """(missing, stale): rows dated on their version stamp without the disclosure, and exceptions that now disclose."""
    missing, stale = [], []
    for r in rows:
        where = f"{r.get('_file', '?')}:{r.get('_line', '?')} {r['key']!r} ({r['effective_from']}, {r['version']!r})"
        if version_stamp(r) != r["effective_from"]:
            continue
        if (r["key"], r["effective_from"]) in exceptions:
            if DISCLOSURE.search(r["note"]):
                stale.append(where)
        elif not DISCLOSURE.search(r["note"]):
            missing.append(where)
    return missing, stale


def all_rows():
    return [r | {"_file": path.name} for path in CSV_FILES for r in rows_of(path)[1]]


def test_a_row_dated_on_its_documents_version_stamp_discloses_it():
    missing, stale = undisclosed(all_rows())
    assert not missing, ("effective_from equals the cited version's date, so the note must say 'Known true as of <date>' "
                         f"(not necessarily the start of the rule): {len(missing)} rows, first {missing[:5]}")
    assert not stale, f"STAMP_EXCEPTIONS lists rows that now disclose; remove them: {stale}"


def test_stamp_exceptions_name_real_rows_with_a_reason():
    stamped = {(r["key"], r["effective_from"]) for r in all_rows() if version_stamp(r) == r["effective_from"]}
    for k, reason in STAMP_EXCEPTIONS.items():
        assert k in stamped, f"{k}: not a row dated on its version stamp"
        assert reason.strip(), f"{k}: an exception needs its reason"


def test_the_disclosure_check_catches_a_missing_disclosure():
    """Strip the note of every stamped row in turn: the check must name that row (it must not pass vacuously)."""
    stamped = [r for r in all_rows() if version_stamp(r) == r["effective_from"]]
    assert len(stamped) > 100  # the check covers the BPM, tariff, appendix and OASIS-spec rows, not a handful
    for r in stamped[:: max(1, len(stamped) // 10)]:
        missing, _ = undisclosed([r | {"note": "The value alone."}])
        assert len(missing) == 1 and r["key"] in missing[0]
        assert undisclosed([r | {"note": "Known true as of " + r["effective_from"] + "."}]) == ([], [])
    # an exception is honoured, and reported once the row discloses anyway
    r = stamped[0]
    key = (r["key"], r["effective_from"])
    assert undisclosed([r | {"note": "x"}], {key: "reason"}) == ([], [])
    assert undisclosed([r | {"note": "Known true as of x"}], {key: "reason"})[1]


def test_version_forms_are_told_apart():
    def row(version, doc="CAISO Tariff"):
        return {"version": version, "doc": doc}

    assert version_stamp(row("V107 (revised 2026-09-29)")) == "2026-09-29"
    assert version_stamp(row("as of 2026-05-01")) == "2026-05-01"
    assert version_stamp(row("v5.1.2 (2017-10-27)")) == "2017-10-27"
    assert version_stamp(row("last updated 2019-08-22")) == "2019-08-22"
    assert version_stamp(row("2026-10-01", "Western Energy Markets, EDAM news release")) == "2026-10-01"
    assert version_stamp(row("2026-11-07", "Chat LMP policy (masked offers are never attributed)")) is None
    assert version_stamp(row("read 2026-11-07")) is None
    with pytest.raises(AssertionError):
        version_stamp(row("V107"))
    assert DISCLOSURE.search("Earliest verified date is the BPM V107 revision date; older BPM versions not read.")
    assert not DISCLOSURE.search("A note about the value alone.")
