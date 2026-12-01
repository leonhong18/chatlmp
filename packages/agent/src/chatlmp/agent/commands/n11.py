"""n11: N-1-1 over the worst first outages of the DC N-1 screen (engine/n11.py, docs/n11.md), run as a job.

The frame holds every pair that adds a violation to its first outage (and every pair confirmed in AC) as the table
`pair`, ranked, with the id column `pair` (1 is the worst), and the first outages as the table `outage`. Sweeps select
`n11.summary.violating`, `pair.added[1]` or `max(pair.loading)`. The pairs that add nothing are counted in the summary.
Branches are `first_branch`, `second_branch`, `worst_branch` (and the outage table's `branch`, `n1_worst_branch`): view
positions here, which `ops.evaluate` turns into case rows beside their names (`agent/identity.py`), so a row fed back
into an edit names the branch it shows. It runs on the kernels on the case Network's array view whatever the `engine`
setting, as `n1` does (docs/pypsa.md), and like `n1` holds a case's voltage controls at the base AC solve's tap and
shunt positions (`Session.held_case`, docs/voltage-controls.md).
"""
from __future__ import annotations

import numpy as np
from pydantic import Field

from ...engine.dcpf import DCSolver
from ...engine.n11 import METHODS, N11Options, run_n11, violating
from ..errors import AgentError
from ..frame import Frame
from ..ops import NetworkInput, Op, Output, case_provenance, register
from .network import engine_provenance

DIGITS = {"loading": 1, "loading_first": 1, "added": 1, "lost_mw": 1, "lost_gen_mw": 1, "kv": 1, "n1_loading": 1,
          "ac_loading": 1, "ac_added": 1, "ac_vmin": 4, "ac_first_loading": 1}
AC_COLS = ("converged", "loading", "worst", "overloads", "new", "worsened", "added", "voltage", "voltage_new", "vmin",
           "islanded")


class N11In(NetworkInput):
    k: int = Field(25, ge=1, le=1000, description="first outages: the worst K of the DC N-1 screen")
    ac_top: int = Field(50, ge=0, le=10000, description="pairs re-solved in AC, worst first; 0 screens in DC only "
                                                        "(and from DC flows, as `n1 --ac-top-k 0` does)")
    monitored: bool = Field(True, description="apply the case's imported monitored set (.mon) when it has one")
    wait_s: float | None = Field(None, ge=0, description="MCP and --wait: return the job handle after this long")


class N11Out(Output):
    summary: dict = Field(description="first outages and pairs screened, pairs that add a violation (new or "
                                      "worsened overloads, new islands), how each was screened, AC counts, timings")
    worst: list[dict] = Field(description="the worst pairs, ranked by the overload the second outage adds to the "
                                          "first (% points), with the AC columns where confirmed")
    first_outages: list[dict] = Field(description="the first outages, worst DC N-1 first, with their pair counts")
    state: str | None = Field(None, description="present when the job stopped early: 'cancelled'")
    tables: dict | None = Field(None, description="with full: tables `pair` and `outage`, columnar")
    controls: dict | None = Field(None, description="a case with voltage controls: every pair holds the base AC "
                                                    "solve's tap and shunt positions (held_at_base), as `n1` does, "
                                                    "with that solve's ltc_moves, shunt_moves and converged "
                                                    "(docs/voltage-controls.md)")


