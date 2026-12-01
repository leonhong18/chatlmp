"""The market pages quote only what the markets' `verification.json` files hold, and describe only what this tree holds.

A market's figures live in one place, `markets/<m>/verification.json` (docs/markets/index.md, "Matched and
verified"); the README's market table, the index's tables, the market's own page, the package's guide
(`markets/<m>/docs/guide/<m>.md`) and docs/markets/data.md quote them. So:

- every figure a page quotes for a market equals a figure of the same check in that market's `verification.json`, at
  the precision the page shows it (a share may be shown as a fraction or as a percent), or a figure of what the file
  says about the measurement as a whole (`case`, `hour`, `injections`, `ratings`): a figure in a check's row or
  column belongs to that check, and a figure in prose to the last check the text named before it. A market with no
  `verification.json` quotes no figure at all in those places, since nothing it would quote has been measured;
- a number after a comparison is a bar, not a figure, and is left out only after `≥`, `≤`, `<`, `>`, "at least",
  "under", "above" and "below": one after "at most", "over" or "within" is held to the check's figures (its bar text
  among them) like any other;
- every market folder (`markets/<m>/`) and market page (`docs/markets/<m>.md`) the pages name exists in this tree;
- a page or guide that prints the label "matched" (quoted, bold, or as a verdict: "is matched", "not matched") also
  says what the label does not mean;
- for every market with a `verification.json` (ERCOT's own verifier's and the six the shared verifier measures,
  `chatlmp markets verify`), its page, the index and the README state every check's status, the label and the
  checks that block it exactly as that file does: no check left out, none shown passing that the file does not pass
  (S2's "converges with compensation" is never a pass), every pass that holds by construction marked so, and a market
  the verifier says cannot be matched saying so;
- a market measured on a whole interconnection's solve says, wherever it prints S1 and S3, that the solve is shared,
  and gives the market's own-area figure (`figures.market_area`); its page carries the file's `reproduce` command;
- a footprint a file reports beside the market's own, never judged (`"judged": false`), is described as reported and
  never judged, never as "not measured"; and no page or guide says a measured market is not measured or has no
  published verification.

The places a page quotes figures for a market: the market's row in a table whose first column names markets, the
market's column in a table whose header names markets, the index's paragraphs about the measurement, and on the
market's own page and guide the sections and bold-led paragraphs about its verification or status, and any table of
checks. Numbers that are not measurements are not figures: voltage classes (`345 kV`), years and dates, check ids
(`N1`), source names (`EIA-860`), version, item, section and table numbers, and anything inside a code span or a link
target. Reads files only: no market package
is imported.
"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path

import pytest

COMPONENT = "docs"  # tests/components.py
ROOT = Path(__file__).resolve().parents[1]
MARKETS = ROOT / "markets"
PAGES = ROOT / "docs" / "markets"
SHARED = {"common"}  # markets/ folders that are not a market

# A number on a page: an optional minus sign, digits with optional thousands separators and decimals, and an optional
# percent sign; never part of a word, an id, a date, a version or a path.
NUMBER = re.compile(r"(?<![\w.,/§:#~\-])(-)?(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?(\s?%)?(?![\w\-/:]|\.\d|,\d{3})")
NOT_A_FIGURE_AFTER = re.compile(r"\s*(kV|kv|-kV|hours?\b|minutes?\b|h\b|min\b)")
NOT_A_FIGURE_BEFORE = re.compile(r"\b(?:versions?|items?|sections?|tables?)\s*$", re.I)  # a reference, not a figure
# A bar a check is judged by, not a measurement: a number right after one of these. "at most", "over" and "within" are
# not among them: a number after them is held to the check's own figures and bar text.
BAR_BEFORE = re.compile(r"(≥|≤|>=|<=|<|>|\bat least|\bunder|\babove|\bbelow)\s*$", re.I)
RESULT_COLUMNS = {"result", "results", "measured", "value", "values", "status", "figure", "figures"}
CODE = re.compile(r"`[^`]*`")
RANGE = re.compile(r"(?<![\w.])(\d+\.\d+)\s?[-–]\s?(\d+\.\d+)(?![\w.])")  # dates have no decimals, so never match
LINK_TARGET = re.compile(r"\]\([^)]*\)")
COMMENT = re.compile(r"<!--.*?-->", re.S)
SECTION = re.compile(r"verif|status|matched|measur|checks", re.I)  # a heading about them
LEAD = re.compile(r"verif|status|matched|measur|known gaps|checks", re.I)  # a paragraph's bold lead about them
CHECK_ID = re.compile(r"(?<![\w-])(N[1-4]|G1|L[12]|S[1-3]|P1)(?!\w)")
# What a file says about the measurement as a whole, which any figure may quote besides its own check's.
CONTEXT = ("case", "hour", "local_hour", "injections", "ratings", "build")
# What the label does not mean, said beside it ("does not mean its topology ...", "not that its topology ...").
LABEL_MEANING = re.compile(r"\b(?:not|never)\b[^.]{0,30}\bits topology, impedances, ratings, flows or prices match\b")
# The label printed (quoted or bold, or as a verdict), not the word in its other sense (stations matched to sites).
LABEL = re.compile(r"[\"“*]matched[\"”*]|\b(?:is|are|not|be|nor)\s+matched\b|\bmatched,\s+not\b", re.I)
# The markets `chatlmp markets verify` (the shared verifier) measures; ERCOT's checks are its own (docs/markets/ercot.md).
SHARED_VERIFIER = ("pjm", "miso", "spp", "nyiso", "caiso", "ieso")
MEASURED = ("ercot", *SHARED_VERIFIER)
CHECK_IDS = ("N1", "N2", "N3", "N4", "G1", "L1", "L2", "S1", "S2", "S3", "P1")
# How a page's result cell opens for each status ("never" is MISO's P1, which its terms rule out; "not a pass" is S2
# converging only with synthetic compensation, a qualified status that is never a pass), and the index's mark. A
# reported figure (N4) opens with "reported" or with the figure, never with a verdict.
STATUS_WORDS = {"pass": ("passes",), "fail": ("fails",), "not_measured": ("not measured", "never"),
                "not_applicable": ("not applicable",), "converges_with_compensation": ("not a pass",)}
VERDICTS = tuple(w for words in STATUS_WORDS.values() for w in words)
STATUS_MARKS = {"pass": ("✓",), "fail": ("✗",), "not_measured": ("–", "never"), "not_applicable": ("n/a",),
                "converges_with_compensation": ("✗ not a pass",)}
SHARED_SOLVE = ("S1", "S3")  # one solve of the whole interconnection: a figure shared by its markets
# Saying a measured market is unmeasured, or that its verification is not published.
STALE = re.compile(r"\bno check (?:of (?:it|them) )?is measured\b|\bno `?verification\.json`? is (?:published|committed)"
                   r"\b|\b(?:the cases?|it|they) (?:is|are) not measured yet\b", re.I)


def _markets() -> list[str]:
    return sorted(p.name for p in MARKETS.iterdir() if p.is_dir() and p.name not in SHARED
                  and (p / "pyproject.toml").is_file())


def _name(market: str) -> str:
    return market.upper()


def _verification(market: str) -> dict | None:
    path = MARKETS / market / "verification.json"
    return json.loads(path.read_text()) if path.is_file() else None


def _guide(market: str) -> Path:
    return MARKETS / market / "docs" / "guide" / f"{market}.md"


def _clean(text: str) -> str:
    """Page text without code spans and link targets, its decimal ranges ("0.96-1.08") written out as two figures."""
    return RANGE.sub(r"\1 to \2", LINK_TARGET.sub("]", CODE.sub(" ", text)))


def _figures(text: str, bars: bool = False) -> list[tuple[float, int, bool, str, int]]:
    """The figures in a piece of page text: (value, decimals shown, shown as a percent, as written, where it starts in
    the cleaned text). A number right after a comparison is a bar and left out, unless `bars` (a verification.json's
    own text, where "over 54,100" is the figure it measured against)."""
    out = []
    text = _clean(text)
    for m in NUMBER.finditer(text):
        sign, whole, frac, pct = m.group(1) or "", m.group(2), m.group(3) or "", (m.group(4) or "").strip()
        if NOT_A_FIGURE_AFTER.match(text, m.end()) or NOT_A_FIGURE_BEFORE.search(text[max(0, m.start() - 10):m.start()]):
            continue
        if not bars and BAR_BEFORE.search(text[max(0, m.start() - 12):m.start()]):
            continue
        value = float(sign + whole.replace(",", "") + frac)
        if not sign and not frac and not pct and "," not in whole and 1900 <= value <= 2100:
            continue  # a year
        out.append((value, max(len(frac) - 1, 0), bool(pct), m.group(0), m.start()))
    return out


def _json_numbers(doc) -> set[float]:
    """Every number a piece of a `verification.json` holds: its numeric values and the numbers written in its strings."""
    found: set[float] = set()

    def walk(x):
        if isinstance(x, bool) or x is None:
            return
        if isinstance(x, (int, float)):
            if math.isfinite(x):
                found.add(float(x))
        elif isinstance(x, str):
            found.update(f[0] for f in _figures(x, bars=True))
        elif isinstance(x, dict):
            for k, v in x.items():
                walk(k)
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)

    walk(doc)
    return found


def _scoped_numbers(doc: dict) -> dict[str | None, set[float]]:
    """{check id: the numbers of that check's entry, None: the numbers of what the file says about the whole
    measurement (`CONTEXT`)}."""
    out: dict[str | None, set[float]] = {cid: _json_numbers(c) for cid, c in doc["checks"].items()}
    out[None] = _json_numbers({k: doc[k] for k in CONTEXT if k in doc})
    return out


def _quotes(value: float, decimals: int, percent: bool, numbers: set[float]) -> bool:
    for j in numbers:
        for shown in (j, j * 100, j / 100) if percent or decimals else (j, j * 100):
            if abs(round(shown, decimals) - value) < 10 ** -(decimals + 6):
                return True
    return False


def _misquoted(text: str, numbers: dict[str | None, set[float]], scope: str | None = None) -> list[str]:
    """The figures of `text` that the file does not hold for the check they belong to: the check of the row or column
    they sit in (`scope`), or the last check the text names before them; the file's `CONTEXT` holds for any of them."""
    clean = _clean(text)
    named = [(m.start(), m.group(1)) for m in CHECK_ID.finditer(clean)]
    wrong = []
    for value, decimals, percent, written, start in _figures(text):
        cid = scope
        for pos, c in named:
            if pos >= start:
                break
            cid = c
        if not _quotes(value, decimals, percent, numbers.get(cid, set()) | numbers[None]):
            wrong.append(f"{written} (under {cid or 'no check'})")
    return wrong


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _bare(cell: str) -> str:
    return re.sub(r"[*_`]", "", cell).strip()


