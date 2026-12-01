"""The Western core: extract, build, assign, ties, slices, solves (`python -m chatlmp_markets.network.west`).

What a build derives from OpenStreetMap goes to `--out`, never into git (the few strings in this package's code that
were written against OpenStreetMap are named in docs/osm-region.md). A market package loads `core/case.npz`,
`slices/<name>/case.npz` and the CSVs here; nothing in this module fetches anything.

**Public inputs.** `Sources` names them, and `load_inputs` reads them from a YAML file with exactly these keys (a
relative path resolves against the YAML's own folder)::

    gpkg: na-power.gpkg                    # OSM power layers, read-only (anything osm_region.source.open_source reads)
    eia860: eia8602025.zip                 # EIA-860 (its 2___Plant_Y<year>.xlsx is read; the .xlsx itself also works)
    eia861: f8612025.zip                   # EIA-861 (its Sales_Ult_Cust_<year>.xlsx is read; the .xlsx itself also works)
    eia930: [EIA930_INTERCHANGE_2026_Jul_Dec.csv]    # EIA-930 BA-to-BA interchange files
    census_counties: 2025_Gaz_counties_national.zip  # the Census county gazetteer
    footprints: footprints.geojson         # optional: a cache of the footprint polygons

EIA's files and the Census gazetteer are public domain. The footprint polygons (`network.footprints`) are drawn from
EIA-861's service territories over the gazetteer's counties; `footprints`, when given, is read instead when it exists
and written when it does not (delete it to draw them again). Every build writes them to `<out>/footprints.geojson`.
A build that read them from the named file lists `footprints` under `replaced` in `report.json`: the packer cannot tell
where such a file came from, so it refuses that build, as it refuses an enriched one. `report.json`'s `inputs` gives
each public input's file name and year.

**Local enrichment.** CAISO's own files (its constraint IDs and its node list) are not public inputs: its terms do not
allow them, or what is derived from them, to be republished. A user who downloaded them can add them on their own machine
with `load_enrich` (a YAML with `caiso_constraints` and/or `caiso_nodes`) and `build(..., enrich=...)`::

    caiso_constraints: nomogram.zip        # a CSV (or a zip holding one) with NOMOGRAM_ID
    caiso_nodes: nodes.zip                 # a CSV (or a zip holding one) with NODE

They add CISO records (`evidence.caiso_constraint_records`, `caiso_pnode_records`) and the WEIM transfer paths of the
tie check (`evidence.transfer_pairs`). `report.json`'s `enriched` lists the keys used (`[]` for a public build). **An
enriched build is local only and must never be published**: the release packer refuses one.
"""
from __future__ import annotations

import importlib
import json
import zipfile
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
import shapely
from pyproj import Transformer

from chatlmp.model.case import BUS_AREA, ZONE
from chatlmp.osm_region.case import summary, to_case, write_case
from chatlmp.osm_region.network import build_network, geoms, parse_volts, to_lonlat
from chatlmp.osm_region.region import non_ac_mask
from chatlmp.osm_region.source import extract, open_source

from ..._atomic import write_atomic
from ...nodes.areas import Assignment, ties
from .. import provenance as PV
from .assign import areas_frame, plant_prior, propagate, resolve, rings_from, summarize, weak_prior_rings
from .evidence import (Stations, caiso_constraint_records, caiso_pnode_records, eia860_plants, eia860_records, eia861_utilities, state_of_stations,
                       transfer_pairs, utility_records)
from .region import DC_LINKS, KV_CLASSES, MARKET_AREA, SPP_WEST, EDAM, prepare_extract, west_config
from .evidence import BA_EXTENT, GENERATION_ONLY
from .slices import SLICES, UNASSIGNED, slice_case, solve_dc
from .ties import branch_rows, check, interchange, pair_table, published_pairs, rollup, seams

