"""The result frame: one representation of a command's answer that every surface renders from.

A frame holds JSON scalars (`scalars`, nested dicts allowed) and element tables (`tables`: name -> column
arrays of equal length). The CLI shows the scalars and the top rows, `--full` every column, `--format parquet`
writes the tables, sweeps pick metrics out of it with selectors, and the cache stores it whole, so a later
metric never needs a new solve.

Tables carry the identity edits take (docs/flexibility.md, "Identity"; `agent/identity.py` writes it): `bus` rows the
external bus number in column `bus`, `branch` rows their case row in `branch` (plus `from`, `to`, `ckt`), `gen` rows
their case row in `gen`, and every element row its component name in `key`. An element an edit added has no case
row: its id is -1 in the frame and null when shown (`id_column`).
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

import numpy as np

from .errors import AgentError


def id_column(name: str) -> bool:
    """A column of case rows (`branch`, `gen`, `<side>_branch`): -1 means none (an element an edit added, an interface,
    a unit outage) and is shown as null."""
    return name in ("branch", "gen") or name.endswith("_branch")


def key_column(name: str) -> bool:
    """A column of component names (`key`, `<side>_key`): "" means none (an interface, a unit outage), shown as null."""
    return name == "key" or name.endswith("_key")


def arrow(name: str, values):
    """A frame column for Parquet: an id column's -1 (no case row) is null."""
    a = np.asarray(values)
    if id_column(name) and a.dtype.kind in "iu":
        import pyarrow as pa

        return pa.array(a, mask=a < 0)
    return a


def with_notice(table, notice: str | None):
    """A pyarrow table carrying `notice` (the case's notice, cases/__init__.py) in its schema's key-value metadata,
    which a Parquet file keeps (pyarrow's `read_schema(path).metadata[b"notice"]`, DuckDB's `parquet_kv_metadata`):
    the file says it wherever it is read. Unchanged when there is none."""
    if not notice:
        return table
    return table.replace_schema_metadata({**(table.schema.metadata or {}), b"notice": notice.encode()})


@dataclass
class Frame:
    scalars: dict = field(default_factory=dict)
    tables: dict = field(default_factory=dict)

    # ---- storage ---------------------------------------------------------------------------------------
    def to_npz(self) -> dict:
        out = {"__scalars__": np.array(json.dumps(self.scalars, default=_json_default))}
        for t, cols in self.tables.items():
            for c, v in cols.items():
                a = np.asarray(v)
                if a.dtype == object:
                    a = a.astype(str)
                out[f"{t}::{c}"] = a
        return out

    @classmethod
    def from_npz(cls, z) -> "Frame":
        scalars = json.loads(str(z["__scalars__"]))
        tables: dict = {}
        for k in z.files:
            if "::" in k:
                t, c = k.split("::", 1)
                tables.setdefault(t, {})[c] = z[k]
        return cls(scalars, tables)

    # ---- views -----------------------------------------------------------------------------------------
    def rows(self, table: str, idx=None, cols=None) -> list[dict]:
        """Table rows as dicts (JSON-ready), optionally a subset of row positions and columns."""
        t = self.tables.get(table, {})
        if not t:
            return []
        n = len(next(iter(t.values())))
        idx = range(n) if idx is None else idx
        cols = list(t) if cols is None else [c for c in cols if c in t]
        if "key" in t and "key" not in cols:  # a row that names an element carries its name, beside its id
            at = next((i for i, c in enumerate(cols) if c in ("branch", "gen", "bus")), None)
            if at is not None:
                cols.insert(at + 1, "key")
        nd = self.scalars.get("_digits") or {}
        dig = {c: _digits(nd, table, c) for c in cols}
        ids = {c for c in cols if id_column(c) and np.asarray(t[c]).dtype.kind in "iu"}
        ids |= {c for c in cols if key_column(c) and np.asarray(t[c]).dtype.kind in "USO"}
        return [{c: None if c in ids and _none(t[c][i]) else _scalar(t[c][i], dig[c]) for c in cols} for i in idx]

    def columnar(self, digits: dict | None = None) -> dict:
        """Every table as columns (the API's layout), floats rounded per column when `digits` names it."""
        digits = digits or self.scalars.get("_digits") or {}
        out = {}
        for t, cols in self.tables.items():
            out[t] = {}
            for c, v in cols.items():
                a = np.asarray(v)
                if a.dtype.kind == "f":
                    nd = digits.get(f"{t}.{c}", digits.get(c, 4))
                    a = np.round(a, nd)
                    out[t][c] = [None if not np.isfinite(x) else float(x) for x in a]
                elif a.dtype.kind in "iu" and id_column(c):
                    out[t][c] = [None if x < 0 else x for x in a.astype(int).tolist()]
                elif a.dtype.kind in "iub":
                    out[t][c] = a.astype(int).tolist() if a.dtype.kind != "b" else a.astype(bool).tolist()
                elif key_column(c) and a.dtype.kind in "USO":
                    out[t][c] = [x or None for x in a.astype(str).tolist()]
                else:
                    out[t][c] = a.astype(str).tolist()
        return out

    def size(self, table: str) -> int:
        t = self.tables.get(table)
        return 0 if not t else len(next(iter(t.values())))


