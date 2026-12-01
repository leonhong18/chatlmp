"""Transfer capability with contingencies (FCITC) and the hosting screen as payloads (docs/hosting.md).

The Transfer and Hosting tools' routes (`tools/transfer.py`) return them and the agent commands `atc` and `hosting`
(`agent/commands/transfer.py`) build their frames from them, so the UI, the API, the CLI and the MCP tools show the
same numbers.
"""
from __future__ import annotations

from typing import Literal

import numpy as np
from pydantic import BaseModel, model_validator

from ..base.identity import tag
from ..engine.hosting import HostingOptions, HostingResult, hosting
from ..engine.transfer import Limiter, Screen, TransferResult, monitoring_notes
from ..model.case import BASE_KV, BUS_AREA, RATE_A, ZONE
from .results import arr
from .values import value


class Endpoint(BaseModel):
    kind: Literal["bus", "area", "zone", "buses", "system"]
    id: int | str | list[int] = 0


class Direction(BaseModel):
    """A transfer direction: source and sink endpoints. As a string: `area:5>area:8` (CLI shorthand)."""

    source: Endpoint
    sink: Endpoint

    @model_validator(mode="before")
    @classmethod
    def _parse(cls, v):
        if isinstance(v, str):
            form = "give source>sink as kind:id, e.g. area:5>area:8 or bus:5001>system:0"
            if v.count(">") != 1:
                raise ValueError(f"{v!r} is not a direction: {form}")
            a, b = (value(x.strip()) for x in v.split(">", 1))
            if not isinstance(a, dict) or not isinstance(b, dict):
                raise ValueError(f"{v!r} is not a direction: {form}")
            return {"source": a, "sink": b}
        return v


def _ep(g) -> dict:
    return {"kind": g.kind, "id": g.id if not isinstance(g.id, np.ndarray) else g.id.tolist(), "label": g.label,
            "n_buses": int(len(g.buses))}


def element_view(sc: Screen, e: int) -> dict:
    mon, case = sc.mon, sc.case
    k = int(mon.branch[e])
    return {"element": mon.names[e], "branch": k if k >= 0 else None, "kv": float(mon.kv[e]),
            "interface": k < 0}


def ctg_view(sc: Screen, c: int) -> dict:
    br, gens = sc.ctg_elements(c)
    return {"contingency": sc.ctg_name(c), "contingency_id": int(c), "ctg_branches": br, "ctg_gens": gens}


def _r(v, nd=1):
    return None if v is None or not np.isfinite(v) else round(float(v), nd)


def ac_view(a: dict, dc_mw: float | None = None) -> dict:
    """An AC confirmation (`engine.transfer.ac_transfer_limit`) as the tools show it: the `bracket` of a search that
    ran out of solves (`not_located`) kept, and the AC limit's change against the DC one only where there is an AC
    limit (`converged`, `collapse`), never from a bracket's lower end."""
    out = {"status": a["status"], "mw": _r(a.get("mw")), "flow": _r(a.get("flow")), "solves": a["solves"],
           "ms": a.get("ms"), "delta_pct": _r(100.0 * (a["mw"] - dc_mw) / dc_mw, 2)
           if a["status"] in ("converged", "collapse") and a.get("mw") is not None and dc_mw else None}
    if a.get("bracket") is not None:
        out["bracket"] = [_r(v) for v in a["bracket"]]
    return out


def limiter_row(sc: Screen, lim: Limiter, rank: int, status: str) -> dict:
    row = {"rank": rank, **element_view(sc, lim.element), **ctg_view(sc, lim.contingency),
           "mw": _r(lim.mw), "otdf": _r(lim.otdf, 4), "ptdf": _r(lim.ptdf, 4), "p0": _r(lim.p0),
           "limit": _r(lim.limit), "headroom": _r(lim.headroom), "status": status, "ac": None}
    if lim.ac is not None:
        row["ac"] = ac_view(lim.ac, lim.mw if lim.mw > 0 else None)
    return row


def atc_payload(sc: Screen, results: list[TransferResult], state: str, limit: int = 50) -> dict:
    dirs = []
    for i, r in enumerate(results):
        rows = []
        for rank, lim in enumerate(r.limiters[:limit], 1):
            status = "binding" if r.fcitc is not None and abs(lim.mw - r.fcitc) <= 1e-6 else "limiting"
            rows.append(limiter_row(sc, lim, rank, status))
        dirs.append({
            "index": i, "label": r.label, "source": _ep(r.source), "sink": _ep(r.sink), "fcitc": _r(r.fcitc),
            "limiters": rows, "pairs": r.pairs,
            "pre_existing": {"count": r.n_pre_existing,
                             "rows": [limiter_row(sc, p, j, "pre_existing") for j, p in enumerate(r.pre_existing[:20], 1)]},
            "timings": {k: round(v, 1) for k, v in r.timings.items()},
        })
    out = {"state": state, "directions": dirs,
           "counts": {"monitored": int(sc.mon.n), "contingencies": int(sc.active.sum()), "skipped": sc.skipped}}
    notes = monitoring_notes(sc)
    if notes:  # a null FCITC with no limiter only means nothing could bind
        out["notes"] = notes
    return out


