"""Lab rows for the engines: `engine_dc`, `engine_ac`, `engine_opf`, `engine_scopf` (Chat LMP's kernels against
PyPSA's solvers on the same Network; for `scopf`, the kernel's LP against PyPSA's LOPF grown by constraint generation)
and `pypsa_opf_reuse`, `pypsa_warm_start` (the PyPSA LOPF re-solved in place, and from the last basis).

The engine rows are the accuracy gate on the kernels, which solve every operation by default (the decision
of 2026-10-20, "Our engine solves"; docs/pypsa.md "The end state"): `decide` adopts the kernel for an operation (its
default stays the kernel) when, on every case the lab runs it on, the kernel is exact against PyPSA within the
exactness suite's tolerances (tests/test_pypsa_exact.py: 1e-6 MW and 1e-6° for `dc`; 1e-8 pu and rad with the same
units held at a reactive limit for `ac`; 1e-6 $/MWh at buses with load or generation, 1e-3 MW of dispatch and the same
binding and violated branches for `opf`; for `scopf` (tests/test_scopf_pypsa.py) λ and the LMPs at buses with load or
generation to 1e-6 relative, the objective to 1e-6 relative and both runs certified). An operation that fails it falls
back to PyPSA, the referee, until the kernel is fixed. Speed is measured and reported but no longer decides: the 10×
rule (`lab.RULE_SPEEDUP`) set these defaults until 2026-10-20 and still holds for the lab's other shortcuts. The
"exact" side is PyPSA, the "shortcut" side the kernel.

The speed reported is the map click the requirement priced ("a map click at about 2 s on PyPSA against
0.03 s on the native kernel"; the workload choice was decided on 2026-10-20, `opf-default-measure`): an outage, then
the re-solve, on a session as the UI and the agent commands run it (a new topology for both engines: the kernel
factorizes, PyPSA prepares a solve copy and, for the OPF, builds its LOPF), both in this process: PyPSA's OPF is never
isolated here (`CHATLMP_PYPSA_ISOLATE=never`, the default; decided 2026-10-20, `isolate-default`: a child's start
and pickling are not PyPSA's cost). It is the median over `CLICKS` outages that island nothing, and exactness is
checked on every one of them and on the base case (islanded topologies are tests/test_pypsa_exact.py's). Each engine's
steady state is reported beside it (`details["steady_ms"]`): the cached solve for `dc` and `ac` (the kernel's LU or
Jacobian ordering, PyPSA's prepared copy) and, for `opf`, a re-solve after a load change on the same topology (each
engine re-solves the LP it kept).
"""
from __future__ import annotations

import os
import time
from contextlib import contextmanager
from statistics import median

import numpy as np

from .. import config  # noqa: F401  (first: it adopts the settings' earlier names, legacy.py)
from ..model.case import BASE_KV, PMIN, RATE_A
from ..session import Session
from .experiments import result

OPS = {"engine_dc": "dc", "engine_ac": "ac", "engine_opf": "opf", "engine_scopf": "scopf"}
TOL = {"engine_dc": "1e-6 MW and 1e-6°", "engine_ac": "1e-8 pu with the same switched set",
       "engine_opf": "1e-6 $/MWh of LMP, 1e-3 MW of dispatch, the objective to 1e-6 relative, the same binding and "
                     "violated sets",
       "engine_scopf": "λ and LMPs to 1e-6 relative, the objective to 1e-6 relative, both certified"}
CLICKS = 3  # outages per case and engine
OBJ_TOL = 1e-6  # the OPF objective, relative: what 1e-3 MW of dispatch at tens of $/MWh can move on a $1M/h system
LOAD_STEPS = (1.01, 0.99, 1.02)  # system-wide load factors of the OPF's steady-state re-solves


def _session(case_id: str) -> Session:
    s = Session(case_id)
    s.approx.ac_warm_start = False  # both engines start every AC solve from the case voltages
    return s


