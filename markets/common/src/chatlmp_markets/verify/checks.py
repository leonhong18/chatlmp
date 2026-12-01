"""The solve checks of a market case at its matched injections: S1 (DC power flow), S3 (DC-OPF on fuel-based costs),
L2 (the market's net interchange after that DC-OPF against EIA-930) and S2 (AC power flow at the DC-OPF dispatch).

Each returns a `schema.check` entry; a solver that fails or does not converge is a measured failure with its message,
never "not measured". Nothing here writes to disk.

A branch of kind `equivalent` (a slice's Kron-reduced stand-in for an eliminated part of the network) is not a branch
of the grid: its angle difference spans a whole eliminated path. S1's angle rule leaves such branches out and counts
them (`EQUIVALENT_KINDS`); a whole network has none.
"""
from __future__ import annotations

import time
from dataclasses import dataclass

import numpy as np
from chatlmp.engine.acpf import ACOptions, ac_power_flow
from chatlmp.engine.dcpf import dc_power_flow
from chatlmp.engine.network import topology
from chatlmp.engine.opf import OPFError, OPFResult, solve_dc_opf
from chatlmp.model.case import BR_STATUS, GEN_STATUS, PD, PMAX, RATE_A, Case
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

from .schema import check

VM_BAND = (0.9, 1.1)
BALANCE_TOL_MW = 1.0
OVERLOAD_TOL_MW = 0.01  # a flow counts as over its rating only beyond this: solver noise at the limit is not an overload
L2_TOLERANCE = 0.10  # of the hour's EIA-930 net interchange
L2_LOAD_FLOOR = 0.01  # of the area's EIA-930 demand: the band never shrinks below it when the interchange is near zero
TOP = 10  # binding constraints listed by name
EQUIVALENT_KINDS = ("equivalent",)  # branch kinds that stand for an eliminated part of the network, not a branch


def _equivalent(case: Case) -> np.ndarray:
    """Per branch: whether it is an equivalent (`EQUIVALENT_KINDS`), not a branch of the grid."""
    if case.branch_kind is None:
        return np.zeros(case.nl, dtype=bool)
    return np.isin(np.asarray(case.branch_kind, dtype=object).astype(str), EQUIVALENT_KINDS)


@dataclass
class Angles:
    """S1's DC solution per branch, kept so each market's own part can be read from the one solve (`with_area`):
    `rows`, the in-service branches of the live network; `deg`, each one's DC angle difference (degrees, phase shift
    taken out); `judged`, whether the angle rule judges it (every branch but an equivalent); `overloaded`, per case
    branch, a physical branch whose flow exceeds its rating."""

    rows: np.ndarray
    deg: np.ndarray
    judged: np.ndarray
    overloaded: np.ndarray


def islands(case: Case) -> int:
    """Connected parts of the in-service network (every bus counts, with or without injections)."""
    on = np.flatnonzero(case.branch[:, BR_STATUS] > 0)
    adj = coo_matrix((np.ones(len(on)), (case.f[on], case.t[on])), shape=(case.nb, case.nb))
    return int(connected_components(adj, directed=False)[0])


def s1(case: Case, opf: OPFResult | None = None) -> dict:
    """S1, the case solves: a DC power flow at the DC-OPF's dispatch (or, when the DC-OPF did not solve, every unit at
    the same share of its Pmax), judged three ways, each able to fail: one island over all buses (not only those with
    injections); generation minus load (and shunt) before the reference absorbs anything within 1 MW; and every
    in-service branch's DC angle difference at most S1_ANGLE_DEG (beyond it, a line of typical reactance carries more
    than an AC solution can), equivalent branches left out and counted (`EQUIVALENT_KINDS`). The dispatch's overloads
    on physical branches are reported (S3 judges the limits)."""
    return s1_angles(case, opf)[0]