def run_n11_op(inp: N11In, ctx) -> Frame:
    s = ctx.session
    if s.market is not None:
        raise AgentError("invalid_input", "a market case has no network for N-1-1",
                         "use a grid case (texas2k, ieee118, ieee300, an upload)")
    case = s.case
    solver = s.solver()
    dc = solver.solve(s.state.pg, s.pd)
    base_ac = held = None
    if inp.ac_top > 0 and not case.meta.get("dc_only"):
        r = s._solve_ac(engine="kernel")  # as N-1: the pair solves warm-start from its V and q-limit state
        base_ac = r["ac"] if r["ac"].converged else None
        held = r["controls"] if base_ac is not None else None
        if held is not None and held.moved:  # as N-1: the pairs hold the base solve's tap and shunt positions
            case = s.held_case(held)
            solver = DCSolver(case, s.topo)
            dc = solver.solve(s.state.pg, s.pd)
    base_flow = base_ac.sf.real if base_ac is not None else dc.pf
    opts = N11Options(k=inp.k, ac_top=inp.ac_top, monitor=case.meta.get("monitor") if inp.monitored else None)
    res = run_n11(case, s.topo, solver, base_flow, dc.pbus, base_ac, s.state.pg, s.state.vg, s.pd, s.qd, opts,
                  parallel=ctx.parallel, progress=ctx.progress, cancel=ctx.cancelled)
    p = res.pairs
    viol = violating(p)
    # ranked: violating pairs first, then the AC-confirmed rest (rows of a cancelled pool can finish out of order)
    keep = int(max(viol.sum(), max(res.ac, default=-1) + 1))
    lab = case.branch_label
    labels = {int(k): lab(int(k)) for k in np.unique(np.r_[p["first"][:keep], p["second"][:keep],
                                                             p["worst"][:keep][p["worst"][:keep] >= 0]])}
    pair = {"pair": np.arange(1, keep + 1, dtype=np.int64)}
    for c in ("first", "second"):
        pair[f"{c}_branch"] = p[c][:keep]
        pair[f"{c}_label"] = np.array([labels[int(k)] for k in p[c][:keep]], dtype=str)
    pair["worst_branch"] = p["worst"][:keep]
    pair["worst_label"] = np.array([labels.get(int(k), "") for k in p["worst"][:keep]], dtype=str)
    for c in ("loading", "loading_first", "overloads", "new", "worsened", "added", "islanded", "new_islanded",
              "lost_mw", "lost_gen_mw"):
        pair[c] = p[c][:keep]
    pair["method"] = np.array([METHODS[m] for m in p["method"][:keep]], dtype=str)
    ac = [res.ac.get(r) for r in range(keep)]
    pair["ac_solved"] = np.array([a is not None for a in ac])
    for c in AC_COLS:
        vals = [np.nan if a is None or a.get(c) is None else a[c] for a in ac]
        if c == "converged":
            pair["ac_converged"] = np.array([bool(a and a["converged"]) for a in ac])
        elif c in ("loading", "added", "vmin"):
            pair[f"ac_{c}"] = np.array(vals, dtype=float)
        else:
            name = "ac_worst_branch" if c == "worst" else f"ac_{c}"
            pair[name] = np.array([-1 if np.isnan(v) else int(v) for v in vals], dtype=np.int64)
    pair["ac_message"] = np.array([(a or {}).get("message", "") for a in ac], dtype=str)

    per_first = {int(k): int(n) for k, n in zip(*np.unique(p["first"], return_counts=True))}
    viol_first = {int(k): int(n) for k, n in zip(*np.unique(p["first"][viol], return_counts=True))}
    kv = case.branch_kv()
    firsts = res.first
    outage = {"outage": np.arange(1, len(firsts) + 1, dtype=np.int64),
              "branch": np.array([o.branch for o in firsts], dtype=np.int64),
              "label": np.array([lab(o.branch) for o in firsts], dtype=str),
              "kv": np.array([kv[o.branch] for o in firsts], dtype=float),
              "radial": np.array([bool(o.radial) for o in firsts]),
              "n1_loading": np.array([o.dc_max_loading for o in firsts], dtype=float),
              "n1_worst_branch": np.array([o.dc_worst_branch if res.monitored else -1 for o in firsts],
                                          dtype=np.int64),
              "pairs": np.array([per_first.get(o.branch, 0) for o in firsts], dtype=np.int64),
              "violating": np.array([viol_first.get(o.branch, 0) for o in firsts], dtype=np.int64),
              "ac_first_converged": np.array([bool(res.first_ac.get(o.branch, {}).get("converged")) for o in firsts]),
              "ac_first_loading": np.array([np.nan if res.first_ac.get(o.branch, {}).get("max_loading") is None
                                            else res.first_ac[o.branch]["max_loading"] for o in firsts], dtype=float)}
    confirmed = [a for a in res.ac.values()]
    t = res.timings
    summary = {
        "first_outages": len(firsts), "screened": res.screened, "pairs": int(len(p["first"])),
        "monitored": res.monitored, "base": res.base,
        "violating": int(viol.sum()), "new": int((p["new"] > 0).sum()), "worsened": int((p["worsened"] > 0).sum()),
        "islanding": int((p["new_islanded"] > 0).sum()),
        "max_added": None if not len(p["added"]) else round(float(p["added"].max()), 1),
        "methods": {"woodbury": t["woodbury_pairs"], "island": t["island_pairs"], "refactor": t["refactored_pairs"]},
        "ac_confirmed": len(confirmed),
        "ac_violating": sum(1 for a in confirmed if a["converged"] and (a["added"] > 0 or a["voltage_new"] > 0)),
        "ac_diverged": sum(1 for a in confirmed if not a["converged"]),
        "timings": {k: round(t[k], 1) for k in ("n1_ms", "screen_ms", "ac_ms", "total_ms")},
    }
    sc = {"summary": summary, "state": res.state, "partial": res.state != "done",
          "_prov": {**case_provenance(s), "engine": engine_provenance("kernel")}, "_digits": DIGITS}
    if held is not None:
        sm = held.summary()
        sc["controls"] = {"held_at_base": True, **{k: sm[k] for k in ("ltc_moves", "shunt_moves", "converged")}}
    return Frame(sc, {"pair": pair, "outage": outage})


