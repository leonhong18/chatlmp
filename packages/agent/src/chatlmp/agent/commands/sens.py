"""Sensitivities beyond the shift factors: `sens dlmp` (the marginal cost of load, read analytically from the DC-OPF
duals) and `sens fd` (any metric with respect to any edit field, by finite differences of real solves).
"""
from __future__ import annotations

import json
import math
from typing import Literal

import numpy as np
from pydantic import Field

from ...model.case import PMIN, RATE_A
from ..errors import AgentError
from ..frame import SELECTOR_HELP, Frame
from ..ops import NetworkInput, Op, Output, Shown, case_provenance, register
from ..target import Group, TargetIn

FD_EXAMPLE = "chatlmp sens fd --case <id> --command opf --param 'load_scale area=7 factor=$x' --at 1 --step 0.01 " \
             "--metrics opf.lambda  (where the price moves)"


# ---- sens dlmp ---------------------------------------------------------------------------------------------
class DLMPIn(NetworkInput):
    at: Group = Field(description="where load is added: bus:<number>, area:<n>, zone:<n> or buses:<n,n,…>; a group "
                                  "is weighted by its buses' load")


class DLMPOut(Output):
    status: str = Field(description="the OPF's status as `opf` words it: an optimum that relaxed branch limits at "
                                     "their penalty says how many (\"Optimal (3 limits relaxed at penalty)\"), and the "
                                     "congestion terms then carry that penalty")
    solver_status: str = Field(description="the solver's own status (\"Optimal\"), the field to test")
    relaxed_limits: int = Field(description="branch limits the OPF relaxed at their penalty (0 for a clean optimum)")
    at: dict = Field(description="the location: kind, id, label, buses, weighting, load (MW)")
    lmp: dict = Field(description="$/MWh: the marginal cost of 1 MW more load at `at` (load-weighted for a group), "
                                  "with the per-bus range")
    decomposition: dict = Field(description="energy (the reference-bus price) + one congestion term per binding "
                                            "constraint (−signed μ × PTDF at `at`) + residual (≈ 0)")
    marginal_units: list[dict] = Field(description="units dispatched strictly inside an offer segment: they set the prices")
    d_lmp_d_load: dict = Field(description="the derivative of the price itself with respect to load, and where it holds")
    tables: dict | None = None


def _weights(s, at: Group) -> tuple[np.ndarray, np.ndarray, dict]:
    """Bus rows and weights for `at`: the bus itself, or the group's buses weighted by their load."""
    from ...model.case import BUS_AREA, ZONE

    c = s.case
    try:
        if at.kind == "bus":
            idx = np.array([c.bus_index(int(at.id))])
            label = c.bus_names[idx[0]]
        elif at.kind == "buses":
            ids = at.id if isinstance(at.id, list) else [int(x) for x in str(at.id).split(",")]
            idx = c.bus_idx_array(np.asarray(ids, dtype=int))
            label = f"{len(idx)} buses"
        else:
            col, names = (BUS_AREA, c.area_names) if at.kind == "area" else (ZONE, c.zone_names)
            idx = np.flatnonzero(c.bus[:, col] == int(at.id))
            if not len(idx):
                have = sorted(int(x) for x in set(c.bus[:, col].astype(int)))
                raise AgentError("not_found", f"no {at.kind} {at.id} in {c.id}", f"{at.kind}s: {have}")
            label = names.get(int(at.id), f"{at.kind} {at.id}")
    except (KeyError, IndexError, ValueError) as e:
        raise AgentError("not_found", f"{at.kind} {at.id}: {e.args[0] if e.args else e}",
                         f"buses are external numbers (`chatlmp cases show {c.id} --elements bus`)") from None
    load = np.clip(s.pd[idx], 0, None)
    if at.kind == "bus":
        w, how = np.ones(1), "bus"
    elif load.sum() > 0:
        w, how = load / load.sum(), "load"
    else:
        w, how = np.full(len(idx), 1.0 / len(idx)), "equal (the group has no load)"
    return idx, w, {"kind": at.kind, "id": at.id, "label": label, "buses": int(len(idx)), "weighting": how,
                    "load_mw": float(load.sum())}


