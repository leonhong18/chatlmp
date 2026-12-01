"""The Eastern Interconnection build from public sources: core, area assignment, ties, slices and the gate.

    python -m chatlmp_markets.network.east_build all --inputs PUBLIC.yaml [--enrich LOCAL.yaml] --out OUT

Stages run in order (`STAGES`): `core` (the OSM region build, with ERCOT cut by its drawn footprint), `assign` (the
footprints, evidence and area decisions), `ties`, `slices` (the reduced rings) and `gate` (the N1 checks).

The inputs file names every source by path, relative paths resolving against its folder; nothing in this package knows
where a dataset lives. It may name public sources only (`PUBLIC_INPUTS`): the OpenStreetMap GeoPackage, EIA-860, EIA-861
and EIA-930, the Census county gazetteer, the operator table (the packaged `regions/operator_rules.csv` by default), a
yardsticks table and a cached footprints file. Anything else is refused: no ISO file and no ERCOT case feeds this build.
The GeoPackage must carry two columns the core's reader does not need: `ref_eia` on `power_plant` (OpenStreetMap's
`ref:EIA` tag) and `country` on the two substation layers; an `.osm.pbf` has neither, so this build reads a GeoPackage
only. `run_report.json` records each input's file name and year (`inputs`), and under `replaced` any asset-shaping
table taken from the user instead of the package (`replaced_tables`): the release packer refuses such a build.

`--enrich LOCAL.yaml` adds the ISO files a user downloaded (`enrich`): their evidence joins the record tier, and the
gate runs the checks that read them. An enriched build is for the user's own machine and must never be published: its
`run_report.json` lists the ISO inputs it used under `enriched` (an empty list otherwise), and the release packer
refuses a build whose `enriched` is not empty.

Outputs go under OUT only: `core/`, `assignment/` (with `footprints.geojson` and `decisions.parquet`), `ties/`,
`slices/<name>/`, `gate/`, and `run_report.json`. What a build derives from OpenStreetMap stays under OUT, never in
git, and carries the ODbL's attribution and share-alike terms (the few strings in this package's code that were written
against OpenStreetMap are named in docs/osm-region.md).
"""
from __future__ import annotations

import argparse
import collections
import json
import re
import sqlite3
import sys
import time
from collections.abc import Mapping
from importlib.resources import files
from pathlib import Path

import numpy as np
import pandas as pd

from .._atomic import write_atomic

from chatlmp.engine.dcpf import dc_power_flow
from chatlmp.engine.network import topology
from chatlmp.model.case import BUS_AREA, ZONE
from chatlmp.osm_region import dc_check, to_case, write_case

from . import assign as A, east, east_evidence as EV, enrich as ENR, gate as G, provenance as PV, slices as SL

STAGES = ("core", "assign", "ties", "slices", "gate")

# The keys an inputs file may give: public sources and build settings, nothing else.
PUBLIC_INPUTS = ("gpkg", "census_counties", "eia860", "eia861", "eia930", "operator_rules", "yardsticks", "footprints",
                 "equiv_tol", "equiv_max_per_bus", "keep_converters")
PATH_INPUTS = ("gpkg", "census_counties", "eia860", "eia861", "eia930", "operator_rules", "yardsticks", "footprints")
ASSIGN_INPUTS = ("census_counties", "eia860", "eia861")  # what the `assign` stage needs beyond the GeoPackage
OPERATOR_RULES = "regions/operator_rules.csv"
# The areas whose footprints the polygon tier, the Ontario test and the gate's coverage use.
FOOTPRINT_AREAS = ("PJM", "MISO", "SPP", "NYISO", "IESO", "AECI", "SPA")


