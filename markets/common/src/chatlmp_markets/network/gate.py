"""The checks the Eastern Interconnection core is judged by (the N1 gate): ties by area pair and voltage against
published flows and tie lists; the network's line kilometres in each footprint against raw OpenStreetMap's on the same
footprint (`raw_osm_coverage`, `n1_table`) and against any official totals (`yardsticks`); and the assignment's
evidence and confidence coverage. Each function takes frames and returns frames; nothing here reads files.

A tie is any branch whose two terminals sit in different areas: `tie_table`. Published tie files name pairs of areas,
not lines (EIA-930's BA-to-BA interchange, SPP's per-neighbour flows), so the comparison is pair by pair:
`pairs_vs_published` says, for every pair either side names, whether the model has ties there and how many at each kV.
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping

import numpy as np
import pandas as pd
import shapely
from pyproj import Transformer
from shapely.geometry import LineString

from chatlmp.osm_region.network import circuits_per_voltage, parse_volts
from chatlmp.osm_region.region import non_ac_mask

from .assign import Decision

STRONG_TIERS = ("curated", "record", "operator")
RTO_SEAMS = ("PJM", "MISO", "SPP", "NYISO", "IESO")


def tie_table(branches: pd.DataFrame, buses: pd.DataFrame, decisions: Mapping[str, Decision], kinds: Mapping[str, str]) -> pd.DataFrame:
    """One row per branch whose two terminals are in different areas. `strong` says both terminals are real stations
    (not junctions on a line) whose area comes from a record or an operator tag; the rest are listed but flagged, since
    a polygon or graph label at a seam can invent a tie. `ways` are the OSM way ids of the branch. `area_a` sorts before
    `area_b`, and `a`, `sub_a`, `tier_a` and `conf_a` describe the terminal in `area_a` (`branch` keeps the direction)."""
    node = buses["node"].to_numpy(object)
    rows = []
    for i, (f, t, kv, kind, km, ways) in enumerate(zip(branches["f"], branches["t"], branches["kv"], branches["kind"], branches["km"], branches["ways"])):
        a, b = node[int(f)], node[int(t)]
        da, db = decisions.get(a), decisions.get(b)
        if da is None or db is None or not da.assigned or not db.assigned or da.area == db.area:
            continue
        station_ends = kinds.get(a) in ("station", "unmapped-station", "plant-tie") and kinds.get(b) in ("station", "unmapped-station", "plant-tie")
        strong = station_ends and da.tier in STRONG_TIERS and db.tier in STRONG_TIERS
        if db.area < da.area:  # the terminal columns follow the sorted areas: `a`, `sub_a`, `tier_a`, `conf_a` are area_a's end
            a, b, da, db = b, a, db, da
        rows.append({"branch": i, "kind": kind, "kv": float(kv), "km": float(km), "a": a, "b": b, "area_a": da.area, "area_b": db.area, "pair": f"{da.area}/{db.area}",
                     "sub_a": da.sub, "sub_b": db.sub, "tier_a": da.tier, "tier_b": db.tier,
                     "conf_a": float(da.confidence), "conf_b": float(db.confidence), "strong": bool(strong), "ways": str(ways)})
    return pd.DataFrame(rows, columns=["branch", "kind", "kv", "km", "a", "b", "area_a", "area_b", "pair", "sub_a", "sub_b", "tier_a", "tier_b", "conf_a", "conf_b", "strong", "ways"])


def tie_summary(ties: pd.DataFrame) -> pd.DataFrame:
    """Per area pair and kV: branches, line circuits, transformers, and those with `strong` terminals."""
    if not len(ties):
        return pd.DataFrame(columns=["pair", "kv", "branches", "lines", "transformers", "strong"])
    g = ties.groupby(["pair", "kv"])
    out = g.agg(branches=("branch", "size"), lines=("kind", lambda k: int((k == "line").sum())), transformers=("kind", lambda k: int((k != "line").sum())),
                strong=("strong", "sum")).reset_index()
    return out.sort_values(["pair", "kv"], ascending=[True, False]).reset_index(drop=True)


def pair_totals(ties: pd.DataFrame) -> pd.DataFrame:
    """Per area pair: tie branches by count and strong ones, and the voltages present."""
    if not len(ties):
        return pd.DataFrame(columns=["pair", "branches", "strong", "kvs"])
    g = ties.groupby("pair")
    return pd.DataFrame({"branches": g.size(), "strong": g["strong"].sum().astype(int),
                         "kvs": g["kv"].apply(lambda s: ",".join(f"{v:g}" for v in sorted(set(s), reverse=True)))}).reset_index()


# ---- published flow and tie lists ------------------------------------------------------------------------------------
EIA930_CODE = {"NYIS": "NYISO", "SWPP": "SPP", "ISNE": "ISONE", "FPL": "FRCC", "FPC": "FRCC", "TEC": "FRCC", "JEA": "FRCC", "SEC": "FRCC", "TAL": "FRCC", "GVL": "FRCC", "HST": "FRCC", "FMPP": "FRCC", "NSB": "FRCC"}
# Directly interconnected BAs that are Canadian, or an async tie: reported, not expected to be AC ties in the core
FOREIGN = {"HQT", "NBSO", "IESO", "MHEB", "SPC", "CFE", "AESO", "BCHA"}


def eia930_pairs(rows: pd.DataFrame, areas_of_interest: Iterable[str] = ()) -> pd.DataFrame:
    """Per EIA-930 balancing-authority pair: rows, mean absolute interchange (MW), hours with |interchange| ≥ 1 MW. `rows` has
    `Balancing Authority`, `Directly Interconnected Balancing Authority`, `Interchange (MW)`."""
    df = rows.rename(columns={"Balancing Authority": "ba", "Directly Interconnected Balancing Authority": "other", "Interchange (MW)": "mw"})
    df = df.dropna(subset=["ba", "other"])
    df["mw"] = pd.to_numeric(df["mw"], errors="coerce")
    df["a"] = [min(x) for x in zip(df["ba"], df["other"])]
    df["b"] = [max(x) for x in zip(df["ba"], df["other"])]
    g = df.groupby(["a", "b"])["mw"]
    return pd.DataFrame({"mean_abs_mw": g.apply(lambda s: s.abs().mean()), "max_abs_mw": g.apply(lambda s: s.abs().max()),
                         "hours": g.size(), "active_hours": g.apply(lambda s: int((s.abs() >= 1).sum()))}).reset_index()


def pairs_vs_published(ties: pd.DataFrame, published: pd.DataFrame, *, explain: Mapping[tuple[str, str], str] | None = None) -> pd.DataFrame:
    """Each published pair (`a`, `b`, `source`, optional `mean_abs_mw`) against the model's ties, and every model pair no
    published source names. Columns: status `both`, `published-only` (published, no tie found in the model) or
    `model-only` (a tie found, nothing published names the pair), with the model's counts and an `explain` note."""
    explain = explain or {}
    mine = pair_totals(ties).set_index("pair") if len(ties) else pd.DataFrame(columns=["branches", "strong", "kvs"]).set_index(pd.Index([], name="pair"))
    pub = published.copy()
    pub["pair"] = [f"{min(a, b)}/{max(a, b)}" for a, b in zip(pub["a"], pub["b"])]
    pub_pairs = {p: g for p, g in pub.groupby("pair")}
    rows = []
    for p in sorted(set(pub_pairs) | set(mine.index)):
        g = pub_pairs.get(p)
        in_mine = p in mine.index
        branches = int(mine.at[p, "branches"]) if in_mine else 0
        strong = int(mine.at[p, "strong"]) if in_mine else 0
        kvs = str(mine.at[p, "kvs"]) if in_mine else ""
        status = "both" if (in_mine and branches > 0 and g is not None) else ("published-only" if g is not None else "model-only")
        a, b = p.split("/")
        note = explain.get((a, b)) or explain.get((b, a)) or ""
        source = ";".join(sorted(g["source"].unique())) if g is not None else ""
        mean_mw = float(g["mean_abs_mw"].max()) if g is not None and "mean_abs_mw" in g else float("nan")
        rows.append({"pair": p, "status": status, "ties": branches, "strong_ties": strong, "kvs": kvs, "published_in": source, "mean_abs_mw": mean_mw, "note": note})
    return pd.DataFrame(rows)


