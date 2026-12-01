"""Build the public ERCOT case into `$CHATLMP_DATA/market-ercot/` (never into git).

    uv run python -m chatlmp_market_ercot build [--source FILE] [--hour 2026-10-10T17] [--extract DIR] [--out DIR]

Inputs (`paths.py`; all public, each the user's own download or build):

    extract/            the OSM extract: lines.parquet, substations.parquet, plants.parquet (OpenStreetMap power
                        features, EPSG:3083 WKB in a `wkb` column; `--source` cuts them from the user's .osm.pbf or
                        .gpkg) and texas.wkb (the Census Texas outline, metres: `outline.py`)
    EIA-860 2025 zip    generators;  EIA-861 2025 zip: footprint and load weights;
    EIA-930 BALANCE and INTERCHANGE csv: the hour's demand, wind and solar, and interchange;
    Census Gazetteer    county internal points; Census population estimates (optional): county weights;
    PUDL Form 1 lines   (optional) line ratings by owner

Output (the data release's layout, offered under the ODbL as a derived database of OpenStreetMap):

    case.npz            MATPOWER bus/gen/branch arrays, generators at the hour's DC-OPF dispatch
    case.json           names, coordinates, kinds, generator fuels and placement, the build report (no build time,
                        so the same inputs give the same bytes and the same fingerprint)
    ATTRIBUTION.txt     sources, licences and the disclaimer
"""
from __future__ import annotations

import datetime as dt
import json
import os
import tempfile
import time
from pathlib import Path

import numpy as np

from . import footprint as FP
from . import load as LD
from . import network as N
from . import paths
from . import ties as T


VMIN, VMAX = 0.94, 1.06
DEFAULT_HOUR = "2026-10-10T17"  # local hour ending; a mild October afternoon with wind and solar both producing
RENEWABLE = ("wind", "solar")
BA = "ERCO"  # ERCOT's balancing-authority code in EIA-860, EIA-861 and EIA-930
PLACE_KM = 25.0  # a unit farther than this from every station bus stays out of the case (the shared placement's reach)
IN_SERVICE = ("OP", "SB")  # EIA-860 statuses switched on: operating, standby; OS and OA units go in switched off
ATTRIBUTION = """\
Chat LMP public ERCOT case: an approximate reconstruction of the ERCOT transmission network from public sources.
It is not ERCOT's network model, which is confidential, and ERCOT has not reviewed or endorsed it. Impedances are
typical values by voltage class, and line ratings are typical where a line's owner files no FERC Form 1; the area each
substation belongs to, each line's owner, the generator placement and the load allocation are inferred. Every shunt
is synthetic. Do not use it for operational, planning, investment or trading decisions.

Network data (c) OpenStreetMap contributors, available under the Open Database License (ODbL) 1.0
(https://opendatacommons.org/licenses/odbl/1-0/). These built network files are a derived database of OpenStreetMap
and are themselves offered under the ODbL 1.0.
Generator, load, sales and interchange data: U.S. Energy Information Administration, EIA-860, EIA-861 and EIA-930
(public domain). County points: U.S. Census Bureau Gazetteer; county population estimates (when built with them):
U.S. Census Bureau, Vintage 2024; Texas outline: U.S. Census Bureau cartographic boundary files (public domain).
Line ratings by owner and voltage class (when built with it): FERC Form 1 transmission-line statistics via Catalyst
Cooperative's PUDL, CC-BY-4.0 (https://creativecommons.org/licenses/by/4.0/).
Series-capacitor sites: ERCOT's public revision requests PGRR120 (the sites) and NPRR1280 (18 series capacitors on the
345 kV network); the banks per site are inferred from OpenStreetMap.
No ERCOT data file is included or read.
"""


def _json(o):
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.floating,)):
        return float(o)
    if isinstance(o, np.ndarray):
        return o.tolist()
    return str(o)


