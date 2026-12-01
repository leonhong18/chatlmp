"""Write a case as PSS/E RAW (version 33), at full float precision.

The published Texas2k RAW and MATPOWER files print different numbers of digits (R/X to 5 decimals in the RAW,
6 in the .m), so they cannot give identical Ybus matrices. Writing the MATPOWER case out with every digit and
reading it back with `read_raw` isolates the importer: Ybus and the AC solution must then be identical
(tests/test_import_psse.py). It also exports any case for tools that read RAW.

Conventions: transformers are written with CW=CZ=CM=1 (ratio in pu of the bus base kV, impedance on the system
base) and WINDV2 = 1, so the RAW model equals the MATPOWER branch exactly. MATPOWER puts a transformer's charging
B half at each end, which a PSS/E transformer cannot carry. In MATPOWER's model that charging adds jB/2 / |t|² to the
from-bus diagonal and jB/2 to the to-bus diagonal and nothing off the diagonal, so it is written exactly as two
fixed shunts.
"""
from __future__ import annotations

from collections import defaultdict

import numpy as np

from ..model.case import (
    BASE_KV,
    BR_B,
    BR_R,
    BR_STATUS,
    BR_X,
    BRANCH_TRANSFORMER,
    BS,
    BUS_AREA,
    BUS_I,
    BUS_TYPE,
    GEN_BUS,
    GEN_STATUS,
    GS,
    MBASE,
    PD,
    PG,
    PMAX,
    PMIN,
    QD,
    QG,
    QMAX,
    QMIN,
    RATE_A,
    RATE_B,
    RATE_C,
    SHIFT,
    TAP,
    VA,
    VG,
    VM,
    VMAX,
    VMIN,
    ZONE,
    Case,
)


def _f(x: float) -> str:
    return repr(float(x))


def _name(s: str, width: int = 12) -> str:
    s = str(s)[:width]
    return f'"{s}"' if "'" in s else f"'{s}'"