# ---- coverage ---------------------------------------------------------------------------------------------------------
def line_geoms(paths: pd.Series, crs="EPSG:5070") -> np.ndarray:
    """LineStrings in `crs` from the branches' [[lon, lat], ...] paths; None where a path is missing."""
    t = Transformer.from_crs(4326, crs, always_xy=True)
    out = np.empty(len(paths), dtype=object)
    for i, p in enumerate(paths):
        if p is None or (isinstance(p, float) and np.isnan(p)) or len(p) < 2:
            continue
        arr = np.asarray(p, float)
        x, y = t.transform(arr[:, 0], arr[:, 1])
        out[i] = LineString(np.c_[x, y])
    return out


def _footprint_m(poly, crs, simplify_m: float):
    """A lon/lat footprint in `crs`, simplified by `simplify_m` and repaired, prepared for clipping."""
    t = Transformer.from_crs(4326, crs, always_xy=True)
    p = shapely.simplify(shapely.transform(poly, lambda c: np.column_stack(t.transform(c[:, 0], c[:, 1]))), simplify_m)
    p = shapely.buffer(shapely.make_valid(p), 0.0)  # simplification can self-intersect a county-level outline
    shapely.prepare(p)
    return p


def _clipped_km(p, geoms: np.ndarray, keep: np.ndarray) -> np.ndarray:
    """Kilometres of each of `geoms[keep]` inside the prepared polygon `p` (zero elsewhere), indexed like `geoms`."""
    lens = np.zeros(len(geoms))
    gs = geoms[keep]
    contained = shapely.contains(p, gs)
    idx_in = keep[contained]
    lens[idx_in] = shapely.length(geoms[idx_in]) / 1000.0
    crossing = keep[~contained & shapely.intersects(p, gs)]
    if len(crossing):  # clipping is the slow part of the job: only lines that cross the boundary need it
        lens[crossing] = shapely.length(shapely.intersection(geoms[crossing], p)) / 1000.0
    return lens


