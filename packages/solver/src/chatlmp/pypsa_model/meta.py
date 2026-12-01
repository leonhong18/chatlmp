"""`Case.meta` ↔ the Network: per-element lists become `gs_` columns, the rest JSON in `n.meta["gs"]["meta"]`.

Per-element entries are lists or arrays with one scalar per bus, branch or generator, named `bus_*`, `branch_*` or
`gen_*` (plus the two unprefixed arrays in `UNPREFIXED`). They become columns, so they follow their element through
any edit; `n.meta["gs"]["columns"]` records which column holds which entry, so the view rebuilds `Case.meta` exactly.

Everything else is encoded to JSON-able values (arrays carry their dtype and shape). Two entries index elements by
row, the imported contingency list and monitored set, so they are stored by element name and decoded to the rows of
the current network: they stay right when rows move.
"""
from __future__ import annotations

import numpy as np

# per-element arrays without the component prefix: key -> component
UNPREFIXED = {"x_prior": "branch", "pmax_nameplate": "gen"}
PREFIX = {"bus": "bus_", "branch": "branch_", "gen": "gen_"}
ND = "__nd__"
# `Case.meta` entries that only a running session sets, never a network's metadata, whatever a file holds: `patch`,
# the edits (and held control positions) a session hands its pool workers, which replay them (engine/parallel.py)
RUNTIME = ("patch",)


def element_kind(key: str, value, sizes: dict) -> str | None:
    """'bus' | 'branch' | 'gen' when `value` is a per-element list of scalars for that component, else None."""
    kind = UNPREFIXED.get(key) or next((k for k, p in PREFIX.items() if key.startswith(p)), None)
    if kind is None or not isinstance(value, (list, np.ndarray)) or len(value) != sizes[kind]:
        return None
    if isinstance(value, np.ndarray):
        return kind if value.ndim == 1 and value.dtype.kind in "biuf" else None
    return kind if all(v is None or isinstance(v, (str, bool, int, float, np.generic)) for v in value) else None


def column_values(value) -> tuple[list, bool] | None:
    """(column values, whether None was mapped) for a per-element list, or None when it cannot be a column.

    netCDF has no None, so the column holds what the file would: "" for a missing string and NaN for a missing
    number, flagged so the view gives None back. A list that already holds "" (or NaN) beside None stays metadata."""
    vals = value.tolist() if isinstance(value, np.ndarray) else [v.item() if isinstance(v, np.generic) else v
                                                                 for v in value]
    if not any(v is None for v in vals):
        return vals, False
    present = [v for v in vals if v is not None]
    if present and all(isinstance(v, str) for v in present):
        return (None if "" in present else ([("" if v is None else v) for v in vals], True))
    if present and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in present):
        if any(isinstance(v, float) and np.isnan(v) for v in present):
            return None
        return [np.nan if v is None else float(v) for v in vals], True
    return None


def from_column(values: list, spec: dict):
    """A per-element metadata list from its column (see `column_values`)."""
    if spec.get("nd"):  # the file names the dtype: sized by the column's own values, as `decode` sizes arrays
        return _array({ND: spec["nd"], "shape": [len(values)], "data": list(values)})
    if spec.get("null"):
        return [None if (v == "" or (isinstance(v, float) and np.isnan(v))) else v for v in values]
    return values


def column_name(kind: str, key: str, taken: set) -> str:
    p = PREFIX[kind]
    col = "gs_" + (key[len(p):] if key.startswith(p) else key)
    return col if col not in taken else "gs_meta_" + key