def check_inputs(inputs: Mapping, where: str = "inputs") -> None:
    """Refuses any key outside `PUBLIC_INPUTS`, and an inputs mapping without the GeoPackage."""
    if not isinstance(inputs, Mapping):
        raise ValueError(f"{where}: expected a mapping of {', '.join(PUBLIC_INPUTS)}")
    for key in inputs:
        if key not in PUBLIC_INPUTS:
            raise ValueError(f"{where}: {key!r} is not a public input of the East build (allowed: {', '.join(PUBLIC_INPUTS)}). "
                             "ISO files go to the local enrichment step (--enrich LOCAL.yaml), which never feeds a published build")
    if not inputs.get("gpkg"):
        raise ValueError(f"{where}: 'gpkg' (the OpenStreetMap GeoPackage) is required")


def load_inputs(path: str | Path) -> dict:
    """The public inputs file (YAML): `PUBLIC_INPUTS` keys only, relative paths resolved against its folder."""
    import yaml

    path = Path(path)
    d = yaml.safe_load(path.read_text()) or {}
    check_inputs(d, str(path))
    out = dict(d)
    for k in PATH_INPUTS:
        if out.get(k):
            p = Path(str(out[k])).expanduser()
            out[k] = str(p if p.is_absolute() else path.parent / p)
    return out


def packaged_operator_rules() -> Path:
    return Path(str(files("chatlmp_markets.network").joinpath(OPERATOR_RULES)))


def operator_rules_path(inputs: Mapping) -> Path:
    """The operator table: `inputs["operator_rules"]`, else the packaged one (unverified heuristics, labelled so)."""
    if inputs.get("operator_rules"):
        return Path(inputs["operator_rules"])
    return packaged_operator_rules()


def replaced_tables(inputs: Mapping) -> list[str]:
    """The asset-shaping tables these inputs take from the user instead of the package (`network.provenance`): an
    operator table that differs from the packaged one, footprints read from a file, extra converter stations. A build
    with any is local: the release packer refuses it."""
    out = []
    if inputs.get("operator_rules") and not PV.same_file(inputs["operator_rules"], packaged_operator_rules()):
        out.append("operator_rules")
    if inputs.get("footprints"):
        out.append("footprints")
    if list(inputs.get("keep_converters") or ()):
        out.append("keep_converters")
    return out


def _need(inputs: Mapping, keys, stage: str) -> None:
    missing = [k for k in keys if not inputs.get(k)]
    if missing:
        raise ValueError(f"the {stage} stage needs {', '.join(missing)} in the inputs file")


# ---- GeoPackage reads -----------------------------------------------------------------------------------------------
GPKG_ENVELOPE = (0, 32, 48, 48, 64)  # bytes of envelope by the header's indicator


def _wkb(blob: bytes) -> bytes:
    """The WKB inside a GeoPackage geometry blob (header: 'GP', version, flags, srs id, then an optional envelope)."""
    if blob[:2] != b"GP":
        raise ValueError("not a GeoPackage geometry blob")
    return blob[8 + GPKG_ENVELOPE[(blob[3] >> 1) & 0b111]:]


def _osm_refs(gpkg: Path) -> pd.DataFrame:
    """OSM power plants that carry an EIA plant code: `ref_eia`, `lon`, `lat`."""
    import shapely

    con = sqlite3.connect(f"file:{gpkg}?mode=ro&immutable=1", uri=True)
    rows = con.execute("SELECT ref_eia, geom FROM power_plant WHERE ref_eia IS NOT NULL").fetchall()
    g = shapely.from_wkb([_wkb(r[1]) for r in rows])
    c = shapely.centroid(g)
    return pd.DataFrame({"ref_eia": [r[0] for r in rows], "lon": shapely.get_x(c), "lat": shapely.get_y(c)})