def _ms(fn) -> tuple[float, object]:
    t0 = time.perf_counter()
    out = fn()
    return (time.perf_counter() - t0) * 1e3, out


def _outages(s: Session, k: int) -> list[int]:
    """`k` in-service branches at the highest voltage, highest rated first, whose outage islands nothing: map clicks
    on the 345 kV lines."""
    from ..engine.network import topology

    c, st = s.case, s.state
    order = np.lexsort((np.arange(c.nl), -c.branch[:, RATE_A], -c.bus[c.f, BASE_KV]))
    live, islands = int(s.topo.live.sum()), len(s.topo.refs)
    out = []
    for b in order[:400]:
        if not st.branch_on[b]:
            continue
        on = st.branch_on.copy()
        on[b] = False
        t = topology(c, on, st.gen_on)
        if int(t.live.sum()) == live and len(t.refs) == islands:
            out.append(int(b))
        if len(out) == k:
            break
    return out


def scopf_options(case_id: str):
    """The SCOPF the `engine_scopf` row runs: full N-1 at 345 kV on Texas2k, over every rated branch on the physical
    case (docs/scopf.md "Speed")."""
    from ..engine.scopf import ScopfOptions

    return ScopfOptions(monitor_min_kv=345) if case_id == "texas2k" else ScopfOptions()


def _solve(s: Session, mode: str, engine: str):
    if mode == "opf":
        return s.opf(engine=engine)
    if mode == "scopf":
        return s.scopf(scopf_options(s.base_case.id), engine=engine)
    return s.solve(mode, engine=engine)[mode]


def _gen_or_load(s: Session, pd: np.ndarray) -> np.ndarray:
    m = np.zeros(s.case.nb, bool)
    m[s.topo.gen_bus[s.topo.gen_on]] = True
    return s.topo.live & (m | (pd != 0))


def _gap(s: Session, mode: str, k, p) -> dict:
    """The engines' disagreement on one solve, in the exactness suite's terms."""
    live = s.topo.live
    if mode == "dc":
        return {"err": float(np.max(np.abs(k.pf - p.pf))),
                "angle": float(np.rad2deg(np.max(np.abs(k.theta - p.theta)[live], initial=0.0)))}
    if mode == "ac":
        if not (k.converged and p.converged):
            return {"err": float("inf"), "angle": float("inf"), "same": False}
        return {"err": float(np.max(np.abs(k.vm[live] - p.vm[live]))),
                "angle": float(np.deg2rad(np.max(np.abs(k.va[live] - p.va[live])))),
                "same": k.q_limited == p.q_limited, "switched": len(p.q_limited)}
    m = _gen_or_load(s, s.pd)
    if mode == "scopf":  # relative: rows no dispatch can enforce price buses at Att. P penalties ($1M/MWh)
        return {"err": float(np.max(np.abs(k.lmp[m] - p.lmp[m]) / np.maximum(1.0, np.abs(k.lmp[m])))),
                "lam": abs(k.lam - p.lam) / max(1.0, abs(k.lam)), "dispatch": float(np.max(np.abs(k.pg - p.pg))),
                "objective": abs(k.objective - p.objective) / max(1.0, abs(p.objective)),
                "same": bool(k.certified and p.certified), "binding": sum(1 for q in p.pairs if q.mu),
                "rows": (len(k.pairs), len(p.pairs))}
    return {"err": float(np.max(np.abs(k.lmp[m] - p.lmp[m]))), "dispatch": float(np.max(np.abs(k.pg - p.pg))),
            "objective": abs(k.objective - p.objective) / max(1.0, abs(p.objective)),
            "same": bool(np.array_equal(k.mu > 0, p.mu > 0)
                         and np.array_equal(k.violation > 1e-6, p.violation > 1e-6)),
            "binding": int((p.mu > 0).sum())}


