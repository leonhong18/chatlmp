"""The network build's N1-N4 checks per market, written as the JSON file `chatlmp markets verify --network-checks` reads.

One document per market, `{"schema_version", "market", "built", "source", "checks": {"N1": ..., "N4": ...}}`, each
entry in the verifier's check shape (`id`, `name`, `status`, `bar`, `value`, `figures`, and `reason` or `source`):

- **N1** topology against OpenStreetMap: per kV class, the network's circuit-km against raw OSM's on the same footprint
  (the East's `gate/n1.csv`). A class whose raw OSM length is under 1% of the area's total is listed, never judged.
  The West's report holds route-km only (`coverage.json`), so CAISO is judged on route-km and says so. N1 compares the
  network with the OpenStreetMap it was built from: it fails when the build loses lines, but it cannot see what
  OpenStreetMap itself lacks (a floor, not an outside yardstick). Each entry's `figures.limits` says so.
- **N2** against an official circuit-km total: only the East's `gate/yardsticks.csv` rows whose source is an official
  publication; the rest of that table measures raw OSM in older polygons and is not a yardstick here. A market with no
  official figure on hand is `not_measured` (an official figure exists for every market; none is on hand here), never
  `not_applicable`, which the verifier would count as a pass. Each row cites its publication from this package's own
  table, `yardsticks.csv` beside this module (`cite`: `document`, `edition`, `url`, and a `citation_note` saying what
  the copy does not record), so the citation comes from the repository, not from the build's working files. The
  West's N2 has no official figure on hand, so no row.
- **N3** EIA-930 neighbour pairs: the published pairs naming the market (East `gate/pairs_vs_published.csv`, West
  `tie_check.csv`), the share the network connects, and any published pair missing without an explanation. An
  explained miss still counts against the share; a pass that needs an explanation says so in its reason and in
  `figures.passes_on_explanations` (the explanations are notes written for the build, not measurements).
- **N4** area evidence: the share of the market's stations each assignment tier decided (East
  `assignment/decisions.parquet`, West `assignment.csv`). Reported, never judged.

No N1-N4 check passes by construction; each entry's `figures.by_construction` is false and `figures.limits` says what
the check cannot see. A check is never marked passed without its measured figure: a missing input makes it
`not_measured`, with the file named. SPP's home build is the East; the West's SPP-West figures (WACM and WAUW,
EIA-930's SWPW) ride along as `west_*` figures and are not judged, because those two areas are not SPP's footprint
exactly. Each document lists the cases its figures were measured on (`cases`: id → folder, `case.npz`'s sha256, and
whether the document's checks are that case's), so a verifier can refuse a checks file for another case.

Run: `python -m chatlmp_markets.network.checks --east DIR --west DIR --out DIR` (either build may be left out).
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

SCHEMA_VERSION = 1
# Verbatim from the verifier's schema (`chatlmp_markets.verify.schema`); a test holds them equal where it is installed.
NAMES: dict[str, str] = {
    "N1": "Topology against OpenStreetMap",
    "N2": "Against an official circuit-km total",
    "N3": "EIA-930 neighbour pairs present",
    "N4": "Area evidence",
}
BARS: dict[str, str] = {
    "N1": "circuit-km per kV class within the footprint >= 0.90 of raw OpenStreetMap",
    "N2": "circuit-km >= 0.85 of the published figure, where one exists",
    "N3": "EIA-930 neighbour pairs present >= 90% (US); every published pair accounted for",
    "N4": "reported, no bar",
}
STATUSES = ("pass", "fail", "not_measured", "reported", "not_applicable")

N1_BAR, N2_BAR, N3_BAR = 0.90, 0.85, 0.90
SMALL_CLASS = 0.01  # a class under this share of the area's raw OSM length is listed, not judged
OFFICIAL = ("official", "gold book", "fast facts", "md&a")  # a yardstick source naming an official publication
STATION_KINDS = ("station", "unmapped-station", "plant-tie")
TIERS = ("curated", "record", "operator", "polygon", "graph")
PLACED_BY_RECORDS = ("curated", "record", "operator")  # OSM operator tags, EIA records, or a curated row

EAST_MARKETS = {"pjm": "PJM", "miso": "MISO", "spp": "SPP", "nyiso": "NYISO", "ieso": "IESO"}
WEST_MARKETS = {"caiso": "CISO"}
MARKETS = ("pjm", "miso", "spp", "nyiso", "ieso", "caiso")
NON_US = {"ieso"}
# SPP's Western members in the West build: the coverage group, EIA-930's rolled-up BA and the assignment areas.
SPP_WEST = {"group": "WACM+WAUW", "ba": "SWPW", "areas": ("WACM", "WAUW")}

EAST_FILES = {"n1": "gate/n1.csv", "yardsticks": "gate/yardsticks.csv", "pairs": "gate/pairs_vs_published.csv",
              "decisions": "assignment/decisions.parquet"}
WEST_FILES = {"coverage": "coverage.json", "ties": "tie_check.csv", "assignment": "assignment.csv"}
WEST_PRESENT = ("match", "short")  # connected in the network
WEST_MISSING = "missing_in_network"


LIMITS: dict[str, str] = {
    "N1": "compares the network with the OpenStreetMap it was built from: it fails when the build loses lines, but "
          "cannot see what OpenStreetMap itself lacks (a floor, not an outside yardstick); classes under 1% of the raw "
          "length are listed, not judged",
    "N2": "one published total per class against the network's length: says nothing of where the lines run or their "
          "parameters",
    "N3": "counts which published neighbour pairs the network joins: says nothing of the ties' number, ratings or flows",
    "N4": "the share of stations each kind of evidence placed: reported, never judged",
}


def entry(cid: str, status: str, value: float | None = None, figures: dict | None = None, reason: str = "",
          source: str = "") -> dict:
    """One check in the verifier's shape. `value` is the headline figure; a measured status needs one. Every entry's
    figures say it is not passed by construction and what it cannot see (`LIMITS`)."""
    if cid not in NAMES:
        raise ValueError(f"unknown network check {cid!r}: one of {', '.join(NAMES)}")
    if status not in STATUSES:
        raise ValueError(f"{cid}: status {status!r} must be one of {', '.join(STATUSES)}")
    if status in ("pass", "fail", "reported") and value is None and not figures:
        raise ValueError(f"{cid}: a {status} check needs its measured figure")
    if status in ("fail", "not_measured", "not_applicable") and not reason:
        raise ValueError(f"{cid}: a {status} check needs its reason")
    figures = {**(figures or {}), "by_construction": False, "limits": LIMITS[cid]}
    out = {"id": cid, "name": NAMES[cid], "status": status, "bar": BARS[cid],
           "value": None if value is None else round(float(value), 4), "figures": _clean(figures)}
    if reason:
        out["reason"] = reason
    if source:
        out["source"] = source
    return out


def not_measured(cid: str, reason: str, source: str = "", figures: dict | None = None) -> dict:
    return entry(cid, "not_measured", figures=figures, reason=reason, source=source)


# ---- inputs ---------------------------------------------------------------------------------------------------------
def _read_csv(path: Path) -> pd.DataFrame:
    return pd.read_csv(path, dtype=str, keep_default_na=False)


def _num(x: Any) -> float:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return math.nan
    return v


def _int(x: Any) -> int:
    v = _num(x)
    return 0 if math.isnan(v) else int(v)


def _ratio(a: float, b: float) -> float:
    return a / b if b > 0 else math.nan


def _r(x: float, nd: int = 3) -> float | None:
    return None if x is None or (isinstance(x, float) and math.isnan(x)) else round(float(x), nd)


def _clean(o: Any) -> Any:
    """JSON-safe: NaN and infinities become null, numpy scalars plain numbers."""
    if isinstance(o, dict):
        return {str(k): _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    if hasattr(o, "item") and not isinstance(o, (str, bytes)):
        o = o.item()
    if isinstance(o, float) and not math.isfinite(o):
        return None
    return o


def _public_source(s: str) -> str:
    """A yardstick's source as published: working annotations (a parenthesised note citing a section, `§`) dropped."""
    return re.sub(r"\s*\([^)]*§[^)]*\)", "", str(s)).strip()