def _write(path: Path, write) -> None:
    """`write` into a temporary file beside `path`, then moved into place: readable by everyone, as a file written
    directly would be (a temporary file is created owner-only)."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    os.close(fd)
    try:
        write(Path(tmp))
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def build(out: Path | None = None, extract: Path | None = None, hour: str = DEFAULT_HOUR, log=print) -> dict:
    t0 = time.perf_counter()
    out = Path(out) if out is not None else paths.OUT
    ext = Path(extract) if extract is not None else paths.EXTRACT
    need = paths.check(ext)
    if need:
        raise FileNotFoundError("public ERCOT inputs missing: " + "; ".join(need))
    out.mkdir(parents=True, exist_ok=True)
    day, he = hour.split("T")
    import shapely

    texas = shapely.from_wkb((ext / "texas.wkb").read_bytes())
    log("footprint (EIA-861, Census Gazetteer) …")
    pop = FP.county_population(paths.POPULATION) if paths.POPULATION.is_file() else None
    fp = FP.build(paths.EIA861, paths.GAZETTEER, texas, points_m=FP.substation_points(ext), population=pop)
    log(f"  {fp.report['ercot_counties']} of {fp.report['counties']} Texas counties are ERCOT's")
    log("network (OpenStreetMap) …")
    net = N.build_network(ext, log=log, footprint=fp.polygon)
    B, R = net.buses, net.branches
    nb = len(B)
    station = B.kind.isin(["station", "unmapped-station"]).to_numpy()
    bx, by, bkv = B.x.to_numpy(float), B.y.to_numpy(float), B.kv.to_numpy(float)
    form1_rep, form1_rows, rating_source = owner_ratings(R, ext, bx, by, fp)
    if form1_rows is not None:
        log(f"  line ratings from their owner's FERC Form 1: {form1_rep['coverage']['form1_km_share']:.0%} of "
            f"circuit-km; typical elsewhere")
    bundles, bundle_f = bundle_ratings(R, ext, skip=form1_rows)
    rating_source = [f"{s} x OSM bundle tag" if abs(x - 1.0) > 1e-9 else s for s, x in zip(rating_source, bundle_f)]
    log(f"  OpenStreetMap bundle tags rate {bundles['covered_lines']} of {bundles['lines']} lines "
        f"({bundles['changed_lines']} changed)")

    log(f"hour (EIA-930) {day} HE{int(he)} …")
    h = LD.ba_hour(paths.EIA930, day, int(he))
    log(f"  demand {h['demand_mw']:.0f} MW, wind {h['wind_mw']:.0f}, solar {h['solar_mw']:.0f}, "
        f"interchange {h['interchange_mw']:.0f}")
    cap = LD.incident_capacity(nb, R.f.to_numpy(int), R.t.to_numpy(int), R.rate.to_numpy(float))
    pd_, load_rep = LD.allocate(h["demand_mw"], bx, by, bkv, station, fp.counties, weight=cap)
    qd = pd_ * LD.POWER_FACTOR_Q

    log("generators (EIA-860) …")
    u, gen_rep = fleet(B.lat.to_numpy(float), B.lon.to_numpy(float), bkv, station)
    gbus = u["bus"].to_numpy(int)
    gdist = u["distance_km"].to_numpy(float) * 1000.0
    ghow = u["tier"].to_numpy(object)
    fuel = u["fuel"].astype(str).to_numpy(object)
    pmax = u["pmax"].to_numpy(float)
    avail = pmax.copy()
    for f, mw in (("wind", h["wind_mw"]), ("solar", h["solar_mw"])):
        m = fuel == f
        share = min(1.0, mw / max(pmax[m].sum(), 1.0))
        avail[m] = pmax[m] * share
        gen_rep.setdefault("availability", {})[f] = round(share, 4)
    ren = np.isin(fuel, RENEWABLE)
    log("ties (OpenStreetMap converters, EIA-930 interchange) …")
    flows = T.pairs(paths.EIA930, day, int(he))
    ties, tie_rep = T.place(T.sites(ext), flows, bx, by, station)
    log(f"  {tie_rep['placed']} of {tie_rep['sites']} converter sites tied in; EIA-930 export {flows}")
    nu = len(u)
    ng = nu + len(ties)
    gen = np.zeros((ng, 21))
    gen[:nu, 0] = gbus + 1
    gen[:nu, 3] = np.where(ren, 0.33, 0.5) * pmax
    gen[:nu, 4] = -np.where(ren, 0.33, 0.5) * pmax
    gen[:nu, 5] = 1.0
    gen[:nu, 6] = np.maximum(u["nameplate_mw"].to_numpy(float), 1.0)
    status = u["status"].astype(str).str.upper().to_numpy(object)
    in_service = np.isin(status, IN_SERVICE)
    gen[:nu, 7] = in_service.astype(float)  # out-of-service units (OS, OA) are placed but switched off
    gen[:nu, 8] = avail
    gen[:nu, 9] = 0.0
    for k, t in enumerate(ties):  # a fixed schedule: Pmin = Pmax = the injection (negative for an export)
        gen[nu + k, [0, 1, 5, 6, 7, 8, 9]] = [t["bus"] + 1, t["injection_mw"], 1.0, max(abs(t["injection_mw"]), 1.0),
                                              1.0, t["injection_mw"], t["injection_mw"]]
    tie_fuel = ["dctie"] * len(ties)

    bus = np.zeros((nb, 13))
    bus[:, 0] = np.arange(1, nb + 1)
    bus[:, 1] = 1
    bus[np.unique(gbus[in_service]), 1] = 2
    live_pmax = np.where(in_service, pmax, 0.0)
    nuclear = (fuel == "nuclear") & in_service
    slack = int(gbus[np.argmax(np.where(nuclear, live_pmax, 0))]) if nuclear.any() else int(gbus[np.argmax(live_pmax)])
    gen_rep["in_service"] = {
        "statuses_on": list(IN_SERVICE), "units_on": int(in_service.sum()), "units_off": int((~in_service).sum()),
        "pmax_off_mw": round(float(pmax[~in_service].sum()), 1),
        "off_by_status_mw": {s: round(float(pmax[status == s].sum()), 1) for s in sorted(set(status[~in_service]))}}
    bus[slack, 1] = 3
    bus[:, 2], bus[:, 3] = pd_, qd
    bus[:, 6] = 1
    bus[:, 7] = 1.0
    bus[:, 9] = bkv
    bus[:, 10] = 1
    bus[:, 11], bus[:, 12] = VMAX, VMIN
    branch = np.zeros((len(R), 13))
    branch[:, 0] = R.f.to_numpy() + 1
    branch[:, 1] = R.t.to_numpy() + 1
    branch[:, 2], branch[:, 3], branch[:, 4] = R.r, R.x, R.b
    branch[:, 5] = R.rate
    branch[:, 6] = branch[:, 7] = R.rate * 1.1
    branch[:, 8] = np.where(R.kind == "transformer", 1.0, 0.0)
    branch[:, 10] = 1
    branch[:, 11], branch[:, 12] = -360, 360
    names = B.name.astype(str).tolist()
    banks = size_banks(bus, gen, branch, R.kind.tolist(), list(fuel) + tie_fuel, names)
    gen_name = [f"{p} {g}" for p, g in zip(u["plant_name"], u["generator_id"])] + [f"Tie {t['site']} ({t['neighbour']})"
                                                                                   for t in ties]
    fuel = np.array(list(fuel) + tie_fuel, dtype=object)

    log("dispatch (DC-OPF at studio fuel costs) …")
    disp = dispatch(bus, gen, branch, list(fuel), names, bkv)
    gen[:, 1] = disp.pop("pg")
    log("synthetic reactive compensation (a modelling assumption, not real equipment) …")
    bs, pd2, qd2, react = synthetic_reactive(bus, gen, branch, list(fuel), names, B.lon, B.lat, station, log)
    if react["moved"]:  # load moved off radials that cannot carry it: dispatch again on the new loads
        bus[:, 2], bus[:, 3] = pd2, qd2
        load_rep["moved_by_reactive_rule_mw"] = react["moved_mw"]
        disp = dispatch(bus, gen, branch, list(fuel), names, bkv)
        gen[:, 1] = disp.pop("pg")
    bus[:, 5] = bs  # BS: the synthetic shunts, MVAr at 1 pu
    log(f"  {react['buses_with_shunt']} buses, {react['total_mvar']:,.0f} MVAr synthetic; AC at full load "
        f"{'converges' if react['converged_at_full_load'] else 'does not converge'}; {len(react['moved'])} loads moved")
    node_ids = {n: i for i, n in enumerate(dict.fromkeys(B.node))}
    stn = net.stations.set_index("key")
    sub_names = {}
    for n, i in node_ids.items():
        nm = stn.at[n, "name"] if n in stn.index else None
        sub_names[i] = nm if isinstance(nm, str) and nm else names[int(np.flatnonzero(B.node.to_numpy() == n)[0])].rsplit(" ", 1)[0]
    rep = {
        "hour": h, "footprint": fp.report,
        "loads": load_rep, "generators": gen_rep, "dispatch": disp, "network": net.report, "ties": tie_rep,
        "line_ratings": form1_rep, "bundle_ratings": bundles, "transformer_banks": banks, "synthetic_reactive": react, "enriched": [],
        "inputs": {"extract": paths.describe_extract(ext), "eia860": paths.EIA860.name, "eia861": paths.EIA861.name,
                   "eia930": h["file"], "gazetteer": paths.GAZETTEER.name,
                   **({"population": paths.POPULATION.name} if pop else {})},
    }
    meta = {
        "bus_name": names, "bus_kind": B.kind.tolist(), "bus_node": B.node.tolist(), "bus_lon": B.lon.round(5).tolist(),
        "bus_lat": B.lat.round(5).tolist(), "bus_sub": [node_ids[n] for n in B.node],
        "sub_names": {str(k): v for k, v in sub_names.items()},
        "bus_shunt_synthetic_mvar": np.round(bs, 6).tolist(),  # not to 0.1: that zeroes the smallest shunts
        "branch_kind": R.kind.tolist(), "branch_ckt": R.circuit.astype(str).tolist(), "branch_type": R.type.tolist(),
        "branch_km": R.km.round(2).tolist(), "branch_comp": R.comp.tolist(), "branch_path": R.path.tolist(),
        "gen_fuel": list(fuel), "gen_name": gen_name,
        "gen_nameplate": u["nameplate_mw"].round(2).tolist() + [abs(t["injection_mw"]) for t in ties],
        "gen_plant_code": [int(p) for p in u["plant_id"]] + [0] * len(ties),
        "gen_generator_id": u["generator_id"].astype(str).tolist() + [""] * len(ties),
        "gen_status": list(status) + ["tie"] * len(ties),  # EIA-860 status; OS and OA units are switched off
        "gen_neighbour": [""] * nu + [t["neighbour"] for t in ties],
        "gen_dist_m": np.round(gdist, 0).tolist() + [t["dist_m"] for t in ties],
        "gen_place": list(ghow) + ["nearest station to the converter"] * len(ties),
        "branch_rating_source": rating_source,
        "report": rep,
    }
    _write(out / "ATTRIBUTION.txt", lambda p: p.write_text(ATTRIBUTION))
    (out / "case.json").unlink(missing_ok=True)
    _write(out / "case.npz", lambda p: np.savez_compressed(open(p, "wb"), bus=bus, gen=gen, branch=branch))
    _write(out / "case.json", lambda p: p.write_text(json.dumps(meta, default=_json)))  # last: the completion marker
    rep["built"] = dt.datetime.now().isoformat(timespec="seconds")  # returned, never written into case.json
    rep["build_s"] = round(time.perf_counter() - t0, 1)
    log(f"wrote {out}/case.npz ({nb} buses, {len(R)} branches, {ng} generators) in {rep['build_s']} s")
    return rep


def fleet(lat: np.ndarray, lon: np.ndarray, kv: np.ndarray, station: np.ndarray):
    """ERCOT's EIA-860 fleet through the shared markets layer (`chatlmp_markets.fleet`): operable units of balancing
    authority ERCO, placed on station buses (the plant's voltage within 25 km, else the nearest within 25 km), and the
    G1 check. Returns the placed units (unplaced ones are counted in G1 but not put in the case, PMAX the summer
    capacity else nameplate) and the report."""
    from chatlmp_markets.fleet import eia860 as E860
    from chatlmp_markets.fleet import place as PL

    units = E860.footprint(E860.read_units(paths.EIA860, cache_dir=paths.CACHE), BA)
    placed = PL.place_units(units, lat, lon, kv, station)
    g1 = PL.g1(placed)
    u = placed[placed["bus"] >= 0].reset_index(drop=True)
    summer = u["summer_mw"].to_numpy(float)
    name = u["nameplate_mw"].to_numpy(float)
    u["pmax"] = np.where(np.isfinite(summer) & (summer > 0), summer, np.where(np.isfinite(name), name, 0.0))
    rep = {"source": "EIA-860 operable units of balancing authority ERCO (chatlmp_markets.fleet)", "g1": g1,
           "units_in_case": int(len(u)), "pmax_mw": round(float(u["pmax"].sum()), 1)}
    return u, rep


def owner_ratings(R, ext: Path, bx: np.ndarray, by: np.ndarray, fp) -> tuple[dict, np.ndarray | None, list[str]]:
    """Each overhead line rated by its owner's FERC Form 1 (`form1.utility_ratings`, `form1.rate_lines`; the owner from
    `ownership.line_owners`), the typical table where the owner files none; in place on the branch table. Returns the
    report, the rows Form 1 rated (None without the PUDL file: every line keeps its typical rating) and each branch's
    rating source ("form1:<owner>", "typical: <reason>", "cable table", "transformer")."""
    import pandas as pd

    from . import form1 as F1
    from . import ownership as OW

    cable = R["type"].astype(str).str.contains("cable", case=False).to_numpy()
    kind = np.where(cable, "cable", R["kind"].to_numpy(object))  # cables keep the cable table's rating
    base = ["cable table" if k == "cable" else "transformer" if k == "transformer" else "typical: no Form 1 file"
            for k in kind]
    if not paths.PUDL.is_file():
        return {"status": f"not used: no {paths.PUDL.name} in {paths.PUDL.parent.name}/"}, None, base
    lines = pd.read_parquet(Path(ext) / "lines.parquet", columns=["osm_id", "operator"])
    owner, why, own_rep = OW.line_owners(R, lines, bx, by, fp.counties, fp.utilities)
    ratings, f1_rep = F1.utility_ratings(paths.PUDL, OW.OWNERS)
    typical = {float(k): float(t.mva) for k, t in N.TYPICAL.lines.items()}
    rate, cov = F1.rate_lines(kind, R["kv"].to_numpy(float), R["km"].to_numpy(float), owner, ratings, typical, why)
    rated = np.isfinite(rate)
    R.loc[rated, "rate"] = rate[rated]
    form1 = np.array([o is not None and o in ratings and float(k) in ratings[o]
                      for o, k in zip(owner, R["kv"])]) & (kind == "line")
    source = [f"form1:{o}" if f1 else f"typical: {w or ('owner has no Form 1 lines of this class' if o else 'owner unknown')}"
              if k == "line" else b for o, w, f1, k, b in zip(owner, why, form1, kind, base)]
    return {"method": "each line's owner's Form 1 class rating (owner by OSM operator tag, else the county's largest "
                      "ERCOT utility); the typical table where the owner files no Form 1",
            "ratings": ratings, "owners": f1_rep, "coverage": cov, "ownership": own_rep, "source": F1.ATTRIBUTION}, \
        form1, source


def bundle_ratings(R, ext: Path, skip: np.ndarray | None = None) -> tuple[dict, np.ndarray]:
    """OpenStreetMap's bundle tag (`wires`) on the line ratings, by the shared layer's rule
    (`chatlmp_markets.network.ratings`: a line every way of which is tagged takes its class rating times the tagged
    subconductors over the class's typical ones, the weakest way deciding), in place on the branch table; not on the
    `skip` rows (lines an owner's Form 1 already rated, its median holding its bundles). Returns the report and each
    branch's factor."""
    import pandas as pd
    from chatlmp_markets.network import ratings as RT

    lines = pd.read_parquet(Path(ext) / "lines.parquet", columns=["osm_id", "voltage", "wires"])
    f, covered = RT.factors(R, lines, N.TYPICAL.kv_class)
    if skip is not None:
        f, covered = np.where(skip, 1.0, f), covered & ~skip
    R["rate"] = R["rate"].to_numpy(float) * f
    return RT.report(R, f, covered), np.asarray(f, float)


def size_banks(bus, gen, branch, kinds, fuel, names) -> dict:
    """The shared layer's transformer sizing (`chatlmp_markets.network.transformers.size`: banks per voltage pair
    raised to what the low side serves, never below the core's, which already puts two where the low side has three or
    more circuits), in place on the built arrays once the generators are in."""
    from chatlmp.model.case import Case
    from chatlmp_markets.network import transformers as TX

    c = Case(id="ercot-osm-build", name="build", base_mva=100.0, bus=bus, gen=gen, branch=branch,
             branch_kind=np.asarray(kinds, dtype=object), gen_fuel=list(fuel), bus_names=list(names))
    rep = TX.size(c)
    branch[:] = c.branch
    return rep


def synthetic_reactive(bus, gen, branch, fuel, names, lon, lat, station, log):
    """`reactive.compensate` on the built arrays at the dispatch."""
    from chatlmp.model.case import Case

    from . import reactive as RX

    c = Case(id="ercot-osm-build", name="build", base_mva=100.0, bus=bus.copy(), gen=gen.copy(), branch=branch.copy(),
             bus_names=list(names), gen_fuel=list(fuel), bus_lon=np.asarray(lon, float), bus_lat=np.asarray(lat, float))
    return RX.compensate(c, gen[:, 1].copy(), station, log=log)


def dispatch(bus, gen, branch, fuel, names, bkv) -> dict:
    """The hour's dispatch: a DC-OPF at the studio's fuel-based costs over the built arrays (no unit commitment,
    no contingencies). Returns `pg` and a report."""
    from chatlmp.engine.network import topology
    from chatlmp.engine.opf import solve_dc_opf
    from chatlmp.model.case import Case
    from chatlmp.model.costs import studio_gencost

    c = Case(id="ercot-osm-build", name="build", base_mva=100.0, bus=bus.copy(), gen=gen.copy(), branch=branch.copy(),
             bus_names=list(names), gen_fuel=list(fuel))
    c.gencost = studio_gencost(c)
    c.gencost[np.asarray(fuel, dtype=object) == "dctie", 4:] = 0.0  # ties (fuel "dctie") are fixed schedules: no cost
    r = solve_dc_opf(c, topology(c))
    pg = np.asarray(r.pg, float)
    relaxed = int((np.asarray(r.violation) > 1e-6).sum())
    out = {"status": f"{r.status} only with {relaxed} branch limits relaxed at their penalty" if relaxed else r.status,
           "objective_usd_h": round(float(r.objective), 0), "pg": pg,
           "binding_branches": int((np.asarray(r.mu) > 1e-6).sum()), "violated_branches": relaxed}
    f = np.asarray(fuel, dtype=object)
    for k in RENEWABLE:
        m = f == k
        out.setdefault("curtailed_mw", {})[k] = round(float((gen[m, 8] - pg[m]).sum()), 1)
    out["by_fuel_mw"] = {k: round(float(pg[f == k].sum()), 1) for k in sorted(set(fuel))}
    return out


__all__ = ["build", "dispatch", "DEFAULT_HOUR", "ATTRIBUTION"]
