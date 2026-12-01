"""Tuning: a SciPy optimiser over solver inputs, every evaluation a real solve (docs/agents.md, "Tuning").

The parameters are inputs only (ratings, impedances, loads, transfers, offers …) filled into a templated target;
shift factors and flows are always solved from the resulting network, never learned. Each evaluation goes through
`scenario.run_scenario`, so it is cached by its own run hash: a rerun or a resumed tune replays from the cache.

Objectives: `match` (weighted least squares against targets), `minimize` / `maximize` (one metric) and `root`
(the parameter value where a metric reaches a target, by bracketing and bisection with real solves).
"""
from __future__ import annotations

import json
import math
import re
import time
from pathlib import Path
from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .. import brand
from . import bundled_examples, store
from .errors import AgentError
from .scenario import SOLVED, parameters_used, run_scenario, substitute

METHODS = ("auto", "least_squares", "L-BFGS-B", "Nelder-Mead", "Powell", "differential_evolution", "brentq", "bounded")
SPEC_HELP = "see docs/agents.md, \"Tuning\" (`chatlmp schema 'tune run'`)"
RESERVED = ("eval", "objective", "status", "relaxed_limits", "status_label", "cached", "ms",
            "state")  # evaluations.parquet's own columns
# Codes of a scenario failure that are the spec's fault (a bad selector, edit or element): never a penalty.
_SPEC_ERRORS = ("invalid_input", "usage", "not_found", "unavailable", "refused", "internal")


# ---- the spec --------------------------------------------------------------------------------------------
class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Param(_Model):
    bounds: tuple[float, float] = Field(description="[lo, hi]")
    x0: float | None = Field(None, description="the starting value (default the midpoint)")


class MatchTerm(_Model):
    metric: str = Field(description="a metric selector (docs/agents.md, \"Metric selectors\")")
    target: float
    weight: float = Field(1.0, gt=0)


class RootTerm(_Model):
    metric: str
    target: float


class Objective(_Model):
    match: list[MatchTerm] | None = Field(None, min_length=1, description="weighted least squares against targets")
    minimize: str | None = None
    maximize: str | None = None
    root: RootTerm | None = Field(None, description="where the metric equals the target (one parameter)")

    @property
    def kind(self) -> str:
        return next(k for k in ("match", "minimize", "maximize", "root") if getattr(self, k) is not None)

    @property
    def selectors(self) -> list[str]:
        k = self.kind
        if k == "match":
            return list(dict.fromkeys(t.metric for t in self.match))
        return [self.root.metric] if k == "root" else [getattr(self, k)]


class Spec(_Model):
    name: str = Field(min_length=1)
    case: str | None = None
    snapshot: str | None = None
    command: str = "dc"
    inputs: dict = Field(default_factory=dict, description="the command's inputs; may contain $params")
    edits: list[dict | str] = Field(default_factory=list, description="applied after the snapshot's; may contain $params")
    parameters: dict[str, Param] = Field(min_length=1)
    objective: Objective
    method: Literal[METHODS] = "auto"  # type: ignore[valid-type]
    max_evals: int = Field(200, ge=1, le=100000)
    met_tol: float = Field(1e-3, gt=0, description="match and root: how close to each target, relative to it (at "
                                                   "least 1 in its units × met_tol), counts as met")
    samples: int = Field(8, ge=1, le=64, description="root: points tried between the bounds, from the lower one up, "
                                                     "when the bounds do not bracket the target")
    tol: float | None = Field(None, gt=0, description="relative tolerance (default 1e-6); for root an absolute xtol on "
                                                      "the parameter (default 1e-6 × its range)")
    diff_step: float = Field(1e-2, gt=0, lt=1, description="finite-difference step for least_squares and L-BFGS-B, "
                                                           "relative to each parameter's range")
    seed: int | None = Field(None, description="required for differential_evolution")
    cache: bool = True