# ---- N1 -------------------------------------------------------------------------------------------------------------
def classes_vs_raw(rows: list[tuple[str, float, float]]) -> dict:
    """Per class (label, network km, raw OSM km): the ratio, whether it is judged (raw length at least `SMALL_CLASS`
    of the total) and the failing classes. The totals are over every class."""
    net_total = sum(n for _, n, _ in rows)
    raw_total = sum(r for _, _, r in rows)
    out, failing, ignored = [], [], []
    for label, n, r in rows:
        share = _ratio(r, raw_total)
        judged = raw_total > 0 and share >= SMALL_CLASS
        ratio = _ratio(n, r)
        if not judged:
            ignored.append(label)
        elif not ratio >= N1_BAR:
            failing.append(label)
        out.append({"class": label, "network_km": _r(n, 1), "raw_osm_km": _r(r, 1), "ratio": _r(ratio),
                    "share_of_raw": _r(share, 4), "judged": judged})
    return {"classes": out, "failing": failing, "ignored_small_classes": ignored, "network_km": _r(net_total, 1),
            "raw_osm_km": _r(raw_total, 1), "ratio": _r(_ratio(net_total, raw_total)), "judged": bool(out) and raw_total > 0}


def _class_key(label: str) -> float:
    v = _num(label)
    return -v if not math.isnan(v) else 0.0


