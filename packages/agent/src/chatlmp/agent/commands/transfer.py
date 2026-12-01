"""atc and hosting: transfer capability with contingencies and the hosting heatmap (docs/hosting.md).

Both are jobs (progress, cancel, resume), cached by run hash, and usable in sweeps: `atc` gives `atc.fcitc` (the
first direction) and the tables `direction` (`direction.fcitc[1]`) and `limiter`; `hosting` gives the `bus` table
(`bus.gen_mw[5001]`, `max(bus.load_mw)`) and `summary.gen_median`. Shift factors are solved from the target's
topology on every run. The frames are built from the same payloads the UI's API returns (present/transfer.py).
"""
from __future__ import annotations

from typing import Literal

import numpy as np
from pydantic import Field

from ...engine.hosting import HostingOptions
from ...engine.transfer import AtcOptions, run_atc
from ...present.transfer import Direction, atc_payload, hosting_payload, run_hosting
from ..errors import AgentError
from ..frame import Frame
from ..ops import NetworkInput, Op, Output, case_provenance, register
from ..target import Group

DIGITS = {"mw": 1, "fcitc": 1, "otdf": 4, "ptdf": 4, "tdf": 4, "p0": 1, "limit": 1, "headroom": 1, "kv": 1,
          "ac_mw": 1, "gen_mw": 1, "load_mw": 1, "gen_tdf": 4, "load_tdf": 4, "ac_gen_mw": 1, "ac_load_mw": 1}


NOTES = "when nothing is monitored (no branch has a thermal rating, or the filters leave none), so no limit could bind"


def _s(v) -> str:
    return "" if v is None else str(v)


def _f(v) -> float:
    return np.nan if v is None else float(v)


# ---- atc ---------------------------------------------------------------------------------------------------
class AtcIn(NetworkInput, AtcOptions):
    source: Group | None = Field(None, description="the selling end: bus (POI), area, zone, bus set, or system")
    sink: Group | None = Field(None, description="the buying end")
    directions: list[Direction] | None = Field(
        None, description="several directions at once, each {source, sink} or 'area:5>area:8' (repeatable)")
    reverse: bool = Field(False, description="also run each direction reversed")
    basis: Literal["gen", "load"] = Field("gen", description="areas, zones and the system: by unit capacity or load")
    wait_s: float | None = Field(None, ge=0, description="MCP and --wait: return the job handle after this long")


class AtcOut(Output):
    fcitc: float | None = Field(description="the first direction's FCITC, MW (null: nothing limits it)")
    directions: list[dict] = Field(description="per direction: FCITC, the limiter table (element, contingency, "
                                               "PTDF/OTDF, pre-transfer flow, limit, headroom, status, AC check)")
    counts: dict
    tables: dict | None = None
    notes: list[str] | None = Field(None, description=NOTES)


def _directions(inp: AtcIn) -> list[Direction]:
    dirs = list(inp.directions or [])
    if inp.source is not None or inp.sink is not None:
        if inp.source is None or inp.sink is None:
            raise AgentError("invalid_input", "give both --source and --sink", "e.g. --source area:5 --sink area:8")
        dirs.insert(0, Direction(source=inp.source.model_dump(), sink=inp.sink.model_dump()))
    if not dirs:
        raise AgentError("invalid_input", "no transfer direction", "give --source and --sink, or --directions")
    if inp.reverse:
        dirs += [Direction(source=d.sink, sink=d.source) for d in dirs]
    return dirs


