"""Line ratings by owner and voltage class from FERC Form 1 transmission-line statistics (schedule 422), as published
by Catalyst Cooperative's PUDL (CC-BY-4.0), for every US market: the ERCOT case's method, lifted into the shared layer.

Each Form 1 line row gives its voltage, length, circuits and conductor (`conductor_size_and_material`, e.g.
`2-959 ACSS`). Its rating is the conductor's ampacity times its subconductors times √3·kV, the ampacity from a power law
fitted to the core's ACSR conductors (`chatlmp.model.typical`: Drake, Cardinal, Bittern; A ≈ 907·(kcmil/795)^0.6).
High-temperature conductors (ACSS) are rated like ACSR of the same size, which understates them, and a bundle the
filing does not write out (`795 ACSR` for a twin bundle) reads as one conductor, except at 300 kV and up, where a filer
whose rows never state a bundle is read with the class's typical bundle. A class's rating is the median over its
circuit-miles.

`utility_ratings` gives each owner its own class ratings (the utility's latest report year, recent years only);
`rate_lines` rates each line by its owner where the owner files Form 1 and by the typical table elsewhere, with the
circuit-km share each source covers. A market supplies its owners and its own evidence of who owns each line; for a
built case without OpenStreetMap's operator tags `county_owners` and `ferc_owners` give the county rule: a line is
the utility's that sells the most in its county (EIA-861 sales spread over each utility's counties by population),
when that utility files Form 1 under a name that matches its EIA-861 name. The county rule is a proxy: a
cooperative's or a transmission company's line in a large utility's county takes that utility's ratings. The per-line
Form 1 rows are not matched to OpenStreetMap ways, so every line of an owner and class takes that owner's class rating.
Only US lines take a Form 1 rating: the nearest county is always a US county, however far the line is from it, so
`rate_case` rates a line only when both its ends lie in one of the areas it is given (`us_areas`: the verifier passes
the areas EIA-930 reports as balancing authorities, which are US ones; Canadian and Mexican areas never are). Every
other line keeps the case's own rating. This is this package's own method.
"""
from __future__ import annotations

import difflib
import math
import re
from pathlib import Path

import numpy as np
import pandas as pd

TABLE = "out_ferc1__yearly_transmission_lines_sched422.parquet"
ATTRIBUTION = ("FERC Form 1 transmission-line statistics (schedule 422) via Catalyst Cooperative's Public Utility Data "
               "Liberation project (PUDL), licensed CC-BY-4.0 (https://creativecommons.org/licenses/by/4.0/)")
AWG = {"4/0": 211.6, "3/0": 167.8, "2/0": 133.1, "1/0": 105.6}
_BUNDLE = re.compile(r"^\s*(?:T)?(\d)\s*[-x×]\s*", re.I)
_SIZE = re.compile(r"(\d+/0|\d+(?:\.\d+)?)")
COLUMNS = ["report_year", "utility_name_ferc1", "operating_voltage_kv", "transmission_line_length_miles",
           "num_transmission_circuits", "conductor_size_and_material"]


def ampacity(kcmil: float) -> float:
    """A, an ACSR conductor of `kcmil`: the power law through the core's three ACSR conductors."""
    return 907.0 * (kcmil / 795.0) ** 0.596


def parse(conductor: str) -> tuple[int, float] | None:
    """(subconductors, kcmil) from a Form 1 conductor text, or None."""
    if conductor is None or pd.isna(conductor):
        return None
    s = str(conductor).replace("\xa0", " ").strip()
    if not s:
        return None
    n = 1
    m = _BUNDLE.match(s)
    if m:
        n, s = int(m.group(1)), s[m.end():]
    m = _SIZE.search(s)
    if not m:
        return None
    tok = m.group(1)
    kcmil = AWG.get(tok) if "/" in tok else float(tok)
    if kcmil is None or not 100.0 <= kcmil <= 3000.0:
        return None
    return n, kcmil


def _latest(d: pd.DataFrame, min_year: int | None = None) -> pd.DataFrame:
    """Each FERC utility's rows of its latest report year (only years ≥ `min_year`)."""
    if min_year is not None:
        d = d[d.report_year.astype(int) >= min_year]
    return d[d.report_year == d.groupby("utility_name_ferc1").report_year.transform("max")]