def n1_east(n1: pd.DataFrame, area: str, source: str) -> dict:
    sub = n1[n1["area"] == area]
    rows = [(r["class"], _num(r["network_circuit_km"]), _num(r["raw_osm_circuit_km"]))
            for _, r in sub.iterrows() if r["class"] != "all"]
    if not rows:
        return not_measured("N1", f"{source} has no rows for {area}", source)
    rows.sort(key=lambda t: _class_key(t[0]))
    res = classes_vs_raw([(c, 0.0 if math.isnan(n) else n, 0.0 if math.isnan(r) else r) for c, n, r in rows])
    if not res["judged"]:
        return not_measured("N1", f"{source}: no raw OpenStreetMap circuit-km for {area}", source)
    figs = {"measure": "circuit_km", "small_class_share": SMALL_CLASS, **res}
    figs.pop("judged")
    value = res["ratio"]
    total = sub[sub["class"] == "all"]
    if len(total):  # the area's own `all` row, when the table has one
        t = total.iloc[0]
        n, r = _num(t["network_circuit_km"]), _num(t["raw_osm_circuit_km"])
        if r > 0:
            value = _r(_ratio(n, r))
            figs.update(network_km=_r(n, 1), raw_osm_km=_r(r, 1), ratio=value)
    if not res["failing"]:
        return entry("N1", "pass", value, figs, source=source)
    worst = ", ".join(f"{c['class']} kV at {c['ratio']}" for c in res["classes"] if c["class"] in res["failing"])
    return entry("N1", "fail", value, figs, f"circuit-km below {N1_BAR:.2f} of raw OpenStreetMap: {worst}", source)


def west_route_classes(coverage: dict, group: str) -> dict | None:
    g = (coverage.get("route_km_by_class_in_seed") or {}).get(group)
    if not g:
        return None
    net, raw = g.get("network") or {}, g.get("raw_osm_ac_tagged") or {}
    labels = sorted(set(net) | set(raw), key=_class_key)
    return classes_vs_raw([(k, float(net.get(k) or 0.0), float(raw.get(k) or 0.0)) for k in labels])


