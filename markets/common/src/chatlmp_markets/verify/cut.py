"""A market's AC case at a whole network's solved injections: the network cut to the AC case's buses, every branch
leaving them held at its flow in the network's solution.

A network build ships, per market, a physical-branch case (`<market>-ac-osm`; AC does not converge on it yet
everywhere): the market's physical branches, and every other area cut at its ties with the tie flows of the build's
own (placeholder) dispatch as fixed injections. S2 has to run at the verification's injections instead (EIA-860
units, EIA-930 load, the DC-OPF dispatch). `cut_at_ties` rebuilds the case that way from the solved network: the
same buses (matched by name, coordinates and voltage: a slice numbers its own buses), the branches with both ends among them,
the generators at them at their DC-OPF dispatch, and the flow of each cut branch moved onto its kept end (a flow out
of the kept buses is load there, a flow in is negative load). The DC power flow of the cut case then reproduces the
network's flows on every kept branch; the AC solve adds losses at the reference and reactive power, which the cut
branches' fixed injections do not carry (their Q is zero).
"""
from __future__ import annotations

import numpy as np
from chatlmp.model.case import BASE_KV, BR_STATUS, BUS_I, BUS_TYPE, GEN_STATUS, PD, PG, PMAX, PQ, PV, REF, Case

NOTE = ("the market's AC case rebuilt at the verification's injections: its buses, the branches between them, its "
        "generators at the DC-OPF dispatch, and each branch leaving it held at its DC-OPF flow as a fixed injection")


def _keys(case: Case) -> list[tuple] | None:
    """Each bus as (name, latitude, longitude, base kV): a slice renumbers its buses, so a bus is matched by what it
    is, not by its number. None when the case has no names or coordinates."""
    if case.bus_lat is None or case.bus_lon is None or not case.bus_names:
        return None
    lat, lon = np.round(np.asarray(case.bus_lat, dtype=float), 6), np.round(np.asarray(case.bus_lon, dtype=float), 6)
    return list(zip(case.bus_names, lat.tolist(), lon.tolist(), case.bus[:, BASE_KV].tolist()))


def keep_mask(network: Case, ac_case: Case) -> np.ndarray:
    """The network's buses that the AC case has, matched by name, coordinates and voltage (by bus number only when
    either case has no names or coordinates). A bus the network lacks, or a key two network buses share, is a
    ValueError: the two were not built together, or cannot be matched safely."""
    keep = np.zeros(network.nb, dtype=bool)
    keep[match_rows(network, ac_case)] = True
    return keep


def match_rows(network: Case, part: Case) -> np.ndarray:
    """For each bus of `part` (a case cut from `network`: a slice or an AC case), the network's row of the same bus,
    matched as `keep_mask` matches."""
    have, want = _keys(network), _keys(part)
    if have is None or want is None:
        have = network.bus[:, BUS_I].astype(np.int64).tolist()
        want = part.bus[:, BUS_I].astype(np.int64).tolist()
    index: dict = {}
    for i, k in enumerate(have):
        if k in index:
            raise ValueError(f"two buses of {network.id} share the key {k}: {part.id} cannot be matched to it")
        index[k] = i
    rows = [index.get(k) for k in want]
    missing = [k for k, r in zip(want, rows) if r is None]
    if missing:
        raise ValueError(f"{len(missing)} of {part.id}'s {len(want)} buses are not in {network.id} (e.g. "
                         f"{missing[0]}): the two come from different builds")
    return np.asarray(rows, dtype=np.int64)


def boundary_injections(network: Case, part: Case) -> np.ndarray:
    """Per bus of a slice cut from `network`, the injection its builder folded into the bus's load: the Ward
    equivalents of the eliminated system and the flows of the cut ties (slice load minus the network's load at the
    same bus; 0 where the bus is unchanged). Replacing a slice bus's load must keep this part, or the case's outside
    system is partly deleted."""
    from chatlmp.model.case import PD

    return part.bus[:, PD] - network.bus[match_rows(network, part), PD]


