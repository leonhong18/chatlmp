"""PowerWorld AUX: as a companion (substation coordinates, fuels, area and zone names for a case read from
another file) or as a case on its own (Bus, Load, Gen, Shunt, Branch, Area, Zone, Substation blocks).

Field meanings follow PowerWorld's AUX export: impedances and charging in per unit on the system base,
`LineTap`/`LinePhase` the off-nominal ratio and phase shift (degrees) at the from end, line shunts
(`LineShuntMW/MVR`, `:1` = to end) and bus shunts (`BusG:1`/`BusB:1`) in MW/Mvar at 1 pu, switched shunts
(`SSNMVR`) fixed at their present Mvar.

Only the legacy `DATA (Object, [fields])` blocks are read (`model/powerworld_aux.py`): not the concise header form,
AUXCSV or SUBDATA sections (docs/import.md).
"""
from __future__ import annotations

from collections import defaultdict
from pathlib import Path

import numpy as np

from ..model.case import (
    BASE_KV,
    BR_B,
    BR_R,
    BR_STATUS,
    BR_X,
    BRANCH_LINE,
    BRANCH_TRANSFORMER,
    BS,
    BUS_AREA,
    BUS_I,
    BUS_TYPE,
    GEN_BUS,
    GEN_STATUS,
    GS,
    MBASE,
    PD,
    PG,
    PMAX,
    PMIN,
    PQ,
    PV,
    QD,
    QG,
    QMAX,
    QMIN,
    RATE_A,
    RATE_B,
    RATE_C,
    REF,
    SHIFT,
    TAP,
    VA,
    VG,
    VM,
    VMAX,
    VMIN,
    ZONE,
    Case,
    classify_branches,
)
from ..model.costs import normalize_fuel
from ..model.powerworld_aux import read_aux, to_float
from .psse import DEFAULT_THRSHZ
from .report import ImportReport

OBJECTS = {"Bus", "Load", "Gen", "Shunt", "Branch", "Area", "Zone", "Substation", "Owner"}


def _f(r: dict, k: str, default: float = 0.0) -> float:
    v = to_float(r.get(k), default)
    return default if not np.isfinite(v) else v


def _on(v: str | None) -> bool:
    return str(v or "").strip().lower() in ("closed", "connected", "yes", "1")


def _blocks(path, report: ImportReport | None = None) -> dict[str, list[dict]]:
    """Rows per object type, merged by key across blocks (a later block can add fields to earlier rows). A row that
    cannot be keyed (its block lacks a key field) is skipped, and two rows of one key in one block merge (the later
    one's fields win), each said in `report`."""
    keys = {"Bus": ("BusNum",), "Load": ("BusNum", "LoadID"), "Gen": ("BusNum", "GenID"),
            "Shunt": ("BusNum", "ShuntID"), "Branch": ("BusNum", "BusNum:1", "LineCircuit"), "Area": ("AreaNum",),
            "Zone": ("ZoneNum",), "Substation": ("SubNum",), "Owner": ("OwnerNum",)}
    out: dict[str, dict] = defaultdict(dict)
    for obj, rows in read_aux(path, OBJECTS):
        k = keys[obj]
        seen: set = set()
        for r in rows:
            missing = [f for f in k if f not in r]
            if missing:
                if report is not None:
                    report.skip(obj, f"its block has no {', '.join(missing)} field, which keys a {obj} row",
                                example=" ".join(f"{f}={r[f]}" for f in list(r)[:3]))
                continue
            key = tuple(str(r[f]).strip() for f in k)
            if key in seen and report is not None:
                report.warn(f"two {obj} rows with the same key in one block: merged, the later one's fields win",
                            f"aux-duplicate-{obj}", " ".join(key))
            seen.add(key)
            out[obj].setdefault(key, {}).update(r)
    return {o: list(d.values()) for o, d in out.items()}


def is_aux(data: bytes) -> bool:
    head = data[:200_000].decode("latin-1", "replace")
    return "DATA (" in head or "DATA(" in head


