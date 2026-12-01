"""Measure the built public ERCOT case and write its `verification.json`.

The checks are the markets' common ones ("matched": N1-N3, G1, L1, L2, S1, with N4 reported; "verified": those, S2,
S3 and P1). Each is measured on the case itself, against the public input files it was built from, which this re-reads
(never copied from the build's own report). A check whose input is missing is written as not measured, with what to
download; a check that passes because of how the case is built says so (`by_construction`, with why; the label lists
them under `labels.by_construction`); a failed check is named as failing.

This is ERCOT's own verifier, not the shared one the other markets use (`chatlmp_markets.verify`); where the two
measure a check differently, `MEASURED_HERE` says how. The document is written where the shared verifier writes its
own, `<data>/markets/verification/ercot.json`: outside every release asset, so neither `chatlmp markets fetch ercot`
nor `chatlmp markets build ercot` (which replace the asset's folder) deletes it, and the case notice reads it from
there (`case.verification_line`). P1 compares the case's prices with ERCOT's published hub prices only when the user
passes their own downloaded price reports (`--prices`), on their machine; a document holding the result is marked
`publishable: false` and written to `ercot-local.json` instead, which no notice reads.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import tempfile
import time
from pathlib import Path

import numpy as np
import pandas as pd

from . import paths

# N2's yardstick, ERCOT's published figure: a grid "that connects over 54,100 miles of transmission lines" (ERCOT, 2024
# Long-Term System Assessment for the ERCOT Region, December 2024). A floor ("over"), and the report does not say
# circuit or route miles.
ERCOT_MILES = 54100
YARDSTICK = {"figure": "over 54,100 miles of transmission lines",
             "source": "ERCOT, 2024 Long-Term System Assessment for the ERCOT Region, December 2024",
             "url": "https://www.ercot.com/files/docs/2024/12/20/2024_ltsa_report.zip",
             "terms": "ERCOT's website Terms of Use (https://www.ercot.com/help/terms): one figure, quoted with its source"}
# L2's band is the shared verifier's (`l2_entry`): the greater of these shares of the interchange and of the demand
BARS = {"N1": 0.90, "N2": 0.85, "N3": 0.90, "G1": 0.95, "G1_fuel": 0.90, "L1_tol": 0.001, "L2_tol": 0.10,
        "L2_demand_floor": 0.01}
CLASSES = (345.0, 138.0, 115.0, 69.0)  # the voltage classes the build keeps (`network.KV_CLASSES`)
CLIP_M = 3000.0  # N1 compares both sides inside the footprint widened by this
OVERLOAD_PCT = 100.001  # a flow counts over its rating above this (an exactly binding limit is not over it)
S1_ANGLE_DEG = 30.0  # S1: no branch's angle difference above this (sin 30° is 4.5% below 30° in radians)
S1_BALANCE_MW = 1.0  # S1: generation and load agree within this before the reference bus absorbs anything
# P1's bar, the shared verifier's (`chatlmp_markets.verify.schema.P1_BAR`, held equal by a test): prices compared over
# at least this many hours, a hub price correlation and a spread-sign agreement (each hub's spread to HB_NORTH with
# the published sign) of at least these
P1_BAR = {"hours": 24, "correlation": 0.70, "sign_agreement": 0.70}
P1_HOURS_FOR_VERIFIED = P1_BAR["hours"]
LABEL_MEANING = (
    "Matched means the case is consistent with the public data it was built from (OpenStreetMap's lines, EIA's "
    "generators, EIA-930's load and interchange). It does not mean its topology, impedances, ratings, flows or prices "
    "match ERCOT's. Verified would add a solved case and prices compared over at least 24 hours, with a hub price "
    "correlation of at least 0.70 and the published sign on at least 70% of hub spreads; it is a label for your own "
    "machine only, since published prices never go into a shared file, and this verifier compares one hour, so it "
    "cannot give it.")
MEASURED_HERE = {
    "N1": "both sides clipped to the footprint plus 3 km by the branch's or way's midpoint; every class with OSM lines "
          "in it judged",
    "N4": "ERCOT counties by population-weighted EIA-861 sales (the shared verifier counts stations by evidence)",
    "S1": "generation minus load before the reference bus, islands over all buses, and the largest branch angle "
          "difference",
    "S2": "Newton from a flat start at the build's dispatch, with and without the synthetic shunts",
    "L2": "the case's fixed tie schedules against EIA-930's total interchange (no DC-OPF)",
    "S3": "value: limits relaxed (the shared verifier's value: binding limits)",
}
# The credit each input asks for, with its licence and where it is published: (licence, credit, url). EIA's own
# wording is "Source: U.S. Energy Information Administration"; the data year is added from the file's name
# (`_credit`), and EIA's page for the form gives the publication date it also asks for (a caveat says so).
EIA_SOURCE = "Source: U.S. Energy Information Administration"
CREDITS = {
    "eia860": ("public domain", f"{EIA_SOURCE}, Form EIA-860, Annual Electric Generator Report",
               "https://www.eia.gov/electricity/data/eia860/"),
    "eia861": ("public domain", f"{EIA_SOURCE}, Form EIA-861, Annual Electric Power Industry Report",
               "https://www.eia.gov/electricity/data/eia861/"),
    "eia930_balance": ("public domain", f"{EIA_SOURCE}, Form EIA-930, Hourly Electric Grid Monitor (balance)",
                       "https://www.eia.gov/electricity/gridmonitor/"),
    "eia930_interchange": ("public domain", f"{EIA_SOURCE}, Form EIA-930, Hourly Electric Grid Monitor (interchange)",
                           "https://www.eia.gov/electricity/gridmonitor/"),
    "gazetteer": ("public domain", "Source: U.S. Census Bureau, Gazetteer Files (counties)",
                  "https://www.census.gov/geographies/reference-files/time-series/geo/gazetteer-files.html"),
    "population": ("public domain", "Source: U.S. Census Bureau, county population estimates",
                   "https://www.census.gov/programs-surveys/popest.html"),
    "texas_outline": ("public domain", "Source: U.S. Census Bureau, cartographic boundary files (states, 1:500,000), "
                                       "the Texas outline cut from them by `python -m chatlmp_market_ercot outline`",
                      "https://www.census.gov/geographies/mapping-files/time-series/geo/cartographic-boundary.html"),
    "lines": ("ODbL-1.0", "© OpenStreetMap contributors", "https://www.openstreetmap.org/copyright"),
    "substations": ("ODbL-1.0", "© OpenStreetMap contributors", "https://www.openstreetmap.org/copyright"),
    "pudl": ("CC-BY-4.0", "FERC Form 1 data via Catalyst Cooperative's Public Utility Data Liberation project (PUDL), "
                          "CC-BY-4.0 (https://creativecommons.org/licenses/by/4.0/)", "https://catalyst.coop/pudl/"),
}


def _credit(key: str, name: str) -> dict:
    """The licence, credit and address of input `key` (`CREDITS`), with the data year its file name carries."""
    licence, credit, url = CREDITS[key]
    years = re.findall(r"(?:19|20)\d\d", name) if key.startswith(("eia", "gazetteer", "population")) else []
    return {"licence": licence, "credit": credit + (f" ({years[-1]} data)" if years else ""), "url": url}


CONTENT_HASHED = ("lines", "substations")  # parquet tables: pinned by their rows, not their bytes (`content_sha256`)
NOTICE = ("Approximate public reconstruction of the ERCOT transmission network (OpenStreetMap, ODbL; EIA and the U.S. "
          "Census Bureau, public domain{form1}; series-capacitor sites from ERCOT's revision requests PGRR120 and "
          "NPRR1280). Not ERCOT's model, not endorsed by ERCOT, and not for operational, planning, investment or trading "
          "decisions.")
REPRODUCE = {"command": "python -m chatlmp_market_ercot verify --out <case> --extract <extract> --write <file>",
             "folders": {"<case>": "the case folder measured (case.npz and case.json)",
                         "<extract>": "the OpenStreetMap extract the case was built from (lines.parquet, "
                                      "substations.parquet, texas.wkb)",
                         "<file>": "where to write the document"},
             "inputs": "the EIA, Census and PUDL files named under inputs, in $CHATLMP_DATA where `python -m "
                       "chatlmp_market_ercot inputs` lists them; each is pinned there by sha256, the extract's "
                       "tables by content_sha256 (`chatlmp_market_ercot.verify.content_sha256`)"}


class DocumentError(ValueError):
    """The document this verifier wrote does not fit the shared schema: a fault in this package, not in the inputs."""


def _inside(points_m: np.ndarray, footprint_m) -> np.ndarray:
    import shapely

    fp = shapely.buffer(footprint_m, CLIP_M)
    shapely.prepare(fp)
    return shapely.contains_xy(fp, points_m[:, 0], points_m[:, 1])


def _raw_osm_ckm(extract: Path, footprint_m, classes=CLASSES) -> dict:
    """Circuit-km of the raw OSM line and cable ways per voltage class whose midpoint lies in the footprint (+3 km)."""
    import shapely

    from chatlmp.osm_region.network import circuits_per_voltage, parse_volts

    from .network import TYPICAL

    L = pd.read_parquet(extract / "lines.parquet")
    g = shapely.from_wkb(L["wkb"].map(bytes.fromhex).to_numpy())
    mid = shapely.line_interpolate_point(g, 0.5, normalized=True)
    inside = _inside(np.c_[shapely.get_x(mid), shapely.get_y(mid)], footprint_m)
    km = shapely.length(g) / 1000.0
    out = {c: 0.0 for c in classes}
    for i in np.flatnonzero(inside):
        volts = parse_volts(L["voltage"].iat[i])
        if not volts:
            continue
        cls = [TYPICAL.kv_class(v) for v in volts]
        try:
            per = circuits_per_voltage(L["circuits"].iat[i], L["cables"].iat[i], len(volts))
        except Exception:  # an unparsable tag counts one circuit per voltage
            per = [1] * len(volts)
        for c, n in zip(cls, per):
            if c in out:
                out[c] += km[i] * max(int(n), 1)
    return {f"{c:g}": round(v, 0) for c, v in out.items()}


def _model_ckm(c, km: np.ndarray, is_line: np.ndarray, footprint_m, classes=CLASSES) -> dict:
    """Circuit-km of the case's lines per class whose midpoint (between its two buses) lies in the footprint (+3 km),
    as the raw side is clipped."""
    from pyproj import Transformer

    from chatlmp.model.case import BASE_KV

    x, y = Transformer.from_crs(4326, 3083, always_xy=True).transform(np.asarray(c.bus_lon, float),
                                                                     np.asarray(c.bus_lat, float))
    f, t = c.branch[:, 0].astype(int) - 1, c.branch[:, 1].astype(int) - 1
    inside = _inside(np.c_[(x[f] + x[t]) / 2, (y[f] + y[t]) / 2], footprint_m)
    kv = c.bus[f, BASE_KV]
    return {f"{k:g}": round(float(km[is_line & inside & (kv == k)].sum()), 0) for k in classes}


def _missing(*files: Path) -> str | None:
    gone = [p for p in files if not Path(p).exists()]
    return None if not gone else ", ".join(p.name for p in gone)


def _not_measured(what: str, missing: str, fix: str) -> dict:
    return {"what": what, "status": f"not measured: needs {missing} ({fix})"}


def _sha(p: Path) -> str:
    from chatlmp_markets.verify.caseio import file_sha256

    return file_sha256(p)


def _plain(o):
    if hasattr(o, "item"):
        return o.item()
    if isinstance(o, (bytes, bytearray)):
        return bytes(o).hex()
    return str(o)


def content_sha256(path: Path) -> tuple[str, int]:
    """(sha256, rows) of a parquet table's content, whatever its file's bytes: the column names, then every row as one
    line of canonical JSON (columns in name order, nulls as null), the lines sorted. The same rows give the same hash
    in any order and from any parquet writer, where the file's own bytes differ with the writer's version and options."""
    df = pd.read_parquet(path)
    cols = sorted(str(c) for c in df.columns)
    df = df[cols].astype(object)
    df = df.where(df.notna(), None)
    lines = sorted(json.dumps(list(r), default=_plain, ensure_ascii=False, separators=(",", ":"))
                   for r in df.itertuples(index=False, name=None))
    h = hashlib.sha256(json.dumps(cols, separators=(",", ":")).encode())
    for line in lines:
        h.update(line.encode())
        h.update(b"\n")
    return h.hexdigest(), len(lines)


def extract_candidates(case_dir: Path) -> list[Path]:
    """Where the extract a case was built from usually is, in order: beside a release build's `core/` (`<build>/extract`),
    in the build folder `chatlmp markets build ercot` keeps (`<data>/markets/.build-ercot/ercot/extract`), and this
    package's own (`paths.EXTRACT`)."""
    from chatlmp import config

    return list(dict.fromkeys([Path(case_dir).parent / "extract",
                               Path(config.DATA) / "markets" / ".build-ercot" / "ercot" / "extract", paths.EXTRACT]))


