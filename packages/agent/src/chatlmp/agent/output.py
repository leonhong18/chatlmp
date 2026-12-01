"""What a result looks like on the wire: `plain` makes it JSON-ready (the contract in docs/agents.md, "Output
conventions"), `table` renders it for people (`--format table`: scalars as aligned key/value lines, each list of
rows as a table)."""
from __future__ import annotations

import json
import math


def plain(o):
    """JSON-ready: numpy scalars and arrays as Python values, NaN and infinities as null, anything else as text."""
    if isinstance(o, dict):
        return {str(k): plain(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [plain(v) for v in o]
    if hasattr(o, "item") and callable(o.item) and getattr(o, "ndim", None) == 0:
        o = o.item()
    if isinstance(o, float) and not math.isfinite(o):
        return None
    if o is None or isinstance(o, (str, int, float, bool)):
        return o
    if hasattr(o, "tolist"):
        return plain(o.tolist())
    return str(o)


INLINE = 60  # a list or dict shown inline in one line: a longer one is cut with "…" (a list of texts never is)


def _fmt(v) -> str:
    if v is None:
        return "–"
    if isinstance(v, float):
        return f"{v:,.4g}" if abs(v) < 1e4 else f"{v:,.1f}"
    if isinstance(v, (dict, list)):
        s = json.dumps(v, default=str)
        return s if len(s) <= INLINE else s[:INLINE - 3] + "…"
    return str(v)


CELL = 120  # a table cell's width: a longer text is cut with "…" (the JSON form has it whole)
# Texts a reader must see whole (a case's notice and its terms, a market's statements, a credit its terms require):
# never a cell, so never cut; each row's text follows its table, after the row's first value.
WHOLE = ("notice", "market_notes", "credit", "notes")
# The solver's own status, the field a program tests (docs/agents.md): beside a labelled `status` ("Optimal (3 limits
# relaxed at penalty)") a bare "Optimal" would read as a plain success, so a table shows `status` only (it starts
# with the solver's word); the JSON form keeps both.
TABLE_HIDDEN = {"solver_status": "status"}


def _texts(v) -> bool:
    return isinstance(v, list) and bool(v) and all(isinstance(x, str) for x in v)


def _whole(title: str, items: list[str]) -> str:
    """A list of texts, each whole on its own line."""
    return "\n".join([title, *(f"- {' '.join(x.split())}" if "\n" not in x.strip() else f"- {x.strip()}"
                               for x in items)])


def _rows(title: str, rows: list[dict]) -> str:
    cols: list[str] = []
    for r in rows:
        for k in r:
            if k not in cols:
                cols.append(k)
    whole = [c for c in cols if c in WHOLE]
    cols = [c for c in cols if c not in WHOLE and not (c in TABLE_HIDDEN and TABLE_HIDDEN[c] in cols)]
    cells = [[_fmt(r.get(c)) for c in cols] for r in rows]
    cells = [[" ".join(v.split()) if len(v) > CELL else v for v in x] for x in cells]
    cut = any(len(v) > CELL for x in cells for v in x)
    cells = [[v[: CELL - 1] + "…" if len(v) > CELL else v for v in x] for x in cells]
    w = [max(len(c), *(len(x[i]) for x in cells)) for i, c in enumerate(cols)]
    line = "  ".join(c.ljust(w[i]) for i, c in enumerate(cols))
    out = [f"{title}" + (f"  (texts over {CELL} characters cut: the JSON form has them whole)" if cut else ""),
           line.rstrip(), "  ".join("-" * x for x in w)]
    for x in cells:  # no line padded past its own last cell
        out.append("  ".join(v.rjust(w[i]) if _num(v) else v.ljust(w[i]) for i, v in enumerate(x)).rstrip())
    blocks = ["\n".join(out)] if cols else []
    for c in whole:  # each row's text whole, after its row's first value (`cases.notice` → "pjm-osm: …")
        lines = []
        for r, x in zip(rows, cells):
            v = r.get(c)
            if v is None or v == "" or v == []:
                continue
            head = f"{x[0]}: " if cols else ""
            texts = v if _texts(v) else [v if isinstance(v, str) else json.dumps(v, default=str)]
            lines += [f"{head}{t}" for t in texts]
        if lines:
            blocks.append(_whole(f"{title}.{c}", lines))
    return "\n\n".join(blocks)


def _num(s: str) -> bool:
    return s.replace(",", "").replace(".", "", 1).replace("-", "", 1).replace("e", "", 1).isdigit()


def table(out: dict, prefix: str = "") -> str:
    scal, blocks = [], []
    for k, v in out.items():
        if k in ("provenance", "tables") or (k in TABLE_HIDDEN and TABLE_HIDDEN[k] in out):
            continue
        key = f"{prefix}{k}"
        if isinstance(v, list) and v and all(isinstance(r, dict) for r in v):
            blocks.append(_rows(key, v))
        elif _texts(v) and (k in WHOLE or len(json.dumps(v, default=str)) > INLINE):
            blocks.append(_whole(key, v))  # notes, a market's statements: never cut
        elif isinstance(v, dict) and v and any(isinstance(x, (list, dict)) for x in v.values()):
            blocks.append(table(v, key + "."))
        elif isinstance(v, dict):
            for kk, vv in v.items():
                if kk in TABLE_HIDDEN and TABLE_HIDDEN[kk] in v:
                    continue
                scal.append((f"{key}.{kk}", _fmt(vv)))
        else:
            scal.append((key, _fmt(v)))
    w = max((len(k) for k, _ in scal), default=0)
    text = "\n".join(f"{k.ljust(w)}  {v}" for k, v in scal)
    return "\n\n".join([t for t in [text, *blocks] if t])
