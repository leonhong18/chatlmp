"""scopf: security-constrained dispatch with reserves (engine/scopf.py), the OPF tool's security-constrained mode.

The inputs are `ScopfOptions` (the same model as the API body, so the CLI flags, the MCP tool schema and
POST .../scopf agree) and `engine`: the LP is the kernel's own (`kernel`) or PyPSA's LOPF grown by constraint
generation (`pypsa`, pypsa_model/scopf.py); omitted, the session default (`approx.engine_scopf`, the kernel). The frame
holds every bus price with its energy and congestion terms, every unit's dispatch and AS awards, and every binding
(element, contingency) pair, so sweeps can select any of them.
"""
from __future__ import annotations

from typing import Literal

import numpy as np
from pydantic import Field

from ...engine.opf import OPFError
from ...engine.reserves import PRODUCTS
from ...engine.scopf import ScopfOptions, result_payload
from ...model.case import RATE_A
from ..errors import AgentError
from ..frame import Frame
from ..identity import Ids
from ..ops import NetworkInput, Op, Output, case_provenance, register
from .network import DIGITS, branch_table, bus_table, engine_hash, engine_provenance, gen_table


class ScopfIn(NetworkInput, ScopfOptions):
    engine: Literal["pypsa", "kernel"] | None = Field(
        None, description="whose LP: kernel (the default: Chat LMP's own LP on the case Network's array view) or "
                          "pypsa (PyPSA's LOPF on the Network itself, grown by constraint generation, for comparison); "
                          "the same certified optimum. Omit for the default (`chatlmp doctor` shows it; "
                          "docs/pypsa.md \"The end state\")")
    wait_s: float | None = Field(None, ge=0, description="MCP and --wait: return the job handle after this long")


class ScopfOut(Output):
    status: str = Field(description="the solver's status (Optimal, Iteration limit, Cancelled); an optimum that "
                                     "relaxed (element, contingency) limits at their penalty says how many (\"Optimal "
                                     "(3 limits relaxed at penalty)\"), and summary.relaxed_limits counts them "
                                     "whatever the status")
    solver_status: str = Field(description="the solver's own status, the field to test")
    certified: bool = Field(description="nothing outside the LP is violated: optimal for the full formulation")
    lambda_: float = Field(alias="lambda", description="energy price at the chosen reference, $/MWh")
    summary: dict
    pairs: list[dict] = Field(description="binding or violated (element, contingency) pairs, worst shadow price first")
    reserves: dict | None = Field(None, description="MCPC ($/MW), cleared and required MW per AS product")
    lmp: dict = Field(description="highest and lowest bus LMPs, with their energy and congestion terms")
    notes: list[str] | None = Field(None, description="read before trusting `certified` and the prices: pairs on "
                                                      "penalty slack (penalty-set LMPs), nothing monitored (a plain "
                                                      "OPF)")
    tables: dict | None = None


