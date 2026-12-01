"""Network solves: dc, ac, opf, n1, ptdf (transfer), lodf and otdf.

Each builds a Frame from the same payload code the UI's API uses (`present/results.py`, `present/screening.py`), so
the numbers and their precision match the UI exactly.
"""
from __future__ import annotations

import re
from typing import Literal

import numpy as np
from pydantic import Field

from ... import brand
from ...engine.opf import PWL_SEGMENTS
from ...model.case import BASE_KV, BUS_AREA, RATE_A, ZONE
from ..errors import AgentError
from ..frame import Frame
from ..identity import Ids
from ..ops import NetworkInput, Op, Output, case_provenance, register
from ..target import BranchRef, Group

ROWS = (": `branch` (or `gen`) is the element's case row and `key` its name, as edits take them (docs/flexibility.md, "
        "\"Identity\")")

NEXT_SOLVE = ["chatlmp cases show <id> --elements branch --query \"<name>\"  (an element's id from its name, for --edit)",
              "chatlmp opf --case <id>  (prices and binding constraints)",
              "chatlmp n1 --case <id>  (full AC N-1)",
              "chatlmp sweep run <spec.yaml>  (the same solve over many scenarios)"]


# ---- element tables ---------------------------------------------------------------------------------------
def bus_table(s) -> dict:
    c = s.case
    return {"bus": c.bus[:, 0].astype(np.int64), "name": np.array(c.bus_names, dtype=str),
            "area": c.bus[:, BUS_AREA].astype(np.int64), "zone": c.bus[:, ZONE].astype(np.int64),
            "kv": c.bus[:, BASE_KV].astype(float), "pd": s.pd.copy()}


def branch_table(s) -> dict:
    c = s.case
    return {"branch": np.arange(c.nl), "from": c.branch[:, 0].astype(np.int64), "to": c.branch[:, 1].astype(np.int64),
            "ckt": np.array([x.strip() for x in c.branch_ckt], dtype=str), "kv": c.branch_kv().astype(float),
            "rating": c.branch[:, RATE_A].astype(float), "on": s.state.branch_on.astype(bool)}


def gen_table(s) -> dict:
    c = s.case
    return {"gen": np.arange(c.ng), "bus": c.bus[c.gen_bus, 0].astype(np.int64), "fuel": np.array(c.gen_fuel, dtype=str),
            "pmax": s.state.pmax.copy(), "on": s.state.gen_on.astype(bool)}


def _f(x) -> np.ndarray:
    return np.array([np.nan if v is None else v for v in x], dtype=float)


_CASE_LABELS: dict[str, dict] = {}  # case id -> {component name: label}, from the registered Network
_WATCHING: list = []


def _case_label(case_id: str | None, key) -> str | None:
    """A branch's label from its case's own network, for a ranked row past the ones the frame labelled."""
    if not case_id or key is None:
        return None
    from ...cases import load_view, on_stale
    from ...pypsa_model import refs

    if not _WATCHING:  # a case rebuilt on disk drops its labels with it
        on_stale(lambda cid: _CASE_LABELS.pop(cid, None))
        _WATCHING.append(True)
    try:
        view = load_view(case_id)  # stats the case's files first: a rebuild has dropped the stale labels by now
    except Exception:  # a market case, an upload no longer there: the fallback name in branch_label
        return None
    if case_id not in _CASE_LABELS:
        _CASE_LABELS[case_id] = {k: view.case.branch_label(i) for i, k in enumerate(refs.keys(view, "branch"))}
    return _CASE_LABELS[case_id].get(str(key))


def branch_label(frame: Frame, row: dict) -> str:
    """A ranked row's branch label: the frame keeps the top rows' labels, by component name; any other row's comes
    from its case (an element an edit added, beyond those, is named by its key)."""
    key = row.get("key")
    return (frame.scalars.get("_labels", {}).get(str(key)) or _case_label(frame.scalars.get("_case"), key)
            or f"branch {key or row.get('branch')}")


def _labels(s, ks) -> dict:
    return {str(int(k)): s.case.branch_label(int(k)) for k in ks}


def top_rows(frame: Frame, table: str, col: str, n: int, by_abs: bool = False, cols=None, ascending=False,
             then: str | None = None):
    """The top `n` rows by `col`; rows where `col` is not finite (an unrated branch's loading) come after the others,
    ranked by |`then`| when it is given (by flow), else in element order."""
    t = frame.tables[table]
    # rank on the shown precision: equal-looking values then keep element order, whatever the last bits say
    v = np.round(np.asarray(t[col], dtype=float), DIGITS.get(col, 4))
    key = np.abs(v) if by_abs else v
    finite = np.isfinite(key)
    key = np.where(finite, key, -np.inf if not ascending else np.inf)
    if then is not None and not finite.all():
        second = np.abs(np.round(np.nan_to_num(np.asarray(t[then], dtype=float)), DIGITS.get(then, 4)))
        order = np.lexsort((np.where(finite, 0.0, -second), key if ascending else -key))[:n]
    else:
        order = np.argsort(key if ascending else -key, kind="stable")[:n]
    rows = frame.rows(table, order, cols)
    if table == "branch":
        for r in rows:
            r["label"] = branch_label(frame, r)
    return rows


# ---- dc / ac -----------------------------------------------------------------------------------------------
ENGINE_FIELD = Field(None, description="who solves: kernel (the default: Chat LMP's NumPy/SciPy/HiGHS engine on "
                                       "the case Network's array view) or pypsa (PyPSA's lpf, pf or optimize on the "
                                       "Network itself, for comparison; the same answer to solver tolerance); omit "
                                       "for the default (`chatlmp doctor` shows it; docs/pypsa.md \"The end "
                                       "state\")")


