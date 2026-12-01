"""Spread a BA's demand over a case's buses by where its retail customers are.

EIA-861 gives each utility's annual retail sales per state and BA, and the counties it serves; the Census gazetteer
gives each county's internal point. This is this package's own allocation method, not any utility's or operator's
load model:

1. A utility-state's MWh is split over its counties in proportion to each county's population when the Census
   Bureau's county estimates are given (EIA-861 lists the counties a utility serves, not how much of its load each
   holds, so an even split puts a city utility's sales in its small counties), else in proportion to the
   OpenStreetMap substations in each county (plus one), a public proxy for where its load is; without either, evenly.
   Spreading evenly put city load on rural 69 and 138 kV lines.
2. Each substation bus of the market belongs to the nearest county holding MWh (a Voronoi cell on the sphere). A
   county's MWh goes to its substation buses at 138 kV and below in proportion to the rating of the branches at each
   bus (a yard the network can feed more takes more), or equally without ratings; a county with no such bus gives its
   share to the nearest one. `prefer="highest"` is the ERCOT case's variant: the county's highest such class first
   (69 kV only where it has none). Where 138 kV is not the sub-transmission voltage (California's is 115 and 60-69 kV)
   that sends a whole county's load to its one or two 138 kV stations, so the default lets the ratings decide.
3. No bus takes more than 40% of the summed rating of its branches: the excess goes to the nearest buses with room
   (a county whose own network is too weak spills over).

Everything that cannot be placed is reported, never dropped silently, and `l1` turns the result into the L1 check.
"""
from __future__ import annotations

import io
import re
import unicodedata
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.spatial import cKDTree

# Longest first: " city and borough" must go before " borough". Puerto Rico's are "Municipio".
_SUFFIXES = (" city and borough", " census area", " municipality", " municipio", " county", " parish", " borough")
_LISTED = 20  # how many unplaced utilities and counties the report names
LOAD_KV_MAX = 138.0  # load sits at substations at or below this voltage
CAP_SHARE = 0.4  # a bus's load at most this share of the summed rating of its branches


def stations(bus_names) -> np.ndarray:
    """Per bus, whether it sits at an OpenStreetMap substation. The core's region builder names a line junction
    "Junction <n> <kV>" and a plant's connection point "<plant> (tie) <kV>" (`chatlmp.osm_region.network`); every other
    bus is a substation's."""
    return np.array([not (str(n).startswith("Junction ") or " (tie) " in f"{n} ") for n in bus_names], dtype=bool)


def incident_capacity(nb: int, f, t, rate) -> np.ndarray:
    """Per bus, the summed rating (MVA) of the branches at it: how much the network can carry to it."""
    cap = np.zeros(nb)
    rate = np.where(np.isfinite(np.asarray(rate, dtype=float)), np.asarray(rate, dtype=float), 0.0)
    np.add.at(cap, np.asarray(f, dtype=np.int64), rate)
    np.add.at(cap, np.asarray(t, dtype=np.int64), rate)
    return cap


def county_key(name) -> str:
    """A county name as matched between EIA-861 and the gazetteer: ASCII lower case, the type word dropped
    ("Acadia Parish" -> "acadia"), "saint" -> "st", punctuation and whitespace removed. "Richmond city" keeps its
    "city": Virginia has a Richmond County too."""
    s = unicodedata.normalize("NFKD", str(name)).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"\s+", " ", s).strip()
    for suffix in _SUFFIXES:
        if s.endswith(suffix):
            s = s[: -len(suffix)]
            break
    return re.sub(r"[^a-z0-9]", "", s.replace("saint", "st"))