def _matches(extract: Path, recorded: dict | None) -> bool:
    """Whether `extract` is the one a build recorded (`paths.describe_extract`: its tables' row counts, the outline's
    sha256); any extract matches a build that recorded none."""
    if not recorded:
        return True
    got = paths.describe_extract(extract)
    return all(got.get(k) == v for k, v in recorded.items() if k != "name")


def find_extract(case_dir: Path, report: dict, given: Path | None = None) -> tuple[Path | None, str]:
    """The OpenStreetMap extract the case at `case_dir` was built from, and why not when there is none: `given` when it
    is that extract, else the first of `extract_candidates` that is. A different extract (another source, or one cut
    again since) is never measured against, since N1 would then compare the case with OpenStreetMap it was not built
    from."""
    recorded = (report.get("inputs") or {}).get("extract")
    if given is not None:
        given = Path(given)
        if not (given / "lines.parquet").is_file():
            return None, f"no lines.parquet in the extract given ({given.name})"
        if not _matches(given, recorded):
            return None, (f"the extract given ({given.name}) is not the one the case was built from (its tables' row "
                          "counts or its outline differ from the case's build report)")
        return given, ""
    for d in extract_candidates(case_dir):
        if (d / "lines.parquet").is_file() and _matches(d, recorded):
            return d, ""
    return None, ("no extract the case was built from was found beside its build, in `chatlmp markets build ercot`'s "
                  "build folder or in this package's folder: pass it with --extract")


