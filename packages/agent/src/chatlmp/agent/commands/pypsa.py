r"""`pypsa check`: both engines on one target, their agreement and their times (docs/pypsa.md, "chatlmp pypsa check").

The same session, so the same `pypsa.Network` and working state, is solved by the kernels (`engine = kernel`) and by
PyPSA (`engine = pypsa`), and compared the way the migration's exactness suite compares them
(`tests/test_pypsa_exact.py`), at its tolerances:

| command | compared | tolerance |
|---|---|---|
| `dc` | branch MW, live bus angles, dispatch | 1e-6 MW, 1e-6°, 1e-6 MW |
| `ac` | live \|V\| and θ, the units held at a reactive limit | 1e-8 pu, 1e-8 rad, identical |
| `opf` | LMPs at live buses with load or generation, dispatch, signed shadow prices, objective, binding and violated sets | 1e-6 $/MWh, 1e-3 MW, 1e-6, 1e-9 relative, identical |

An OPF whose optimum is not unique (units that tie on cost) can be dispatched differently by the two engines at the
same objective, prices and binding sets: both dispatches are optimal, so `gen_p` is then ok and marked
`degenerate`, with a note.

Times are wall-clock per engine: the first solve (it pays the kernel's factorisation or PyPSA's solve copy when the
session has none yet) and the median of `--repeats`. The result is cached by run hash like any solve, so a cached
answer carries the times of the run that made it (`--no-cache` measures again). PyPSA is never imported here: the
session's engines import it on first use.
"""
from __future__ import annotations

import time
from typing import Literal

import numpy as np
from pydantic import Field

from ... import brand
from ..errors import AgentError
from ..frame import Frame
from ..ops import NetworkInput, Op, Output, case_provenance, register
from .network import branch_label, branch_table, bus_table, gen_table

TOL = {"dc": {"branch_p": 1e-6, "bus_va": 1e-6, "gen_p": 1e-6},
       "ac": {"bus_vm": 1e-8, "bus_va": 1e-8},
       "opf": {"lmp": 1e-6, "gen_p": 1e-3, "mu": 1e-6, "objective": 1e-9}}  # the objective's is relative
UNITS = {"branch_p": "MW", "bus_va": "deg", "gen_p": "MW", "bus_vm": "pu", "lmp": "$/MWh", "mu": "$/MWh per MW",
         "objective": "$/h"}
ENGINES = ("kernel", "pypsa")


class CheckIn(NetworkInput):
    command: Literal["dc", "ac", "opf"] = Field("dc", description="the solve both engines run")
    enforce_q_limits: bool = Field(True, description="ac: PV→PQ switching at generator reactive limits")
    repeats: int = Field(1, ge=1, le=5, description="solves per engine; `timings` reports the first and the median")


class CheckOut(Output):
    mode: str = Field(description="the solve compared: dc, ac or opf")
    agree: bool = Field(description="every metric within its tolerance and every set identical")
    agreement: list[dict] = Field(description="per metric: the largest difference, its unit, the tolerance, ok, and "
                                              "the element where it is largest; an OPF dispatch that differs at the "
                                              "same objective, prices and sets is ok with degenerate: true; "
                                              "nonfinite counts elements where one engine has a number and the other "
                                              "none (never ok)")
    sets: dict = Field(description="ac: the units held at a reactive limit; opf: binding and violated branches; per "
                                   "engine counts and whether they are identical")
    engines: dict = Field(description="per engine: converged or status, and the solve's summary numbers")
    timings: dict = Field(description="wall-clock ms per engine (first, median) and PyPSA over kernel")
    worst: list[dict] = Field(description="the elements where the engines differ most (largest first)")
    next: list[str]
    tables: dict | None = Field(None, description="with full: both engines' values for every bus, branch and unit")


def _solve(s, mode: str, engine: str, inp: CheckIn):
    if mode == "opf":
        return s.opf(engine=engine)
    if mode == "ac":
        return s.solve("ac", method="nr", enforce_q_limits=inp.enforce_q_limits, engine=engine)["ac"]
    return s.solve("dc", engine=engine)["dc"]