def _row_check(cell: str) -> str | None:
    m = CHECK_ID.match(_bare(cell))
    return m.group(1) if m else None


def _tables(text: str) -> list[list[str]]:
    """The Markdown tables of a page, each as its lines (header first, the separator dropped)."""
    tables, current = [], []
    for line in text.splitlines():
        if line.lstrip().startswith("|"):
            if not re.fullmatch(r"\s*\|?[\s:|-]+\|?\s*", line):
                current.append(line)
        elif current:
            tables.append(current)
            current = []
    if current:
        tables.append(current)
    return tables


def _table_quotes(text: str, market: str) -> list[tuple[str, str, str | None]]:
    """(where, text, the check it belongs to) for the market's row in every table that lists markets by row, and each
    cell of its column in every table that lists them by column (the check its row names)."""
    name, out = _name(market), []
    for table in _tables(text):
        header = [_bare(c) for c in _cells(table[0])]
        if name in header:
            col = header.index(name)
            for row in table[1:]:
                cells = _cells(row)
                if col < len(cells):
                    out.append((f"column {name}, row '{_bare(cells[0])}'", cells[col], _row_check(cells[0])))
        for row in table[1:]:
            cells = _cells(row)
            if cells and _bare(cells[0]) == name:
                out.append((f"row {name}", " | ".join(cells[1:]), None))
    return out