def run_scopf(inp: ScopfIn, ctx) -> Frame:
    s = ctx.session
    if s.market is not None:
        raise AgentError("invalid_input", "a market case has no network to dispatch", "use a grid case")
    opts = ScopfOptions(**{k: getattr(inp, k) for k in ScopfOptions.model_fields})

    def progress(rec):
        if ctx.progress:
            ctx.progress(rec["iteration"], opts.max_iterations)

    try:
        r = s.scopf(opts, progress=progress, cancel=ctx.cancelled, engine=inp.engine)
    except OPFError as e:
        raise AgentError("solve_failed", str(e), "check load against available capacity") from None
    except ValueError as e:
        raise AgentError("invalid_input", str(e)) from None
    d = result_payload(s.case, r, limit=100000)
    bus, branch, gen = bus_table(s), branch_table(s), gen_table(s)
    bus["lmp"], bus["energy"], bus["congestion"] = r.lmp.copy(), r.energy.copy(), r.congestion.copy()
    rate = s.case.branch[:, RATE_A]
    with np.errstate(divide="ignore", invalid="ignore"):
        branch["p"], branch["loading"] = r.flow.copy(), np.where(rate > 0, np.abs(r.flow) / rate * 100, np.nan)
    mu = np.zeros(s.case.nl)
    for p in r.pairs:
        k = int(r.mon.branch[p.element])
        if p.mu and k >= 0:
            mu[k] += p.mu
    branch["mu"] = mu
    gen["p"] = r.pg.copy()
    if r.reserves is not None:
        for q in PRODUCTS:
            gen[q.lower()] = r.reserves["awards"][q].copy()
    rows = d["pairs"]
    ids = Ids.of(s)  # the outaged elements by component name: labels repeat on twin circuits, names never do

    def names(kind, pos):
        return ",".join(ids.keys(kind, pos).tolist()) if ids is not None and len(pos) else ""

    pair = {"element": np.array([x["element"] for x in rows], dtype=str),
            "branch": np.array([-1 if x["branch"] is None else x["branch"] for x in rows], dtype=np.int64),
            "contingency": np.array([x["contingency"] for x in rows], dtype=str),
            "contingency_id": np.array([x["contingency_id"] for x in rows], dtype=np.int64),
            "outaged": np.array([names("branch", x.get("outaged_branches") or []) for x in rows], dtype=str),
            "tripped": np.array([names("gen", x.get("tripped_gens") or []) for x in rows], dtype=str),
            "shadow_price": np.array([x["shadow_price"] for x in rows], dtype=float),
            "direction": np.array([x["direction"] for x in rows], dtype=np.int64),
            "flow": np.array([x["flow"] for x in rows], dtype=float),
            "limit": np.array([x["limit"] for x in rows], dtype=float),
            "violation": np.array([x["violation"] for x in rows], dtype=float),
            "kv": np.array([np.nan if x["kv"] is None else x["kv"] for x in rows], dtype=float)}
    summary = {k: d[k] for k in ("objective", "cost_per_h", "lambda_slack", "reference", "lmp_load_weighted",
                                 "binding_pairs", "unenforced_pairs", "relaxed_limits", "relaxed_mw",
                                 "max_violation_mw", "inputs_hash", "engine", "segments", "no_load_per_h", "note")}
    summary |= {"counts": d["counts"], "timings": d["timings"]}
    sc = {"status": d["status"], "solver_status": r.status,
          "partial": r.status == "Cancelled",  # a cancelled run is never cached as the answer
          "certified": bool(r.certified), "lambda": float(r.lam), "objective": float(r.objective),
          "notes": d["notes"], "summary": summary, "reserves": d["reserves"] and {k: d["reserves"][k] for k in
                                                              ("mcpc", "cleared_mw", "requirement_mw", "demand", "cost")},
          "iterations": d["iterations"], "_prov": {**case_provenance(s), "engine": engine_provenance(r.engine)},
          "_digits": {**DIGITS, "shadow_price": 4, "energy": 3, "congestion": 3}}
    return Frame(sc, {"bus": bus, "branch": branch, "gen": gen, "pair": pair})


def present_scopf(frame: Frame, inp) -> dict:
    sc = frame.scalars
    rows = frame.rows("pair", range(min(inp.limit, frame.size("pair"))))
    lmp = np.round(np.asarray(frame.tables["bus"]["lmp"], dtype=float), 3)
    cols = ["bus", "name", "area", "zone", "kv", "lmp", "energy", "congestion"]
    n = min(inp.limit, 10)
    out = {"status": sc["status"], "solver_status": sc.get("solver_status", sc["status"]),
           "certified": sc["certified"], "lambda": round(sc["lambda"], 3),
           "summary": sc["summary"], "pairs": rows, "reserves": sc["reserves"],
           "lmp": {"highest": frame.rows("bus", np.argsort(-np.nan_to_num(lmp, nan=-1e12), kind="stable")[:n], cols),
                   "lowest": frame.rows("bus", np.argsort(np.nan_to_num(lmp, nan=1e12), kind="stable")[:n], cols)}}
    if sc.get("partial"):
        out["partial"] = True
    if sc.get("notes"):
        out["notes"] = list(sc["notes"])
    if inp.full:
        out["tables"] = frame.columnar()
    return out


register(Op("scopf", "Security-constrained DC-OPF with reserves: N-1 rows from shift factors solved on the target's "
                     "topology, λ and LMP components, binding (element, contingency) pairs, AS MCPCs; run as a job",
            ScopfIn, run_scopf, present_scopf, ScopfOut, targeted=True, cacheable=True, long=True, job_prefix="sc",
            hash_inputs=engine_hash("scopf"),
            examples=["chatlmp scopf --case texas2k --monitor-min-kv 345",
                      "chatlmp scopf --case texas2k --reserves asdc --reference load --format table",
                      "chatlmp scopf --case texas2k --monitor-min-kv 345 --engine pypsa",
                      "chatlmp scopf --case texas2k --detach"],
            next=["chatlmp jobs results <job> --limit 50",
                  "chatlmp sweep run <spec.yaml>  with command: scopf (metrics: scopf.lambda, "
                  "reserves.mcpc.RRS, bus.congestion[<bus>])"]))