def engine_hash(op: str):
    """`Op.hash_inputs` for a command with `engine`: hashed as the engine that runs (the default resolved, a
    fast-decoupled AC on the kernel), so asking for the default by name is the same run, and hits its cache."""
    from ...approx import default_settings
    from ..ops import hashed_inputs

    def inputs(inp) -> dict:
        d = hashed_inputs(inp)
        d["engine"] = "kernel" if getattr(inp, "method", "nr") != "nr" else inp.engine or default_settings().engine(op)
        return d

    return inputs


def engine_provenance(engine: str) -> dict:
    """`provenance.engine`: which engine solved, and the PyPSA release the case model is."""
    from ...pypsa_model import pypsa_version

    return {"name": engine, "pypsa": pypsa_version()}


class DCIn(NetworkInput):
    engine: Literal["pypsa", "kernel"] | None = ENGINE_FIELD


class ACIn(NetworkInput):
    engine: Literal["pypsa", "kernel"] | None = ENGINE_FIELD
    flat: bool = Field(False, description="start from a flat profile instead of the case voltages")
    enforce_q_limits: bool = Field(True, description="PV→PQ switching at generator reactive limits")
    method: Literal["nr", "fdxb"] = Field("nr", description="Newton-Raphson (exact) or fast-decoupled")
    controls: bool = Field(True, description="voltage controls act: a PSS/E import's tap changers and switched shunts "
                                             "hold their voltage bands, on either engine (docs/voltage-controls.md); "
                                             "--no-controls holds them at the file's positions. On by default here "
                                             "whatever the session setting ac_controls says. A case without control "
                                             "data solves the same either way")


class SolveOut(Output):
    mode: str
    converged: bool
    summary: dict
    top_loaded: list[dict] | None = Field(None, description="the most loaded branches (absent when AC diverged)" + ROWS)
    overloads: dict | None = Field(None, description="branches over 100% of rate A: count and the worst")
    voltage: dict | None = Field(None, description="AC only: buses outside their limits, lowest and highest")
    diagnostics: dict | None = Field(None, description="AC: message, q_limited (units pinned at a reactive limit) and, "
                                                       "when a reference unit ends beyond its reactive limits (never "
                                                       "enforced there), ref_q: one row per such unit (gen, key, bus, "
                                                       "q, qmin, qmax, limit, excess_mvar); when AC did not converge, "
                                                       "history (the last iterations' worst mismatches) and try (the "
                                                       "remedies this request has not used, as the error's fix gives "
                                                       "them)")
    notes: list[str] | None = Field(None, description="AC: read before trusting the reactive limits: each reference "
                                                      "(slack) unit beyond its Qmin or Qmax, with its excess in MVAr")
    controls: dict | None = Field(None, description="AC on a case with voltage controls: converged (the loop settled), "
                                                    "rounds, ltc and shunts (device counts), ltc_moves (tap steps), "
                                                    "shunt_moves (switchings), status (devices per status: ok, limit, "
                                                    "held, hunting, outside, unsolved, out) and message; the ltc and "
                                                    "shunt tables come with full")
    tables: dict | None = Field(None, description="with full: every bus, branch and generator (and tap changer and "
                                                  "switched shunt), columnar")


# The API's precision (docs/api.md), applied when a frame is shown; frames and the cache keep full precision so that
# metrics for tune and finite differences are not quantised.
DIGITS = {"p": 1, "q": 1, "pt": 1, "loading": 1, "pd": 1, "pmax": 1, "base_flow": 1, "post_flow": 1,
          "post_loading": 1, "flow": 1, "limit": 1, "violation": 2, "vm": 4, "va": 2, "lmp": 3, "mu": 3, "ptdf": 4,
          "otdf": 4, "lodf": 4, "kv": 1}


_SUMMARY_DIGITS = {"load_mw": 1, "gen_mw": 1, "losses_mw": 1, "max_loading": 1}


def _full_precision(s, res: dict, summary: dict | None) -> None:
    """The summary's MW and loading at full precision in the frame (the API's payload rounds them), so a tune or
    `sens fd` selecting `summary.*` sees the solve, not a 0.1 MW staircase; `present_solve` rounds them as shown."""
    if not summary:
        return
    r = res.get("ac") if res.get("mode") == "ac" else res.get("dc")
    summary["load_mw"] = float(s.pd.sum())
    if r is None or (res.get("mode") == "ac" and not r.converged):
        return
    summary["gen_mw"] = float(r.pg[s.topo.gen_on].sum())
    if res.get("mode") == "ac":
        summary["losses_mw"] = float(r.losses_mw)
    if summary.get("max_loading") is not None:
        summary["max_loading"] = float(r.max_loading)


