"""Compact JSON for the map: columnar arrays aligned with the network's index order, rounded floats.

The payloads of the network, a solve and an OPF, as the API returns them (`api/serialize.py`) and the agent commands
build their frames from them (`agent/commands/network.py`), so the UI and an agent read the same numbers."""
from __future__ import annotations

import math

import numpy as np

from ..base.identity import Ids, tag
from ..model import typical
from ..model.case import (
    BASE_KV,
    BR_B,
    BR_R,
    BR_X,
    BRANCH_TRANSFORMER,
    BUS_AREA,
    GEN_STATUS,
    PD,
    PMAX,
    PMIN,
    QD,
    RATE_A,
    TAP,
    VMAX,
    VMIN,
    ZONE,
    Case,
)


def arr(x, nd: int = 2) -> list:
    """Rounded list with NaN/inf → None."""
    a = np.asarray(x, dtype=float)
    r = np.round(a, nd)
    out = r.tolist()
    if not np.all(np.isfinite(a)):
        out = [None if (v is None or (isinstance(v, float) and not math.isfinite(v))) else v for v in out]
    return out


def network_payload(s) -> dict:
    out = _network_payload(s)
    return add_elements(out, s) if s.view is not None else out


def _network_payload(s) -> dict:
    from ..cases import notice

    c: Case = s.case
    st = s.state
    lon, lat = c.bus_lon, c.bus_lat
    kinds = ["t" if k == BRANCH_TRANSFORMER else "l" for k in c.branch_kind]
    pad = 0.35
    bounds = [float(lon.min() - pad), float(lat.min() - pad), float(lon.max() + pad), float(lat.max() + pad)]
    return {
        "session": s.id,
        "case": {**c.summary(), "bounds": bounds, "terms": c.meta.get("terms", ""), "kind": c.meta.get("kind", "grid"),
                 "has_renewables": "pmax_nameplate" in c.meta,
                 "cost_models": s.cost_models(),
                 "notice": notice(s.base_case.id),  # the case's notice (cases/__init__.py), null when it has none
                 "attribution": attribution(c)},  # the credit its data asks for on the map, null when none
        "buses": {
            "id": c.bus_ids.tolist(),
            "name": c.bus_names,
            "kv": arr(c.bus[:, BASE_KV], 1),
            "area": c.bus[:, BUS_AREA].astype(int).tolist(),
            "zone": c.bus[:, ZONE].astype(int).tolist(),
            "lon": arr(lon, 5),
            "lat": arr(lat, 5),
            "sub": (c.bus_sub if c.bus_sub is not None else np.arange(c.nb)).astype(int).tolist(),
            "pd": arr(c.bus[:, PD], 1),
            "qd": arr(c.bus[:, QD], 1),
            "vmin": arr(c.bus[:, VMIN], 3),
            "vmax": arr(c.bus[:, VMAX], 3),
        },
        "branches": {
            "f": c.f.tolist(),
            "t": c.t.tolist(),
            "kind": kinds,
            "kv": arr(c.branch_kv(), 1),
            "rate": arr(c.branch[:, RATE_A], 1),
            "r": arr(c.branch[:, BR_R], 6),
            "x": arr(c.branch[:, BR_X], 6),
            "b": arr(c.branch[:, BR_B], 5),
            "tap": arr(c.branch[:, TAP], 4),
            "ckt": c.branch_ckt,
        },
        "gens": {
            "bus": c.gen_bus.tolist(),
            "fuel": c.gen_fuel,
            "pmax": arr(st.pmax, 1),
            "pmin": arr(c.gen[:, PMIN], 1),
            "nameplate": arr(c.meta.get("pmax_nameplate", c.gen[:, PMAX]), 1),
            "on0": (c.gen[:, GEN_STATUS] > 0).tolist(),
        },
        "areas": {str(k): v for k, v in c.area_names.items()},
        "zones": {str(k): v for k, v in c.zone_names.items()},
        "subs": {str(k): v for k, v in c.sub_names.items()},
        # what the Build tool proposes for an added line, transformer or unit (model/typical.py)
        **({"typical": typical.payload(c.meta)} if c.meta.get("kind", "grid") == "grid" else {}),
        **plugin_payload(s),
        **({"imported": imported_network(c)} if c.meta.get("upload") else {}),
    }


