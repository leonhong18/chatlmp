"""Read a built network case: `case.npz` (the MATPOWER tables and costs) and `case.json` (names, geography, areas,
metadata), the layout the core's region builder writes (`chatlmp.osm_region.case.write_case`)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np
from chatlmp.model.case import Case


def read_case(folder: str | Path) -> Case:
    """The case saved in `folder`. A missing file is a FileNotFoundError naming it."""
    folder = Path(folder)
    npz, js = folder / "case.npz", folder / "case.json"
    for p in (npz, js):
        if not p.is_file():
            raise FileNotFoundError(f"{p.name} is missing from the case folder {folder.name!r}")
    tables = {}
    with np.load(npz, allow_pickle=False) as z:
        for k in z.files:
            try:
                tables[k] = z[k]
            except ValueError:  # an object array: `write_case` saves a missing gencost (None) that way; never unpickled
                tables[k] = None
    for k in ("bus", "gen", "branch"):
        if tables.get(k) is None:
            raise ValueError(f"case.npz in {folder.name!r} has no readable {k} table")
    j = json.loads(js.read_text())
    gencost = tables.get("gencost")
    if gencost is not None and gencost.ndim != 2:  # saved as None
        gencost = None
    return Case(
        id=j.get("id", folder.name), name=j.get("name", folder.name), base_mva=float(j.get("base_mva", 100.0)),
        bus=tables["bus"], gen=tables["gen"], branch=tables["branch"], gencost=gencost,
        bus_names=list(j.get("bus_names") or []),
        bus_lon=None if j.get("bus_lon") is None else np.asarray(j["bus_lon"], dtype=float),
        bus_lat=None if j.get("bus_lat") is None else np.asarray(j["bus_lat"], dtype=float),
        geo=j.get("bus_lat") is not None,
        bus_sub=None if j.get("bus_sub") is None else np.asarray(j["bus_sub"]),
        sub_names={int(k): v for k, v in (j.get("sub_names") or {}).items()},
        area_names={int(k): v for k, v in (j.get("area_names") or {}).items()},
        branch_kind=None if j.get("branch_kind") is None else np.asarray(j["branch_kind"], dtype=object),
        branch_ckt=list(j.get("branch_ckt") or []),
        gen_fuel=list(j.get("gen_fuel") or []),
        meta=dict(j.get("meta") or {}),
    )


# `case.json` meta keys outside a network's content: the build's report, and what packing a release stamps
UNFINGERPRINTED = frozenset({"report", "terms", "osm_extract"})


def fingerprint(folder: str | Path) -> str:
    """sha256 of the case's content: which network a verification describes. Every table in `case.npz`, by name
    (dtype, shape and values; an object array by its name alone, never unpickled), then `case.json` as canonical JSON
    without its build report (`meta.report`, which carries the build's clock time and extract sizes) and without what
    packing a release stamps on it (`meta.terms`, `meta.osm_extract`: `release.packer`), so a build and the released
    asset made from it hash alike. Two builds of one network hash alike although their files' bytes differ (an npz
    member also carries its write time)."""
    folder = Path(folder)
    h = hashlib.sha256()
    with np.load(folder / "case.npz", allow_pickle=False) as z:
        for name in sorted(z.files):
            try:
                a = np.ascontiguousarray(z[name])
            except ValueError:  # an object array (a missing gencost): its presence is the content
                h.update(f"{name}|object|".encode())
                continue
            h.update(f"{name}|{a.dtype.str}|{a.shape}|".encode())
            h.update(a.tobytes())
    j = json.loads((folder / "case.json").read_text())
    if isinstance(j.get("meta"), dict):
        j = {**j, "meta": {k: v for k, v in j["meta"].items() if k not in UNFINGERPRINTED}}
    h.update(json.dumps(j, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode())
    return h.hexdigest()


def file_sha256(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def area_rows(case: Case, label: str) -> np.ndarray:
    """The bus rows whose area is `label` (empty when the case has no such area)."""
    nums = [k for k, v in case.area_names.items() if v == label]
    from chatlmp.model.case import BUS_AREA

    return np.flatnonzero(np.isin(case.bus[:, BUS_AREA].astype(int), nums))


__all__ = ["read_case", "fingerprint", "file_sha256", "area_rows"]
