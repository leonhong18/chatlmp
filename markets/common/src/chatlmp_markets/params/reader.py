"""Read and validate market parameter CSVs: `params/*.csv` in each market package.

The format (frozen; docs/interfaces.md "Parameter tables"):

- Columns, exactly and in this order: `key, value, unit, effective_from, effective_to, doc, version, section, url,
  confidence, note`. UTF-8 (a byte-order mark is accepted); the usual CSV quoting.
- One row per `(key, effective_from)`, across all of a market's files.
- `effective_from` and `effective_to` are ISO days (YYYY-MM-DD), the market's operating days. `effective_to` is the
  last day the value applies, inclusive; empty means still in force. A row may also end on the day the next one
  starts (`effective_to` = the next `effective_from`): the later row takes over that day. Any other overlap of two
  rows of one key is refused; a gap between them is a warning (no value on those days).
- `doc`, `version` and `section` are required (every value is cited); `url` is optional.
- `confidence` is high, medium or low.
- A header cell after those columns that starts `notice:` is the table's notice (a rights holder's notice that must
  travel with its content, IESO's for one): it is no column, rows do not fill it, and it is kept (`file_notices`,
  `ParamTable.notices`) and printed with the rows. Any other extra header cell is ignored with a warning.
- An issue names its file by the name inside the folder read (`caps.csv`), or by the path as given for a file named
  on its own, never by a path the reader made absolute.
- `value` is parsed: `true`/`false` → bool, an integer → int, a decimal or exponent number → float, a JSON array or
  object (`[...]`, `{...}`) → its value, anything else → the text as written. Empty is allowed with a warning (None).
  A number that is not finite (`1e999`, or JSON's `NaN` and `Infinity`, anywhere in an array or object) is refused:
  a typo must not become an infinite band that resolves silently.
"""
from __future__ import annotations

import csv
import io
import json
import math
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Literal

from ..model import Citation, ModelError, Param

COLUMNS = ("key", "value", "unit", "effective_from", "effective_to", "doc", "version", "section", "url",
           "confidence", "note")
CONFIDENCE = ("high", "medium", "low")
NOTICE = "notice:"  # an extra header cell that carries the table's notice (module docstring)

_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_INT = re.compile(r"^[+-]?\d+$")
_FLOAT = re.compile(r"^[+-]?(\d+\.\d*|\.\d+|\d+)([eE][+-]?\d+)?$")
_GROUPED = re.compile(r"^[+-]?(\$?\d{1,3}(,\d{3})+|\$\d+)(\.\d+)?$")  # "1,000", "$1,000", "$500"


@dataclass(frozen=True)
class Issue:
    """One finding: an `error` refuses the table, a `warning` does not."""

    level: Literal["error", "warning"]
    path: str
    line: int  # 1-based line of the row in its file (1 is the header); 0 for the file or the whole table
    key: str
    message: str

    def __str__(self) -> str:
        where = f"{self.path}:{self.line}" if self.line else self.path
        return f"{where}: {self.level}: {self.key + ': ' if self.key else ''}{self.message}"


class ParamError(ValueError):
    """A parameter table that cannot load: every error found (`issues`), not just the first."""

    def __init__(self, issues: list[Issue]):
        self.issues = issues
        errors = [i for i in issues if i.level == "error"]
        head = "\n".join(str(i) for i in errors[:20])
        more = f"\n... and {len(errors) - 20} more" if len(errors) > 20 else ""
        super().__init__(f"{len(errors)} error(s) in the parameter table:\n{head}{more}")


class NotFinite(ValueError):
    """A parameter value that parses to a number that is not finite."""


def _finite_float(text: str) -> float:
    v = float(text)
    if not math.isfinite(v):
        raise NotFinite(f"{text!r} is not a finite number")
    return v


def _no_constant(name: str):
    raise NotFinite(f"{name} is not a finite number")


def parse_value(text: str) -> Any:
    """A CSV `value` cell as its Python value (rules in the module docstring). Raises `NotFinite` for a number that is
    not finite, and `json.JSONDecodeError` for a malformed JSON value."""
    s = text.strip()
    if s == "":
        return None
    low = s.lower()
    if low in ("true", "false"):
        return low == "true"
    if _INT.match(s):
        return int(s)
    if _FLOAT.match(s):
        return _finite_float(s)
    if s[0] in "[{":
        return json.loads(s, parse_float=_finite_float, parse_constant=_no_constant)
    return s