def county_centroids(path) -> pd.DataFrame:
    """The Census gazetteer's counties (the zip holding its tab-separated .txt, or the .txt): geoid, state (USPS),
    county (as named), key (`county_key`), lat, lon (the internal point)."""
    p = Path(path)
    if zipfile.is_zipfile(p):
        with zipfile.ZipFile(p) as z:
            member = next((n for n in z.namelist() if n.lower().endswith(".txt")), None)
            if member is None:
                raise ValueError(f"no .txt in {p.name}")
            data = z.read(member)
    else:
        data = p.read_bytes()
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("latin-1")
    raw = pd.read_csv(io.StringIO(text), sep="\t", dtype=str)
    raw.columns = [c.strip() for c in raw.columns]  # the last header carries trailing whitespace
    out = pd.DataFrame({
        "geoid": raw["GEOID"].str.strip(),
        "state": raw["USPS"].str.strip().str.upper(),
        "county": raw["NAME"].str.strip(),
        "lat": pd.to_numeric(raw["INTPTLAT"].str.strip()),
        "lon": pd.to_numeric(raw["INTPTLONG"].str.strip()),
    })
    out.insert(3, "key", out["county"].map(county_key))
    return out


def county_population(path) -> dict[str, float]:
    """geoid -> the latest population estimate, from the Census Bureau's county estimates file (`co-est<year>-alldata`
    CSV, public domain): its county rows (SUMLEV 50), the last POPESTIMATE<year> column."""
    raw = pd.read_csv(path, dtype=str, encoding="latin-1")
    raw.columns = [c.strip().upper() for c in raw.columns]
    years = sorted(c for c in raw.columns if re.fullmatch(r"POPESTIMATE\d{4}", c))
    if not years or not {"SUMLEV", "STATE", "COUNTY"} <= set(raw.columns):
        raise ValueError(f"{Path(path).name}: not a Census county estimates file (no SUMLEV, STATE, COUNTY and "
                         "POPESTIMATE<year> columns)")
    rows = raw[pd.to_numeric(raw["SUMLEV"], errors="coerce") == 50]
    geoid = rows["STATE"].str.strip().str.zfill(2) + rows["COUNTY"].str.strip().str.zfill(3)
    pop = pd.to_numeric(rows[years[-1]], errors="coerce")
    return {g: float(p) for g, p in zip(geoid, pop) if pd.notna(p) and p > 0}


@dataclass
class Allocation:
    """How a BA's demand is spread: one weight per case bus (row order), summing to 1 over the candidates."""

    weights: np.ndarray
    method: str  # one line, for the report
    report: dict = field(default_factory=dict)


