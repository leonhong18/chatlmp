"""OSM ways and substations → a bus-branch network (topology and typical parameters), for any region.

Every step takes its numbers and rules from a `region.RegionConfig`; what is particular to one market (its operator
lists, extra voltage evidence, record-backed additions) plugs in through `region.Hooks`, and nothing here knows any
market. Geometry is in metres in the config's `crs`.

Pipeline:

1. **Ways.** `line`/`cable` at `min_kv` and up. A way with no voltage takes one from a hook (`fill_voltages`) or by
   continuity with the tagged ways it meets outside any yard; then the config's cut rules, in order
   (`region.default_cuts`: non-60 Hz and DC ways, ways mostly outside the region).
2. **Stations.** Substations within `converter_exclusion_m` of a converter station are not snapped to, so the trace
   cannot cross a DC tie (`converter_keep_osm_ids` are exempt). Yards are merged into one station when they touch
   (≤ `yard_touch_m`), sit ≤ `yard_near_m` apart with different voltages or no name, or ≤ `yard_name_m` apart sharing
   a name stem.
3. **Nodes.** Way ends inside a station (+`snap_m`) take the station; other ends cluster at `cluster_m`. Free ends
   within `free_snap_m` of a station are snapped to it; ends within `plant_stub_m` of a power plant become a stub
   station there. Taps (an end on another way's interior) and ways passing through a station of their voltage split
   the way.
4. **Buses** are (node, kV class). The island is the component of the bus graph (lines plus in-station transformers)
   holding the `seeds`, or the largest when none are given; smaller islands are dropped, dangling chains that end
   nowhere are pruned (a junction with one neighbour, however many parallel ways reach it), and degree-2 junctions are
   collapsed (a loop off one node through junctions only is dropped).
5. **Far snap** (a second, labelled pass). A free end that still leaves its chain dangling or its island dropped snaps
   to the nearest station of the island within `far_snap_m` whose OSM voltages include the way's class (or are
   untagged), or to a plant within `far_plant_m`, whichever is nearer; then the trace runs again. The gap is counted in
   the line's length, and an end whose own segment is shorter than its gap stays out. Restored branches say so in
   `topo_fix`.
6. **Branches.** One branch per circuit (`circuits`, else `cables`/3, else 1, split over multi-voltage ways, at least
   one per voltage), with parameters from the config's `params`. Transformers join adjacent voltage levels inside a
   station, and at a node outside one where lines of two voltages meet, unless one OSM way carries both voltages into
   the node (a shared-tower line splitting: `tower_splits`) and it is not the only link between the two levels.
"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field

import numpy as np
import pandas as pd
import shapely
from pyproj import Transformer
from scipy.spatial import cKDTree
from shapely.geometry import LineString, Point
from shapely.ops import nearest_points, substring

from .region import BuildState, Extract, Hooks, RegionConfig, WayView, default_cuts, non_ac_mask

DROP_WORDS = (r"\b(SUBSTATION|SUBSTA|SUBST|SUB|SWITCHING|SWITCHYARD|SWITCH|SWYD|STATION|SS|YARD|KV|POWER PLANT|PLANT|"
              r"INTERCONNECT|INTERCONNECTION|POI|COLLECTOR|NORTH|SOUTH|EAST|WEST)\b")


def _tag(v) -> str:
    """A tag's text, "" when it is missing: None, or the NaN/NA a pandas string column reads for a missing value."""
    return "" if v is None or pd.isna(v) else str(v)


def parse_volts(v) -> list[float]:
    out = []
    for tok in str(v or "").replace(",", ";").split(";"):
        try:
            x = float(tok.strip())
        except ValueError:
            continue
        if x >= 1000:
            out.append(x)
    return out