def load_spec(spec: dict | str) -> Spec:
    """A spec from a dict, inline YAML/JSON text or a YAML/JSON file (resolved against the current directory), fully
    checked."""
    if isinstance(spec, str) and bundled_examples.inline(spec):  # the spec itself, not a path
        import yaml

        try:
            spec = yaml.safe_load(spec)
        except yaml.YAMLError as e:
            raise AgentError("invalid_input", f"the tune spec is not valid YAML/JSON: {e}", SPEC_HELP) from None
    if isinstance(spec, str):
        given = Path(spec).expanduser()
        p = bundled_examples.resolve(given)
        if p is None:
            shown = given if given.is_absolute() else Path.cwd() / given
            raise AgentError("not_found", f"no tune spec at {shown}", "give a YAML/JSON file path or the spec object, "
                             "e.g. examples/tune/fit-impedance.yaml")
        try:
            text = p.read_text()
        except (OSError, UnicodeDecodeError):
            raise AgentError("invalid_input", f"tune spec file {spec!r} is not readable text", SPEC_HELP) from None
        try:
            import yaml

            doc = yaml.safe_load(text) if p.suffix in (".yaml", ".yml") else json.loads(text)
        except (yaml.YAMLError, json.JSONDecodeError) as e:
            raise AgentError("invalid_input", f"{p.name} does not parse: {e}", SPEC_HELP) from None
        spec = doc
    if not isinstance(spec, dict):
        raise AgentError("invalid_input", "a tune spec is a mapping (name, case, command, edits, parameters, objective …)",
                         SPEC_HELP)
    from .patch import fold_spec

    try:
        s = Spec.model_validate(fold_spec(spec))
    except ValidationError as ex:
        errs = "; ".join(f"{'.'.join(map(str, e['loc'])) or 'spec'}: {e['msg']}" for e in ex.errors()[:4])
        raise AgentError("invalid_input", f"tune spec: {errs}", SPEC_HELP) from None
    check(s)
    return s


def resolve_method(s: Spec) -> str:
    if s.method != "auto":
        return s.method
    kind = s.objective.kind
    if kind == "root":
        return "brentq"
    if kind == "match":
        return "least_squares"
    return "bounded" if len(s.parameters) == 1 else "Powell"


def check(s: Spec) -> None:
    """What the schema cannot say: one objective, method and objective agree, parameters are used, bounds hold."""
    from .ops import batchable
    from .scenario import spec_op
    from .target import parse_edit

    given = [k for k in ("match", "minimize", "maximize", "root") if getattr(s.objective, k) is not None]
    if len(given) != 1:
        raise AgentError("invalid_input", f"the objective needs exactly one of match, minimize, maximize, root "
                         f"(got {given or 'none'})", "e.g. objective: {minimize: summary.max_loading}")
    op = spec_op(s.command)
    why = batchable(op)
    if why:
        raise AgentError("invalid_input", f"cannot tune over {op.name!r}: {why}", "use a solve command: dc, ac, opf, ptdf …")
    if s.edits and not op.targeted:
        raise AgentError("invalid_input", f"{op.name} takes no edits", "put the parameters in `inputs`")
    if op.targeted and not (s.case or s.snapshot):
        from .target import no_case

        raise AgentError("invalid_input", "the spec names no case: add `case:` (or `snapshot:`)", no_case().fix)
    clash = {"case", "snapshot", "edits"} & set(s.inputs)
    if clash:  # each evaluation's target overwrites them: the tune would solve the unedited case at every point
        raise AgentError("invalid_input", f"inputs: {sorted(clash)} belong at the top level of the spec",
                         "move case, snapshot and edits out of `inputs`")
    taken = sorted(set(s.parameters) & set(RESERVED))
    if taken:
        raise AgentError("invalid_input", f"parameter name(s) {taken} are columns of evaluations.parquet",
                         f"use names other than {', '.join(RESERVED)}")
    for name, p in s.parameters.items():
        lo, hi = p.bounds
        if not (math.isfinite(lo) and math.isfinite(hi) and lo < hi):
            raise AgentError("invalid_input", f"parameter {name}: bounds {list(p.bounds)} need lo < hi, both finite",
                             f"e.g. {name}: {{bounds: [0.5, 2.0]}}")
        if p.x0 is not None and not lo <= p.x0 <= hi:
            raise AgentError("invalid_input", f"parameter {name}: x0={p.x0} is outside its bounds {list(p.bounds)}",
                             "move x0 inside the bounds or drop it (the midpoint)")
    used = parameters_used(s.edits) | parameters_used(s.inputs)
    if used - set(s.parameters):
        raise AgentError("invalid_input", f"unknown parameter(s) {sorted(used - set(s.parameters))} in edits/inputs",
                         f"declare them under parameters (declared: {sorted(s.parameters)})")
    if set(s.parameters) - used:
        raise AgentError("invalid_input", f"parameter(s) {sorted(set(s.parameters) - used)} appear in no edit or input",
                         "use each as $name in an edit or input, or remove it")
    x0 = {n: start(p) for n, p in s.parameters.items()}
    for e in substitute(s.edits, x0):
        parse_edit(e)  # an edit that cannot be valid fails here, before any solve
    kind, method, n = s.objective.kind, resolve_method(s), len(s.parameters)
    if kind == "root" and (method != "brentq" or n != 1):
        raise AgentError("invalid_input", "a root objective takes one parameter and method brentq (or auto)",
                         "keep one parameter; use match for several")
    if method == "brentq" and kind != "root":
        raise AgentError("invalid_input", "brentq finds a root", "use objective: {root: {metric: …, target: …}}")
    if method == "least_squares" and kind != "match":
        raise AgentError("invalid_input", "least_squares needs a match objective",
                         "use Powell, Nelder-Mead or bounded for minimize/maximize")
    if method == "bounded" and n != 1:
        raise AgentError("invalid_input", "bounded (minimize_scalar) takes one parameter", "use Powell for several")
    if method == "differential_evolution" and s.seed is None:
        raise AgentError("invalid_input", "differential_evolution is stochastic and needs an explicit seed",
                         "add `seed: 1` (any integer) to the spec")