def n1_west(coverage: dict, group: str, source: str) -> dict:
    res = west_route_classes(coverage, group)
    if res is None or not res["judged"]:
        return not_measured("N1", f"{source} has no route-km by class for {group}", source)
    figs = {"measure": "route_km", "small_class_share": SMALL_CLASS,
            "note": "the Western build reports route-km per class only, so the ratios are route-km against raw "
                    "OpenStreetMap AC lines on the same footprint, standing in for circuit-km", **res}
    figs.pop("judged")
    if not res["failing"]:
        return entry("N1", "pass", res["ratio"], figs, source=source)
    worst = ", ".join(f"{c['class']} kV at {c['ratio']}" for c in res["classes"] if c["class"] in res["failing"])
    return entry("N1", "fail", res["ratio"], figs, f"route-km below {N1_BAR:.2f} of raw OpenStreetMap: {worst}", source)


# ---- N2 -------------------------------------------------------------------------------------------------------------
NO_OFFICIAL = ("no official circuit-km figure is on hand for this market: the check is not measured (not 'not "
               "applicable': such a figure exists, and with none the network's size is not checked against anything "
               "outside OpenStreetMap)")


def is_official(source: str) -> bool:
    s = str(source).lower()
    return any(k in s for k in OFFICIAL)


YARDSTICK_DOCUMENTS = Path(__file__).with_name("yardsticks.csv")  # market, match, document, edition, url, note
NO_CITATION = ("this copy's table of yardstick documents (chatlmp_markets/network/yardsticks.csv) has no entry for "
               "this source, so its document, edition and URL are not given")


def yardstick_documents() -> list[dict[str, str]]:
    """The publications N2's official figures come from, as this package records them (`YARDSTICK_DOCUMENTS`)."""
    import csv

    with open(YARDSTICK_DOCUMENTS, newline="", encoding="utf-8") as f:
        return [{k: (v or "").strip() for k, v in row.items()} for row in csv.DictReader(f)]


def cite(area: str, source: str) -> dict:
    """The citation of an N2 row's publication: `document`, `edition` and `url` from `yardstick_documents` (the entry
    for the area whose `match` the source names, case-insensitive), with its `citation_note` where the copy records
    less than a full citation (no URL, say); every key present and None, with a note, when the table has no entry."""
    s = str(source).lower()
    for d in yardstick_documents():
        if d["market"] == area and d["match"] and d["match"].lower() in s:
            out = {"document": d["document"] or None, "edition": d["edition"] or None, "url": d["url"] or None}
            if d["note"]:
                out["citation_note"] = d["note"]
            return out
    return {"document": None, "edition": None, "url": None, "citation_note": NO_CITATION}


def n2_east(yard: pd.DataFrame, area: str, source: str) -> dict:
    """N2 for one area: its official rows of the build's yardstick table, each with its ratio and its publication's
    citation (`cite`)."""
    sub = yard[(yard["market"] == area) & yard["source"].map(is_official)]
    if not len(sub):
        return not_measured("N2", NO_OFFICIAL, source, {"official_rows": 0})
    rows, failing = [], []
    for _, r in sub.iterrows():
        official, measured = _num(r["yardstick"]), _num(r["measured"])
        ratio = _ratio(measured, official)
        if math.isnan(ratio):
            ratio = _num(r["ratio"])
        row = {"class": r["class"], "metric": r["metric"], "official": _r(official, 1), "measured": _r(measured, 1),
               "ratio": _r(ratio), "source": _public_source(r["source"]), **cite(area, r["source"])}
        rows.append(row)
        if not ratio >= N2_BAR:
            failing.append(row)
    value = min((x["ratio"] for x in rows if x["ratio"] is not None), default=None)
    figs = {"rows": rows, "failing": [f"{x['class']} {x['metric']}" for x in failing]}
    if value is None:
        return not_measured("N2", f"{source}: the official rows for {area} carry no measured figure", source, figs)
    if not failing:
        return entry("N2", "pass", value, figs, source=source)
    why = "; ".join(f"{x['class']} kV {x['metric']} at {x['ratio']} of {x['source']}" for x in failing)
    return entry("N2", "fail", value, figs, f"below {N2_BAR:.2f} of the official figure: {why}", source)


