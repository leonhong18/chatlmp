"""Checks every params/*.csv: columns, citations, dates, confidence values, overlapping ranges, KEYS.md coverage."""
import csv
import re
from collections import defaultdict
from datetime import date
from pathlib import Path

import pytest

PARAMS = Path(__file__).resolve().parent.parent / "src" / "chatlmp_nyiso" / "params"
FILES = sorted(PARAMS.glob("*.csv"))
COLUMNS = ["key", "value", "unit", "effective_from", "effective_to", "doc", "version", "section", "url", "confidence", "note"]
CONFIDENCE = {"high", "medium", "low"}
NO_DOCUMENT = "No governing document"  # the doc of a name row no governing document names (params/KEYS.md)
KEY_RE = re.compile(r"^[A-Za-z0-9_]+(\.[A-Za-z0-9_]+)+$")  # upper case only inside market identifiers (zone letters, proxy bus names)


def load(path):
    with path.open(newline="") as fh:
        reader = csv.DictReader(fh)
        header = reader.fieldnames
        rows = list(reader)
    return header, rows


def iso(text):
    return date.fromisoformat(text)  # raises ValueError on anything but a real ISO date


def test_there_are_param_files():
    assert FILES, "no params/*.csv found"


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_columns_in_order(path):
    header, _ = load(path)
    assert header == COLUMNS


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_every_row_is_cited_and_well_formed(path):
    _, rows = load(path)
    assert rows, f"{path.name} is empty"
    for n, r in enumerate(rows, start=2):
        where = f"{path.name}:{n} ({r['key']})"
        assert KEY_RE.match(r["key"]), f"{where}: bad key"
        assert r["value"] != "", f"{where}: empty value"
        assert r["unit"] != "", f"{where}: empty unit"
        for col in ("doc", "version", "section"):
            assert r[col].strip(), f"{where}: missing {col}"
        if r["doc"].startswith(NO_DOCUMENT):
            # a name only NYISO's posted files carry: said plainly, never cited to a page that does not name it
            assert not r["url"], f"{where}: a name no governing document names cites no url"
            assert "posted price files" in r["note"] and "recognise a user's own file" in r["note"], where
        else:
            assert r["url"].startswith("https://"), f"{where}: url must be https"
        assert r["confidence"] in CONFIDENCE, f"{where}: bad confidence {r['confidence']!r}"
        if r["confidence"] != "high" or "open:" in r["note"]:
            assert r["note"].strip(), f"{where}: non-high confidence needs a note"
        start = iso(r["effective_from"])
        if r["effective_to"]:
            assert iso(r["effective_to"]) >= start, f"{where}: effective_to before effective_from"


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_no_overlapping_ranges_per_key(path):
    _, rows = load(path)
    by_key = defaultdict(list)
    for r in rows:
        start = iso(r["effective_from"])
        end = iso(r["effective_to"]) if r["effective_to"] else date.max
        by_key[r["key"]].append((start, end))
    for key, spans in by_key.items():
        spans.sort()
        assert len({s for s, _ in spans}) == len(spans), f"{path.name}: {key} has two rows with one effective_from"
        for (s1, e1), (s2, _e2) in zip(spans, spans[1:]):
            assert e1 < s2, f"{path.name}: {key} ranges overlap ({s1}..{e1} and {s2}..)"


def test_key_unique_across_files():
    owner = {}
    for path in FILES:
        _, rows = load(path)
        for r in rows:
            assert owner.setdefault(r["key"], path.name) == path.name, f"{r['key']} appears in two files"


def test_keys_md_covers_every_key():
    text = (PARAMS / "KEYS.md").read_text()
    missing = []
    for path in FILES:
        _, rows = load(path)
        for key in {r["key"] for r in rows}:
            if f"`{key}`" not in text:
                missing.append(key)
    assert not missing, f"keys missing from params/KEYS.md: {sorted(missing)[:10]}"


def test_no_raw_market_data_committed():
    root = PARAMS.parent
    skip = {".git", ".venv", "sandbox"}  # git metadata, the uv environment and the git-ignored test sandbox
    synthetic = root / "tests" / "fixtures" / "nyiso"  # invented values only: test_data.test_fixtures_regenerate
    bad = [p for p in root.rglob("*") if not skip & set(p.relative_to(root).parts) and p.is_file()
           and p.suffix.lower() in {".zip", ".xlsx", ".parquet", ".gz"} and synthetic not in p.parents]
    assert not bad, f"raw data files must not be committed: {bad}"


def _current(rows, key, on):
    hit = [r for r in rows if r["key"] == key and iso(r["effective_from"]) <= on
           and (not r["effective_to"] or iso(r["effective_to"]) >= on)]
    assert len(hit) == 1, f"{key} on {on}: {len(hit)} rows"
    return hit[0]["value"]


def test_nyca_30_minute_staircase_is_monotone_and_complete():
    _, rows = load(PARAMS / "demand_curves.csv")
    for on in (date(2021, 7, 13), date(2026, 11, 7)):
        bps = [float(_current(rows, f"odrc.t30.nyca.bp{i}_mw", on)) for i in range(1, 9)]
        prices = [float(_current(rows, f"odrc.t30.nyca.step{i}.price_usd_mw", on)) for i in range(1, 10)]
        assert bps == sorted(bps, reverse=True)
        assert prices == sorted(prices, reverse=True)