def encode(value):
    """A JSON-able copy of a metadata value (arrays tagged with dtype and shape, numpy scalars as Python)."""
    if isinstance(value, np.ndarray):
        if value.dtype.kind == "O":
            return [encode(v) for v in value.tolist()]
        return {ND: value.dtype.str, "shape": list(value.shape), "data": value.ravel().tolist()}
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, dict):
        return {str(k): encode(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [encode(v) for v in value]
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    raise TypeError(f"case metadata of type {type(value).__name__} has no Network encoding")


_ND_KINDS = "biufc"  # the numeric and boolean kinds `encode` writes; text arrays are "U"/"S"
_ND_ITEM_BYTES = 16  # the widest numeric item (complex128)


def _array(value: dict) -> np.ndarray:
    """One tagged array, sized by its own data, never by what the file declares: a file names any dtype and shape, and
    a few bytes of metadata ("S200000000", a 10^10-element shape) must not allocate hundreds of MB in every process that
    loads the case. Numeric and boolean kinds keep their dtype; text arrays decode at the width their strings need."""
    data, shape = value.get("data"), value.get("shape")
    if not isinstance(data, list) or not isinstance(shape, list) or not all(
            isinstance(n, int) and not isinstance(n, bool) and n >= 0 for n in shape):
        raise ValueError("case metadata array: `data` and `shape` must be a list and a list of sizes")
    if int(np.prod(shape, dtype=object)) != len(data):
        raise ValueError(f"case metadata array: shape {shape} does not hold its {len(data)} values")
    try:
        dt = np.dtype(value[ND])
    except (TypeError, ValueError):
        raise ValueError(f"case metadata array: unknown dtype {value[ND]!r}") from None
    if dt.kind in _ND_KINDS and dt.itemsize <= _ND_ITEM_BYTES:
        return np.asarray(data, dtype=dt).reshape(shape)
    if dt.kind in "US" and all(isinstance(x, str) for x in data):
        a = np.asarray(data, dtype=dt.kind)  # numpy sizes it to the longest string
        if dt.itemsize <= a.dtype.itemsize:
            a = a.astype(dt)  # the declared width when it is no wider than the data needs (round trips keep it)
        return a.reshape(shape)
    raise ValueError(f"case metadata array: dtype {value[ND]!r} is not one a network's metadata holds")


def decode(value):
    if isinstance(value, dict):
        if ND in value:
            return _array(value)
        return {k: decode(v) for k, v in value.items()}
    if isinstance(value, list):
        return [decode(v) for v in value]
    return value


# ---- row-indexed entries, stored by name -------------------------------------------------------------
def encode_contingencies(ctgs, branch_names, gen_names) -> dict:
    return {"kind": "contingencies",
            "items": [{"name": c.name, "branches": [branch_names[int(k)] for k in c.branches],
                       "gens": [gen_names[int(g)] for g in c.gens],
                       **({"not_simulated": list(c.not_simulated)} if c.not_simulated else {})} for c in ctgs]}


def decode_contingencies(doc: dict, branch_row: dict, gen_row: dict) -> list:
    from ..engine.contingency import Contingency

    out = []
    for c in doc["items"]:
        br = tuple(branch_row[b] for b in c["branches"] if b in branch_row)
        gn = tuple(gen_row[g] for g in c["gens"] if g in gen_row)
        if br or gn:
            out.append(Contingency(c["name"], br, gn, tuple(c.get("not_simulated", ()))))
    return out


def encode_monitor(mon, branch_names, bus_names) -> dict:
    return {"kind": "monitor",
            "branches": [branch_names[k] for k in np.flatnonzero(mon.branches)],
            "buses": [bus_names[i] for i in np.flatnonzero(mon.buses)],
            "vmin": dict(zip(bus_names, np.asarray(mon.vmin, float).tolist())),
            "vmax": dict(zip(bus_names, np.asarray(mon.vmax, float).tolist())),
            "interfaces": [{"name": i["name"], "branches": [branch_names[int(k)] for k in i["branches"]],
                            "weights": np.asarray(i["weights"], float).tolist(), "rating": encode(i.get("rating")),
                            **({"missing": list(i["missing"])} if i.get("missing") else {})}
                           for i in mon.interfaces]}


def decode_monitor(doc: dict, branch_row: dict, bus_row: dict, vmin_default, vmax_default):
    """The monitored set on the current rows (elements added since are unmonitored; voltage limits default to the
    buses' own)."""
    from ..engine.contingency import Monitor

    nl, nb = len(branch_row), len(bus_row)
    branches = np.zeros(nl, bool)
    branches[[branch_row[b] for b in doc["branches"] if b in branch_row]] = True
    buses = np.zeros(nb, bool)
    buses[[bus_row[b] for b in doc["buses"] if b in bus_row]] = True
    vmin, vmax = np.asarray(vmin_default, float).copy(), np.asarray(vmax_default, float).copy()
    for name, i in bus_row.items():
        if name in doc["vmin"]:
            vmin[i] = doc["vmin"][name]
        if name in doc["vmax"]:
            vmax[i] = doc["vmax"][name]
    itf = []
    for i in doc["interfaces"]:
        keep = [j for j, b in enumerate(i["branches"]) if b in branch_row]
        itf.append({"name": i["name"], "branches": np.array([branch_row[i["branches"][j]] for j in keep], int),
                    "weights": np.array([i["weights"][j] for j in keep], float), "rating": i["rating"],
                    "missing": list(i.get("missing", ()))})
    return Monitor(branches, buses, vmin, vmax, itf)