def s1_angles(case: Case, opf: OPFResult | None = None) -> tuple[dict, Angles]:
    """S1's entry (`s1`) and its per-branch solution (`Angles`), for each market's own part (`with_area`)."""
    from chatlmp.model.case import GS, SHIFT

    from .schema import S1_ANGLE_DEG

    t0 = time.perf_counter()
    on = case.gen[:, GEN_STATUS] > 0
    pmax = np.where(on, case.gen[:, PMAX], 0.0)
    load = float(case.bus[:, PD].sum() + case.bus[:, GS].sum())
    cap = float(pmax.sum())
    n_isl = islands(case)
    figs = {"islands": n_isl, "load_mw": round(load, 3), "capacity_mw": round(cap, 3)}
    if opf is not None:
        pg, figs["dispatch"] = np.where(on, opf.pg, 0.0), "the DC-OPF's (S3)"
    elif cap > 0:
        pg, figs["dispatch"] = pmax * (load / cap), "every unit at the same share of its Pmax (the DC-OPF did not solve)"
    else:
        pg = np.zeros(case.ng)
        figs["dispatch"] = "none: no unit in service"
    imbalance = float(pg.sum() - load)
    topo = topology(case)
    r = dc_power_flow(case, topo, pg=pg)
    br = np.flatnonzero(topo.branch_on & topo.live[case.f])
    d = np.abs(np.degrees(r.theta[case.f[br]] - r.theta[case.t[br]]) - case.branch[br, SHIFT])
    equiv = _equivalent(case)
    judged = ~equiv[br]
    dj = d[judged]
    worst = int(br[judged][np.argmax(dj)]) if len(dj) else None
    rate = case.branch[:, RATE_A]
    overloaded = (rate > 0) & (np.abs(r.pf) - rate > OVERLOAD_TOL_MW) & ~equiv
    figs.update(imbalance_before_reference_mw=round(imbalance, 3), reference_absorbs_mw=round(float(np.sum(r.pg - pg)), 3),
                max_branch_angle_deg=round(float(dj.max()), 2) if len(dj) else None,
                worst_branch=_branch_label(case, worst) if worst is not None else None,
                branches_over_angle=int(np.sum(dj > S1_ANGLE_DEG)), angle_limit_deg=S1_ANGLE_DEG,
                branches_judged=int(len(dj)), equivalent_branches_left_out=int(np.sum(~judged)),
                overloads=int(overloaded.sum()),
                overload_tolerance_mw=OVERLOAD_TOL_MW, seconds=round(time.perf_counter() - t0, 2),
                parts_that_hold_by_construction=(
                    "the balance at the DC-OPF's dispatch (the LP balances it) and one island on a network whose "
                    "builder keeps one component; the capacity and angle parts can fail"))
    if not judged.all():  # a slice: its equivalents' angles are reported, never judged
        de = d[~judged]
        figs.update(equivalent_max_angle_deg=round(float(de.max()), 2),
                    equivalent_branches_over_angle=int(np.sum(de > S1_ANGLE_DEG)),
                    equivalents_note=("an equivalent branch stands for a whole eliminated part of the network, so its "
                                      "angle difference is not a branch's: left out of the angle rule, its figures "
                                      "reported here"))
    bad = []
    if n_isl != 1:
        bad.append(f"{n_isl} islands")
    if cap <= 0 or load > cap:
        bad.append(f"the in-service capacity ({cap:,.0f} MW) cannot meet the load ({load:,.0f} MW)")
    elif abs(imbalance) > BALANCE_TOL_MW:
        bad.append(f"generation and load differ by {imbalance:,.1f} MW before the reference")
    if figs["branches_over_angle"]:
        bad.append(f"{figs['branches_over_angle']} branches carry a DC angle difference over {S1_ANGLE_DEG:g} degrees "
                   f"(the largest {figs['max_branch_angle_deg']:,.1f})")
    entry = check("S1", "fail" if bad else "pass", value=figs["max_branch_angle_deg"], figures=figs,
                  reason="; ".join(bad))
    return entry, Angles(rows=br, deg=d, judged=judged, overloaded=overloaded)