DC_REACH_KM = 8.0
INPUT_KEYS = ("gpkg", "eia860", "eia861", "eia930", "census_counties", "footprints")
OPTIONAL_INPUTS = frozenset({"footprints"})
ENRICH_KEYS = ("caiso_constraints", "caiso_nodes")
# the footprints the polygon tier reads, and the groups `coverage` clips the route-km to
FOOTPRINT_AREAS = ("CISO", "PACE", "PACW", "PGE", "WACM", "WAUW")
COVERAGE_GROUPS = {"CISO": ("CISO",), "PACE+PACW+PGE": ("PACE", "PACW", "PGE"), "WACM+WAUW": ("WACM", "WAUW")}


@dataclass
class Sources:
    """The public inputs (module docstring); paths as strings."""
    gpkg: str
    eia860: str  # EIA-860's zip, or its 2___Plant_Y<year>.xlsx
    eia861: str  # EIA-861's zip, or its Sales_Ult_Cust_<year>.xlsx (the footprints need the zip, or a `footprints` cache)
    eia930: list[str]
    census_counties: str  # the Census county gazetteer (zip)
    footprints: str | None = None  # a GeoJSON cache of the footprint polygons


def _read_yaml(path: str | Path) -> tuple[dict, Path]:
    import yaml

    p = Path(path)
    d = yaml.safe_load(p.read_text())
    if not isinstance(d, dict):
        raise ValueError(f"{p}: expected a mapping of input names to paths")
    return d, p.resolve().parent


def _resolve(base: Path, value) -> str:
    p = Path(str(value)).expanduser()
    return str(p if p.is_absolute() else base / p)


def load_inputs(path: str | Path) -> Sources:
    """The public inputs from a YAML file (module docstring). Any key but `INPUT_KEYS` is refused, by name: CAISO's files
    and footprint polygons of other origin are not public inputs (`--enrich` takes the former, locally)."""
    d, base = _read_yaml(path)
    extra = [k for k in d if k not in INPUT_KEYS]
    if extra:
        raise ValueError(f"{path}: {', '.join(map(str, extra))} is not a public input (the public inputs are {', '.join(INPUT_KEYS)}); "
                         "an ISO's own files are a local enrichment: pass them with --enrich LOCAL.yaml, never in the public inputs")
    missing = [k for k in INPUT_KEYS if k not in OPTIONAL_INPUTS and not d.get(k)]
    if missing:
        raise ValueError(f"{path}: missing {', '.join(missing)}")
    eia930 = d["eia930"] if isinstance(d["eia930"], list) else [d["eia930"]]
    return Sources(gpkg=_resolve(base, d["gpkg"]), eia860=_resolve(base, d["eia860"]), eia861=_resolve(base, d["eia861"]),
                   eia930=[_resolve(base, p) for p in eia930], census_counties=_resolve(base, d["census_counties"]),
                   footprints=_resolve(base, d["footprints"]) if d.get("footprints") else None)


def load_enrich(path: str | Path) -> dict[str, str]:
    """The local enrichment from a YAML file: `caiso_constraints` and/or `caiso_nodes` (module docstring), relative paths
    against the YAML's folder. Any other key is refused."""
    d, base = _read_yaml(path)
    return check_enrich({k: _resolve(base, v) for k, v in d.items() if v}, where=str(path))


def check_enrich(enrich: Mapping[str, str] | None, where: str = "enrich") -> dict[str, str]:
    """`enrich` as a plain dict, after refusing any key but `ENRICH_KEYS`."""
    enrich = dict(enrich or {})
    extra = [k for k in enrich if k not in ENRICH_KEYS]
    if extra:
        raise ValueError(f"{where}: {', '.join(map(str, extra))} is not an enrichment (known: {', '.join(ENRICH_KEYS)})")
    return {k: str(v) for k, v in enrich.items() if v}


def _footprints_module():
    return importlib.import_module("..footprints", __package__)