def _write_json(path: Path, doc: dict) -> Path:
    """Write the document atomically (a reader sees the old file or the new one, never a torn one)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".part")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(json.dumps(doc, indent=1, default=_plain) + "\n")
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)
    return path


def default_path(local: bool = False) -> Path:
    """`<data>/markets/verification/ercot.json` (`ercot-local.json` once P1 has a result), where the shared verifier
    writes each market's own and the case notice reads it (`case.verification_file`)."""
    from .case import verification_file

    return verification_file(local)


def l2_entry(export_mw: float, interchange_mw: float, demand_mw: float | None) -> dict:
    """L2: the case's net export (its fixed tie schedules) against EIA-930's total interchange for the hour, within the
    shared verifier's band (`chatlmp_markets.verify.checks.l2_band`: the greater of 10% of the interchange and 1% of
    ERCOT's EIA-930 demand), with the gap also given as a share of that demand, as the shared verifier gives it."""
    from chatlmp_markets.verify.checks import l2_band

    gap = export_mw - interchange_mw
    band, rule = l2_band(interchange_mw, demand_mw)
    share = abs(gap) / float(demand_mw) if demand_mw else None
    return {"what": "net interchange of the case's tie schedules against EIA-930's total interchange for the hour (no "
                    "DC-OPF: the ties are fixed schedules)",
            "eia930_interchange_mw": round(float(interchange_mw), 1), "model_export_mw": round(float(export_mw), 1),
            "gap_mw": round(gap, 1), "tolerance_mw": round(band, 1), "tolerance_rule": rule,
            "demand_mw": None if demand_mw is None else round(float(demand_mw), 1),
            "gap_share_of_demand": None if share is None else round(share, 4),
            "by_construction": "yes: the tie schedules are EIA-930's pair interchange for the same hour, so this checks "
                               "only that the pair and total files agree",
            "pass": abs(gap) <= band}


def _tie_kinds(gen_name: list, tie: np.ndarray) -> dict:
    """The case's asynchronous ties by kind, from OpenStreetMap's names: a "VFT" is Laredo's variable-frequency
    transformer (an AC tie, not DC); the others are DC back-to-back converters."""
    names = [str(n) for n, t in zip(gen_name, tie) if t]
    vft = sum("VFT" in n for n in names)
    return {"dc_back_to_back": len(names) - vft, "variable_frequency_transformer": vft}