def _paragraphs(text: str) -> list[str]:
    """A page's paragraphs: split at blank lines, and at a blockquote's empty `>` lines."""
    return re.split(r"\n\s*(?:>\s*)?\n", text)


def _page_quotes(text: str) -> list[tuple[str, str, str | None]]:
    """(where, text, the check it belongs to) for a market page's own verification and status text: sections whose
    heading is about them, paragraphs that open with such a bold lead, and every row of a table that lists checks."""
    out, lines = [], text.splitlines()
    i = 0
    while i < len(lines):
        m = re.match(r"(#+)\s+(.*)", lines[i])
        if m and SECTION.search(m.group(2)):
            level, j = len(m.group(1)), i + 1
            while j < len(lines) and not re.match(rf"#{{1,{level}}}\s", lines[j]):
                j += 1
            prose = [line for line in lines[i + 1:j] if not line.lstrip().startswith("|")]  # tables: below
            out.append((f"section '{m.group(2).strip()}'", "\n".join(prose), None))
            i = j
            continue
        i += 1
    for para in _paragraphs(text):
        lead = re.match(r"\s*(?:>\s*)?\*\*([^*]+)\*\*", para)
        if lead and LEAD.search(lead.group(1)):
            out.append((f"paragraph '{lead.group(1).strip()}'", para, None))
    for table in _tables(text):
        header = [_bare(c).lower() for c in _cells(table[0])]
        if header and header[0] in {"check", "checks"}:
            cols = [i for i, h in enumerate(header) if h in RESULT_COLUMNS]
            for row in table[1:]:
                cells = _cells(row)
                out += [(f"table of checks, row '{_bare(cells[0])}'", cells[i], _row_check(cells[0]))
                        for i in cols if i < len(cells)]
    return out