def footprint_polygons(sources: Sources, out: Path | None = None, log=print) -> dict:
    """Area → footprint geometry (lon/lat) for `FOOTPRINT_AREAS`: read from `sources.footprints` when that file exists,
    else drawn by `network.footprints.build` from EIA-861 and the gazetteer (and then cached there when it is named).
    Written to `<out>/footprints.geojson`."""
    fp = _footprints_module()
    cache = Path(sources.footprints) if sources.footprints else None
    if cache is not None and cache.is_file():
        log(f"footprints: {cache.name} (cached)")
        polys = fp.read_geojson(cache)
    else:
        if str(sources.eia861).lower().endswith(".xlsx"):
            raise ValueError("the footprints are drawn from EIA-861's zip (its service territories): give `eia861` as the zip, "
                             "or a `footprints` GeoJSON")
        log("footprints: drawing from EIA-861 and the gazetteer …")
        polys = fp.build(sources.eia861, sources.census_counties, list(FOOTPRINT_AREAS))
        if cache is not None:
            cache.parent.mkdir(parents=True, exist_ok=True)
            fp.write_geojson(polys, cache)
    polys = {a: g for a, g in polys.items() if a in FOOTPRINT_AREAS}
    if out is not None:
        Path(out).mkdir(parents=True, exist_ok=True)
        fp.write_geojson(polys, Path(out) / "footprints.geojson")
    return polys


def _write_json(path: Path, obj) -> None:
    text = json.dumps(obj, indent=1, default=str)
    write_atomic(path, lambda t: t.write_text(text))


def _read_column(path: str, column: str) -> list[str]:
    if path.endswith(".zip"):
        with zipfile.ZipFile(path) as z:
            name = next(n for n in z.namelist() if n.endswith(".csv"))
            df = pd.read_csv(z.open(name), usecols=[column])
    else:
        df = pd.read_csv(path, usecols=[column])
    return df[column].dropna().astype(str).unique().tolist()


def stations_frame(net, cfg) -> Stations:
    s = net.stations
    lon, lat = to_lonlat(s["x"].to_numpy(float), s["y"].to_numpy(float), cfg.crs)
    keys_with_kv = net.buses.groupby("node").kv.agg(lambda v: tuple(sorted(set(v.astype(float)), reverse=True)))
    f = pd.DataFrame({"key": s["key"], "name": s["name"], "lon": lon, "lat": lat,
                      "kvs": [keys_with_kv.get(k, tuple(v)) for k, v in zip(s["key"], s["kvs"])],
                      "operators": s["operators"].fillna("")})
    return Stations(f[f.key.isin(set(net.buses.node))].reset_index(drop=True))


def way_operators(net, ext) -> dict[str, Counter]:
    """Station → {OSM `operator` tag: how many lines carrying it reach the station}."""
    op = dict(zip(ext.lines["osm_id"].astype(int), ext.lines["operator"].fillna("")))
    node = net.buses.node.to_numpy(object)
    out: dict[str, Counter] = {}
    for r in net.branches.itertuples():
        if r.kind != "line" or not isinstance(r.ways, str):
            continue
        tags = {op.get(int(w), "") for w in r.ways.split(";") if w.strip().lstrip("-").isdigit()} - {""}
        for n in (node[r.f], node[r.t]):
            for tag in tags:
                out.setdefault(n, Counter())[tag] += 1
    return out


def map_dc_links(case) -> list[dict]:
    """Each DC link's ends → a bus of the nearest station within `DC_REACH_KM` (None when there is none): the station of
    the nearest bus (`bus_sub`; without it, the buses at that bus's own point), and its highest-voltage bus. The
    converter's yard is the station at the end, so a bigger station a few km off never takes the schedule. `dist_km` and
    `kv` per end are the evidence."""
    from .evidence import _metres
    from scipy.spatial import cKDTree

    xy = _metres(case.bus_lon, case.bus_lat)
    tree = cKDTree(xy)
    kv = case.bus[:, 9]
    sub = getattr(case, "bus_sub", None)
    out = []
    for link in DC_LINKS:
        buses, dist, kvs = [], [], []
        for e in link.ends:
            at = _metres(np.array([e.lon]), np.array([e.lat]))[0]
            near = tree.query_ball_point(at, DC_REACH_KM * 1000)
            if near:
                d = {b: float(np.hypot(*(xy[b] - at))) for b in near}
                first = min(near, key=lambda b: (d[b], b))
                same = [b for b in near if (sub[b] == sub[first] if sub is not None else np.array_equal(xy[b], xy[first]))]
                best = max(same, key=lambda b: (kv[b], -d[b], -b))
                buses.append(int(best))
                dist.append(round(d[best] / 1000, 2))
                kvs.append(float(kv[best]))
            else:
                buses.append(None)
                dist.append(None)
                kvs.append(None)
        out.append({"name": link.name, "kind": link.kind, "rating_mw": link.rating_mw, "ends": [e.label for e in link.ends], "buses": buses,
                    "dist_km": dist, "kv": kvs, "note": link.note})
    return out


