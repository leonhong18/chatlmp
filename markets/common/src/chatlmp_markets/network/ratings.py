"""Line ratings from OpenStreetMap's bundle tag, where it is given.

The core rates an overhead line by its voltage class alone (`chatlmp.model.typical`): one conductor per class, bundled
as that class typically is (one subconductor up to 230 kV, two at 345 kV, three at 500 kV, four at 765 kV), and the
rating is the conductor's ampacity times its subconductors times √3·kV. OpenStreetMap's `wires` tag says how many
subconductors a way's bundle has (`single`, `double`, `triple`, `quad`, or a number). Where every way of a line
carries one, `apply` scales the line's ratings by tagged subconductors over the class's typical ones, the weakest way
along the line deciding; everywhere else the class rating stands.

What this does not do: it keeps the class's conductor (OpenStreetMap does not say which), and it leaves resistance and
reactance at the class's values, which a different bundle would also change. Cables keep the cable table's rating.
The coverage (`report`) says how many lines the tag reached.
"""
from __future__ import annotations

import re
from collections.abc import Mapping

import numpy as np
import pandas as pd
from chatlmp.model.case import RATE_A, RATE_B, RATE_C, Case

WORDS = {"single": 1, "double": 2, "triple": 3, "quad": 4, "quadruple": 4, "quintuple": 5, "sextuple": 6}
METHOD = ("RATE_A, RATE_B and RATE_C of an overhead line scaled by OpenStreetMap's `wires` (subconductors per bundle) "
          "over its class's typical bundle, where every way of the line is tagged (the weakest way deciding); the "
          "class rating elsewhere")


def bundle_count(tag) -> int | None:
    """Subconductors per bundle from one `wires` value, or None when it is absent or not a count."""
    if tag is None or (isinstance(tag, float) and np.isnan(tag)):
        return None
    s = str(tag).strip().lower()
    if s in WORDS:
        return WORDS[s]
    return int(s) if re.fullmatch(r"[1-8]", s) else None


def typical_bundles() -> dict[float, int]:
    """The class → subconductors of the core's typical line table."""
    from chatlmp.model.typical import LINES

    return {float(kv): int(n) for kv, _c, n, _s, _g in LINES}


def _way_bundles(lines: pd.DataFrame, kv_class) -> dict[tuple[int, float], int]:
    """(way id, class) → subconductors, for each tagged way. A way with several voltages and one `wires` value per
    voltage gives each class its own; one value applies to all its classes."""
    from chatlmp.osm_region.network import parse_volts

    out: dict[tuple[int, float], int] = {}
    if "wires" not in lines:
        return out
    for osm, volts, wires in zip(lines["osm_id"].astype(int), lines["voltage"], lines["wires"]):
        if wires is None or (isinstance(wires, float) and np.isnan(wires)):
            continue
        classes = [kv_class(v) for v in parse_volts(volts)]
        toks = str(wires).split(";")
        for i, c in enumerate(classes):
            if c is None:
                continue
            n = bundle_count(toks[i] if len(toks) == len(classes) else toks[0])
            if n is not None:
                out[(int(osm), float(c))] = n
    return out


def factors(branches: pd.DataFrame, lines: pd.DataFrame, kv_class) -> tuple[np.ndarray, np.ndarray]:
    """(factor per branch row, covered mask). A row is covered when it is an overhead line of a class in the typical
    table and every way it follows has a bundle count for its class; its factor is the smallest count over the class's
    typical one. Other rows get 1.0."""
    typical = typical_bundles()
    tagged = _way_bundles(lines, kv_class)
    f = np.ones(len(branches))
    covered = np.zeros(len(branches), bool)
    for i, (kind, kv, ways, typ) in enumerate(zip(branches["kind"], branches["kv"], branches["ways"], branches["type"])):
        n0 = typical.get(float(kv))
        if kind != "line" or n0 is None or "cable" in str(typ).lower():
            continue
        ids = [int(float(w)) for w in str(ways).split(";") if w.strip() and w.strip() not in ("None", "nan")]
        counts = [tagged.get((w, float(kv))) for w in ids]
        if ids and all(c is not None for c in counts):
            f[i] = min(counts) / n0
            covered[i] = True
    return f, covered


def apply(case: Case, branches: pd.DataFrame, lines: pd.DataFrame, kv_class) -> dict:
    """Scales `case`'s line ratings in place (its branch rows are `branches`' rows, in order, as `to_case` writes them)
    and records the method and coverage in `case.meta["ratings"]`. Returns the report."""
    if case.branch.shape[0] != len(branches):
        raise ValueError(f"the case has {case.branch.shape[0]} branches and the network {len(branches)}: not the same rows")
    f, covered = factors(branches, lines, kv_class)
    for col in (RATE_A, RATE_B, RATE_C):
        case.branch[:, col] = np.where(case.branch[:, col] > 0, case.branch[:, col] * f, case.branch[:, col])
    rep = report(branches, f, covered)
    case.meta["ratings"] = {"method": METHOD, "covered_lines": rep["covered_lines"], "lines": rep["lines"],
                            "covered_km_share": rep["covered_km_share"]}
    return rep


def report(branches: pd.DataFrame, f: np.ndarray, covered: np.ndarray) -> dict:
    """Coverage of the bundle tag: lines and circuit-km covered, overall and by class, and the factors used."""
    line = (branches["kind"] == "line").to_numpy()
    km = branches["km"].to_numpy(float)
    kv = branches["kv"].to_numpy(float)
    by: dict[str, dict] = {}
    for c in sorted(set(kv[line]), reverse=True):
        m = line & (kv == c)
        cm = m & covered
        by[f"{c:g}"] = {"lines": int(m.sum()), "covered": int(cm.sum()),
                        "km_share": round(float(km[cm].sum() / km[m].sum()), 4) if km[m].sum() else 0.0,
                        "factors": {f"{x:g}": int(n) for x, n in zip(*np.unique(np.round(f[cm], 3), return_counts=True))}}
    total_km = km[line].sum()
    return {"method": METHOD, "lines": int(line.sum()), "covered_lines": int((line & covered).sum()),
            "covered_km_share": round(float(km[line & covered].sum() / total_km), 4) if total_km else 0.0,
            "changed_lines": int((line & covered & (f != 1.0)).sum()), "by_class": by}


__all__ = ["METHOD", "WORDS", "apply", "bundle_count", "factors", "report", "typical_bundles"]
