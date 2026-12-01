"""The local enrichment of the Eastern Interconnection build: ISO files a user downloaded, read on their own machine.

    python -m chatlmp_markets.network.east_build all --inputs PUBLIC.yaml --enrich LOCAL.yaml --out OUT

The published build reads public sources only (`east_build.PUBLIC_INPUTS`). The ISOs' files (PJM's bus model and
contingency list; SPP's registry, generator file, flowgates and tie flows; NYISO's generator and node files) and any
list of candidate tie ways come under each operator's terms: they may label areas on the machine of the user who
downloaded them, and never reach a shipped artifact. Their evidence joins the record tier exactly as the public records
do (`collect`), and two gate checks read them (`gate_checks`: SPP's tie flows per neighbour, and the candidate tie
ways).

An enriched build must never be published: `east_build.run` lists the keys it used under `enriched` in
`run_report.json`, and the release packer refuses any build whose `enriched` is not empty.

The enrichment file is YAML with any of `ENRICH_INPUTS`; relative paths resolve against its folder:

    pjm_bus_model: pjm/lmp-bus-model.xlsx
    pjm_contingency: pjm/contingency-list.xml
    spp_registry: spp/registry.csv
    spp_generators: spp/generators.xlsx
    flowgates: [spp/permanent_flowgates.csv, spp/temporary_flowgates.csv]
    nyiso_generators: nyiso/generator.csv
    nyiso_nodes: nyiso/activetransmissionnodes.csv
    spp_tieflows: spp/tieflows.csv
    spp_codes: spp/codes.csv                # your map of the codes in SPP's files: needed with any SPP file
    tie_candidates:
      - [my-list, candidates.csv, osm_id]   # name, CSV path, the column of OSM way ids

The file names above are placeholders for the files you save. This package ships none of SPP's codes: `spp_codes` is a
CSV you write from your own SPP files, one row per code they use (an area code in the registry, generator file or
flowgates, or a column of the tie-flow file), with columns `code`, `area` (the area the build labels: SPP, MISO, PJM,
TVA, AECI, SPA, ...; empty for a DC tie), `sub` (a sub-area such as a MISO local balancing area or PJM zone, or empty)
and `kind` (`dc` for a DC tie's column, else empty). An invented example:

    code,area,sub,kind
    XMPA,SPP,XMPA,
    XMPB,MISO,XMPB,
    XMPDC,,,dc

A code your map does not name is skipped.
"""
from __future__ import annotations

import collections
from collections.abc import Mapping
from pathlib import Path

import numpy as np
import pandas as pd

from . import east_evidence as EV
from .assign import Evidence

# The ISO inputs: never a key of the public inputs file (`east_build.load_inputs` refuses each one).
ENRICH_INPUTS = ("pjm_bus_model", "pjm_contingency", "spp_registry", "spp_generators", "flowgates", "nyiso_generators",
                 "nyiso_nodes", "spp_tieflows", "spp_codes", "tie_candidates")
SPP_FILES = ("spp_registry", "spp_generators", "flowgates", "spp_tieflows")  # read through the user's `spp_codes`


def load_spp_codes(path: str | Path) -> dict[str, dict]:
    """The user's map of the codes in SPP's files (module docstring): `{code: {"area", "sub", "kind"}}`, empty values as
    None."""
    df = pd.read_csv(path, dtype=str, keep_default_na=False)
    missing = [c for c in ("code", "area", "sub", "kind") if c not in df.columns]
    if missing:
        raise ValueError(f"{path}: spp_codes needs the columns code, area, sub and kind (missing {', '.join(missing)})")
    out: dict[str, dict] = {}
    for r in df.itertuples(index=False):
        code = str(r.code).strip()
        if code:
            out[code] = {"area": str(r.area).strip() or None, "sub": str(r.sub).strip() or None,
                         "kind": str(r.kind).strip().lower() or None}
    return out


def _spp_codes(files: Mapping) -> dict[str, dict]:
    if not any(files.get(k) for k in SPP_FILES):
        return {}
    if not files.get("spp_codes"):
        raise ValueError("SPP's files need `spp_codes`: your map from the codes they use to areas (this package ships "
                         "none of SPP's codes; network.enrich's docstring says how to write it)")
    return load_spp_codes(files["spp_codes"])


def area_codes(codes: Mapping[str, dict]) -> dict[str, tuple[str, str | None]]:
    """The (area, sub-area) of each code that names an area: what `east_evidence.collect_named` reads."""
    return {c: (v["area"], v["sub"]) for c, v in codes.items() if v.get("area")}