def solve_frame(s, mode: str, **kw) -> Frame:
    from ...present.results import result_payload

    if s.market is not None:
        raise AgentError("invalid_input", "a market case has no power flow to solve",
                         "use a grid case (texas2k, ieee118, ieee300, an upload)")
    method = kw.pop("method", "nr")
    saved = s.approx.ac_method
    s.approx.ac_method = method  # this solve only (the payload labels the method from it); sessions are shared
    try:
        res = s.solve(mode, method=method, **kw) if mode == "ac" else s.solve(mode, engine=kw.get("engine"))
        p = result_payload(s, res)
    finally:
        s.approx.ac_method = saved
    _full_precision(s, res, p.get("summary"))
    bus, branch, gen = bus_table(s), branch_table(s), gen_table(s)
    if p["converged"]:
        live = s.topo.live
        if mode == "ac":
            r = res["ac"]
            branch["p"], branch["q"] = r.sf.real.copy(), r.sf.imag.copy()
            branch["pt"] = r.st.real.copy()
            branch["loading"] = r.loading.copy()
            bus["vm"], bus["va"] = r.vm.copy(), r.va.copy()
            gen["p"], gen["q"] = r.pg.copy(), r.qg.copy()
        else:
            r = res["dc"]
            branch["p"], branch["loading"] = r.pf.copy(), r.loading.copy()
            bus["va"] = np.rad2deg(r.theta)
            gen["p"] = r.pg.copy()
        bus["live"] = live.astype(bool)
    sc = {"mode": mode, "converged": bool(p["converged"]), "summary": p["summary"],
          "diagnostics": {k: v for k, v in p.get("diagnostics", {}).items() if k != "history"},
          "_prov": {**case_provenance(s), "engine": engine_provenance(res["engine"])}, "_digits": DIGITS}
    if mode == "ac" and not p["converged"]:
        sc["diagnostics"]["history"] = p["diagnostics"].get("history", [])[-5:]
        # what the case itself says about AC (a reconstruction's "AC does not converge on it yet"): the hint quotes it
        said = [c for c in s.case.meta.get("caveats") or [] if isinstance(c, str) and re.search(r"\bAC\b", c)]
        if said:
            sc["ac_caveats"] = said
    if p.get("notes"):  # AC: a reference unit beyond its reactive limits (diagnostics.ref_q)
        sc["notes"] = list(p["notes"])
    tables = {"bus": bus, "branch": branch, "gen": gen}
    if res.get("controls") is not None:  # a case with voltage controls, solved with them acting
        sc["controls"] = p["controls"]
        tables.update(res["controls"].tables(s.case.bus_ids))
    f = Frame(sc, tables)
    if p["converged"]:  # labels of the rows present_solve ranks first: by loading, or by flow on an unrated case
        lo = np.asarray(branch["loading"], dtype=float)
        rank = np.nan_to_num(lo, nan=-1) if np.isfinite(lo).any() else np.abs(np.nan_to_num(branch["p"]))
        sc["_labels"] = _labels(s, np.argsort(-rank)[:200])
    return f


def diverged_tries(inp) -> list[str]:
    """What to try after an AC solve that did not converge, from what was asked: only the remedies not already in use
    (no `--flat` for a flat start, no "fewer edits" without edits), and last a DC solve, which always converges."""
    q = bool(getattr(inp, "enforce_q_limits", False))
    edited = bool(getattr(inp, "edits", None) or getattr(inp, "edits_file", None))
    return (["--no-enforce-q-limits"] * q + ["--flat"] * (not getattr(inp, "flat", False)) + ["fewer edits"] * edited
            + [f"`{brand.COMMAND} dc`"])


def or_list(xs: list[str]) -> str:
    return f"{', '.join(xs[:-1])}, or {xs[-1]}" if len(xs) > 1 else xs[0]


def _grew(history: list) -> tuple[float, float] | None:
    """(first, last) of the worst mismatch over the iterations kept, when it grew: the solve was diverging, not slow."""
    worst = [max(abs(h.get("p") or 0.0), abs(h.get("q") or 0.0)) for h in history or [] if isinstance(h, dict)]
    return (worst[0], worst[-1]) if len(worst) > 1 and worst[-1] > worst[0] else None


def _diverged_hint(sc: dict, inp) -> str:
    """An AC solve that did not converge, worded from what was asked: the solver's own message, whether the mismatch
    grew over its last iterations (an iteration limit reached while diverging), whether reactive limits were on, what
    the case itself says about AC (its caveats that name it), and only the remedies not already in use."""
    diag = sc.get("diagnostics") or {}
    why = diag.get("message") or "no solution found"
    grew = _grew(diag.get("history"))
    if grew:
        why += f"; the mismatch was growing over its last iterations (from {grew[0]:.3g} to {grew[1]:.3g}), not shrinking"
    q = bool(getattr(inp, "enforce_q_limits", False))
    edited = bool(getattr(inp, "edits", None) or getattr(inp, "edits_file", None))
    what = "the case as edited" if edited else "the case"
    said = sc.get("ac_caveats") or []
    case = f"; the case itself says: {'; '.join(said)}" if said else ""
    return (f"AC solve failed with reactive limits {'on' if q else 'off'} ({why}): {what} may have no AC solution"
            f"{case} (try {or_list(diverged_tries(inp))})")


def present_solve(frame: Frame, inp) -> dict:
    sc = frame.scalars
    summary = {k: (round(v, _SUMMARY_DIGITS[k]) if k in _SUMMARY_DIGITS and isinstance(v, float) else v)
               for k, v in sc["summary"].items()}  # shown at the API's precision; the frame keeps the solve's
    out = {"mode": sc["mode"], "converged": sc["converged"], "summary": summary}
    if not sc["converged"]:
        # `try`: the remedies not already in use, as the error's `fix` gives them (cli._verdict)
        out["diagnostics"] = {**(sc.get("diagnostics") or {}), "try": diverged_tries(inp)}
        out["hint"] = _diverged_hint(sc, inp)
        return out
    cols = ["branch", "label", "from", "to", "ckt", "kv", "p", "loading", "rating"]
    rated = np.isfinite(np.asarray(frame.tables["branch"]["loading"], dtype=float)).any()
    # an unrated case (IEEE 118) ranks by flow instead
    out["top_loaded"] = top_rows(frame, "branch", "loading" if rated else "p", inp.limit, by_abs=not rated, cols=cols,
                                 then="p" if rated else None)
    lo = np.asarray(frame.tables["branch"]["loading"], dtype=float)
    over = np.flatnonzero(np.nan_to_num(lo) > 100.0 + 1e-9)
    out["overloads"] = {"count": int(len(over)), "worst": out["top_loaded"][: min(len(over), inp.limit)]}
    if sc["mode"] == "ac":
        bt = frame.tables["bus"]
        vm = np.asarray(bt["vm"], dtype=float)
        live = np.asarray(bt.get("live", np.ones(len(vm), bool)), dtype=bool)
        vm = np.round(np.where(live, vm, np.nan), 4)
        vcols = ["bus", "name", "kv", "vm", "va"]
        out["voltage"] = {"min": frame.rows("bus", np.argsort(np.nan_to_num(vm, nan=9), kind="stable")[: min(5, inp.limit)], vcols),
                          "max": frame.rows("bus", np.argsort(-np.nan_to_num(vm, nan=-9), kind="stable")[: min(5, inp.limit)], vcols)}
        out["diagnostics"] = sc.get("diagnostics")
        if sc.get("notes"):
            out["notes"] = list(sc["notes"])
        if "controls" in sc:
            out["controls"] = sc["controls"]
    if inp.full:
        out["tables"] = frame.columnar()
    return out