def _run(s, mode: str, engine: str, inp: CheckIn) -> tuple:
    """(result or None, error message or None, wall ms per repeat)."""
    from ...engine.opf import OPFError

    walls, r, err = [], None, None
    for _ in range(inp.repeats):
        t0 = time.perf_counter()
        try:
            r = _solve(s, mode, engine, inp)
        except (OPFError, ValueError, np.linalg.LinAlgError) as e:
            return None, f"{type(e).__name__}: {e}", walls
        walls.append((time.perf_counter() - t0) * 1e3)
    if mode == "ac" and not r.converged:
        err = f"AC did not converge ({r.message})"
    if mode == "opf" and r.status != "Optimal":
        err = f"OPF {r.status}"
    return r, err, walls


def _gap(a, b, mask: np.ndarray | None = None) -> np.ndarray:
    """|a − b| per element, ∞ where exactly one side is not finite (a missing number is a disagreement), 0 where both
    are not finite at the same element (a dead bus's price on both) or outside `mask`."""
    a, b = np.asarray(a, float), np.asarray(b, float)
    fa, fb = np.isfinite(a), np.isfinite(b)
    d = np.where(fa & fb, np.abs(a - b), np.where(fa ^ fb, np.inf, 0.0))
    return d if mask is None else np.where(mask, d, 0.0)


def _gen_or_load(s) -> np.ndarray:
    m = np.zeros(s.case.nb, bool)
    m[s.topo.gen_bus[s.topo.gen_on]] = True
    return s.topo.live & (m | (s.pd != 0))


def _summary(mode: str, r) -> dict:
    if r is None:
        return {}
    if mode == "opf":
        n, mw = r.relaxed()
        return {"status": r.status_label, "solver_status": r.status, "lambda": float(r.lam),
                "objective": float(r.objective), "binding": int((r.mu > 0).sum()), "relaxed_limits": n,
                "relaxed_mw": mw, "violation_mw": float(r.violation.sum())}
    if mode == "ac":
        return {"converged": bool(r.converged), "iterations": int(r.iterations), "q_limited": len(r.q_limited),
                "losses_mw": float(np.sum(r.sf.real + r.st.real))}
    return {"max_flow_mw": float(np.max(np.abs(r.pf), initial=0.0))}