def clipped_route_km(ext, net, cfg, polygon) -> tuple[dict, dict]:
    """(route-km of the network's OSM ways, route-km of every AC way at `min_kv` and up with a voltage tag), each clipped to
    a lon/lat polygon, by the way's highest class: a network-against-raw-OSM ratio on one method. A way the
    network filled a voltage for by continuity counts on the left only, so a class can exceed 100%."""
    to_m = Transformer.from_crs(4326, cfg.crs, always_xy=True)
    poly = shapely.transform(polygon, lambda c: np.column_stack(to_m.transform(c[:, 0], c[:, 1])))
    in_net = {int(w) for row in net.branches["ways"].dropna() for w in str(row).split(";") if str(w).strip().lstrip("-").isdigit()}
    L = ext.lines[~non_ac_mask(ext.lines)]
    km = shapely.length(shapely.intersection(geoms(L), poly)) / 1000.0
    netk: dict[str, float] = {}
    raw: dict[str, float] = {}
    for osm, v, k in zip(L["osm_id"].astype(int), L["voltage"], km):
        volts = parse_volts(v)
        c = cfg.params.kv_class(max(volts)) if volts and max(volts) / 1000 >= cfg.min_kv else None
        if not c:
            continue
        raw[f"{c:g}"] = raw.get(f"{c:g}", 0.0) + float(k)
        if osm in in_net:
            netk[f"{c:g}"] = netk.get(f"{c:g}", 0.0) + float(k)
    return ({k: round(v, 1) for k, v in sorted(netk.items(), key=lambda kv: -float(kv[0]))},
            {k: round(v, 1) for k, v in sorted(raw.items(), key=lambda kv: -float(kv[0]))})


def build(sources: Sources, out: Path, *, enrich: Mapping[str, str] | None = None, refresh: bool = False, log=print) -> dict:
    """Extract from `sources.gpkg` (read-only; kept under `out/core/extract`), then `run`. `enrich`: the local enrichment
    (module docstring); an enriched build is local only and must never be published."""
    enrich = check_enrich(enrich)
    out = Path(out)
    (out / "core").mkdir(parents=True, exist_ok=True)
    log("extract …")
    ext = extract(open_source(sources.gpkg), west_config(), out=out / "core", refresh=refresh, log=log)
    return run(ext, sources, out, enrich=enrich, log=log)


def agreement(assignment: Mapping[str, Assignment], st: Stations, state: Mapping[str, str]) -> dict:
    """Where a station has both a record-tier answer and an OSM operator tag that names a BA: how often the two agree."""
    from .assign import _operator_areas

    f = st.frame.set_index("key")
    agree, differ = 0, 0
    examples: list = []
    for k, a in assignment.items():
        if a.tier == "record" and a.assigned and k in f.index:
            areas = _operator_areas(f.at[k, "operators"], state.get(k), float(f.at[k, "lat"]), float(f.at[k, "lon"]))
            if not areas:
                continue
            if a.area in areas:
                agree += 1
            else:
                differ += 1
                if len(examples) < 30:
                    examples.append({"station": f.at[k, "name"], "record": a.area, "operator": sorted(areas), "sources": list(a.sources)})
    return {"both": agree + differ, "agree": agree, "disagree": differ, "agree_pct": round(100 * agree / max(agree + differ, 1), 1), "examples": examples}