def run_atc_op(inp: AtcIn, ctx) -> Frame:
    from ...engine.sensitivity import check_transfer, make_group

    s = ctx.session
    if s.market is not None:
        raise AgentError("invalid_input", "a market case has no network for transfer studies", "use a grid case")
    case, topo, solver, pg, pd, vg, qd = s.transfer_inputs()
    from .network import check_groups

    for d in _directions(inp):
        check_groups(case, d.source, d.sink)
    try:
        groups = [(make_group(case, topo.gen_on, d.source.kind, d.source.id, inp.basis),
                   make_group(case, topo.gen_on, d.sink.kind, d.sink.id, inp.basis)) for d in _directions(inp)]
        for src, snk in groups:
            check_transfer(case, topo, src, snk)
    except (KeyError, ValueError, IndexError) as e:
        raise AgentError("invalid_input", str(e.args[0] if e.args else e)) from None
    opts = AtcOptions(**{k: getattr(inp, k) for k in AtcOptions.model_fields})
    try:
        sc, res, state = run_atc(case, topo, solver, pg, pd, groups, opts, vg, qd, parallel=ctx.parallel,
                                 progress=ctx.progress, cancel=ctx.cancelled)
    except ValueError as e:
        raise AgentError("invalid_input", str(e)) from None
    p = atc_payload(sc, res, state, opts.limiters)  # shown (rounded); the tables below keep full precision
    rows = [(i, lim) for i, r in enumerate(res) for lim in r.limiters]
    lim = {"direction": np.array([i for i, _ in rows], dtype=np.int64),
           "rank": np.array([n for i, r in enumerate(res) for n in range(1, len(r.limiters) + 1)], dtype=np.int64),
           "branch": np.array([int(sc.mon.branch[x.element]) for _, x in rows], dtype=np.int64),
           "element": np.array([sc.mon.names[x.element] for _, x in rows], dtype=str),
           "kv": np.array([sc.mon.kv[x.element] for _, x in rows], dtype=float),
           "contingency": np.array([sc.ctg_name(x.contingency) for _, x in rows], dtype=str),
           "contingency_id": np.array([x.contingency for _, x in rows], dtype=np.int64)}
    for c in ("mw", "otdf", "ptdf", "p0", "limit", "headroom"):
        lim[c] = np.array([getattr(x, c) for _, x in rows], dtype=float)
    lim["status"] = np.array(["binding" if res[i].fcitc is not None and abs(x.mw - res[i].fcitc) <= 1e-6
                              else "limiting" for i, x in rows], dtype=str)
    lim["ac_status"] = np.array([_s(x.ac and x.ac["status"]) for _, x in rows], dtype=str)
    lim["ac_mw"] = np.array([_f(x.ac and x.ac.get("mw")) for _, x in rows], dtype=float)
    ds = p["directions"]
    direc = {"direction": np.arange(len(res), dtype=np.int64),
             "source": np.array([r.source.label for r in res], dtype=str),
             "sink": np.array([r.sink.label for r in res], dtype=str),
             "fcitc": np.array([_f(r.fcitc) for r in res], dtype=float),
             "pairs": np.array([r.pairs for r in res], dtype=np.int64),
             "pre_existing": np.array([r.n_pre_existing for r in res], dtype=np.int64),
             "ac_mw": np.array([_f(r.limiters[0].ac and r.limiters[0].ac.get("mw")) if r.limiters else np.nan
                                for r in res], dtype=float)}
    sc_ = {"fcitc": res[0].fcitc, "directions": ds, "counts": p["counts"], "state": state,
           "partial": state != "done", "_prov": case_provenance(s), "_digits": DIGITS}
    if p.get("notes"):
        sc_["notes"] = p["notes"]
    return Frame(sc_, {"direction": direc, "limiter": lim})


def present_atc(frame: Frame, inp) -> dict:
    sc = frame.scalars
    dirs = []
    for d in sc["directions"]:
        dirs.append({**{k: d[k] for k in ("index", "label", "source", "sink", "fcitc", "pairs", "timings")},
                     "limiters": d["limiters"][: inp.limit],
                     "pre_existing": {"count": d["pre_existing"]["count"],
                                      "rows": d["pre_existing"]["rows"][: min(inp.limit, 5)]}})
    out = {"fcitc": None if sc["fcitc"] is None else round(sc["fcitc"], 1), "directions": dirs, "counts": sc["counts"]}
    if sc.get("notes"):
        out["notes"] = sc["notes"]
    if sc.get("partial"):
        out["state"] = sc["state"]
    if inp.full:
        out["tables"] = frame.columnar()
    return out


register(Op("atc", "Transfer capability with contingencies (FCITC) from a source to a sink (bus/POI, bus set, area, "
                   "zone, system), in one or several directions: limiter table and AC confirmation; run as a job",
            AtcIn, run_atc_op, present_atc, AtcOut, targeted=True, cacheable=True, long=True, job_prefix="atc",
            examples=["chatlmp atc --case texas2k --source area:5 --sink area:7",
                      "chatlmp atc --case texas2k --source area:5 --sink area:7 --reverse --limit 5",
                      "chatlmp atc --case texas2k --directions 'area:5>area:7' --directions 'area:6>area:7' "
                      "--monitor-min-kv 345",
                      "chatlmp atc --case texas2k --source bus:1858 --sink system:0 --contingencies none"],
            next=["chatlmp jobs results <job> --full", "chatlmp hosting --case <id>  (every bus at once)",
                  "chatlmp sweep run <spec.yaml>  with command: atc (metrics: atc.fcitc, direction.fcitc[1])"]))


# ---- hosting -----------------------------------------------------------------------------------------------
class HostingIn(NetworkInput, HostingOptions):
    wait_s: float | None = Field(None, ge=0, description="MCP and --wait: return the job handle after this long")


class HostingOut(Output):
    summary: dict = Field(description="candidates, counts, median capability and how many reach max_mw, timings")
    gen: list[dict] = Field(description="the best sites to inject (generation), with the binding limiter and AC check")
    load: list[dict] = Field(description="the best sites to withdraw (load)")
    tables: dict | None = None
    notes: list[str] | None = Field(None, description=NOTES)