def verify(out: Path | None = None, extract: Path | None = None, log=print, prices=None,
           write_to: Path | None = None) -> dict:
    """Measure the case at `out` (default: the one `ercot-osm` opens) and write the document to `write_to` (default:
    `default_path`, outside every release asset). `extract` is the OpenStreetMap extract the case was built from
    (default: found by `find_extract`), for N1, N4 and N3's count of converters left out; `prices`, the user's own ERCOT
    price reports, runs P1 (read before anything is solved, so a missing or unreadable file stops the run at once).
    Returns the document; `log` gets the summary and the path written."""
    import shapely
    from chatlmp.engine.acpf import ACOptions, ac_power_flow
    from chatlmp.engine.dcpf import dc_power_flow
    from chatlmp.engine.network import topology
    from chatlmp.engine.opf import solve_dc_opf
    from chatlmp.model.case import BASE_KV, BS, GEN_STATUS, PD, PG, RATE_A

    from . import footprint as FP
    from . import load as LD
    from . import ties as T
    from .case import ErcotPublicProvider

    published = None
    if prices:
        from . import prices as PR

        published = PR.read_published(prices)
    prov = ErcotPublicProvider(Path(out) if out is not None else None)
    out = prov.dir
    ok, why = prov.available()
    if not ok:
        raise FileNotFoundError(why)
    c = prov.load()
    m = json.loads((out / "case.json").read_text())
    rep = m["report"]
    ext, no_ext = find_extract(out, rep, Path(extract) if extract is not None else None)
    hr = rep["hour"]
    day, he = hr["date"], int(hr["hour_ending"])
    kinds = np.asarray(c.branch_kind)
    is_line = kinds == "line"
    km = np.asarray(m["branch_km"], float)
    kvb = c.bus[:, BASE_KV]
    fuel = np.asarray(c.gen_fuel, dtype=object)
    tie = fuel == "dctie"
    on = c.gen[:, GEN_STATUS] > 0
    checks: dict = {}
    pins: dict[str, Path] = {}

    # N1 / N4: the footprint, re-drawn from its public inputs; N1 against the raw OSM ways inside it
    fp = None
    if ext is None:
        need_fp = no_ext
    else:
        need_fp = _missing(paths.EIA861, paths.GAZETTEER, ext / "texas.wkb", ext / "substations.parquet")
    if need_fp is None:
        texas = shapely.from_wkb((ext / "texas.wkb").read_bytes())
        pop = FP.county_population(paths.POPULATION) if paths.POPULATION.is_file() else None
        fp = FP.build(paths.EIA861, paths.GAZETTEER, texas, points_m=FP.substation_points(ext), population=pop)
        pins.update(eia861=paths.EIA861, gazetteer=paths.GAZETTEER, texas_outline=ext / "texas.wkb",
                    substations=ext / "substations.parquet", **({"population": paths.POPULATION} if pop is not None
                                                                else {}))
    if fp is not None and (ext / "lines.parquet").is_file():
        raw = _raw_osm_ckm(ext, fp.polygon)
        model = _model_ckm(c, km, is_line, fp.polygon)
        ratio = {k: round(model[k] / v, 3) for k, v in raw.items() if v > 0}
        pins["lines"] = ext / "lines.parquet"
        if ratio:
            checks["N1"] = {"what": "circuit-km per kV class inside the footprint (+3 km), against the raw OSM ways "
                                    "inside it", "ratio": ratio,
                            "classes_without_osm_lines": [k for k, v in raw.items() if v <= 0],
                            "bar_note": "a floor only: a ratio above 1 is not judged", "pass": all(
                                r >= BARS["N1"] for r in ratio.values())}
        else:
            checks["N1"] = {"what": "circuit-km against raw OSM", "status": "not measured: no OSM line inside the "
                            "footprint in any class"}
    else:
        checks["N1"] = _not_measured("circuit-km against raw OSM", need_fp or "lines.parquet",
                                     "the OSM extract the case was built from (--extract), and EIA-861 and the Census "
                                     "Gazetteer")
    if fp is not None:
        checks["N4"] = {"what": "area evidence", "method": fp.report["method"], "weight": fp.report.get("weight"),
                        "ercot_counties": fp.report["ercot_counties"], "texas_counties": fp.report["counties"],
                        "reported": True}
    else:
        checks["N4"] = _not_measured("area evidence", need_fp, "EIA-861 and the Census Gazetteer under $CHATLMP_DATA, "
                                     "the Texas outline and substations in the extract the case was built from")
    # N2: against ERCOT's published total
    miles = float(km[is_line].sum()) / 1.609344
    checks["N2"] = {"what": "circuit-miles against ERCOT's published 'over 54,100 miles' (2024 Long-Term System "
                            "Assessment, December 2024)", "ratio": round(miles / ERCOT_MILES, 3),
                    "yardstick": YARDSTICK,
                    "yardstick_note": "the published figure is a floor and does not say circuit or route miles, so "
                                      "the ratio is an upper bound",
                    "pass": miles / ERCOT_MILES >= BARS["N2"]}
    # N3 / L1 / L2: the hour, re-read from EIA-930
    need_930 = _missing(paths.EIA930)
    h = None
    if need_930 is None:
        try:
            h = LD.ba_hour(paths.EIA930, day, he)
            flows = T.pairs(paths.EIA930, day, he)
        except (FileNotFoundError, ValueError) as e:
            need_930 = str(e)
    if h is not None:
        pins["eia930_balance"] = paths.EIA930 / h["file"]
        pins["eia930_interchange"] = paths.EIA930 / h["file"].replace("BALANCE", "INTERCHANGE")
        published_pairs = sorted(flows)
        neighbours = [n for n, t in zip(m.get("gen_neighbour") or [""] * c.ng, tie) if t]
        modelled = sorted(set(published_pairs) & set(neighbours))
        share = len(modelled) / len(published_pairs) if published_pairs else None
        n3 = {"what": "EIA-930 neighbour pairs with a modelled tie", "published": published_pairs, "modelled": modelled,
              "share": None if share is None else round(share, 3), "ties": int(tie.sum()),
              "tie_kinds": _tie_kinds(m.get("gen_name") or [], tie),
              "unaccounted_pairs": sorted(set(published_pairs) - set(modelled)),
              "by_construction": "partly: each converter's neighbour is set by its latitude (south of 30.5° N "
                                 "faces Mexico's CEN, north of it SPP), so a pair counts as modelled whenever "
                                 "OpenStreetMap has a converter on that side",
              "pass": share is not None and share >= BARS["N3"]}
        if ext is not None and (ext / "substations.parquet").is_file():
            n3["converters_left_out"] = max(len(T.sites(ext)) - int(tie.sum()), 0)
        checks["N3"] = n3 if published_pairs else {"what": "EIA-930 neighbour pairs", "status": "not measured: "
                                                   "EIA-930 lists no interchange of ERCO for the hour"}
        load = float(c.bus[:, PD].sum())
        checks["L1"] = {"what": "bus load equals EIA-930 ERCO demand for the hour", "hour": f"{day} HE{he}",
                        "eia930_demand_mw": h["demand_mw"], "model_load_mw": round(load, 1),
                        "method": rep["loads"]["method"],
                        "by_construction": "yes: the build spreads exactly EIA-930's demand over the buses, so the "
                                           "check only confirms the case kept it",
                        "pass": abs(load - h["demand_mw"]) <= BARS["L1_tol"] * h["demand_mw"]}
        if tie.any():
            checks["L2"] = l2_entry(-float(c.gen[tie & on, PG].sum()), float(h["interchange_mw"]), h["demand_mw"])
        else:
            checks["L2"] = {"what": "net interchange against EIA-930", "status": "not measured: no tie in the case"}
    else:
        fix = "EIA-930's six-month BALANCE and INTERCHANGE files for the hour, under $CHATLMP_DATA/eia930"
        for cid, what in (("N3", "EIA-930 neighbour pairs"), ("L1", "load against EIA-930"),
                          ("L2", "interchange against EIA-930")):
            checks[cid] = _not_measured(what, need_930 or "EIA-930", fix)
    # G1: the case's units against EIA-860's operable fleet of ERCO
    if paths.EIA860.is_file() and m.get("gen_generator_id"):
        from chatlmp_markets.fleet import eia860 as E860

        from .build import BA, PLACE_KM

        units = E860.footprint(E860.read_units(paths.EIA860, cache_dir=paths.CACHE), BA)
        pins["eia860"] = paths.EIA860
        dist = np.asarray(m["gen_dist_m"], float)
        incase = {(int(p), str(g)) for p, g, t, d in zip(m["gen_plant_code"], m["gen_generator_id"], tie, dist)
                  if not t and d <= PLACE_KM * 1000.0}
        key = list(zip(units["plant_id"].astype(int), units["generator_id"].astype(str)))
        placed = np.array([k in incase for k in key])
        mw = np.nan_to_num(units["nameplate_mw"].to_numpy(float))
        uf = units["fuel"].astype(str).to_numpy()
        status = units["status"].astype(str).to_numpy()
        tot = float(mw.sum())
        by_fuel = {f: {"footprint_mw": round(float(mw[uf == f].sum()), 1),
                       "placed_mw": round(float(mw[(uf == f) & placed].sum()), 1),
                       "share": round(float(mw[(uf == f) & placed].sum() / mw[uf == f].sum()), 4)}
                   for f in sorted(set(uf)) if mw[uf == f].sum() > 0}
        share = float(mw[placed].sum() / tot) if tot > 0 else None
        checks["G1"] = {"what": "EIA-860 operable ERCO nameplate on a station bus of the case within 25 km",
                        "placed_share_mw": None if share is None else round(share, 4), "footprint_mw": round(tot, 1),
                        "placed_mw": round(float(mw[placed].sum()), 1), "units": int(len(units)),
                        "placed_units": int(placed.sum()), "by_fuel": by_fuel,
                        "by_status_mw": {s: round(float(mw[status == s].sum()), 1) for s in sorted(set(status))},
                        "in_service_note": "operable counts standby (SB) and out-of-service (OS, OA) units; the case "
                                           "places them all and keeps the out-of-service ones switched off",
                        "placement_note": "a unit counts as placed on the nearest station bus within 25 km at its "
                                          "grid voltage, else at any voltage",
                        "pass": share is not None and share >= BARS["G1"] and all(
                            v["share"] >= BARS["G1_fuel"] for v in by_fuel.values())}
    else:
        checks["G1"] = _not_measured("EIA-860 units placed", paths.EIA860.name if not paths.EIA860.is_file()
                                     else "a case built with its EIA-860 unit ids (rebuild it)",
                                     "EIA-860 2025 under $CHATLMP_DATA/eia860")
    # S1: the DC power flow at the dispatch
    topo = topology(c)
    t0 = time.perf_counter()
    gen_mw = float(c.gen[on, PG].sum())
    load_mw = float(c.bus[:, PD].sum())
    dc = dc_power_flow(c, topo, pg=c.gen[:, PG].copy())
    rate = c.branch[:, RATE_A]
    ld = np.abs(dc.pf) / np.where(rate > 0, rate, np.inf) * 100
    br_on = np.asarray(topo.branch_on, bool)
    f, t = c.branch[:, 0].astype(int) - 1, c.branch[:, 1].astype(int) - 1
    dth = np.degrees(np.abs(dc.theta[f] - dc.theta[t]))[br_on]
    islands = int(len(set(np.asarray(topo.island).tolist())))
    max_dth = float(dth.max()) if len(dth) else 0.0
    checks["S1"] = {"what": "DC power flow at the dispatch", "islands": islands,
                    "generation_mw": round(gen_mw, 1), "load_mw": round(load_mw, 1),
                    "balance_before_reference_mw": round(gen_mw - load_mw, 3),
                    "max_branch_angle_deg": round(max_dth, 1),
                    "angle_spread_deg": round(float(np.degrees(dc.theta.max() - dc.theta.min())), 1),
                    "overloads": int((ld > OVERLOAD_PCT).sum()), "max_loading_pct": round(float(np.nanmax(ld)), 1),
                    "by_construction": "partly: the balance holds by construction (the dispatch is the build's own "
                                       "DC-OPF, which balances generation and load) and so does one island (the build "
                                       "keeps only the network connected to ERCOT's seed stations); the 30° angle "
                                       "part can fail",
                    "solve_ms": round((time.perf_counter() - t0) * 1e3, 1)}
    checks["S1"]["pass"] = islands == 1 and abs(gen_mw - load_mw) <= S1_BALANCE_MW and max_dth <= S1_ANGLE_DEG

    # S2: the AC power flow, without and with the synthetic shunts
    def ac_run() -> dict:
        t0 = time.perf_counter()
        try:
            ac = ac_power_flow(c, topo, pg=c.gen[:, PG].copy(), opts=ACOptions(flat_start=True))
            res = {"converged": bool(ac.converged), "iterations": int(ac.iterations), "message": ac.message}
            if ac.converged:
                vm = np.abs(ac.V)
                res.update(vm_min=round(float(vm.min()), 4), vm_max=round(float(vm.max()), 4),
                           buses_below_0_9=int((vm < 0.9).sum()), buses_above_1_1=int((vm > 1.1).sum()),
                           losses_mw=round(float(ac.losses_mw), 1), q_limited_generators=len(ac.q_limited))
            res["in_band"] = bool(ac.converged) and res.get("buses_below_0_9", 1) == 0 and \
                res.get("buses_above_1_1", 1) == 0
        except Exception as e:  # noqa: BLE001
            res = {"converged": False, "message": f"failed ({type(e).__name__}: {e})", "in_band": False}
        res["solve_ms"] = round((time.perf_counter() - t0) * 1e3, 1)
        return res

    shunts = c.bus[:, BS].copy()
    synthetic = np.asarray(c.meta.get("bus_shunt_synthetic_mvar") or np.zeros(c.nb), float)
    c.bus[:, BS] = shunts - synthetic  # every shunt in this case is synthetic: none without them
    without = ac_run()
    c.bus[:, BS] = shunts
    s2 = {"what": "AC power flow (Newton, flat start, reactive limits) at the dispatch",
          "without_compensation": without}
    if without["in_band"]:
        s2["pass"] = True
    elif synthetic.any():
        with_ = ac_run()
        s2["with_synthetic_compensation"] = {**with_, "mvar": round(float(synthetic.sum()), 1),
                                             "buses": int((synthetic > 0).sum())}
        if with_["in_band"]:  # a qualified result: never a plain pass
            sr = rep.get("synthetic_reactive") or {}
            s2.update(status="AC converges with synthetic reactive compensation", qualified=True,
                      compensation={"mvar": round(float(synthetic.sum()), 1), "buses": int((synthetic > 0).sum()),
                                    "moved_mw": sr.get("moved_mw"),
                                    "rule": "the build's own (reactive.py): a switched shunt at every load bus up to "
                                            "its load's reactive demand, then steps where the AC solve along a load "
                                            "ramp leaves a bus below 0.95 pu; a modelling assumption, not real "
                                            "equipment"},
                      by_construction="partly: the build sizes the shunts with its own AC solve at the same "
                                      "dispatch, so the case converges with them by design")
        else:
            s2["pass"] = False
    else:
        s2["pass"] = False
    checks["S2"] = s2
    # S3: the DC-OPF
    t0 = time.perf_counter()
    r = solve_dc_opf(c, topo)
    viol = np.asarray(r.violation) > 1e-6
    src = np.asarray(m.get("branch_rating_source") or [""] * c.nl, dtype=object)
    relaxed_by = {str(s) or "unknown": int((viol & (src == s)).sum()) for s in sorted(set(src[viol]))}
    plain = str(r.status).lower() in ("optimal", "ok")
    checks["S3"] = {"what": "DC-OPF at studio fuel-based costs",
                    "status": (f"{r.status} only with {int(viol.sum())} branch limits relaxed at their penalty"
                               if viol.any() else str(r.status)),
                    "binding_branches": int((np.asarray(r.mu) > 1e-6).sum()), "violated_branches": int(viol.sum()),
                    "relaxed_by_kv": {f"{k:g}": int((viol & (kvb[f] == k)).sum()) for k in sorted(set(kvb[f][viol]))},
                    "relaxed_by_rating_source": relaxed_by,
                    "solve_ms": round((time.perf_counter() - t0) * 1e3, 1),
                    "pass": plain and not viol.any()}
    # P1: the user's own price reports, on this machine
    if published is not None:
        from . import prices as PR

        fig = PR.p1(np.asarray(r.lmp, float), kvb, np.asarray(c.bus_lon, float), np.asarray(c.bus_lat, float),
                    published, day, he)
        if fig.get("correlation") is None:
            checks["P1"] = {"what": "model prices against ERCOT's published hub prices", "local_only": True,
                            "status": f"not measured: {_p1_why(published, day, he, fig)}"}
        else:
            checks["P1"] = {"what": "model prices against ERCOT's published hub prices, on this machine",
                            "reported": True, "local_only": True, **fig, "bar": dict(P1_BAR),
                            "verified_bar_note": f"{fig['hours_compared']} distinct hour(s) compared: the 'verified' "
                                                 f"label needs at least {P1_HOURS_FOR_VERIFIED}"}
    else:
        checks["P1"] = {"what": "model prices against published prices",
                        "status": "not measured: no ERCOT price report given (verify --prices FILE reads one you "
                                  "downloaded; nothing is fetched)"}
    # the inputs this run read, pinned by content (names only, never a path)
    inputs = {}
    for k, p in pins.items():
        if not Path(p).is_file():
            continue
        if k in CONTENT_HASHED:
            sha, rows = content_sha256(Path(p))
            inputs[k] = {"file": Path(p).name, "content_sha256": sha, "rows": rows, **_credit(k, Path(p).name)}
        else:
            inputs[k] = {"file": Path(p).name, "sha256": _sha(Path(p)), **_credit(k, Path(p).name)}
    if (rep.get("line_ratings") or {}).get("ratings"):
        from .release import _pudl_vintage

        years = _pudl_vintage(paths.PUDL)
        inputs["pudl"] = {"file": paths.PUDL.name, **_credit("pudl", paths.PUDL.name),
                          "used_by": "the build's line ratings", **({"vintage": years} if years else {}),
                          **({"sha256": _sha(paths.PUDL)} if paths.PUDL.is_file() else {})}
    summary = _summary(checks)
    doc = shared_document(checks, c, out, rep, summary, inputs)
    path = _write_json(Path(write_to) if write_to is not None else default_path(bool(doc["local_only"])), doc)
    log(summary)
    log(f"wrote {path}")
    return doc