def read_table(path: Path) -> pd.DataFrame:
    return pd.read_parquet(path, columns=COLUMNS)


def utility_ratings(path, owners: dict, min_year: int = 2020, classes=(345.0, 138.0, 69.0)) -> tuple[dict, dict]:
    """Per owner, its own class ratings: {owner key: {kV: MVA}} and a report. `owners` maps a key to a pattern of the
    FERC utility names that are that owner (`utility_name_ferc1`, case-insensitive); each utility counts with its latest
    report year, and only years from `min_year` on, so an owner whose last Form 1 is older has no ratings (its lines take
    typical values, `rate_lines`). The class rating is the circuit-mile median. `path` is the PUDL table or the frame
    `read_table` gives."""
    d = path if isinstance(path, pd.DataFrame) else read_table(path)
    names = d.utility_name_ferc1.astype(str)
    out, rep = {}, {"source": ATTRIBUTION, "min_year": min_year, "owners": {}}
    for key, pattern in owners.items():
        mine = _latest(d[names.str.contains(pattern, case=False, regex=True)], min_year)
        r, cls = _medians(mine, classes, unwritten_bundles=True)
        if r:
            out[key] = r
        rep["owners"][key] = {"utilities": mine.groupby("utility_name_ferc1").report_year.max().astype(int).to_dict(),
                              "classes": cls}
    return out, rep


def rate_lines(kind, kv, km, owner, ratings: dict, typical: dict, why=None) -> tuple[np.ndarray, dict]:
    """Each overhead line's rating: its owner's Form 1 rating for its class where the owner has one, else `typical`
    for the class; other rows (transformers, cables, an unknown class) NaN, left to the caller. `owner` is per row an
    owner key or None, `why` (optional) per row the reason a line takes typical values. The report gives the share of
    line circuit-km rated from Form 1, overall, by class and by owner, and the typical share by reason. This is the
    function a market with Form 1 owners calls with its own ownership evidence."""
    kind, kv, km = (np.asarray(a) for a in (kind, kv, km))
    km = km.astype(float)
    owner = np.asarray(owner, dtype=object)
    why = np.asarray(why if why is not None else ["owner unknown"] * len(kind), dtype=object)
    rate = np.full(len(kind), np.nan)
    src = np.array([""] * len(kind), dtype=object)
    for i in np.flatnonzero(kind == "line"):
        k = float(kv[i])
        own = ratings.get(owner[i]) if owner[i] is not None else None
        if own and k in own:
            rate[i], src[i] = own[k], f"form1:{owner[i]}"
        elif k in typical:
            rate[i] = typical[k]
            src[i] = f"typical: {why[i] if owner[i] is None or not own else 'owner has no Form 1 lines of this class'}"
    line = kind == "line"
    total = float(km[line].sum())
    f1 = np.array([str(s).startswith("form1:") for s in src])

    def share(m) -> float:
        return round(float(km[m].sum() / total), 4) if total else 0.0

    by_class = {f"{k:g}": {"form1_km_share": round(float(km[line & f1 & (kv == k)].sum() / km[line & (kv == k)].sum()), 4)
                           if km[line & (kv == k)].sum() else 0.0} for k in sorted(set(kv[line].astype(float)), reverse=True)}
    rep = {"form1_km_share": share(f1), "by_class": by_class,
           "by_source_km_share": {s: share(src == s) for s in sorted(set(src[line]))}}
    return rate, rep


def _typical_bundle(kv: float) -> int:
    """The class's typical subconductors (the core's table, as the shared layer reads it)."""
    from chatlmp_markets.network.ratings import typical_bundles

    return int(typical_bundles().get(float(kv), 1))