def run(ext, sources: Sources, out: Path, *, enrich: Mapping[str, str] | None = None, specs=SLICES, cfg_overrides: dict | None = None,
        log=print) -> dict:
    """The build from an `Extract` on: network, assignment, ties, slices, and every output under `out`. Without `enrich`
    no CAISO file is read (module docstring)."""
    enrich = check_enrich(enrich)
    enriched = [k for k in ENRICH_KEYS if k in enrich]
    # footprints read from a file the user named, rather than drawn from EIA-861 and the gazetteer, make a local build
    replaced = ["footprints"] if sources.footprints and Path(sources.footprints).is_file() else []
    inputs = PV.inputs({k: getattr(sources, k) for k in ("gpkg", "eia860", "eia861", "eia930", "census_counties")},
                       ("gpkg", "eia860", "eia861", "eia930", "census_counties"))
    out = Path(out)
    (out / "core").mkdir(parents=True, exist_ok=True)
    if enriched:
        log(f"enriched with {', '.join(enriched)}: this build is local only and must never be published")
    ext, keep = prepare_extract(ext)
    cfg = west_config(keep, **(cfg_overrides or {}))
    log(f"network … ({len(keep)} converter yards kept)")
    net = build_network(ext, cfg, log=log)
    case = to_case(net, cfg, ext, case_id="osm-west")
    from .. import ratings as RT

    rating_report = RT.apply(case, net.branches, ext.lines, cfg.params.kv_class)
    log(f"ratings: {rating_report['covered_lines']} of {rating_report['lines']} lines rated by their OSM bundle "
        f"({rating_report['covered_km_share']:.1%} of line km), {rating_report['changed_lines']} changed")
    from .. import transformers as TX

    bank_report = TX.size(case)
    log(f"transformer banks: {bank_report['banks_before']} → {bank_report['banks_after']} "
        f"({bank_report['raised']} of {bank_report['pairs']} station pairs raised)")
    log("evidence …")
    plants = eia860_plants(sources.eia860)
    utilities = eia861_utilities(sources.eia861)
    st = stations_frame(net, cfg)
    state = state_of_stations(plants, st)
    site_records = eia860_records(plants, st)
    nodes: list[str] | None = None
    if "caiso_constraints" in enrich:
        site_records += caiso_constraint_records(_read_column(enrich["caiso_constraints"], "NOMOGRAM_ID"), st, state)
    if "caiso_nodes" in enrich:
        nodes = _read_column(enrich["caiso_nodes"], "NODE")
        site_records += caiso_pnode_records(nodes, st, state)
    sited = {r.station for r in site_records}  # a plant or a CAISO bus at the station outranks a statewide utility mapping
    records = site_records + [r for r in utility_records(utilities, st, state) if r.station not in sited]
    footprints = footprint_polygons(sources, out, log=log)
    polygons = {**weak_prior_rings(), **rings_from(footprints)}
    res = resolve(st, records, polygons, state, line_operators=way_operators(net, ext))
    branches, rates = branch_rows(net)
    log(f"assignment: {res.counts['by_tier']} conflicts {res.counts['conflicts']}")
    node_pos = dict(zip(net.buses.node, zip(net.buses.lon.astype(float), net.buses.lat.astype(float))))
    assignment = propagate(plant_prior(res.assignment, plants, st), branches, node_pos)
    summ = summarize(assignment, records)
    summ["before_weak_steps"] = res.counts["by_tier"]
    summ["record_vs_operator"] = agreement(assignment, st, state)
    log(f"assignment final: {summ['by_tier']} conflicts {summ['conflicts']}")
    # areas onto the case
    names = sorted({a.area for a in assignment.values() if a.area})
    idx = {a: i + 1 for i, a in enumerate(names)}
    unassigned_code = len(names) + 1
    area = np.array([idx.get(assignment[n].area, unassigned_code) if n in assignment and assignment[n].area else unassigned_code for n in net.buses.node])
    case.bus[:, BUS_AREA] = case.bus[:, ZONE] = area
    case.area_names = {**{v: k for k, v in idx.items()}, unassigned_code: UNASSIGNED}
    write_case(case, out / "core")
    area_of_bus = np.array([case.area_names[int(a)] for a in area], dtype=object)
    areas_frame(assignment).to_csv(out / "assignment.csv", index=False)
    # ties
    report = ties(branches, assignment)
    pairs = pair_table(report, rates)
    pairs.to_csv(out / "ties_by_pair_kv.csv", index=False)
    links = map_dc_links(case)
    dc_rows = []
    dc_pairs: dict[tuple[str, str], float] = {}
    for d in links:
        link = next(l for l in DC_LINKS if l.name == d["name"])
        aa = [e.area or (None if b is None else area_of_bus[b]) for e, b in zip(link.ends, d["buses"])]
        d["areas"], d["east"] = aa, link.east
        dc_rows.append({**{k: d[k] for k in ("name", "kind", "rating_mw", "dist_km", "kv", "note")}, "ends": "/".join(d["ends"]), "areas": "/".join(str(a) for a in aa),
                        "east": link.east})
        if link.east and aa[0] and aa[0] != UNASSIGNED:
            p = tuple(sorted((rollup(aa[0]), link.east)))
            dc_pairs[p] = dc_pairs.get(p, 0.0) + d["rating_mw"]
        if d["kind"] == "internal" and aa[0] and aa[1] and UNASSIGNED not in aa and rollup(aa[0]) != rollup(aa[1]):
            p = tuple(sorted((rollup(aa[0]), rollup(aa[1]))))
            dc_pairs[p] = dc_pairs.get(p, 0.0) + d["rating_mw"]
    pd.DataFrame(dc_rows).to_csv(out / "dc_links.csv", index=False)
    pub = published_pairs(interchange(sources.eia930), set(BA_EXTENT) | GENERATION_ONLY | {"SWPW", "SWPP", "SPC"})
    pub.to_csv(out / "eia930_pairs.csv", index=False)
    tie_check = check(pairs, pub, dc_pairs, None if nodes is None else transfer_pairs(nodes))
    tie_check.to_csv(out / "tie_check.csv", index=False)
    seams(pairs, SPP_WEST).to_csv(out / "ties_spp_west_seams.csv", index=False)
    cov = coverage(ext, net, cfg, footprints, assignment, case, area_of_bus)
    _write_json(out / "coverage.json", cov)
    # slices
    slice_reports = {}
    for spec in specs:
        sc, rep = slice_case(case, area_of_bus, spec, links)
        d = out / "slices" / spec.name
        write_case(sc, d)
        rep["dc"] = solve_dc(sc)
        rep["summary_kv"] = pd.Series(sc.bus[:, 9]).round().value_counts().sort_index(ascending=False).astype(int).to_dict()
        rep["enriched"] = enriched  # beside the slice too, so a packer reading one slice folder sees it
        _write_json(d / "report.json", rep)
        slice_reports[spec.name] = rep
        log(f"slice {spec.name}: {rep['buses']} buses, {rep['equivalents']} equivalents, islands {rep['dc']['islands']}, exactness {rep['exactness']}")
    # each market's physical-branches case (`<name>-ac`; AC does not converge on it yet): its areas in full, physical branches only, every other area cut at its
    # ties with the core's flows as fixed injections (`network.slices.ac_spec`, the one rule for both interconnections)
    from ..slices import SliceSpec as CutSpec, ac_areas, ac_spec, build_slice, connector_buses

    for spec in specs:
        cut = ac_spec(CutSpec(spec.name, tuple(sorted(spec.detailed))), set(area_of_bus))
        areas_ac, joins = ac_areas(case, area_of_bus, cut.detail)
        sc, srep, sx = build_slice(case, cut, areas_ac, tol=0.0, max_per_bus=1000)
        sc.meta.setdefault("slice", {})["connectors"] = int(len(joins))
        sc.meta["slice"]["connector_buses"] = connector_buses(sx["R"], joins)
        d = out / "slices" / cut.name
        write_case(sc, d)
        rep = {"name": cut.name, "note": cut.note, "buses": int(sc.nb), "branches": int(sc.branch.shape[0]),
               "connectors": int(len(joins)), "equivalents": int(srep.equivalent_branches), "flow_error_mw": float(srep.flow_error_mw),
               "islands": int(srep.islands), "dc": solve_dc(sc), "enriched": enriched}
        _write_json(d / "report.json", rep)
        slice_reports[cut.name] = rep
        log(f"slice {cut.name}: {rep['buses']} buses, {rep['equivalents']} equivalents, flow err {rep['flow_error_mw']:.1f} MW, islands {rep['islands']}")
    final = {"enriched": enriched, "inputs": inputs, "replaced": replaced, "ratings": rating_report, "transformers": bank_report,
             "core": {**net.report, "summary": summary(net), "dc": solve_dc(case), "buses": int(case.nb), "branches": int(case.branch.shape[0])},
             "assignment": summ, "tie_status": tie_check.status.value_counts().to_dict(),
             "ties": {"internal_branches": report.internal, "ties": len(report.ties), "weak_ties": sum(t.weak for t in report.ties),
                      "unresolved": len(report.unresolved)}, "slices": slice_reports, "dc_links": dc_rows}
    _write_json(out / "report.json", final)
    return final


