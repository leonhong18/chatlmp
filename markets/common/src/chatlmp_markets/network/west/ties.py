"""The tie set by area pair and voltage, and its check against what is published (the Western build's tie gate).

`pair_table` rolls the branch-level ties (`nodes.areas.ties`) up by area pair and kV, with each side's rating summed.
`interchange` reads EIA-930's BA-to-BA hourly files, and `check` puts the two side by side with the DC links:

- `match`: a tie set and published interchange agree the pair is connected, and the tie set can carry the flow;
- `short`: connected, but less capacity than the 99th-percentile published flow, so something is missing or is a
  through-path scheduled across a third BA;
- `missing_in_network`: published flow with no tie in the network;
- `not_published`: ties in the network, no published pair.

EIA-930 reports each direction separately and the two disagree, so a pair's size is the mean of both sides' absolute
flows. A row is never called wrong without a reason: every non-`match` row carries the likeliest explanation available
from the tables here, and the report states what was checked by hand.
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path

import numpy as np
import pandas as pd

from ...nodes.areas import Branch, Tie, TieReport, tie_counts
from .evidence import ALIAS, GENERATION_ONLY
from .region import KV_CLASSES, SPP_WEST

ROLLUP = {a: "SWPW" for a in SPP_WEST}
ACTIVE_MW = 1.0  # a pair below this on both sides is treated as not interchanging
EAST = frozenset({"SWPP", "SPC", "MISO"})  # Eastern BAs a Western pair can name through a DC tie


def pair_of(a: str, b: str) -> tuple[str, str]:
    return tuple(sorted((a, b)))


def rollup(area: str) -> str:
    return ROLLUP.get(area, area)


def branch_rows(net) -> tuple[list[Branch], dict[str, float]]:
    """Station-level branches of a built network (`Net`) and each branch's rating: only lines between different nodes
    (a transformer's two ends are one node)."""
    node = net.buses.node.to_numpy(object)
    out, rate = [], {}
    for i, r in enumerate(net.branches.itertuples()):
        if r.kind != "line":
            continue
        a, b = node[r.f], node[r.t]
        if a != b:
            b_id = f"b{i}"
            out.append(Branch(b_id, a, b, float(r.kv), "line"))
            rate[b_id] = float(r.rate)
    return out, rate


def pair_table(report: TieReport, rates: Mapping[str, float], classes: Sequence[float] = KV_CLASSES) -> pd.DataFrame:
    """Area pair by kV: `n` ties, `n_weak` of them with an end assigned only by a polygon or the graph, `mw` of ratings."""
    rows: dict[tuple, dict] = {}
    for t in report.ties:
        kv = t.kv
        key = (*t.pair, kv)
        row = rows.setdefault(key, {"area_a": t.pair[0], "area_b": t.pair[1], "kv": kv, "n": 0, "n_weak": 0, "mw": 0.0})
        row["n"] += 1
        row["n_weak"] += int(t.weak)
        row["mw"] += rates.get(t.branch, 0.0)
    return pd.DataFrame(sorted(rows.values(), key=lambda r: (r["area_a"], r["area_b"], -(r["kv"] or 0))),
                        columns=["area_a", "area_b", "kv", "n", "n_weak", "mw"])


def counts_by_voltage(report: TieReport, classes: Sequence[float] = KV_CLASSES) -> dict:
    return {f"{a}|{b}|{kv:g}": n for (a, b, kv), n in tie_counts(report.ties, classes).items() if kv is not None}


def interchange(paths: Iterable[str | Path]) -> pd.DataFrame:
    """EIA-930 BA-to-BA files → one row per reported direction: `ba`, `diba`, hours, mean, mean_abs, p99_abs."""
    frames = []
    for p in paths:
        frames.append(pd.read_csv(p, usecols=["Balancing Authority", "Directly Interconnected Balancing Authority", "Interchange (MW)"],
                                  dtype={"Interchange (MW)": str}))
    d = pd.concat(frames, ignore_index=True)
    d.columns = ["ba", "diba", "mw"]
    d["mw"] = pd.to_numeric(d["mw"].astype(str).str.replace(",", ""), errors="coerce")
    d = d.dropna(subset=["mw"])
    g = d.groupby(["ba", "diba"]).mw
    return pd.DataFrame({
        "hours": g.size(),
        "mean": g.mean(),
        "mean_abs": g.apply(lambda s: s.abs().mean()),
        "p99_abs": g.apply(lambda s: s.abs().quantile(0.99)),
    }).reset_index()


def published_pairs(rows: pd.DataFrame, areas: Iterable[str] | None = None) -> pd.DataFrame:
    """One row per unordered pair after roll-up, among `areas` (Western BAs and the East that a DC tie reaches): each
    side's `mean_abs`, the larger `p99_abs`, whether either is active."""
    out: dict[tuple[str, str], dict] = {}
    want = set(areas) if areas is not None else None
    for r in rows.itertuples():
        a, b = rollup(ALIAS.get(r.ba, r.ba)), rollup(ALIAS.get(r.diba, r.diba))
        if a == b or (want is not None and (a not in want or b not in want)) or {a, b} <= EAST:
            continue
        p = pair_of(a, b)
        row = out.setdefault(p, {"area_a": p[0], "area_b": p[1], "hours": 0, "mean_abs_a": np.nan, "mean_abs_b": np.nan, "p99_abs": 0.0})
        side = "a" if a == p[0] else "b"
        row[f"mean_abs_{side}"] = r.mean_abs
        row["hours"] = max(row["hours"], r.hours)
        row["p99_abs"] = max(row["p99_abs"], r.p99_abs)
    d = pd.DataFrame(out.values(), columns=["area_a", "area_b", "hours", "mean_abs_a", "mean_abs_b", "p99_abs"])
    d["mean_abs"] = d[["mean_abs_a", "mean_abs_b"]].mean(axis=1)
    d["active"] = d["mean_abs"].fillna(0) >= ACTIVE_MW
    return d


def _explain(status: str, a: str, b: str, tie_n: int, tie_mw: float, dc_mw: float, p99: float, transfer: bool) -> str:
    gen_only = (GENERATION_ONLY & {a, b})
    if gen_only:
        return f"{sorted(gen_only)[0]} is a generation-only BA: its flows are schedules to the host's wires, not ties"
    if status == "missing_in_network":
        if transfer:
            return "a WEIM transfer path in CAISO's node names; no wire joins the two BAs in OSM, so it is scheduled over a third BA or a tie the map lacks"
        return "published interchange with no tie found: a scheduled path over a third BA, a tie line on the wrong side of the assignment, or a line the map lacks"
    if status == "not_published":
        return "ties in the network with no published pair: an unassigned or mis-assigned station at the boundary, or a station the BA's reporting treats as internal"
    if status == "short":
        return (f"ties carry {tie_mw + dc_mw:,.0f} MW of ratings against a p99 flow of {p99:,.0f} MW: interchange scheduled over a "
                "third BA's wires counts against this pair, or a tie is missing")
    return ""


def check(pairs: pd.DataFrame, published: pd.DataFrame, dc_pairs: Mapping[tuple[str, str], float] | None = None,
          transfer: set[tuple[str, str]] | None = None) -> pd.DataFrame:
    """Every pair with ties, DC links or published interchange (module docstring). `pairs`: `pair_table`; areas are
    rolled up first so SPP West's WACM and WAUW meet EIA-930's SWPW. `transfer`: the WEIM transfer paths
    (`evidence.transfer_pairs`, from CAISO's node list, a local enrichment); `None` when that list was not read, and then
    `weim_path` is left empty (unknown) rather than false."""
    dc_pairs = dc_pairs or {}
    known = transfer is not None
    transfer = transfer or set()
    tie_n: dict = defaultdict(int)
    tie_mw: dict = defaultdict(float)
    for r in pairs.itertuples():
        a, b = rollup(r.area_a), rollup(r.area_b)
        if a == b:
            continue
        p = pair_of(a, b)
        tie_n[p] += int(r.n)
        tie_mw[p] += float(r.mw)
    pub = {tuple(k): v for k, v in published.set_index(["area_a", "area_b"]).to_dict("index").items()}
    rows = []
    for p in sorted(set(tie_n) | set(pub) | set(dc_pairs)):
        a, b = p
        n, mw, dc = tie_n.get(p, 0), tie_mw.get(p, 0.0), dc_pairs.get(p, 0.0)
        row = pub.get(p)
        active = bool(row and row.get("active"))
        p99 = float(row["p99_abs"]) if row else 0.0
        connected = n > 0 or dc > 0
        if active and not connected:
            status = "missing_in_network"
        elif connected and not row:
            status = "not_published"
        elif active and connected and (mw + dc) < p99:
            status = "short"
        elif connected:
            status = "match"
        else:
            status = "inactive"
        rows.append({"area_a": a, "area_b": b, "ties": n, "tie_mw": round(mw, 1), "dc_mw": round(dc, 1),
                     "published": row is not None, "active": active, "mean_abs_mw": round(float(row["mean_abs"]), 1) if row else None,
                     "p99_abs_mw": round(p99, 1) if row else None, "weim_path": (p in transfer) if known else None, "status": status,
                     "note": _explain(status, a, b, n, mw, dc, p99, p in transfer)})
    return pd.DataFrame(rows)


def seams(pairs: pd.DataFrame, areas: Iterable[str]) -> pd.DataFrame:
    """The pair table's rows that touch these areas (SPP West's seams, say)."""
    s = set(areas)
    return pairs[pairs.area_a.isin(s) ^ pairs.area_b.isin(s)].reset_index(drop=True)


__all__ = ["pair_table", "branch_rows", "counts_by_voltage", "interchange", "published_pairs", "check", "seams", "rollup",
           "pair_of", "ROLLUP", "ACTIVE_MW"]