def write_raw(case: Case, note: str | None = None, notice: str | None = None) -> str:
    """The case as PSS/E RAW v33; `note` (the data's attribution, when its licence asks for one) is the first of the
    two free-text heading lines, and `notice` (the case's notice, cases/__init__.py) the second, as "Notice: …". RAW
    has no other comment line a reader keeps (v33 has no `@!` lines), and readers skip both heading lines, so the
    network reads back the same; PSS/E itself shows only a heading's first 60 characters."""
    lines = [f"0, {_f(case.base_mva)}, 33, 0, 1, 60.0     / {case.name}: written by Chat LMP at full precision",
             (note or "").replace("\n", " "), f"Notice: {' '.join(notice.split())}" if notice else ""]
    b = case.bus
    for i in range(case.nb):
        ide = int(b[i, BUS_TYPE])
        lines.append(", ".join([str(int(b[i, BUS_I])), _name(case.bus_names[i]), _f(b[i, BASE_KV]), str(ide),
                                str(int(b[i, BUS_AREA])), str(int(b[i, ZONE])), "1", _f(b[i, VM]), _f(b[i, VA]),
                                _f(b[i, VMAX]), _f(b[i, VMIN]), _f(b[i, VMAX]), _f(b[i, VMIN])]))
    lines.append("0 / END OF BUS DATA, BEGIN LOAD DATA")
    for i in np.flatnonzero((b[:, PD] != 0) | (b[:, QD] != 0)):
        lines.append(f"{int(b[i, BUS_I])}, '1', 1, {int(b[i, BUS_AREA])}, {int(b[i, ZONE])}, {_f(b[i, PD])}, "
                     f"{_f(b[i, QD])}, 0.0, 0.0, 0.0, 0.0, 1, 1, 0")
    lines.append("0 / END OF LOAD DATA, BEGIN FIXED SHUNT DATA")
    extra_b = np.zeros(case.nb)
    xf = case.branch_kind == BRANCH_TRANSFORMER
    br = case.branch
    f, t = case.f, case.t
    for k in np.flatnonzero(xf & (br[:, BR_B] != 0)):
        tap = br[k, TAP] or 1.0
        if br[k, BR_STATUS] <= 0:
            continue
        extra_b[f[k]] += br[k, BR_B] / 2 / tap**2 * case.base_mva
        extra_b[t[k]] += br[k, BR_B] / 2 * case.base_mva
    for i in np.flatnonzero((b[:, GS] != 0) | (b[:, BS] != 0)):
        lines.append(f"{int(b[i, BUS_I])}, '1', 1, {_f(b[i, GS])}, {_f(b[i, BS])}")
    for i in np.flatnonzero(extra_b != 0):
        lines.append(f"{int(b[i, BUS_I])}, 'X', 1, 0.0, {_f(extra_b[i])}")
    lines.append("0 / END OF FIXED SHUNT DATA, BEGIN GENERATOR DATA")
    seen: dict[int, int] = defaultdict(int)
    g = case.gen
    gids = case.meta.get("gen_ids") or []
    for k in range(case.ng):
        bus = int(g[k, GEN_BUS])
        seen[bus] += 1
        gid = str(gids[k]) if k < len(gids) else str(seen[bus])
        mbase = g[k, MBASE] or case.base_mva
        lines.append(", ".join([str(bus), _name(gid, 2), _f(g[k, PG]), _f(g[k, QG]), _f(g[k, QMAX]), _f(g[k, QMIN]),
                                _f(g[k, VG]), "0", _f(mbase), "0.0", "1.0", "0.0", "0.0", "1.0",
                                "1" if g[k, GEN_STATUS] > 0 else "0", "100.0", _f(g[k, PMAX]), _f(g[k, PMIN]),
                                "1", "1.0", "0", "1.0", "0", "1.0", "0", "1.0", "0", "1.0"]))
    lines.append("0 / END OF GENERATOR DATA, BEGIN BRANCH DATA")
    ids = case.bus_ids
    ckt = [str(c)[:2] or "1" for c in case.branch_ckt]
    for k in np.flatnonzero(~xf):
        r = br[k]
        if (r[TAP] != 0 and abs(r[TAP] - 1.0) > 1e-12) or r[SHIFT] != 0:
            raise ValueError(f"branch {k} is classed as a line but has a tap or phase shift")
        lines.append(", ".join([str(ids[f[k]]), str(ids[t[k]]), _name(ckt[k], 2), _f(r[BR_R]), _f(r[BR_X]),
                                _f(r[BR_B]), _f(r[RATE_A]), _f(r[RATE_B]), _f(r[RATE_C]), "0.0", "0.0", "0.0", "0.0",
                                "1" if r[BR_STATUS] > 0 else "0", "1", "0.0", "1", "1.0"]))
    lines.append("0 / END OF BRANCH DATA, BEGIN TRANSFORMER DATA")
    for k in np.flatnonzero(xf):
        r = br[k]
        lines.append(", ".join([str(ids[f[k]]), str(ids[t[k]]), "0", _name(ckt[k], 2), "1", "1", "1", "0.0", "0.0",
                                "2", "'            '", "1" if r[BR_STATUS] > 0 else "0", "1", "1.0", "0", "1.0",
                                "0", "1.0", "0", "1.0", "'            '"]))
        lines.append(f"{_f(r[BR_R])}, {_f(r[BR_X])}, {_f(case.base_mva)}")
        lines.append(", ".join([_f(r[TAP] or 1.0), "0.0", _f(r[SHIFT]), _f(r[RATE_A]), _f(r[RATE_B]), _f(r[RATE_C]),
                                "0", "0", "1.1", "0.9", "1.1", "0.9", "33", "0", "0.0", "0.0", "0.0"]))
        lines.append("1.0, 0.0")
    lines.append("0 / END OF TRANSFORMER DATA, BEGIN AREA DATA")
    for a, name in sorted(case.area_names.items()):
        lines.append(f"{a}, 0, 0.0, 10.0, {_name(name)}")
    secs = ["AREA", "TWO-TERMINAL DC", "VOLTAGE SOURCE CONVERTER", "IMPEDANCE CORRECTION", "MULTI-TERMINAL DC",
            "MULTI-SECTION LINE", "ZONE"]
    for a, nxt in zip(secs, secs[1:]):
        lines.append(f"0 / END OF {a} DATA, BEGIN {nxt} DATA")
    for z, name in sorted(case.zone_names.items()):
        lines.append(f"{z}, {_name(name)}")
    rest = ["ZONE", "INTER-AREA TRANSFER", "OWNER", "FACTS DEVICE", "SWITCHED SHUNT", "GNE DEVICE",
            "INDUCTION MACHINE"]
    for a, nxt in zip(rest, rest[1:] + [None]):
        lines.append(f"0 / END OF {a} DATA" + (f", BEGIN {nxt} DATA" if nxt else ""))
    lines.append("Q")
    return "\n".join(lines) + "\n"