def _marginal_units(s, r) -> dict:
    """Units strictly inside one of their offer segments. The segments are the OPF's own (`model.costs.offer_curves`:
    PWL_SEGMENTS equal-width pieces between Pmin and Pmax, each priced at its midpoint's marginal cost, or a
    piecewise-linear cost's own pieces, identical offers tie-broken; Pmin as in `Session.opf`), so a unit at Pmin,
    Pmax or a breakpoint is not marginal."""
    from ...engine.opf import PWL_SEGMENTS
    from ...model.costs import offer_curves, quadratic_coeffs

    c, st, topo = s.case, s.state, s.topo
    gens = np.flatnonzero(topo.gen_on & topo.live[topo.gen_bus])
    pmin = np.where(st.gen_on, np.minimum(c.gen[:, PMIN], st.pmax), 0)
    lo = np.minimum(pmin[gens], st.pmax[gens])
    gc = s.gencost()
    c2, c1 = quadratic_coeffs(gc, c.ng)
    width, slope = offer_curves(c1[gens], c2[gens], lo, st.pmax[gens], PWL_SEGMENTS, np.asarray(gc)[gens])
    ends = lo[:, None] + np.cumsum(width, axis=1)  # each piece's upper breakpoint
    starts = ends - width
    above = r.pg[gens][:, None] - starts  # MW into each piece
    below = ends - r.pg[gens][:, None]  # MW short of its end
    tol = 1e-6 * np.maximum(1.0, width)
    on = (width > 1e-9) & (above > tol) & (below > tol)  # strictly inside: at most one piece per unit
    inside = on.any(axis=1)
    k = np.argmax(on, axis=1)
    g = gens[inside]
    return {"gen": g.astype(np.int64), "bus": c.bus[c.gen_bus[g], 0].astype(np.int64),
            "fuel": np.array([c.gen_fuel[i] for i in g], dtype=str), "p": r.pg[g], "pmin": lo[inside],
            "pmax": st.pmax[g], "segment": (k[inside] + 1).astype(np.int64), "cost": slope[inside, k[inside]],
            "lmp": r.lmp[c.gen_bus[g]]}


# Shown at the API's precision ($/MWh to 0.001, MW to 0.1); the frame and the cache keep full precision.
DLMP_DIGITS = {"mu": 3, "ptdf": 6, "contribution": 4, "flow": 1, "limit": 1, "p": 1, "pmin": 1, "pmax": 1, "cost": 3,
               "lmp": 3, "energy": 3, "weight": 6}