# ---- N3 -------------------------------------------------------------------------------------------------------------
def _other(pair: str, area: str) -> str | None:
    a, _, b = pair.partition("/")
    return b if a == area else a if b == area else None


def east_pairs(pairs: pd.DataFrame, area: str) -> dict:
    """The published pairs naming `area`, which the network connects (`both`), which it misses and whether each miss
    is explained (a note), and the pairs only the model has."""
    published, model_only = [], []
    for _, r in pairs.iterrows():
        other = _other(str(r["pair"]), area)
        if other is None:
            continue
        row = {"pair": r["pair"], "neighbour": other, "status": r["status"], "ties": _int(r["ties"]),
               "published_in": r["published_in"], "note": r["note"]}
        if r["status"] == "model-only":
            model_only.append(row)
        else:
            published.append(row)
    eia = [x for x in published if "EIA-930" in x["published_in"]]
    present = [x for x in eia if x["status"] == "both"]
    unexplained = [x["pair"] for x in published if x["status"] != "both" and not x["note"].strip()]
    return {"published": published, "eia930_pairs": len(eia), "present": len(present),
            "share_present": _ratio(len(present), len(eia)), "unexplained": unexplained,
            "explained_misses": [x["pair"] for x in published if x["status"] != "both" and x["note"].strip()],
            "misses": [{"pair": x["pair"], "explanation": x["note"].strip()} for x in published if x["status"] != "both"],
            "model_only": model_only}


def n3_east(pairs: pd.DataFrame, area: str, market: str, source: str) -> dict:
    f = east_pairs(pairs, area)
    if market in NON_US:
        return not_measured(
            "N3", f"{area} is not an EIA-930 balancing authority: EIA-930 covers US balancing authorities only, so its "
                  "pairs are the ones its US neighbours report (" + (", ".join(
                      f"{x['pair']}: {'present' if x['status'] == 'both' else 'missing'}" for x in f["published"]) or "none")
                  + ") and its Canadian ties have none; the bar is for US markets. This holds for as long as EIA-930 is "
                  "the source: N3 cannot pass for this market, so no label that needs N3 can be earned with it",
            source, f)
    if not f["eia930_pairs"]:
        return not_measured("N3", f"no EIA-930 pair names {area} in {source}", source, f)
    return _n3_verdict(f, source)


def _misses(f: dict) -> str:
    """Every published pair the network misses, by name, with its explanation or `no explanation`: a miss is named
    whatever the verdict, and an explained one still counts against the share."""
    rows = f.get("misses") or []
    return "missing: " + "; ".join(f"{m['pair']} ({m['explanation'] or 'no explanation'})" for m in rows) if rows else ""


def _n3_verdict(f: dict, source: str) -> dict:
    share = f["share_present"]
    named = _misses(f)
    if share >= N3_BAR and not f["unexplained"]:
        f = {**f, "passes_on_explanations": list(f["explained_misses"])}
        if f["explained_misses"]:
            named += ("; passes only because each of these misses has an explanation, a note written for the build "
                      "(not a measurement); without them it would fail")
        return entry("N3", "pass", share, f, named, source)
    why = []
    if not share >= N3_BAR:
        why.append(f"{f['present']} of {f['eia930_pairs']} EIA-930 pairs present ({share:.2f}), below {N3_BAR:.2f}")
    if f["unexplained"]:
        why.append(f"published pairs missing without an explanation: {', '.join(f['unexplained'])}")
    if named:
        why.append(named)
    return entry("N3", "fail", share, f, "; ".join(why), source)