def parse_day(text: str) -> date:
    s = text.strip()
    if not _DAY.match(s):
        raise ValueError(f"{text!r} is not an ISO day (YYYY-MM-DD)")
    return date.fromisoformat(s)


@dataclass(frozen=True)
class Row:
    """A parsed row with where it came from."""

    param: Param
    path: str
    line: int


def _is_notice(cell: str) -> bool:
    return cell.strip().lower().startswith(NOTICE)


def file_notices(path: Path | str, text: str | None = None) -> list[str]:
    """The notices a CSV's header carries (`notice: ...` cells after the columns), each without its `notice:` label;
    empty when there is none or the file cannot be read (`read_file` reports that)."""
    try:
        raw = text if text is not None else Path(path).read_text(encoding="utf-8-sig")
        header = next(csv.reader(io.StringIO(raw.lstrip("﻿"), newline="")))
    except (OSError, UnicodeDecodeError, StopIteration, csv.Error):
        return []
    return [h.strip()[len(NOTICE):].strip() for h in header[len(COLUMNS):] if _is_notice(h)]


def read_file(path: Path | str, market: str, text: str | None = None, label: str | None = None
              ) -> tuple[list[Row], list[Issue]]:
    """The rows of one CSV file and the issues found in it on its own (overlaps across rows are `check_rows`').
    `label` names the file in its issues and rows (default: the path as given)."""
    path = Path(path)
    name = label if label is not None else str(path)
    issues: list[Issue] = []
    rows: list[Row] = []
    try:
        raw = text if text is not None else path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as e:
        return [], [Issue("error", name, 0, "", f"cannot read: {e}")]
    if raw.startswith("﻿"):
        raw = raw[1:]
    reader = csv.reader(io.StringIO(raw, newline=""))
    try:
        header = next(reader)
    except StopIteration:
        return [], [Issue("error", name, 0, "", "empty file (no header)")]
    except csv.Error as e:
        return [], [Issue("error", name, 1, "", f"unreadable CSV: {e}")]
    header = [h.strip() for h in header]
    if tuple(header[: len(COLUMNS)]) != COLUMNS:
        return [], [Issue("error", name, 1, "", f"header must be exactly {', '.join(COLUMNS)} (in that order); "
                                                f"found {', '.join(header)}")]
    extra = [h for h in header[len(COLUMNS):] if not _is_notice(h)]
    if extra:
        issues.append(Issue("warning", name, 1, "", f"extra columns ignored: {', '.join(extra)}"))
    try:
        for row in reader:
            line = reader.line_num
            if not any(c.strip() for c in row):
                continue  # a blank line
            if len(row) < len(COLUMNS):
                issues.append(Issue("error", name, line, row[0].strip() if row else "",
                                    f"{len(row)} fields; the header has {len(COLUMNS)}"))
                continue
            cell = {c: row[i] for i, c in enumerate(COLUMNS)}
            key = cell["key"].strip()
            bad = []
            if not key:
                bad.append("empty key")
            elif any(ch.isspace() for ch in key):
                bad.append("key contains whitespace")
            try:
                value = parse_value(cell["value"])
            except NotFinite as e:
                bad.append(f"value {cell['value'].strip()!r}: {e}; write a finite number")
                value = None
            except json.JSONDecodeError as e:
                bad.append(f"value looks like JSON but does not parse: {e}")
                value = None
            if value is None and not bad:
                issues.append(Issue("warning", name, line, key, "empty value (None)"))
            if isinstance(value, str) and _GROUPED.match(value):
                issues.append(Issue("warning", name, line, key, f"value {value!r} is text; write numbers without "
                                                                "thousands separators or currency signs"))
            frm = to = None
            try:
                frm = parse_day(cell["effective_from"])
            except ValueError as e:
                bad.append(f"effective_from: {e}")
            if cell["effective_to"].strip():
                try:
                    to = parse_day(cell["effective_to"])
                except ValueError as e:
                    bad.append(f"effective_to: {e}")
            conf = cell["confidence"].strip().lower()
            if conf not in CONFIDENCE:
                bad.append(f"confidence {cell['confidence']!r}: must be one of {', '.join(CONFIDENCE)}")
            for c in ("doc", "version", "section"):
                if not cell[c].strip():
                    bad.append(f"{c} is empty (every value is cited: doc, version, section)")
            url = cell["url"].strip() or None
            if url and not url.startswith(("http://", "https://")):
                issues.append(Issue("warning", name, line, key, f"url {url!r} is not http(s)"))
            if bad:
                issues.extend(Issue("error", name, line, key, m) for m in bad)
                continue
            try:
                cite = Citation(cell["doc"].strip(), cell["version"].strip(), cell["section"].strip(), url)
                p = Param(market=market, key=key, value=value, effective_from=frm, effective_to=to, cite=cite,
                          confidence=conf, note=cell["note"].strip(), unit=cell["unit"].strip())
            except ModelError as e:
                issues.append(Issue("error", name, line, key, str(e)))
                continue
            rows.append(Row(p, name, line))
    except csv.Error as e:
        issues.append(Issue("error", name, reader.line_num, "", f"unreadable CSV: {e}"))
    return rows, issues