def coverage(branches: pd.DataFrame, paths: pd.Series, polygons: Mapping[str, object], *, crs="EPSG:5070", simplify_m: float = 500.0) -> pd.DataFrame:
    """Route-km and circuit-km of the network's lines inside each polygon, by voltage class. A parallel circuit on a route
    counts once for route-km (the builder's `summary` rule). Each polygon is simplified by `simplify_m` first: a
    footprint built from counties carries detail clipping cannot afford and the metric does not need. Rows: `area`,
    `kv`, `route_km`, `circuit_km`."""
    lines = branches["kind"].to_numpy() == "line"
    geoms = line_geoms(paths, crs)
    rows = []
    has_path = np.array([g is not None for g in geoms], bool)
    keep = np.flatnonzero(lines & has_path)
    for area, poly in polygons.items():
        lens = _clipped_km(_footprint_m(poly, crs, simplify_m), geoms, keep)
        idx = np.flatnonzero(lens > 0)
        route = {}
        ckt: dict[float, float] = defaultdict(float)
        rt: dict[float, float] = defaultdict(float)
        for i in idx:
            kv = float(branches["kv"].iat[i])
            km = lens[i]
            ckt[kv] += km
            key = (min(branches["f"].iat[i], branches["t"].iat[i]), max(branches["f"].iat[i], branches["t"].iat[i]), round(float(branches["km"].iat[i]), 3), kv)
            if key not in route:
                route[key] = True
                rt[kv] += km
        for kv in sorted(ckt, reverse=True):
            rows.append({"area": area, "kv": kv, "route_km": round(rt[kv], 1), "circuit_km": round(ckt[kv], 1)})
    return pd.DataFrame(rows, columns=["area", "kv", "route_km", "circuit_km"])