def present_n11(frame: Frame, inp) -> dict:
    sc = frame.scalars
    out = {"summary": sc["summary"],
           "worst": frame.rows("pair", range(min(inp.limit, frame.size("pair")))),
           "first_outages": frame.rows("outage", range(min(inp.limit, frame.size("outage"))))}
    for r in out["worst"]:  # nulls, not the table's sentinels (-1, ""), where there is nothing to show
        if r["loading"] is None:  # nothing rated or monitored: no worst branch
            r["worst_branch"] = r["worst_label"] = None
        keep = ("ac_solved", "ac_converged", "ac_islanded", "ac_message") if r["ac_solved"] else ("ac_solved",)
        for c in r:
            if c.startswith("ac_") and c not in keep and (not r["ac_converged"] or r[c] == -1):
                r[c] = None
        if not r["ac_solved"]:
            r["ac_converged"] = None
        r["ac_message"] = r.get("ac_message") or None
    for r in out["first_outages"]:
        if r["n1_worst_branch"] is not None and r["n1_worst_branch"] < 0:
            r["n1_worst_branch"] = None
    for r in out["worst"] + out["first_outages"]:  # the name of an element that is not there (agent/identity.py: "")
        for c in r:
            if c.endswith("_key") and r[c] == "":
                r[c] = None
    if sc.get("partial"):
        out["state"] = sc["state"]
    if sc.get("controls"):
        out["controls"] = sc["controls"]
    if inp.full:
        out["tables"] = frame.columnar()
    return out


register(Op("n11", "N-1-1: every second outage after the worst K first outages of the DC N-1 screen (exact rank-2 "
                   "updates), pairs ranked by what the second outage adds, the top M re-solved in AC; a job",
            N11In, run_n11_op, present_n11, N11Out, targeted=True, cacheable=True, long=True, job_prefix="n11",
            examples=["chatlmp n11 --case texas2k",
                      "chatlmp n11 --case texas2k --k 10 --ac-top 0 --limit 5 --format table   # DC only",
                      "chatlmp n11 --case texas2k --k 25 --ac-top 50 --detach",
                      "chatlmp n11 --case texas2k --edit \"branch_rating branch=2947 mva=900\""],
            next=["chatlmp jobs results <job> --full  (every pair that adds a violation: table pair)",
                  "chatlmp ac --case <id> --edit \"branch_status branch=<first_key> on=false\" "
                  "--edit \"branch_status branch=<second_key> on=false\"  (one pair in full)",
                  "chatlmp lodf --case <id> --outage <first_key> --outage <second_key>  (the pair's factors)",
                  "chatlmp n1 --case <id>  (each outage on its own)"]))