def west_pairs(ties: pd.DataFrame, area: str) -> dict:
    """The published pairs naming `area` in the West's tie check. Present: `match` or `short` (connected). A
    `missing_in_network` pair is explained only by a specific reason (a generation-only BA, a WEIM transfer path);
    the generic list of possibilities is not an explanation. Published pairs with no interchange are listed apart."""
    published, inactive, model_only = [], [], []
    for _, r in ties.iterrows():
        a, b = r["area_a"], r["area_b"]
        if area not in (a, b):
            continue
        row = {"pair": f"{a}/{b}", "neighbour": b if a == area else a, "status": r["status"],
               "ties": _int(r["ties"]), "note": r["note"]}
        if str(r["published"]).lower() != "true":
            model_only.append(row)
        elif str(r["active"]).lower() != "true":
            inactive.append(row)
        else:
            published.append(row)
    present = [x for x in published if x["status"] in WEST_PRESENT]

    def explained(x: dict) -> bool:
        n = x["note"]
        return "generation-only" in n or "WEIM transfer path" in n

    misses = [x for x in published if x["status"] not in WEST_PRESENT]
    return {"published": published, "eia930_pairs": len(published), "present": len(present),
            "share_present": _ratio(len(present), len(published)),
            "unexplained": [x["pair"] for x in misses if not explained(x)],
            "explained_misses": [x["pair"] for x in misses if explained(x)],
            "misses": [{"pair": x["pair"], "explanation": str(x["note"]).strip() if explained(x) else ""} for x in misses],
            "published_inactive": inactive, "model_only": model_only}


def n3_west(ties: pd.DataFrame, area: str, source: str) -> dict:
    f = west_pairs(ties, area)
    if not f["eia930_pairs"]:
        return not_measured("N3", f"no active EIA-930 pair names {area} in {source}", source, f)
    return _n3_verdict(f, source)


# ---- N4 -------------------------------------------------------------------------------------------------------------
def tier_shares(tiers: pd.Series) -> dict:
    n = int(len(tiers))
    counts = {t: int((tiers == t).sum()) for t in TIERS}
    for t, c in tiers.value_counts().items():
        counts.setdefault(str(t), int(c))
    placed = sum(counts.get(t, 0) for t in PLACED_BY_RECORDS)
    return {"stations": n, "by_tier": counts, "share_by_tier": {t: _r(_ratio(c, n), 4) for t, c in counts.items()},
            "placed_by_records": placed, "share_placed_by_records": _r(_ratio(placed, n), 4),
            "records_tiers": list(PLACED_BY_RECORDS)}


def n4_east(dec: pd.DataFrame, area: str, source: str) -> dict:
    sub = dec[(dec["area"] == area) & dec["kind"].isin(STATION_KINDS)]
    if not len(sub):
        return not_measured("N4", f"no station in {source} is assigned to {area}", source)
    f = tier_shares(sub["tier"].astype(str))
    f["kinds"] = list(STATION_KINDS)
    return entry("N4", "reported", f["share_placed_by_records"], f, source=source)


def n4_west(assign: pd.DataFrame, areas: tuple[str, ...], source: str) -> dict:
    sub = assign[assign["area"].isin(areas)]
    if not len(sub):
        return not_measured("N4", f"no station in {source} is assigned to {'/'.join(areas)}", source)
    f = tier_shares(sub["tier"].astype(str))
    return entry("N4", "reported", f["share_placed_by_records"], f, source=source)


# ---- per build ------------------------------------------------------------------------------------------------------
def _load(base: Path, rel: str, reader) -> tuple[Any, str]:
    """(the file read, or None with the reason) for one input of a build."""
    p = base / rel
    if not p.exists():
        return None, f"{rel} is missing from the build"
    try:
        return reader(p), ""
    except Exception as e:  # noqa: BLE001 - a broken input is a reason, never a crash
        return None, f"{rel} could not be read ({type(e).__name__})"