def _digits(nd: dict, table: str, c: str):
    """A column's shown precision: its own, else its stem's (`gen_mw` → gen, `lodf_8-9-1` → lodf)."""
    for k in (f"{table}.{c}", c, c.rsplit("_", 1)[0], c.split("_", 1)[0]):
        if k in nd:
            return nd[k]
    return None


def _none(x) -> bool:
    """An id's "none": -1 for a case row, "" for a name."""
    return x == "" if isinstance(x, (str, np.str_)) else x < 0


def _scalar(x, digits: int | None = None):
    if isinstance(x, np.generic):
        x = x.item()
    if isinstance(x, float) and not np.isfinite(x):
        return None
    if isinstance(x, float) and digits is not None:
        return round(x, digits)
    if isinstance(x, bytes):
        return x.decode()
    return x


def _json_default(o):
    if isinstance(o, np.generic):
        return o.item()
    if isinstance(o, np.ndarray):
        return o.tolist()
    raise TypeError(type(o).__name__)


# ---- metric selectors ----------------------------------------------------------------------------------
_REDUCE = {"max": np.nanmax, "min": np.nanmin, "mean": np.nanmean, "sum": np.nansum, "std": np.nanstd,
           "absmax": lambda a: np.nanmax(np.abs(a))}
# a path is table.column; a column can carry an element's name (`lodf_<key>`), so anything but brackets and parens
_SEL = re.compile(r"^\s*(?:(?P<fn>[a-z]+)\((?P<inner>[^)]*)\)|(?P<path>[A-Za-z_][^\[\]()]*?)(?:\[(?P<key>[^\]]+)\])?)\s*$")

SELECTOR_HELP = ("a scalar path (summary.max_loading, opf.lambda), an element (bus.lmp[5001] by bus number, "
                 "branch.loading[1834] by case row, branch.p[5001-5002-1], gen.p[12] or any element by name: "
                 "gen.p[my-ccgt]) or a reduction "
                 "(max|min|mean|sum|std|absmax(branch.loading))")


def select(frame: Frame, selector: str) -> float | None:
    """Evaluate a metric selector on a frame (docs/agents.md, "Metric selectors")."""
    m = _SEL.match(selector)
    if not m:
        raise AgentError("invalid_input", f"bad metric selector {selector!r}", f"use {SELECTOR_HELP}")
    if m.group("fn"):
        fn = _REDUCE.get(m.group("fn"))
        if fn is None:
            raise AgentError("invalid_input", f"unknown reduction {m.group('fn')!r}", f"use one of {sorted(_REDUCE)}")
        col = _column(frame, m.group("inner").strip())
        col = np.asarray(col, dtype=float)
        return None if not np.isfinite(col).any() else _scalar(float(fn(col)))
    path, key = m.group("path"), m.group("key")
    if key is None:
        v = _scalar_path(frame, path)
        if v is None and "." in path and path.split(".")[0] in frame.tables:
            raise AgentError("invalid_input", f"{selector!r} is a whole column",
                             f"pick an element ({path}[<id>]) or reduce it (max({path}))")
        return v
    col = _column(frame, path)
    i = element_row(frame, path.split(".")[0], key)
    return _scalar(float(np.asarray(col, dtype=float)[i]))