def test_uncertainty_reserve_bands_start_on_the_switch_date():
    _, rows = load(PARAMS / "demand_curves.csv")
    bands = [r for r in rows if r["key"].endswith("urr_band_price_usd_mw")]
    assert bands
    assert {r["effective_from"] for r in bands} == {"2026-09-02"}


def test_transmission_shortage_curve_switch_is_contiguous():
    _, rows = load(PARAMS / "penalties.csv")
    old_end = iso(next(r for r in rows if r["key"] == "penalties.tsc_legacy.step1.price_usd_mwh")["effective_to"])
    new_start = iso(next(r for r in rows if r["key"] == "penalties.tsc.step1.price_usd_mwh")["effective_from"])
    assert (new_start - old_end).days == 1


def test_seny_30_minute_curve_has_three_regimes():
    """MST 15.4.7(m): $500 single step; then a $25 band on the incremental slice (FID1787, eff 2021-06-17);
    then $40 (FID1793, eff 2021-07-13). The incremental target exists from 2021-06-17 only."""
    _, rows = load(PARAMS / "demand_curves.csv")
    price = lambda on: _current(rows, "odrc.t30.seny.price_usd_mw", on)  # noqa: E731
    assert [price(d) for d in (date(2019, 6, 26), date(2021, 6, 16), date(2021, 6, 17), date(2021, 7, 12),
                               date(2021, 7, 13))] == ["500", "500", "25", "25", "40"]
    for key in ("odrc.t30.seny.incr_step.max_mw", "odrc.t30.seny.incr_step.price_usd_mw"):
        assert _current(rows, key, date(2021, 6, 17)) == "500"
        assert not [r for r in rows if r["key"] == key and iso(r["effective_from"]) < date(2021, 6, 17)]


# --- a date that is only a version stamp must say so --------------------------------------------------------------
# `effective_from` is the earliest date the value was verified. When it equals the version stamp of the cited document
# ("eff <date>", "dated <date>", "filed <date>", "issued <date>" in the version column), the row only shows the rule was
# true as of that version, not when it began, so its note must say "known true as of". Rows dated by an observation
# ("files of ...", "read ...", "published ...") are not version stamps and are out of this check.
STAMP_RE = re.compile(r"\b(?:eff|dated|filed|issued)\s+(\d{4}-\d{2}-\d{2})")
DISCLOSURE = "known true as of"
# The exceptions, each with the reason. Every one is a date the document itself shows to be the start: the value is that
# effective date, or the cited version is the first to contain the rule and the version before it was read without it.
STAMP_EXCEPTIONS = {
    ("timeline.tsc_six_step.effective", "2023-11-14"): "the value is the date of the first version containing the six-step curve (FID5045)",
    ("timeline.urr.tariff_effective", "2026-09-16"): "the value is the footer date of the cited tariff page",
    ("timeline.ordc_revision.effective", "2021-07-13"): "the value is the footer date of the cited revision (FID1793)",
    ("offers.startup.steps", "2011-07-18"): "V1 of the bid-data description is the first release; its date is the document's date",
    ("odrc.t30.seny.price_usd_mw", "2021-06-17"): "FID1787 is the first version with the incremental slice; FID1644 reads without it",
    ("odrc.t30.seny.incr_step.max_mw", "2021-06-17"): "FID1787 is the first version with the incremental target; FID1644 reads without it",
    ("odrc.t30.seny.incr_step.price_usd_mw", "2021-06-17"): "FID1787 is the first version with the incremental target; FID1644 reads without it",
    ("reserves.seny.incremental_target", "2021-06-17"): "FID1787 is the first version with the incremental target; FID1644 reads without it",
}


def _stamped_rows():
    for path in FILES:
        _, rows = load(path)
        for n, r in enumerate(rows, start=2):
            if r["effective_from"] in STAMP_RE.findall(r["version"]):
                yield f"{path.name}:{n} ({r['key']}, {r['effective_from']})", r


def test_a_date_equal_to_the_version_stamp_is_disclosed_as_a_floor():
    stamped = list(_stamped_rows())
    assert len(stamped) > 80, "the check has stopped seeing the rows it is for"
    bare = [where for where, r in stamped
            if DISCLOSURE not in r["note"].lower() and (r["key"], r["effective_from"]) not in STAMP_EXCEPTIONS]
    assert not bare, f"effective_from equals the cited version stamp; the note must say 'known true as of': {bare}"


def test_stamp_exceptions_are_live_and_not_already_disclosed():
    live = {(r["key"], r["effective_from"]): r for _, r in _stamped_rows()}
    for key, reason in STAMP_EXCEPTIONS.items():
        assert reason.strip()
        assert key in live, f"stale exception {key}: no row has effective_from equal to its version stamp"
        assert DISCLOSURE not in live[key]["note"].lower(), f"{key} now carries the disclosure; drop the exception"
