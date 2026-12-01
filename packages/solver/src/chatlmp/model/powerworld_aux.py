"""Reader for PowerWorld `.AUX` DATA sections (the parts Chat LMP needs).

An AUX file is a sequence of blocks:

    DATA (ObjectType, [Field1,Field2,...], ...)
    {
       value value "quoted value" ...
    }

The same object type can appear in several blocks with different field lists (e.g. Bus with full data,
later Bus with only [BusNum,BusMCMW]); `read_aux` returns every block so callers can merge by key.

Headers start a line (after any indent), so a comment that mentions `DATA (` is not one. A block ends at the first
line that starts with `}` (indented or not; the rest of that line is ignored), or at `{}` on one line. A block that
never opens, or does not close before the next header or the end of the file (a truncated file), is a `ValueError`
naming the block and its line.
"""
from __future__ import annotations

import re
import shlex
from pathlib import Path

_HEADER = re.compile(r"^DATA\s*\(\s*(\w+)\s*,\s*\[(.*?)\]", re.S)
_CLOSE = re.compile(r"\n[ \t]*\}")
_START = re.compile(r"^[ \t]*DATA \(", re.M)  # a header starts a line
_EMPTY = re.compile(r"\{[ \t]*\}")


def _line(text: str, at: int) -> int:
    return text.count("\n", 0, at) + 1


def read_aux(path: str | Path, objects: set[str] | None = None) -> list[tuple[str, list[dict]]]:
    path = Path(path)
    text = path.read_text(errors="replace")
    blocks: list[tuple[str, list[dict]]] = []
    pos = 0
    while True:
        m = _START.search(text, pos)
        if m is None:
            break
        start = m.end() - len("DATA (")
        nxt = _START.search(text, m.end())
        limit = nxt.start() if nxt is not None else len(text)
        what = text[start:text.find("\n", start) if "\n" in text[start:] else len(text)].strip()[:60]
        brace = text.find("{", start, limit)
        if brace < 0:
            raise ValueError(f"{path.name}: the block at line {_line(text, start)} ({what}) has no opening {{")
        empty = _EMPTY.match(text, brace)
        close = None if empty else _CLOSE.search(text, brace, limit)
        if empty is None and close is None:
            after = (f"before the next block at line {_line(text, nxt.start())}" if nxt is not None
                     else "before the file ends")
            raise ValueError(f"{path.name}: the block at line {_line(text, start)} ({what}) has no closing }} {after}")
        end, pos = (brace + 1, empty.end()) if empty else (close.start(), close.end())
        header = text[start:brace]
        hm = _HEADER.match(header)
        if not hm:
            continue
        obj = hm.group(1)
        if objects is not None and obj not in objects:
            continue
        fields = [f.strip() for f in hm.group(2).replace("\n", " ").split(",") if f.strip()]
        rows = []
        pending: list[str] = []
        for raw in text[brace + 1 : end].splitlines():
            raw = raw.strip()
            if not raw or raw.startswith("//"):
                continue
            try:
                toks = shlex.split(raw, posix=True)
            except ValueError:
                toks = raw.split()
            pending.extend(toks)
            if len(pending) >= len(fields):
                rows.append(dict(zip(fields, pending[: len(fields)])))
                pending = []
        blocks.append((obj, rows))
    return blocks


def to_float(v: str, default: float = float("nan")) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default