def run_dc(inp: DCIn, ctx) -> Frame:
    return solve_frame(ctx.session, "dc", engine=inp.engine)


def run_ac(inp: ACIn, ctx) -> Frame:
    f = solve_frame(ctx.session, "ac", method=inp.method, flat=inp.flat, enforce_q_limits=inp.enforce_q_limits,
                    engine=inp.engine, controls=inp.controls)
    return f


register(Op("dc", "DC power flow: flows, loadings and the most loaded branches", DCIn, run_dc, present_solve, SolveOut,
            targeted=True, cacheable=True, hash_inputs=engine_hash("dc"),
            examples=["chatlmp dc --case texas2k",
                      "chatlmp dc --case texas2k --engine pypsa",
                      "chatlmp dc --case ieee118 --edit \"branch_status branch=7 on=false\" --limit 5",
                      "chatlmp dc --case ieee118 --edit \"remove branch=3\" --edit \"branch_status branch=8-9-1 "
                      "on=false\"   # a row's key (or its branch) fed back",
                      "chatlmp dc --case texas2k --format parquet --out dc-tables"],
            next=NEXT_SOLVE))
register(Op("ac", "AC power flow (Newton-Raphson with reactive limits): flows, voltages, losses", ACIn, run_ac,
            present_solve, SolveOut, targeted=True, cacheable=True, hash_inputs=engine_hash("ac"),
            examples=["chatlmp ac --case texas2k",
                      "chatlmp ac --case texas2k --engine pypsa --no-enforce-q-limits",
                      "chatlmp ac --case texas2k --edit \"load_scale area=7 factor=1.1\" --format table",
                      "chatlmp ac --case upload-<id> --full  # a PSS/E import: what its taps and shunts did",
                      "chatlmp ac --case upload-<id> --no-controls  # taps and shunts at the file's positions"],
            next=NEXT_SOLVE))


# ---- opf -------------------------------------------------------------------------------------------------
class OPFIn(NetworkInput):
    engine: Literal["pypsa", "kernel"] | None = ENGINE_FIELD
    segments: int = Field(PWL_SEGMENTS, ge=1, le=50, description="pieces per unit's offer curve (a quadratic cost as "
                                                                 "that many pieces, each at its midpoint's marginal "
                                                                 "cost): more approach the quadratic-cost answer")


class OPFOut(Output):
    status: str = Field(description="the solver's status; an optimum that relaxed branch limits at their penalty "
                                     "says how many (\"Optimal (154 limits relaxed at penalty)\"): the prices then "
                                     "carry that penalty, not only offer prices")
    solver_status: str = Field(description="the solver's own status (\"Optimal\"), the field to test")
    lambda_: float = Field(alias="lambda", description="reference-bus price, $/MWh")
    summary: dict = Field(description="cost_per_h (the LP's objective: no-load cost left out, that is no_load_per_h), "
                                      "segments, and `note`, what both mean for the prices; relaxed_limits, the branch "
                                      "limits relaxed at the penalty, and relaxed_mw, the MW over them in total")
    binding: list[dict] = Field(description="binding constraints by shadow price ($/MWh per MW)" + ROWS)
    lmp: dict = Field(description="highest and lowest bus LMPs")
    tables: dict | None = None


def run_opf(inp: OPFIn, ctx) -> Frame:
    from ...present.results import opf_payload

    s = ctx.session
    if s.market is not None:
        raise AgentError("invalid_input", "a market case has no network to dispatch", "use a grid case")
    r = s.opf(engine=inp.engine, segments=inp.segments)
    p = opf_payload(s, r)
    bus, branch, gen = bus_table(s), branch_table(s), gen_table(s)
    bus["lmp"] = r.lmp.copy()
    branch["p"], branch["loading"], branch["mu"] = r.pf.copy(), r.loading.copy(), r.mu * r.mu_dir
    gen["p"] = r.pg.copy()
    b = p["binding"]
    binding = {"branch": np.array([x["branch"] for x in b], dtype=np.int64),
               "mu": np.array([x["mu"] for x in b], dtype=float), "dir": np.array([x["dir"] for x in b], dtype=np.int64),
               "flow": np.array([x["flow"] for x in b], dtype=float), "limit": np.array([x["limit"] for x in b], dtype=float),
               "violation": np.array([x["violation"] for x in b], dtype=float), "kv": np.array([x["kv"] for x in b], dtype=float)}
    sc = {"status": p["status"], "solver_status": p["solver_status"], "lambda": float(r.lam),
          "objective": float(r.objective), "summary": p["summary"],
          "_prov": {**case_provenance(s), "engine": engine_provenance(r.engine)},
          "_labels": {str(x["branch"]): x["label"] for x in b[:500]}, "_digits": DIGITS}
    lo = np.nan_to_num(branch["loading"], nan=-1)
    sc["_labels"].update(_labels(s, np.argsort(-lo)[:100]))
    return Frame(sc, {"bus": bus, "branch": branch, "gen": gen, "binding": binding})


def present_opf(frame: Frame, inp) -> dict:
    sc = frame.scalars
    rows = frame.rows("binding", range(min(inp.limit, frame.size("binding"))))
    for r in rows:
        r["label"] = branch_label(frame, r)
    lmp = np.round(np.asarray(frame.tables["bus"]["lmp"], dtype=float), 3)
    cols = ["bus", "name", "area", "zone", "kv", "lmp"]
    n = min(inp.limit, 10)
    out = {"status": sc["status"], "solver_status": sc.get("solver_status", sc["status"]),
           "lambda": round(sc["lambda"], 3), "summary": sc["summary"], "binding": rows,
           "lmp": {"highest": frame.rows("bus", np.argsort(-np.nan_to_num(lmp, nan=-1e9), kind="stable")[:n], cols),
                   "lowest": frame.rows("bus", np.argsort(np.nan_to_num(lmp, nan=1e9), kind="stable")[:n], cols)}}
    if inp.full:
        out["tables"] = frame.columnar()
    return out