def check_elements(s: Spec) -> None:
    """A new tune's objective names elements of the base network or ones its edits add: a misspelled element fails
    before any solve. Only a run is checked, never a stored tune's spec (`jobs results`, `tune results`, the Runs
    page), which reads whatever a rebuild has since renamed, as a sweep's does (`sweep.check_elements`)."""
    from .ops import get

    if get(s.command).targeted:
        from .selectors import check_selectors

        x0 = {n: start(p) for n, p in s.parameters.items()}
        check_selectors(s.objective.selectors, {"case": s.case, "snapshot": s.snapshot}, substitute(s.edits, x0))


def start_inputs(s: Spec) -> dict:
    """The tuned command's inputs at the start point, as an evaluation there gets them."""
    from .ops import get
    from .scenario import scenario_inputs

    x0 = {n: start(p) for n, p in s.parameters.items()}
    return scenario_inputs(get(s.command), {"case": s.case, "snapshot": s.snapshot,
                                            "edits": substitute(s.edits, x0), "inputs": substitute(s.inputs, x0)})


def start(p: Param) -> float:
    return float(p.x0) if p.x0 is not None else 0.5 * (p.bounds[0] + p.bounds[1])


def column_name(selector: str) -> str:
    """opf.lambda -> opf_lambda, bus.lmp[5001] -> bus_lmp_5001, max(branch.loading) -> max_branch_loading."""
    return re.sub(r"[^0-9a-z]+", "_", selector.lower()).strip("_")


# ---- the optimiser loop ------------------------------------------------------------------------------------
class _Stop(Exception):
    """Raised inside the objective to stop the optimiser (max_evals or a cancel); the best so far is kept."""

    def __init__(self, status: str):
        self.status = status