def coverage(ext, net, cfg, footprints: Mapping[str, shapely.Geometry], assignment, case, area_of_bus) -> dict:
    """Route-km of the network against raw OSM inside each `COVERAGE_GROUPS` footprint (`footprint_polygons`; a group with
    no footprint is listed under `footprint_missing`), and circuit-km and substations by area."""
    out: dict = {"route_km_by_class_in_seed": {}, "circuit_km_by_area_class": {}, "circuit_km_by_area_class_strict": {},
                 "substations_by_area": {}, "substations_by_area_strict": {}, "footprint_missing": []}
    for name, group in COVERAGE_GROUPS.items():
        parts = [footprints[a] for a in group if footprints.get(a) is not None and not shapely.is_empty(footprints[a])]
        out["footprint_missing"] += [a for a in group if footprints.get(a) is None or shapely.is_empty(footprints[a])]
        g = shapely.make_valid(shapely.union_all(parts))
        netk, raw = clipped_route_km(ext, net, cfg, g)
        out["route_km_by_class_in_seed"][name] = {"network": netk, "raw_osm_ac_tagged": raw}
    node = net.buses.node.to_numpy(object)
    lines = net.branches[net.branches.kind == "line"]
    area_a = [assignment.get(node[r.f]) for r in lines.itertuples()]
    area_b = [assignment.get(node[r.t]) for r in lines.itertuples()]
    rows: dict = {}
    strict: dict = {}
    for r, a, b in zip(lines.itertuples(), area_a, area_b):
        aa = a.area if a is not None else None
        bb = b.area if b is not None else None
        if not aa and not bb:
            continue
        for x, wk in ((aa, a), (bb, b)):
            if not x:
                continue
            rows.setdefault(x, {}).setdefault(f"{r.kv:g}", 0.0)
            rows[x][f"{r.kv:g}"] += float(r.km) * (0.5 if bb else 1.0) if aa and bb else float(r.km)
            if wk and not wk.weak:
                strict.setdefault(x, {}).setdefault(f"{r.kv:g}", 0.0)
                strict[x][f"{r.kv:g}"] += float(r.km) * (0.5 if bb else 1.0) if aa and bb else float(r.km)
    out["circuit_km_by_area_class"] = rows
    out["circuit_km_by_area_class_strict"] = strict
    stn = net.buses[net.buses.kind.isin(["station", "unmapped-station"])]
    seen: dict = {}
    for n in stn.node.unique():
        a = assignment.get(n)
        if a is None or not a.area:
            continue
        seen.setdefault(a.area, []).append(a.weak)
    out["substations_by_area"] = {k: len(v) for k, v in seen.items()}
    out["substations_by_area_strict"] = {k: int(len(v) - sum(v)) for k, v in seen.items()}
    return out


__all__ = ["Sources", "load_inputs", "load_enrich", "check_enrich", "footprint_polygons", "build", "run", "agreement", "map_dc_links",
           "stations_frame", "way_operators", "clipped_route_km", "coverage", "INPUT_KEYS", "ENRICH_KEYS", "FOOTPRINT_AREAS"]