def _medians(d: pd.DataFrame, classes, unwritten_bundles: bool = False) -> tuple[dict, dict]:
    """{kV class: MVA} circuit-mile medians of the Form 1 rows `d`, and each class's figures. With
    `unwritten_bundles` (one filer's rows), a class of 300 kV and up whose rows never state a bundle is read with the
    class's typical bundle: such filers write `795 ACSR` for a twin bundle, and single conductors that size are not
    strung at those voltages."""
    out, rep = {}, {}
    for kv in classes:
        s = d[d.operating_voltage_kv.astype(float) == kv]
        miles = pd.to_numeric(s.transmission_line_length_miles, errors="coerce").fillna(0.0).to_numpy(float)
        ckts = pd.to_numeric(s.num_transmission_circuits, errors="coerce").fillna(1).to_numpy(float)
        rows = [(parse(c), mi * max(n, 1.0)) for c, mi, n in zip(s.conductor_size_and_material, miles, ckts)]
        ok = [(p, w) for p, w in rows if p is not None and w > 0]
        assumed = None
        if unwritten_bundles and kv >= 300.0 and ok and all(p[0] == 1 for p, _ in ok) and _typical_bundle(kv) > 1:
            assumed = _typical_bundle(kv)
            ok = [((assumed, p[1]), w) for p, w in ok]
        if not ok:
            rep[f"{kv:g}"] = {"rows": int(len(s)), "parsed": 0}
            continue
        mva = np.array([p[0] * ampacity(p[1]) * math.sqrt(3) * kv / 1000.0 for p, _ in ok])
        w = np.array([w for _, w in ok])
        order = np.argsort(mva)
        cum = np.cumsum(w[order]) / w.sum()
        med = float(mva[order][np.searchsorted(cum, 0.5)])
        out[kv] = round(med, 0)
        rep[f"{kv:g}"] = {"rows": int(len(s)), "parsed": len(ok), "circuit_miles": round(float(w.sum()), 0),
                          "median_mva": round(med, 0),
                          "p25_p75_mva": [round(float(mva[order][np.searchsorted(cum, q)]), 0) for q in (0.25, 0.75)]}
        if assumed:
            rep[f"{kv:g}"]["bundle_assumed"] = (f"no row states a bundle: read with the class's typical {assumed} "
                                                "subconductors")
    return out, rep


# ---- the county rule, for a built case ----------------------------------------------------------------------------
_WORDS = {"co": "", "company": "", "inc": "", "incorporated": "", "corp": "", "corporation": "", "llc": "",
          "lp": "", "the": "", "elec": "electric", "pwr": "power", "svc": "service", "svcs": "services",
          "&": "and", "gas&electric": "gas and electric", "lt": "light", "util": "utilities", "assn": "association",
          "coop": "cooperative"}


def name_key(name) -> str:
    """A utility name as matched between EIA-861 and Form 1: lower case, d/b/a and PUDL's notes dropped,
    abbreviations spelled out, corporate words and punctuation removed."""
    s = str(name).lower()
    s = re.split(r"\bd/b/a\b|\bdba\b|\(pudl determined\)|\(\d+/\d+\)", s)[0]
    s = s.replace("&", " & ")
    s = re.sub(r"[.,'()]", " ", s)
    toks = [_WORDS.get(t, t) for t in s.split()]
    return " ".join(t for t in " ".join(toks).split() if t)


def ferc_owners(eia_names: dict, ferc_names, min_ratio: float = 0.92) -> dict:
    """{EIA-861 utility id: an exact-name pattern of its Form 1 filer} for the utilities whose name matches a filer's
    (`name_key` equal, else a close match at `min_ratio`); a utility with no match files no Form 1 as far as can be
    told, and its lines take typical values."""
    keys = {}
    for f in ferc_names:
        keys.setdefault(name_key(f), []).append(str(f))
    choices = list(keys)
    out = {}
    for uid, name in eia_names.items():
        k = name_key(name)
        hit = keys.get(k)
        if hit is None:
            close = difflib.get_close_matches(k, choices, n=1, cutoff=min_ratio)
            hit = keys[close[0]] if close else None
        if hit:
            out[uid] = "^(?:" + "|".join(re.escape(h) for h in hit) + ")$"
    return out