def circuits_per_voltage(circuits, cables, n: int) -> list[int]:
    c = None
    if circuits is not None and str(circuits).strip().isdigit():
        c = int(circuits)
    elif cables is not None and str(cables).split(";")[0].strip().isdigit():
        c = max(1, int(str(cables).split(";")[0]) // 3)
    if c is None or c < 1:
        return [1] * n
    if n <= 1:
        return [c]
    base, rem = divmod(max(c, n), n)
    return [base + (1 if i < rem else 0) for i in range(n)]


def wires_per_voltage(wires, n: int) -> list:
    """Each voltage's `wires` value: its own when the way gives one per voltage, else the way's value for all."""
    toks = str(wires).split(";") if wires is not None else []
    return [t.strip() for t in toks] if n > 1 and len(toks) == n else [wires] * n


def name_stem(name) -> str:
    if not isinstance(name, str) or not name.strip():
        return ""
    s = re.sub(r"\(.*?\)|\d+\s*(/\s*\d+\s*)?KV", " ", name.upper())
    s = re.sub(DROP_WORDS, " ", s.replace("&", " AND "))
    return re.sub(r"[^A-Z]", "", s)[:8]


class UF:
    def __init__(self, n: int):
        self.p = np.arange(n)

    def find(self, a: int) -> int:
        p = self.p
        while p[a] != a:
            p[a] = p[p[a]]
            a = p[a]
        return int(a)

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[max(ra, rb)] = min(ra, rb)



@dataclass
class Net:
    buses: pd.DataFrame  # node, kv, x, y, lon, lat, name, kind
    # f, t (bus rows), kind, kv, km, circuit, of, r, x, b, rate, ways, type, comp, path, topo_fix, voltage_src, comp_site,
    # added, added_record, added_conductor, added_len_km (comp and added* are set only by a client's hooks)
    branches: pd.DataFrame
    stations: pd.DataFrame  # key → name, osm ids, centroid, voltages, tags, operators (plus whatever `on_stations` adds)
    converters: pd.DataFrame  # DC-tie converter stations (name, x, y, lon, lat)
    report: dict = field(default_factory=dict)


def geoms(df: pd.DataFrame) -> np.ndarray:
    """The frame's geometries, from its `wkb` column of hex strings."""
    return shapely.from_wkb([bytes.fromhex(h) for h in df["wkb"]])


def to_lonlat(x: np.ndarray, y: np.ndarray, crs) -> tuple[np.ndarray, np.ndarray]:
    t = Transformer.from_crs(crs, 4326, always_xy=True)
    return t.transform(np.asarray(x, float), np.asarray(y, float))


def continuity_voltage(L: pd.DataFrame, lg: np.ndarray, yards: np.ndarray, *, kv_class, cluster_m: float, snap_m: float,
                       rounds: int) -> dict:
    """Ways with no voltage that continue a tagged line take its class: {way row: (class, OSM id of the way it
    continues)}. Evidence comes only from points outside every substation polygon (+snap_m), where lines of two
    voltages do not meet: the other ways' ends within cluster_m of the way's end, and a way whose interior the end
    taps. Every voltage there must map to one class (a distribution, 230 kV or second class voids the end), the
    way's ends must agree, and a way takes a class only from ways that have one, so the evidence runs along chains
    of untagged ways one link per round (`rounds`). Cables count here as lines do: an underground run continues its overhead line's voltage."""
    n = len(L)
    vs = [parse_volts(v) for v in L["voltage"]]
    cls = [{kv_class(x) for x in v} for v in vs]
    unk = [i for i in range(n) if not vs[i]]
    if not unk:
        return {}
    ends = np.array([[shapely.get_point(g, 0), shapely.get_point(g, -1)] for g in lg]).ravel()
    in_yard = np.zeros(len(ends), bool)
    if len(yards):
        hit, _ = shapely.STRtree(shapely.buffer(yards, snap_m)).query(ends, predicate="intersects")
        in_yard[hit] = True
    tree = cKDTree(shapely.get_coordinates(ends))
    line_tree = shapely.STRtree(lg)
    meets: dict[int, set[int]] = {}  # end → other ways that meet it there (end to end, or a tap on their interior)
    for w in unk:
        for e in (2 * w, 2 * w + 1):
            if in_yard[e]:
                continue
            other = {j // 2 for j in tree.query_ball_point(shapely.get_coordinates(ends[e])[0], cluster_m)} - {w}
            for j in line_tree.query(ends[e], predicate="dwithin", distance=cluster_m):
                s = lg[j].project(ends[e])
                if j != w and cluster_m < s < lg[j].length - cluster_m:
                    other.add(int(j))
            if other:
                meets[e] = other
    got: dict[int, tuple[float, int]] = {}
    for _ in range(rounds):
        new = {}
        for w in unk:
            if w in got:
                continue
            ev, via, void = set(), None, False
            for e in (2 * w, 2 * w + 1):
                for j in meets.get(e, ()):
                    c = {got[j][0]} if j in got else cls[j] if vs[j] else set()
                    if None in c or len(c) > 1:
                        void = True
                    ev |= c
                    if c and via is None:
                        via = int(L.osm_id.iat[j])
            if not void and len(ev) == 1:
                new[w] = (next(iter(ev)), via)
        if not new:
            break
        got.update(new)
    return got


def _by_osm_id(df: pd.DataFrame) -> pd.DataFrame:
    """A table in osm_id order (ties by geometry), renumbered: what the build keys, merges and numbers by then follows
    the data, never the order a source returned its rows in (a GeoPackage's R-tree join has its own; a re-extract of
    the same map may reorder them)."""
    if not len(df):
        return df.copy()
    by = ["osm_id", "wkb"] if "wkb" in df else ["osm_id"]
    return df.sort_values(by, kind="mergesort").reset_index(drop=True)


def _end_ids(osm_ids) -> list[str]:
    """Per way end (2 × row + 0/1), a label from its way's osm_id and end, for the junction and tap keys: a junction
    keeps its key when the extract gains or loses other ways (a row position would shift). A way id seen twice (not
    expected of OSM) is told apart by its rank in osm_id order."""
    seen: dict[int, int] = {}
    out = []
    for o in osm_ids:
        o = int(o)
        k = seen[o] = seen.get(o, -1) + 1
        base = f"{o}" if k == 0 else f"{o}~{k}"
        out += [f"{base}a", f"{base}b"]
    return out


def build_network(ext: Extract, cfg: RegionConfig, hooks: Hooks | None = None, log=print) -> Net:
    """The region's network from an extract's frames (`Extract`: `wkb` columns in `cfg.crs`)."""
    hooks = hooks or Hooks()
    P = cfg.params
    rep: dict = {}
    L = _by_osm_id(ext.lines)
    S = _by_osm_id(ext.substations)
    PL = _by_osm_id(ext.plants)
    if "frequency" in S:  # a non-60 Hz yard (a traction network's, say) is not on the system
        S = S[~non_ac_mask(S)].reset_index(drop=True)
    lg = geoms(L)
    L["geom"] = lg

    def _ll(x, y):
        return to_lonlat(x, y, cfg.crs)

    # ---- 1. ways: the voltages a hook supplies, continuity, then the cut rules -----------------------------
    volts = L["voltage"].map(parse_volts)
    L["voltage_src"] = np.where(volts.map(len).to_numpy() > 0, "osm", "")
    yards = np.array([g if g.geom_type in ("Polygon", "MultiPolygon") else g.buffer(100.0) for g in geoms(S)],
                     dtype=object)
    state = BuildState(L=L, lg=lg, S=S, PL=PL, yards=yards, rep=rep)
    if hooks.fill_voltages is not None:
        hooks.fill_voltages(state)
    crep: dict = {"untagged_ways": int((L["voltage"].map(parse_volts).map(len) == 0).sum())}
    by_kv = defaultdict(lambda: [0, 0.0])
    for i, (kv, via) in continuity_voltage(L, lg, yards, kv_class=P.kv_class, cluster_m=cfg.cluster_m, snap_m=cfg.snap_m,
                                          rounds=cfg.continuity_rounds).items():
        L.at[i, "voltage"] = f"{int(kv * 1000)}"
        L.at[i, "voltage_src"] = f"continuity {via}"
        by_kv[f"{kv:g}"][0] += 1
        by_kv[f"{kv:g}"][1] += lg[i].length / 1000.0
    crep["inferred_ways"] = int(sum(v[0] for v in by_kv.values()))
    crep["inferred_by_kv"] = {k: {"ways": v[0], "km": round(v[1], 1)} for k, v in sorted(by_kv.items())}
    rep["continuity_voltage"] = crep
    state.voltage_reports["continuity"] = crep
    volts = L["voltage"].map(parse_volts)
    ways_all = pd.DataFrame({"geom": L["geom"], "tagged": volts.map(len) > 0,  # for the coverage yardstick
                             "classes": volts.map(lambda v: {c for c in (P.kv_class(x) for x in v) if c})})
    vmax = volts.map(lambda v: max(v) / 1000 if v else np.nan)
    L = L[vmax >= cfg.min_kv].copy()
    volts, vmax = volts[L.index], vmax[L.index]
    g = L["geom"].to_numpy()
    cxy = shapely.get_coordinates(shapely.centroid(g))
    clon, clat = _ll(cxy[:, 0], cxy[:, 1])
    view = WayView(ways=L, volts=volts, vmax=vmax, op=L["operator"].fillna(""), geom=g, xy=cxy, lon=clon, lat=clat)
    rep["ways_considered"] = int(len(L))
    out, cut_counts = np.zeros(len(L), bool), {}
    for rule in (cfg.cuts if cfg.cuts is not None else default_cuts(cfg)):
        m = np.asarray(rule.mask(view), bool)
        cut_counts[rule.name] = int((m & ~out).sum())  # each way counts under the first rule that cuts it
        out |= m
    rep["cut"] = cut_counts
    L = L[~out]
    ways_all["cut"] = ~ways_all.index.isin(L.index)
    L = L.reset_index(drop=True)
    state.L, state.ways_all = L, ways_all
    for src, r in state.voltage_reports.items():
        r["inferred_ways_after_cuts"] = int(L["voltage_src"].str.startswith(src).sum())
    L["classes"] = L["voltage"].map(lambda v: [P.kv_class(x) for x in parse_volts(v)])
    L["ckts"] = [circuits_per_voltage(c, cb, len(k)) for c, cb, k in zip(L["circuits"], L["cables"], L["classes"])]
    L["wires_by"] = [wires_per_voltage(w, len(k)) for w, k in zip(L["wires"], L["classes"])]
    # circuits=1 on a 345000;345000 way: the voltages win (one circuit each), and the conflict is counted
    few = sorted(int(o) for o, c, k in zip(L["osm_id"], L["circuits"], L["classes"])
                 if str(c).strip().isdigit() and 0 < int(c) < len(k))
    rep["tag_conflicts"] = {"circuits_below_voltages": {"ways": len(few), "osm_ids": few}}
    lg = L["geom"].to_numpy()
    log(f"  ways kept: {len(L)} (cut {rep['cut']})")

    # ---- 2. stations: converters, yard merging -----------------------------------------------------------
    sg = geoms(S)
    S["geom"] = sg
    kept_side = S["osm_id"].astype(int).isin(list(cfg.converter_keep_osm_ids)).to_numpy()
    is_conv = (S["substation"].fillna("").str.contains("converter") | S["name"].fillna("").str.contains(cfg.converter_name)) \
        & ~kept_side
    conv = S[is_conv].copy()
    conv_pts = shapely.centroid(conv["geom"].to_numpy())
    if len(conv):
        near = (shapely.distance(sg, shapely.union_all(conv_pts)) < cfg.converter_exclusion_m) & ~kept_side
    else:
        near = np.zeros(len(S), bool)
    rep["converters"] = conv["name"].fillna("(unnamed)").tolist()
    rep["stations_excluded_near_converters"] = int(near.sum())
    rep["converter_zone_kept"] = sorted(S["name"][kept_side & ~is_conv].fillna("(unnamed)"))
    S = S[~near].reset_index(drop=True)
    sg = S["geom"].to_numpy()
    sg = np.array([g if g.geom_type in ("Polygon", "MultiPolygon") else g.buffer(100.0) for g in sg], dtype=object)
    S["geom"] = sg
    S["stem"] = S["name"].map(name_stem)
    S["kvs"] = S["voltage"].map(lambda v: frozenset(c for c in (P.kv_class(x) for x in parse_volts(v)) if c))
    tree = shapely.STRtree(sg)
    uf = UF(len(S))
    a_idx, b_idx = tree.query(sg, predicate="dwithin", distance=cfg.yard_name_m)
    for a, b in zip(a_idx, b_idx):
        if a >= b:
            continue
        d = sg[a].distance(sg[b])
        sa, sb = S.at[a, "stem"], S.at[b, "stem"]
        if d <= cfg.yard_touch_m or (d <= cfg.yard_near_m and (not sa or not sb or S.at[a, "kvs"] != S.at[b, "kvs"])) \
                or (sa and sa == sb):
            uf.union(a, b)
    S["root"] = [uf.find(i) for i in range(len(S))]
    if hooks.yard_kvs is not None:  # after the merge rule, which reads OSM's own tags
        extra = hooks.yard_kvs()
        S["kvs"] = [k | extra.get(int(o), frozenset()) for o, k in zip(S["osm_id"], S["kvs"])]
    stations = _station_table(S)
    state.S, state.stations = S, stations
    if hooks.on_stations is not None:
        hooks.on_stations(stations)
    rep["osm_substations"] = int(len(S))
    rep["stations_after_yard_merge"] = int(len(stations))
    key_of_root = S.groupby("root")["osm_id"].min()  # a merged yard is keyed on its smallest osm_id (_station_table)
    st_of_row = np.array([f"S{int(key_of_root[r])}" for r in S["root"]], dtype=object)
    snap_geom = shapely.buffer(sg, cfg.snap_m)
    snap_tree = shapely.STRtree(snap_geom)

    # ---- 3. nodes: ends, free-end snapping, taps, mid-span stations -----------------------------------------
    ends = np.array([[shapely.get_point(g, 0), shapely.get_point(g, -1)] for g in lg]).ravel()
    end_id = _end_ids(L["osm_id"])  # a junction's or tap's key: its way's osm_id and end, never a row position
    exy = shapely.get_coordinates(ends)
    ne = len(ends)
    node_of = np.empty(ne, dtype=object)
    hit_e, hit_s = snap_tree.query(ends, predicate="intersects")
    first: dict[int, int] = {}
    for e, s in zip(hit_e, hit_s):
        if e not in first or sg[s].distance(ends[e]) < sg[first[e]].distance(ends[e]):
            first[e] = s
    for e, s in first.items():
        node_of[e] = st_of_row[s]
    uf = UF(ne)
    for a, b in cKDTree(exy).query_pairs(cfg.cluster_m):
        uf.union(a, b)
    root = np.array([uf.find(i) for i in range(ne)])
    csize = np.bincount(root, minlength=ne)
    # a cluster that touches a station is that station
    clus_station: dict[int, str] = {}
    for e in range(ne):
        if node_of[e] is not None:
            clus_station.setdefault(int(root[e]), node_of[e])
    for e in range(ne):
        if node_of[e] is None:
            node_of[e] = clus_station.get(int(root[e]), f"P{end_id[int(root[e])]}")
    # taps: an unsnapped end lying on another way's interior splits that way
    line_tree = shapely.STRtree(lg)
    splits: dict[int, dict[float, str]] = defaultdict(dict)
    free = [e for e in range(ne) if node_of[e].startswith("P")]
    taps = 0
    for e in free:
        p = ends[e]
        for j in line_tree.query(p, predicate="dwithin", distance=cfg.cluster_m):
            if j == e // 2:
                continue
            gj = lg[j]
            s = gj.project(p)
            if s > cfg.cluster_m and gj.length - s > cfg.cluster_m:
                splits[int(j)][float(s)] = node_of[e]
                taps += 1
                break
    tapped = {n for d in splits.values() for n in d.values()}
    rep["taps"] = taps
    # free ends (cluster of one, not a tap): snap to a station within 1 km, or a plant stub within 300 m
    deg = defaultdict(int)
    for e in range(ne):
        deg[node_of[e]] += 1
    free_ends = [e for e in free if deg[node_of[e]] == 1 and node_of[e] not in tapped]
    plant_pts = geoms(PL)
    plant_tree = shapely.STRtree(plant_pts)
    snapped = stubs = 0
    stub_names: dict[str, tuple[str, float, float]] = {}
    still_free = []
    for e in free_ends:
        p = ends[e]
        j = snap_tree.query_nearest(p, max_distance=cfg.free_snap_m)
        if len(j):
            node_of[e] = st_of_row[j[0]]
            snapped += 1
            continue
        k = plant_tree.query_nearest(p, max_distance=cfg.plant_stub_m)
        if len(k):
            key = f"G{int(PL.osm_id.iloc[k[0]])}"
            node_of[e] = key
            stub_names[key] = (PL["name"].iloc[k[0]] or "plant tie", p.x, p.y)
            stubs += 1
            continue
        still_free.append(e)
    rep["free_ends"] = len(free_ends)
    rep["free_ends_snapped_to_station"] = snapped
    rep["free_ends_plant_stub"] = stubs
    # mid-span stations of the way's voltage split the way, for the voltages the station has: its OSM tag's, or a line
    # of that class ending in it. A way's other classes pass by (a 345/138 kV way through a yard tagged 138 kV keeps
    # its 345 kV circuit whole, and the yard gets no 345 kV bus and no bank no record shows).
    ending: dict[str, set] = defaultdict(set)  # station -> the classes of the ways that end in it
    for e in range(ne):
        ending[node_of[e]].update(c for c in L.at[e // 2, "classes"] if c)
    only: dict[int, dict[float, set]] = defaultdict(dict)  # way -> cut -> the classes cut there (none: every class)
    midspan = 0
    w_idx, s_idx = snap_tree.query(lg, predicate="intersects")
    for w, s in zip(w_idx, s_idx):
        key = st_of_row[s]
        if key in (node_of[2 * w], node_of[2 * w + 1]):
            continue
        kvs = S.at[s, "kvs"]
        cls = set(c for c in L.at[w, "classes"] if c)
        if not kvs or not (kvs & cls):
            continue
        gw = lg[w]
        sp = gw.project(shapely.centroid(sg[s]))
        if sp > cfg.snap_m and gw.length - sp > cfg.snap_m:
            splits[int(w)][float(sp)] = key
            cut = cls & (set(kvs) | ending[key])
            if cut != cls:
                only[int(w)][float(sp)] = cut
            midspan += 1
    rep["midspan_station_splits"] = midspan

    # ---- 4-6. edges per (segment, kV class), the island trace, dangling chains pruned -------------------------
    to_m = Transformer.from_crs(4326, cfg.crs, always_xy=True)
    seed_keys = None if cfg.seeds is None else set()
    for lon, lat in cfg.seeds or ():
        j = snap_tree.query_nearest(Point(*to_m.transform(lon, lat)), max_distance=cfg.seed_m)
        if len(j):
            seed_keys.add(st_of_row[j[0]])
    E = _edges(L, lg, node_of, splits, params=P, only=only)
    log(f"  edges: {len(E)} (taps {taps}, mid-span splits {midspan}, free ends {len(free_ends)}: "
        f"{snapped} snapped, {stubs} plant stubs)")
    K1, by_node, t1 = _trace(E, seed_keys)

    # ---- 7. far snap: free ends that leave a chain dangling or an island dropped, then trace again ------------
    kept1 = set(K1.a) | set(K1.b)
    main = stations[stations.key.isin(kept1)].reset_index(drop=True)
    main_tree = shapely.STRtree(main["geom"].to_numpy())
    conv_zone = shapely.union_all(conv_pts).buffer(cfg.converter_exclusion_m) if len(conv) else None
    fsnaps, fends, gaps = [], [], {}
    within = cfg.far_snap_area()
    zone_ops = cfg.converter_zone_operators
    cand = []  # (end, its report row, its classes, its own segment's length)
    for e in still_free:
        if node_of[e] in kept1:
            continue
        w, p = e // 2, ends[e]
        cls = {c for c in L.at[w, "classes"] if c}
        lon, lat = _ll([p.x], [p.y])
        rec = {"way": int(L.at[w, "osm_id"]), "kv": "/".join(f"{c:g}" for c in sorted(cls, reverse=True)),
               "lon": round(float(lon[0]), 4), "lat": round(float(lat[0]), 4)}
        fends.append(rec)
        if within is not None and not shapely.contains_xy(within, p.x, p.y):
            rec["outcome"] = cfg.labels["outside_region"]
            continue
        if conv_zone is not None and conv_zone.contains(p) and not (zone_ops and zone_ops.search(_tag(L.at[w, "operator"]))):
            rec["outcome"] = cfg.labels["converter_zone"]
            continue
        cut = splits.get(w, {})  # the end's own segment: a fragment shorter than its gap would be mostly invented
        cand.append((e, rec, cls, (min(cut) if e % 2 == 0 else lg[w].length - max(cut)) if cut else lg[w].length))
    # free ends of one class within cfg.join_m of each other are one line OSM maps with a gap: nearest pairs first, and
    # neither end's segment shorter than the gap
    joined: set[int] = set()
    if len(cand) > 1:
        cxy_ = np.array([[ends[c[0]].x, ends[c[0]].y] for c in cand])
        pairs = sorted(cKDTree(cxy_).query_pairs(cfg.join_m, output_type="ndarray").tolist(),
                       key=lambda ij: float(np.hypot(*(cxy_[ij[0]] - cxy_[ij[1]]))))
        for i, j in pairs:
            (e1, r1, c1, seg1), (e2, r2, c2, seg2) = cand[i], cand[j]
            d = float(np.hypot(*(cxy_[i] - cxy_[j])))
            if e1 in joined or e2 in joined or e1 // 2 == e2 // 2 or not (c1 & c2) or d > min(seg1, seg2):
                continue
            node_of[e2] = node_of[e1]
            gaps[e2] = LineString([(ends[e2].x, ends[e2].y), (ends[e1].x, ends[e1].y)])
            joined |= {e1, e2}
            r1.update(outcome="joined", target=node_of[e1], name=f"OSM way {r2['way']}", dist_m=round(d))
            r2.update(outcome="joined", target=node_of[e1], name=f"OSM way {r1['way']}", dist_m=round(d))
            fsnaps.append((r2["way"], node_of[e1], f"joined {round(d)} m to OSM way {r1['way']}"))
    # the network's lines by class, for taps: a free end near a line of its class taps it there
    row_of = {int(o): i for i, o in enumerate(L.osm_id)}
    net_lines = {kv: (shapely.STRtree(g.geom.to_numpy()), g.way.to_numpy()) for kv, g in K1.groupby("kv")}
    for e, rec, cls, seg_m in cand:
        if e in joined:
            continue
        w, p = e // 2, ends[e]
        best = None  # nearest station on the network whose OSM voltages include the way's class (or are untagged),
        for j in main_tree.query(p, predicate="dwithin", distance=cfg.far_probe_m):  # not the way's own other end
            kvs = set(main.at[j, "kvs"])
            if (kvs and not (kvs & cls)) or main.at[j, "key"] == node_of[e ^ 1]:
                continue
            d = float(main.at[j, "geom"].distance(p))
            if best is None or d < best[0]:
                best = (d, int(j))
        tap = None  # nearest network line of the way's class, not the way itself; a way with two voltages only at a
        for kv in cls & set(net_lines):  # node it has (a new split would put a phantom bank at the junction)
            tr, way_ids = net_lines[kv]
            for j in tr.query(p, predicate="dwithin", distance=cfg.tap_snap_m):
                wj = row_of[int(way_ids[j])]
                if way_ids[j] == rec["way"] or (len({c for c in L.at[wj, "classes"] if c}) > 1
                                                and _tap_node(lg[wj], wj, p, node_of, splits, "", cfg.snap_m)[2] is not None):
                    continue
                d = float(tr.geometries[j].distance(p))
                if tap is None or d < tap[0]:
                    tap = (d, wj, kv)
        k, dk = plant_tree.query_nearest(p, max_distance=cfg.far_plant_m, return_distance=True)
        pname = split_at = None
        if tap is not None and (best is None or tap[0] < best[0]) and (not len(k) or tap[0] < dk[0]):
            d, wj = tap[0], tap[1]
            key, to, split_at = _tap_node(lg[wj], wj, p, node_of, splits, f"T{end_id[e]}", cfg.snap_m)
            nm = f"{tap[2]:g} kV OSM way {int(L.osm_id.iat[wj])}"
            rec["outcome"] = "line tap"
        elif best is not None and best[0] <= cfg.far_snap_m and (not len(k) or best[0] <= dk[0]):
            d, key = best[0], main.at[best[1], "key"]
            nm = main.at[best[1], "name"] or f"OSM {key[1:]}"
            to = nearest_points(main.at[best[1], "geom"], p)[0]
            rec["outcome"] = "station"
        elif len(k):
            d, key, to = float(dk[0]), f"G{int(PL.osm_id.iloc[k[0]])}", plant_pts[k[0]]
            pname = PL["name"].iloc[k[0]] or "plant tie"
            nm = f"{pname} (plant stub)"
            rec["outcome"] = "plant stub"
        else:
            rec["outcome"] = "no station or plant in reach"
            if best is not None:
                rec["nearest_station_m"] = round(best[0])
            continue
        if d > seg_m:
            rec.update(outcome="gap longer than the end's segment", nearest_station_m=round(d))
            continue
        if split_at is not None:
            splits[tap[1]][split_at] = key
        if pname is not None:
            stub_names.setdefault(key, (pname, to.x, to.y))
        node_of[e] = key
        gaps[e] = LineString([(p.x, p.y), (to.x, to.y)])
        rec.update(target=key, name=nm, dist_m=round(d))
        verb = "line tap" if rec["outcome"] == "line tap" else "far-snap"
        fsnaps.append((rec["way"], key, f"{verb} {round(d)} m to {nm}"))
    if fsnaps:
        E, by_node, t2 = _trace(_edges(L, lg, node_of, splits, gaps, params=P, only=only), seed_keys)
    else:
        E, t2 = K1, t1
    rep.update({k: v for k, v in t2.items() if not k.endswith("_keys")})
    E["topo_fix"], groups = _restored(E, K1, t1["island_keys"], fsnaps)
    for src, r in state.voltage_reports.items():
        r["in_network_circuit_km_by_kv"] = {f"{kv:g}": round(float((g.km * g.ckt).sum()), 1)
                                            for kv, g in E[E.vsrc.str.startswith(src)].groupby("kv")}
    rkm: dict = defaultdict(float)
    kind_km: dict = defaultdict(float)
    fix_km: dict = defaultdict(float)
    for g in groups:
        for kv, km in g["circuit_km_by_kv"].items():
            rkm[kv] += km
            kind_km[g["kind"]] += km
            fix_km[next((f for f in ("line tap", "joined") if g["topo_fix"].startswith(f)), "far-snap")] += km
    outcomes = pd.Series([r["outcome"] for r in fends], dtype=object).value_counts()
    rep["far_snap"] = {
        "radius_m": cfg.far_snap_m, "plant_m": cfg.far_plant_m,
        "first_trace": {k: t1[k] for k in ("dropped_islands", "dropped_island_km", "dangling_edges_pruned")},
        "candidates": len(fends), "outcomes": {k: int(v) for k, v in outcomes.items()},
        "restored_circuit_km_by_kv": {k: round(v, 1) for k, v in sorted(rkm.items())},
        "restored_km_by_kind": {k: round(kind_km[k], 1) for k in ("chain", "island")},
        "restored_km_by_fix": {k: round(v, 1) for k, v in sorted(fix_km.items())},
        "tap_m": cfg.tap_snap_m, "join_m": cfg.join_m, "restored": groups, "ends": fends}
    log(f"  far snap: {len(fsnaps)} of {len(fends)} free ends, {len(groups)} groups restored "
        f"({rep['far_snap']['restored_circuit_km_by_kv']} circuit-km)")

    # ---- 8. collapse degree-2 junctions (same kV, circuits, cable/bundle) -------------------------------
    E, rep["junctions_collapsed"], rep["loop_edges_dropped"] = _collapse(E)

    # ---- 9. what a client adds to the edges (records OSM cannot show) ------------------------------------------
    if hooks.after_collapse is not None:
        E, xf_add = hooks.after_collapse(state, E)
    else:
        E["added"], E["added_record"], E["added_conductor"], E["added_len_km"] = "", "", "", np.nan
        xf_add, rep["additions"] = {}, []

    # ---- 10. buses, branches -------------------------------------------------------------------------------
    stn = stations.set_index("key")
    nodes = sorted(set(E.a) | set(E.b))
    node_xy = {}
    for n in nodes:
        if n in stn.index:
            node_xy[n] = (stn.at[n, "x"], stn.at[n, "y"])
        elif n in stub_names:
            node_xy[n] = stub_names[n][1:]
    for a, b, gm in zip(E.a, E.b, E.geom):
        c = shapely.get_coordinates(gm)
        node_xy.setdefault(a, tuple(c[0]))
        node_xy.setdefault(b, tuple(c[-1]))
    bus_keys = sorted({(a, kv) for a, kv in zip(E.a, E.kv)} | {(b, kv) for b, kv in zip(E.b, E.kv)},
                      key=lambda t: (t[0], -t[1]))
    splits_x, rep["tower_splits"] = _tower_splits(E, set(stn.index) | set(stub_names), xf_add)
    node_levels: dict = defaultdict(list)
    for n, kv in bus_keys:  # highest first
        node_levels[n].append(kv)
    bidx = {k: i for i, k in enumerate(bus_keys)}
    bx = np.array([node_xy[n][0] for n, _ in bus_keys])
    by = np.array([node_xy[n][1] for n, _ in bus_keys])
    blon, blat = _ll(bx, by)
    names, kinds = [], []
    junction_no = 0
    jn: dict[str, int] = {}
    for n, kv in bus_keys:
        if n in stn.index:
            nm = stn.at[n, "name"] or f"OSM {n[1:]}"
            kinds.append("station")
        elif n in stub_names:
            nm = f"{stub_names[n][0]} (tie)"
            kinds.append("plant-tie")
        else:
            if n not in jn:
                junction_no += 1
                jn[n] = junction_no
            levels = node_levels[n]
            multi = any((n, hi, lo) not in splits_x for hi, lo in zip(levels[:-1], levels[1:]))
            nm = f"{'Unmapped station' if multi else 'Junction'} {jn[n]}"
            kinds.append("unmapped-station" if multi else "junction")
        names.append(f"{nm} {int(kv)}")
    buses = pd.DataFrame({"node": [n for n, _ in bus_keys], "kv": [kv for _, kv in bus_keys], "x": bx, "y": by,
                          "lon": blon, "lat": blat, "name": names, "kind": kinds})
    rows = []
    for e in E.itertuples():
        coords = shapely.get_coordinates(e.geom.simplify(150.0))
        lon, lat = _ll(coords[:, 0], coords[:, 1])
        path = np.round(np.c_[lon, lat], 4).tolist()
        for k in range(int(e.ckt)):
            rows.append({"f": bidx[(e.a, e.kv)], "t": bidx[(e.b, e.kv)], "kind": "line", "kv": e.kv, "km": e.km,
                         "circuit": k + 1, "of": int(e.ckt), "r": e.r, "x": e.x, "b": e.bch, "rate": e.rate,
                         "ways": e.ways, "type": e.type, "comp": False, "path": path, "topo_fix": e.topo_fix,
                         "voltage_src": e.vsrc, "comp_site": "", "added": e.added, "added_record": e.added_record,
                         "added_conductor": e.added_conductor, "added_len_km": e.added_len_km})
    # transformers between adjacent levels inside a station (or a plant tie with several voltages)
    lvl = defaultdict(list)
    for (n, kv), i in bidx.items():
        lvl[n].append((kv, i))
    lower_ckts = defaultdict(int)
    for rr in rows:
        lower_ckts[rr["f"]] += 1
        lower_ckts[rr["t"]] += 1
    old_bus = set(zip(K1.a, K1.kv)) | set(zip(K1.b, K1.kv))
    nx_ = 0
    for n, lst in lvl.items():
        if len(lst) < 2:
            continue
        lst.sort(reverse=True)
        for (hi, ih), (lo, il) in zip(lst[:-1], lst[1:]):
            if (n, hi, lo) in splits_x:  # a shared-tower line splitting outside any yard: no transformer
                continue
            mva, r, x = P.xfmr_pu(hi, lo)
            ad = xf_add.get((n, hi, lo))
            banks = ad.banks if ad else 2 if lower_ckts[il] >= 3 else 1
            fix = "" if ad or ((n, hi) in old_bus and (n, lo) in old_bus) else "far-snap: new voltage level"
            for k in range(banks):
                rows.append({"f": ih, "t": il, "kind": "transformer", "kv": hi, "km": 0.0, "circuit": k + 1, "of": banks,
                             "r": r, "x": x, "b": 0.0, "rate": mva, "ways": "", "type": f"{int(hi)}/{int(lo)} kV {int(mva)} MVA",
                             "comp": False, "path": None, "topo_fix": fix, "voltage_src": "", "comp_site": "",
                             "added": ad.source if ad else "", "added_record": "", "added_conductor": "",
                             "added_len_km": np.nan})
                nx_ += 1
            if ad:
                next(a for a in rep["additions"] if a["id"] == ad.id).update(status="added", banks=banks)
    # banks between two yards: a record's unit whose own low-side yard OSM does not trace, on the bus that stands for it
    for key, ad in xf_add.items():
        if len(key) != 4 or (key[0], key[1]) not in bidx or (key[2], key[3]) not in bidx:
            continue
        mva, r, x = P.xfmr_pu(key[1], key[3])
        for k in range(ad.banks):
            rows.append({"f": bidx[(key[0], key[1])], "t": bidx[(key[2], key[3])], "kind": "transformer", "kv": key[1],
                         "km": 0.0, "circuit": k + 1, "of": ad.banks, "r": r, "x": x, "b": 0.0, "rate": mva, "ways": "",
                         "type": f"{int(key[1])}/{int(key[3])} kV {int(mva)} MVA", "comp": False, "path": None,
                         "topo_fix": "", "voltage_src": "", "comp_site": "", "added": ad.source, "added_record": "",
                         "added_conductor": "", "added_len_km": np.nan})
            nx_ += 1
        next(a for a in rep["additions"] if a["id"] == ad.id).update(status="added", banks=ad.banks)
    # circuit ids per bus pair and kind: parallel ways (and a doubled voltage tag) each counted theirs from 1
    per_pair: dict = defaultdict(int)
    for rr in rows:
        per_pair[(min(rr["f"], rr["t"]), max(rr["f"], rr["t"]), rr["kind"])] += 1
        rr["circuit"] = per_pair[(min(rr["f"], rr["t"]), max(rr["f"], rr["t"]), rr["kind"])]
    for rr in rows:
        rr["of"] = per_pair[(min(rr["f"], rr["t"]), max(rr["f"], rr["t"]), rr["kind"])]
    if hooks.compensate is not None:
        rep["series_caps"] = hooks.compensate(rows, kinds, names, bidx)
    branches = pd.DataFrame(rows)
    rep["buses"] = int(len(buses))
    rep["branches"] = int(len(branches))
    rep["lines"] = int((branches.kind == "line").sum())
    rep["transformers"] = nx_
    rep["series_compensated_branches"] = int(branches.comp.sum())
    lines = branches[branches.kind == "line"]
    rep["circuit_km_by_kv"] = {f"{kv:g}": round(float(g.km.sum()), 1) for kv, g in lines.groupby("kv")}
    conv_xy = shapely.get_coordinates(conv_pts) if len(conv) else np.zeros((0, 2))
    clon, clat = _ll(conv_xy[:, 0], conv_xy[:, 1]) if len(conv) else (np.zeros(0), np.zeros(0))
    converters = pd.DataFrame({"name": conv["name"].fillna("").tolist(), "x": conv_xy[:, 0], "y": conv_xy[:, 1],
                               "lon": clon, "lat": clat})
    log(f"  network: {rep['buses']} buses, {rep['lines']} line circuits, {nx_} transformers")
    if hooks.finish is not None:
        hooks.finish(buses, branches, rep)
    return Net(buses, branches, stations, converters, rep)


def _tower_splits(E: pd.DataFrame, yards: set, xf_add: dict) -> tuple[set, dict]:
    """The (node, hi kV, lo kV) level pairs outside any yard that one OSM way carries both into: a shared-tower line
    splitting at a tower, where no transformer stands. Each stays out of the transformers unless it is the only link
    between its two levels' parts of the network (then kept, as the trace kept it). Returns the pairs left out and
    the counts."""
    ways = defaultdict(set)
    for a, b, kv, w in zip(E.a, E.b, E.kv, E.ways if "ways" in E else E.way.astype(str)):
        ws = set(str(w).split(";")) - {""}
        ways[(a, kv)] |= ws
        ways[(b, kv)] |= ws
    levels = defaultdict(set)
    for n, kv in ways:
        levels[n].add(kv)
    cand, banks = [], []
    for n in sorted(levels):
        ks = sorted(levels[n], reverse=True)
        for hi, lo in zip(ks[:-1], ks[1:]):
            shared = n[0] not in "SG" and n not in yards and (n, hi, lo) not in xf_add and ways[(n, hi)] & ways[(n, lo)]
            (cand if shared else banks).append((n, hi, lo))
    root: dict = {}

    def find(k):
        root.setdefault(k, k)
        while root[k] != k:
            root[k] = root[root[k]]
            k = root[k]
        return k

    def union(a, b):
        root[find(a)] = find(b)

    for a, b, kv in zip(E.a, E.b, E.kv):
        union((a, kv), (b, kv))
    for n, hi, lo in banks:
        union((n, hi), (n, lo))
    for key in xf_add:
        if len(key) == 4:
            union((key[0], key[1]), (key[2], key[3]))
    out, kept = set(), 0
    for n, hi, lo in cand:
        if find((n, hi)) == find((n, lo)):
            out.add((n, hi, lo))
        else:  # the only link between the two parts: dropping it would island one
            union((n, hi), (n, lo))
            kept += 1
    return out, {"left_out": len(out), "kept_as_only_link": kept}


def _edges(L: pd.DataFrame, lg: np.ndarray, node_of: np.ndarray, splits: dict,
           gaps: dict | None = None, *, params, only: dict | None = None) -> pd.DataFrame:
    """One edge per (way segment between nodes, kV class) with typical parameters; `ek` identifies it across traces
    and `s0`, `s1` give its span along the way. A far-snapped end's segment is extended by its gap (end → station),
    so the gap counts in its length. `only` (way -> cut -> classes) names the cuts that split some of a way's classes
    only (a mid-span station without the others): the rest pass that cut by."""
    gaps, only = gaps or {}, only or {}
    edges = []  # a, b, kv, circuits, km, cable, wires, way osm_id, coords, voltage source, segment key, span
    for w in range(len(L)):
        gw = lg[w]
        row = L.iloc[w]
        cable = _tag(row["type"]) == "cable" or _tag(row["location"]) == "underground"
        cuts = sorted(splits.get(w, {}).items())
        partial = only.get(w, {})
        mine_edges = []  # (span start, class position, edge): the order is along the way, then by class
        for ci, (kv, c, wires) in enumerate(zip(row["classes"], row["ckts"], row["wires_by"])):
            if kv is None:
                continue
            mine = [(s, n) for s, n in cuts if s not in partial or kv in partial[s]]
            pts = [(0.0, node_of[2 * w])] + mine + [(gw.length, node_of[2 * w + 1])]
            for m, ((s0, n0), (s1, n1)) in enumerate(zip(pts[:-1], pts[1:])):
                if s1 - s0 < 1.0 or n0 == n1:
                    continue
                seg = substring(gw, s0, s1)
                if (m == 0 and 2 * w in gaps) or (m == len(pts) - 2 and 2 * w + 1 in gaps):
                    g = shapely.get_coordinates(seg)
                    if m == 0 and 2 * w in gaps:
                        g = np.vstack([shapely.get_coordinates(gaps[2 * w])[::-1], g[1:]])
                    if m == len(pts) - 2 and 2 * w + 1 in gaps:
                        g = np.vstack([g, shapely.get_coordinates(gaps[2 * w + 1])[1:]])
                    seg = LineString(g)
                mine_edges.append((s0, ci, (n0, n1, kv, c, seg.length / 1000.0, bool(cable), wires, int(row["osm_id"]),
                                            seg, row["voltage_src"], f"{int(row['osm_id'])}:{s0:.1f}:{kv:g}", s0, s1)))
        edges += [e for _, _, e in sorted(mine_edges, key=lambda t: (t[0], t[1]))]
    E = pd.DataFrame(edges, columns=["a", "b", "kv", "ckt", "km", "cable", "wires", "way", "geom", "vsrc", "ek",
                                     "s0", "s1"])
    P = params
    types = [P.line_type(kv, w, c) for kv, w, c in zip(E.kv, E.wires, E.cable)]
    pu = np.array([P.line_pu(kv, km, t) for kv, km, t in zip(E.kv, E.km, types)]).reshape(-1, 3)
    E["r"], E["x"], E["bch"] = pu[:, 0], pu[:, 1], pu[:, 2]
    E["rate"] = [t.mva for t in types]
    E["type"] = [t.label for t in types]
    return E


def _trace(E: pd.DataFrame, seed_keys: set | None) -> tuple[pd.DataFrame, dict, dict]:
    """The island (the bus graph's component, lines plus in-station transformers, that holds the seed stations; the
    largest component when `seed_keys` is None)
    without the dangling chains that end at a non-station point (one neighbour, over one edge or several parallel
    ones); also the kV levels per node and the counts."""
    import networkx as nx

    G = nx.Graph()
    for a, b, kv in zip(E.a, E.b, E.kv):
        G.add_edge((a, kv), (b, kv))
    by_node = defaultdict(set)
    for n, kv in G.nodes:
        by_node[n].add(kv)
    for n, kvs in by_node.items():
        if len(kvs) > 1:
            ks = sorted(kvs, reverse=True)
            for hi, lo in zip(ks[:-1], ks[1:]):
                G.add_edge((n, hi), (n, lo))
    comps = sorted(nx.connected_components(G), key=len, reverse=True)
    seeds = comps[0] if seed_keys is None and comps else {(k, kv) for k in (seed_keys or ()) for kv in by_node.get(k, ())}
    island = set().union(*[c for c in comps if c & seeds])
    small = [c for c in comps if not (c & seeds)]
    in_isl = np.array([(a, kv) in island for a, kv in zip(E.a, E.kv)], dtype=bool)
    st = {"seed_buses": len(seeds), "components": len(comps), "dropped_islands": len(small),
          "dropped_island_km": round(float(E.km[~in_isl].sum()), 1), "island_keys": set(E.ek[~in_isl])}
    E = E[in_isl].reset_index(drop=True)
    pruned, pruned_keys = 0, set()
    stationish = lambda n: n[0] in "SG" or len(by_node.get(n, ())) > 1  # noqa: E731
    while True:  # a dead end has one neighbour, however many parallel edges reach it
        ka = E.a + "@" + E.kv.astype(str)
        kb = E.b + "@" + E.kv.astype(str)
        cnt = pd.DataFrame({"k": pd.concat([ka, kb]), "o": pd.concat([E.b, E.a])}).drop_duplicates()["k"].value_counts()
        dead = ((cnt.reindex(ka).to_numpy() == 1) & ~E.a.map(stationish).to_numpy()) | \
               ((cnt.reindex(kb).to_numpy() == 1) & ~E.b.map(stationish).to_numpy())
        if not dead.any():
            break
        pruned += int(dead.sum())
        pruned_keys |= set(E.ek[dead])
        E = E[~dead].reset_index(drop=True)
    st["dangling_edges_pruned"] = pruned
    st["pruned_keys"] = pruned_keys
    return E, by_node, st


def _tap_node(g: LineString, w: int, p: Point, node_of: np.ndarray, splits: dict,
              new_key: str, snap_m: float) -> tuple[str, Point, float | None]:
    """Where a free end at p taps way row w (geometry g): a node the way already has within snap_m of the foot of the
    perpendicular, else a new junction there, whose split position is returned for the caller to add."""
    s = g.project(p)
    at = [(0.0, node_of[2 * w]), *sorted(splits.get(w, {}).items()), (g.length, node_of[2 * w + 1])]
    pos, key = min(at, key=lambda t: abs(t[0] - s))
    if abs(pos - s) <= snap_m:
        return key, g.interpolate(pos), None
    return new_key, g.interpolate(s), float(s)


def _restored(E: pd.DataFrame, K1: pd.DataFrame, island1: set, fsnaps: list) -> tuple[list[str], list[dict]]:
    """`topo_fix` per edge: the far snaps, taps and joins that brought it in. Edges the first trace did not keep (a
    network line a tap splits keeps its own segments) form groups joined at buses off that trace's network; each
    group carries the fixes that reached it."""
    labels = [""] * len(E)
    old = defaultdict(list)
    for w, kv, s0, s1 in zip(K1.way, K1.kv, K1.s0, K1.s1):
        old[(w, kv)].append((s0, s1))
    new = np.flatnonzero([not any(a - 1.0 <= s0 and s1 <= b + 1.0 for a, b in old.get((w, kv), ()))
                          for w, kv, s0, s1 in zip(E.way, E.kv, E.s0, E.s1)])
    if not len(new):
        return labels, []
    main_b = set(zip(K1.a, K1.kv)) | set(zip(K1.b, K1.kv))
    uf = UF(len(new))
    at = defaultdict(list)
    for i, r in enumerate(new):
        for n in (E.a.iat[r], E.b.iat[r]):
            if (n, E.kv.iat[r]) not in main_b:
                at[(n, E.kv.iat[r])].append(i)
    for lst in at.values():
        for i in lst[1:]:
            uf.union(lst[0], i)
    snaps = defaultdict(list)
    way, a, b = E.way.to_numpy()[new], E.a.to_numpy()[new], E.b.to_numpy()[new]
    for w, key, lab in fsnaps:
        for i in np.flatnonzero((way == w) & ((a == key) | (b == key))):
            snaps[uf.find(int(i))].append(lab)
    members = defaultdict(list)
    for i in range(len(new)):
        members[uf.find(i)].append(int(new[i]))
    groups = []
    for root, rows in members.items():
        lab = "; ".join(dict.fromkeys(snaps.get(root, []))) or "far-snap (restored with its network)"
        ckm: dict = defaultdict(float)
        for r in rows:
            labels[r] = lab
            ckm[f"{E.kv.iat[r]:g}"] += float(E.km.iat[r]) * int(E.ckt.iat[r])
        groups.append({"topo_fix": lab, "kind": "island" if any(E.ek.iat[r] in island1 for r in rows) else "chain",
                       "ways": sorted({int(E.way.iat[r]) for r in rows}),
                       "circuit_km_by_kv": {k: round(v, 2) for k, v in sorted(ckm.items())}})
    groups.sort(key=lambda g: -sum(g["circuit_km_by_kv"].values()))
    return labels, groups


def _station_table(S: pd.DataFrame) -> pd.DataFrame:
    out = []
    for r, g in S.groupby("root"):
        named = g[g["name"].notna()]
        name = named["name"].iloc[0] if len(named) else None
        u = shapely.union_all(g["geom"].to_numpy())
        c = u.centroid
        kvs = sorted(set().union(*g["kvs"]), reverse=True)
        tags = ";".join(sorted(set(g["substation"].dropna())))
        ops = ";".join(sorted(set(g["operator"].dropna()))) if "operator" in g else ""
        out.append({"key": f"S{int(g.osm_id.min())}", "name": name, "osm_ids": [int(x) for x in g.osm_id],
                    "x": c.x, "y": c.y, "kvs": kvs, "tags": tags, "operators": ops, "geom": u})
    return pd.DataFrame(out)


def _collapse(E: pd.DataFrame) -> tuple[pd.DataFrame, int, int]:
    """Merge chains through non-station nodes that join exactly two compatible edges of one kV. A loop off one node
    through such junctions ends as a junction whose edges all lead back to that node: a dead end, dropped (and so is
    whatever that leaves dangling). Returns the edges, the junctions collapsed and the edges dropped."""
    from collections import deque

    E = E.copy()
    E["ways"] = E["way"].astype(str)
    recs = E.to_dict("records")
    alive = [True] * len(recs)
    inc = defaultdict(list)
    for i, r in enumerate(recs):
        inc[(r["a"], r["kv"])].append(i)
        inc[(r["b"], r["kv"])].append(i)
    node_kvs = defaultdict(set)
    for (n, kv) in inc:
        node_kvs[n].add(kv)
    collapsed = dropped = 0
    todo = deque(inc)
    while todo:
        n, kv = todo.popleft()
        if n[0] in "SG" or len(node_kvs[n]) > 1:
            continue
        lst = [i for i in inc[(n, kv)] if alive[i]]
        ends = {recs[i]["b"] if recs[i]["a"] == n else recs[i]["a"] for i in lst}
        if len(ends) == 1:  # every edge leads back to one node
            for i in lst:
                alive[i] = False
            dropped += len(lst)
            inc[(n, kv)] = []
            todo.append((ends.pop(), kv))
            continue
        if len(lst) != 2:
            continue
        i, j = lst
        ri, rj = recs[i], recs[j]
        if ri["cable"] != rj["cable"]:
            continue
        # orient i: (x … n), j: (n … y)
        gi = ri["geom"] if ri["b"] == n else ri["geom"].reverse()
        xi = ri["a"] if ri["b"] == n else ri["b"]
        gj = rj["geom"] if rj["a"] == n else rj["geom"].reverse()
        yj = rj["b"] if rj["a"] == n else rj["a"]
        merged = LineString(np.vstack([shapely.get_coordinates(gi), shapely.get_coordinates(gj)[1:]]))
        # the same circuits pass through a degree-2 junction; a missing circuits tag on one side undercounts
        longer = ri if ri["km"] >= rj["km"] else rj
        new = {**longer, "a": xi, "b": yj, "km": ri["km"] + rj["km"], "geom": merged, "ckt": max(ri["ckt"], rj["ckt"]),
               "r": ri["r"] + rj["r"], "x": ri["x"] + rj["x"], "bch": ri["bch"] + rj["bch"], "rate": min(ri["rate"], rj["rate"]),
               "ways": ri["ways"] + ";" + rj["ways"], "topo_fix": _join(ri["topo_fix"], rj["topo_fix"], "; "),
               "vsrc": _join(ri["vsrc"], rj["vsrc"], ";")}
        recs.append(new)
        alive.append(True)
        alive[i] = alive[j] = False
        k = len(recs) - 1
        for end in (xi, yj):
            inc[(end, kv)] = [m for m in inc[(end, kv)] if m not in (i, j)] + [k]
        inc[(n, kv)] = []
        collapsed += 1
    out = pd.DataFrame([r for r, a in zip(recs, alive) if a]).reset_index(drop=True)
    return out, collapsed, dropped


def _join(a: str, b: str, sep: str) -> str:
    return sep.join(dict.fromkeys(p for s in (a, b) for p in s.split(sep) if p))


__all__ = ["Net", "build_network", "parse_volts", "circuits_per_voltage", "wires_per_voltage", "name_stem", "UF",
           "continuity_voltage", "geoms", "to_lonlat"]