def allocate(sales, territories, counties, ba: str, lat, lon, kv, candidates,
             max_load_kv: float = LOAD_KV_MAX, *, station=None, sites=None, capacity=None,
             demand_mw: float | None = None, prefer: str = "rating", population: dict | None = None,
             county_weights: str | None = None) -> Allocation:
    """Weights for `ba`'s demand over the candidate buses (a bool mask or rows) from `read_sales`,
    `read_territories` and `county_centroids` frames, by the module's rules. `station` (bool per bus, `stations`)
    marks the substation buses: they alone carry load and are counted per county, one per site of `sites` (a
    substation id per bus, e.g. `case.bus_sub`); without it every bus counts and sales are split evenly. `capacity`
    (per bus, `incident_capacity`) weights the buses within a county, and with `demand_mw` caps each bus at
    CAP_SHARE of it, spilling the excess. With no EIA-861 sales placed for the BA, the weights are equal over the
    candidates' load buses."""
    lat, lon, kv = (np.asarray(a, dtype=float) for a in (lat, lon, kv))
    n = len(lat)
    if lon.shape != (n,) or kv.shape != (n,):
        raise ValueError("lat, lon and kv need one value per bus")
    stn = np.ones(n, dtype=bool) if station is None else np.asarray(station, dtype=bool)
    cap_bus = None if capacity is None else np.maximum(np.asarray(capacity, dtype=float), 0.0)
    if stn.shape != (n,) or (cap_bus is not None and cap_bus.shape != (n,)):
        raise ValueError("station and capacity need one value per bus")
    cand = _rows(candidates, n)
    if not len(cand):
        raise ValueError(f"no candidate bus for {ba}")
    located = cand[np.isfinite(lat[cand]) & np.isfinite(lon[cand])]
    if station is not None and stn[located].any():
        located = located[stn[located]]
    report: dict = {"ba": ba, "candidates": len(cand), "candidates_located": len(located),
                    "max_load_kv": float(max_load_kv)}

    # 1-2. The BA's MWh per utility-state, split over the utility's counties in that state: in proportion to the
    # substations in each county (plus one) when they are known, else evenly.
    s = sales.loc[sales["ba"] == ba]
    s = s.assign(utility_name=s.get("utility_name", ""))
    per = (s.groupby(["utility_id", "state"], as_index=False)
           .agg(utility_name=("utility_name", "first"), mwh=("sales_mwh", "sum")))
    per = per[per["mwh"] > 0]
    terr = territories.assign(key=territories["county"].map(county_key))
    terr = terr[terr["utility_id"].isin(per["utility_id"])].drop_duplicates(["utility_id", "state", "key"])
    terr = terr.merge(counties[["state", "key", "geoid", "lat", "lon"]], on=["state", "key"], how="left")
    shares = per.merge(terr, on=["utility_id", "state"], how="left")
    subs = _substations_per_county(counties, lat, lon, stn, sites) if station is not None else None
    # county_weights: "population", "substations" or "even" chooses one; None takes the best the inputs give
    if county_weights not in (None, "population", "substations", "even"):
        raise ValueError(f"county_weights {county_weights!r}: population, substations or even")
    if county_weights == "even":
        subs, population = None, None
    elif county_weights == "substations":
        population = None
    elif county_weights == "population" and not population:
        raise ValueError("county_weights='population' needs the Census county estimates (population)")
    if population:  # a county's people, where the estimates have it; its substations (plus one) where they do not
        pop = shares["geoid"].map(population)
        w = pop.where(pop > 0, (shares["geoid"].map(subs or {}).fillna(0.0) + 1.0) if subs is not None else 1.0)
        report["county_weights"] = "Census county population estimates"
        report["counties_without_population"] = int((shares["geoid"].notna() & pop.isna()).sum())
    elif subs is not None:
        w = shares["geoid"].map(subs).fillna(0.0) + 1.0
        report["county_weights"] = "OpenStreetMap substations per county (plus one)"
    else:
        w = pd.Series(1.0, index=shares.index)
        report["county_weights"] = "even"
    w = w.fillna(1.0)
    shares["mwh"] *= w / w.groupby([shares["utility_id"], shares["state"]]).transform("sum")
    no_territory = shares[shares["key"].isna()]
    unmatched = shares[shares["key"].notna() & shares["geoid"].isna()]
    mapped = shares[shares["geoid"].notna()]
    county_mwh = mapped.groupby("geoid").agg(mwh=("mwh", "sum"), lat=("lat", "first"), lon=("lon", "first"))
    county_mwh = county_mwh[county_mwh["mwh"] > 0]

    total, placed = float(per["mwh"].sum()), float(county_mwh["mwh"].sum())
    listed = shares[shares["key"].notna()].drop_duplicates(["state", "key"])
    report.update({
        "year": int(s["year"].max()) if "year" in s and len(s) else None,
        "utilities": int(per["utility_id"].nunique()),
        "utility_states": len(per),
        "counties": len(listed),
        "counties_matched": int(listed["geoid"].notna().sum()),
        "sales_mwh": total,
        "sales_mapped_mwh": placed,
        "sales_mapped_share": placed / total if total > 0 else None,
        "unmapped_no_territory_mwh": float(no_territory["mwh"].sum()),
        "unmapped_unmatched_county_mwh": float(unmatched["mwh"].sum()),
        "no_territory": [
            {"utility_id": int(r.utility_id), "utility_name": r.utility_name, "state": r.state, "mwh": float(r.mwh)}
            for r in no_territory.sort_values("mwh", ascending=False).head(_LISTED).itertuples()],
        "unmatched_counties": sorted({f"{r.state}:{r.county}" for r in unmatched.itertuples()})[:_LISTED],
    })

    weights = np.zeros(n)
    if placed <= 0 or not len(located):
        load = cand[kv[cand] <= max_load_kv]
        load = load if len(load) else cand
        why = f"no EIA-861 sales for {ba}" if total <= 0 else (
            f"no EIA-861 sales for {ba} placed in a county" if placed <= 0 else "no candidate bus has coordinates")
        weights[load] = 1.0 / len(load)
        method = f"equal over buses ({why})"
        report.update({"fallback": method, "buses_with_load": len(load)})
        return Allocation(weights, method, report)

    # 3. Each located candidate to its nearest MWh county; a county's MWh goes to its buses at or below max_load_kv
    # (with prefer="highest" its highest such class only; with none, its lowest class above), by branch rating or
    # equally; a county with no bus to the candidate bus nearest its centroid.
    if prefer not in ("rating", "highest"):
        raise ValueError(f"prefer {prefer!r}: rating or highest")
    cxyz = _xyz(county_mwh["lat"].to_numpy(), county_mwh["lon"].to_numpy())
    bxyz = _xyz(lat[located], lon[located])
    owner = cKDTree(cxyz).query(bxyz)[1]
    nc, mwh = len(county_mwh), county_mwh["mwh"].to_numpy()
    bkv = kv[located]
    order = np.argsort(owner, kind="stable")
    starts = np.searchsorted(owner[order], np.arange(nc + 1))
    orphan = []
    for c in range(nc):
        mine = order[starts[c]:starts[c + 1]]
        if not len(mine):
            orphan.append(c)
            continue
        low = mine[bkv[mine] <= max_load_kv]
        if not len(low):
            pick = mine[bkv[mine] == bkv[mine].min()]
        elif prefer == "highest":
            pick = low[bkv[low] == bkv[low].max()]
        else:  # "rating": every class at or below max_load_kv, the branch rating alone deciding
            pick = low
        rows = located[pick]
        wt = cap_bus[rows] if cap_bus is not None else np.ones(len(rows))
        if wt.sum() <= 0:
            wt = np.ones(len(rows))
        weights[rows] += mwh[c] * wt / wt.sum()
    orphan = np.array(orphan, dtype=int)
    moved = float(mwh[orphan].sum()) if len(orphan) else 0.0
    if len(orphan):
        np.add.at(weights, located[cKDTree(bxyz).query(cxyz[orphan])[1]], mwh[orphan])
    weights /= weights.sum()

    # 4. No bus above CAP_SHARE of its branches' rating, in MW at the hour's demand: the excess to the nearest load
    # buses with room.
    spilled = 0.0
    if cap_bus is not None and demand_mw is not None and demand_mw > 0:
        room = located[(bkv <= max_load_kv) & (cap_bus[located] > 0)]
        room = room if len(room) else located[cap_bus[located] > 0]
        if len(room):
            mw, spilled = _cap_and_spill(weights * float(demand_mw), CAP_SHARE * cap_bus, room, lat, lon)
            weights = mw / mw.sum()
    year = f" {report['year']}" if report["year"] else ""
    by = ("in proportion to each county's population (Census estimates; its OpenStreetMap substations plus one where "
          "it has none)" if population else
          "in proportion to the OpenStreetMap substations in each county (plus one)" if subs is not None
          else "split evenly over each utility's counties")
    within = (f"in proportion to the rating of the branches at each bus, at most {CAP_SHARE:.0%} of it, the excess "
              "at the nearest buses with room" if cap_bus is not None and demand_mw is not None else
              "in proportion to the rating of the branches at each bus" if cap_bus is not None else "equally")
    method = (f"EIA-861{year} retail sales of {ba} (bundled and delivery) over each utility's service-territory "
              f"counties, {by}; within a county over its {'substation ' if station is not None else ''}buses at "
              f"{max_load_kv:g} kV and below, {'its highest such class first, ' if prefer == 'highest' else ''}"
              f"{within}")
    report.update({
        "counties_with_buses": nc - len(orphan),
        "counties_without_bus": len(orphan),
        "mw_moved_to_nearest_bus": round(moved / max(float(mwh.sum()), 1e-12) * float(demand_mw or 0.0), 1),
        "mw_spilled_to_neighbours": round(spilled, 1),
        "buses_with_load": int(np.count_nonzero(weights)),
    })
    return Allocation(weights, method, report)