_MISSING = object()


def _walk(cur, parts):
    for part in parts:
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return _MISSING
    return cur


def _scalar_path(frame: Frame, path: str):
    parts = path.split(".")
    cur = _walk(frame.scalars, parts)
    if cur is _MISSING and len(parts) > 1:  # `opf.lambda`: the command name as a prefix
        cur = _walk(frame.scalars, parts[1:])
    if cur is _MISSING:
        if frame.scalars.get("converged") is False:  # a diverged solve has no numbers to give
            raise AgentError("not_found", f"{path!r}: the solve did not converge")
        known = sorted(k for k, v in frame.scalars.items() if not k.startswith("_") and not isinstance(v, (list, dict)))
        known += sorted(f"{k}.{kk}" for k, v in frame.scalars.items() if isinstance(v, dict) and not k.startswith("_")
                        for kk, vv in v.items() if isinstance(vv, (int, float)))
        raise AgentError("invalid_input", f"no scalar {path!r} in this result", f"scalars: {', '.join(known[:60])}")
    if isinstance(cur, bool):
        return float(cur)
    if isinstance(cur, (int, float)) or cur is None:
        return cur
    raise AgentError("invalid_input", f"{path!r} is not a number", "select a numeric field")


def _column(frame: Frame, path: str) -> np.ndarray:
    table, _, col = path.partition(".")
    t = frame.tables.get(table)
    if t is None or col not in t:
        have = {k: sorted(v) for k, v in frame.tables.items()}
        raise AgentError("invalid_input", f"no column {path!r} in this result", f"tables and columns: {have}")
    return t[col]


def element_row(frame: Frame, table: str, key: str) -> int:
    """The row of element `key` in a table: its component name (the `key` column), else a bus by external number, a
    branch by case row or from-to[-ckt], a unit by case row (docs/flexibility.md, "Identity")."""
    t = frame.tables.get(table)
    if t is None:
        raise AgentError("invalid_input", f"no table {table!r} in this result")
    key = key.strip()
    if "key" in t:
        rows = np.flatnonzero(np.asarray(t["key"]).astype(str) == key)
        if len(rows) == 1:
            return int(rows[0])
    ids = np.asarray(t.get(table, np.arange(frame.size(table))))
    pair = re.match(r"^(-?\d+)-(-?\d+)(?:-(.+))?$", key)
    if table == "branch" and pair and "from" in t:
        f, to = int(pair.group(1)), int(pair.group(2))
        hit = (((t["from"] == f) & (t["to"] == to)) | ((t["from"] == to) & (t["to"] == f)))
        if pair.group(3) is not None and "ckt" in t:
            hit &= np.char.strip(np.asarray(t["ckt"]).astype(str)) == pair.group(3).strip()
        rows = np.flatnonzero(hit)
        if len(rows) != 1:
            raise AgentError("not_found" if not len(rows) else "invalid_input",
                             f"branch {key!r} matches {len(rows)} rows", "use from-to-ckt, the case row or the name")
        return int(rows[0])
    try:
        k = int(key)
    except ValueError:
        raise AgentError("not_found", f"no {table} {key!r} in this result",
                         "an element is its name (`key`), a bus its number, a branch or unit its case row") from None
    rows = np.flatnonzero(ids == k) if k >= 0 else np.array([], dtype=np.int64)
    if not len(rows):
        raise AgentError("not_found", f"no {table} {k} in this result")
    return int(rows[0])