def run_check(inp: CheckIn, ctx) -> Frame:
    from ...pypsa_model import pypsa_version

    s = ctx.session
    if s.market is not None:
        raise AgentError("invalid_input", "a market case has no network for the two engines to solve",
                         "use a grid case (texas2k, ieee118, ieee300, an upload)")
    mode = inp.command
    runs = {e: _run(s, mode, e, inp) for e in ENGINES}
    errors = {e: runs[e][1] for e in ENGINES if runs[e][1]}
    if len(errors) == 2:  # nothing to compare: the case fails on both, which is not a disagreement
        raise AgentError("solve_failed", f"both engines failed: kernel {errors['kernel']}; pypsa {errors['pypsa']}",
                         f"run `{brand.COMMAND} {mode} {_target_args(inp)} --engine kernel` for the solve's own "
                         "diagnostics (an infeasible OPF, a diverging AC case)", {"errors": errors})
    k, p = runs["kernel"][0], runs["pypsa"][0]
    live = s.topo.live
    bus, branch, gen = bus_table(s), branch_table(s), gen_table(s)
    rows: list[dict] = []
    sets: dict = {}

    def metric(name: str, a, b, mask=None, table: str | None = None, scale: float = 1.0):
        d = _gap(a, b, mask) * scale
        bad = int(np.isinf(d).sum())
        tol = TOL[mode][name]
        finite = np.where(np.isinf(d), 0.0, d)
        row = {"metric": name, "unit": UNITS[name], "max": float(finite.max(initial=0.0)), "tol": tol,
               "ok": bool(not bad and finite.max(initial=0.0) <= tol)}
        if bad:
            row["nonfinite"] = bad  # elements where one engine has a number and the other none (NaN or ∞)
        if len(d) and table is not None:
            row["where"] = _where(s, table, int(np.argmax(d)))
        rows.append(row)
        return d

    comparable = k is not None and p is not None and not errors
    if comparable and mode == "dc":
        branch["p_kernel"], branch["p_pypsa"] = k.pf.copy(), p.pf.copy()
        bus["va_kernel"], bus["va_pypsa"] = np.rad2deg(k.theta), np.rad2deg(p.theta)
        gen["p_kernel"], gen["p_pypsa"] = k.pg.copy(), p.pg.copy()
        d = metric("branch_p", k.pf, p.pf, table="branch")
        metric("bus_va", np.rad2deg(k.theta), np.rad2deg(p.theta), live, "bus")
        metric("gen_p", k.pg, p.pg, table="gen")
        diff = ("branch", d)
    elif comparable and mode == "ac":
        bus["vm_kernel"], bus["vm_pypsa"] = k.vm.copy(), p.vm.copy()
        bus["va_kernel"], bus["va_pypsa"] = k.va.copy(), p.va.copy()
        branch["p_kernel"], branch["p_pypsa"] = k.sf.real.copy(), p.sf.real.copy()
        gen["q_kernel"], gen["q_pypsa"] = k.qg.copy(), p.qg.copy()
        d = metric("bus_vm", k.vm, p.vm, live, "bus")
        metric("bus_va", np.deg2rad(k.va), np.deg2rad(p.va), live, "bus")
        rows[-1]["unit"] = "rad"
        same = sorted(k.q_limited) == sorted(p.q_limited)
        sets["q_limited"] = {"kernel": len(k.q_limited), "pypsa": len(p.q_limited), "same": same}
        diff = ("bus", d)
    elif comparable:
        m = _gen_or_load(s)
        bus["lmp_kernel"], bus["lmp_pypsa"] = k.lmp.copy(), p.lmp.copy()
        branch["mu_kernel"], branch["mu_pypsa"] = k.mu * k.mu_dir, p.mu * p.mu_dir
        branch["p_kernel"], branch["p_pypsa"] = k.pf.copy(), p.pf.copy()
        gen["p_kernel"], gen["p_pypsa"] = k.pg.copy(), p.pg.copy()
        d = metric("lmp", k.lmp, p.lmp, m, "bus")
        metric("gen_p", k.pg, p.pg, table="gen")
        metric("mu", k.mu * k.mu_dir, p.mu * p.mu_dir, table="branch")
        for name, a, b in (("binding", k.mu > 0, p.mu > 0), ("violated", k.violation > 1e-6, p.violation > 1e-6)):
            sets[name] = {"kernel": int(a.sum()), "pypsa": int(b.sum()), "same": bool(np.array_equal(a, b))}
        d_obj, tol = abs(float(k.objective) - float(p.objective)), TOL["opf"]["objective"] * max(1.0, abs(k.objective))
        rows.append({"metric": "objective", "unit": UNITS["objective"], "max": d_obj, "tol": tol, "ok": d_obj <= tol})
        g = next(r for r in rows if r["metric"] == "gen_p")
        if not g["ok"] and all(r["ok"] for r in rows if r is not g) and all(v["same"] for v in sets.values()):
            # the same objective, prices and constraint sets: both dispatches are optimal, the LP's optimum is not
            # unique (units that tie on cost), and that is not a disagreement between the engines
            g.update(ok=True, degenerate=True, note="a non-unique optimum: the objectives, prices and binding sets "
                     "agree, so both dispatches are optimal; the units that differ tie on cost")
        diff = ("bus", d)
    agree = comparable and all(r["ok"] for r in rows) and all(v["same"] for v in sets.values())
    engines = {}
    for e, r in (("kernel", k), ("pypsa", p)):
        engines[e] = {"summary": _summary(mode, r), "error": errors.get(e)}
    timings = {}
    for e in ENGINES:
        walls = runs[e][2]
        r = runs[e][0]
        timings[e] = {"first_ms": walls[0] if walls else None,
                      "median_ms": float(np.median(walls)) if walls else None,
                      "repeats": len(walls), "engine": dict(r.timings) if r is not None else None}
    if timings["kernel"]["median_ms"] and timings["pypsa"]["median_ms"]:
        timings["pypsa_over_kernel"] = timings["pypsa"]["median_ms"] / timings["kernel"]["median_ms"]
    sc = {"mode": mode, "agree": bool(agree), "agreement": rows, "sets": sets, "engines": engines, "timings": timings,
          "_target": _target_args(inp),
          "_prov": {**case_provenance(s),
                    "engine": {"name": "both", "compared": list(ENGINES), "pypsa": pypsa_version()}}}
    if comparable:
        table, d = diff
        sc["_worst"] = (table, [int(i) for i in np.argsort(-d, kind="stable")[:200] if d[i] > 0])  # ∞ (a missing
        # number) ranks first
        if table == "branch":
            sc["_labels"] = {str(i): s.case.branch_label(i) for i in sc["_worst"][1]}
    return Frame(sc, {"bus": bus, "branch": branch, "gen": gen})