def _exact(mode: str, g: dict) -> bool:
    if mode == "dc":
        return g["err"] <= 1e-6 and g["angle"] <= 1e-6
    if mode == "ac":
        return g["same"] and g["err"] <= 1e-8 and g["angle"] <= 1e-8
    if mode == "scopf":
        return g["same"] and g["err"] <= 1e-6 and g["lam"] <= 1e-6 and g["objective"] <= OBJ_TOL
    return g["err"] <= 1e-6 and g["dispatch"] <= 1e-3 and g["objective"] <= OBJ_TOL and g["same"]


@contextmanager
def _in_process():
    """PyPSA's OPF in this process for the row, whatever `CHATLMP_PYPSA_ISOLATE` says (module docstring)."""
    saved = os.environ.get("CHATLMP_PYPSA_ISOLATE")
    os.environ["CHATLMP_PYPSA_ISOLATE"] = "never"
    try:
        yield
    finally:
        if saved is None:
            os.environ.pop("CHATLMP_PYPSA_ISOLATE", None)
        else:
            os.environ["CHATLMP_PYPSA_ISOLATE"] = saved


def _steady(s: Session, mode: str, repeat: int) -> dict:
    """Each engine at its steady state on the base case (module docstring), ms."""
    out = {}
    for eng in ("kernel", "pypsa"):
        _solve(s, mode, eng)  # the solve copy, the factorization, the kept LOPF
        if mode in ("opf", "scopf"):
            area = int(s.case.bus[0, 6])
            ts = []
            for _ in range(repeat):
                for f in LOAD_STEPS if mode == "opf" else LOAD_STEPS[:1]:  # a SCOPF builds its LP per run anyway
                    s.apply({"op": "load_scale", "area": area, "factor": f})
                    ts.append(_ms(lambda: _solve(s, mode, eng))[0])
                    s.undo()
        else:
            ts = [_ms(lambda: _solve(s, mode, eng))[0] for _ in range(repeat * (4 if eng == "kernel" else 1))]
        out[eng] = median(ts)
    return out


def _engine_row(rid: str, title: str, mode: str, case_id: str, metric: str, repeat: int) -> dict:
    with _in_process():
        return _engine_row_here(rid, title, mode, case_id, metric, repeat)


def _engine_row_here(rid: str, title: str, mode: str, case_id: str, metric: str, repeat: int) -> dict:
    s = _session(case_id)
    first = {}
    for eng in ("kernel", "pypsa"):
        t = _session(case_id)
        first[eng] = _ms(lambda: _solve(t, mode, eng))[0]  # a fresh session's first solve: what an agent command pays
        del t
    k, p = _solve(s, mode, "kernel"), _solve(s, mode, "pypsa")
    gaps = [_gap(s, mode, k, p)]
    clicks = {"kernel": [], "pypsa": []}
    for b in _outages(s, CLICKS):
        res = {}
        for eng in ("kernel", "pypsa"):
            s.apply({"op": "branch_status", "branch": b, "on": False})
            t, res[eng] = _ms(lambda: _solve(s, mode, eng))
            clicks[eng].append(t)
            if eng == "pypsa":
                gaps.append(_gap(s, mode, res["kernel"], res["pypsa"]))
            s.undo()
    steady = _steady(s, mode, repeat)
    t_k, t_p = median(clicks["kernel"]), median(clicks["pypsa"])
    worst = max(gaps, key=lambda g: g["err"])
    exact = all(_exact(mode, g) for g in gaps)
    err = worst["err"]
    extra = ""
    if mode == "ac":
        extra = f"; {'the same' if all(g['same'] for g in gaps) else 'a DIFFERENT'} {gaps[0]['switched']} units held"
    if mode == "opf":
        extra = (f"; dispatch to {max(g['dispatch'] for g in gaps):.0e} MW and the objective to "
                 f"{max(g['objective'] for g in gaps):.0e} (relative), {gaps[0]['binding']} binding in both")
    if mode == "scopf":
        extra = (f"; λ to {max(g['lam'] for g in gaps):.0e} and the objective to "
                 f"{max(g['objective'] for g in gaps):.0e} (relative), dispatch to "
                 f"{max(g['dispatch'] for g in gaps):.0e} MW, {gaps[0]['binding']} binding pairs, "
                 f"{'both' if all(g['same'] for g in gaps) else 'NOT both'} certified")
    summary = (f"Over the base case and {len(gaps) - 1} outages the engines agree to {err:.0e} ({metric}){extra}. "
               f"A map click (an outage, then the {mode} re-solve) costs {t_k:.0f} ms on the kernel and {t_p:.0f} ms "
               "on PyPSA; "
               f"a fresh session's first solve {first['kernel']:.0f} ms and {first['pypsa']:.0f} ms; at steady state "
               f"{steady['kernel']:.1f} ms and {steady['pypsa']:.0f} ms ({steady['pypsa'] / steady['kernel']:.0f}×).")
    out = result(rid, title, "exact", case_id, err, metric, t_p, t_k, summary,
                 {"click_ms": {"kernel": t_k, "pypsa": t_p}, "clicks": clicks, "first_ms": first, "steady_ms": steady,
                  "steady_speedup": steady["pypsa"] / steady["kernel"], "gaps": gaps, "exact_ok": exact})
    return out


