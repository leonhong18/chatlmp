"""The result every adapter returns: the file's header, its typed records, and what was found wrong with it."""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .files import FileName, Header, ParseError, parse_name


@dataclass(frozen=True)
class Parsed:
    """One parsed report file.

    - `name`: the file name; `file`: its parsed name (None when the name is not IESO's, as in a test's temp file).
    - `header`: what the file says about itself.
    - `records`: the typed records, in file order.
    - `issues`: what is wrong but still readable (a missing hour, a missing reference row, a partial version).
      A strict parse (the default) raises `ParseError` instead of returning any issue.
    - `partial`: the file is a version still being filled (an hourly real-time file before its last interval).
    """

    name: str
    report: str
    header: Header
    file: FileName | None
    records: tuple[Any, ...]
    issues: tuple[str, ...] = ()
    partial: bool = False
    meta: dict = field(default_factory=dict, compare=False)

    @property
    def version(self) -> str | None:
        return self.file.label if self.file else None


def finish(path: Path | str, report: str, header: Header, records: Iterable, issues: Iterable[str], strict: bool,
           partial: bool = False, reports: Iterable[str] = (), **meta) -> Parsed:
    """The adapter's result. `reports`: the reports this adapter reads; another report's file is refused."""
    name = Path(path).name
    allowed = tuple(reports)
    if allowed and report not in allowed:
        raise ParseError(f"{name}: a {report or 'unknown'} file, where this adapter reads {', '.join(allowed)}")
    try:
        fname = parse_name(name)
    except ParseError:
        fname = None
    if fname is not None and fname.report != report:
        raise ParseError(f"{name}: a {fname.report} file given to the {report} adapter")
    issues = tuple(issues)
    if strict and issues:
        raise ParseError(f"{name}: " + "; ".join(issues[:5]) + (f"; and {len(issues) - 5} more" if len(issues) > 5
                                                                 else ""))
    return Parsed(name, report, header, fname, tuple(records), issues, partial, dict(meta))


def file_day(path: Path | str):
    try:
        return parse_name(Path(path).name).day
    except ParseError:
        return None