SIDE_TITLE = {"gen": "injection", "load": "withdrawal"}


def hosting_payload(res: HostingResult, limit: int = 25) -> dict:
    """Every candidate bus's capability per side (arrays, for the map) plus the elements and contingencies the
    limiters name, the best sites per side and their AC confirmations."""
    sc, case = res.screen, res.screen.case
    B = res.buses
    els: dict = {}
    ctgs: dict = {}
    out = {"state": res.state, "balance": res.balance, "max_mw": res.options.max_mw, "buses": B.tolist(),
           "counts": res.counts, "timings": {k: round(v, 1) for k, v in res.timings.items()},
           "options": res.options.model_dump()}
    for s in ("gen", "load"):
        side = getattr(res, s)
        for e in np.unique(side.element[side.element >= 0]):
            els[str(int(e))] = element_view(sc, int(e))
        for c in np.unique(side.contingency[side.element >= 0]):
            ctgs[str(int(c))] = ctg_view(sc, int(c))
        ok = np.flatnonzero(side.element >= 0)
        top = ok[np.argsort(-side.mw[ok], kind="stable")][:limit]
        ac = {a["index"]: a for a in side.ac}
        out[s] = {
            "mw": arr(side.mw, 1), "capped": side.capped.astype(bool).tolist(),
            "element": side.element.astype(int).tolist(), "contingency": side.contingency.astype(int).tolist(),
            "tdf": arr(side.tdf * (1 if s == "gen" else -1), 4),
            "median": _r(float(np.median(side.mw))), "capped_count": int(side.capped.sum()),
            "top": [site_row(res, s, int(i), ac.get(int(i))) for i in top],
            "ac": [{"index": a["index"], "bus": int(case.bus[B[a["index"]], 0]), "status": a["status"],
                    "mw": _r(a.get("mw")), "dc_mw": _r(a.get("dc_mw"))} for a in side.ac],
        }
    out["elements"], out["contingencies"] = els, ctgs
    notes = monitoring_notes(sc)
    if notes:  # every site at max_mw only means nothing could bind
        out["notes"] = notes
    return out


def tag_hosting(source, p: dict) -> dict:
    """A hosting payload with names beside the positions of its limiters and best sites (the per-bus arrays stay)."""
    p["elements"] = tag(source, p["elements"])
    for side in ("gen", "load"):
        p[side]["top"] = tag(source, p[side]["top"])
    return p


def site_row(res: HostingResult, side: str, i: int, ac: dict | None = None) -> dict:
    sc, case = res.screen, res.screen.case
    b = int(res.buses[i])
    s = getattr(res, side)
    row = {"index": i, "bus": int(case.bus[b, 0]), "name": case.bus_names[b], "kv": float(case.bus[b, BASE_KV]),
           "area": int(case.bus[b, BUS_AREA]), "zone": int(case.bus[b, ZONE]), "mw": _r(s.mw[i]),
           "capped": bool(s.capped[i])}
    lim = res.limiter(side, i)
    if lim is not None:
        el = element_view(sc, lim.element)
        el["limiter_kv"] = el.pop("kv")  # the site's own kV stays `kv`
        row.update({**el, **ctg_view(sc, lim.contingency), "tdf": _r(lim.otdf, 4),
                    "p0": _r(lim.p0), "limit": _r(lim.limit), "headroom": _r(lim.headroom)})
    if ac is not None:
        v = ac_view(ac)
        row["ac"] = {k: v[k] for k in ("status", "mw", "solves", "bracket") if k in v}
    return row


def limiter_flows(sc: Screen, x: np.ndarray, mw: float, contingency: int) -> dict:
    """Every branch's DC flow after `contingency` with `mw` transferred along `x` (the click-through view)."""
    from ..engine.network import topology
    from ..engine.sensitivity_service import cached_solver

    case, topo = sc.case, sc.topo
    br, gens = sc.ctg_elements(contingency)
    on = topo.branch_on.copy()
    on[br] = False
    go = topo.gen_on.copy()
    go[gens] = False
    t2 = topology(case, on, go)
    p = cached_solver(case, t2).solve(np.where(go, sc.pg, 0.0), sc.pd - mw * x).pf
    rate = case.branch[:, RATE_A]
    with np.errstate(divide="ignore", invalid="ignore"):
        loading = np.where(rate > 0, np.abs(p) / rate * 100, np.nan)
    return {"p": arr(p, 1), "loading": arr(loading, 1), "label": sc.ctg_name(contingency), "mw": _r(mw)}


def run_hosting(s_inputs: tuple, opts: HostingOptions, parallel=True, progress=None, cancel=None) -> HostingResult:
    case, topo, solver, pg, pd, vg, qd = s_inputs
    if case.meta.get("dc_only"):
        vg = qd = None
    return hosting(case, topo, solver, pg, pd, opts, vg=vg, qd=qd, parallel=parallel, progress=progress,
                   cancel=cancel)