def engine_dc(case_id: str, repeat: int = 3) -> dict:
    return _engine_row("engine_dc", "DC power flow: kernel (cached sparse LU) vs PyPSA lpf", "dc", case_id,
                       "max |ΔP| MW", repeat)


def engine_ac(case_id: str, repeat: int = 3) -> dict:
    return _engine_row("engine_ac", "AC power flow with reactive limits: kernel (ordered-LU Newton) vs PyPSA pf in the "
                       "PV→PQ outer loop", "ac", case_id, "max |Δ|V|| pu", repeat)


def engine_opf(case_id: str, repeat: int = 2) -> dict:
    return _engine_row("engine_opf", "DC-OPF: kernel (direct HiGHS LP) vs PyPSA optimize with soft branch limits",
                       "opf", case_id, "max |ΔLMP| $/MWh at buses with load or generation", repeat)


def engine_scopf(case_id: str, repeat: int = 1) -> dict:
    return _engine_row("engine_scopf", "SCOPF: kernel (its own LP) vs PyPSA's LOPF grown by constraint generation",
                       "scopf", case_id, "max |ΔLMP| relative at buses with load or generation", repeat)


def _lopf_sequence(case_id: str, steps, **opts) -> tuple[list[float], list, object]:
    """PyPSA OPFs over `steps` load factors on one solve copy: (ms each, results, the engine)."""
    s = _session(case_id)
    c, st = s.case, s.state
    pmin = np.where(st.gen_on, np.minimum(c.gen[:, PMIN], st.pmax), 0)
    gc = s.gencost()
    eng = s.pypsa_engine()
    eng.opf(s.pd, gc, st.pmax, pmin)  # built once: the in-place side starts from a kept model
    ts, rs = [], []
    for f in steps:
        t, r = _ms(lambda: eng.opf(s.pd * f, gc, st.pmax, pmin, **opts))
        ts.append(t)
        rs.append((r, s.pd * f))
    return ts, rs, (s, eng)


def _lmp_gap(s: Session, a, b) -> tuple[float, float]:
    err = disp = 0.0
    for (ra, pd), (rb, _) in zip(a, b):
        m = _gen_or_load(s, pd)
        err = max(err, float(np.max(np.abs(ra.lmp[m] - rb.lmp[m]))))
        disp = max(disp, float(np.max(np.abs(ra.pg - rb.pg))))
    return err, disp


STEPS = (1.01, 0.99, 1.02, 0.98, 1.0, 1.03)