def _nearest_class(volts: float, classes: Iterable[float] = (765, 500, 345, 230, 161, 138, 115, 69), tolerance: float = 0.12) -> float | None:
    kv = volts / 1000.0
    best = min(classes, key=lambda c: abs(kv - c) / c)
    return float(best) if abs(kv - best) / best <= tolerance else None


def _line_geometry(lines: pd.DataFrame) -> np.ndarray:
    if "geometry" in lines:
        return np.asarray(lines["geometry"].to_numpy(), dtype=object)
    return shapely.from_wkb([bytes.fromhex(h) if isinstance(h, str) else h for h in lines["wkb"]])


def raw_osm_coverage(lines: pd.DataFrame, polygons: Mapping[str, object], *, src_crs="EPSG:4326", crs="EPSG:5070", min_kv: float = 60.0,
                     kv_class: Callable[[float], float | None] | None = None, simplify_m: float = 500.0) -> pd.DataFrame:
    """Route-km and circuit-km of raw OpenStreetMap inside each polygon, by voltage class: every AC way (no DC name, no
    frequency tag other than 60 Hz) with a voltage tag at `min_kv` and up. It is what the network's own `coverage` is held
    to on the same footprint, clipped the same way (same `crs`, same simplification), so the ratio compares like with
    like whatever footprint is used.

    A way counts once for route-km, at its highest class; circuit-km counts each of its voltages' circuits (`circuits`,
    else `cables` / 3, else one: the builder's rule), each at that voltage's class. A way without a voltage tag is not
    counted (the builder fills some by continuity), so a class's network figure can exceed the raw one. `lines` is the
    extract's frame (`voltage`, `frequency`, `name`, `circuits`, `cables`) with its geometry as `geometry` (shapely) or
    `wkb` (hex), in `src_crs`; `kv_class` maps volts to a class (the region's `params.kv_class`; by default the nearest of
    the eastern classes within 12 %). Rows: `area`, `kv`, `route_km`, `circuit_km`."""
    kv_class = kv_class or _nearest_class
    cols = ["area", "kv", "route_km", "circuit_km"]
    if not len(lines):
        return pd.DataFrame(columns=cols)
    ac = ~non_ac_mask(lines)
    route_cls = np.full(len(lines), np.nan)
    ckt: list[list[tuple[float, int]]] = [[] for _ in range(len(lines))]
    circuits = lines["circuits"].to_numpy(object) if "circuits" in lines else np.full(len(lines), None, object)
    cables = lines["cables"].to_numpy(object) if "cables" in lines else np.full(len(lines), None, object)
    for i, v in enumerate(lines["voltage"].to_numpy(object)):
        if not ac[i]:
            continue
        volts = parse_volts(v)
        if not volts or max(volts) / 1000.0 < min_kv:
            continue
        top = kv_class(max(volts))
        if not top:
            continue
        route_cls[i] = top
        for x, n in zip(volts, circuits_per_voltage(circuits[i], cables[i], len(volts))):
            c = kv_class(x) if x / 1000.0 >= min_kv else None
            if c:
                ckt[i].append((float(c), int(n)))
    keep = np.flatnonzero(~np.isnan(route_cls))
    geoms = np.empty(len(lines), dtype=object)
    g = _line_geometry(lines.iloc[keep])
    if str(src_crs) != str(crs):
        t = Transformer.from_crs(src_crs, crs, always_xy=True)
        g = shapely.transform(g, lambda c: np.column_stack(t.transform(c[:, 0], c[:, 1])))
    geoms[keep] = g
    rows = []
    for area, poly in polygons.items():
        lens = _clipped_km(_footprint_m(poly, crs, simplify_m), geoms, keep)
        rt: dict[float, float] = defaultdict(float)
        ck: dict[float, float] = defaultdict(float)
        for i in np.flatnonzero(lens > 0):
            rt[float(route_cls[i])] += lens[i]
            for c, n in ckt[i]:
                ck[c] += lens[i] * n
        for kv in sorted(set(rt) | set(ck), reverse=True):
            rows.append({"area": area, "kv": kv, "route_km": round(rt.get(kv, 0.0), 1), "circuit_km": round(ck.get(kv, 0.0), 1)})
    return pd.DataFrame(rows, columns=cols)