def check_rows(rows: Iterable[Row]) -> list[Issue]:
    """Issues across rows: a repeated (key, effective_from), overlapping ranges (invariant 1), gaps, mixed units."""
    issues: list[Issue] = []
    by_key: dict[str, list[Row]] = {}
    for r in rows:
        by_key.setdefault(r.param.key, []).append(r)
    for key, rs in by_key.items():
        rs.sort(key=lambda r: (r.param.effective_from, r.path, r.line))
        for a, b in zip(rs, rs[1:]):
            pa, pb = a.param, b.param
            if pa.effective_from == pb.effective_from:
                issues.append(Issue("error", b.path, b.line, key, f"a second row for effective_from "
                                    f"{pb.effective_from} (the first is {a.path}:{a.line})"))
            elif pa.effective_to is None:
                issues.append(Issue("error", a.path, a.line, key, f"open-ended (no effective_to) but a later row "
                                    f"starts {pb.effective_from} ({b.path}:{b.line}): set effective_to to "
                                    f"{pb.effective_from - timedelta(days=1)}"))
            elif pa.effective_to > pb.effective_from:
                issues.append(Issue("error", b.path, b.line, key, f"range {pb.effective_from}..{pb.effective_to or ''} "
                                    f"overlaps {pa.effective_from}..{pa.effective_to} ({a.path}:{a.line})"))
            elif pa.effective_to + timedelta(days=1) < pb.effective_from:
                issues.append(Issue("warning", b.path, b.line, key, f"no value from "
                                    f"{pa.effective_to + timedelta(days=1)} to "
                                    f"{pb.effective_from - timedelta(days=1)} (a gap)"))
        units = {r.param.unit for r in rs}
        if len(units) > 1:
            issues.append(Issue("warning", rs[-1].path, rs[-1].line, key,
                                f"rows give different units: {', '.join(sorted(units))}"))
    return issues


def files(source: Path | str | Iterable[Path | str]) -> list[Path]:
    """The CSV files of `source`: a directory's `*.csv` (not recursive, name order), one file, or a list."""
    if isinstance(source, (str, Path)):
        p = Path(source)
        return sorted(p.glob("*.csv")) if p.is_dir() else [p]
    return [Path(s) for s in source]


def _labels(source: Path | str | Iterable[Path | str]) -> list[tuple[Path, str]]:
    """(path, the name its issues give it) per file of `source`: a folder's files by their names inside it, a file named
    on its own by the path as given."""
    if isinstance(source, (str, Path)) and Path(source).is_dir():
        return [(p, p.name) for p in files(source)]
    return [(p, str(p)) for p in files(source)]


def notices(source: Path | str | Iterable[Path | str]) -> list[str]:
    """Every distinct notice the files of `source` carry in their headers (`file_notices`), in file order."""
    return list(dict.fromkeys(n for p in files(source) for n in file_notices(p)))


def read(source: Path | str | Iterable[Path | str], market: str) -> tuple[list[Row], list[Issue]]:
    """Every row of `source` and every issue, file and cross-row ones together."""
    rows: list[Row] = []
    issues: list[Issue] = []
    labelled = _labels(source)
    if not labelled:
        where = Path(source).name if isinstance(source, (str, Path)) else "the files given"
        issues.append(Issue("error", where or str(source), 0, "", "no parameter CSV files found"))
    for p, label in labelled:
        r, i = read_file(p, market, label=label)
        rows += r
        issues += i
    return rows, issues + check_rows(rows)