def _read(path: Path) -> str:
    return COMMENT.sub("", path.read_text())


def _cases():
    readme, index, data = ROOT / "README.md", PAGES / "index.md", PAGES / "data.md"
    for market in _markets():
        page, guide = PAGES / f"{market}.md", _guide(market)
        places = [(readme, w, t, s) for w, t, s in _table_quotes(_read(readme), market)]
        for shared in (index, data):
            if shared.is_file():
                places += [(shared, w, t, s) for w, t, s in _table_quotes(_read(shared), market)]
        for own in (page, guide):
            if own.is_file():
                places += [(own, w, t, s) for w, t, s in _page_quotes(_read(own))]
        yield market, places


@pytest.mark.parametrize("market", _markets())
def test_every_figure_a_page_quotes_is_in_the_markets_verification_json(market):
    places = dict(_cases())[market]
    verification = _verification(market)
    numbers = _scoped_numbers(verification) if verification is not None else {None: set()}
    wrong = []
    for path, where, text, scope in places:
        for written in _misquoted(text, numbers, scope):
            wrong.append(f"{path.relative_to(ROOT)} ({where}): {written}")
    if verification is None:
        assert not wrong, (f"no markets/{market}/verification.json is committed, so the pages quote no measured figure "
                           f"for {_name(market)} (write 'not measured yet'): " + "; ".join(wrong))
    else:
        assert not wrong, (f"figures quoted for {_name(market)} that markets/{market}/verification.json does not hold "
                           f"for the check they belong to (at the precision shown): " + "; ".join(wrong))