def apply_companion(path, case: Case, report: ImportReport) -> dict:
    """Take coordinates, fuels and names from an AUX file into a case read from another file, matching buses by
    number and generators by (bus, id). Returns what was applied."""
    b = _blocks(path, report)
    done: dict = {}
    ids = case.bus_ids
    subs = {int(r["SubNum"]): r for r in b.get("Substation", [])}
    bus_sub = {int(r["BusNum"]): int(r["SubNum"]) for r in b.get("Bus", []) if str(r.get("SubNum", "")).strip()
               not in ("", "0")}
    if subs and bus_sub:
        lon = np.full(case.nb, np.nan)
        lat = np.full(case.nb, np.nan)
        sub = np.full(case.nb, -1)
        for i, bn in enumerate(ids):
            s = bus_sub.get(int(bn))
            if s in subs:
                lon[i], lat[i] = _f(subs[s], "Longitude", np.nan), _f(subs[s], "Latitude", np.nan)
                sub[i] = s
        ok = np.isfinite(lon) & np.isfinite(lat) & ~((lon == 0) & (lat == 0))
        if ok.mean() >= 0.5:
            nxt = max(subs) + 1
            for i in np.flatnonzero(~ok):  # buses the AUX does not place: their own site, placed later
                sub[i] = nxt
                nxt += 1
            case.bus_lon, case.bus_lat = np.where(ok, lon, np.nan), np.where(ok, lat, np.nan)
            case.bus_sub = sub
            case.sub_names = {s: str(r.get("SubName", s)).strip() for s, r in subs.items()}
            case.geo = True
            case.meta["coordinates"] = "aux-substations"
            done["coordinates"] = int(ok.sum())
            if not ok.all():
                report.warn(f"{int((~ok).sum())} buses have no substation coordinates in the AUX file; placed near "
                            "their neighbours", "aux-unplaced")
    fuels = {(int(r["BusNum"]), str(r["GenID"]).strip().upper()): r["GenFuelType"] for r in b.get("Gen", [])
             if r.get("GenFuelType")}
    if fuels:
        gids = case.meta.get("gen_ids") or ["1"] * case.ng
        hit = 0
        for g, bn in enumerate(case.gen[:, GEN_BUS].astype(int)):
            f = fuels.get((int(bn), str(gids[g]).strip().upper()))
            if f is not None:
                case.gen_fuel[g] = normalize_fuel(f)
                hit += 1
        done["fuels"] = hit
    if b.get("Area"):
        names = {int(r["AreaNum"]): str(r.get("AreaName", "")).strip() for r in b["Area"] if r.get("AreaName")}
        case.area_names.update({k: v for k, v in names.items() if v})
    if b.get("Zone"):
        names = {int(r["ZoneNum"]): str(r.get("ZoneName", "")).strip() for r in b["Zone"] if r.get("ZoneName")}
        case.zone_names.update({k: v for k, v in names.items() if v})
    report.notes.append("AUX companion: " + (", ".join(f"{k} {v}" for k, v in done.items()) or "nothing matched"))
    return done


