"""Checks every parameter table in params/*.csv.

Rules (see AGENTS.md, "Parameter conventions"):
- columns are exactly the required ones, in order;
- one row per (key, effective_from);
- every row is cited: doc, version, section and an http(s) url;
- dates are ISO; effective_to is empty or on/after effective_from;
- confidence is high, medium or low;
- no two rows of one key have overlapping date ranges (effective_to is inclusive);
- every key is documented in params/KEYS.md and every documented key exists;
- a row dated at its document's version stamp says in its note that the date is only the first one evidenced (see
  `test_a_date_equal_to_the_version_stamp_is_disclosed_as_known_true_as_of`).
"""
import csv
import re
from collections import defaultdict
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PARAMS = ROOT / "src" / "chatlmp_spp" / "params"
COLUMNS = ["key", "value", "unit", "effective_from", "effective_to", "doc", "version", "section", "url", "confidence", "note"]
CONFIDENCE = {"high", "medium", "low"}
KEY_RE = re.compile(r"^[a-z0-9_]+(\.[a-z0-9_]+)+$")
FILES = sorted(PARAMS.glob("*.csv"))


def _rows():
    for path in FILES:
        with path.open(newline="", encoding="utf-8") as fh:
            reader = csv.DictReader(fh)
            yield path, reader.fieldnames, list(reader)


def _iso(text):
    return date.fromisoformat(text)  # raises ValueError on anything but a real ISO date


def test_there_are_tables():
    assert FILES, "no params/*.csv found"


def test_columns_exact_and_ordered():
    for path, fields, _ in _rows():
        assert fields == COLUMNS, f"{path.name}: columns {fields}"


def test_rows_cited_and_valid():
    for path, _, rows in _rows():
        assert rows, f"{path.name} is empty"
        for n, r in enumerate(rows, start=2):
            where = f"{path.name}:{n} {r['key']}"
            assert KEY_RE.match(r["key"]), f"{where}: bad key"
            assert r["value"] != "", f"{where}: empty value"
            assert r["unit"] != "", f"{where}: empty unit"
            for col in ("doc", "version", "section"):
                assert r[col].strip(), f"{where}: {col} missing"
            assert re.match(r"^https?://\S+$", r["url"]), f"{where}: url missing or malformed"
            assert r["confidence"] in CONFIDENCE, f"{where}: confidence {r['confidence']!r}"
            start = _iso(r["effective_from"])
            if r["effective_to"]:
                assert _iso(r["effective_to"]) >= start, f"{where}: effective_to before effective_from"


def test_unique_key_and_start():
    seen = set()
    for path, _, rows in _rows():
        for r in rows:
            ident = (r["key"], r["effective_from"])
            assert ident not in seen, f"duplicate row {ident} in {path.name}"
            seen.add(ident)


def test_no_overlapping_ranges_and_key_in_one_file():
    by_key = defaultdict(list)
    home = {}
    for path, _, rows in _rows():
        for r in rows:
            assert home.setdefault(r["key"], path.name) == path.name, f"{r['key']} appears in two files"
            end = _iso(r["effective_to"]) if r["effective_to"] else date.max
            by_key[r["key"]].append((_iso(r["effective_from"]), end))
    for key, spans in by_key.items():
        spans.sort()
        for (s1, e1), (s2, e2) in zip(spans, spans[1:]):
            assert e1 < s2, f"{key}: ranges {s1}..{e1} and {s2}..{e2} overlap"
        open_ended = [s for s in spans if s[1] == date.max]
        assert len(open_ended) <= 1, f"{key}: more than one open-ended row"


def test_keys_md_matches_tables():
    doc = (PARAMS / "KEYS.md").read_text(encoding="utf-8")
    documented = set(re.findall(r"^\| `([a-z0-9_.]+)` \|", doc, flags=re.M))
    used = {r["key"] for _, _, rows in _rows() for r in rows}
    assert used - documented == set(), f"undocumented keys: {sorted(used - documented)}"
    assert documented - used == set(), f"documented but unused keys: {sorted(documented - used)}"


# An SPP export's header words: a parameter table restates facts in its own words, so it never holds them.
EXPORT_HEADER = re.compile(r"GMTInterval[E]nd|Settlement [L]ocation", re.I)