def _country_refs(gpkg: Path) -> pd.DataFrame:
    """OSM substations with the GeoPackage's country label: `country`, `lon`, `lat`."""
    import shapely

    con = sqlite3.connect(f"file:{gpkg}?mode=ro&immutable=1", uri=True)
    rows = []
    for t in ("power_substation_polygon", "power_substation_point"):
        rows += con.execute(f'SELECT country, geom FROM "{t}" WHERE country IS NOT NULL').fetchall()
    g = shapely.centroid(shapely.from_wkb([_wkb(r[1]) for r in rows]))
    return pd.DataFrame({"country": [r[0] for r in rows], "lon": shapely.get_x(g), "lat": shapely.get_y(g)})


# ---- footprints and areas -------------------------------------------------------------------------------------------
def footprint_polygons(inputs: Mapping, out: Path, log=print) -> dict:
    """The market footprints (lon/lat) for `FOOTPRINT_AREAS`: read from `inputs["footprints"]` when given, else built
    from EIA-861 and the Census gazetteer (`footprints.build`); written to `assignment/footprints.geojson` either way."""
    import shapely

    from . import footprints as FP

    if inputs.get("footprints"):
        polys = dict(FP.read_geojson(Path(inputs["footprints"])))
        log(f"footprints read: {sorted(polys)}")
    else:
        _need(inputs, ("eia861", "census_counties"), "assign")
        polys = dict(FP.build(Path(inputs["eia861"]), Path(inputs["census_counties"]), FOOTPRINT_AREAS))
        log(f"footprints built: {sorted(polys)}")
    # ERCOT is cut from this region (`east.ercot_cut`), so no footprint reaches into it. EIA-861 places some Texas
    # counties in SPP or MISO by sales that ERCOT's own network serves (its retail market reports sales by retailer);
    # left in, they would count ERCOT's raw OpenStreetMap km against SPP's and MISO's N1.
    ercot = east.ercot_polygon()
    polys = {k: shapely.make_valid(shapely.difference(shapely.make_valid(g), ercot)) for k, g in polys.items()}
    d = Path(out) / "assignment"
    d.mkdir(parents=True, exist_ok=True)
    write_atomic(d / "footprints.geojson", lambda t: FP.write_geojson(polys, t))
    return polys