def _ratio(a: float, b: float) -> float:
    return round(a / b, 3) if b else float("nan")


def n1_table(network: pd.DataFrame, raw: pd.DataFrame) -> pd.DataFrame:
    """The network's coverage (`coverage`) beside raw OSM's (`raw_osm_coverage`) on the same footprints, per area and
    class, plus an `all` row per area: `area`, `class`, `network_route_km`, `raw_osm_route_km`, `route_ratio`,
    `network_circuit_km`, `raw_osm_circuit_km`, `circuit_ratio`."""
    cols = ["area", "class", "network_route_km", "raw_osm_route_km", "route_ratio", "network_circuit_km", "raw_osm_circuit_km", "circuit_ratio"]
    n = network.rename(columns={"route_km": "network_route_km", "circuit_km": "network_circuit_km"})
    r = raw.rename(columns={"route_km": "raw_osm_route_km", "circuit_km": "raw_osm_circuit_km"})
    m = n.merge(r, on=["area", "kv"], how="outer").fillna({"network_route_km": 0.0, "network_circuit_km": 0.0, "raw_osm_route_km": 0.0, "raw_osm_circuit_km": 0.0})
    if not len(m):
        return pd.DataFrame(columns=cols)
    rows = []
    for area in dict.fromkeys(m["area"]):
        sub = m[m["area"] == area].sort_values("kv", ascending=False)
        parts = [(f"{float(kv):g}", r) for kv, r in zip(sub["kv"], sub.itertuples())]
        tot = sub[["network_route_km", "raw_osm_route_km", "network_circuit_km", "raw_osm_circuit_km"]].sum()
        for label, x in parts + [("all", tot)]:
            nr, rr = float(getattr(x, "network_route_km")), float(getattr(x, "raw_osm_route_km"))
            nc, rc = float(getattr(x, "network_circuit_km")), float(getattr(x, "raw_osm_circuit_km"))
            rows.append({"area": area, "class": label, "network_route_km": round(nr, 1), "raw_osm_route_km": round(rr, 1), "route_ratio": _ratio(nr, rr),
                         "network_circuit_km": round(nc, 1), "raw_osm_circuit_km": round(rc, 1), "circuit_ratio": _ratio(nc, rc)})
    return pd.DataFrame(rows, columns=cols)


def n1_summary(table: pd.DataFrame) -> dict:
    """The `n1` block of the gate summary: per area, the `all` row of `n1_table`."""
    out = {}
    for r in table[table["class"] == "all"].itertuples():
        out[str(r.area)] = {"network_route_km": r.network_route_km, "raw_osm_route_km": r.raw_osm_route_km, "route_ratio": r.route_ratio,
                            "network_circuit_km": r.network_circuit_km, "raw_osm_circuit_km": r.raw_osm_circuit_km, "circuit_ratio": r.circuit_ratio}
    return out


CLASS_BANDS = {765: "765", 500: "500", 345: "345", 230: "230", 161: "161", 138: "138", 115: "115", 69: "69"}


def _class_filter(kv_series: pd.Series, label: str) -> pd.Series:
    """Rows of a coverage frame for a yardstick class label: a value, `all` or `lo-hi` kV."""
    if label == "all":
        return pd.Series(True, index=kv_series.index)
    if "-" in label:
        lo, hi = (float(v) for v in label.split("-"))
        return (kv_series >= lo) & (kv_series <= hi)
    return np.isclose(kv_series, float(label))