def _substations_per_county(counties: pd.DataFrame, lat, lon, station, sites) -> dict:
    """geoid -> the number of substations (one per site) whose nearest county internal point is that county's."""
    rows = np.flatnonzero(station & np.isfinite(lat) & np.isfinite(lon))
    if sites is not None:
        site = np.asarray(sites)[rows]
        _, first = np.unique(site, return_index=True)
        rows = rows[np.sort(first)]
    if not len(rows) or not len(counties):
        return {}
    hit = cKDTree(_xyz(counties["lat"].to_numpy(float), counties["lon"].to_numpy(float))).query(
        _xyz(lat[rows], lon[rows]))[1]
    n = np.bincount(hit, minlength=len(counties))
    return {g: float(k) for g, k in zip(counties["geoid"], n) if k}


def _cap_and_spill(mw: np.ndarray, cap: np.ndarray, room: np.ndarray, lat, lon) -> tuple[np.ndarray, float]:
    """`mw` with every bus held to `cap` (where cap > 0) and the excess at the nearest `room` buses that still have
    headroom; once all are full, the rest spread over them by cap. Returns (mw, MW moved)."""
    mw = mw.copy()
    over = np.where(cap > 0, np.maximum(mw - cap, 0.0), 0.0)
    spilled = float(over.sum())
    if spilled <= 0:
        return mw, 0.0
    mw -= over
    tree = cKDTree(_xyz(lat[room], lon[room]))
    for i in np.flatnonzero(over > 0):
        left, k = over[i], min(len(room), 64)
        while left > 1e-6:
            js = np.atleast_1d(tree.query(_xyz(lat[[i]], lon[[i]]), k=k)[1][0])
            for j in js:
                b = room[j]
                take = min(left, max(cap[b] - mw[b], 0.0))
                mw[b] += take
                left -= take
                if left <= 1e-6:
                    break
            if left > 1e-6 and k >= len(room):  # every bus is full: the rest by capacity
                mw[room] += left * cap[room] / cap[room].sum()
                left = 0.0
            k = min(len(room), k * 4)
    return mw, spilled