def _p1_why(published: pd.DataFrame, day: str, he: int, fig: dict) -> str:
    """Why P1 has no correlation for the case's hour: the price files hold no price for it (naming the days they do
    cover), or fewer than three hubs are priced in both."""
    d = dt.date.fromisoformat(str(day))
    if not ((published.date == d) & (published.he == int(he))).any():
        days = sorted(set(published.date))
        cover = f"they cover {days[0]} to {days[-1]}" if days else "they hold no price at all"
        return (f"your price files hold no price for {day} HE{he}, the hour the case is built for ({cover}): pass the "
                "report for that day, or rebuild the case for an hour your files hold (build --hour)")
    return (f"fewer than three hubs priced in both the case and your files for {day} HE{he}, or no spread between "
            f"them (left out: {', '.join(f'{k}: {v}' for k, v in (fig.get('skipped') or {}).items()) or 'none'})")


def _summary(checks: dict) -> str:
    n1, n3, g1, l1, s1, s2, s3, p1 = (checks[k] for k in ("N1", "N3", "G1", "L1", "S1", "S2", "S3", "P1"))
    parts = [f"circuit-miles at most {checks['N2']['ratio']:.3f} of ERCOT's 'over 54,100'"]
    parts.append(f"circuit-km {', '.join(f'{k} kV {v:.2f}' for k, v in n1['ratio'].items())} of OSM"
                 if "ratio" in n1 else "OSM circuit-km not measured")
    parts.append(f"{g1['placed_share_mw']:.1%} of EIA-860 MW placed" if g1.get("placed_share_mw") is not None
                 else "EIA-860 placement not measured")
    if "model_load_mw" in l1:
        parts.append(f"load {l1['model_load_mw']:,.0f} MW = EIA-930 (by construction)")
    if n3.get("modelled"):
        parts.append(f"ties to {', '.join(n3['modelled'])}")
    parts.append("DC solves: one island, balanced (both by construction), branch angles within 30°" if s1.get("pass")
                 else f"DC fails S1 ({s1['islands']} islands, {s1['balance_before_reference_mw']} MW unbalanced, "
                      f"largest branch angle {s1['max_branch_angle_deg']}°)")
    parts.append(s2["status"] if s2.get("qualified") else "AC within 0.9-1.1 pu" if s2.get("pass") else "AC fails")
    parts.append(f"DC-OPF {s3['status']}")
    parts.append(f"prices against ERCOT's hubs on this machine, one hour: r = {p1.get('correlation')}, spread signs "
                 f"{p1.get('spread_sign_share')}" if p1.get("reported") else "prices not measured")
    return "; ".join(parts)


