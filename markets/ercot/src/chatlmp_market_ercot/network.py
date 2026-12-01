"""OSM ways and substations → an ERCOT bus-branch network (topology and typical parameters): ERCOT's configuration of
the core's region builder (`chatlmp.osm_region`), which runs the pipeline.

What is ERCOT's here is the configuration, all of it hand-written for this package (its own work, from public facts):

- **Seeds**: four ERCOT-only 345 kV stations (Royse, Alliance, Lobo, Vealmoor); the ERCOT island is the component of
  the bus graph that holds them.
- **Cuts** that stop the trace leaking out of ERCOT: no 500/230/161 kV (ERCOT has no buses there), no ways tagged with
  a non-ERCOT operator (`NON_ERCOT`), no ways lying mostly outside Texas and the footprint, and below 345 kV nothing
  outside the footprint except ERCOT utilities' lines (`ERCOT_OPS`) and Lubbock's (LP&L joined ERCOT in 2021).
- **Asynchronous ties** (DC back-to-back, and Laredo's variable-frequency transformer): substation polygons within
  3 km of a converter station are not snapped to, so the trace cannot cross a tie, except the ERCOT-side yards in
  `CONV_ERCOT_SIDE`.
- **Series capacitors** (`SERIES_CAP_SITES`): the 345 kV sites ERCOT's PGRR120 lists and the 18 capacitors NPRR1280
  counts, with bank counts per site inferred from the OSM compensator objects; a bank compensates one circuit by
  X·(1 − SERIES_COMP), on the site's longest circuits (inferred).

The footprint is an input (`footprint.py` draws the public one from EIA-861 and the Census Gazetteer). Every other
input is optional and comes through `Extras`: a client with its own evidence (voltage hints from a lines file, stale
OSM voltages it can correct, elements OSM lacks, a coverage yardstick, a gap ledger) passes it there, and the build
without them is the public one. Parameters are the core's public typical table (`osm_region.params`) unless a client
passes its own.
"""
from __future__ import annotations

import json
import logging
import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import numpy as np
import pandas as pd
import shapely
from shapely.geometry import Point

from chatlmp.osm_region import network as core
from chatlmp.osm_region.network import Net, circuits_per_voltage, name_stem, parse_volts, wires_per_voltage
from chatlmp.osm_region.params import TypicalParameters
from chatlmp.osm_region.region import Extract, Hooks, RegionConfig, operator_cut, outside_polygon_cut, seam_cut, voltage_cut

logger = logging.getLogger(__name__)

KV_CLASSES = (345.0, 138.0, 115.0, 69.0)
TYPICAL = TypicalParameters(classes=KV_CLASSES)
SEEDS = [(-96.3507, 32.9694), (-97.3060, 32.9565), (-99.2756, 27.5794), (-101.5968, 32.5616)]
NON_ERCOT = re.compile(r"xcel|southwestern public|\bsps\b|entergy|swepco|southwestern electric power|oklahoma gas|og&e"
                       r"|el paso|cleco|western farmers|golden spread|sunflower|public service company of oklahoma"
                       r"|\bpso\b|tenaska|comisi[oó]n federal|\bcfe\b", re.I)
ERCOT_OPS = re.compile(r"lubbock|lp&l|sharyland|ls power|wind energy transmission|\bwett\b|oncor|american electric power"
                       r"|\baep\b|electric transmission texas|cross texas|lone star", re.I)
LUBBOCK, LUBBOCK_KM = (-101.855, 33.578), 14.0
CONVERTER = re.compile(r"dc tie|converter|hvdc|back.to.back|\bvft\b", re.I)
# ERCOT-side yards inside a converter zone, each chosen from its OpenStreetMap tags alone: 60 Hz AC yards at 138 kV
# only, operated by American Electric Power (an ERCOT wires company, `ERCOT_OPS`). At Laredo the VFT's South Yard is
# the one OSM tags with Mexico's 230 kV, and it stays a converter; the North Yard and the Laredo Plant yards beside it
# carry only 138 kV, so without them the zone cuts loose the 138 kV lines that leave them. Mayberry is AEP's 138 kV
# distribution yard beside Sharyland's Railroad DC Tie (tagged a converter). Mexico's lines stay out by the Texas and
# footprint cuts.
CONV_ERCOT_SIDE = {426016267: "Laredo VFT North Yard", 451971663: "Laredo Plant Substation",
                   426016265: "Laredo Plant Statcom Substation", 1138554771: "AEP 138 kV yard at Laredo Plant",
                   512936565: "Mayberry Substation"}