def _branch_label(case: Case, k: int) -> str:
    """A branch by its case row, voltages and kind, never its ends' names: the names are OpenStreetMap's, and a
    verification document may be shipped (the row finds the element in the case)."""
    from chatlmp.model.case import BASE_KV

    f, t = int(case.f[k]), int(case.t[k])
    kind = str(case.branch_kind[k]) if case.branch_kind is not None else "branch"
    return f"branch row {k}: {case.bus[f, BASE_KV]:g}-{case.bus[t, BASE_KV]:g} kV {kind}"


def s3(case: Case) -> tuple[dict, OPFResult | None]:
    """S3: the DC-OPF on the case's costs (fuel-based: the fleet layer re-costs every unit). Passes when the LP is
    optimal with no branch limit relaxed; binding limits and soft-limit violations are reported, and both readings
    of the bar are in the figures (`optimal`, `pass_if_optimal_only`)."""
    t0 = time.perf_counter()
    topo = topology(case)
    try:
        r = solve_dc_opf(case, topo, gencost=case.gencost)
    except (OPFError, ValueError) as e:
        return check("S3", "fail", reason=f"DC-OPF failed: {e}",
                     figures={"status": "failed", "seconds": round(time.perf_counter() - t0, 2)}), None
    binding = np.flatnonzero(r.mu > 0)
    order = binding[np.argsort(-r.mu[binding])][:TOP]
    figs = {"status": str(r.status), "objective_per_h": round(float(r.objective), 2), "lambda": round(float(r.lam), 4),
            "binding": int(len(binding)), "violations": int(np.sum(r.violation > OVERLOAD_TOL_MW)),
            "violation_mw": round(float(r.violation.sum()), 3),
            "top_binding": [{"branch": int(k), "label": _branch_label(case, int(k)), "mu": round(float(r.mu[k]), 4),
                             "flow_mw": round(float(r.pf[k]), 2), "limit_mw": round(float(case.branch[k, RATE_A]), 2)}
                            for k in order],
            "dispatch_mw": round(float(r.pg.sum()), 3), "seconds": round(time.perf_counter() - t0, 2)}
    equiv = _equivalent(case)
    if equiv.any():  # a slice's equivalents carry a nominal limit: a relaxed one is counted with the rest, and named
        figs["violations_on_equivalents"] = int(np.sum(equiv & (r.violation > OVERLOAD_TOL_MW)))
    # The core's branch limits are soft (a penalty per MW over): "optimal" with a limit relaxed is not an optimum of
    # the constrained problem, so it fails, with the relaxed limits named. The plain reading is kept beside it.
    optimal = str(r.status).lower() == "optimal"
    ok = optimal and figs["violations"] == 0
    figs.update(optimal=optimal, pass_if_optimal_only=optimal, strict_reading="no branch limit relaxed",
                solver_status=str(r.status))
    # never a bare "Optimal" with limits relaxed: say how many
    figs["status"] = (f"optimal with {figs['violations']} branch limits relaxed at the penalty" if optimal and
                      figs["violations"] else "optimal" if optimal else str(r.status))
    reason = "" if ok else (f"HiGHS status {r.status}" if not optimal else
                            f"optimal only with {figs['violations']} branch limits relaxed "
                            f"({figs['violation_mw']:,.0f} MW over them in total)")
    # the value is the number of limits relaxed (0 on a pass); the binding count stays in the figures
    return check("S3", "pass" if ok else "fail", value=figs["violations"], figures=figs, reason=reason), r


def net_export(case: Case, pg: np.ndarray, area: np.ndarray, boundary: np.ndarray | None = None) -> float:
    """Σ dispatch of the in-service units at the area's buses − Σ load there (MW; positive = net export, as EIA-930).
    On a slice, `boundary` is each bus's boundary injection kept in its load: flow to the reduced system, so an
    export, not load, and left out of the sum."""
    inside = np.zeros(case.nb, dtype=bool)
    inside[area] = True
    on = case.gen[:, GEN_STATUS] > 0
    g = on & inside[case.gen_bus]
    load = case.bus[inside, PD].sum() - (boundary[inside].sum() if boundary is not None else 0.0)
    return float(pg[g].sum() - load)