def test_the_index_prose_about_the_measurement_quotes_the_files():
    """The index's paragraphs about what was measured name several markets at once: each figure is a figure of the
    check named before it (or of the measurement as a whole) in one of the markets' files."""
    docs = [d for d in (_verification(m) for m in _markets()) if d is not None]
    numbers: dict[str | None, set[float]] = {}
    for doc in docs:
        for cid, values in _scoped_numbers(doc).items():
            numbers.setdefault(cid, set()).update(values)
    text = _read(PAGES / "index.md")
    wrong = []
    for para in _paragraphs(text):
        for item in re.split(r"\n(?=- )", para):  # a list's items one by one
            lead = re.match(r"\s*(?:>\s*)?(?:- )?\*\*([^*]+)\*\*", item)
            if lead and LEAD.search(lead.group(1)):
                wrong += [f"'{lead.group(1).strip()}': {w}" for w in _misquoted(item, numbers)]
    assert not wrong, "figures in the index's prose that no market's file holds for that check: " + "; ".join(wrong)


def test_the_check_finds_figures_where_pages_put_them():
    """The extraction itself, on a made-up page: a row, a column, a verification section and a bold-led paragraph."""
    page = ("| Market | Status |\n|---|---|\n| **ZZ** | 0.951 of 54,100; 99.2% placed; 345 kV; EIA-860; 2026 |\n\n"
            "| Check | ZZ | YY |\n|---|---|---|\n| N2 | 0.951 | 0.5 |\n")
    quotes = _table_quotes(page, "zz")
    figures = [f[3] for _, t, _ in quotes for f in _figures(t)]
    assert figures == ["0.951", "54,100", "99.2%", "0.951"], figures
    assert [s for _, _, s in quotes] == [None, "N2"]  # a column's cell belongs to its row's check
    assert _quotes(99.2, 1, True, {0.992}) and _quotes(54100, 0, False, {54100.0}) and _quotes(0.95, 2, False, {0.951})
    assert not _quotes(0.96, 2, False, {0.951}) and not _quotes(31, 0, False, {30.0})
    own = ("# ZZ\n\nIntro 12.\n\n## Verification\n\nN1 0.97 on 2026-11-30, `--hour 7`; bar ≥ 0.90, within 10%.\n\n"
           "| Check | Bar | Result |\n|---|---|---|\n| G1 placed within 25 km | 95% by MW | 99.2% |\n\n## Rules\n\nCap 1,000.\n")
    assert [f[3] for _, t, _ in _page_quotes(own) for f in _figures(t)] == ["0.97", "10%", "99.2%"]
    para = "> **Verification** (from the file): 31 limits relaxed, 0.96-1.08 by class, on 2026-11-30.\n>\n> Other 5.\n"
    assert [f[3] for _, t, _ in _page_quotes(para) for f in _figures(t)] == ["31", "0.96", "1.08"]
    assert [f[3] for f in _figures("below 0.9 pu")] == [] and [f[3] for f in _figures("over 54,100", True)] == ["54,100"]
    assert [f[3] for f in _figures("at most 0.951, over 30°")] == ["0.951", "30"]
    assert [f[0] for f in _figures("net export -760 MW, 2026-10-10, N1-N4, 1-2")] == [-760.0]
    # a figure belongs to the check named before it, else to the row's check; the file's context holds for any
    numbers = {"L2": {-760.375, 138.0}, "S3": {194.0, 50.0}, None: {28889.971}}
    assert _misquoted("L2 fails: -760 vs 138 MW; S3: 194 relaxed, 50 in its area; 28,890 MW kept", numbers) == []
    assert _misquoted("S3: 138 relaxed", numbers) == ["138 (under S3)"]
    assert _misquoted("50 relaxed", numbers, "S3") == [] and _misquoted("50 relaxed", numbers) == ["50 (under no check)"]