VALUE = {"N1": lambda c: min(c["ratio"].values()) if c.get("ratio") else None, "N2": lambda c: c.get("ratio"),
         "N3": lambda c: c.get("share"), "N4": lambda c: c.get("ercot_counties"),
         "G1": lambda c: c.get("placed_share_mw"), "L1": lambda c: c.get("model_load_mw"),
         "L2": lambda c: c.get("model_export_mw"), "S1": lambda c: c.get("max_branch_angle_deg"),
         "S2": lambda c: (c.get("with_synthetic_compensation") or c.get("without_compensation") or {}).get("vm_min"),
         "S3": lambda c: c.get("violated_branches"), "P1": lambda c: c.get("correlation")}
# what ERCOT's verifier measures where it differs from the shared schema's wording (`schema.CHECKS`, `schema.BARS`)
OWN = {
    "L2": ("Net interchange against EIA-930 (fixed tie schedules)",
           "net interchange within 10% of EIA-930's for the chosen hour, or within 1% of ERCOT's EIA-930 demand where "
           "that is larger; ERCOT's ties are fixed schedules, so no DC-OPF is involved and the check holds by "
           "construction"),
    "S1": ("DC power flow (solves)",
           f"one island over all buses; generation equals load within {S1_BALANCE_MW:g} MW before the reference bus "
           f"absorbs anything; no branch angle difference above {S1_ANGLE_DEG:g}°"),
    "P1": ("Model prices against published prices (local only)",
           f"at least {P1_BAR['hours']} hours compared, on your machine from ERCOT price reports you downloaded: the "
           f"correlation of model and published hub prices >= {P1_BAR['correlation']:.2f}, and each hub's spread to "
           f"HB_NORTH with the published sign in >= {P1_BAR['sign_agreement']:.0%} of hub-hours (the shared bar); "
           "this verifier compares one hour, so P1 is never judged here"),
}
# The fine print of a bar as ERCOT measures it; of the shared bars' fine print (`schema.BAR_DETAIL`) only these hold
# for ERCOT's measure too
OWN_DETAIL = {
    "N1": "the case's lines and OpenStreetMap's raw ways are both clipped to the footprint widened 3 km, each by its "
          "midpoint; every class with OpenStreetMap lines in it is judged, and the value is the lowest class's ratio",
    "L1": "the build spreads exactly EIA-930's demand over the buses, so the total matches by construction; the value "
          "is the case's load in MW",
    "L2": "the gap is also given as a share of ERCOT's EIA-930 demand (gap_share_of_demand), the figure that compares "
          "across markets; the value is the case's net export in MW",
}
SHARED_DETAIL = ("S3",)