register(Op("opf", "DC optimal power flow: λ, LMPs, binding constraints and shadow prices", OPFIn, run_opf, present_opf,
            OPFOut, targeted=True, cacheable=True, hash_inputs=engine_hash("opf"),
            examples=["chatlmp opf --case texas2k", "chatlmp opf --case texas2k --engine pypsa",
                      "chatlmp opf --case texas2k --edit \"renewables fraction=0.95\""],
            next=["chatlmp sens dlmp --case <id> --at area:<n>  (what load costs where, from the duals)",
                  "chatlmp sweep run <spec.yaml>  with command: opf"]))


# ---- n1 --------------------------------------------------------------------------------------------------
class N1In(NetworkInput):
    ac_top_k: int | None = Field(None, ge=0, description="AC-confirm only the worst K DC outages (a labelled fast "
                                                         "screen); omit for full AC N-1, 0 for DC only")
    source: Literal["n1", "imported"] = Field("n1", description="every branch, or the case's imported .con list")
    monitored: bool = Field(True, description="apply the case's imported monitored set (.mon) when it has one")
    wait_s: float | None = Field(None, ge=0, description="MCP and --wait: return the job handle after this long")


class N1Out(Output):
    mode: str
    screened: int
    ac_confirmed: int
    with_violations: int = Field(description="outages that add a violation or worsen a base-case one (see "
                                             "`violations_note`); "
                                             "an unsolvable outage always counts")
    with_new_violations: int = Field(description="outages with a violation at an element within its limits in the "
                                                 "base case")
    with_any_violations: int = Field(description="outages with any violation, counting those that only repeat the "
                                                 "base case's")
    base_violations: int = Field(description="violations the base case already has (overloads, buses outside their "
                                             "voltage limits, interfaces over their rating; by kind in "
                                             "`base_violations_by_kind`)")
    base_violations_by_kind: dict
    violations_note: str = Field(description="how violations already in the base case are counted")
    diverged: int
    worst: list[dict] = Field(description="the worst outages first, at most 200 whatever `limit`" + ROWS +
                              "; AC-solved outages come first, then the DC-only rest, each ranked by severity with "
                              "the load they cut off counted in it (1 MW of `lost_mw` as 1 point of overload), then by "
                              "that load, then by the generation they cut off (`lost_gen_mw`), then by DC loading. "
                              "Severity (`ac.severity`; the DC screen's on DC-only rows) is the total overload excess, "
                              "not the peak: the sum over overloaded branches of loading minus 100 (% of rating), so "
                              "two branches at 115% (30) outrank one at 125% (25), plus any interface's excess and "
                              "1000 points per pu of voltage outside its limits (AC); an "
                              "outage whose AC solve diverges (`ac.converged` false) gets severity 1e6, so diverged "
                              "outages rank first, among themselves by load cut off, then generation, then DC "
                              "loading; "
                              "`branches`/`gens` are case rows with `branch_keys`/`gen_keys` beside them; "
                              "`not_simulated` counts the actions of an imported contingency that were left out "
                              "(load changes, ...)")
    controls: dict | None = Field(None, description="a case with voltage controls: every outage holds the base AC "
                                                    "solve's tap and shunt positions (held_at_base), with that solve's "
                                                    "ltc_moves, shunt_moves and converged (docs/voltage-controls.md)")
    notes: list[str] | None = Field(None, description="when no branch has a thermal rating, so no outage can "
                                                      "overload one")


def run_n1(inp: N1In, ctx) -> Frame:
    import threading

    from ...present.screening import ctg_payload

    s = ctx.session
    if s.market is not None:
        raise AgentError("invalid_input", "a market case has no network for N-1", "use a grid case")
    try:
        job = s._n1_job(inp.ac_top_k, inp.source, inp.monitored)
    except ValueError as e:
        raise AgentError("invalid_input", str(e)) from None
    stop = threading.Event()

    def watch():
        while not stop.wait(0.3):
            if ctx.cancelled():
                job.cancel()
                return

    if ctx.cancelled():  # cancelled before it started (a sweep scenario a worker had picked up): the screen only
        job.cancel()
    threading.Thread(target=watch, daemon=True).start()
    try:
        job.run(parallel=ctx.parallel, progress=ctx.progress)
    finally:
        stop.set()
    out = job.result()
    out["base"] = job.base
    n = len(out["outages"])
    p = ctg_payload(s, out, n)
    items = p.pop("items")
    ids = Ids.of(s)
    for it in items:  # the payload's voltage rows name a bus by position: here by external number and name
        if it["ac"] is not None:
            it["ac"]["voltage"] = [{"bus": int(s.case.bus[v["bus"], 0]), "key": str(ids.bus_key[v["bus"]]),
                                    **{k: x for k, x in v.items() if k != "bus"}} for v in it["ac"]["voltage"]]

    def g(it, *path):
        for k in path:
            it = None if it is None else it.get(k)
        return it

    tab = {"rank": np.array([i["rank"] for i in items], dtype=np.int64),
           "branch": np.array([i["branch"] for i in items], dtype=np.int64),
           "label": np.array([i["label"] for i in items], dtype=str),
           "kv": _f([i["kv"] for i in items]), "radial": np.array([bool(i["radial"]) for i in items]),
           "islanded": np.array([i["islanded"] for i in items], dtype=np.int64),
           "lost_mw": _f([i["lost_mw"] for i in items]), "lost_gen_mw": _f([i["lost_gen_mw"] for i in items]),
           "dc_max_loading": _f([g(i, "dc", "max_loading") for i in items]),
           "ac_solved": np.array([i["ac"] is not None for i in items]),
           "ac_converged": np.array([bool(g(i, "ac", "converged")) for i in items]),
           "ac_max_loading": _f([g(i, "ac", "max_loading") for i in items]),
           "ac_vmin": _f([g(i, "ac", "vmin") for i in items]),
           "overloads": np.array([len(g(i, "ac", "overloads") or g(i, "dc", "overloads") or []) for i in items], dtype=np.int64),
           "voltage_violations": np.array([len(g(i, "ac", "voltage") or []) for i in items], dtype=np.int64),
           "severity": _f([g(i, "ac", "severity") for i in items]),
           "new": np.array([bool(g(i, "ac", "new")) if i["ac"] is not None else False for i in items]),
           # adds a violation to the base case, or worsens one (an unsolvable outage always does)
           "added": np.array([(not i["ac"]["converged"]) or bool(i["ac"]["new"] or i["ac"]["worsened"])
                              if i["ac"] is not None else bool(i["dc"]["new"] or i["dc"]["worsened"]) for i in items]),
           "not_simulated": np.array([len(i["not_simulated"]) for i in items], dtype=np.int64)}
    state = job.state
    sc = {"mode": job.mode, "state": state, "partial": state != "done", **{k: v for k, v in p.items() if k != "version"},
          "worst": items[:200], "_prov": case_provenance(s)}
    held = getattr(job, "controls", None)
    if held is not None:
        sm = held.summary()
        sc["controls"] = {"held_at_base": True, **{k: sm[k] for k in ("ltc_moves", "shunt_moves", "converged")}}
    return Frame(sc, {"outage": tab})


