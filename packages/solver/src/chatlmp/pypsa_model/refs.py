"""Element references → PyPSA component names (docs/flexibility.md, "Identity").

An element's identity is its PyPSA name, which the builder makes deterministic (`build.py`): buses by external number
(`"5001"`), branches `<from>-<to>-<ckt>`, units `<bus>-<machine id>`, loads `L<bus>`, shunts `S<bus>`. User-added
elements take the name their `add_*` op gives them. The agent grammar keeps every reference it had:

| kind | an integer | a string |
|---|---|---|
| bus | the external bus number (`gs_number`) | the name, else a number |
| branch | its row in the case's branch table (`gs_row`) | the name, else a row, else `from-to[-ckt]` in bus numbers |
| gen | its row in the case's generator table (`gs_row`) | the name, else a row |
| load | the load at that bus number (when there is one) | the name (`L5001`), else a bus number |

Rows are the case's own (`gs_row`), so they never move when an edit adds or removes elements; elements added by an
edit have no row and are reached by name. The UI addresses elements by their position in the current payload;
`positional_op` turns those positions into these references before an op is logged.
"""
from __future__ import annotations

import math
import re

import numpy as np
import pandas as pd

from ..base.errors import AgentError

KINDS = ("bus", "branch", "gen", "load")
CLASSES = {"bus": ("Bus",), "branch": ("Line", "Transformer"), "gen": ("Generator",), "load": ("Load",)}
_PAIR = re.compile(r"^\s*(-?\d+)\s*-\s*(-?\d+)\s*(?:-\s*(\S+))?\s*$")
_FIND = {"bus": "bus", "branch": "branch", "gen": "gen", "load": "bus"}


def _fix(kind: str, ref=None) -> str:
    """How to find the element: `<case>` is filled in by the caller that knows the case (`ops.evaluate`)."""
    text = str(ref).strip() if ref is not None and str(ref).strip() else ""
    m = _PAIR.match(text)
    q = m.group(1) if m else text  # a `from-to-ckt` pair is found by its from bus
    query = f" --query {q}" if q and " " not in q else (f" --query '{q}'" if q else "")
    return (f"list them with `chatlmp cases show <case> --elements {_FIND[kind]}{query}`; elements an edit "
            "added are reached by the name their add op gave them")


def _is_int(ref) -> bool:
    return isinstance(ref, (int, np.integer)) and not isinstance(ref, bool)


def _digits(ref) -> bool:
    return isinstance(ref, str) and ref.strip().lstrip("-").isdigit()


def _by_row(df, row: int) -> list[str]:
    if "gs_row" not in df.columns or not len(df):
        return []
    v = df["gs_row"].to_numpy(dtype=float)
    return df.index[v == float(row)].tolist()


def bus_numbers(n) -> dict[str, int]:
    """Bus name -> external number (`gs_number`, else a numeric name)."""
    B = n.buses
    out = {}
    num = B["gs_number"].to_numpy(dtype=float) if "gs_number" in B.columns else np.full(len(B), np.nan)
    for name, x in zip(B.index, num):
        if not math.isnan(x):
            out[name] = int(x)
        elif str(name).lstrip("-").isdigit():
            out[name] = int(name)
    return out


def bus_by_number(n, number: int) -> str | None:
    B = n.buses
    if "gs_number" in B.columns:
        hit = B.index[B["gs_number"].to_numpy(dtype=float) == float(number)]
        if len(hit):
            return str(hit[0])
    name = str(int(number))
    return name if name in B.index else None


def resolve(n, kind: str, ref) -> tuple[str, str]:
    """(component class, name) of a referenced element; `not_found` or `invalid_input` (an ambiguous reference) when
    it does not resolve to exactly one."""
    if kind not in CLASSES:
        raise AgentError("invalid_input", f"unknown element kind {kind!r}", f"kinds: {', '.join(KINDS)}")
    if ref is None or isinstance(ref, bool) or (isinstance(ref, str) and not ref.strip()):
        raise AgentError("invalid_input", f"a {kind} reference is empty", _fix(kind))
    if kind == "bus":
        name = _bus(n, ref)
        return "Bus", name
    if kind == "branch":
        return _branch(n, ref)
    if kind == "gen":
        return "Generator", _gen(n, ref)
    return "Load", _load(n, ref)