def county_owners(sales: pd.DataFrame, territories: pd.DataFrame, counties: pd.DataFrame,
                  population: dict | None = None) -> pd.DataFrame:
    """Per county (geoid), the utility with the largest EIA-861 sales there: each utility-state's sales (every BA)
    spread over its counties by population (evenly without the estimates). Columns: geoid, utility_id, utility_name,
    mwh, lat, lon."""
    from .load.allocate import county_key

    per = (sales.groupby(["utility_id", "state"], as_index=False)
           .agg(utility_name=("utility_name", "first"), mwh=("sales_mwh", "sum")))
    per = per[per["mwh"] > 0]
    terr = territories.assign(key=territories["county"].map(county_key)).drop_duplicates(["utility_id", "state", "key"])
    terr = terr.merge(counties[["state", "key", "geoid", "lat", "lon"]], on=["state", "key"], how="inner")
    s = per.merge(terr, on=["utility_id", "state"], how="inner")
    w = s["geoid"].map(population or {}).fillna(0.0) if population else pd.Series(1.0, index=s.index)
    w = w.where(w > 0, 1.0)
    s["mwh"] = s["mwh"] * w / w.groupby([s["utility_id"], s["state"]]).transform("sum")
    top = s.sort_values("mwh", ascending=False).drop_duplicates("geoid")
    return top[["geoid", "utility_id", "utility_name", "mwh", "lat", "lon"]].reset_index(drop=True)


def method_text(us_areas_given: bool, population: bool, min_year: int) -> str:
    """The sentence `rate_case` reports as its `method`: exactly what it does."""
    where = ("each in-service overhead line with both ends in an area EIA-930 reports as a balancing authority (US "
             "areas only: no Canadian or Mexican area is one)" if us_areas_given else
             "each in-service overhead line")
    spread = "by county population" if population else "evenly over its counties"
    return (f"{where} takes a FERC Form 1 class rating: the circuit-mile median of its voltage class, from the latest "
            f"Form 1 report since {min_year}, of the utility with the largest EIA-861 retail sales (each utility's "
            f"sales spread {spread}) in the US county whose centroid is nearest the line's midpoint, where that "
            "utility files Form 1 under a matching name and reports lines of that class; every other line, and every "
            "line in any other area, keeps the case's own rating (for a built network, the typical rating of its "
            "voltage class)")