def attribution(case: Case) -> str | None:
    """The credit a case's data asks for on whatever is made from it (OpenStreetMap's ODbL: a map drawn from the
    network names it), or None: the case's own `meta["attribution"]`, else its `terms` when they credit OpenStreetMap
    (a case built before the attribution was kept). The map shows it beside the basemap's own credit."""
    meta = case.meta or {}
    if meta.get("attribution"):
        return str(meta["attribution"])
    terms = str(meta.get("terms") or "")
    return terms if "openstreetmap" in terms.lower() else None


def plugin_payload(s) -> dict:
    """The plug-ins' blocks of the network payload (`Plugin.network_payload`: a plug-in case's own
    columns); a key the core or another plug-in already sends is refused."""
    from .. import plugins

    out: dict = {}
    for p, fn in plugins.hooks("network_payload"):
        extra = fn(s) or {}
        clash = sorted(set(extra) & (set(out) | CORE_KEYS))
        if clash:
            raise plugins.PluginError(f"plug-in {p.name!r} sends network payload keys {clash} that are already taken")
        out.update(extra)
    return out


CORE_KEYS = frozenset({"session", "case", "buses", "branches", "gens", "areas", "zones", "subs", "typical", "imported",
                       "loads", "removed", "network_version"})


def add_elements(out: dict, s) -> dict:
    """Element identity for flexible editing (docs/flexibility.md, "API"): each row's PyPSA name (`key`) and whether
    an edit added it (`user`) in `buses`, `branches` and `gens`; the loads one by one (`loads`); the case's elements an
    edit removed (`removed`, by kind); and `network_version`. Rows are positions in the current frames, so a client
    re-resolves a selection by `key` when `network_version` changes."""
    v, n = s.view, s.net
    added = {k: set(names) for k, names in s.elements_added().items()}

    def user(kind: str, names) -> list[bool]:
        a = added.get(kind, ())
        return [str(x) in a for x in names]

    for section, kind, names in (("buses", "bus", v.bus_names), ("branches", "branch", v.branch_names),
                                 ("gens", "gen", v.gen_names)):
        out[section]["key"] = [str(x) for x in names]
        out[section]["user"] = user(kind, names)
    Ld = n.loads
    row = {str(b): i for i, b in enumerate(v.bus_names)}
    out["loads"] = {"key": [str(x) for x in Ld.index], "bus": [row[str(b)] for b in Ld["bus"]],
                    "p": arr(Ld["p_set"].to_numpy(float), 1), "q": arr(Ld["q_set"].to_numpy(float), 1),
                    "on": Ld["active"].astype(bool).tolist(), "user": user("load", Ld.index)}
    out["removed"] = s.elements_removed()
    out["network_version"] = s.net_version
    return out


def imported_network(c: Case) -> dict:
    """An uploaded model: its import report, placement, cost notice, contingency sets and monitored set."""
    m = c.meta
    mon = m.get("monitor")
    return {
        "upload": m["upload"]["id"], "files": m["upload"]["files"], "format": m.get("source_label"),
        "report": m.get("import_report"), "placement": m.get("placement"), "cost_notice": m.get("cost_notice"),
        "contingencies": len(m.get("contingencies") or []), "contingency_source": m.get("contingency_source"),
        "monitor": None if mon is None else {"branches": int(mon.branches.sum()), "buses": int(mon.buses.sum()),
                                             "interfaces": [i["name"] for i in mon.interfaces],
                                             "source": m.get("monitor_source")},
    }


def state_payload(s) -> dict:
    st = s.state
    return {
        "version": s.version,
        "branch_on": st.branch_on.astype(int).tolist(),
        "gen_on": st.gen_on.astype(int).tolist(),
        "pg": arr(st.pg, 1),
        "vg": arr(st.vg, 4),
        "pmax": arr(st.pmax, 1),
        "area_scale": st.area_scale,
        "renewables": st.renewables,
        "cost_model": st.cost_model,
        "load_mw": round(float(s.pd.sum()), 1),
    }


def result_payload(s, out: dict) -> dict:
    """A solve's payload; its summary names the most loaded branch by position and by name (`max_loading_key`)."""
    p = _result_payload(s, out)
    if p.get("summary") is not None:
        p["summary"] = tag(s, p["summary"])
    return p