def _east(east_dir: Path) -> dict[str, dict]:
    n1, e1 = _load(east_dir, EAST_FILES["n1"], _read_csv)
    yard, e2 = _load(east_dir, EAST_FILES["yardsticks"], _read_csv)
    pairs, e3 = _load(east_dir, EAST_FILES["pairs"], _read_csv)
    dec, e4 = _load(east_dir, EAST_FILES["decisions"], lambda p: pd.read_parquet(p, columns=["kind", "area", "tier"]))
    out = {}
    for m, area in EAST_MARKETS.items():
        out[m] = {
            "N1": n1_east(n1, area, EAST_FILES["n1"]) if n1 is not None else not_measured("N1", e1, EAST_FILES["n1"]),
            "N2": n2_east(yard, area, EAST_FILES["yardsticks"]) if yard is not None
            else not_measured("N2", e2, EAST_FILES["yardsticks"]),
            "N3": n3_east(pairs, area, m, EAST_FILES["pairs"]) if pairs is not None
            else not_measured("N3", e3, EAST_FILES["pairs"]),
            "N4": n4_east(dec, area, EAST_FILES["decisions"]) if dec is not None
            else not_measured("N4", e4, EAST_FILES["decisions"]),
        }
    return out


def _west_inputs(west_dir: Path) -> dict:
    cov, e1 = _load(west_dir, WEST_FILES["coverage"], lambda p: json.loads(p.read_text()))
    ties, e2 = _load(west_dir, WEST_FILES["ties"], _read_csv)
    assign, e3 = _load(west_dir, WEST_FILES["assignment"], _read_csv)
    return {"coverage": (cov, e1), "ties": (ties, e2), "assignment": (assign, e3)}


def _west(w: dict) -> dict[str, dict]:
    (cov, e1), (ties, e2), (assign, e3) = w["coverage"], w["ties"], w["assignment"]
    out = {}
    for m, area in WEST_MARKETS.items():
        out[m] = {
            "N1": n1_west(cov, area, WEST_FILES["coverage"]) if cov is not None
            else not_measured("N1", e1, WEST_FILES["coverage"]),
            "N2": not_measured("N2", NO_OFFICIAL, figures={"official_rows": 0}),
            "N3": n3_west(ties, area, WEST_FILES["ties"]) if ties is not None
            else not_measured("N3", e2, WEST_FILES["ties"]),
            "N4": n4_west(assign, (area,), WEST_FILES["assignment"]) if assign is not None
            else not_measured("N4", e3, WEST_FILES["assignment"]),
        }
    return out


SPP_WEST_NOTE = ("the West build's WACM and WAUW (EIA-930's SWPW) host SPP's Western members but are not SPP's "
                 "footprint exactly: reported beside the East's figures, never judged")


def _add_spp_west(checks: dict, w: dict) -> None:
    """The West's SPP-West figures as `west_*` figures on SPP's checks; the status stays the East's."""
    (cov, _), (ties, _), (assign, _) = w["coverage"], w["ties"], w["assignment"]
    added = False
    if cov is not None:
        res = west_route_classes(cov, SPP_WEST["group"])
        if res is not None:
            res.pop("judged")
            checks["N1"]["figures"]["west_route_km"] = _clean({"group": SPP_WEST["group"], "measure": "route_km", **res})
            added = True
    if ties is not None:
        checks["N3"]["figures"]["west_pairs"] = _clean({"ba": SPP_WEST["ba"], **west_pairs(ties, SPP_WEST["ba"])})
        added = True
    if assign is not None:
        sub = assign[assign["area"].isin(SPP_WEST["areas"])]
        if len(sub):
            checks["N4"]["figures"]["west_tiers"] = _clean({"areas": list(SPP_WEST["areas"]),
                                                            **tier_shares(sub["tier"].astype(str))})
            added = True
    if added:
        for cid in ("N1", "N3", "N4"):
            if any(k.startswith("west_") for k in checks[cid]["figures"]):
                checks[cid]["figures"]["west_note"] = SPP_WEST_NOTE