def l2_band(interchange_mw: float, demand_mw: float | None) -> tuple[float, str]:
    """L2's allowed gap (MW) and which rule set it: 10% of the hour's net interchange, or 1% of the area's demand for
    the hour where that is larger (an interchange near zero would otherwise leave a band of a few MW)."""
    by_interchange = L2_TOLERANCE * abs(float(interchange_mw))
    by_load = L2_LOAD_FLOOR * max(float(demand_mw), 0.0) if demand_mw is not None and np.isfinite(demand_mw) else 0.0
    if by_load > by_interchange:
        return by_load, f"{L2_LOAD_FLOOR:.0%} of the area's demand"
    return by_interchange, f"{L2_TOLERANCE:.0%} of the net interchange"


def l2(case: Case, opf: OPFResult | None, area: np.ndarray, interchange_mw: float | None, hour: str,
       source: str, boundary: np.ndarray | None = None, demand_mw: float | None = None) -> dict:
    """L2: the area's net export after the DC-OPF against EIA-930's total interchange for the hour, within the greater
    of 10% of that interchange and 1% of the area's EIA-930 demand (`l2_band`). The gap is also given as a share of the
    area's demand (`gap_share_of_demand`), the figure that compares across markets."""
    if opf is None:
        return check("L2", "not_measured", reason="the DC-OPF (S3) did not solve, so there is no dispatch to compare")
    if interchange_mw is None or not np.isfinite(interchange_mw):
        return check("L2", "not_measured", reason=f"EIA-930 reports no total interchange for the hour {hour}")
    model = net_export(case, opf.pg, area, boundary)
    err = model - float(interchange_mw)
    band, rule = l2_band(interchange_mw, demand_mw)
    share = (abs(err) / float(demand_mw)) if demand_mw is not None and np.isfinite(demand_mw) and demand_mw > 0 \
        else None
    figs = {"hour": hour, "eia930_mw": round(float(interchange_mw), 3), "model_mw": round(model, 3),
            "error_mw": round(err, 3), "tolerance_mw": round(band, 3), "tolerance_rule": rule,
            "demand_mw": None if demand_mw is None else round(float(demand_mw), 3),
            "gap_share_of_demand": None if share is None else round(share, 4)}
    ok = abs(err) <= band
    of_load = f", {share:.1%} of the area's demand" if share is not None else ""
    reason = "" if ok else (f"the model's net export {model:,.0f} MW against EIA-930's {interchange_mw:,.0f} MW "
                            f"(a {abs(err):,.0f} MW gap{of_load}; the bar allows {band:,.0f} MW, {rule})")
    rel = None if interchange_mw == 0 else model / float(interchange_mw)
    return check("L2", "pass" if ok else "fail", value=rel, figures=figs, reason=reason, source=source)


def s2(case: Case, opf: OPFResult | None, opts: ACOptions | None = None) -> tuple[dict, object | None]:
    """S2: the AC power flow at the DC-OPF dispatch (Q limits enforced), started at 1 p.u. at the DC-OPF's angles.
    Passes when it converges with every live bus's voltage within 0.9-1.1 p.u. Returns (entry, the AC result)."""
    if opf is None:
        return check("S2", "not_measured",
                     reason="the DC-OPF (S3) did not solve, so there is no dispatch to start from"), None
    return s2_at(case, opf.pg, opf.theta, opts)


