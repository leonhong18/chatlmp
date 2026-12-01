"""The Transfer tool's PTDF view and the Contingency tool's N-1 ranking as payloads: their routes
(`tools/builtin.py`) return them and the agent commands `ptdf` and `n1` (`agent/commands/network.py`) build their
frames from them, so the UI and an agent read the same numbers."""
from __future__ import annotations

import numpy as np

from ..base.identity import tag
from ..engine.contingency import ContingencyOptions
from ..model.case import RATE_A
from .results import arr


def ptdf_payload(s, source: dict, sink: dict, basis: str = "gen") -> dict:
    """Power transfer distribution factors for a source→sink transfer (`source`, `sink`: `{"kind", "id"}` of a bus,
    area, zone, bus set or the system), the most sensitive branches, and the headroom-limited transfer capability on
    the DC base case of the current state. An endpoint the case does not have raises KeyError or ValueError."""
    r = s.ptdf(source, sink, basis)
    v = r["ptdf"]
    rate = s.case.branch[:, RATE_A]
    order = np.argsort(-np.abs(v))[:15]
    # Headroom-limited transfer capability on the DC base case of the current state (first-limiting
    # element, no contingencies). A fresh solve on the cached factor costs well under a millisecond.
    base = s.solver().solve(s.state.pg, s.pd).pf
    with np.errstate(divide="ignore", invalid="ignore"):
        lim = np.where(v > 1e-4, (rate - base) / v, np.where(v < -1e-4, (-rate - base) / v, np.inf))
    lim[(rate <= 0) | ~s.topo.branch_on] = np.inf
    # elements already over their rating in the base case cannot set a headroom: skipped and counted
    # (PowerWorld's ATC option), otherwise one pre-existing overload makes the capability negative
    pre = (rate > 0) & s.topo.branch_on & (np.abs(base) > rate)
    lim[pre] = np.inf
    k = int(np.argmin(lim))
    k = k if np.isfinite(lim[k]) else None  # nothing limits the transfer (an unrated case): no limiting branch
    return {
        "ptdf": arr(v, 4),
        "source": {"kind": r["source"].kind, "id": r["source"].id, "label": r["source"].label,
                   "buses": r["source"].buses.tolist(), "weights": arr(r["source"].weights, 4)},
        "sink": {"kind": r["sink"].kind, "id": r["sink"].id, "label": r["sink"].label,
                 "buses": r["sink"].buses.tolist(), "weights": arr(r["sink"].weights, 4)},
        "top": [{"branch": int(b), "label": s.case.branch_label(int(b)), "ptdf": round(float(v[b]), 4)} for b in order],
        "max_abs": round(float(np.abs(v).max()), 4),
        "limit": {"mw": None if k is None else round(float(lim[k]), 1), "branch": k,
                  "label": None if k is None else s.case.branch_label(k), "skipped_overloaded": int(pre.sum())},
        "ms": round(r["ms"], 3),
        "threshold": s.approx.ptdf_threshold,
    }


_N1_TOL = ContingencyOptions()
N1_NOTE = ("violations already in the base case are not counted: an outage counts only a violation it adds, or one it "
           f"worsens (a loading up by more than {_N1_TOL.worsened_pct:g} point{'' if _N1_TOL.worsened_pct == 1 else 's'} "
           "of its rating, a voltage more than "
           f"{_N1_TOL.worsened_pu:g} pu further outside its limit); with_any_violations also counts the outages that "
           "only repeat the base case's (base_violations)")