def yardsticks(cov: pd.DataFrame, table: pd.DataFrame) -> pd.DataFrame:
    """Coverage against yardsticks (`market`, `class`, `metric` route_km/circuit_km, `value`, `low`, `high`, `source`): the
    measured sum for the class, the ratio to `value`, and whether it is inside [low, high]. For official totals (an
    operator's published circuit-miles, say); raw OSM on the same footprint is `raw_osm_coverage`'s job."""
    out = []
    for r in table.itertuples():
        sub = cov[cov["area"] == r.market]
        measured = float(sub.loc[_class_filter(sub["kv"], str(r._2)), r.metric].sum())
        ratio = measured / float(r.value) if r.value else float("nan")
        out.append({"market": r.market, "class": r._2, "metric": r.metric, "yardstick": float(r.value), "measured": round(measured, 1), "ratio": round(ratio, 3),
                    "low": r.low, "high": r.high, "ok": bool(r.low <= ratio <= r.high), "source": r.source})
    return pd.DataFrame(out)


# ---- the assignment's evidence ---------------------------------------------------------------------------------------
def assignment_frame(decisions: Mapping[str, Decision], nodes: pd.DataFrame) -> pd.DataFrame:
    """One row per node with its decision: `key`, `kind`, `lon`, `lat`, `area`, `sub`, `tier`, `confidence`, `sources`,
    `conflict`, and the `evidence` as text."""
    rows = []
    kinds = dict(zip(nodes["key"], nodes["kind"]))
    pos = dict(zip(nodes["key"], zip(nodes["lon"], nodes["lat"])))
    names = dict(zip(nodes["key"], nodes["name"]))
    for k, d in decisions.items():
        rows.append({"key": k, "kind": kinds.get(k), "name": names.get(k), "lon": pos[k][0], "lat": pos[k][1], "area": d.area, "sub": d.sub, "tier": d.tier,
                     "confidence": round(float(d.confidence), 3), "sources": ";".join(d.sources), "conflict": ";".join(d.conflict),
                     "evidence": " | ".join(f"{e.source}:{e.area}:{e.detail}" for e in d.evidence[:8])})
    return pd.DataFrame(rows)


def assignment_coverage(frame: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Coverage by evidence tier and, at stations, by source and confidence: returns (`by_tier` per area and tier, `by_source` overall)."""
    st = frame[frame["kind"].isin(["station", "unmapped-station", "plant-tie"])]
    by_tier = st.groupby(["area", "tier"], dropna=False).size().unstack(fill_value=0)
    src = st.assign(conf_band=pd.cut(st["confidence"], [-0.01, 0.0, 0.35, 0.6, 0.8, 1.0], labels=["none", "weak(<0.35)", "low(0.35-0.6)", "medium(0.6-0.8)", "high(≥0.8)"])).groupby("conf_band", observed=False).size().reset_index(name="stations")
    return by_tier.reset_index(), src


def coverage_by_source(frame: pd.DataFrame) -> pd.DataFrame:
    """Stations by the kind of evidence that decided them (the first source of `sources`) and tier, with mean confidence."""
    st = frame[frame["kind"].isin(["station", "unmapped-station", "plant-tie"])].copy()
    st["source"] = st["sources"].fillna("").map(lambda s: s.split(";")[0] if s else "none")
    return st.groupby(["tier", "source"], dropna=False).agg(stations=("key", "size"), confidence=("confidence", "mean")).round(3).reset_index().sort_values("stations", ascending=False)


__all__ = ["CLASS_BANDS", "EIA930_CODE", "FOREIGN", "RTO_SEAMS", "STRONG_TIERS", "assignment_coverage", "assignment_frame", "coverage", "coverage_by_source", "eia930_pairs", "line_geoms",
           "n1_summary", "n1_table", "pair_totals", "pairs_vs_published", "raw_osm_coverage", "tie_summary", "tie_table", "yardsticks"]