def _path(base: Path, v) -> str:
    p = Path(str(v)).expanduser()
    return str(p if p.is_absolute() else base / p)


def check(files: Mapping, where: str = "enrichment") -> None:
    """Refuses anything but a mapping of `ENRICH_INPUTS` keys."""
    if not isinstance(files, Mapping):
        raise ValueError(f"{where}: expected a mapping of {', '.join(ENRICH_INPUTS)}")
    unknown = sorted(set(files) - set(ENRICH_INPUTS))
    if unknown:
        raise ValueError(f"{where}: unknown keys {unknown}; an enrichment file names ISO files only ({', '.join(ENRICH_INPUTS)}); "
                         "public sources go in the inputs file")


def load_enrich(path: str | Path) -> dict:
    """The enrichment file (YAML): ISO files by key (`ENRICH_INPUTS`), relative paths resolved against its folder."""
    import yaml

    path = Path(path)
    d = yaml.safe_load(path.read_text()) or {}
    check(d, str(path))
    base = path.parent
    out: dict = {}
    for k, v in d.items():
        if v is None:
            continue
        if k == "flowgates":
            out[k] = [_path(base, p) for p in ([v] if isinstance(v, str) else v)]
        elif k == "tie_candidates":
            rows = []
            for r in v:
                if isinstance(r, Mapping):
                    r = (r["name"], r["path"], r.get("way", "osm_id"))
                name, p, way = (tuple(r) + ("osm_id",))[:3]
                rows.append([str(name), _path(base, p), str(way)])
            out[k] = rows
        else:
            out[k] = _path(base, v)
    return out


def used(files: Mapping | None) -> list[str]:
    """The ISO inputs an enrichment names, sorted: what `run_report.json`'s `enriched` lists."""
    return sorted(k for k, v in (files or {}).items() if v)


def collect(nodes: pd.DataFrame, files: Mapping, polygons: Mapping[str, object], states: Mapping[str, str]) -> list[Evidence]:
    """The record-tier evidence from the ISO files present in `files` (each source is optional): PJM's bus model and
    contingency list inside PJM's footprint, SPP's generators, registry and flowgates inside the market footprints (or the
    neighbours' states), and NYISO's generators and nodes in New York. `nodes` is `east_evidence.station_frame`'s
    frame; `polygons` the footprints by area (lon/lat); `states` station key → state code."""
    check(files)
    evidence: list[Evidence] = []
    if files.get("pjm_bus_model"):
        if "PJM" not in polygons:
            raise ValueError("PJM's bus model needs PJM's footprint: a PJM name outside it is a neighbour's station")
        bus = EV.load_pjm_bus_model(Path(files["pjm_bus_model"]))
        cont = (EV.load_pjm_contingency_stations(Path(files["pjm_contingency"])) if files.get("pjm_contingency")
                else pd.DataFrame(columns=["station", "kv"]))
        evidence += EV.collect_pjm(nodes, bus, cont, polygons["PJM"])
    area_polys = {k: polygons[k] for k in ("PJM", "MISO", "SPP", "AECI", "SPA") if k in polygons}
    codes = area_codes(_spp_codes(files))
    if files.get("spp_generators"):
        evidence += EV.collect_named(nodes, EV.load_spp_generators(Path(files["spp_generators"])), "spp-generator", area_polys,
                                     states=states, area_codes=codes)
    if files.get("spp_registry"):
        reg = EV.load_spp_registry(Path(files["spp_registry"]))
        evidence += EV.collect_named(nodes, reg.assign(kv=np.nan), "spp-node-area", area_polys, states=states, area_codes=codes)
    if files.get("flowgates"):
        fg = EV.load_flowgates(Path(p) for p in files["flowgates"])
        evidence += EV.collect_named(nodes, EV.flowgate_rows(fg), "flowgate-owner", area_polys, states=states, area_codes=codes)
    if files.get("nyiso_generators") or files.get("nyiso_nodes"):
        gens = (pd.read_csv(files["nyiso_generators"]) if files.get("nyiso_generators")
                else pd.DataFrame(columns=["Generator Name", "Latitude", "Longitude", "Zone"]))
        nyiso_nodes = pd.read_csv(files["nyiso_nodes"]) if files.get("nyiso_nodes") else None
        evidence += EV.collect_nyiso(nodes, gens, nyiso_nodes, polygon=polygons.get("NYISO"), states=states)
    return evidence