def ctg_payload(s, out: dict, limit: int, job=None) -> dict:
    """Ranked outages (top `limit`) and the sweep's counts, for a finished or partial N-1. A background `job` labels
    and names its rows from the network it ran on (an edit since then makes it stale, not renamed)."""
    c = s.case if job is None else job.case
    names = c.bus_names
    kv = c.branch_kv()

    def lab(k):
        return c.branch_label(k)

    mon = c.meta.get("monitor")
    itfs = mon.interfaces if mon is not None else []
    gen_ids = c.meta.get("gen_ids") or []

    def gen_lab(g):
        return f"Gen {gen_ids[g] if g < len(gen_ids) else g + 1} at {names[c.gen_bus[g]]}"

    def outage_label(o):
        if o.name:
            return o.name
        return lab(o.branch) if o.branch >= 0 else ", ".join(gen_lab(g) for g in o.gens)

    items = []
    for rank, o in enumerate(out["outages"][:limit], 1):
        item = {
            "rank": rank, "branch": o.branch, "label": outage_label(o),
            "kv": float(kv[o.branch]) if o.branch >= 0 else None,
            "branches": list(o.opened), "gens": list(o.gens),
            "elements": [lab(k) for k in o.opened] + [gen_lab(g) for g in o.gens] if o.name else None,
            "not_simulated": list(o.not_simulated),
            "radial": o.radial, "islanded": len(o.islanded_buses), "lost_mw": round(o.lost_mw, 1),
            "lost_gen_mw": round(o.lost_gen_mw, 1),
            "dc": {"max_loading": round(o.dc_max_loading, 1), "worst": o.dc_worst_branch,
                   "worst_label": lab(o.dc_worst_branch) if o.dc_worst_branch >= 0 else None,
                   "overloads": [{"branch": l, "label": lab(l), "loading": round(p, 1), "base": round(b, 1),
                                  "added": added} for l, p, b, added in o.dc_overloads],
                   "new": o.dc_new, "worsened": o.dc_worsened},
            "ac": None,
        }
        if o.ac is not None:
            a = o.ac
            item["ac"] = {
                "converged": a["converged"], "ms": a["ms"], "iterations": a["iterations"],
                "max_loading": None if a["max_loading"] is None else round(a["max_loading"], 1),
                "overloads": [{"branch": l, "label": lab(l), "loading": round(p, 1),
                               "base": None if b is None else round(b, 1), "added": added}
                              for l, p, b, added in a["overloads"]],
                "voltage": [{"bus": b, "name": names[b], "vm": round(v, 4), "limit": lim,
                             "base": None if bv is None else round(bv, 4), "added": added}
                            for b, v, lim, bv, added in a["voltage"]],
                "vmin": None if a.get("vmin") is None else round(a["vmin"], 4),
                "severity": round(a["severity"], 2), "severity_all": round(a["severity_all"], 2),
                "new": a.get("new"), "worsened": a.get("worsened"),
                "interfaces": [{"name": itfs[i]["name"], "mw": round(mw, 1), "loading": round(p, 1),
                                "missing": list(itfs[i].get("missing") or [])} for i, mw, p in a.get("interfaces", [])],
            }
        items.append(item)

    # The counts are of what each outage adds to the base case (engine/contingency.py's module docstring): a new
    # violation, or a base-case one it makes materially worse. `with_any_violations` also counts the outages that only
    # repeat violations the base case already has.
    def violating(o) -> bool:
        if o.ac is not None:
            return (not o.ac["converged"]) or bool(o.ac["overloads"]) or bool(o.ac["voltage"]) \
                or bool(o.ac.get("interfaces"))
        return bool(o.dc_overloads) or bool(o.dc_interfaces)

    def adds(o) -> bool:
        if o.ac is not None:
            return (not o.ac["converged"]) or bool(o.ac.get("new", 1)) or bool(o.ac.get("worsened"))
        return bool(o.dc_new or o.dc_worsened)

    def new(o) -> bool:
        return bool(o.ac.get("new", 1)) if o.ac is not None else bool(o.dc_new)

    outs = out["outages"]
    n_any = sum(1 for o in outs if violating(o))
    n_div = sum(1 for o in outs if o.ac is not None and not o.ac["converged"])
    n_volt = sum(1 for o in outs if o.ac is not None and o.ac["converged"] and o.ac.get("voltage_added"))
    bv = out.get("base_violations") or {}
    n_base = int(sum(bv.values()))
    p = {"items": tag(s if job is None else job.ids, items), "screened": out["screened"], "ac_confirmed": out["ac_confirmed"], "base": out["base"],
         "with_violations": sum(1 for o in outs if adds(o)), "with_new_violations": sum(1 for o in outs if new(o)),
         "with_any_violations": n_any, "diverged": n_div, "voltage_violations": n_volt,
         "base_violations": n_base, "base_violations_by_kind": dict(bv),
         "violations_note": N1_NOTE,
         "timings": {k: round(v, 1) for k, v in out["timings"].items()}, "version": s.version}
    if not (c.branch[:, RATE_A] > 0).any() and not itfs:  # a loading of 0 everywhere only means nothing is rated
        p["notes"] = [f"no branch in {c.id} has a thermal rating: no outage can overload a branch (voltages and "
                      "convergence are still checked)"]
    return p