def pypsa_opf_reuse(case_id: str) -> dict:
    """The kept LOPF re-solved with new numbers (cold) against a fresh build per solve (cold): the same LP, so the
    same answer; `lp_equal` checks the LP itself, entry for entry."""
    t_new, fresh, (s, _) = _lopf_sequence(case_id, STEPS, reuse=False, warm=False)
    t_old, kept, (_, eng) = _lopf_sequence(case_id, STEPS, reuse=True, warm=False)
    lp_kept = {k: v.copy() for k, v in eng.lopf.lp().items()}
    eng.opf(s.pd * STEPS[-1], s.gencost(), s.state.pmax,
            np.where(s.state.gen_on, np.minimum(s.case.gen[:, PMIN], s.state.pmax), 0), reuse=False, warm=False)
    lp_new = eng.lopf.lp()
    same = all(_equal(lp_kept[k], lp_new[k]) for k in lp_new)
    err, disp = _lmp_gap(s, fresh, kept)
    t_e, t_a = median(t_new), median(t_old)
    out = result("pypsa_opf_reuse", "PyPSA OPF re-solved in place (cached LOPF, new numbers)", "exact", case_id, err,
                 "max |ΔLMP| $/MWh at buses with load or generation", t_e, t_a,
                 f"Over {len(STEPS)} load levels the kept LOPF gives the fresh build's LMPs to {err:.0e} $/MWh and its "
                 f"dispatch to {disp:.0e} MW; the LP HiGHS holds is {'entry for entry' if same else 'NOT'} the fresh "
                 f"build's. A solve costs {t_a:.0f} ms in place against {t_e:.0f} ms building PyPSA's model again.",
                 {"lp_equal": same, "dispatch_mw": disp})
    if not same:
        out["adopted"], out["verdict"] = False, "the updated LP differs from a fresh build: not adopted"
    return out


def opf_lp_reuse(case_id: str) -> dict:
    """The kernel's OPF LP kept per topology and re-solved with new numbers (`engine.opf.DCOPFModel`, from scratch)
    against `solve_dc_opf` building it afresh: the same LP (`lp_equal`, entry for entry), so the same answer."""
    from ..engine.opf import DCOPFModel, _model_arrays, solve_dc_opf

    s = _session(case_id)
    c, topo, st = s.case, s.topo, s.state
    pmin = np.where(st.gen_on, np.minimum(c.gen[:, PMIN], st.pmax), 0)
    gc = s.gencost()
    model = DCOPFModel(c, topo)
    model.solve(s.pd, gc, st.pmax, pmin)  # built once: the in-place side starts from a kept LP
    t_new, t_old, err, disp, obj = [], [], 0.0, 0.0, 0.0
    for f in STEPS:
        pd = s.pd * f
        t, fresh = _ms(lambda: solve_dc_opf(c, topo, pd=pd, gencost=gc, pmax=st.pmax, pmin=pmin))
        t_new.append(t)
        t, kept = _ms(lambda: model.solve(pd, gc, st.pmax, pmin))
        t_old.append(t)
        m = _gen_or_load(s, pd)
        err = max(err, float(np.max(np.abs(fresh.lmp[m] - kept.lmp[m]))))
        disp = max(disp, float(np.max(np.abs(fresh.pg - kept.pg))))
        obj = max(obj, abs(fresh.objective - kept.objective) / max(1.0, abs(fresh.objective)))
    d = _model_arrays(c, topo, s.pd * STEPS[-1], gc, st.pmax, pmin)
    same = all(_equal(model.lp()[k], d[k]) for k in ("A", "cost", "lb", "ub", "rl", "ru"))
    t_e, t_a = median(t_new), median(t_old)
    out = result("opf_lp_reuse", "Kernel DC-OPF re-solved in place (kept LP, new numbers)", "exact", case_id, err,
                 "max |ΔLMP| $/MWh at buses with load or generation", t_e, t_a,
                 f"Over {len(STEPS)} load levels the kept LP gives the fresh build's LMPs to {err:.0e} $/MWh, its "
                 f"dispatch to {disp:.0e} MW and its objective to {obj:.0e} (relative); the LP HiGHS holds is "
                 f"{'entry for entry' if same else 'NOT'} the fresh build's. A re-solve costs {t_a:.0f} ms in place "
                 f"against {t_e:.0f} ms building the LP again.", {"lp_equal": same, "dispatch_mw": disp,
                                                                   "objective_rel": obj})
    if not same or disp > 1e-3 or obj > OBJ_TOL:
        out["adopted"], out["verdict"] = False, "the kept LP or its answer differs from a fresh build: not adopted"
    return out