def market_checks(east_dir: Path | None, west_dir: Path | None) -> dict[str, dict]:
    """market -> its N1-N4 document (`write` adds nothing but the file). East markets come from `east_dir`, CAISO from
    `west_dir`, and SPP from the East with the West's SPP-West figures added when both are given. A build left out
    leaves its markets out; a file missing from a given build makes the checks that need it `not_measured`."""
    checks: dict[str, dict] = {}
    if east_dir is not None:
        checks.update(_east(Path(east_dir)))
    w = _west_inputs(Path(west_dir)) if west_dir is not None else None
    if w is not None:
        checks.update(_west(w))
        if "spp" in checks:
            _add_spp_west(checks["spp"], w)
    built = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {m: {"schema_version": SCHEMA_VERSION, "market": m, "built": built, "source": "network build",
                "cases": cases_measured(m, east_dir, west_dir), "checks": {cid: checks[m][cid] for cid in NAMES}}
            for m in MARKETS if m in checks}


def _sha256(path: Path) -> str | None:
    import hashlib

    try:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for b in iter(lambda: f.read(1 << 20), b""):
                h.update(b)
        return h.hexdigest()
    except OSError:
        return None


def cases_measured(market: str, east_dir: Path | None, west_dir: Path | None) -> dict[str, dict]:
    """The market's release cases in these builds (`release.layout.LAYOUT`), and the core of each build that holds one
    (`east-osm`, `west-osm`, which `markets verify` measures by default): each case id → its folder, its `case.npz`'s
    sha256 (the packer copies `case.npz` unchanged, so a fetched case has the same), and `measured_here`: whether this
    document's checks were measured on that case's build (SPP's West cases ride along unjudged)."""
    from ..release.layout import LAYOUT

    builds = {"east": east_dir, "west": west_dir}
    own = "west" if market in WEST_MARKETS else "east"
    parts = list(LAYOUT.get(market, ()))
    cores = [c for b in dict.fromkeys(p.build for p in parts) for c in LAYOUT.get(b, ()) if b in builds]
    out: dict[str, dict] = {}
    for p in [*cores, *parts]:
        base = builds.get(p.build)
        if base is None:
            continue
        folder = p.path or "core"
        out[p.case] = {"build": p.build, "folder": folder, "case_npz_sha256": _sha256(Path(base) / folder / "case.npz"),
                       "measured_here": p.build == own}
    return out


def _atomic_write(path: Path, text: str) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def write(east_dir: Path | None, west_dir: Path | None, out_dir: Path) -> list[Path]:
    """`<out_dir>/<market>.json` per market `market_checks` gives, each written atomically. Returns the paths."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = []
    for m, doc in market_checks(east_dir, west_dir).items():
        p = out_dir / f"{m}.json"
        _atomic_write(p, json.dumps(_clean(doc), indent=1, allow_nan=False) + "\n")
        paths.append(p)
    return paths


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m chatlmp_markets.network.checks", description=__doc__.split("\n\n")[0])
    ap.add_argument("--east", type=Path, help="the East build folder (gate/, assignment/)")
    ap.add_argument("--west", type=Path, help="the West build folder (coverage.json, tie_check.csv, assignment.csv)")
    ap.add_argument("--out", type=Path, required=True, help="folder for <market>.json")
    a = ap.parse_args(argv)
    if a.east is None and a.west is None:
        ap.error("give --east, --west or both")
    for flag, d in (("--east", a.east), ("--west", a.west)):
        if d is not None and not d.is_dir():
            ap.error(f"{flag}: {d} is not a folder")
    for p in write(a.east, a.west, a.out):
        doc = json.loads(p.read_text())
        line = "  ".join(f"{cid} {c['status']}" + (f" {c['value']:g}" if c["value"] is not None else "")
                         for cid, c in doc["checks"].items())
        print(f"{doc['market']:6s} {line}")
    return 0


__all__ = ["NAMES", "BARS", "SCHEMA_VERSION", "MARKETS", "entry", "not_measured", "market_checks", "write", "main"]

if __name__ == "__main__":
    raise SystemExit(main())
