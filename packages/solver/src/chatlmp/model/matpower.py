"""A small, strict MATPOWER `.m` reader (version 2 case format).

Reads numeric matrices (`mpc.bus`, `mpc.gen`, `mpc.branch`, `mpc.gencost`), scalars (`mpc.baseMVA`) and
string cell arrays (`mpc.bus_name`). Comments (`%`) are stripped; rows may end in `;` or a newline.
"""
from __future__ import annotations

import re
from pathlib import Path

import numpy as np

_ASSIGN = re.compile(r"^\s*mpc\.(\w+)\s*=\s*(.*)$")


def _strip_comment(line: str) -> str:
    # `%` inside a quoted string is rare in case files but keep it if it is quoted.
    out, q = [], False
    for ch in line:
        if ch == "'":
            q = not q
        if ch == "%" and not q:
            break
        out.append(ch)
    return "".join(out)


def parse_matpower(path: str | Path) -> dict:
    """Return {'baseMVA', 'bus', 'gen', 'branch', 'gencost'?, 'bus_name'?, 'name'}."""
    text = Path(path).read_text(errors="replace")
    lines = text.splitlines()
    out: dict = {}
    m = re.search(r"function\s+mpc\s*=\s*(\w+)", text)
    out["name"] = m.group(1) if m else Path(path).stem
    i = 0
    while i < len(lines):
        line = _strip_comment(lines[i])
        am = _ASSIGN.match(line)
        if not am:
            i += 1
            continue
        key, rest = am.group(1), am.group(2).strip()
        if rest.startswith("["):
            body = [rest[1:]]
            while "]" not in body[-1]:
                i += 1
                body.append(_strip_comment(lines[i]))
            body[-1] = body[-1].split("]")[0]
            out[key] = _parse_matrix("\n".join(body))
        elif rest.startswith("{"):
            body = [rest[1:]]
            while "}" not in body[-1]:
                i += 1
                body.append(_strip_comment(lines[i]))
            body[-1] = body[-1].split("}")[0]
            out[key] = _parse_cells(body)
        else:
            val = rest.rstrip(";").strip()
            try:
                out[key] = float(val)
            except ValueError:
                out[key] = val.strip("'")
        i += 1
    for req in ("baseMVA", "bus", "gen", "branch"):
        if req not in out:
            raise ValueError(f"{path}: missing mpc.{req}")
    return out


def _parse_cells(lines: list[str]) -> list[str]:
    """One quoted string per line. PowerWorld exports leave inner apostrophes unescaped
    ('O'Donnell 115'), so take the text between the first and the last quote on the line."""
    out = []
    for line in lines:
        a, b = line.find("'"), line.rfind("'")
        if a >= 0 and b > a:
            out.append(line[a + 1 : b].replace("''", "'"))
    return out


def _parse_matrix(body: str) -> np.ndarray:
    rows = []
    for chunk in re.split(r"[;\n]", body):
        vals = chunk.replace(",", " ").split()
        if vals:
            rows.append([float(v) for v in vals])
    if not rows:
        return np.zeros((0, 0))
    width = max(len(r) for r in rows)
    arr = np.zeros((len(rows), width))
    for k, r in enumerate(rows):
        arr[k, : len(r)] = r
    return arr