def l1(model_mw: float, demand_mw: float, allocation: Allocation, tolerance: float = 0.001) -> dict:
    """The L1 check: the case's load for the BA's area against EIA-930 demand, within `tolerance` (a fraction).
    No demand (missing or 0) gives ratio and pass None."""
    ok = demand_mw is not None and model_mw is not None and np.isfinite(demand_mw) and demand_mw != 0
    ratio = float(model_mw) / float(demand_mw) if ok else None
    return {
        "demand_mw": None if demand_mw is None else float(demand_mw),
        "model_mw": None if model_mw is None else float(model_mw),
        "ratio": ratio,
        "tolerance": float(tolerance),
        "method": allocation.method,
        "sales_mapped_share": allocation.report.get("sales_mapped_share"),
        "pass": None if ratio is None else bool(abs(ratio - 1.0) <= tolerance),
    }


def _rows(candidates, n: int) -> np.ndarray:
    c = np.asarray(candidates)
    if c.dtype == bool:
        if c.shape != (n,):
            raise ValueError(f"a candidate mask needs one value per bus ({n}), got {c.shape}")
        return np.flatnonzero(c)
    rows = np.unique(c.astype(int).ravel())
    if len(rows) and (rows[0] < 0 or rows[-1] >= n):
        raise ValueError(f"candidate rows must lie in 0..{n - 1}")
    return rows


def _xyz(lat: np.ndarray, lon: np.ndarray) -> np.ndarray:
    """Unit-sphere points: chord distance orders pairs as great-circle distance does."""
    la, lo = np.radians(lat), np.radians(lon)
    return np.column_stack([np.cos(la) * np.cos(lo), np.cos(la) * np.sin(lo), np.sin(la)])
