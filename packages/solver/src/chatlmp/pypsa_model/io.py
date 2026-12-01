"""netCDF plus a sidecar: a case on disk as PyPSA writes it, with the project's attributes intact.

`save(n, "case.nc")` writes PyPSA's own netCDF (`n.export_to_netcdf`), whose `gs_` columns PyPSA keeps as custom
attributes, and moves the large non-tabular entries of `n.meta["gs"]["meta"]` (a reconstructed grid's route polylines
and build report, long contingency lists) to `case.gs.json.gz` next to it. `n.meta["gs"]["sidecar"]` names the file
and its SHA-256, so `load` refuses a sidecar that does not belong to the network, and `load` refuses one that
inflates past `SIDECAR_LIMIT`. `n.meta["gs"]["stamp"]` is the network's fingerprint as written, so an importer can tell
an unchanged export from one edited since (`importers/pypsa_net.changed_since_export`). Any PyPSA user can open the
`.nc` alone; only the moved entries need the sidecar. `load` reads the file as netCDF whatever its name (PyPSA's
`Network(path)` picks a reader from the suffix).
"""
from __future__ import annotations

import copy
import gzip
import hashlib
import io as io_
import json
from pathlib import Path

from . import pypsa

SIDECAR_SUFFIX = ".gs.json.gz"
INLINE_LIMIT = 64 * 1024  # bytes of JSON: larger metadata entries go to the sidecar
SIDECAR_LIMIT = 64 << 20  # bytes of JSON a sidecar may inflate to (an 8,800-bus case's: 1.9 MB)


def sidecar_path(path: Path) -> Path:
    path = Path(path)
    return path.with_name(path.stem + SIDECAR_SUFFIX)


def save(n, path) -> dict:
    """Write `n` to `path` (netCDF) and its sidecar when it needs one; returns {"network", "sidecar", "moved",
    "stamp"}."""
    from .fingerprint import network_fingerprint

    path = Path(path)
    gs = n.meta.get("gs")
    moved: dict = {}
    sc = sidecar_path(path)
    stamp = None
    if gs is not None:
        meta = gs.get("meta") or {}
        for key, value in meta.items():
            if len(json.dumps(value)) > INLINE_LIMIT:
                moved[key] = value
        stamp = network_fingerprint(as_read_back(n), length=64)
    saved = n.meta
    try:
        if gs is not None:
            out = copy.copy(gs)
            out["stamp"] = stamp
            if moved:
                blob = gzip.compress(json.dumps(moved, sort_keys=True).encode(), mtime=0)
                sc.write_bytes(blob)
                out["meta"] = {k: v for k, v in gs["meta"].items() if k not in moved}
                out["sidecar"] = {"file": sc.name, "keys": sorted(moved), "sha256": hashlib.sha256(blob).hexdigest()}
            n.meta = {**saved, "gs": out}
        if not moved and sc.exists():
            sc.unlink()
        n.export_to_netcdf(str(path))
    finally:
        n.meta = saved
    return {"network": str(path), "sidecar": str(sc) if moved else None, "moved": sorted(moved), "stamp": stamp}


def as_read_back(n):
    """`n` as netCDF gives it back: a missing value in a text column (an element added later, with no tier or
    source) reads back as "". The stamp is taken of this, so an unchanged export still matches it (`n` itself is not
    changed; a copy only when there is something to fill)."""
    hits = [(c.name, col) for c in n.components for col in c.static.columns
            if c.static[col].dtype == object and c.static[col].isna().any()]
    if not hits:
        return n
    m = n.copy()
    for comp, col in hits:
        df = m.c[comp].static
        df[col] = df[col].where(df[col].notna(), "")
    return m


def load(path):
    """Read a network written by `save` (or any PyPSA netCDF), merging its sidecar back into `n.meta["gs"]`."""
    path = Path(path)
    n = pypsa().Network()
    n.import_from_netcdf(str(path))
    gs = n.meta.get("gs")
    if gs is None or not gs.get("sidecar"):
        return n
    info = gs["sidecar"]
    sc = path.with_name(info["file"])
    if not sc.is_file():
        raise FileNotFoundError(f"{path.name} names the sidecar {info['file']}, which is missing next to it")
    blob = sc.read_bytes()
    if hashlib.sha256(blob).hexdigest() != info["sha256"]:
        raise ValueError(f"{sc.name} does not belong to {path.name} (checksum mismatch)")
    with gzip.GzipFile(fileobj=io_.BytesIO(blob)) as g:
        raw = g.read(SIDECAR_LIMIT + 1)
    if len(raw) > SIDECAR_LIMIT:
        raise ValueError(f"{sc.name} inflates past {SIDECAR_LIMIT >> 20} MB: refused")
    moved = json.loads(raw)
    gs = {k: v for k, v in gs.items() if k != "sidecar"}
    gs["meta"] = {**(gs.get("meta") or {}), **moved}
    n.meta = {**n.meta, "gs": gs}
    return n