class Tuner:
    def __init__(self, spec: Spec, use_cache: bool = True, progress=None, cancelled=None):
        self.s, self.use_cache = spec, use_cache
        self.progress, self.cancelled = progress, cancelled or (lambda: False)
        self.names = list(spec.parameters)
        self.lo = np.array([spec.parameters[n].bounds[0] for n in self.names], dtype=float)
        self.hi = np.array([spec.parameters[n].bounds[1] for n in self.names], dtype=float)
        self.x0 = np.array([start(spec.parameters[n]) for n in self.names], dtype=float)
        self.kind = spec.objective.kind
        self.selectors = spec.objective.selectors
        self.method = resolve_method(spec)
        self.records: list[dict] = []
        self._memo: dict[tuple, dict] = {}
        self.cache_hits = self.penalties = 0
        self.best: dict | None = None

    # one evaluation: a real solve of the filled-in target
    def evaluate(self, x) -> dict:
        x = np.clip(np.atleast_1d(np.asarray(x, dtype=float)), self.lo, self.hi)
        key = tuple(float(v) for v in x)
        if key in self._memo:  # the optimiser revisiting a point (brentq's bounds, a polish step)
            return self._memo[key]
        if self.cancelled():
            raise _Stop("cancelled")
        if len(self.records) >= self.s.max_evals:
            raise _Stop("max_evals")
        values = dict(zip(self.names, key))
        out = run_scenario({"command": self.s.command, "case": self.s.case, "snapshot": self.s.snapshot,
                            "edits": substitute(self.s.edits, values), "inputs": substitute(self.s.inputs, values),
                            "metrics": self.selectors, "use_cache": self.use_cache, "write_cache": self.s.cache})
        rec = {"eval": len(self.records), "params": values, "metrics": out["metrics"], "status": out["status"],
               "relaxed_limits": out.get("relaxed_limits"), "status_label": out.get("status_label"),
               "cached": bool(out["cached"]), "ms": round(out["ms"], 2), "state": out["state"]}
        err = out.get("error") or {}
        if out["status"] == "failed" and err.get("code") in _SPEC_ERRORS:
            rec.update(objective=None, loss=math.inf)
            stop = AgentError(err.get("code", "internal"), f"evaluation at {self._at(values)}: {err.get('message')}",
                              err.get("fix"), {"params": values})
        else:
            stop = self._score(rec, err)
        self.records.append(rec)  # a failing evaluation is kept too: evaluations.parquet shows where it stopped
        self.cache_hits += rec["cached"]
        if stop is not None:
            raise stop
        if np.isfinite(rec["loss"]) and (self.best is None or rec["loss"] < self.best["loss"]):
            self.best = rec
        if self.progress:
            self.progress(len(self.records), self.s.max_evals, best=None if self.best is None else self.best["objective"])
        self._memo[key] = rec
        return rec

    def _score(self, rec: dict, err: dict) -> AgentError | None:
        """`objective` is what the user reads (the SSE, the metric, or metric − target); `loss` is what is minimised.
        Returns the error that stops the tune, if this evaluation must."""
        m, o = rec["metrics"], self.s.objective
        missing = [k for k in self.selectors if m.get(k) is None or not math.isfinite(m[k])]
        if rec["status"] not in SOLVED or missing:  # a relaxed solve is scored: the result says so (`relaxed`)
            why = err.get("message") or (f"{rec['status']} solve" if rec["status"] not in SOLVED
                                         else f"no value for {missing}")
            rec.update(objective=None, loss=math.inf)
            if self.kind in ("match", "root"):
                return AgentError("solve_failed", f"the evaluation at {self._at(rec['params'])} failed ({why}); a "
                                  f"{self.kind} objective cannot step over a failed solve, so the tune stops",
                                  "narrow the bounds away from that point (or relax the case so it solves there)",
                                  {"params": rec["params"], "status": rec["status"]})
            self.penalties += 1
            return None
        if self.kind == "match":
            rec["residuals"] = [m[t.metric] - t.target for t in o.match]
            sse = float(sum(t.weight * r * r for t, r in zip(o.match, rec["residuals"])))
            rec.update(objective=sse, loss=sse)
        elif self.kind == "root":
            r = m[o.root.metric] - o.root.target
            rec.update(objective=r, loss=abs(r))
        else:
            v = m[self.selectors[0]]
            rec.update(objective=v, loss=v if self.kind == "minimize" else -v)
        return None

    def met(self) -> bool | None:
        """match and root: whether the best point is within `met_tol` of every target (None for minimize/maximize)."""
        o, b = self.s.objective, self.best
        if self.kind not in ("match", "root") or b is None:
            return None
        pairs = [(t.metric, t.target) for t in o.match] if self.kind == "match" else [(o.root.metric, o.root.target)]
        return all(b["metrics"].get(m) is not None and abs(b["metrics"][m] - t) <= self.s.met_tol * max(1.0, abs(t))
                   for m, t in pairs)

    def relaxed(self) -> int:
        """Evaluations whose dispatch relaxed branch limits at their penalty: scored, and counted apart."""
        return sum(1 for r in self.records if r["status"] == "relaxed")

    def near_start(self) -> bool:
        """The best point is the start, or one finite-difference step from it."""
        if self.best is None:
            return False
        step = 2 * self.s.diff_step * (self.hi - self.lo)
        return all(abs(self.best["params"][n] - v) <= s for n, v, s in zip(self.names, self.x0, step))

    def _at(self, values: dict) -> str:
        return ", ".join(f"{k}={v:.8g}" for k, v in values.items())

    # the scalar, vector and root functions handed to SciPy
    def f(self, x) -> float:
        loss = self.evaluate(x)["loss"]
        if not math.isfinite(loss) and self.method == "L-BFGS-B":
            # a finite-difference gradient through +inf is NaN, and L-BFGS-B then stops where it stands: a large
            # finite penalty points it away from the point that did not solve
            seen = [abs(r["loss"]) for r in self.records if math.isfinite(r.get("loss", math.inf))]
            return 1e6 * (1.0 + max(seen, default=1.0))
        return loss

    def resid(self, x) -> np.ndarray:
        rec = self.evaluate(x)
        return np.array([math.sqrt(t.weight) * r for t, r in zip(self.s.objective.match, rec["residuals"])])

    def g(self, x) -> float:
        return self.evaluate(x)["objective"]

    def run(self) -> tuple[str, str]:
        """Run the optimiser; returns (status, message). Every method is bounded; the derivative-free ones are the
        default for minimize/maximize because OPF objectives are piecewise linear in their inputs (a new binding
        constraint is a kink), so finite-difference gradients mislead there."""
        from scipy import optimize as so

        s, tol = self.s, self.s.tol
        budget = 10 * s.max_evals  # SciPy's own counters include revisits; ours (max_evals) is the one that stops
        try:
            if self.method == "brentq":
                return self._brentq(so)
            if self.method == "bounded":
                lo, hi = float(self.lo[0]), float(self.hi[0])
                r = so.minimize_scalar(lambda v: self.f([v]), bounds=(lo, hi), method="bounded",
                                       options={"xatol": (tol or 1e-6) * (hi - lo), "maxiter": budget})
                return ("converged" if r.success else "failed"), str(r.message)
            if self.method == "least_squares":
                t = tol or 1e-6
                r = so.least_squares(self.resid, self.x0, bounds=(self.lo, self.hi), method="trf",
                                     diff_step=s.diff_step, x_scale=self.hi - self.lo, ftol=t, xtol=t, gtol=t,
                                     max_nfev=budget)
                return ("converged" if r.success else "failed"), str(r.message)
            if self.method == "differential_evolution":
                r = so.differential_evolution(self.f, list(zip(self.lo, self.hi)), seed=s.seed, tol=tol or 1e-6,
                                              maxiter=100000, polish=False, x0=self.x0)
                return ("converged" if r.success else "failed"), str(r.message)
            t = tol or 1e-6
            f0 = self.f(self.x0)
            opts = {"Powell": {"xtol": t, "ftol": t, "maxfev": budget},
                    "Nelder-Mead": {"xatol": t * float(np.max(self.hi - self.lo)),
                                    "fatol": t * max(1.0, abs(f0) if math.isfinite(f0) else 1.0), "maxfev": budget},
                    "L-BFGS-B": {"ftol": t, "eps": s.diff_step * (self.hi - self.lo), "maxfun": budget}}[self.method]
            r = so.minimize(self.f, self.x0, method=self.method, bounds=so.Bounds(self.lo, self.hi), options=opts)
            return ("converged" if r.success else "failed"), str(r.message)
        except _Stop as e:
            return e.status, ("stopped at max_evals: the best point so far" if e.status == "max_evals"
                              else "cancelled: the best point so far")

    def _brentq(self, so) -> tuple[str, str]:
        """A crossing of the target: brentq inside the bounds when they bracket it, otherwise inside the first sign
        change among `samples` points tried from the lower bound up (a metric that is not monotone, V-shaped say,
        can cross between two bounds on the same side). The answer is brentq's own root, so a step metric reports the
        step, not an earlier point on the same plateau."""
        lo, hi = float(self.lo[0]), float(self.hi[0])
        a, b = self.evaluate([lo]), self.evaluate([hi])
        fa, fb = a["objective"], b["objective"]
        if fa == 0 or fb == 0:
            self.best = a if fa == 0 else b
            return "converged", "a bound is the root"
        if (fa > 0) == (fb > 0):
            o, n = self.s.objective.root, self.names[0]
            prev, bracket = (lo, fa), None
            for x in np.linspace(lo, hi, self.s.samples + 2)[1:-1]:
                fx = self.evaluate([float(x)])["objective"]
                if fx == 0 or (fx > 0) != (prev[1] > 0):
                    bracket = (prev[0], float(x))
                    break
                prev = (float(x), fx)
            if bracket is None:
                raise AgentError("invalid_input",
                                 f"no crossing: {o.metric} is {a['metrics'][o.metric]} at {n}={lo:g} and "
                                 f"{b['metrics'][o.metric]} at {n}={hi:g}, and on the same side of the target "
                                 f"{o.target:g} at all {self.s.samples} samples between them",
                                 f"widen the bounds of {n} if {o.metric} is monotone in it; if it may not be (it can "
                                 "dip and come back), narrow them around where it comes closest, or raise `samples`",
                                 {"lo": {"x": lo, "value": a["metrics"][o.metric]},
                                  "hi": {"x": hi, "value": b["metrics"][o.metric]}})
            lo, hi = bracket
        if self.g([lo]) == 0:
            self.best = self.evaluate([lo])
            return "converged", "a sample is the root"
        xtol = self.s.tol or 1e-6 * (hi - lo)
        root, r = so.brentq(lambda v: self.g([v]), lo, hi, xtol=xtol, maxiter=10 * self.s.max_evals, full_output=True,
                            disp=False)
        self.best = self.evaluate([root])
        return ("converged" if r.converged else "failed"), f"{r.flag}: the target is crossed in [{lo:.8g}, {hi:.8g}]"


