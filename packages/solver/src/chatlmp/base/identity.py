"""Element identity in results: what an agent reads is what it feeds back (docs/flexibility.md, "Identity").

The kernels and the API's payloads index elements by their position in the session's view, and a removal moves the
positions after it. Edits name an element by its case row (`gs_row`), which never moves, or by its component name.
`identify` rewrites a frame from positions to that identity before it leaves the op layer (`ops.evaluate`, so every
command, job, sweep scenario and compare state sees the same thing, and the cache stores it):

- a branch or unit id (a `branch` or `gen` column or field, `<x>_branch`, `branches`, `ctg_branches`, `gens`, …)
  becomes its case row, -1 in a table and null in a field for an element an edit added;
- every row and field that names a branch, unit or bus gains its component name: `key` beside the row's own element,
  `<x>_key` beside `<x>_branch`, `<x>_keys` beside a list (`branch_keys`, `ctg_branch_keys`, `ctg_gen_keys`);
- a bus keeps its external number, which is already what edits take;
- the frame's `_labels` (branch labels by id) are keyed by component name.

`tag` does the second half alone for the API, whose integers stay positions in the payload the UI holds (the UI's
edits are positions too, turned into references by `refs.positional_op`).
"""
from __future__ import annotations

import numpy as np

from .frame import Frame, id_column

IDENTIFIED = "_identity"  # a frame scalar: rewritten already (never twice; a frame without it predates schema 2)


class Ids:
    """A view's positions → case rows and component names, for branches, units and buses."""

    def __init__(self, view):
        from ..pypsa_model import refs

        self.branch_row, self.gen_row = refs.case_rows(view, "branch"), refs.case_rows(view, "gen")
        self.branch_key, self.gen_key = refs.keys(view, "branch"), refs.keys(view, "gen")
        self.bus_key = refs.keys(view, "bus")
        self.bus_number = view.case.bus[:, 0].astype(np.int64)
        self._key_of_number = None

    @classmethod
    def of(cls, session) -> "Ids | None":
        """A session's ids, cached on its view; None for a market case (no network)."""
        view = session.view
        if view is None:
            return None
        ids = view.__dict__.get("_ids")
        if ids is None:
            ids = view._ids = cls(view)
        return ids

    def rows(self, kind: str, pos) -> np.ndarray:
        """Case rows of positions (-1 for an element an edit added, and for a position that is -1 itself)."""
        table = self.branch_row if kind == "branch" else self.gen_row
        pos = np.asarray(pos, dtype=np.int64)
        ok = (pos >= 0) & (pos < len(table))
        return np.where(ok, table[np.clip(pos, 0, max(len(table) - 1, 0))] if len(table) else -1, -1)

    def keys(self, kind: str, pos) -> np.ndarray:
        """Component names of positions ("" for -1)."""
        table = {"branch": self.branch_key, "gen": self.gen_key, "bus": self.bus_key}[kind]
        pos = np.asarray(pos, dtype=np.int64)
        ok = (pos >= 0) & (pos < len(table))
        out = np.full(len(pos), "", dtype=object)
        out[ok] = table[pos[ok]]
        return out.astype(str)

    def bus_keys(self, numbers) -> np.ndarray:
        """Component names of buses given by external number."""
        if self._key_of_number is None:
            self._key_of_number = dict(zip(self.bus_number.tolist(), self.bus_key.tolist()))
        k = self._key_of_number
        return np.array([k.get(int(x), "") for x in np.asarray(numbers).tolist()], dtype=str)

    def row(self, kind: str, pos) -> int | None:
        if pos is None or isinstance(pos, bool):
            return None
        r = int(self.rows(kind, [int(pos)])[0])
        return None if r < 0 else r

    def key(self, kind: str, pos) -> str | None:
        if pos is None or isinstance(pos, bool) or int(pos) < 0:
            return None
        return str(self.keys(kind, [int(pos)])[0]) or None