def s2_at(case: Case, pg: np.ndarray, theta: np.ndarray, opts: ACOptions | None = None) -> tuple[dict, object | None]:
    """S2 on `case` at the dispatch `pg` (MW per generator), started at 1 p.u. at the angles `theta` (rad per bus)."""
    t0 = time.perf_counter()
    topo = topology(case)
    V0 = np.exp(1j * np.where(np.isfinite(theta), theta, 0.0))
    try:
        r = ac_power_flow(case, topo, pg=pg, opts=opts or ACOptions(), V0=V0)
    except Exception as e:  # noqa: BLE001 - a singular Jacobian or the like is a measured failure, with its text
        return check("S2", "fail", reason=f"the AC power flow raised {type(e).__name__}: {e}",
                     figures={"seconds": round(time.perf_counter() - t0, 2)}), None
    live = topo.live
    vm = r.vm[live]
    figs = {"converged": bool(r.converged), "iterations": int(r.iterations), "message": str(r.message)[:300],
            "start": "1 p.u. at the DC-OPF angles", "seconds": round(time.perf_counter() - t0, 2),
            "q_limited": len(r.q_limited)}
    if r.history:
        last = r.history[-1]
        figs["last_mismatch"] = {k: (round(float(v), 4) if isinstance(v, (int, float, np.floating)) else v)
                                 for k, v in last.items()} if isinstance(last, dict) else str(last)
    if r.converged and len(vm):
        out = int(np.sum((vm < VM_BAND[0]) | (vm > VM_BAND[1])))
        figs.update(vm_min=round(float(vm.min()), 4), vm_max=round(float(vm.max()), 4), buses_outside_band=out,
                    losses_mw=round(float(r.losses_mw), 3))
        ok = out == 0
        reason = "" if ok else f"{out} buses outside {VM_BAND[0]}-{VM_BAND[1]} p.u."
        return check("S2", "pass" if ok else "fail", value=float(vm.min()), figures=figs, reason=reason), r
    return check("S2", "fail", figures=figs, reason=f"did not converge: {str(r.message)[:200] or 'no message'}"), r


def s2_with_compensation(case: Case, pg: np.ndarray, theta: np.ndarray, without: dict,
                         opts: ACOptions | None = None) -> tuple[dict, object | None]:
    """S2 again after the shared synthetic reactive compensation (`load.reactive`): when `without` (S2 on the case as
    it is) did not pass. The entry keeps both runs (`without_compensation`, `with_synthetic_compensation`), the rule's
    report and the per-bus shunts; its status is "converges_with_compensation" when the compensated case converges in
    band, never a pass, and a failure otherwise."""
    from chatlmp.model.case import PD, QD

    from ..load.allocate import stations
    from ..load.reactive import compensate, record
    from .schema import COMPENSATED, STATUS_TEXT

    t0 = time.perf_counter()
    c = case.copy()
    bs, pd2, qd2, rep = compensate(c, np.asarray(pg, dtype=float).copy(), stations(c.bus_names), log=lambda m: None)
    c.bus[:, PD], c.bus[:, QD] = pd2, qd2
    record(c, bs)
    entry, result = s2_at(c, pg, theta, opts)
    kept = ("converged", "iterations", "message", "vm_min", "vm_max", "buses_outside_band", "losses_mw", "q_limited",
            "last_mismatch")
    with_ = {k: entry["figures"][k] for k in kept if k in entry["figures"]}
    with_.update(mvar=rep["total_mvar"], buses=rep["buses_with_shunt"], seconds=round(time.perf_counter() - t0, 2))
    shunted = np.flatnonzero(bs > 0)
    largest = shunted[np.argsort(-bs[shunted], kind="stable")][:20]
    # The document gives buses by case row, never by name: names are OpenStreetMap's, so the full per-bus record with
    # them goes to the data folder (`per_bus`, written by the caller), never into a shipped document.
    compensation = {**{k: v for k, v in rep.items() if k not in ("step", "cap", "moved")},
                    "moved": [{k: v for k, v in m.items() if k not in ("name", "to_name")} for m in rep["moved"]],
                    "largest": [[int(i), float(c.bus[i, 9]), round(float(bs[i]), 1)] for i in largest],
                    "largest_columns": ["bus row of the case under case", "kV", "MVAr"]}
    entry_per_bus = [[c.bus_names[i], float(c.bus[i, 9]), round(float(bs[i]), 1), "synthetic"] for i in shunted]
    figs = {**entry["figures"], "without_compensation": {k: without["figures"].get(k) for k in kept
                                                          if k in without["figures"]},
            "with_synthetic_compensation": with_, "compensation": compensation}
    if entry["status"] == "pass":
        out = check("S2", COMPENSATED, entry["value"], figs,
                    source=STATUS_TEXT[COMPENSATED] + " (a modelling assumption, not real equipment)")
    else:
        reason = (f"{without.get('reason', 'fails')}; with synthetic reactive compensation "
                  f"({rep['total_mvar']:,.0f} MVAr at {rep['buses_with_shunt']} buses, {rep['moved_mw']:,.1f} MW "
                  f"moved): {entry.get('reason', 'fails')}")
        out = check("S2", "fail", entry["value"], figs, reason=reason)
    out["per_bus"] = entry_per_bus  # the caller moves it out of the document (bus name, kV, MVAr, tier)
    return out, result