def _reason(cid: str, c: dict) -> str:
    if cid == "S2" and c.get("qualified"):
        w, s = c["without_compensation"], c["with_synthetic_compensation"]
        return (f"{c['status']}: without it, {w.get('buses_below_0_9', '?')} buses are below 0.9 pu (lowest "
                f"{w.get('vm_min', '?')}); with {s['mvar']:,.0f} MVAr of synthetic shunts at {s['buses']:,} buses every "
                f"bus is within {s['vm_min']}-{s['vm_max']} pu. The bar is the matched injections with no added "
                "equipment, so this is never a pass")
    if cid == "S2":
        w = c.get("without_compensation") or {}
        return f"the AC power flow does not hold 0.9-1.1 pu: {w.get('message', '')}, lowest {w.get('vm_min', '?')}"
    if cid == "S3":
        return f"optimal only with {c.get('violated_branches')} branch limits relaxed at their penalty"
    if cid == "L2" and "gap_mw" in c:
        of_load = (f", {c['gap_share_of_demand']:.1%} of ERCOT's demand" if c.get("gap_share_of_demand") is not None
                   else "")
        return (f"the case's net export {c['model_export_mw']:,.0f} MW against EIA-930's "
                f"{c['eia930_interchange_mw']:,.0f} MW (a {abs(c['gap_mw']):,.0f} MW gap{of_load}; the bar allows "
                f"{c['tolerance_mw']:,.0f} MW, {c['tolerance_rule']})")
    if cid == "S1":
        return (f"{c['islands']} islands, {c['balance_before_reference_mw']} MW unbalanced before the reference bus, "
                f"largest branch angle difference {c['max_branch_angle_deg']}°")
    return str(c.get("status") or "the measured figure is below the bar")


def _by_construction(checks: dict, entries: dict) -> str:
    """The caveat naming the passes the case's construction guarantees, wholly or in part."""
    held = [k for k, e in entries.items() if e.get("by_construction")]
    whole = [k for k in held if str(checks[k].get("by_construction", "")).startswith("yes")]
    part = [k for k in held if k not in whole]
    said = [f"{', '.join(whole)} wholly" if whole else "", f"{', '.join(part)} in part" if part else ""]
    return (f"Checks that pass by construction: {'; '.join(s for s in said if s) or 'none'} (each entry's "
            "by_construction says why).")