def run_dlmp(inp: DLMPIn, ctx) -> Frame:
    from ...engine.sensitivity import bus_ptdf

    s = ctx.session
    if s.market is not None:
        raise AgentError("invalid_input", "a market case has no network to dispatch", "use a grid case")
    r = s.opf()
    idx, w, at = _weights(s, inp.at)
    live = np.isfinite(r.lmp[idx])
    if not live.any():
        raise AgentError("invalid_input", f"{at['label']} is in a dead island: it has no price",
                         "pick a bus or group in an energized island")
    idx, w = idx[live], w[live] / w[live].sum()
    lmp_at = float(w @ r.lmp[idx])
    # The balance rows' duals are the LMPs and the flow rows' duals are −(signed μ) with signed μ = μ·dir as in
    # opf_payload (μ ≥ 0; dir +1 when the from→to limit binds). Stationarity in θ gives Bbusᵀ(LMP − λ_ref) =
    # Bfᵀ·(−signed μ) on the non-reference buses, i.e. LMP_b = λ_ref − Σ_l signed μ_l · PTDF[l, b] with PTDF the
    # slack-referenced bus shift factor (bus_ptdf on the same solver). Each island prices against its own reference.
    topo = s.topo
    ref_of = {int(topo.island[x]): int(x) for x in topo.refs}
    refs = np.array([ref_of.get(int(topo.island[b]), topo.ref) for b in idx])
    energy = float(w @ r.lmp[refs])
    solver = s.solver()
    binding = np.flatnonzero(r.mu > 0)
    signed = r.mu * r.mu_dir
    ptdf_at = np.array([float(bus_ptdf(solver, int(k))[idx] @ w) for k in binding])
    contrib = -signed[binding] * ptdf_at
    residual = lmp_at - energy - float(contrib.sum())
    c = s.case
    rate = c.branch[binding, RATE_A]
    cong = {"branch": binding.astype(np.int64), "mu": signed[binding], "ptdf": ptdf_at, "contribution": contrib,
            "flow": r.pf[binding], "limit": rate}
    bus = {"bus": c.bus[idx, 0].astype(np.int64), "weight": w, "lmp": r.lmp[idx], "energy": r.lmp[refs]}
    where = f"{at['kind']}:{at['id'] if not isinstance(at['id'], list) else ','.join(map(str, at['id']))}"
    n_relaxed, mw_relaxed = r.relaxed()
    # the OPF's own wording ("Optimal (3 limits relaxed at penalty)"), as `opf` gives it: the solver's word beside it
    sc = {"status": r.status_label, "solver_status": r.status, "relaxed_limits": n_relaxed,
          "relaxed_mw": float(mw_relaxed), "at": at, "lmp": lmp_at, "lmp_min": float(r.lmp[idx].min()),
          "lmp_max": float(r.lmp[idx].max()), "energy": energy, "congestion": float(contrib.sum()),
          "residual": residual, "lambda": float(r.lam), "binding": int(len(binding)),
          "d_lmp_d_load": {"value": 0.0, "valid_within": "the current LP basis",
                           "note": f"LP prices are piecewise constant in load: inside this basis every LMP is unchanged "
                                   f"by load at {where}; use `sens fd` across a step to see where the price moves"},
          "_prov": case_provenance(s), "_labels": {str(int(k)): c.branch_label(int(k)) for k in binding},
          "_digits": DLMP_DIGITS}
    return Frame(sc, {"congestion": cong, "marginal": _marginal_units(s, r), "bus": bus})


def present_dlmp(frame: Frame, inp) -> dict:
    sc = frame.scalars
    n = frame.size("congestion")
    contrib = np.asarray(frame.tables["congestion"]["contribution"], dtype=float) if n else np.zeros(0)
    order = np.argsort(-np.abs(contrib), kind="stable")[: inp.limit]
    cong = frame.rows("congestion", order)
    for r in cong:
        r["label"] = sc.get("_labels", {}).get(str(r["key"]), f"branch {r['key']}")
    units = frame.rows("marginal", range(frame.size("marginal")))
    units.sort(key=lambda r: -r["p"])
    out = {"status": sc["status"], "solver_status": sc.get("solver_status", sc["status"]),
           "relaxed_limits": sc.get("relaxed_limits", 0),
           "at": {**sc["at"], "load_mw": round(sc["at"]["load_mw"], 1)},
           "lmp": {"value": round(sc["lmp"], 3), "min": round(sc["lmp_min"], 3), "max": round(sc["lmp_max"], 3),
                   "lambda": round(sc["lambda"], 3)},
           "decomposition": {"energy": round(sc["energy"], 3), "congestion_total": round(sc["congestion"], 3),
                             "congestion": cong,
                             "binding": sc["binding"], "residual": float(f"{sc['residual']:.3g}")},
           "marginal_units": units[: inp.limit],
           "d_lmp_d_load": sc["d_lmp_d_load"]}
    if inp.full:
        out["tables"] = frame.columnar()
    return out


register(Op("sens.dlmp", "The marginal cost of load at a bus, area or zone from the DC-OPF duals: energy and "
            "congestion terms, and the marginal units", DLMPIn, run_dlmp, present_dlmp, DLMPOut,
            group="sensitivities", targeted=True, cacheable=True,
            examples=["chatlmp sens dlmp --case texas2k --at area:7",
                      "chatlmp sens dlmp --case texas2k --at bus:476 --edit \"renewables fraction=0.95\"",
                      "chatlmp sens dlmp --case ieee118 --at zone:1 --limit 5"],
            next=[FD_EXAMPLE]))