def _target_args(inp: CheckIn) -> str:
    """The target as CLI flags, so a next step acts on the same case, snapshot and edits."""
    import json
    import shlex

    parts = [f"--snapshot {inp.snapshot}"] if inp.snapshot else [f"--case {inp.case}"]
    parts += [f"--edit {shlex.quote(e if isinstance(e, str) else json.dumps(e))}" for e in inp.edits]
    return " ".join(parts)


def _where(s, table: str, i: int) -> dict:
    c = s.case
    if table == "branch":
        return {"branch": i, "label": c.branch_label(i)}
    if table == "gen":
        return {"gen": i, "bus": int(c.bus[c.gen_bus[i], 0]), "fuel": c.gen_fuel[i]}
    return {"bus": int(c.bus[i, 0]), "name": c.bus_names[i]}


def present_check(frame: Frame, inp: CheckIn) -> dict:
    sc = frame.scalars
    out = {k: sc[k] for k in ("mode", "agree", "agreement", "sets", "engines", "timings")}
    worst: list[dict] = []
    if "_worst" in sc:
        table, idx = sc["_worst"]
        cols = [c for c in frame.tables[table] if c.endswith(("_kernel", "_pypsa"))]
        key = {"branch": ["branch", "label"], "bus": ["bus", "name", "kv"], "gen": ["gen", "bus", "fuel"]}[table]
        have = [c for c in key if c in frame.tables[table]]
        worst = frame.rows(table, idx[: inp.limit], have + cols)
        if table == "branch":
            for r in worst:
                r["label"] = branch_label(frame, r)
    out["worst"] = worst
    t = sc.get("_target", "--case <id>")
    out["next"] = [f"{brand.COMMAND} {sc['mode']} {t} --engine kernel  (the kernels' full result)",
                   f"{brand.COMMAND} pypsa check {t} --command {'ac' if sc['mode'] != 'ac' else 'opf'}",
                   f"{brand.COMMAND} cases export {t} --to pypsa --path /tmp/case.nc  (the Network for PyPSA itself)"]
    if inp.full:
        out["tables"] = frame.columnar()
    return out


register(Op("pypsa.check", "Both engines (kernel and PyPSA) on one target: their agreement and their times",
            CheckIn, run_check, present_check, CheckOut, group="solve", targeted=True, cacheable=True,
            examples=["chatlmp pypsa check --case texas2k",
                      "chatlmp pypsa check --case texas2k --command opf --edit \"renewables fraction=0.8\"",
                      "chatlmp pypsa check --case ieee118 --command ac --repeats 3 --no-cache"],
            next=["chatlmp dc --case <id> --engine kernel", "chatlmp cases export --case <id> --to pypsa "
                  "--path /tmp/case.nc"]))