def shared_document(checks: dict, c, out: Path, rep: dict, summary: str, inputs: dict) -> dict:
    """ERCOT's checks in the shared `verification.json` schema (`chatlmp_markets.verify.schema`), validated. ERCOT's
    own detail stays in each check's figures. A pass the case's construction guarantees, wholly or in part, carries
    `by_construction` (so `labels.by_construction` lists it). S2 converging only with the build's synthetic shunts is
    the schema's own qualified status, `converges_with_compensation` (never a pass; `labels.qualified` names it). Where
    ERCOT measures a check differently from the schema's wording, the entry's name and bar say what was measured
    (`OWN`). `notice` names the sources as the shared verifier's documents do; `local_only` (and `publishable: false`)
    exactly when P1 read the user's own price files, as the shared verifier decides. One hour compared is P1
    `not_measured` with its figures, the shared rule (its bar needs 24 hours), since the schema keeps `reported` for
    checks with no bar."""
    from chatlmp_markets.verify import caseio
    from chatlmp_markets.verify import schema as SC

    entries = {}
    for cid in SC.CHECKS:
        ck = checks[cid]
        figures = {k: v for k, v in ck.items() if k not in ("pass", "what", "qualified", "by_construction")}
        if ck.get("by_construction") and ck.get("pass") is not True:  # a pass carries it on the entry itself
            figures["by_construction"] = ck["by_construction"]
        figures["measured"] = ck["what"]
        if cid in MEASURED_HERE:
            figures["differs_from_shared_verifier"] = MEASURED_HERE[cid]
        name, bar = OWN.get(cid, (None, ""))
        if ck.get("reported") and cid == "P1":  # the shared rule: P1 is judged over 24 hours, so one is not measured
            figures.pop("reported", None)
            entries[cid] = SC.check(cid, "not_measured", VALUE[cid](ck), figures, bar=bar,
                                    reason=f"{ck.get('hours_compared', 0)} distinct hour(s) compared: the bar needs at "
                                           f"least {P1_HOURS_FOR_VERIFIED}, and this verifier compares one hour")
        elif ck.get("reported"):
            figures.pop("reported", None)
            entries[cid] = SC.check(cid, "reported", VALUE[cid](ck), figures, bar=bar)
        elif "pass" not in ck and not ck.get("qualified"):
            entries[cid] = SC.check(cid, "not_measured", reason=str(ck.get("status") or "not measured"), bar=bar)
        elif ck.get("pass") is True:
            entries[cid] = SC.check(cid, "pass", VALUE[cid](ck), figures, bar=bar,
                                    by_construction=str(ck.get("by_construction") or ""))
        elif ck.get("qualified"):  # S2 within the band only with the synthetic shunts
            entries[cid] = SC.check(cid, SC.COMPENSATED, VALUE[cid](ck), figures, bar=bar, reason=_reason(cid, ck),
                                    source=SC.STATUS_TEXT[SC.COMPENSATED] + " (a modelling assumption, not real "
                                                                            "equipment)")
        else:
            entries[cid] = SC.check(cid, "fail", VALUE[cid](ck), figures, reason=_reason(cid, ck), bar=bar)
        if name:
            entries[cid]["name"] = name
        if cid not in SHARED_DETAIL:  # the shared bar's fine print describes the shared verifier's measure
            entries[cid].pop("bar_detail", None)
        if cid in OWN_DETAIL:
            entries[cid]["bar_detail"] = OWN_DETAIL[cid]
    h = rep["hour"]
    utc = pd.to_datetime(h.get("utc_end"), format="%m/%d/%Y %I:%M:%S %p", errors="coerce")
    sr = rep.get("synthetic_reactive") or {}
    lr = rep.get("line_ratings") or {}
    sc = (checks.get("S2") or {}).get("with_synthetic_compensation") or {}
    mvar, nbus = sc.get("mvar", sr.get("total_mvar", 0)), sc.get("buses", sr.get("buses_with_shunt", 0))
    share = (lr.get("coverage") or {}).get("form1_km_share")
    caveats = [
        LABEL_MEANING,
        "An approximate public reconstruction of ERCOT from OpenStreetMap, EIA, Census and FERC Form 1 data; not "
        "ERCOT's model.",
        (f"Line ratings by owner and voltage class: {share:.0%} of circuit-km from its owner's FERC Form 1 (via PUDL), "
         "the rest typical by class where the owner files no Form 1; impedances typical by class."
         if share is not None else "Line ratings and impedances are typical values by voltage class."),
        f"Every shunt is synthetic: {mvar:,.0f} MVAr at {nbus:,} buses by a stated rule, not real equipment.",
        f"{sr.get('moved_mw', 0):,.1f} MW of load moved off radials the OpenStreetMap network cannot carry "
        f"({len(sr.get('moved') or [])} buses).",
        _by_construction(checks, entries),
        "Measured by ERCOT's own verifier, which differs from the shared one on N1, N4, S1, S2, L2 and S3's value "
        "(each entry's figures.differs_from_shared_verifier).",
        "The extract's tables (lines, substations) are pinned by content_sha256, a hash of their rows "
        "(`chatlmp_market_ercot.verify.content_sha256`): a parquet file's bytes change with the writer, its rows do "
        "not. EIA revises its EIA-930 files, so a later download of the same half-year can give other figures; the "
        "sha256 of the one read is under inputs.",
        "Each input is credited under inputs (credit, licence, url). EIA asks that a credit of its data include the "
        "publication date: the credits give the data year, and EIA's page for each form (its url) gives the date.",
    ]
    # P1 read the user's own price files (`local_only` on its entry), or has a result: the file stays on this machine
    local = bool(checks["P1"].get("local_only")) or entries["P1"]["status"] != "not_measured"
    doc = {"schema_version": SC.SCHEMA_VERSION, "market": "ercot", "name": "ERCOT",
           "built": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
           "case": {"id": "ercot-osm", "folder": out.name, "fingerprint": caseio.fingerprint(out), "buses": int(c.nb),
                    "branches": int(c.nl), "generators": int(c.ng)},
           "hour": utc.strftime("%Y-%m-%dT%H:%M:%SZ") if pd.notna(utc) else None,
           "inputs": inputs, "checks": entries, "labels": SC.labels(entries), "label_meaning": LABEL_MEANING,
           "notice": NOTICE.format(form1="; FERC Form 1 line ratings via PUDL, CC-BY-4.0" if "pudl" in inputs else ""),
           "publishable": not local, "local_only": local,  # a P1 result stays on this machine
           "caveats": caveats, "summary": summary, "local_hour": f"{h['date']} HE{h['hour_ending']}",
           "reproduce": REPRODUCE, "build": build_figures(rep, checks)}
    errs = SC.validate(json.loads(json.dumps(doc, default=_plain)))
    if errs:
        raise DocumentError("ERCOT's verification document does not fit the shared schema: " + "; ".join(errs))
    return doc


def build_figures(rep: dict, checks: dict | None = None) -> dict:
    """The build's own figures that the ERCOT page quotes (from the case's build report), so every figure on the page
    is in this file: line ratings and their coverage, transformer banks, synthetic shunts by class, units switched
    off, ties (with their kinds, from the case: N3's `tie_kinds`)."""
    lr = rep.get("line_ratings") or {}
    banks = rep.get("transformer_banks") or {}
    sr = rep.get("synthetic_reactive") or {}
    gen = rep.get("generators") or {}
    ties = rep.get("ties") or {}
    out = {"source": "the case's build report (case.json), recorded here so the page's figures come from one file"}
    if lr.get("ratings"):
        own = (lr.get("owners") or {}).get("owners") or {}
        out["line_ratings"] = {
            "mva_by_owner_and_kv": lr["ratings"],
            "report_years": {k: sorted(set((v.get("utilities") or {}).values())) for k, v in own.items()},
            "bundle_assumed": {k: [c for c, f in (v.get("classes") or {}).items() if f.get("bundle_assumed")]
                               for k, v in own.items()},
            "form1_km_share": lr["coverage"]["form1_km_share"],
            "by_source_km_share": lr["coverage"]["by_source_km_share"],
            "ownership_by_evidence_km_share": (lr.get("ownership") or {}).get("by_evidence_km_share")}
    if banks:
        out["transformer_banks"] = {k: banks.get(k) for k in ("banks_before", "banks_after", "raised", "pairs")}
    if sr:
        out["synthetic_reactive"] = {"by_kv_mvar": sr.get("by_kv_mvar"), "moved_mw": sr.get("moved_mw")}
    if gen.get("in_service"):
        out["generators"] = gen["in_service"]
    if ties:
        out["ties"] = {k: ties.get(k) for k in ("sites", "placed")}
        kinds = ((checks or {}).get("N3") or {}).get("tie_kinds")
        if kinds:
            out["ties"]["kinds"] = kinds
    return out


__all__ = ["verify", "shared_document", "DocumentError", "ERCOT_MILES", "BARS", "LABEL_MEANING", "S1_ANGLE_DEG",
           "S1_BALANCE_MW", "P1_BAR", "YARDSTICK", "content_sha256", "find_extract", "default_path"]