# ---- sens fd -----------------------------------------------------------------------------------------------
class FDIn(Shown, TargetIn):
    command: str = Field("dc", description="the command evaluated at each point: any targeted command (dc, ac, opf, "
                                           "ptdf, sens.dlmp, …)")
    inputs: dict = Field(default_factory=dict, description="that command's inputs (`chatlmp schema <command>`), "
                                                           "without the target")
    param: dict | str = Field(description='the edit that carries x, with the placeholder $x: {"op": "load_scale", '
                                          '"area": 7, "factor": "$x"} or "load_scale area=7 factor=$x"')
    at: float = Field(description="x0, the point the derivative is taken at")
    step: float | None = Field(None, gt=0, description="the first step h (default 1e-3·max(|x0|, 1))")
    metrics: list[str] = Field(min_length=1, description=f"what to differentiate: {SELECTOR_HELP}")
    scheme: Literal["central", "forward", "backward"] = Field("central", description="difference scheme")
    tol: float = Field(1e-4, gt=0, description="target relative error; h is halved until the estimate meets it")
    max_halvings: int = Field(4, ge=0, le=30, description="at most this many halvings of h")
    no_cache: bool = Field(False, description="re-solve every point even when it is cached")


class FDOut(Output):
    evaluated: str = Field(description="the command evaluated at each point")
    param: dict = Field(description="the edit template")
    x0: float
    scheme: str
    metrics: dict = Field(description="per selector: value, derivative, error_estimate, step, halvings, left, right, "
                                      "kink, converged (and resolution when the values are rounded)")
    evaluations: int = Field(description="points evaluated (each a solve, or a cache hit)")
    cache_hits: int
    relaxed: int = Field(0, description="points whose dispatch (opf, scopf, sens.dlmp) relaxed branch limits at their "
                                        "penalty: their prices carry it; `notes` names them")
    notes: list[str] | None = None
    points: list[dict] | None = Field(None, description="with full: every evaluated point")


def _template(p: dict | str) -> dict:
    """The edit template as a dict: JSON, the shorthand "<op> key=value …" (values parsed as for --edit, the
    placeholder kept as is), or a dict."""
    from ..target import _value

    if isinstance(p, dict):
        return dict(p)
    s = p.strip()
    if s.startswith("{"):
        try:
            return json.loads(s)
        except json.JSONDecodeError as e:
            raise AgentError("invalid_input", f"param is not valid JSON: {e}", 'e.g. {"op": "load_scale", "area": 7, '
                             '"factor": "$x"}') from None
    op, *kvs = s.split()
    e: dict = {"op": op}
    for kv in kvs:
        k, eq, v = kv.partition("=")
        if not eq:
            raise AgentError("invalid_input", f"param {s!r}: {kv!r} is not key=value", "e.g. 'load_scale area=7 factor=$x'")
        e[k] = v if v.startswith("$") else _value(v)
    return e


def _resolution(values: list[float]) -> float:
    """The rounding quantum of a metric's values (0.1 for flows the API rounds to 0.1 MW), or 0 at full precision.

    Values that are all equal show no rounding, only a metric that does not move (a unit at its limit): they are
    taken as exact (0), or a constant 1500 would read as rounded to 1 and its zero derivative as pure noise."""
    v = np.asarray(values, dtype=float)
    if v.size == 0 or np.all(v == v[0]):
        return 0.0
    for d in range(0, 7):
        x = v * 10.0**d
        if np.all(np.abs(x - np.round(x)) <= 8 * np.spacing(np.maximum(1.0, np.abs(x)))):  # a few ulps of x
            return 10.0**-d
    return 0.0