# ---- the gate checks that read ISO files ----------------------------------------------------------------------------
def spp_tie_check(ties: pd.DataFrame, tieflows: pd.DataFrame, codes: Mapping[str, dict]) -> pd.DataFrame:
    """SPP's per-neighbour tie flows (the user's file) against the model: for each column the user's `codes` map names
    (`load_spp_codes`), its mean |MW| and the model ties to that area (a MISO column read from the MISO side's
    sub-area). A column marked `dc`, or with no area, is a DC tie: cut from this AC core by design."""
    rows = []
    spp = ties[(ties["area_a"] == "SPP") | (ties["area_b"] == "SPP")]
    for col, c in codes.items():
        if col not in tieflows:
            continue
        area = c.get("area")
        mw = pd.to_numeric(tieflows[col], errors="coerce").abs().mean()
        is_dc = c.get("kind") == "dc" or area is None
        if is_dc:  # a DC tie: the flow is published, the tie is a DC tie in this core
            area = None
            n, strong, kvs = 0, 0, ""
            note = "DC tie (asynchronous): cut from the core by design"
        else:
            if area == "MISO":  # the MISO side's local balancing area
                lba = c.get("sub") or col
                sub = spp[(spp["pair"] == "MISO/SPP") & (((spp["area_a"] == "MISO") & (spp["sub_a"] == lba)) | ((spp["area_b"] == "MISO") & (spp["sub_b"] == lba)))]
            else:
                sub = spp[spp["pair"] == f"{min('SPP', area)}/{max('SPP', area)}"]
            n, strong = int(len(sub)), int(sub["strong"].sum())
            kvs = ",".join(f"{v:g}" for v in sorted(set(sub["kv"]), reverse=True))
            note = ""
        rows.append({"neighbour": col, "area": area, "mean_abs_mw": float(mw), "kind": "dc" if is_dc else "ac", "model_ties": n, "strong": strong, "kvs": kvs, "note": note})
    return pd.DataFrame(rows)


def candidate_detail(ties: pd.DataFrame, candidates: pd.DataFrame, net, decisions, way_col: str = "osm_id") -> pd.DataFrame:
    """Each candidate tie way of a local list (`way_col` an OSM way id): its branches in the model and the areas at their
    ends, with why it is or is not a tie."""
    node = net.buses["node"].to_numpy(object)
    by_way: dict[int, list[int]] = collections.defaultdict(list)
    for i, w in enumerate(net.branches["ways"]):
        for x in str(w).split(";"):
            if x and x not in ("None", "nan"):
                by_way[int(float(x))].append(i)
    rows = []
    for r in candidates.itertuples():
        way = int(getattr(r, way_col))
        ends = []
        for i in by_way.get(way, []):
            a, b = node[int(net.branches["f"].iat[i])], node[int(net.branches["t"].iat[i])]
            da, db = decisions.get(a), decisions.get(b)
            ends.append(f"{da.area if da else None}/{db.area if db else None}")
        status = "no branch (cut or inside an island dropped)" if not ends else ("tie" if any(e.split("/")[0] != e.split("/")[1] for e in ends) else "same area")
        rows.append({"way": way, "name": getattr(r, "name", ""), "kv": getattr(r, "kv", None), "operator": getattr(r, "operator", None), "status": status, "branch_areas": ";".join(sorted(set(ends)))})
    return pd.DataFrame(rows)


def gate_checks(ties: pd.DataFrame, net, decisions, files: Mapping, gate_dir: Path) -> dict:
    """The gate checks that read ISO files, written under `gate_dir`: `spp_tie_flows_check.csv` (SPP's tie flows) and
    `seam_candidates.csv` (the candidate tie ways). Returns the run report's additions."""
    report: dict = {}
    if not len(ties):
        return report
    if files.get("spp_tieflows"):
        spp = spp_tie_check(ties, pd.read_csv(files["spp_tieflows"]), _spp_codes(files))
        spp.to_csv(gate_dir / "spp_tie_flows_check.csv", index=False)
        report["spp_tie_flows"] = {"neighbours": int(len(spp)), "with_model_ties": int((spp["model_ties"] > 0).sum()) if len(spp) else 0}
    cand_rows = []
    for name, path, way in files.get("tie_candidates") or []:
        cand_rows.append(candidate_detail(ties, pd.read_csv(path), net, decisions, way).assign(source=name))
    if cand_rows:
        cdf = pd.concat(cand_rows, ignore_index=True)
        cdf.to_csv(gate_dir / "seam_candidates.csv", index=False)
        report["seam_candidates"] = {f"{k[0]}:{k[1]}": int(v) for k, v in cdf.groupby(["source", "status"]).size().items()}
    return report


__all__ = ["ENRICH_INPUTS", "SPP_FILES", "area_codes", "candidate_detail", "check", "collect", "gate_checks", "load_enrich",
           "load_spp_codes", "spp_tie_check", "used"]