def test_pages_name_only_markets_this_tree_holds():
    pages = [ROOT / "README.md", *sorted(PAGES.glob("*.md"))]
    missing = []
    for page in pages:
        text = _read(page)
        # a path in this repository (not a data folder such as <CHATLMP_DATA>/markets/east/)
        for folder in sorted(set(re.findall(r"(?:(?<![\w/>}.$-])|(?<=\.\./))markets/([a-z0-9_-]+)/", text))):
            if not (MARKETS / folder).is_dir():
                missing.append(f"{page.relative_to(ROOT)}: markets/{folder}/")
        for other in sorted(set(re.findall(r"docs/markets/([a-z0-9_-]+)\.md", text))
                            | set(re.findall(r"\]\(([a-z0-9_-]+)\.md\)", text) if page.parent == PAGES else [])):
            if not (PAGES / f"{other}.md").is_file():
                missing.append(f"{page.relative_to(ROOT)}: docs/markets/{other}.md")
    assert not missing, "pages name a market folder or page this tree does not hold: " + "; ".join(missing)


def _label_pages() -> list[Path]:
    return [ROOT / "README.md", *sorted(PAGES.glob("*.md")), *(g for m in _markets() if (g := _guide(m)).is_file())]


def test_a_page_that_prints_the_matched_label_says_what_it_does_not_mean():
    bare = [str(p.relative_to(ROOT)) for p in _label_pages()
            if LABEL.search(_read(p)) and not LABEL_MEANING.search(_flat(_read(p)))]
    assert not bare, ("these pages print the label 'matched' without saying what it does not mean ('Matched means the "
                      "case is consistent with the public data it was built from … It does not mean its topology, "
                      "impedances, ratings, flows or prices match the ISO's'): " + ", ".join(bare))


def test_no_page_says_a_measured_market_is_unmeasured():
    wrong = []
    for market in _markets():
        if _verification(market) is None:
            continue
        for path in (PAGES / f"{market}.md", _guide(market)):
            if path.is_file():
                wrong += [f"{path.relative_to(ROOT)}: {m.group(0)!r}" for m in STALE.finditer(_flat(_read(path)))]
    assert not wrong, ("a market with a committed verification.json is said to be unmeasured or unpublished: "
                       + "; ".join(wrong))


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"(?m)^>\s?", "", text.replace("**", "")))


def _check_rows(text: str, column: str) -> dict[str, str]:
    """{check id: cell} from the page's tables of checks (first column `N1 …`), the cell under `column`."""
    rows = {}
    for table in _tables(text):
        header = [_bare(c).lower() for c in _cells(table[0])]
        if not header or header[0] not in {"check", "checks"} or column.lower() not in header:
            continue
        col = header.index(column.lower())
        for row in table[1:]:
            cells = _cells(row)
            cid = _row_check(cells[0])
            if cid and col < len(cells):
                rows[cid] = _bare(cells[col])
    return rows


def _states(status: str, cell: str) -> bool:
    """Whether a result cell opens as the file's status says (a reported figure: with "reported" or the figure, never
    a verdict)."""
    c = cell.lower()
    if status == "reported":
        return c.startswith("reported") or not c.startswith(VERDICTS)
    return c.startswith(STATUS_WORDS[status])


def _own_area(cell: str, n: int) -> bool:
    """Whether a cell gives the market's own-area count `n` (0 written "none" or "0")."""
    if n == 0:
        return bool(re.search(r"\bnone\b|(?<![\d.,])0(?![\d.,])", cell))
    return bool(re.search(rf"(?<![\d.,]){n:,}(?![\d.,])", cell))


def _shared_solve(doc: dict) -> dict[str, int]:
    """{S1, S3: the market's own-area count} when the file's S1 and S3 are one solve of a whole interconnection."""
    if doc["case"].get("kind") != "network":
        return {}
    s1, s3 = (doc["checks"][c]["figures"].get("market_area") or {} for c in SHARED_SOLVE)
    return {"S1": s1.get("branches_over_angle"), "S3": s3.get("violations")} if s1 and s3 else {}


def _unjudged(doc: dict) -> dict[str, str]:
    """{figures block: the footprint it is about} for the blocks a file reports beside the market's own, never judged."""
    return {k: k.split("_")[0].capitalize() for c in doc["checks"].values() for k, v in (c.get("figures") or {}).items()
            if isinstance(v, dict) and v.get("judged") is False}