def assign_areas(net, ext, inputs: Mapping, out: Path, polygons: Mapping[str, object], *, enrich: Mapping | None = None, log=print):
    """Evidence and decisions for every network node; writes `assignment/` and per-market evidence tables. `polygons` are
    the footprints (lon/lat); `enrich`, the local ISO files (`enrich.load_enrich`), adds their record-tier evidence."""
    _need(inputs, ASSIGN_INPUTS, "assign")
    gpkg = Path(inputs["gpkg"])
    nodes = EV.station_frame(net.stations, net.buses)
    node_of_bus = net.buses["node"].to_numpy(object)
    # states
    lon, lat = nodes["lon"].to_numpy(float), nodes["lat"].to_numpy(float)
    canada = EV.country_mask(lon, lat, _country_refs(gpkg))
    states_arr = EV.state_of(lon, lat, EV.load_counties(Path(inputs["census_counties"])), canada=canada)
    ontario = polygons.get("IESO")
    states = {k: (s if s else (EV.province_of(x, y, ontario) if c else "")) for k, s, x, y, c in zip(nodes["key"], states_arr, lon, lat, canada)}
    log(f"nodes: {len(nodes)}; states: {collections.Counter(states.values()).most_common(5)}")

    lines = ext.lines[["osm_id", "operator"]]
    line_ops = EV.line_operators(net.branches, net.buses, lines)
    evidence: list = []
    evidence += east.curated_evidence(nodes)
    plants = EV.load_eia860(Path(inputs["eia860"]))
    evidence += EV.collect_eia860(nodes, plants, _osm_refs(gpkg))
    log(f"eia860: {len(evidence)}")
    if enrich:
        evidence += ENR.collect(nodes, enrich, polygons, states)
        log(f"local enrichment ({', '.join(ENR.used(enrich))}): {len(evidence)}")
    rules = EV.load_operator_rules(operator_rules_path(inputs))
    eia861 = EV.load_eia861(Path(inputs["eia861"]))
    evidence += EV.collect_operators(nodes, line_ops, rules, states, eia861)
    log(f"evidence rows: {len(evidence)} ({collections.Counter(e.source for e in evidence)})")

    positions = {k: (x, y) for k, x, y, kd in zip(nodes["key"], nodes["lon"], nodes["lat"], nodes["kind"]) if kd != "junction"}
    adj = {(node_of_bus[f], node_of_bus[t]) for f, t in zip(net.branches["f"], net.branches["t"]) if node_of_bus[f] != node_of_bus[t]}
    decisions = A.resolve(nodes["key"], evidence, polygons=dict(polygons), positions=positions, adjacency=sorted(adj))
    decisions = A.spread_subareas(decisions, sorted(adj), areas=("MISO", "PJM", "SPP", "NYISO"))
    frame = G.assignment_frame(decisions, nodes)
    d = out / "assignment"
    d.mkdir(parents=True, exist_ok=True)
    write_atomic(d / "decisions.parquet", lambda t: frame.to_parquet(t, index=False))
    by_tier, by_conf = G.assignment_coverage(frame)
    by_tier.to_csv(d / "coverage_by_area_tier.csv", index=False)
    by_conf.to_csv(d / "coverage_by_confidence.csv", index=False)
    G.coverage_by_source(frame).to_csv(d / "coverage_by_source.csv", index=False)
    pd.Series(collections.Counter(e.source for e in evidence)).sort_values(ascending=False).to_csv(d / "evidence_rows_by_source.csv", header=["rows"])
    # evidence tables per market, for the market packages that build on them
    ev_dir = out / "evidence" / "by_market"
    ev_dir.mkdir(parents=True, exist_ok=True)
    rows = pd.DataFrame([{"station": e.station, "area": e.area, "sub": e.sub, "source": e.source, "tier": e.tier, "weight": e.weight, "detail": e.detail} for e in evidence],
                        columns=["station", "area", "sub", "source", "tier", "weight", "detail"])
    for area in ("PJM", "MISO", "SPP", "NYISO", "IESO", "AECI", "SPA", "SIKE", "TVA", "LGEE", "SOCO", "DUK", "CPLE", "CPLW", "SCEG", "SC", "ISONE", "FRCC", "MHEB", "SPC", "NBSO", "NSPI", "AEC"):
        rows[rows["area"] == area].to_csv(ev_dir / f"{area}.csv", index=False)
    return nodes, states, decisions, frame


def stamp_areas(case, net, decisions) -> None:
    """Sets the case's bus area/zone numbers and names from the decisions (`UNASSIGNED` for a node without an area)."""
    names = sorted({d.area for d in decisions.values() if d.area}) + [SL.UNASSIGNED]
    idx = {a: i + 1 for i, a in enumerate(names)}
    node = net.buses["node"].to_numpy(object)
    area = np.array([idx.get(decisions[n].area if n in decisions and decisions[n].area else SL.UNASSIGNED, idx[SL.UNASSIGNED]) for n in node], dtype=float)
    case.bus[:, BUS_AREA] = area
    case.bus[:, ZONE] = area
    case.area_names = {v: k for k, v in idx.items()}