def ref_q_notes(s, ref_q: list[dict]) -> list[str]:
    """One warning per reference unit a converged AC solve left beyond its reactive limits (`ACResult.ref_q`), naming
    the unit and its excess: no engine enforces a reference unit's limits."""
    names = Ids.of(s).gen_key
    notes = []
    for row in ref_q:
        side = "above its Qmax" if row["limit"] == "qmax" else "below its Qmin"
        notes.append(f"reference unit {names[row['gen']]} (bus {row['bus']}) gives {row['q']:.1f} MVAr, "
                     f"{row['excess_mvar']:.1f} MVAr {side} of {row[row['limit']]:.1f}: a reference (slack) unit's "
                     "reactive limit is not enforced (as in pandapower; MATPOWER would make its bus PQ and move the "
                     "slack)")
    return notes


def _result_payload(s, out: dict) -> dict:
    from ..session import rated_branches, violation_counts

    c: Case = s.case
    from .. import plugins

    for _, fn in plugins.hooks("result_payload"):  # a plug-in's own mode (a market case's published interval)
        mine = fn(s, out)
        if mine is not None:
            return mine
    topo = s.topo
    pd = s.pd
    ctl = out.get("controls")  # voltage controls (docs/voltage-controls.md): only on a case that has them
    extra = {} if ctl is None else {"controls": ctl.summary()}
    if out["mode"] == "ac" and not out["ac"].converged:
        r = out["ac"]
        last = r.history[-1] if r.history else {"p": None, "q": None}
        return {
            **extra,
            "mode": "ac", "version": s.version, "converged": False, "branch": None, "bus": None, "gen": None,
            "summary": {"load_mw": round(float(pd.sum()), 1), "solve_ms": round(out["ms"], 2), "iterations": r.iterations,
                        "method": "fast-decoupled" if s.approx.ac_method == "fdxb" else "newton", "engine": r.engine},
            "diagnostics": {"history": r.history, "q_limited": len(r.q_limited), "message": r.message,
                            "last_mismatch_mw": last.get("p"), "timings": {k: round(v, 2) for k, v in r.timings.items()}},
        }
    if out["mode"] == "ac":
        r = out["ac"]
        vc = violation_counts(c, r.loading, r.vm, topo.live)
        rated = bool(np.isfinite(r.loading).any())
        worst = int(np.nanargmax(np.nan_to_num(r.loading, nan=-1))) if rated else -1
        if r.ref_q:  # a reference unit beyond its reactive limits, never enforced (engine/acpf.ref_q_excess)
            extra["notes"] = ref_q_notes(s, r.ref_q)
        return {
            **extra,
            "mode": "ac",
            "version": s.version,
            "converged": r.converged,
            "branch": {"p": arr(r.sf.real, 1), "q": arr(r.sf.imag, 1), "pt": arr(r.st.real, 1),
                       "loading": arr(r.loading, 1)},
            "bus": {"vm": arr(r.vm, 4), "va": arr(r.va, 2), "live": topo.live.astype(int).tolist()},
            "gen": {"p": arr(r.pg, 1), "q": arr(r.qg, 1)},
            "summary": {
                "load_mw": round(float(pd.sum()), 1),
                "gen_mw": round(float(r.pg[topo.gen_on].sum()), 1),
                "losses_mw": round(r.losses_mw, 1),
                "max_loading": round(r.max_loading, 1) if rated else None,
                "max_loading_branch": worst,
                "violations": vc,
                "rated_branches": rated_branches(c),
                "solve_ms": round(out["ms"], 2),
                "iterations": r.iterations,
                "method": "fast-decoupled" if s.approx.ac_method == "fdxb" else "newton",
                "engine": r.engine,
                "warm_start": out.get("warm", False),
                "islands": int(len(topo.refs)),
                "dead_buses": int((~topo.live).sum()),
            },
            "diagnostics": {"history": r.history, "q_limited": len(r.q_limited), "message": r.message,
                            "timings": {k: round(v, 2) for k, v in r.timings.items()},
                            **({"ref_q": tag(s, [{k: round(v, 1) if isinstance(v, float) else v for k, v in row.items()}
                                                 for row in r.ref_q])} if r.ref_q else {})},
        }
    r = out["dc"]
    vc = violation_counts(c, r.loading, None, topo.live)
    rated = bool(np.isfinite(r.loading).any())
    worst = int(np.nanargmax(np.nan_to_num(r.loading, nan=-1))) if rated else -1
    return {
        "mode": "dc",
        "version": s.version,
        "converged": True,
        "branch": {"p": arr(r.pf, 1), "loading": arr(r.loading, 1)},
        "bus": {"va": arr(np.rad2deg(r.theta), 2), "live": topo.live.astype(int).tolist()},
        "gen": {"p": arr(r.pg, 1)},
        "summary": {
            "load_mw": round(float(pd.sum()), 1),
            "gen_mw": round(float(r.pg[topo.gen_on].sum()), 1),
            "losses_mw": 0.0,
            "max_loading": round(r.max_loading, 1) if rated else None,
            "max_loading_branch": worst,
            "violations": vc,
            "rated_branches": rated_branches(c),
            "solve_ms": round(out["ms"], 3),
            "factor_ms": round(out.get("factor_ms", 0.0), 3),
            "method": "dc",
            "engine": r.engine,
            "islands": int(len(topo.refs)),
            "dead_buses": int((~topo.live).sum()),
        },
        "diagnostics": {"timings": {k: round(v, 3) for k, v in r.timings.items()}},
    }