def _reproduce_blocks(text: str) -> str:
    """The page's code blocks as one line each: continuation lines joined, whitespace collapsed."""
    blocks = re.findall(r"```[^\n]*\n(.*?)```", text, re.S)
    return "\n".join(re.sub(r"\s+", " ", b.replace("\\\n", " ")).strip() for b in blocks)


@pytest.mark.parametrize("market", MEASURED)
def test_a_measured_market_has_its_verification_json(market):
    doc = _verification(market)
    assert doc is not None, f"markets/{market}/verification.json is missing"
    assert doc["schema_version"] >= 2 and doc["market"] == market, (doc["schema_version"], doc["market"])
    assert tuple(doc["checks"]) == CHECK_IDS, list(doc["checks"])
    # committed files carry no price comparison: "verified" is a label earned only on your own machine
    assert doc["publishable"] is True and doc["local_only"] is False and doc["labels"]["verified"] is False
    assert doc["checks"]["P1"]["status"] != "pass" and doc.get("notice")
    assert all(doc["checks"][c]["status"] in STATUS_WORDS or doc["checks"][c]["status"] == "reported" for c in CHECK_IDS)


@pytest.mark.parametrize("market", MEASURED)
def test_the_markets_page_states_every_check_as_its_file_does(market):
    doc, name = _verification(market), _name(market)
    if doc is None:
        pytest.skip(f"no markets/{market}/verification.json (the test above fails)")
    text = _read(PAGES / f"{market}.md")
    rows = _check_rows(text, "result")
    wrong = []
    for cid in CHECK_IDS:
        status, cell = doc["checks"][cid]["status"], rows.get(cid)
        if cell is None:
            wrong.append(f"{cid}: no row in the page's table of checks (a 'Result' column)")
        elif not _states(status, cell):
            wrong.append(f"{cid}: the file says {status}, the page says {cell[:60]!r}")
        elif cid in doc["labels"].get("by_construction", []) and "by construction" not in cell:
            wrong.append(f"{cid}: passes by construction in the file, and the page does not say so")
    for cid, n in _shared_solve(doc).items():
        cell = rows.get(cid, "")
        if "shared" not in cell.lower() or not _own_area(cell, n):
            wrong.append(f"{cid}: one solve of the whole interconnection: the cell says it is shared and gives the "
                         f"market's own area ({n})")
    assert not wrong, f"docs/markets/{market}.md against markets/{market}/verification.json: " + "; ".join(wrong)
    flat = _flat(text)
    label = doc["labels"]["label"]
    assert re.search(rf"(?:{name} is|Verdict:) {re.escape(label)}\b", flat), \
        f"the page does not state the label: '{name} is {label}'"
    assert f"does not mean its topology, impedances, ratings, flows or prices match {name}'s" in flat
    if "cannot be matched" in (doc.get("ceiling") or ""):
        assert "cannot be matched" in flat, "the verifier says this market cannot be matched; the page must say so"
    for block, footprint in _unjudged(doc).items():
        assert "never judged" in flat, f"{block}: the file reports it beside the market's own, never judged"
        assert not re.search(rf"\b{footprint}\b[^.;|]{{0,80}}\bnot measured\b", flat), \
            f"the page calls the {footprint} 'not measured', while the file reports its figures, never judged"
    if market in SHARED_VERIFIER:
        assert doc["reproduce"]["command"] in _reproduce_blocks(text), \
            f"the page does not give the command that reproduces its figures (the file's reproduce.command)"