def run_hosting_op(inp: HostingIn, ctx) -> Frame:
    s = ctx.session
    if s.market is not None:
        raise AgentError("invalid_input", "a market case has no network for hosting", "use a grid case")
    opts = HostingOptions(**{k: getattr(inp, k) for k in HostingOptions.model_fields})
    if opts.buses:  # an unknown bus is `not_found` with the command that finds it, as for atc's ends
        from .network import check_groups

        check_groups(s.case, Group(kind="buses", id=opts.buses))
    try:
        res = run_hosting(s.transfer_inputs(), opts, parallel=ctx.parallel, progress=ctx.progress,
                          cancel=ctx.cancelled)
    except ValueError as e:
        raise AgentError("invalid_input", str(e)) from None
    p = hosting_payload(res, 200)
    case, B = s.case, res.buses
    els, ctgs = p["elements"], p["contingencies"]
    from ...model.case import BASE_KV, BUS_AREA, ZONE

    bus = {"bus": case.bus[B, 0].astype(np.int64), "name": np.array([case.bus_names[b] for b in B], dtype=str),
           "kv": case.bus[B, BASE_KV].astype(float), "area": case.bus[B, BUS_AREA].astype(np.int64),
           "zone": case.bus[B, ZONE].astype(np.int64)}
    for side in ("gen", "load"):
        sd = getattr(res, side)
        bus[f"{side}_mw"] = sd.mw.copy()
        bus[f"{side}_capped"] = sd.capped.astype(bool)
        bus[f"{side}_branch"] = np.array([-1 if e < 0 or els[str(e)]["branch"] is None else els[str(e)]["branch"]
                                          for e in sd.element.tolist()], dtype=np.int64)
        bus[f"{side}_element"] = np.array(["" if e < 0 else els[str(e)]["element"] for e in sd.element.tolist()], dtype=str)
        bus[f"{side}_contingency"] = np.array(["" if e < 0 else ctgs[str(c)]["contingency"]
                                               for e, c in zip(sd.element.tolist(), sd.contingency.tolist())], dtype=str)
        bus[f"{side}_tdf"] = sd.tdf * (1.0 if side == "gen" else -1.0)
        ac_st = np.full(len(B), "", dtype=object)
        ac_mw = np.full(len(B), np.nan)
        for a in sd.ac:
            ac_st[a["index"]] = a["status"]
            ac_mw[a["index"]] = np.nan if a.get("mw") is None else a["mw"]
        bus[f"ac_{side}_status"] = ac_st.astype(str)
        bus[f"ac_{side}_mw"] = ac_mw
    summary = {**p["counts"], "balance": p["balance"], "max_mw": p["max_mw"], "timings": p["timings"],
               "gen_median": float(np.median(res.gen.mw)), "load_median": float(np.median(res.load.mw)),
               "gen_capped": p["gen"]["capped_count"], "load_capped": p["load"]["capped_count"]}
    sc = {"summary": summary, "top_gen": p["gen"]["top"], "top_load": p["load"]["top"], "state": res.state,
          "partial": res.state != "done", "_prov": case_provenance(s), "_digits": DIGITS}
    if p.get("notes"):
        sc["notes"] = p["notes"]
    return Frame(sc, {"bus": bus})


def present_hosting(frame: Frame, inp) -> dict:
    sc = frame.scalars
    summary = {**sc["summary"], **{k: round(sc["summary"][k], 1) for k in ("gen_median", "load_median")}}
    out = {"summary": summary, "gen": sc["top_gen"][: inp.limit], "load": sc["top_load"][: inp.limit]}
    if sc.get("notes"):
        out["notes"] = sc["notes"]
    if sc.get("partial"):
        out["state"] = sc["state"]
    if inp.full:
        out["tables"] = frame.columnar()
    return out


register(Op("hosting", "Injection capability and load hosting at every candidate bus (kV ≥ 138 by default) before any "
                       "N-1 violation, with each site's binding limiter; DC screen on the worker pool, AC confirmation "
                       "of the best sites; run as a job",
            HostingIn, run_hosting_op, present_hosting, HostingOut, targeted=True, cacheable=True, long=True,
            job_prefix="ho",
            examples=["chatlmp hosting --case texas2k",
                      "chatlmp hosting --case texas2k --min-kv 115 --limit 5 --format table",
                      "chatlmp hosting --case texas2k --buses 1858 --buses 1855 --balance load",
                      "chatlmp hosting --case texas2k --format parquet --out hosting-tables"],
            next=["chatlmp jobs results <job> --full  (every bus: gen_mw, load_mw and the limiter)",
                  "chatlmp atc --case <id> --source bus:<bus> --sink system:0  (one site in detail)",
                  "chatlmp sweep run <spec.yaml>  with command: hosting (metrics: bus.gen_mw[<bus>], "
                  "summary.load_median)"]))