def opf_payload(s, r) -> dict:
    """An OPF's payload; each binding constraint names its branch by position and by name (`key`)."""
    p = _opf_payload(s, r)
    p["binding"], p["summary"] = tag(s, p["binding"]), tag(s, p["summary"])
    return p


def _opf_payload(s, r) -> dict:
    c: Case = s.case
    binding = np.flatnonzero(r.mu > 0)
    order = binding[np.argsort(-r.mu[binding])]
    gens_on = s.state.gen_on
    lmp = r.lmp
    pd = s.pd
    load_cost = float(np.nansum(lmp * pd))
    served = float(pd[np.isfinite(lmp)].sum())  # a dead bus has no price: its load is unserved, not bought at $0
    congestion_rent = float(np.sum(r.mu * np.abs(r.pf)))
    rated = bool(np.isfinite(r.loading).any())  # IEEE 118 and 300 have no ratings: no loading to report
    n_relaxed, mw_relaxed = r.relaxed()
    return {
        "mode": "opf",
        "version": s.version,
        "status": r.status_label,  # "Optimal (154 limits relaxed at penalty)" when the LP relaxed limits
        "solver_status": r.status,  # HiGHS's own word, the field to test
        "objective": round(r.objective, 2),
        "lambda": round(r.lam, 3),
        "bus": {"lmp": arr(lmp, 3)},
        "branch": {"p": arr(r.pf, 1), "loading": arr(r.loading, 1), "mu": arr(r.mu * r.mu_dir, 3)},
        "gen": {"p": arr(r.pg, 1)},
        "binding": [
            {"branch": int(k), "label": c.branch_label(k), "mu": round(float(r.mu[k]), 3), "dir": int(r.mu_dir[k]),
             "flow": round(float(r.pf[k]), 1), "limit": round(float(c.branch[k, RATE_A]), 1),
             "violation": round(float(r.violation[k]), 2), "kv": float(c.branch_kv()[k])}
            for k in order
        ],
        "summary": {
            "cost_per_h": round(r.objective, 0),
            "lambda": round(r.lam, 2),
            "lmp_min": round(float(np.nanmin(lmp)), 2),
            "lmp_max": round(float(np.nanmax(lmp)), 2),
            "lmp_load_weighted": round(load_cost / max(served, 1e-9), 2),
            "binding": int(len(binding)),
            "relaxed_limits": n_relaxed,  # branch limits the LP relaxed at its penalty: their prices carry it
            "relaxed_mw": round(mw_relaxed, 1),  # MW over those limits in total
            "congestion_rent": round(congestion_rent, 0),
            "gen_mw": round(float(r.pg[gens_on].sum()), 1),
            "load_mw": round(float(pd.sum()), 1),
            "solve_ms": round(r.timings["total_ms"], 1),
            "backend": r.backend,
            "engine": r.engine,
            "cost_model": s.state.cost_model,
            "max_loading": round(float(np.nanmax(r.loading)), 1) if rated else None,
            **r.cost_summary(),  # segments, no_load_per_h and the note on both: the same in every OPF output
        },
    }