# ---- the gate's published-pair checks -------------------------------------------------------------------------------
# Known limits of the EIA-930 comparison, listed so a mismatch has a reason next to it.
EAST_EXPLAIN = {
    ("AEC", "SOCO"): "PowerSouth has no column of its own in EIA-930's sample here; EIA-861 lists it, so the model keeps it as an area",
    ("AEC", "FRCC"): "see AEC/SOCO: PowerSouth is not an EIA-930 interchange column",
    ("AEC", "MISO"): "see AEC/SOCO; one 230 kV tie at the Mississippi border",
    ("MHEB", "SPC"): "Manitoba and Saskatchewan: real AC ties, no EIA-930 pair because both are Canadian",
    ("IESO", "MHEB"): "Ontario and Manitoba: real AC ties, no EIA-930 pair because both are Canadian",
    ("NBSO", "NSPI"): "New Brunswick and Nova Scotia: real AC ties, no EIA-930 pair because both are Canadian",
    ("CPLE", "TVA"): "a single 161 kV line tied into a Duke Progress station by the operator table (no EIA-930 interchange)",
    ("MISO", "SIKE"): "Sikeston is modelled as its plant and one 161 kV yard; the tie to Ameren passes through a junction the model labels SPA/AECI",
    ("SIKE", "SPP"): "Sikeston's tie to SPP is reported by EIA-930 but its only lines reach AECI and SPA in OSM",
}


def trap_check(ties: pd.DataFrame, frame: pd.DataFrame, net, decisions) -> pd.DataFrame:
    """The named traps: Dumont-Wilton Center 765 kV (PJM at both ends, crossing NIPSCO) must not be a tie and both ends
    must be PJM; every other 765 kV line touching Dumont or Wilton Center is listed for inspection."""
    node = net.buses["node"].to_numpy(object)
    names = dict(zip(frame["key"], frame["name"]))
    rows = []
    trap = re.compile(r"\bdumont\b|\bwilton center\b", re.I)
    candidates = {str(n) for n in frame.loc[frame["name"].fillna("").str.contains(trap), "key"]}
    tie_keys = {(a, b) for a, b in zip(ties["a"], ties["b"])}
    for f, t, kv, ways in zip(net.branches["f"], net.branches["t"], net.branches["kv"], net.branches["ways"]):
        a, b = node[int(f)], node[int(t)]
        if kv != 765 or not (a in candidates or b in candidates):
            continue
        da, db = decisions.get(a), decisions.get(b)
        rows.append({"branch_from": names.get(a), "branch_to": names.get(b), "kv": kv, "area_from": da.area if da else None, "area_to": db.area if db else None,
                     "tier_from": da.tier if da else None, "tier_to": db.tier if db else None, "is_tie": (a, b) in tie_keys or (b, a) in tie_keys, "ways": str(ways)[:60]})
    return pd.DataFrame(rows)


def eia930_check(ties: pd.DataFrame, frame: pd.DataFrame, e930_rows: pd.DataFrame, gate_dir: Path) -> dict:
    """EIA-930's BA-to-BA interchange against the model's tie pairs: writes `eia930_pairs.csv`,
    `eia930_pairs_boundary.csv` and `pairs_vs_published.csv`; returns the report's `pairs` counts."""
    pairs930 = G.eia930_pairs(e930_rows)
    pairs930.to_csv(gate_dir / "eia930_pairs.csv", index=False)

    def map930(code: str):
        return EV.EIA_AREA.get(code, G.EIA930_CODE.get(code, code))

    pub = pairs930[pairs930["active_hours"] > 0].copy()
    pub["a"], pub["b"], pub["source"] = pub["a"].map(map930), pub["b"].map(map930), "EIA-930"
    pub = pub[pub["a"].notna() & pub["b"].notna() & (pub["a"] != pub["b"])]
    model_areas = set(frame["area"].dropna())
    # pairs with neither side in the interconnection say nothing about it; a pair with one side outside (a DC tie, an
    # interchange with Québec or the West) is a declared asynchronous boundary, listed separately.
    internal = pub[pub["a"].isin(model_areas) & pub["b"].isin(model_areas)]
    boundary = pub[pub["a"].isin(model_areas) ^ pub["b"].isin(model_areas)]
    boundary[["a", "b", "mean_abs_mw", "max_abs_mw", "active_hours"]].sort_values("mean_abs_mw", ascending=False).to_csv(gate_dir / "eia930_pairs_boundary.csv", index=False)
    # EIA-930 merges two facts here: the interchange happened, and a tie carried it; the model only sees the second.
    pvp = G.pairs_vs_published(ties, internal[["a", "b", "source", "mean_abs_mw"]], explain=EAST_EXPLAIN)
    pvp.to_csv(gate_dir / "pairs_vs_published.csv", index=False)
    return {k: int(v) for k, v in pvp["status"].value_counts().items()}