class _Points:
    """f(x) for every metric, each x solved once (through the run cache) and kept."""

    def __init__(self, inp: FDIn, template: dict):
        self.inp, self.template = inp, template
        self.memo: dict[float, dict] = {}
        self.hits = 0
        self.relaxed: dict[float, int] = {}  # x → limits its dispatch relaxed at their penalty (only where it did)

    def __call__(self, x: float) -> dict:
        from ..scenario import SOLVED, run_scenario, substitute

        x = float(x)
        if x in self.memo:
            return self.memo[x]
        inp = self.inp
        task = {"command": inp.command, "case": inp.case, "snapshot": inp.snapshot,
                "edits": list(inp.edits) + [substitute(self.template, {"x": x})], "inputs": inp.inputs,
                "metrics": inp.metrics, "use_cache": not inp.no_cache}
        r = run_scenario(task)
        if r["status"] not in SOLVED:
            e = r.get("error") or {}
            code = e.get("code", "solve_failed")
            if r["status"] == "diverged" or code in ("solve_failed", "internal"):
                raise AgentError("solve_failed", f"{inp.command} at x={x:g} {'did not converge' if r['status'] == 'diverged' else 'failed'}"
                                 + (f": {e['message']}" if e.get("message") else ""),
                                 "pick x0 and a step inside the range where the solve works (a smaller --step, or "
                                 "--scheme forward/backward at a boundary)", {"x": x, "error": e or None})
            raise AgentError(code, f"at x={x:g}: {e.get('message', 'the evaluation failed')}", e.get("fix"),
                             {"x": x, **(e.get("details") or {})})
        for m, v in r["metrics"].items():
            if v is None or not math.isfinite(v):
                raise AgentError("solve_failed", f"metric {m!r} has no value at x={x:g}",
                                 "pick a metric that exists in every scenario (an element the edit keeps)", {"x": x})
        self.hits += bool(r["cached"])
        if r["status"] == "relaxed":
            self.relaxed[x] = int(r.get("relaxed_limits") or 0)
        self.memo[x] = r["metrics"]
        return self.memo[x]


def _derivative(f, m: str, x0: float, h0: float, inp: FDIn) -> dict:
    """Richardson-extrapolated differences with step halving, an error estimate that includes the metric's rounding,
    and the one-sided slopes for the kink detector."""
    F = lambda x: f(x)[m]
    central = inp.scheme == "central"
    sgn = -1.0 if inp.scheme == "backward" else 1.0

    def D(h):
        if central:
            return (F(x0 + h) - F(x0 - h)) / (2 * h)
        return sgn * (F(x0 + sgn * h) - F(x0)) / h

    def seen():
        return [v[m] for v in f.memo.values()]

    h, halvings, converged = h0, 0, False
    while True:
        d1, d2 = D(h), D(h / 2)
        R = (4 * d2 - d1) / 3 if central else 2 * d2 - d1
        q = _resolution(seen())
        # rounding of each value by up to q/2 propagates through the differences into R
        noise = (1.5 if central else 5.0) * q / h
        trunc = abs(R - d2)
        err = trunc + noise
        if err <= inp.tol * max(abs(R), 1e-12):
            converged = True
            break
        if halvings >= inp.max_halvings or (noise > 0 and noise >= trunc):  # a smaller h only amplifies rounding
            break
        h, halvings = h / 2, halvings + 1
    out = {"value": F(x0), "derivative": R, "error_estimate": err, "step": h, "halvings": halvings,
           "left": None, "right": None, "kink": None, "converged": converged}
    # Kink detector. For a smooth f the one-sided slopes differ by about f''·h, which halves with h; across a kink
    # (or an LP price step) the gap does not shrink. Flag it when the slopes differ by more than 10% and the gap
    # at h/2 is still at least three quarters of the gap at h (and above the rounding noise).
    try:
        left, right = (F(x0) - F(x0 - h)) / h, (F(x0 + h) - F(x0)) / h
        left2, right2 = (F(x0) - F(x0 - h / 2)) / (h / 2), (F(x0 + h / 2) - F(x0)) / (h / 2)
    except AgentError:
        if central:
            raise
        return out | {"note": "the other side of x0 could not be evaluated, so kinks are not checked"}
    q = _resolution(seen())
    gap, gap2 = abs(right - left), abs(right2 - left2)
    kink = bool(gap > 0.1 * max(abs(left), abs(right), 1e-12) and gap > 4 * q / h and gap2 >= 0.75 * gap)
    out.update(left=left, right=right, kink=kink)
    if q > 0:
        out["resolution"] = q
        if not converged and noise >= trunc:
            out["note"] = (f"the values are rounded to {q:g}, so the error is at least {noise:.3g}; a larger --step "
                           "lowers it when the metric is linear in x")
    if kink:
        out["note"] = ("the one-sided slopes differ and the gap does not shrink with h: f is not differentiable "
                       "here (an LP basis change or a limit); left and right are the honest answer")
    return out