# The 11 sites are PGRR120's list of transmission-owner series capacitors, all at 345 kV; NPRR1280 states that the
# ERCOT system has 18 series capacitors in its 345 kV network. Neither document gives a count per site: the banks per
# site are inferred from the OSM compensator objects (6 = two circuits, 3 = one), and they sum to NPRR1280's 18.
# (site, banks, OSM substation ids, name pattern incl. the OSM spellings). Not Wolf or Yucca Drive (OSM series objects
# of unknown kind, not on PGRR120's list).
SERIES_CAP_SITES = (
    ("Romney", 2, (454919539,), r"romney"),
    ("Kopperl", 2, (454919519,), r"kopperl|koppril"),
    ("Kirchhoff", 2, (454066838,), r"kirchhof+|kirchhef"),
    ("Edison", 2, (339675805,), r"edison"),
    ("Orsted", 2, (339705806,), r"o?e?rsted|ørsted"),
    ("Gauss", 2, (454066871,), r"gauss"),
    ("CTT Cross", 2, (453794429,), r"(ctt )?cross"),
    ("North Edinburg", 1, (174789429,), r"north edinburg"),
    ("Rio Hondo", 1, (174719027,), r"rio hondo"),
    ("Cenizo", 1, (451971746, 451971745), r"cenizo"),
    ("Del Sol", 1, (453015280,), r"del s[oe]l"),
)
SERIES_COMP = 0.5  # the CREZ series capacitors compensate about 50% of the line reactance
CAP_STUB_KM = 2.0  # yard stubs a bank's circuit is followed through
SNAP_M, CLUSTER_M, FREE_SNAP_M, PLANT_STUB_M, CONV_EXCL_M = 50.0, 10.0, 1000.0, 300.0, 3000.0
FAR_SNAP_M, FAR_PLANT_M, FAR_PROBE_M = 4000.0, 1000.0, 10000.0  # the far snap; the probe only reports the nearest
TAP_SNAP_M, JOIN_M = 300.0, 300.0  # the far snap's line taps and free-end joins
CONT_ROUNDS = 6  # continuity voltages: links of untagged ways the evidence may run along
HIFLD_TOL_M, HIFLD_STEP_M, HIFLD_SHARE = 300.0, 200.0, 0.8


@dataclass
class Extras:
    """A client's own evidence, each optional; none of it is needed for the public build.

    - `hifld`: a lines file (GeoJSON, WGS 84, with VOLTAGE/INFERRED/STATUS/ID) whose voltages fill untagged ways;
    - `retag(L, lg, in_lubbock, hifld, stations, yards) -> report`: stale OSM voltages corrected before that;
    - `yard_kvs() -> {OSM yard id: classes}`: voltage levels a yard has that OSM does not tag;
    - `additions(E, stations) -> (E, transformers, report)`: elements a record shows and OSM lacks;
    - `coverage(E, ways_all, footprint_m, lubbock_m, hifld) -> report`: a coverage yardstick (`by_id` is popped);
    - `gaps(buses, branches, report, coverage_by_id) -> report`: a gap ledger against the built network.
    """
    hifld: Path | None = None
    retag: Callable | None = None
    yard_kvs: Callable | None = None
    additions: Callable | None = None
    coverage: Callable | None = None
    gaps: Callable | None = None


def continuity_voltage(L: pd.DataFrame, lg: np.ndarray, yards: np.ndarray, rounds: int = CONT_ROUNDS, params=None) -> dict:
    """The core's continuity rule (`osm_region.network.continuity_voltage`) on ERCOT's classes and radii."""
    p = params or TYPICAL
    return core.continuity_voltage(L, lg, yards, kv_class=p.kv_class, cluster_m=CLUSTER_M, snap_m=SNAP_M, rounds=rounds)


