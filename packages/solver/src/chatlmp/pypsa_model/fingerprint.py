"""The network fingerprint: SHA-256 of the static frames' input attributes in a canonical column order, plus
`n.meta["gs"]`. It replaces the array fingerprint in run hashes and snapshot ids (agent/target.py).

Only inputs count: PyPSA's output and derived columns (`x_pu`, `sub_network`, a bus's computed `control`, …) change
when a network is solved, not when it is edited. Rows count in frame order, because the view's row order follows it.

Two inputs no solve reads are left out, as the array fingerprint left them out: bus coordinates (`Bus.x`, `y`: a
schematic layout comes back rounded from its cache, so the same case in two processes would differ) and the source
path (`meta["source"]`: where the files are, not what they hold).
"""
from __future__ import annotations

import hashlib

import numpy as np

COMPONENTS = ("Bus", "Carrier", "Line", "Transformer", "Generator", "Load", "ShuntImpedance", "StorageUnit", "Store",
              "Link")
LEFT_OUT = {"Bus": {"x", "y"}}


def _inputs(n, comp: str) -> list[str]:
    df = n.c[comp].static
    defaults = n.c[comp].defaults
    cols = []
    for c in df.columns:
        if c in LEFT_OUT.get(comp, ()):
            continue
        if c.startswith("gs_"):
            cols.append(c)
        elif c in defaults.index and "Input" in str(defaults.at[c, "status"]):
            cols.append(c)
    return sorted(cols)


def _hash_column(h, values: np.ndarray) -> None:
    if values.dtype.kind == "b":
        h.update(np.packbits(values.astype(bool)).tobytes())
    elif values.dtype.kind in "iu":
        h.update(values.astype(np.int64).tobytes())
    elif values.dtype.kind == "f":
        h.update(np.ascontiguousarray(values, dtype=np.float64).tobytes())
    else:
        h.update("\x1f".join("\x00" if v is None else repr(v) if isinstance(v, float) else str(v)
                             for v in values.tolist()).encode())


def network_fingerprint(n, length: int = 12) -> str:
    from ..base.hashing import canonical

    h = hashlib.sha256(b"gs-network-1")
    for comp in COMPONENTS:
        df = n.c[comp].static
        if not len(df):
            continue
        h.update(f"|{comp}|{len(df)}|".encode())
        h.update("\x1f".join(map(str, df.index)).encode())
        for col in _inputs(n, comp):
            h.update(f"|{col}|".encode())
            _hash_column(h, df[col].to_numpy())
    gs = dict(n.meta.get("gs") or {})
    gs.pop("stamp", None)  # the fingerprint `io.save` wrote of the network itself
    if "meta" in gs:
        gs["meta"] = {k: v for k, v in gs["meta"].items() if k != "source"}
    h.update(canonical(gs).encode())
    return h.hexdigest()[:length]