def present_n1(frame: Frame, inp) -> dict:
    sc = dict(frame.scalars)
    worst = sc.pop("worst", [])[: inp.limit]
    out = {k: v for k, v in sc.items() if not k.startswith("_")}
    out["worst"] = worst
    if inp.full:
        out["tables"] = frame.columnar()
    return out


register(Op("n1", "N-1 contingency analysis: full AC over every outage (DC LODF screen first), run as a job", N1In,
            run_n1, present_n1, N1Out, targeted=True, cacheable=True, long=True, job_prefix="n1",
            examples=["chatlmp n1 --case texas2k", "chatlmp n1 --case texas2k --detach",
                      "chatlmp n1 --case texas2k --ac-top-k 25   # the labelled fast screen"],
            next=["chatlmp jobs status <job>",
                  "chatlmp jobs results <job> --limit 50  (worst first by severity: the summed % over rating of "
                  "every overloaded branch, plus MW of load cut off; an outage whose AC solve diverges scores 1e6, "
                  "so diverged outages rank first: `ac.converged` false)"]))


# ---- ptdf / transfer ----------------------------------------------------------------------------------------
class PTDFIn(NetworkInput):
    source: Group
    sink: Group
    basis: Literal["gen", "load"] = Field("gen", description="areas and zones: inject over units by capacity, or loads")


class PTDFOut(Output):
    source: dict
    sink: dict
    top: list[dict] = Field(description="the branches with the largest |PTDF|" + ROWS)
    limit: dict = Field(description="first-limit transfer capability on the DC base case (MW) and the element")
    max_abs: float


def check_groups(case, *groups) -> None:
    """A transfer endpoint names buses, an area or a zone of this case: an unknown one is `not_found`, with the
    command that lists what exists (never the engine's bare KeyError)."""
    from ...model.case import BUS_AREA, ZONE

    for g in groups:
        if g.kind in ("bus", "buses"):
            ids = g.id if isinstance(g.id, list) else [g.id]
            known = set(case.bus_ids.tolist())
            missing = [i for i in ids if str(i).lstrip("-").isdigit() and int(i) not in known]
            if missing or not all(str(i).lstrip("-").isdigit() for i in ids):
                bad = missing[0] if missing else next(i for i in ids if not str(i).lstrip("-").isdigit())
                raise AgentError("not_found", f"no bus {bad} in {case.id} (a bus is its external number)",
                                 f"list them with `chatlmp cases show {case.id} --elements bus --query {bad}`")
        elif g.kind in ("area", "zone"):
            col, names = (BUS_AREA, case.area_names) if g.kind == "area" else (ZONE, case.zone_names)
            have = sorted({int(x) for x in case.bus[:, col]})
            if not str(g.id).lstrip("-").isdigit() or int(g.id) not in have:
                # a name only where it says more than the number (Texas2k's zone 1 is named "1")
                shown = ", ".join(f"{i} {names[i]}" if str(names.get(i, "")).strip() not in ("", str(i)) else str(i)
                                  for i in have[:40])
                raise AgentError("not_found", f"no {g.kind} {g.id} in {case.id}", f"{g.kind}s: {shown}")


def run_ptdf(inp: PTDFIn, ctx) -> Frame:
    from ...present.screening import ptdf_payload

    s = ctx.session
    if s.market is not None:
        raise AgentError("invalid_input", "a market case has no network for transfer factors",
                         "use a grid case")
    check_groups(s.case, inp.source, inp.sink)
    try:
        r = ptdf_payload(s, inp.source.model_dump(), inp.sink.model_dump(), inp.basis)
    except Exception as e:  # the shared payload (the Transfer tool's): a bad endpoint
        raise AgentError("invalid_input", str(e)) from None
    branch = branch_table(s)
    branch["ptdf"] = s.ptdf(inp.source.model_dump(), inp.sink.model_dump(), inp.basis)["ptdf"]
    branch["base_flow"] = s.solver().solve(s.state.pg, s.pd).pf
    sc = {"source": r["source"], "sink": r["sink"], "limit": r["limit"], "max_abs": r["max_abs"],
          "threshold": r["threshold"], "_prov": case_provenance(s), "_digits": DIGITS,
          "_labels": _labels(s, np.argsort(-np.abs(np.nan_to_num(branch["ptdf"])))[:200])}
    sc["source"].pop("weights", None)
    sc["sink"].pop("weights", None)
    for side in ("source", "sink"):
        b = sc[side].pop("buses")
        sc[side]["n_buses"] = len(b)
    return Frame(sc, {"branch": branch})