def read_aux_case(path, case_id: str = "aux", name: str | None = None) -> tuple[Case, ImportReport]:
    """A whole case from a PowerWorld AUX file."""
    path = Path(path)
    report = ImportReport("aux", files=[path.name])
    b = _blocks(path, report)
    if not b.get("Bus") or not b.get("Branch"):
        raise ValueError(f"{path.name}: no Bus and Branch data; is this a whole-case AUX file?")
    buses = sorted(b["Bus"], key=lambda r: int(r["BusNum"]))
    nb = len(buses)
    bus = np.zeros((nb, 13))
    idx = {}
    names = []
    for i, r in enumerate(buses):
        n = int(r["BusNum"])
        idx[n] = i
        names.append(str(r.get("BusName", n)).strip())
        bus[i, BUS_I] = n
        bus[i, BUS_TYPE] = REF if _on(r.get("BusSlack")) else PQ
        bus[i, GS] = _f(r, "BusG:1")
        bus[i, BS] = _f(r, "BusB:1")
        bus[i, BUS_AREA] = _f(r, "AreaNum", 1)
        bus[i, ZONE] = _f(r, "ZoneNum", 1)
        bus[i, VM] = _f(r, "BusPUVolt", 1.0)
        bus[i, VA] = _f(r, "BusAngle")
        bus[i, BASE_KV] = _f(r, "BusNomVolt")
        bus[i, VMAX] = _f(r, "BusVoltLimHigh", 1.1)
        bus[i, VMIN] = _f(r, "BusVoltLimLow", 0.9)
        if str(r.get("BusStatus", "Connected")).strip().lower() == "disconnected":
            bus[i, BUS_TYPE] = 4
    report.count("buses", nb)
    for r in b.get("Load", []):
        i = idx.get(int(r["BusNum"]))
        if i is None or not _on(r.get("LoadStatus", "Closed")):
            report.skip("load", "out of service or on an unknown bus")
            continue
        im, iq = _f(r, "LoadIMW"), _f(r, "LoadIMVR")
        if im or iq:
            report.warn("constant-current load modelled as constant power at 1 pu", "aux-iload")
        bus[i, PD] += _f(r, "LoadSMW") + im
        bus[i, QD] += _f(r, "LoadSMVR") + iq
        bus[i, GS] += _f(r, "LoadZMW")
        bus[i, BS] -= _f(r, "LoadZMVR")
        report.count("loads")
    for r in b.get("Shunt", []):
        i = idx.get(int(r["BusNum"]))
        if i is None or not _on(r.get("SSStatus", "Closed")):
            report.skip("switched shunt", "out of service or on an unknown bus")
            continue
        bus[i, BS] += _f(r, "SSNMVR")
        report.count("shunts")
        if str(r.get("SSCMode", "Fixed")).strip().lower() not in ("fixed", ""):
            report.warn("switched shunts fixed at their present Mvar (switching control is not modelled)", "aux-ss")
    gens = []
    for r in b.get("Gen", []):
        if "GenMW" not in r:
            report.skip("generator", "no GenMW field in any of its rows (no unit to build)",
                        example=f"{r['BusNum']} {r.get('GenID', '')}".strip())
        elif int(r["BusNum"]) not in idx:
            report.skip("generator", "on a bus the Bus block does not hold", example=f"{r['BusNum']} {r['GenID']}")
        else:
            gens.append(r)
    gen = np.zeros((len(gens), 21))
    gen_ids, fuels = [], []
    for g, r in enumerate(gens):
        i = idx[int(r["BusNum"])]
        gen[g, GEN_BUS] = int(r["BusNum"])
        gen[g, PG], gen[g, QG] = _f(r, "GenMW"), _f(r, "GenMVR")
        gen[g, QMAX], gen[g, QMIN] = _f(r, "GenMVRMax", 9999), _f(r, "GenMVRMin", -9999)
        gen[g, VG] = _f(r, "GenVoltSet", 1.0)
        gen[g, MBASE] = _f(r, "GenMVABase", 100)
        gen[g, GEN_STATUS] = 1 if _on(r.get("GenStatus", "Closed")) else 0
        gen[g, PMAX], gen[g, PMIN] = _f(r, "GenMWMax"), _f(r, "GenMWMin")
        reg = int(_f(r, "GenRegNum", 0))
        if reg and reg != int(r["BusNum"]):
            report.warn("remote voltage regulation modelled as local", "aux-remote-reg")
        if gen[g, GEN_STATUS] and bus[i, BUS_TYPE] == PQ and _on(r.get("GenAVRAble", "YES")):
            bus[i, BUS_TYPE] = PV
        gen_ids.append(str(r["GenID"]).strip())
        fuels.append(normalize_fuel(str(r.get("GenFuelType", "unknown"))))
    report.count("generators", len(gens))
    rows, ckts, kinds = [], [], []
    for r in b["Branch"]:
        f, t = int(r["BusNum"]), int(r["BusNum:1"])
        if f not in idx or t not in idx:
            report.skip("branch", "terminal bus missing", example=f"{f}-{t}")
            continue
        row = np.zeros(13)
        row[0], row[1] = f, t
        row[BR_R], row[BR_X], row[BR_B] = _f(r, "LineR"), _f(r, "LineX"), _f(r, "LineC")
        if row[BR_R] == 0 and row[BR_X] == 0:  # a breaker or jumper: AC cannot solve a zero impedance
            row[BR_X] = DEFAULT_THRSHZ
            report.warn(f"zero-impedance branch given X = THRSHZ ({DEFAULT_THRSHZ:g} p.u.)", "zero-z",
                        f"{f}-{t}({str(r.get('LineCircuit', '1')).strip()})")
        row[RATE_A], row[RATE_B], row[RATE_C] = (_f(r, k) for k in ("LineAMVA", "LineAMVA:1", "LineAMVA:2"))
        row[RATE_A:RATE_C + 1][row[RATE_A:RATE_C + 1] >= 9999] = 0  # PowerWorld's "no limit"
        # without BranchDeviceType the file does not say what the branch is: classified from the network below
        kind = str(r["BranchDeviceType"]).strip().lower() if "BranchDeviceType" in r else None
        tap, shift = _f(r, "LineTap", 1.0), _f(r, "LinePhase")
        is_x = kind == "transformer" or kind == "phase shifter"
        row[TAP] = tap if (is_x or abs(tap - 1) > 1e-12) else 0.0
        row[SHIFT] = shift
        row[BR_STATUS] = 1 if _on(r.get("LineStatus", "Closed")) else 0
        row[11], row[12] = -360, 360
        if row[BR_STATUS]:  # an open branch's shunts are off with it (they are bus shunts here)
            for end, k in ((f, ""), (t, ":1")):
                g_, b_ = _f(r, f"LineShuntMW{k}"), _f(r, f"LineShuntMVR{k}")
                if g_ or b_:
                    bus[idx[end], GS] += g_
                    bus[idx[end], BS] += b_
                    report.warn("line shunts added to the bus shunt at their end", "aux-lineshunt")
            mg, mb = _f(r, "XfrmerMagnetizingG"), _f(r, "XfrmerMagnetizingB")
            if mg or mb:
                bus[idx[f], GS] += mg * 100.0
                bus[idx[f], BS] += mb * 100.0
                report.warn("transformer magnetizing admittance added as a shunt at the from bus", "aux-mag")
        if kind == "series cap":
            report.warn("series capacitors modelled by their impedance (no bypass logic)", "aux-seriescap")
        rows.append(row)
        ckts.append(str(r.get("LineCircuit", "1")).strip())
        kinds.append(None if kind is None else BRANCH_TRANSFORMER if is_x else BRANCH_LINE)
    branch = np.array(rows)
    if None in kinds:
        auto = classify_branches(bus, branch)
        kinds = [auto[k] if x is None else x for k, x in enumerate(kinds)]
    for x in kinds:
        report.count("transformers" if x == BRANCH_TRANSFORMER else "lines")
    if not np.any(bus[:, BUS_TYPE] == REF) and len(gens):
        g = int(np.argmax(np.where(gen[:, GEN_STATUS] > 0, gen[:, PMAX], -np.inf)))
        bus[idx[int(gen[g, GEN_BUS])], BUS_TYPE] = REF
        report.warn("no slack bus marked: the largest in-service generator's bus is the slack", "aux-noslack")
    area = {int(r["AreaNum"]): str(r.get("AreaName", "")).strip() for r in b.get("Area", []) if r.get("AreaName")}
    zone = {int(r["ZoneNum"]): str(r.get("ZoneName", "")).strip() for r in b.get("Zone", []) if r.get("ZoneName")}
    case = Case(id=case_id, name=name or path.stem, base_mva=100.0, bus=bus, gen=gen, branch=branch,
                bus_names=names, area_names=area, zone_names=zone, branch_kind=np.array(kinds, dtype=object),
                branch_ckt=ckts, gen_fuel=fuels,
                meta={"source_format": "aux", "gen_ids": gen_ids})
    report.notes.append("System base taken as 100 MVA (PowerWorld's AUX export does not state it).")
    apply_companion(path, case, ImportReport("aux"))
    return case, report