def test_no_table_holds_an_export_header():
    for path in FILES:
        hit = EXPORT_HEADER.search(path.read_text(encoding="utf-8"))
        assert hit is None, f"{path.name} holds {hit.group(0)!r}: restate it in the table's own words"


def test_no_row_holds_data_read_from_spp_files():
    """The tables hold rules and published figures only: no pnode or node list, registry count, or value read from SPP's
    data files (those come from the user's own files). An `obs.*` row cites a published monitor report, never a file."""
    bad_key = re.compile(r"(\.pnodes$|pnode_count$|^agg\..*count$|flowgate_list_counts$)")
    bad_text = re.compile(r"registry snapshot|saved (sample|registry|copy)|re-?count", re.IGNORECASE)
    for path, _, rows in _rows():
        for r in rows:
            where = f"{path.name} {r['key']}"
            assert not bad_key.search(r["key"]), f"{where}: a count or node list read from SPP's files"
            assert not any(bad_text.search(r[c]) for c in ("doc", "version", "section", "note")), where
            if r["key"].startswith("obs."):
                assert "Market Monitoring Unit" in r["doc"], f"{where}: an observation must cite a published report"


def test_shared_loader_accepts_the_tables():
    """The shared reader (chatlmp_markets.params) loads every table with no error: invariant 1 holds."""
    from chatlmp_markets.params import validate

    errors = [i for i in validate(PARAMS, market="spp") if i.level == "error"]
    assert errors == []


# A row whose effective_from equals a date in its cited document's `version` is dated at the document read, not at
# the start of the rule. Its note must say so, or a reader takes the stamp for the rule's start. Any of these counts.
DISCLOSURE = re.compile(r"known true as of|first evidenced|open: (earlier )?(onset|history)", re.IGNORECASE)
ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")

# The explicit exceptions: (key, effective_from) -> why the date needs no disclosure. Do not add a row here to make
# the check pass; add the disclosure to its note instead.
STAMP_EXCEPTIONS = {
    ("fast_start.load_shed_offset_enabled", "2025-04-15"): "a second document (MMU SOTM25) states 2025-04-15 as "
                                                           "the implementation date, so it is the start, not a stamp",
}


def _stamped_without_disclosure(rows):
    """(key, effective_from) of rows dated at a date in their `version`, whose note carries no disclosure."""
    return [(r["key"], r["effective_from"]) for r in rows
            if r["effective_from"] in ISO_DATE.findall(r["version"]) and not DISCLOSURE.search(r["note"])]


def test_a_date_equal_to_the_version_stamp_is_disclosed_as_known_true_as_of():
    rows = [r for _, _, rs in _rows() for r in rs]
    missing = [ident for ident in _stamped_without_disclosure(rows) if ident not in STAMP_EXCEPTIONS]
    assert missing == [], ("rows dated at their document's version stamp need 'Known true as of <date>' (or "
                           f"'open: onset') in the note: {missing}")


def test_stamp_exceptions_are_real_rows_dated_at_their_stamp():
    rows = {(r["key"], r["effective_from"]): r for _, _, rs in _rows() for r in rs}
    for ident, why in STAMP_EXCEPTIONS.items():
        assert why.strip(), f"{ident}: an exception needs a reason"
        assert ident in rows, f"{ident}: no such row (stale exception)"
        assert ident[1] in ISO_DATE.findall(rows[ident]["version"]), f"{ident}: not dated at its stamp (stale exception)"
        assert not DISCLOSURE.search(rows[ident]["note"]), f"{ident}: it carries the disclosure; drop the exception"


def test_the_stamp_check_flags_a_row_without_the_disclosure():
    row = {"key": "x.y", "effective_from": "2026-11-03", "version": "Rev 121 (2026-11-03; implements RR772)",
           "note": "Value in Rev 121."}
    assert _stamped_without_disclosure([row]) == [("x.y", "2026-11-03")]
    assert _stamped_without_disclosure([{**row, "note": "Known true as of Rev 121."}]) == []
    assert _stamped_without_disclosure([{**row, "effective_from": "2022-03-01"}]) == []