def cut_at_ties(network: Case, keep: np.ndarray, pg: np.ndarray, pf: np.ndarray, case_id: str = "") -> tuple[Case, dict]:
    """The network cut to the buses in `keep` (bool per bus) at the dispatch `pg` (MW per generator) and branch flows
    `pf` (MW from-end per branch, the same solution's). Returns (case, summary: buses, branches, generators, ties cut
    and the MW they carried in and out)."""
    keep = np.asarray(keep, dtype=bool)
    f, t = network.f, network.t
    on = network.branch[:, BR_STATUS] > 0
    inner = keep[f] & keep[t]
    out_f = on & keep[f] & ~keep[t]  # flow pf leaves through the from end
    in_t = on & ~keep[f] & keep[t]  # flow pf arrives at the to end
    pd = network.bus[:, PD].copy()
    np.add.at(pd, f[out_f], pf[out_f])
    np.add.at(pd, t[in_t], -pf[in_t])
    rows = np.flatnonzero(keep)
    gens = np.flatnonzero(keep[network.gen_bus])
    bus = network.bus[rows].copy()
    bus[:, PD] = pd[rows]
    gen = network.gen[gens].copy()
    gen[:, PG] = np.asarray(pg, dtype=float)[gens]

    def sub(v, idx):
        return None if v is None else np.asarray(v)[idx]

    c = Case(id=case_id or f"{network.id}:cut", name=f"{network.name} (cut)", base_mva=network.base_mva, bus=bus,
             gen=gen, branch=network.branch[inner].copy(),
             gencost=None if network.gencost is None else np.asarray(network.gencost)[gens].copy(),
             bus_names=[network.bus_names[i] for i in rows], bus_lon=sub(network.bus_lon, rows),
             bus_lat=sub(network.bus_lat, rows), geo=network.geo, bus_sub=sub(network.bus_sub, rows),
             sub_names=dict(network.sub_names), area_names=dict(network.area_names),
             zone_names=dict(network.zone_names), branch_kind=sub(network.branch_kind, inner),
             branch_ckt=[network.branch_ckt[i] for i in np.flatnonzero(inner)] if network.branch_ckt else [],
             gen_fuel=[network.gen_fuel[i] for i in gens] if network.gen_fuel else [],
             meta={**{k: v for k, v in network.meta.items() if k not in ("slice", "fleet", "load")}, "cut": NOTE})
    _retype(c)
    summary = {"buses": int(c.nb), "branches": int(c.nl), "generators": int(c.ng),
               "ties_cut": int(out_f.sum() + in_t.sum()),
               "tie_export_mw": round(float(pf[out_f].sum() - pf[in_t].sum()), 3),
               "load_mw": round(float(c.bus[:, PD].sum()), 3), "dispatch_mw": round(float(c.gen[:, PG].sum()), 3)}
    return c, summary


def _retype(c: Case) -> None:
    """PV at buses with a unit in service, PQ elsewhere; one reference, the network's own where it was kept with a
    unit, else the bus of the largest unit."""
    on = c.gen[:, GEN_STATUS] > 0
    gb = c.gen_bus
    has = np.zeros(c.nb, dtype=bool)
    has[gb[on]] = True
    old_ref = np.flatnonzero(c.bus[:, BUS_TYPE] == REF)
    c.bus[:, BUS_TYPE] = np.where(has, PV, PQ)
    keep_ref = [r for r in old_ref if has[r]]
    if keep_ref:
        ref = keep_ref[0]
    elif on.any():
        mw = np.bincount(gb[on], weights=c.gen[on, PMAX], minlength=c.nb)
        ref = int(np.argmax(mw))
    else:
        return
    c.bus[ref, BUS_TYPE] = REF


__all__ = ["cut_at_ties", "keep_mask", "match_rows", "boundary_injections", "NOTE"]