def with_area(entry: dict, case: Case, result, area: np.ndarray) -> dict:
    """A copy of a whole-network S1, S2 or S3 entry with the market's own part beside it (`figures["market_area"]`),
    counting the branches with an end in the area: for S1 those over the angle limit, the largest angle and the
    overloads (`result`: the `Angles` of `s1_angles`); for S3 the binding and relaxed limits and the area's price
    range; for S2 its voltage range. The status stays the whole network's: the network is solved as one."""
    out = {**entry, "figures": dict(entry["figures"])}
    if result is None or not len(area):
        return out
    inside = np.zeros(case.nb, dtype=bool)
    inside[area] = True
    part: dict = {"buses": int(len(area))}
    if entry["id"] == "S1":
        from .schema import S1_ANGLE_DEG

        rows = result.rows[result.judged]
        deg = result.deg[result.judged]
        touch = inside[case.f[rows]] | inside[case.t[rows]]
        mine = deg[touch]
        worst = int(rows[touch][np.argmax(mine)]) if len(mine) else None
        on_area = inside[case.f] | inside[case.t]
        part.update(branches_judged=int(touch.sum()), branches_over_angle=int(np.sum(mine > S1_ANGLE_DEG)),
                    max_branch_angle_deg=round(float(mine.max()), 2) if len(mine) else None,
                    worst_branch=_branch_label(case, worst) if worst is not None else None,
                    overloads=int(np.sum(result.overloaded & on_area)))
        left_out = result.rows[~result.judged]
        if len(left_out):
            part["equivalent_branches_left_out"] = int(np.sum(inside[case.f[left_out]] | inside[case.t[left_out]]))
    elif entry["id"] == "S3":
        touch = inside[case.f] | inside[case.t]
        part.update(branches=int(touch.sum()), binding=int(np.sum(touch & (result.mu > 0))),
                    violations=int(np.sum(touch & (result.violation > OVERLOAD_TOL_MW))),
                    violation_mw=round(float(result.violation[touch].sum()), 3))
        lmp = result.lmp[area]
        lmp = lmp[np.isfinite(lmp)]
        if len(lmp):
            part["lmp"] = {"min": round(float(lmp.min()), 4), "median": round(float(np.median(lmp)), 4),
                           "max": round(float(lmp.max()), 4)}
    elif entry["id"] == "S2" and result.converged:
        vm = result.vm[area]
        part.update(vm_min=round(float(vm.min()), 4), vm_max=round(float(vm.max()), 4),
                    buses_outside_band=int(np.sum((vm < VM_BAND[0]) | (vm > VM_BAND[1]))))
    out["figures"]["market_area"] = part
    return out


__all__ = ["s1", "s1_angles", "Angles", "s2", "s2_at", "s2_with_compensation", "s3", "l2", "l2_band", "with_area",
           "net_export", "islands", "VM_BAND", "L2_TOLERANCE", "L2_LOAD_FLOOR", "EQUIVALENT_KINDS"]