def ercot_footprint(ext: Path):
    """The footprint an extract directory carries (`footprint.wkb`, metres, EPSG:3083)."""
    return shapely.from_wkb((Path(ext) / "footprint.wkb").read_bytes())


def _to_lonlat(x: np.ndarray, y: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    from pyproj import Transformer

    t = Transformer.from_crs(3083, 4326, always_xy=True)
    return t.transform(np.asarray(x, float), np.asarray(y, float))


def _in_lubbock(lon, lat, center=None) -> np.ndarray:
    c = LUBBOCK if center is None else center
    lon, lat = np.asarray(lon, float), np.asarray(lat, float)
    return np.hypot((lon - c[0]) * np.cos(np.radians(c[1])), lat - c[1]) * 111.0 < LUBBOCK_KM


def hifld_lines(path: Path | None, params=None) -> pd.DataFrame | None:
    """Lines usable as voltage evidence (ID, kV class, geometry in EPSG:3083) from a HIFLD-format lines file: a known
    voltage of an ERCOT class, INFERRED not Y, STATUS not INACTIVE. None when no file is given or it is absent."""
    if path is None or not Path(path).is_file():
        logger.warning("voltage-hint lines not available (%s): no voltages from it, retags or coverage", path or "unset")
        return None
    from pyproj import Transformer
    from shapely.geometry import shape

    p_ = params or TYPICAL
    d = json.loads(Path(path).read_text())
    crs = str(((d.get("crs") or {}).get("properties") or {}).get("name", "EPSG:4326"))  # RFC 7946 default: WGS 84
    if not ("4326" in crs or "CRS84" in crs):
        raise ValueError(f"{path}: expected WGS 84 lon/lat, got {crs}")
    ids, kvs, geoms = [], [], []
    for f in d["features"]:
        p = f.get("properties") or {}
        v = p.get("VOLTAGE")
        if not f.get("geometry") or v is None or v <= 0 or p.get("INFERRED") == "Y" or p.get("STATUS") == "INACTIVE":
            continue
        kv = p_.kv_class(float(v) * 1000.0)
        if kv is None:
            continue
        ids.append(str(p.get("ID")))
        kvs.append(kv)
        geoms.append(shape(f["geometry"]))
    t = Transformer.from_crs(4326, 3083, always_xy=True)
    g = shapely.transform(np.array(geoms, dtype=object), lambda c: np.column_stack(t.transform(c[:, 0], c[:, 1])))
    return pd.DataFrame({"id": ids, "kv": kvs, "geom": g})


def infer_voltage(geoms: np.ndarray, lubbock: np.ndarray, H: pd.DataFrame) -> tuple[list, int]:
    """Per way: (kV class, line ID) when hint lines of exactly one class lie within HIFLD_TOL_M of ≥ HIFLD_SHARE of
    its samples (every HIFLD_STEP_M), else None; 115 kV only in Lubbock. Returns the list and the ambiguous count."""
    n = len(geoms)
    out: list = [None] * n
    if n == 0 or H is None or not len(H):
        return out, 0
    ns = np.maximum(2, np.ceil(shapely.length(geoms) / HIFLD_STEP_M).astype(int) + 1)
    way = np.repeat(np.arange(n), ns)
    frac = np.concatenate([np.linspace(0.0, 1.0, k) for k in ns])
    pts = shapely.line_interpolate_point(geoms[way], frac, normalized=True)
    pi, hi = shapely.STRtree(H["geom"].to_numpy()).query(pts, predicate="dwithin", distance=HIFLD_TOL_M)
    M = pd.DataFrame({"p": pi, "w": way[pi], "kv": H["kv"].to_numpy()[hi], "id": H["id"].to_numpy()[hi]})
    M = M[(M.kv != 115.0) | lubbock[M.w.to_numpy()]]
    if not len(M):
        return out, 0
    cov = M.drop_duplicates(["p", "kv"]).groupby(["w", "kv"]).size().reset_index(name="c")
    ok = cov[cov.c / ns[cov.w.to_numpy()] >= HIFLD_SHARE]
    per_way = ok.groupby("w").size()
    top = M.groupby(["w", "kv", "id"]).size().reset_index(name="c").sort_values("c", ascending=False) \
        .drop_duplicates(["w", "kv"]).set_index(["w", "kv"])["id"]
    for w, kv in zip(ok.w, ok.kv):
        if per_way[w] == 1:
            out[int(w)] = (float(kv), str(top[(w, kv)]))
    return out, int((per_way > 1).sum())


def _nulls_as_none(df: pd.DataFrame) -> pd.DataFrame:
    """String columns as objects with None for a missing tag (pandas' string dtype reads a missing value as a NaN, which
    cores before the `osm_region.network._tag` fix took for a tag)."""
    s = df.select_dtypes(include=["string", "object"]).columns
    out = df.copy()
    out[s] = df[s].astype(object).where(df[s].notna(), None)
    return out


def build_network(ext: Path, log=print, *, footprint=None, params: Any = None, extras: Extras | None = None,
                  nulls_as_none: bool = True, seeds=None, conv_ercot_side=None, lubbock=None) -> Net:
    """The ERCOT network from an extract directory (lines, substations and plants parquet files plus the Texas outline
    `texas.wkb`, metres in EPSG:3083), through the core's region builder. `footprint` (metres) defaults to the
    extract's own `footprint.wkb`; `seeds`, `conv_ercot_side` and `lubbock` (the circle's centre) default to this
    module's `SEEDS`, `CONV_ERCOT_SIDE` and `LUBBOCK`."""
    ext = Path(ext)
    x = extras or Extras()
    prm = params or TYPICAL
    seeds = SEEDS if seeds is None else seeds
    conv_side = CONV_ERCOT_SIDE if conv_ercot_side is None else conv_ercot_side
    lub_c = LUBBOCK if lubbock is None else lubbock

    def in_lubbock(lon, lat) -> np.ndarray:
        return _in_lubbock(lon, lat, lub_c)
    read = (lambda p: _nulls_as_none(pd.read_parquet(p))) if nulls_as_none else pd.read_parquet
    frames = Extract(lines=read(ext / "lines.parquet"), substations=read(ext / "substations.parquet"),
                     plants=read(ext / "plants.parquet"))
    texas = shapely.from_wkb((ext / "texas.wkb").read_bytes())
    footprint = ercot_footprint(ext) if footprint is None else footprint
    land = shapely.union(texas, footprint)  # the outline stops at the
    shapely.prepare(land)  # shore; ERCOT's footprint covers the bays (lines across Nueces Bay and Galveston Bay)
    fp = footprint.buffer(3000.0)
    shapely.prepare(fp)
    from pyproj import Transformer

    to_m = Transformer.from_crs(4326, 3083, always_xy=True)
    cap_sites: dict[str, tuple[str, int]] = {}
    coverage_by_id: dict = {}

    def fill_voltages(st) -> None:
        """Stale tags (a client's), then the hint lines' voltages for the untagged lines."""
        L, lg, S, yards, rep = st.L, st.lg, st.S, st.yards, st.rep
        if x.retag is not None:
            wxy = shapely.get_coordinates(shapely.centroid(lg))
            rep["retag"] = x.retag(L, lg, in_lubbock(*_to_lonlat(wxy[:, 0], wxy[:, 1])), x.hifld, S, yards)
        volts = L["voltage"].map(parse_volts)
        untagged = np.flatnonzero((volts.map(len) == 0).to_numpy() & (L["type"] == "line").to_numpy())
        H = hifld_lines(x.hifld, prm) if x.hifld is not None else None
        hrep: dict = {"untagged_line_ways": int(len(untagged)), "source": Path(x.hifld).name if H is not None else None}
        if H is not None and len(untagged):
            ug = lg[untagged]
            uxy = shapely.get_coordinates(shapely.centroid(ug))
            got, hrep["ambiguous"] = infer_voltage(ug, in_lubbock(*_to_lonlat(uxy[:, 0], uxy[:, 1])), H)
            by_kv: dict = defaultdict(lambda: [0, 0.0])
            for i, gk in zip(untagged, got):
                if gk is None:
                    continue
                L.at[i, "voltage"] = f"{int(gk[0] * 1000)}"
                L.at[i, "voltage_src"] = f"hifld {gk[1]}"
                by_kv[f"{gk[0]:g}"][0] += 1
                by_kv[f"{gk[0]:g}"][1] += lg[i].length / 1000.0
            hrep["inferred_ways"] = int(sum(v[0] for v in by_kv.values()))
            hrep["inferred_by_kv"] = {k: {"ways": v[0], "km": round(v[1], 1)} for k, v in sorted(by_kv.items())}
        rep["hifld_voltage"] = hrep
        st.voltage_reports["hifld"] = hrep

    def on_stations(stations: pd.DataFrame) -> None:
        cap_sites.update(_series_cap_sites(stations))

    def after_collapse(st, E: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
        """A client's additions, then its coverage yardstick (nothing of the yardstick enters the network)."""
        if x.additions is not None:
            E, xf_add, st.rep["additions"] = x.additions(E, st.stations)
        else:
            E = E.copy()
            E["added"], E["added_record"], E["added_conductor"], E["added_len_km"] = "", "", "", np.nan
            xf_add, st.rep["additions"] = {}, []
        if x.coverage is not None:
            lub = Point(*to_m.transform(*lub_c)).buffer(LUBBOCK_KM * 1000.0)
            st.rep["hifld_coverage"] = x.coverage(E[["kv", "geom"]], st.ways_all, fp, lub, x.hifld)
            coverage_by_id.update(st.rep["hifld_coverage"].pop("by_id", {}))
            if st.rep["hifld_coverage"].get("available"):
                log("  HIFLD coverage: " + ", ".join(f"{k} kV {v['coverage']:.1%}"
                                                     for k, v in st.rep["hifld_coverage"]["by_kv"].items()))
        return E, xf_add

    def compensate(rows: list[dict], kinds: list[str], names: list[str], bidx: dict) -> dict:
        return _compensate(rows, kinds, names, bidx, cap_sites)

    def finish(buses: pd.DataFrame, branches: pd.DataFrame, rep: dict) -> None:
        if x.gaps is not None:
            rep["gaps"] = x.gaps(buses, branches, rep, coverage_by_id)
            log(f"  gap ledger: {rep['gaps']['by_status']}")
        renamed = [("converter_zone_ercot_side" if k == "converter_zone_kept" else k, v) for k, v in rep.items()]
        rep.clear()
        rep.update(renamed)

    cfg = RegionConfig(
        name="ercot", crs=3083, params=prm, seeds=list(seeds),
        cuts=[operator_cut(NON_ERCOT, "non_ercot_operator"), voltage_cut((500, 230, 161), "kv_500_230_161"),
              outside_polygon_cut(land, "outside_texas"),
              seam_cut("outside_footprint_seams", fp, below_kv=300.0, keep_operators=ERCOT_OPS,
                       keep=lambda v: in_lubbock(v.lon, v.lat) & (v.op.to_numpy() == ""))],
        converter_name=CONVERTER, converter_keep_osm_ids=frozenset(conv_side), converter_zone_operators=ERCOT_OPS,
        far_snap_within=fp, snap_m=SNAP_M, cluster_m=CLUSTER_M, free_snap_m=FREE_SNAP_M, plant_stub_m=PLANT_STUB_M,
        converter_exclusion_m=CONV_EXCL_M, far_snap_m=FAR_SNAP_M, far_plant_m=FAR_PLANT_M, far_probe_m=FAR_PROBE_M,
        tap_snap_m=TAP_SNAP_M, join_m=JOIN_M, continuity_rounds=CONT_ROUNDS,
        labels={"outside_region": "outside the ERCOT footprint", "converter_zone": "DC-tie zone, not an ERCOT utility's way"})
    hooks = Hooks(fill_voltages=fill_voltages, yard_kvs=x.yard_kvs, on_stations=on_stations, after_collapse=after_collapse,
                  compensate=compensate, finish=finish)
    return core.build_network(frames, cfg, hooks, log=log)


def _series_cap_sites(stations: pd.DataFrame) -> dict[str, tuple[str, int]]:
    """Station key → (site, banks) for SERIES_CAP_SITES: by OSM yard id, else by name (a 345 kV station); fills the
    stations' series_cap, cap_site and cap_banks columns."""
    by_id = {oid: k for k, ids in zip(stations.key, stations.osm_ids) for oid in ids}
    plain = stations["name"].fillna("").str.lower().str.replace(
        r"\s+(substation|switching station|switch|station)$", "", regex=True).str.strip()
    hv = stations["kvs"].map(lambda v: 345.0 in v).to_numpy()
    out: dict[str, tuple[str, int]] = {}
    for site, banks, ids, pat in SERIES_CAP_SITES:
        key = next((by_id[i] for i in ids if i in by_id), None)
        if key is None:
            hit = stations.key[plain.str.fullmatch(pat).to_numpy() & hv]
            key = hit.iloc[0] if len(hit) else None
        if key is not None:
            out[key] = (site, banks)
    stations["cap_site"] = stations.key.map(lambda k: out.get(k, ("", 0))[0])
    stations["cap_banks"] = stations.key.map(lambda k: out.get(k, ("", 0))[1])
    stations["series_cap"] = stations["cap_site"] != ""
    return out


def _compensate(rows: list[dict], kinds: list[str], names: list[str], bidx: dict, cap_sites: dict) -> dict:
    """Each site's banks on its longest 345 kV circuits (inferred). A site's circuits are the 345 kV lines at its bus or
    at the junctions its yard stubs (lines shorter than CAP_STUB_KM) reach; banks go longest circuit first over all
    sites, one bank per circuit (two sites that share a line split its circuits). X·(1 − SERIES_COMP) per bank."""
    adj = defaultdict(list)
    for i, r in enumerate(rows):
        if r["kind"] == "line" and r["kv"] == 345.0:
            adj[r["f"]].append(i)
            adj[r["t"]].append(i)
    out = {"sites": len(SERIES_CAP_SITES), "banks": sum(s[1] for s in SERIES_CAP_SITES), "by_site": [], "missing": []}
    found = {site: key for key, (site, _) in cap_sites.items()}
    pairs, left, got = [], {}, {}
    for o, (site, banks, _, _) in enumerate(SERIES_CAP_SITES):
        ib = bidx.get((found.get(site), 345.0))
        if ib is None:
            out["missing"].append(site)
            continue
        seen, todo = {ib}, [ib]
        while todo:
            u = todo.pop()
            for i in adj[u]:
                v = rows[i]["t"] if rows[i]["f"] == u else rows[i]["f"]
                if v not in seen and kinds[v] == "junction" and rows[i]["km"] < CAP_STUB_KM:
                    seen.add(v)
                    todo.append(v)
        pairs += [(-rows[i]["km"], o, i, site) for i in {i for u in seen for i in adj[u]}]
        left[site], got[site] = banks, []
    for _, _, i, site in sorted(pairs):
        r = rows[i]
        if left[site] == 0 or r["comp"]:
            continue
        r["x"] *= 1 - SERIES_COMP
        r["comp"], r["comp_site"] = True, site
        left[site] -= 1
        got[site].append({"branch": i, "km": round(r["km"], 2), "from": names[r["f"]], "to": names[r["t"]],
                          "circuit": f"{r['circuit']}/{r['of']}"})
    for site, banks, _, _ in SERIES_CAP_SITES:
        if site in got:
            out["by_site"].append({"site": site, "banks": banks, "station": found[site], "branches": got[site]})
    out["compensated_branches"] = sum(len(s["branches"]) for s in out["by_site"])
    return out


def to_json_report(net: Net) -> str:
    return json.dumps(net.report, default=float)


__all__ = ["Net", "Extras", "build_network", "ercot_footprint", "hifld_lines", "infer_voltage",
           "parse_volts", "circuits_per_voltage", "name_stem", "wires_per_voltage", "SEEDS", "SERIES_CAP_SITES"]