def _write_report(out: Path, report: dict) -> None:
    write_atomic(out / "run_report.json", lambda t: t.write_text(json.dumps(report, indent=1, default=str)))


def run(inputs: Mapping, out: Path, stages: tuple[str, ...] = STAGES, *, enrich: Mapping | None = None, log=print) -> dict:
    """The build from public `inputs` (`load_inputs`; anything else is refused) into `out`. `enrich`, the local ISO files
    (`enrich.load_enrich`), is for the user's own machine only: with it, the ISO evidence joins the record tier and the
    gate runs the checks that read ISO files; `run_report.json`'s `enriched` lists the keys used (empty without it)."""
    t0 = time.time()

    def lg(s):
        log(f"[{time.time() - t0:6.1f}s] {s}", flush=True) if log is print else log(f"[{time.time() - t0:6.1f}s] {s}")

    check_inputs(inputs)
    if enrich is not None:
        ENR.check(enrich)
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    report: dict = {"stages": list(stages), "enriched": ENR.used(enrich),
                    "inputs": PV.inputs(inputs, ("gpkg", "eia860", "eia861", "eia930", "census_counties")),
                    "replaced": replaced_tables(inputs)}
    source = Path(inputs["gpkg"])
    core_out = out / "core"
    net, ext, cfg = east.build_core(source, core_out, keep_extra=inputs.get("keep_converters", ()), log=lg)
    report["core_report"] = {k: net.report.get(k) for k in ("ways_considered", "cut", "stations_after_yard_merge", "buses", "branches", "lines", "transformers", "components", "dropped_islands", "dropped_island_km", "stations_excluded_near_converters")}
    report["ercot_ways_cut"] = int((net.report.get("cut") or {}).get("ercot_region", 0))
    east.write_core(net, core_out)
    core_out.mkdir(parents=True, exist_ok=True)
    # the islands the core dropped: what was left out of the interconnection
    east.dc_ties_frame().to_csv(core_out / "dc_ties.csv", index=False)
    lg(f"core built; the ERCOT region cut {report['ercot_ways_cut']} ways")
    if "assign" not in stages:
        _write_report(out, report)
        return report
    polygons = footprint_polygons(inputs, out, log=lg)
    report["footprints"] = sorted(polygons)
    nodes, states, decisions, frame = assign_areas(net, ext, inputs, out, polygons, enrich=enrich, log=lg)
    report["assignment"] = {"nodes": int(len(frame)), "by_tier": {k: int(v) for k, v in frame["tier"].value_counts().items()}, "by_area": {str(k): int(v) for k, v in frame["area"].value_counts(dropna=False).items()}}
    if "ties" in stages:
        ties = G.tie_table(net.branches, net.buses, decisions, dict(zip(nodes["key"], nodes["kind"])))
        d = out / "ties"
        d.mkdir(parents=True, exist_ok=True)
        write_atomic(d / "ties.parquet", lambda t: ties.to_parquet(t, index=False))
        ties.to_csv(d / "ties.csv", index=False)
        G.tie_summary(ties).to_csv(d / "by_pair_kv.csv", index=False)
        G.pair_totals(ties).to_csv(d / "by_pair.csv", index=False)
        report["ties"] = {"count": int(len(ties)), "strong": int(ties["strong"].sum())}
        lg(f"ties: {len(ties)} ({int(ties['strong'].sum())} with strong terminals)")
    else:
        ties = pd.DataFrame()
    # the case over the core, with areas
    case = to_case(net, cfg, ext, case_id="ei-core")
    from . import ratings as RT

    report["ratings"] = RT.apply(case, net.branches, ext.lines, cfg.params.kv_class)
    lg(f"ratings: {report['ratings']['covered_lines']} of {report['ratings']['lines']} lines rated by their OSM bundle "
       f"({report['ratings']['covered_km_share']:.1%} of line km), {report['ratings']['changed_lines']} changed")
    from . import transformers as TX

    report["transformers"] = TX.size(case)
    lg(f"transformer banks: {report['transformers']['banks_before']} → {report['transformers']['banks_after']} "
       f"({report['transformers']['raised']} of {report['transformers']['pairs']} station pairs raised)")
    stamp_areas(case, net, decisions)
    write_case(case, core_out)
    if "slices" in stages or "gate" in stages:
        topo = topology(case)
        dc_power_flow(case, topo)
        core_check = dc_check(case)
        report["core_dc"] = {**core_check, "buses": case.nb, "branches": case.nl, "generators": case.ng, "islands": int(len(np.unique(topo.island)))}
        lg(f"core DC solve: {report['core_dc']}")
    slice_rows = []
    if "slices" in stages:
        tol, mx = float(inputs.get("equiv_tol", 3e-5)), int(inputs.get("equiv_max_per_bus", 150))
        areas = np.array([case.area_names.get(int(a), SL.UNASSIGNED) for a in case.bus[:, BUS_AREA]], dtype=object)
        for spec in SL.SPECS:
            c, rep, x = SL.build_slice(case, spec, areas, tol=tol, max_per_bus=mx)
            sd = out / "slices" / spec.name
            sd.mkdir(parents=True, exist_ok=True)
            dc = SL.dc_ties_for_slice(spec, c, east.DC_TIES, np.array([case.area_names.get(int(a), SL.UNASSIGNED) for a in c.bus[:, BUS_AREA]], dtype=object))
            c.meta.setdefault("slice", {})["dc_ties"] = dc
            write_case(c, sd)
            pd.DataFrame(dc).to_csv(sd / "dc_ties.csv", index=False)
            rng = np.random.default_rng(7)
            det = np.flatnonzero(np.isin(areas, list(spec.detail)) & np.isin(np.arange(case.nb), x["R"]))
            pairs = [(int(a), int(b)) for a, b in rng.choice(det, (60, 2), replace=True) if a != b]
            err = SL.ptdf_error(case, c, x["R"], x["br_keep"], pairs)
            topo_s = x["topo_s"]
            row = {**rep.__dict__, "ptdf_error": round(float(err), 6), "note": spec.note}
            row["islands_detail"] = int(topo_s.island.max() + 1)
            row["balance_mw"] = float(np.round(x["sol_s"].pbus.sum(), 6)) if x["sol_s"].pbus is not None else None
            slice_rows.append(row)
            write_atomic(sd / "report.json", lambda t: t.write_text(json.dumps({"spec": spec.name, "note": spec.note, "report": rep.__dict__, "ptdf_error": err, "ties": G.pair_totals(ties).to_dict(orient="records") if len(ties) else []}, indent=1, default=str)))
            lg(f"slice {spec.name}: {rep.buses} buses, {rep.equivalent_branches} equivalents, flow err {rep.flow_error_mw:.1f} MW, ptdf err {err:.4f}, islands {rep.islands}")
        # each market's physical-branches case (`<name>-ac`): the market in full, physical branches only, its ties as
        # fixed injections (AC does not converge on it yet at the placeholder injections)
        for name in SL.MARKETS:
            spec = SL.ac_spec(SL.SPEC_BY_NAME[name], set(areas))
            areas_ac, joins = SL.ac_areas(case, areas, spec.detail)
            c, rep, x = SL.build_slice(case, spec, areas_ac, tol=0.0, max_per_bus=mx)
            sd = out / "slices" / spec.name
            sd.mkdir(parents=True, exist_ok=True)
            c.meta.setdefault("slice", {})["connectors"] = int(len(joins))
            c.meta["slice"]["connector_buses"] = SL.connector_buses(x["R"], joins)
            write_case(c, sd)
            row = {**rep.__dict__, "ptdf_error": None, "note": spec.note, "islands_detail": int(x["topo_s"].island.max() + 1),
                   "balance_mw": float(np.round(x["sol_s"].pbus.sum(), 6)) if x["sol_s"].pbus is not None else None,
                   "connectors": int(len(joins))}
            slice_rows.append(row)
            write_atomic(sd / "report.json", lambda t: t.write_text(json.dumps({"spec": spec.name, "note": spec.note, "report": rep.__dict__,
                                                                                "connectors": int(len(joins))}, indent=1, default=str)))
            lg(f"slice {spec.name}: {rep.buses} buses ({len(joins)} connectors), {rep.equivalent_branches} equivalents, flow err {rep.flow_error_mw:.1f} MW, islands {rep.islands}")
        pd.DataFrame(slice_rows).to_csv(out / "slices" / "slices.csv", index=False)
    if "gate" in stages:
        gate_dir = out / "gate"
        gate_dir.mkdir(parents=True, exist_ok=True)
        cov = G.coverage(net.branches, net.branches["path"], polygons)
        cov.to_csv(gate_dir / "coverage.csv", index=False)
        # N1: the network against raw OSM on the same footprints, so the ratio stays like for like
        raw = G.raw_osm_coverage(ext.lines, polygons, src_crs=cfg.crs, min_kv=cfg.min_kv, kv_class=cfg.params.kv_class)
        n1 = G.n1_table(cov, raw)
        n1.to_csv(gate_dir / "n1.csv", index=False)
        report["n1"] = G.n1_summary(n1)
        ratios = {k: v["route_ratio"] for k, v in report["n1"].items()}
        lg(f"n1 (network / raw OSM route-km): {ratios}")
        if inputs.get("yardsticks"):
            ys = pd.read_csv(inputs["yardsticks"], comment="#")
            yr = G.yardsticks(cov, ys)
            yr.to_csv(gate_dir / "yardsticks.csv", index=False)
            report["yardsticks_ok"] = {"ok": int(yr["ok"].sum()), "total": int(len(yr))}
            lg(f"yardsticks: {int(yr['ok'].sum())}/{len(yr)} in band")
        if len(ties):
            if inputs.get("eia930"):
                e930 = pd.read_csv(inputs["eia930"], usecols=["Balancing Authority", "Directly Interconnected Balancing Authority", "Interchange (MW)"])
                report["pairs"] = eia930_check(ties, frame, e930, gate_dir)
            trap_check(ties, frame, net, decisions).to_csv(gate_dir / "named_traps.csv", index=False)
            if enrich:
                report.update(ENR.gate_checks(ties, net, decisions, enrich, gate_dir))
        write_atomic(gate_dir / "summary.json", lambda t: t.write_text(json.dumps(report, indent=1, default=str)))
        lg("gate written")
    _write_report(out, report)
    return report


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="python -m chatlmp_markets.network.east_build", description=__doc__.split("\n\n")[0])
    ap.add_argument("stage", choices=("all", *STAGES), help="stage to run; `all` runs the whole build")
    ap.add_argument("--inputs", type=Path, required=True, help="a YAML file naming the public input sources (PUBLIC_INPUTS)")
    ap.add_argument("--enrich", type=Path, default=None,
                    help="a YAML file naming ISO files you downloaded (local only: an enriched build must never be published)")
    ap.add_argument("--out", type=Path, required=True, help="the output folder")
    a = ap.parse_args(argv)
    stages = STAGES if a.stage == "all" else STAGES[: STAGES.index(a.stage) + 1]
    run(load_inputs(a.inputs), a.out, stages, enrich=ENR.load_enrich(a.enrich) if a.enrich else None)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