def rate_case(case, path, sales, territories, counties, population=None, min_year: int = 2020, us_areas=None):
    """A new case whose overhead lines take their county owner's Form 1 class rating (`county_owners`,
    `ferc_owners`, `utility_ratings`) and every other line its own rating; transformers and cables keep theirs.
    `us_areas` (area labels, `case.area_names`' values): only a line with both ends in one of them is rated from
    Form 1, so no line outside the United States takes a US utility's rating; None rates every line (a case of US
    areas only). Returns (case, report): the Form 1 share of line km overall, by class and per area, the share left
    out as outside `us_areas`, the owners used and `method`, which says exactly this. Line km are the great-circle
    distances between the ends (the case carries no route lengths)."""
    from chatlmp.model.case import BASE_KV, BR_STATUS, BUS_AREA, RATE_A, RATE_B, RATE_C
    from scipy.spatial import cKDTree

    c = case.copy()
    table = read_table(path)
    recent = _latest(table, min_year)
    top = county_owners(sales, territories, counties, population)
    owners = ferc_owners(dict(zip(top["utility_id"], top["utility_name"])), recent["utility_name_ferc1"].unique())
    kind = np.asarray(c.branch_kind if c.branch_kind is not None else ["line"] * c.nl, dtype=object)
    f, t = c.f, c.t
    kv = np.maximum(c.bus[f, BASE_KV], c.bus[t, BASE_KV])
    line = (kind == "line") & (c.branch[:, BR_STATUS] > 0)
    classes = tuple(sorted({float(k) for k in kv[line]}, reverse=True))
    ratings, rep_owners = utility_ratings(table, owners, min_year=min_year, classes=classes)
    lat, lon = np.asarray(c.bus_lat, float), np.asarray(c.bus_lon, float)
    mid_lat, mid_lon = (lat[f] + lat[t]) / 2, (lon[f] + lon[t]) / 2
    km = _km(lat[f], lon[f], lat[t], lon[t])
    tree = cKDTree(_xyz(counties["lat"].to_numpy(float), counties["lon"].to_numpy(float)))
    near = tree.query(_xyz(mid_lat, mid_lon))[1]
    geoid_of = counties["geoid"].to_numpy(object)[near]
    by_geoid = dict(zip(top["geoid"], top["utility_id"]))
    uid = np.array([by_geoid.get(g) for g in geoid_of], dtype=object)
    owner = np.array([u if u in owners else None for u in uid], dtype=object)
    why = np.array(["the county's largest utility files no Form 1" if u is not None else "no EIA-861 county here"
                    for u in uid], dtype=object)
    bus_label = np.array([c.area_names.get(int(a), "") for a in c.bus[:, BUS_AREA]], dtype=object)
    if us_areas is None:
        eligible = np.ones(c.nl, dtype=bool)
    else:
        in_us = np.isin(bus_label.astype(str), sorted({str(a) for a in us_areas}))
        eligible = in_us[f] & in_us[t]
    owner = np.where(eligible, owner, None)
    why = np.where(eligible, why, "outside the areas EIA-930 reports (not a US line)")
    rows_kind = np.where(line, "line", "other")
    typical = {}  # each line keeps its own rating where its owner has none: rate_lines' typical is the case's
    rate, rep = rate_lines(rows_kind, kv, km, owner, ratings, typical, why)
    use = np.isfinite(rate)
    for col in (RATE_A, RATE_B, RATE_C):
        c.branch[use, col] = rate[use]
    form1 = use
    by_area = {}
    area = c.bus[f, 6].astype(int)
    for a, label in c.area_names.items():
        m = line & (area == int(a))
        tot = float(km[m].sum())
        if tot > 0:
            by_area[label] = round(float(km[m & form1].sum() / tot), 4)
    total_km = float(km[line].sum())
    outside = line & ~eligible
    ends = {str(x) for x in bus_label[f[outside]]} | {str(x) for x in bus_label[t[outside]]}
    outside_areas = sorted(ends - ({str(a) for a in us_areas} if us_areas is not None else set()))
    rep.update(form1_km_share=round(float(km[line & form1].sum() / total_km), 4) if total_km else 0.0,
               by_area=by_area, owners_with_ratings=len(ratings), owners_matched=len(owners),
               outside_us_areas_km_share=round(float(km[outside].sum() / total_km), 4) if total_km else 0.0,
               outside_us_areas=[a for a in outside_areas if a],
               owners={str(k): {"ratings": {f"{kk:g}": v for kk, v in r.items()}} for k, r in ratings.items()},
               owner_names={str(k): str(top.loc[top["utility_id"] == k, "utility_name"].iloc[0])
                            for k in ratings if (top["utility_id"] == k).any()},
               method=method_text(us_areas is not None, population is not None, min_year),
               source=ATTRIBUTION, km="great-circle between the line's ends", min_report_year=min_year,
               report_years=sorted({int(y) for o in rep_owners["owners"].values() for y in o["utilities"].values()}))
    rep.pop("by_source_km_share", None)
    c.meta = {**c.meta, "ratings_form1": {k: rep[k] for k in ("form1_km_share", "method", "source")}}
    return c, rep


def _xyz(lat, lon):
    la, lo = np.radians(lat), np.radians(lon)
    return np.column_stack([np.cos(la) * np.cos(lo), np.cos(la) * np.sin(lo), np.sin(la)])


def _km(la1, lo1, la2, lo2):
    p1, p2 = np.radians(la1), np.radians(la2)
    dp, dl = p2 - p1, np.radians(lo2 - lo1)
    h = np.sin(dp / 2) ** 2 + np.cos(p1) * np.cos(p2) * np.sin(dl / 2) ** 2
    return 2 * 6371.0088 * np.arcsin(np.sqrt(np.clip(h, 0, 1)))


__all__ = ["utility_ratings", "rate_lines", "rate_case", "method_text", "county_owners", "ferc_owners", "name_key",
           "parse", "ampacity", "read_table", "ATTRIBUTION", "TABLE"]