def _bus(n, ref) -> str:
    if isinstance(ref, str) and ref in n.buses.index:
        return ref
    if _is_int(ref) or _digits(ref):
        name = bus_by_number(n, int(ref))
        if name is not None:
            return name
    raise AgentError("not_found", f"no bus {ref!r}", _fix("bus", ref))


def _branch(n, ref) -> tuple[str, str]:
    L, T = n.lines, n.transformers
    if isinstance(ref, str):
        for comp, df in (("Line", L), ("Transformer", T)):
            if ref in df.index:
                return comp, ref
    if _is_int(ref) or _digits(ref):
        k = int(ref)
        hits = [("Line", x) for x in _by_row(L, k)] + [("Transformer", x) for x in _by_row(T, k)]
        if hits:
            return hits[0]
        raise AgentError("not_found", f"no branch {ref!r} (row {k} is not in this network: out of range, or removed "
                                      "by an edit)", _fix("branch"))
    m = _PAIR.match(str(ref))
    if m is None:
        raise AgentError("not_found", f"no branch {ref!r}: use a name, a row, or from-to[-ckt] in bus numbers",
                         _fix("branch"))
    f, t, ckt = int(m.group(1)), int(m.group(2)), m.group(3)
    nums = bus_numbers(n)
    hits = []
    for comp, df in (("Line", L), ("Transformer", T)):
        if not len(df):
            continue
        b0 = df["bus0"].map(nums).to_numpy(dtype=float)
        b1 = df["bus1"].map(nums).to_numpy(dtype=float)
        sel = ((b0 == f) & (b1 == t)) | ((b0 == t) & (b1 == f))
        ck = df["gs_ckt"].astype(str).str.strip().to_numpy() if "gs_ckt" in df.columns else np.full(len(df), "1")
        for name, hit, c in zip(df.index, sel, ck):
            if hit and (ckt is None or c == ckt.strip()):
                hits.append((comp, name, c))
    if not hits:
        raise AgentError("not_found", f"no branch {ref!r}", _fix("branch", ref))
    if len(hits) > 1:
        names = ", ".join(h[1] for h in hits)
        raise AgentError("invalid_input", f"branch {ref!r} matches {len(hits)} circuits ({names})",
                         f"give the circuit id or the name, e.g. {f}-{t}-{hits[0][2]} or {hits[0][1]}",
                         {"matches": [h[1] for h in hits]})
    return hits[0][0], hits[0][1]


def _gen(n, ref) -> str:
    G = n.generators
    if isinstance(ref, str) and ref in G.index:
        return ref
    if _is_int(ref) or _digits(ref):
        hits = _by_row(G, int(ref))
        if hits:
            return hits[0]
        raise AgentError("not_found", f"no generator {ref!r} (row {int(ref)} is not in this network: out of range, or "
                                      "removed by an edit)", _fix("gen"))
    raise AgentError("not_found", f"no generator {ref!r}", _fix("gen", ref))


def _load(n, ref) -> str:
    Ld = n.loads
    if isinstance(ref, str) and ref in Ld.index:
        return ref
    if _is_int(ref) or _digits(ref):
        bus = bus_by_number(n, int(ref))
        at = Ld.index[Ld["bus"] == bus].tolist() if bus is not None else []
        if len(at) == 1:
            return at[0]
        if len(at) > 1:
            raise AgentError("invalid_input", f"bus {ref} has {len(at)} loads ({', '.join(at)})",
                             f"name one, e.g. load={at[0]}", {"matches": at})
        raise AgentError("not_found", f"no load at bus {ref!r}", _fix("load", ref))
    raise AgentError("not_found", f"no load {ref!r}", _fix("load", ref))