def present_ptdf(frame: Frame, inp) -> dict:
    sc = frame.scalars
    out = {"source": sc["source"], "sink": sc["sink"], "limit": sc["limit"], "max_abs": sc["max_abs"],
           "top": top_rows(frame, "branch", "ptdf", inp.limit, by_abs=True,
                           cols=["branch", "label", "from", "to", "ckt", "kv", "ptdf", "base_flow", "rating"])}
    if inp.full:
        out["tables"] = frame.columnar()
    return out


register(Op("ptdf", "Power transfer distribution factors for a source→sink transfer, and its first-limit capability",
            PTDFIn, run_ptdf, present_ptdf, PTDFOut, targeted=True, cacheable=True, aliases=["transfer"],
            examples=['chatlmp ptdf --case texas2k --source area:7 --sink area:4',
                      'chatlmp ptdf --case ieee118 --source bus:10 --sink bus:80 --limit 5'],
            next=["chatlmp otdf --case <id> --source ... --sink ... --outage <branch>  (the same transfer after an "
                  "outage)"]))


# ---- lodf / otdf ------------------------------------------------------------------------------------------
Outage = BranchRef | list[BranchRef]
OUTAGE_HELP = ("the outaged branch, or several (a multi-element outage): row index, name or from-to[-ckt]; repeat --outage "
               "for each")


def _branch(s, ref) -> int:
    try:
        return s.branch_index(ref)
    except (KeyError, IndexError) as e:
        raise AgentError("not_found", str(e.args[0] if e.args else e)) from None
    except ValueError as e:
        raise AgentError("invalid_input", str(e)) from None


def _outage_set(s, ref) -> list[int]:
    refs = ref if isinstance(ref, list) else [ref]
    if not refs:
        raise AgentError("invalid_input", "no outaged branch given", "give --outage <branch> (repeat it for several)")
    C = sorted({_branch(s, r) for r in refs})
    off = [k for k in C if not s.state.branch_on[k]]
    if off:
        raise AgentError("invalid_input", f"branch {off[0]} is already open", "pick in-service branches")
    return C


def outage_factors(s, C: list[int]):
    """(LODF columns nl×|C|, islanding?, DC base flows, exact DC post-outage flows) for an outage set.

    Multi-element LODF by the Woodbury identity on the outage columns only, LODF = Φ[:, C] (I − Φ[C, C])⁻¹, as in
    engine/sensitivity_service.py but without the dense PTDF rows of every monitored branch (15k × 8.6k at
    15,000 branches and 8,600 buses). An islanding set leaves LODF undefined (NaN); its post-outage flows are
    a re-solve of the post-outage topology."""
    from ...engine.contingency import post_outage_flows
    from ...engine.dcpf import DCSolver
    from ...engine.network import topology
    from ...engine.sensitivity import branch_ptdf_matrix
    from ...engine.sensitivity_service import SINGULAR_TOL

    solver = s.solver()
    dc = solver.solve(s.state.pg, s.pd)
    if len(C) == 1:
        r = s.lodf(C[0])
        post, _, _ = post_outage_flows(solver, dc.pf, np.array(C))
        return r["lodf"][:, None], bool(r["radial"]), dc.pf, post[:, 0]
    ks = np.array(C)
    Phi = branch_ptdf_matrix(solver, ks)
    A = np.eye(len(C)) - Phi[ks]
    if np.linalg.svd(A, compute_uv=False)[-1] < SINGULAR_TOL:
        on = s.state.branch_on.copy()
        on[ks] = False
        post = DCSolver(s.case, topology(s.case, on, s.state.gen_on)).solve(s.state.pg, s.pd).pf
        return np.full((s.case.nl, len(C)), np.nan), True, dc.pf, post
    L = np.linalg.solve(A.T, Phi.T).T
    L[ks] = -np.eye(len(C))
    post = dc.pf + L @ dc.pf[ks]
    post[ks] = 0.0
    return L, False, dc.pf, post


def _outage_view(s, C, base) -> dict:
    if len(C) == 1:
        return {"branch": C[0], "label": s.case.branch_label(C[0]), "flow": round(float(base[C[0]]), 1)}
    return {"branches": C, "labels": [s.case.branch_label(k) for k in C], "flows": [round(float(base[k]), 1) for k in C]}


class LODFIn(NetworkInput):
    outage: Outage = Field(description=OUTAGE_HELP)


class LODFOut(Output):
    outage: dict
    radial: bool = Field(description="the outage islands buses: the LODF is undefined (null, −1 on the outage), the "
                                     "post flows are re-solved and `top` is ranked by how much each flow moves")
    top: list[dict] = Field(description="the branches the outage moves most" + ROWS + "; several outages: a "
                                        "`lodf_<key>` column each")


def run_lodf(inp: LODFIn, ctx) -> Frame:
    s = ctx.session
    if s.market is not None:
        raise AgentError("invalid_input", "a market case has no network for outage factors", "use a grid case")
    C = _outage_set(s, inp.outage)
    L, radial, base, post = outage_factors(s, C)
    branch = branch_table(s)
    if len(C) == 1 and radial:  # undefined: rank by the re-solved post-outage flows, as for several outages
        branch["lodf"] = np.where(np.arange(s.case.nl) == C[0], -1.0, np.nan)
        rank = np.abs(post - base)
        rank[C] = 0
    elif len(C) == 1:
        branch["lodf"] = L[:, 0]
        rank = np.where(np.arange(s.case.nl) == C[0], 0, np.abs(L[:, 0]))
    else:
        ids = Ids.of(s)
        for j, k in enumerate(C):  # a column per outaged branch, by name (positions move under a removal)
            branch[f"lodf_{ids.key('branch', k)}"] = L[:, j]
        rank = np.abs(post - base)
        rank[C] = 0
    branch["base_flow"], branch["post_flow"], branch["delta"] = base, post, post - base
    with np.errstate(divide="ignore", invalid="ignore"):
        branch["post_loading"] = np.where(branch["rating"] > 0, np.abs(post) / branch["rating"] * 100, np.nan)
    sc = {"outage": _outage_view(s, C, base), "radial": radial, "_prov": case_provenance(s), "_digits": DIGITS,
          "_labels": _labels(s, np.argsort(-np.nan_to_num(rank))[:200])}
    return Frame(sc, {"branch": branch})