def pypsa_warm_start(case_id: str) -> dict:
    """The kept LOPF from the last basis against a cold solve of the same LP."""
    t_cold, cold, (s, _) = _lopf_sequence(case_id, STEPS, reuse=True, warm=False)
    t_warm, warm, (_, eng) = _lopf_sequence(case_id, STEPS, reuse=True, warm=True)
    err, disp = _lmp_gap(s, cold, warm)
    t_e, t_a = median(t_cold), median(t_warm)
    its = [r.timings.get("simplex_iterations") for r, _ in warm]
    out = result("pypsa_warm_start", "PyPSA OPF warm-started from the last basis", "exact", case_id, err,
                 "max |ΔLMP| $/MWh at buses with load or generation", t_e, t_a,
                 f"Over {len(STEPS)} load levels the warm start gives the cold solve's LMPs to {err:.0e} $/MWh and its "
                 f"dispatch to {disp:.0e} MW; {median(its):.0f} simplex iterations per re-solve (median). {t_a:.0f} ms "
                 f"warm against {t_e:.0f} ms cold.", {"dispatch_mw": disp, "iterations": its})
    if disp > 1e-3:
        out["adopted"], out["verdict"] = False, f"dispatch differs by {disp:.2g} MW: not adopted"
    return out


def _equal(a, b) -> bool:
    import scipy.sparse as sp

    if sp.issparse(a):
        a, b = a.tocsc(), b.tocsc()
        a.sort_indices()
        b.sort_indices()
        return (a.shape == b.shape and np.array_equal(a.indptr, b.indptr) and np.array_equal(a.indices, b.indices)
                and np.array_equal(a.data, b.data))
    return np.array_equal(a, b)


def decide(rows: list[dict]) -> None:
    """Set each engine row's `adopted` and `verdict` from the accuracy gate over every case of its operation (module
    docstring): `adopted` means the kernel is exact on every case, so it stays that operation's default. The PyPSA
    LOPF rows are adopted only where every case's row is."""
    for rid in ("opf_lp_reuse", "pypsa_opf_reuse", "pypsa_warm_start"):
        mine = [r for r in rows if r["id"] == rid]
        bad = [r["case"] for r in mine if not r["adopted"]]
        if bad:
            for r in mine:
                if r["adopted"]:
                    r["adopted"] = False
                    r["verdict"] += f"; but not on {', '.join(bad)}, so not adopted"
    for rid, op in OPS.items():
        mine = [r for r in rows if r["id"] == rid]
        if not mine:
            continue
        fails = [f"{r['case']}: not exact ({r['error']:.2g}; tolerance {TOL[rid]})" for r in mine
                 if not (r.get("details") or {}).get("exact_ok")]
        cases = ", ".join(r["case"] for r in mine)
        if fails:
            why = (f"the accuracy gate fails, so PyPSA solves {op} by default until the kernel is fixed "
                   f"({'; '.join(fails)})")
        else:
            lo = min((r["speedup"] for r in mine if r.get("speedup")), default=None)
            faster = "" if lo is None else f", and at least {lo:.{1 if lo < 10 else 0}f}× faster"
            why = f"the kernel solves {op} by default: exact within {TOL[rid]}, on every case ({cases}){faster}"
        for r in mine:
            d = r.get("details") or {}
            here = (f"exact and {r['speedup']:.0f}× faster here" if d.get("exact_ok") and r.get("speedup")
                    else "exact here" if d.get("exact_ok") else "not exact here")
            r["adopted"] = not fails
            r["verdict"] = f"{here}; {why}"


__all__ = ["engine_dc", "engine_ac", "engine_opf", "engine_scopf", "opf_lp_reuse", "pypsa_opf_reuse",
           "pypsa_warm_start", "decide", "scopf_options"]