def test_the_index_and_readme_state_each_markets_label_and_checks_as_its_file_does():
    docs = {m: _verification(m) for m in MEASURED}
    names = [_name(m) for m in SHARED_VERIFIER]
    index = _read(PAGES / "index.md")
    tables = [t for t in _tables(index) if all(n in [_bare(c) for c in _cells(t[0])] for n in names)]
    assert len(tables) == 1, "the index has one table with a column per market the shared verifier measures"
    ercot = [t for t in _tables(index) if [_bare(c) for c in _cells(t[0])][1:] == ["ERCOT"]]
    assert len(ercot) == 1, "the index has one table of ERCOT's checks"
    wrong = []
    for table, markets, by_words in ((tables[0], SHARED_VERIFIER, False), (ercot[0], ("ercot",), True)):
        header = [_bare(c) for c in _cells(table[0])]
        rows = {_bare(_cells(r)[0]).split(" ")[0]: _cells(r) for r in table[1:]}
        for market in markets:
            doc, name = docs[market], _name(market)
            col = header.index(name)
            if doc is None:
                wrong.append(f"{name}: no verification.json")
                continue
            for cid in CHECK_IDS:
                status, cell = doc["checks"][cid]["status"], _bare(rows[cid][col]) if cid in rows else None
                if cell is None:
                    wrong.append(f"index: no row {cid}")
                elif by_words and not _states(status, cell):
                    wrong.append(f"index {name} {cid}: the file says {status}, the cell says {cell!r}")
                elif not by_words and status in STATUS_MARKS and not cell.startswith(STATUS_MARKS[status]):
                    wrong.append(f"index {name} {cid}: the file says {status}, the cell says {cell!r}")
                elif cid in doc["labels"].get("by_construction", []) and "by construction" not in cell:
                    wrong.append(f"index {name} {cid}: passes by construction in the file, and the cell does not say so")
            for cid, n in _shared_solve(doc).items():
                cell = _bare(rows[cid][col]) if cid in rows else ""
                if "shared" not in cell.lower() or not _own_area(cell, n):
                    wrong.append(f"index {name} {cid}: say the solve is shared and give the market's own area ({n})")
            if _bare(rows.get("Label", [""] * len(header))[col]) != doc["labels"]["label"]:
                wrong.append(f"index {name}: the label row does not read {doc['labels']['label']!r}")
            if _bare(rows.get("Blocking", [""] * len(header))[col]) != ", ".join(doc["labels"]["blocking"]):
                wrong.append(f"index {name}: the blocking row does not read {', '.join(doc['labels']['blocking'])!r}")
    readme = _read(ROOT / "README.md")
    for market in MEASURED:
        doc, name = docs[market], _name(market)
        row = next((_cells(r) for t in _tables(readme) for r in t[1:] if _bare(_cells(r)[0]) == name), None)
        if row is None or doc is None:
            wrong.append(f"README: no row for {name}")
            continue
        matched, verified = (_bare(c).lower() for c in row[2:4])
        if not matched.startswith("yes" if doc["labels"]["matched"] else "no"):
            wrong.append(f"README {name}: Matched reads {matched[:40]!r}, the file says {doc['labels']['label']!r}")
        if doc["labels"]["verified"] or not verified.startswith(("no", "never")):
            wrong.append(f"README {name}: Verified reads {verified[:40]!r}")
        text = _clean(" | ".join(row[2:4]))
        named = set(CHECK_ID.findall(text))
        missing = [c for c in doc["labels"]["blocking"] if c not in named]
        if missing:
            wrong.append(f"README {name}: the checks that block it are not all named: {', '.join(missing)}")
        for cid in doc["labels"].get("by_construction", []):
            if not re.search(rf"\b{cid}\b[^;|]{{0,80}}by construction", text):
                wrong.append(f"README {name}: {cid} passes by construction, and the row does not say so")
        for cid in _shared_solve(doc):
            if not re.search(rf"\b{cid}\b[^;|]{{0,120}}\bshared\b", text):
                wrong.append(f"README {name}: {cid} is one solve of the whole interconnection; say it is shared")
    for market in MEASURED:
        doc = docs[market]
        if doc is not None:
            for block, footprint in _unjudged(doc).items():
                for where, text in (("index", index), ("README", readme)):
                    if re.search(rf"\b{footprint}\b[^.;|]{{0,80}}\bnot measured\b", _flat(text)):
                        wrong.append(f"{where}: {_name(market)}'s {footprint} called 'not measured' ({block} is "
                                     "reported, never judged)")
    assert not wrong, "; ".join(wrong)