def present_lodf(frame: Frame, inp) -> dict:
    sc = frame.scalars
    C = sc["outage"].get("branch_keys") or [sc["outage"]["key"]]
    single = len(C) == 1
    cols = ["branch", "key", "label", "from", "to", "ckt"] + (["lodf"] if single else [f"lodf_{k}" for k in C]) + \
        ["base_flow", "post_flow", "post_loading"]
    by = "lodf" if single and not sc["radial"] else "delta"
    rows = top_rows(frame, "branch", by, inp.limit + len(C), by_abs=True, cols=cols)
    out = {"outage": sc["outage"], "radial": sc["radial"], "top": [r for r in rows if r["key"] not in C][: inp.limit]}
    if inp.full:
        out["tables"] = frame.columnar()
    return out


register(Op("lodf", "Line outage distribution factors for one outage or a multi-element outage, with exact DC "
            "post-outage flows", LODFIn, run_lodf, present_lodf, LODFOut, targeted=True, cacheable=True,
            examples=["chatlmp lodf --case texas2k --outage 1834", "chatlmp lodf --case ieee118 --outage 8-30-1",
                      "chatlmp lodf --case texas2k --outage 2944 --outage 2945   # a double-circuit outage"],
            next=["chatlmp otdf --case <id> --outage <branch> --source ... --sink ...", "chatlmp n1 --case <id>"]))


class OTDFIn(PTDFIn):
    outage: Outage = Field(description=OUTAGE_HELP)


class OTDFOut(Output):
    outage: dict
    source: dict
    sink: dict
    top: list[dict] = Field(description="the branches with the largest |OTDF|" + ROWS)
    limit: dict = Field(description="first-limit transfer capability after the outage (DC)")


def run_otdf(inp: OTDFIn, ctx) -> Frame:
    from ...engine.sensitivity import check_transfer, make_group, transfer_ptdf

    s = ctx.session
    if s.market is not None:
        raise AgentError("invalid_input", "a market case has no network for outage factors", "use a grid case")
    C = _outage_set(s, inp.outage)
    check_groups(s.case, inp.source, inp.sink)
    try:
        src = make_group(s.case, s.state.gen_on, inp.source.kind, inp.source.id, inp.basis)
        snk = make_group(s.case, s.state.gen_on, inp.sink.kind, inp.sink.id, inp.basis)
        check_transfer(s.case, s.topo, src, snk)
    except (KeyError, ValueError) as e:
        raise AgentError("invalid_input", str(e.args[0] if e.args else e)) from None
    ptdf = transfer_ptdf(s.solver(), src, snk)
    L, radial, base, post = outage_factors(s, C)
    if radial:
        keys = ", ".join(str(Ids.of(s).key("branch", k)) for k in C)  # by name, as the user gives an outage
        raise AgentError("invalid_input", f"the outage of {keys} islands part of the network: OTDF is undefined",
                         "pick a non-islanding outage (`chatlmp lodf` reports `radial`)")
    otdf = ptdf + L @ ptdf[C]
    otdf[C] = 0.0
    branch = branch_table(s)
    rate = branch["rating"]
    branch["ptdf"], branch["otdf"] = ptdf, otdf
    branch["post_flow"] = post
    with np.errstate(divide="ignore", invalid="ignore"):
        lim = np.where(otdf > 1e-4, (rate - post) / otdf, np.where(otdf < -1e-4, (-rate - post) / otdf, np.inf))
    on = s.state.branch_on.copy()
    on[C] = False
    lim[(rate <= 0) | ~on | (np.abs(post) > rate)] = np.inf
    j = int(np.argmin(lim))
    j = j if np.isfinite(lim[j]) else None  # nothing limits the transfer (an unrated case): no limiting branch
    out = _outage_view(s, C, base)
    out.pop("flow", None)
    out.pop("flows", None)
    sc = {"outage": out,
          "source": {"kind": src.kind, "id": src.id, "label": src.label},
          "sink": {"kind": snk.kind, "id": snk.id, "label": snk.label},
          "limit": {"mw": None if j is None else round(float(lim[j]), 1), "branch": j,
                    "label": None if j is None else s.case.branch_label(j),
                    "skipped_overloaded": int(np.sum((rate > 0) & on & (np.abs(post) > rate)))},
          "_prov": case_provenance(s), "_digits": DIGITS, "_labels": _labels(s, np.argsort(-np.abs(otdf))[:200])}
    return Frame(sc, {"branch": branch})


def present_otdf(frame: Frame, inp) -> dict:
    sc = frame.scalars
    out = {k: sc[k] for k in ("outage", "source", "sink", "limit")}
    out["top"] = top_rows(frame, "branch", "otdf", inp.limit, by_abs=True,
                          cols=["branch", "label", "from", "to", "ckt", "ptdf", "otdf", "post_flow", "rating"])
    if inp.full:
        out["tables"] = frame.columnar()
    return out


register(Op("otdf", "Outage transfer distribution factors: a transfer's PTDF after one outage or a multi-element "
            "outage, and its capability", OTDFIn, run_otdf, present_otdf, OTDFOut, targeted=True, cacheable=True,
            examples=["chatlmp otdf --case texas2k --source area:7 --sink area:4 --outage 1834",
                      "chatlmp otdf --case texas2k --source area:7 --sink area:8 --outage 2944 --outage 2945"],
            next=["chatlmp tune run <spec.yaml>  (root-find the transfer that first overloads a line, with AC)"]))