# ---- frames -------------------------------------------------------------------------------------------------------
def identify(session, frame: Frame) -> Frame:
    """`frame` (built on `session`) with its element ids as case rows and its rows and fields named (module doc)."""
    if not isinstance(frame, Frame) or frame.scalars.get(IDENTIFIED):
        return frame
    ids = Ids.of(session)
    if ids is None:  # a market case: its rows are its own, and named so already
        frame.scalars[IDENTIFIED] = 1
        return frame
    frame.tables = {name: _table(ids, name, t) for name, t in frame.tables.items()}
    labels = frame.scalars.pop("_labels", None)
    frame.scalars = _fields(ids, frame.scalars)
    if labels is not None:
        frame.scalars["_labels"] = {str(ids.key("branch", int(k)) or k): v for k, v in labels.items()}
    frame.scalars[IDENTIFIED] = 1
    return frame


def _primary(name: str, t: dict) -> str | None:
    """The column a table's rows are elements of: the table's own name, else its branch, else its unit."""
    for c in (name, "branch", "gen"):
        if c in ("branch", "gen", "bus") and c in t:
            return c
    return None


def _table(ids: Ids, name: str, t: dict) -> dict:
    primary = _primary(name, t)
    out = {}
    for c, v in t.items():
        a = np.asarray(v)
        if id_column(c) and a.dtype.kind in "iu":
            kind = "gen" if c == "gen" else "branch"
            out[c] = ids.rows(kind, a)
            out["key" if c == primary else c.removesuffix("_branch") + "_key"] = ids.keys(kind, a)
        elif c == "bus" and c == primary and a.dtype.kind in "iu":
            out[c] = a
            out["key"] = ids.bus_keys(a)
        else:
            out[c] = v
    return out


# Fields of payload dicts that hold positions: a branch or unit (`branch`, `gen`, `<x>_branch`) or a list of them.
_LISTS = {"branches": ("branch", "branch_keys"), "ctg_branches": ("branch", "ctg_branch_keys"),
          "outaged_branches": ("branch", "outaged_branch_keys"), "element_branches": ("branch", "element_branch_keys"),
          "gens": ("gen", "gen_keys"), "ctg_gens": ("gen", "ctg_gen_keys")}


def _field(k: str):
    """(kind, key field) of a scalar field holding one position, else None."""
    if k == "branch":
        return "branch", "key"
    if k == "gen":
        return "gen", "key"
    if k.endswith("_branch"):
        return "branch", k.removesuffix("_branch") + "_key"
    if k == "worst":  # an N-1 outage's worst branch (`dc.worst`, beside `worst_label`)
        return "branch", "worst_key"
    return None


def _fields(ids: Ids, d, rows: bool = True):
    """A payload (dicts and lists) with positions rewritten (`rows`: to case rows; else kept) and names beside them.
    Fields starting with `_` (provenance, labels) are left alone."""
    if isinstance(d, list):
        return [_fields(ids, x, rows) for x in d]
    if not isinstance(d, dict):
        return d
    out = {}
    for k, v in d.items():
        if k.startswith("_"):
            out[k] = v
            continue
        f = _field(k)
        if f is not None and (v is None or (isinstance(v, (int, np.integer)) and not isinstance(v, bool))):
            kind, kf = f
            out[k] = (ids.row(kind, v) if rows else v) if v is None or v >= 0 else (None if rows else v)
            if kf not in d:
                out[kf] = ids.key(kind, v)
            continue
        if k in _LISTS and isinstance(v, list) and all(isinstance(x, (int, np.integer)) for x in v):
            kind, kf = _LISTS[k]
            out[k] = [ids.row(kind, x) for x in v] if rows else v
            if kf not in d:
                out[kf] = [ids.key(kind, x) for x in v]
            continue
        out[k] = _fields(ids, v, rows)
    return out


# ---- the API ------------------------------------------------------------------------------------------------------
def tag(source, payload):
    """An API payload with a component name beside every branch or unit position (`key`, `<x>_key`, `<x>_keys`); the
    positions themselves stay, as the UI addresses elements by position. `source` is the session, or the `Ids` a
    background job took when it started (a later edit cannot then rename its rows)."""
    ids = source if isinstance(source, Ids) or source is None else Ids.of(source)
    return payload if ids is None else _fields(ids, payload, rows=False)