def label(n, comp: str, name: str) -> str:
    """A person's name for an element: a bus's display name, a branch as `A – B #ckt`, a unit or load by its bus."""
    if comp == "Bus":
        return bus_label(n, name)
    df = n.c[comp].static
    if comp in ("Line", "Transformer"):
        ck = str(df.at[name, "gs_ckt"]).strip() if "gs_ckt" in df.columns else "1"
        return f"{bus_label(n, df.at[name, 'bus0'])} – {bus_label(n, df.at[name, 'bus1'])} #{ck or '1'}"
    return f"{name} at {bus_label(n, df.at[name, 'bus'])}"


def bus_label(n, name: str) -> str:
    B = n.buses
    if "gs_name" in B.columns:
        v = B.at[name, "gs_name"]
        if isinstance(v, str) and v:
            return v
    return str(name)


def taken(n, kind: str, name: str) -> bool:
    return any(name in n.c[c].static.index for c in CLASSES[kind])


def free_name(n, kind: str, stem: str) -> str:
    """A name not yet used by that kind of element: `stem`, else `stem-2`, `stem-3`, …"""
    if not taken(n, kind, stem):
        return stem
    k = 2
    while taken(n, kind, f"{stem}-{k}"):
        k += 1
    return f"{stem}-{k}"


def free_bus_number(n, start: int | None = None) -> int:
    used = set(bus_numbers(n).values())
    k = (max(used) + 1) if start is None and used else int(start or 1)
    while k in used:
        k += 1
    return k


# ---- view positions → identities ----------------------------------------------------------------------------
def case_rows(view, kind: str) -> np.ndarray:
    """Each view position's row in the case (`gs_row`; -1 for an element an edit added), for `bus`, `branch` or `gen`.
    Buses and units are in frame order in the view; branches are sorted by row, lines and transformers together.
    Cached on the view, which is rebuilt for every network version."""
    cache = view.__dict__.setdefault("_case_rows_cache", {})
    if kind not in cache:
        n = view.n
        if kind == "branch":
            parts = [n.c[c].static["gs_row"].astype(float) for c in ("Line", "Transformer")
                     if len(n.c[c].static) and "gs_row" in n.c[c].static.columns]
            names = view.branch_names
            r = pd.concat(parts).reindex(names).to_numpy(float) if parts else np.full(len(names), np.nan)
        else:
            df = n.buses if kind == "bus" else n.generators
            r = df["gs_row"].to_numpy(float) if "gs_row" in df.columns else np.full(len(df), np.nan)
        cache[kind] = np.where(np.isnan(r), -1, r).astype(np.int64)
    return cache[kind]


def keys(view, kind: str) -> np.ndarray:
    """Each view position's component name (its identity), for `bus`, `branch` or `gen`."""
    names = {"bus": view.bus_names, "branch": view.branch_names, "gen": view.gen_names}[kind]
    return np.asarray(names).astype(str)


# ---- the UI's positions → references ------------------------------------------------------------------------
_POSITIONAL = {"branch": "branch", "gen": "gen"}


def positional_op(view, op: dict) -> dict:
    """An op from the UI, whose integer `branch` and `gen` fields are positions in the current payload (the view's
    rows), with each position turned into the element's reference: its case row (`gs_row`) when it has one, which is
    the same integer on an unedited network, else its name. Everything else is left as it is."""
    out = dict(op)
    n = view.n
    for field, kind in _POSITIONAL.items():
        v = out.get(field)
        if not _is_int(v) and not _digits(v):
            continue
        k = int(v)
        names = view.branch_names if kind == "branch" else view.gen_names
        if not 0 <= k < len(names):
            raise AgentError("not_found", f"{kind} {k} out of range (0..{len(names) - 1})", _fix(kind))
        name = str(names[k])
        comp = view.branch_comp[k] if kind == "branch" else "Generator"
        df = n.c[comp].static
        row = float(df.at[name, "gs_row"]) if "gs_row" in df.columns else math.nan
        out[field] = name if math.isnan(row) else int(row)
    return out