def run_fd(inp: FDIn, ctx) -> Frame:
    from ..ops import get, validate
    from ..scenario import parameters_used, substitute
    from ..target import parse_edit

    op = get(inp.command)
    if not op.targeted or op.name == "sens.fd":
        from ..ops import registry

        ok = sorted(o.name for o in registry().values() if o.targeted and o.name != "sens.fd")
        raise AgentError("invalid_input", f"{inp.command!r} does not solve a network target",
                         f"commands: {', '.join(ok)}")
    clash = set(inp.inputs) & {"case", "snapshot", "edits"}
    if clash:
        raise AgentError("invalid_input", f"inputs carries the target ({', '.join(sorted(clash))})",
                         "give case, snapshot and edits as sens fd's own fields")
    template = _template(inp.param)
    used = parameters_used(template)
    if used != {"x"}:
        raise AgentError("invalid_input", f"param needs exactly one placeholder, $x (found {sorted(used) or 'none'})",
                         "e.g. 'load_scale area=7 factor=$x'")
    x0 = float(inp.at)
    probe = parse_edit(substitute(template, {"x": x0}))  # a precise error before anything is solved
    validate(op, {**inp.inputs, "case": inp.case, "snapshot": inp.snapshot, "edits": list(inp.edits) + [probe]})
    if op.targeted:
        from ..selectors import check_selectors

        check_selectors(inp.metrics, {"case": inp.case, "snapshot": inp.snapshot}, list(inp.edits) + [probe])
    h0 = inp.step if inp.step is not None else 1e-3 * max(abs(x0), 1.0)
    f = _Points(inp, template)
    res = {m: _derivative(f, m, x0, h0, inp) for m in inp.metrics}
    xs = sorted(f.memo)
    points = {"x": np.array(xs, dtype=float)}
    for j, m in enumerate(inp.metrics):
        points[f"m{j}"] = np.array([f.memo[x][m] for x in xs], dtype=float)
    sc = {"evaluated": op.name, "param": template, "x0": x0, "scheme": inp.scheme, "metrics": res,
          "metric_names": list(inp.metrics), "evaluations": len(f.memo), "cache_hits": f.hits,
          "relaxed": len(f.relaxed)}
    if f.relaxed:
        sc["notes"] = [f"{len(f.relaxed)} of the {len(f.memo)} points relaxed branch limits at their penalty (at x = "
                       f"{', '.join(f'{x:g}' for x in sorted(f.relaxed))}): a price there carries that penalty, so "
                       "its derivative is the penalty's, not the offers'"]
    return Frame(sc, {"points": points})


def present_fd(frame: Frame, inp) -> dict:
    sc = frame.scalars
    out = {k: sc[k] for k in ("evaluated", "param", "x0", "scheme", "metrics", "evaluations", "cache_hits")}
    out["relaxed"] = sc.get("relaxed", 0)
    if sc.get("notes"):
        out["notes"] = list(sc["notes"])
    if inp.full:
        names = sc["metric_names"]
        rows = frame.rows("points")
        out["points"] = [{"x": r["x"], **{names[j]: r[f"m{j}"] for j in range(len(names))}} for r in rows]
    return out


register(Op("sens.fd", "Any metric's derivative with respect to any edit field, by finite differences of real solves "
            "(Richardson, error estimate, step control, kink detector)", FDIn, run_fd, present_fd, FDOut,
            group="sensitivities", targeted=True, hold_lock=False,
            examples=["chatlmp sens fd --case texas2k --param 'load_scale area=7 factor=$x' --at 1 --step 0.5 "
                      "--metrics summary.load_mw",
                      "chatlmp sens fd --case texas2k --param 'transfer source=area:7 sink=area:4 mw=$x' --at 0 "
                      "--step 1000 --metrics 'branch.p[1834]'",
                      "chatlmp sens fd --case texas2k --command opf --param 'load_scale area=7 factor=$x' --at 1 "
                      "--step 0.01 --metrics opf.lambda --metrics 'bus.lmp[476]'"],
            next=["chatlmp sweep run <spec.yaml>  (the metric over a whole range of x)",
                  "chatlmp sens dlmp --case <id> --at area:<n>  (the analytic price of load, from the duals)"]))