# ---- the run ----------------------------------------------------------------------------------------------
def run(spec: Spec, run_dir: Path, run_id: str, use_cache: bool = True, limit: int = 10, progress=None,
        cancelled=None) -> dict:
    """Tune, write evaluations.parquet and tune.json in `run_dir`, save the best point as a snapshot."""
    from .commands.discovery import UI_URL
    from .target import make_snapshot, resolve

    t0 = time.time()
    check_elements(spec)
    tu = Tuner(spec, use_cache, progress, cancelled)
    run_dir.mkdir(parents=True, exist_ok=True)
    noted = _notice(spec)  # tune.json carries the case's notice beside its spec, for whoever reads the file
    try:
        status, message = tu.run()
    finally:  # a tune stopped by an error still leaves its evaluations for diagnosis
        files = write_evaluations(tu, run_dir)
    if tu.best is None and status == "cancelled":  # stopped before anything solved: nothing to report, not a failure
        out = {"run": run_id, "name": spec.name, "method": tu.method, "status": status, "message": message,
               "best": None, "met": None, "evaluations": len(tu.records), "cache_hits": tu.cache_hits,
               "penalties": tu.penalties, "relaxed": tu.relaxed(), "elapsed_s": round(time.time() - t0, 2),
               "trace": [], "files": files,
               "partial": True, "next": [f"{brand.COMMAND} jobs resume {run_id}"]}
        store.atomic_write(run_dir / "tune.json", json.dumps({**noted, "spec": spec.model_dump(mode="json"),
                                                              "result": out}, indent=1, default=str))
        return out
    if tu.best is None:
        raise AgentError("solve_failed", f"none of the {len(tu.records)} evaluations solved", "relax the bounds or the case")
    if status == "converged" and tu.penalties and tu.near_start():
        status = "stalled"  # the optimiser stopped at its start after a point that did not solve: not an answer
        message = (f"{message}; stopped at the start point after {tu.penalties} evaluation(s) that did not solve: "
                   "narrow the bounds away from them, or use a derivative-free method (Powell, Nelder-Mead)")
    b = tu.best
    inputs = substitute(spec.inputs, b["params"])  # a snapshot holds the case and edits only: these go beside it
    snap = None
    if spec.case or spec.snapshot:  # a caseless command (a plug-in's) has no network to snapshot: its inputs are all
        filled = substitute(spec.edits, b["params"])
        snap = make_snapshot(resolve({"case": spec.case, "snapshot": spec.snapshot, "edits": filled}),
                             label=f"tune {spec.name} best")
        store.record_source(snap["case"], snap["id"], spec.command, inputs)  # its command line solves what this did
    best = {"params": b["params"], "objective": b["objective"], "metrics": b["metrics"],
            "snapshot": snap and snap["id"], "inputs": inputs, "ui": snap and f"{UI_URL}/?snapshot={snap['id']}"}
    if b.get("status") == "relaxed":  # the best point's prices carry a penalty: it says so beside its objective
        best.update(status="relaxed", relaxed_limits=b.get("relaxed_limits"), status_label=b.get("status_label"))
        message = (f"{message}; the best point relaxed {b.get('relaxed_limits')} branch limit(s) at their penalty, "
                   "so its prices carry that penalty, not only offer prices")
    again = f"{brand.COMMAND} {spec.command.replace('.', ' ')}" + (f" --snapshot {snap['id']}" if snap else "") + (
        f" --input '{json.dumps(inputs)}'" if inputs else "")
    if tu.kind == "match":
        best["residuals"] = [{"metric": t.metric, "target": t.target, "value": b["metrics"][t.metric], "residual": r,
                              "weight": t.weight} for t, r in zip(spec.objective.match, b["residuals"])]
    out = {"run": run_id, "name": spec.name, "method": tu.method, "status": status, "message": message, "best": best,
           "met": tu.met(), "evaluations": len(tu.records), "cache_hits": tu.cache_hits, "penalties": tu.penalties,
           "relaxed": tu.relaxed(), "elapsed_s": round(time.time() - t0, 2),
           "trace": trace(tu.records[-limit:], tu.names),
           "files": files, "partial": status == "cancelled",
           "next": [again] + ([f"{brand.COMMAND} ui {snap['id']}"] if snap else [])}
    if spec.seed is not None:
        out["_prov"] = {"seed": spec.seed}
    store.atomic_write(run_dir / "tune.json", json.dumps({**noted, "spec": spec.model_dump(mode="json"), "result": out},
                                                         indent=1, default=str))
    out["files"].append(str(run_dir / "tune.json"))
    return out


def _notice(spec: Spec) -> dict:
    """{"notice": text} for the case a tune is on when that case has a notice (cases/__init__.py), else {}."""
    from ..cases import notice

    try:
        case = store.load_snapshot(spec.snapshot)["case"] if spec.snapshot else spec.case
    except AgentError:  # a snapshot gone since: the run itself says so
        return {}
    text = notice(case) if case else None
    return {"notice": text} if text else {}


def trace(records: list[dict], names: list[str]) -> list[dict]:
    return [{"eval": r["eval"], **{n: r["params"][n] for n in names}, "objective": r["objective"],
             "status": r["status"], **({"relaxed_limits": r["relaxed_limits"]} if r.get("relaxed_limits") else {}),
             "cached": r["cached"]} for r in records]


def evaluation_columns(tu: Tuner) -> dict:
    cols: dict = {"eval": [r["eval"] for r in tu.records]}
    for n in tu.names:
        cols[n] = [r["params"][n] for r in tu.records]
    cols["objective"] = [r["objective"] for r in tu.records]
    for sel in tu.selectors:
        name = column_name(sel)
        while name in cols or name in RESERVED:  # a metric named like a parameter or an own column keeps both
            name = "m_" + name
        cols[name] = [r["metrics"].get(sel) for r in tu.records]
    for k in ("status", "relaxed_limits", "status_label", "cached", "ms", "state"):
        cols[k] = [r.get(k) for r in tu.records]
    return cols


def write_evaluations(tu: Tuner, run_dir: Path) -> list[str]:
    import pyarrow as pa
    import pyarrow.parquet as pq

    cols = evaluation_columns(tu)
    types = {"eval": pa.int64(), "status": pa.string(), "relaxed_limits": pa.int64(), "status_label": pa.string(),
             "cached": pa.bool_(), "state": pa.string()}
    from .frame import with_notice

    tbl = with_notice(pa.table({k: pa.array(v, type=types.get(k, pa.float64())) for k, v in cols.items()}),
                      _notice(tu.s).get("notice"))  # the case's notice in the file's own metadata, as tune.json has it
    p = run_dir / "evaluations.parquet"
    tmp = run_dir / ".evaluations.parquet.tmp"
    pq.write_table(tbl, tmp)
    tmp.replace(p)
    return [str(p)]
