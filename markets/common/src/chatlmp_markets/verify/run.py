"""`chatlmp markets verify`: measure markets' cases against every "matched" and "verified" check and write
`verification.json` (`schema`).

The steps, on a copy of the case (the files on disk are only read):

1. **The layers, area by area.** Each area the scope covers gets its EIA-860 operable units, placed on its own buses
   (`fleet.place_units`; G1), and its EIA-930 demand for the hour, spread over its buses by EIA-861 retail sales by
   county (`load.allocate`; L1). An area whose label is several EIA codes (`markets.AREA_ALIASES`) takes their sum,
   each code's sales spread by its own demand. **Scope** `all`: every area whose label EIA reports (an
   interconnection's whole US part); `market`: the markets' own areas only. The default is `market` on a slice (a
   Kron-reduced external system whose boundary buses carry the eliminated areas' equivalents, which a whole-area load
   would overwrite) and `all` on any other network.
2. Each area with both layers gets them (`fleet.apply_fleet`, `load.apply_load`); the others keep the network's own
   injections, named in the document. Every unit is costed on fuel either way.
3. **One solve for every market in the network:** S3 DC-OPF, S1 DC power flow at its dispatch, S2 AC power flow at
   the same dispatch (`checks`), then per market L2, the market's net interchange at that dispatch against EIA-930.
4. **P1** only for a market whose user passes their own published-price file and location map (`prices`), over at
   least 24 hours: that market's document is marked `publishable: false`, `local_only: true`. A market whose terms
   rule a comparison out (MISO) refuses the files (`refuse_prices`).
5. **N1-N4** come from the network build's own report (`--network-checks`, else a `network-checks` folder or
   `network-checks.json` beside the case or in its asset: `default_network_checks`): they measure the network, which
   this command does not build. Without one they are "not measured". A report is read only when something ties it to
   this case (`read_network_checks`); one that ties to nothing, or names another case, is refused. Price files and
   the report are read and checked before anything is solved.

Every figure describes that copy, with the layers applied, not the injections the case ships with. A market the EIA
forms do not cover (IESO) gets G1, L1 and L2 "not measured" with the reason, and so can never be matched here
(`ceiling`). A case with no bus in the market's area is refused, never measured as if empty. Each document records
the command that measures it again (`reproduce`), its input files by name and sha256 (`inputs`), never a path.
"""
from __future__ import annotations

import datetime as dt
import json
import math
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd
from chatlmp.model.case import BUS_AREA, GEN_STATUS, PD, PMAX, Case

from . import checks as C
from .caseio import file_sha256, fingerprint, read_case
from .markets import area_codes, spec
from .schema import CHECKS, SCHEMA_VERSION, check, labels, meaning, not_measured, validate

NETWORK_CHECKS = ("N1", "N2", "N3", "N4")
SCOPES = ("market", "all")
G1_MEASURES = ("a unit counts as placed when any bus of the market lies within 25 km of its plant (a bus of the "
               "plant's grid voltage first, else any voltage): G1 measures that the fleet sits near the network, not "
               "which bus each unit is connected to")
N2_NOT_APPLICABLE = ("no official circuit-km figure is on hand, so N2 does not hold the label back: it counts toward "
                     "matched without being measured")
TIES_FIXED = ("the case is cut at every tie, each a fixed injection at the flow of the network it was cut from, so the "
              "market's net interchange is set by the cut, not solved: L2 is measured on that network (run verify on "
              "it, with this case as --ac-case for S2)")
SLICE_WITHOUT_CORE = ("a slice keeps the system it reduced as injections in its boundary buses' load, which replacing "
                      "the area's load would delete, and this one carries no record of them (meta.boundary): give the "
                      "network it was cut from (--core) to keep them, or measure that network")


def boundary_record(case: Case) -> np.ndarray | None:
    """A slice's own record of its boundary injections, per bus row (MW), from `meta.boundary` as the slice builder
    writes it (`bus`: external bus numbers, `mw`: the part of each one's PD that stands for the system outside the
    slice); None when the slice carries none. A record naming a bus the case lacks is a ValueError."""
    from chatlmp.model.case import BUS_I

    rec = case.meta.get("boundary")
    if not isinstance(rec, dict) or "bus" not in rec or "mw" not in rec:
        return None
    bus, mw = np.asarray(rec["bus"]).astype(int), np.asarray(rec["mw"], dtype=float)
    if bus.shape != mw.shape:
        raise ValueError("meta.boundary: 'bus' and 'mw' differ in length")
    row = {int(b): i for i, b in enumerate(case.bus[:, BUS_I].astype(int))}
    missing = [int(b) for b in bus if int(b) not in row]
    if missing:
        raise ValueError(f"meta.boundary names {len(missing)} bus(es) the case does not hold (first {missing[0]})")
    out = np.zeros(case.nb)
    np.add.at(out, [row[int(b)] for b in bus], mw)
    return out


@dataclass
class Inputs:
    """The public files a verification reads. Any of them may be None: the checks that need it are not measured."""

    eia860: Path | None = None
    eia861: Path | None = None
    eia930: list[Path] = field(default_factory=list)
    counties: Path | None = None
    cache: Path | None = None  # where parsed workbooks are kept between runs
    population: Path | None = None  # Census county population estimates (co-est<year>-alldata.csv); optional
    pudl: Path | None = None  # PUDL's FERC Form 1 transmission-line table (form1.TABLE); optional: line ratings by owner

    @classmethod
    def under(cls, data: Path) -> "Inputs":
        """The default places under a data folder: eia860/eia860*.zip, eia861/f861*.zip,
        market/raw/eia/EIA930_BALANCE_*.csv, census/*Gaz_counties*.zip and census/co-est*-alldata.csv (the newest of
        each by name)."""
        def last(pattern: str) -> Path | None:
            found = sorted(data.glob(pattern))
            return found[-1] if found else None

        return cls(eia860=last("eia860/eia860*.zip"), eia861=last("eia861/f861*.zip"),
                   eia930=sorted(data.glob("market/raw/eia/EIA930_BALANCE_*.csv")),
                   counties=last("census/*Gaz_counties*.zip"), cache=data / "markets" / "cache",
                   population=last("census/co-est*-alldata.csv"),
                   pudl=last("pudl/out_ferc1__yearly_transmission_lines_sched422.parquet"))

    def describe(self, used: set[str] | None = None) -> dict:
        """Each input file: its name, sha256 and licence (`LICENCES`). `used` limits it to the inputs the run read."""
        out = {}
        for name, p in (("eia860", self.eia860), ("eia861", self.eia861), ("counties", self.counties),
                        ("population", self.population), ("pudl_form1", self.pudl)):
            if p is not None and (used is None or name in used):
                out[name] = {"file": p.name, "sha256": file_sha256(p), **LICENCES[name], **eia_credit(name, [p])}
        if self.eia930 and (used is None or "eia930" in used):
            out["eia930"] = {"file": ", ".join(p.name for p in self.eia930),
                             "sha256": [file_sha256(p) for p in self.eia930], **LICENCES["eia930"],
                             **eia_credit("eia930", self.eia930)}
        return out


EIA_CITE = ("EIA's copyright and reuse page asks that its data be cited with the publication date of the release used: "
            "\"Source: U.S. Energy Information Administration (<publication date>)\"; the files do not carry that date, "
            "so give the date eia.gov shows for the release you downloaded")
EIA = {"licence": "public domain", "credit": "Source: U.S. Energy Information Administration", "cite": EIA_CITE}
CENSUS = {"licence": "public domain", "credit": "U.S. Census Bureau"}
CC_BY = "https://creativecommons.org/licenses/by/4.0/"
LICENCES = {
    "eia860": EIA, "eia861": EIA, "eia930": EIA, "counties": CENSUS, "population": CENSUS,
    "pudl_form1": {"licence": "CC-BY-4.0", "licence_url": CC_BY,
                   "credit": "FERC Form 1 data via the Public Utility Data Liberation project (PUDL), Catalyst "
                             f"Cooperative, licensed CC-BY-4.0 ({CC_BY})"},
}
_EIA_FORMS = {"eia860": ("Form EIA-860", r"eia860(\d{4})"), "eia861": ("Form EIA-861", r"f861(\d{4})"),
              "eia930": ("Form EIA-930", r"EIA930_BALANCE_(\d{4})_(Jan_Jun|Jul_Dec)")}


def eia_credit(name: str, paths) -> dict:
    """An EIA input's credit with its form and the data period its file names give (`data_period`), as EIA's page asks
    a citation to say which release it used; {} for an input that is not EIA's."""
    import re

    if name not in _EIA_FORMS:
        return {}
    form, pattern = _EIA_FORMS[name]
    periods = []
    for p in paths:
        m = re.search(pattern, Path(p).name, re.I)
        if m:
            periods.append(" ".join(g.replace("_", "-") for g in m.groups()))
    period = (periods[0] if len(periods) == 1 else f"{periods[0]} to {periods[-1]}") if periods else None
    return {"credit": f"Source: U.S. Energy Information Administration, {form}"
                      + (f", data for {period}" if period else ""), "data_period": period}


class MissingReader(RuntimeError):
    """An optional reader the input needs is not installed (`fix` says how to install it)."""

    def __init__(self, msg: str, fix: str):
        super().__init__(msg)
        self.fix = fix


def refuse_prices(market: str, prices, location_map) -> None:
    """A ValueError when price files are given for a market whose terms rule out a comparison (`MarketSpec.no_prices`):
    the files are never read."""
    s = spec(market)
    if s.no_prices and (prices or location_map):
        raise ValueError(f"{s.name}: no comparison with published prices is offered. {s.no_prices}")


@dataclass
class Layer:
    """One area's generation and load layer: what was measured and whether it went into the case."""

    label: str
    rows: np.ndarray  # the area's bus rows
    codes: tuple[str, ...]
    hours: list = field(default_factory=list)  # EIA-930 Hour per code
    placed: pd.DataFrame | None = None
    g1: dict | None = None
    weights: np.ndarray | None = None
    allocation: dict | None = None
    method: str = ""
    reasons: dict = field(default_factory=dict)  # check id -> why it was not measured
    applied: bool = False
    fleet: dict | None = None
    load: dict | None = None
    l1: dict | None = None

    @property
    def demand_mw(self) -> float | None:
        return float(sum(h.demand_mw for h in self.hours)) if self.hours else None

    @property
    def interchange_mw(self) -> float | None:
        vals = [h.interchange_mw for h in self.hours]
        return None if not vals or any(v is None for v in vals) else float(sum(vals))

    def summary(self) -> dict:
        g = self.g1 or {}
        return {"area": self.label, "codes": list(self.codes), "buses": int(len(self.rows)), "applied": self.applied,
                "g1_share": g.get("share"), "footprint_mw": g.get("footprint_mw"), "placed_mw": g.get("placed_mw"),
                "demand_mw": self.demand_mw, "interchange_mw": self.interchange_mw,
                "sales_mapped_share": (self.allocation or {}).get("sales_mapped_share"),
                "reasons": dict(self.reasons)}


def _iso(ts) -> str:
    return ts.strftime("%Y-%m-%dT%H:%MZ")


def _area_rows(case: Case, label: str) -> np.ndarray:
    nums = [k for k, v in case.area_names.items() if v == label]
    return np.flatnonzero(np.isin(case.bus[:, BUS_AREA].astype(int), nums))


NETWORK_CHECKS_NAMES = ("network-checks", "network-checks.json")  # what `default_network_checks` looks for


def default_network_checks(case_dir: str | Path) -> Path | None:
    """The network build's N1-N4 report that sits with a case: a `network-checks` folder (of `<market>.json`) or a
    `network-checks.json` in the case folder, then in each folder above it up to and including the asset's own (the
    first holding `asset.json`); with no asset above, the case folder and its parent only. None when there is none."""
    case_dir = Path(case_dir)
    up = [case_dir, *case_dir.parents]
    root = next((i for i, d in enumerate(up) if (d / "asset.json").is_file()), None)
    for d in up[: (root + 1) if root is not None else 2]:
        for name in NETWORK_CHECKS_NAMES:
            if (d / name).exists():
                return d / name
    return None


def report_case(raw: dict) -> tuple[str | None, str | None]:
    """(case id, fingerprint) a network-check report names, each None when it names none: top-level `case` (an id or
    `{"id", "fingerprint"}`) and `fingerprint`."""
    c = raw.get("case")
    cid = c.get("id") if isinstance(c, dict) else c if isinstance(c, str) else None
    fp = (c.get("fingerprint") if isinstance(c, dict) else None) or raw.get("fingerprint")
    return cid, fp


def _tie_by_npz(name: str, listed: dict, npz: dict[str, tuple[str, str]]) -> str:
    """How a report's `cases` (case id -> {"case_npz_sha256", "measured_here", ...}, the network build's own list) ties
    to this run, whose case files are `npz` (role -> (case id, case.npz sha256)): the first role whose checksum is a
    listed case measured here. A role other than the case measured ("core", "AC case") is in `npz` only once every bus
    of the one was matched in the other by name, coordinates and voltage (`cut.match_rows`, which refuses cases of
    different builds), so its checksum ties the report to the build the measured case comes from: a real tie, said so.
    A ValueError when no role ties: the report is another build's, or its checks were not measured on this build."""
    here = {str(v.get("case_npz_sha256")): k for k, v in listed.items() if isinstance(v, dict) and v.get("measured_here")}
    elsewhere = {str(v.get("case_npz_sha256")): k for k, v in listed.items() if isinstance(v, dict)
                 and not v.get("measured_here")}
    for role, (cid, sha) in npz.items():
        if sha in here:
            if role == "case":
                return f"case.npz checksum matches the report's {here[sha]}"
            measured = npz["case"][0]
            inside = (f"every bus of {cid} is a bus of the case measured ({measured})" if role == "AC case" else
                      f"every bus of the case measured ({measured}) is a bus of {cid}")
            return (f"case.npz checksum of the {role} this run used ({cid}) matches the report's {here[sha]}, and "
                    f"{inside}, matched by name, coordinates and voltage: the report's checks were measured on the "
                    "build the case measured comes from")
    if any(sha in elsewhere for _, sha in npz.values()):
        raise ValueError(f"{name}: its checks were not measured on this case's build (the case is listed with "
                         "measured_here false)")
    raise ValueError(f"{name} lists the cases of another build: no case.npz this run used ("
                     f"{', '.join(c for c, _ in npz.values())}) has a checksum it names; re-run the network checks on "
                     "this build")


def read_network_checks(path: str | Path, market: str | None = None, case_fingerprint: str | None = None,
                        case_ids: tuple[str, ...] = (), case_npz: dict[str, tuple[str, str]] | None = None
                        ) -> dict[str, dict]:
    """The network build's N1-N4 entries (`schema.check` shape) as written beside a built case: `{"checks": {...}}`
    for one market, or `{"markets": {<market>: {"checks": {...}}}}` for several (then `market` picks one), or a folder
    of `<market>.json` files (a market without one has none). A report of another market, of another case (an id not
    in `case_ids`) or of another build (a fingerprint other than `case_fingerprint`) is a ValueError. A report that
    lists its cases (`cases`: id -> `case_npz_sha256`, `measured_here`, as `network.checks` writes them) is tied
    through `case.npz`'s sha256, which packing leaves unchanged: `case_npz` maps each case file this run used (its
    role: "case", "core", "AC case") to (case id, sha256), and none matching is a ValueError. A report tied by neither
    a fingerprint nor a listed checksum is a ValueError too: nothing would say its checks describe this case. Each
    entry says how it is tied (`figures.case_tie`). Two readings are made explicit (`_explicit`): a pass that holds
    only because each miss has a written explanation (`figures.passes_on_explanations`) is marked as such in
    `by_construction`, and a block of figures reported beside a check and never judged keeps no per-row "judged"."""
    path = Path(path)
    if path.is_dir():
        path = path / f"{market}.json"
        if not path.is_file():
            return {}
    raw = json.loads(path.read_text())
    if not isinstance(raw, dict):
        raise ValueError(f"{path.name}: not a network-check report (an object with 'checks')")
    top_id, top_fp = report_case(raw)
    if "markets" in raw:
        if not isinstance(raw["markets"], dict):
            raise ValueError(f"{path.name}: 'markets' is not an object of market reports")
        raw = raw["markets"].get(market or "", {})
        if not raw:
            return {}
    elif market is not None and raw.get("market") not in (None, market):
        raise ValueError(f"{path.name} is the network-check report of {raw.get('market')!r}, not of {market!r}")
    rid, rfp = report_case(raw)
    rid, rfp = rid or top_id, rfp or top_fp
    if rid is not None and case_ids and rid not in case_ids:
        raise ValueError(f"{path.name} measures the case {rid!r}, not {' or '.join(map(repr, case_ids))}")
    if rfp is not None and case_fingerprint is not None and rfp != case_fingerprint:
        raise ValueError(f"{path.name} measures another build of the network (fingerprint {rfp[:12]}, this case "
                         f"{case_fingerprint[:12]}): re-run the network checks on this build")
    checks_ = raw.get("checks", raw)
    if not isinstance(checks_, dict) or not any(cid in checks_ for cid in NETWORK_CHECKS):
        raise ValueError(f"{path.name}: holds none of {', '.join(NETWORK_CHECKS)}: not a network-check report")
    tie = "fingerprint matches" if rfp is not None and case_fingerprint is not None else None
    listed = raw.get("cases")
    if tie is None and isinstance(listed, dict) and listed and case_npz:
        tie = _tie_by_npz(path.name, listed, case_npz)
    if tie is None:
        raise ValueError(f"{path.name} names no case fingerprint and lists no case.npz checksum this run can check, so "
                         "nothing ties its N1-N4 to this case: use the report the network checks wrote for this build "
                         "(python -m chatlmp_markets.network.checks), which lists its cases")
    out = {}
    for cid in NETWORK_CHECKS:
        if cid in checks_:
            e = checks_[cid]
            if not isinstance(e, dict) or "status" not in e:
                raise ValueError(f"{path.name}: {cid} has no status: not a network-check report")
            figs, marked = _explicit(e["status"], dict(e.get("figures") or {}))
            if cid == "N2" and market is not None:
                figs = _cited(figs, spec(market).area)
            out[cid] = check(cid, e["status"], e.get("value"), {**figs, "case_tie": tie},
                             e.get("reason", ""), e.get("source", Path(path).name),
                             by_construction=e.get("by_construction", "") or marked or
                             (N2_NOT_APPLICABLE if cid == "N2" and e["status"] == "not_applicable" else ""))
    return out


def _cited(figs: dict, area: str) -> dict:
    """N2's figures with every official row citing its publication (`document`, `edition`, `url`, and a
    `citation_note` where the copy records less), from the package's own table (`network.checks.cite`): a report
    written before rows carried their citation gets the same one."""
    rows = figs.get("rows")
    if not isinstance(rows, list):
        return figs
    from ..network.checks import cite

    return {**figs, "rows": [{**r, **cite(area, r.get("source", ""))} if isinstance(r, dict) and "document" not in r
                             else r for r in rows]}


REPORTED_BESIDE = "never judged"  # what a `<block>_note` says of the `<block>_*` figures it covers


def _explicit(status: str, figs: dict) -> tuple[dict, str]:
    """A network-check entry's figures with two readings made explicit, and its by-construction mark ("" for none).

    - A pass whose misses are all explained (`passes_on_explanations`: the explanations are notes written for the
      build, not measurements) holds by how the check is built, not by a measurement: it is marked, and
      `figures.by_construction` says so.
    - A block of figures another note says is reported beside the check and never judged (`west_note` over the
      `west_*` blocks, say) keeps no per-row `judged` (each row's `counts_under_class_rule` says whether the check's
      small-class rule would count it, were the block judged), and its `failing` list becomes `under_bar`: the block
      says one thing, that it is reported, not judged."""
    marked = ""
    poe = [str(p) for p in figs.get("passes_on_explanations") or []]
    if status == "pass" and poe:
        marked = (f"passes only on explanations written for the build, not on a measurement: {', '.join(poe)} "
                  f"{'is' if len(poe) == 1 else 'are'} missing and explained; without the explanations it would fail")
        figs["by_construction"] = True
    for key, note in list(figs.items()):
        if not (key.endswith("_note") and isinstance(note, str) and REPORTED_BESIDE in note):
            continue
        prefix = key[: -len("note")]
        for name in [k for k in figs if k.startswith(prefix) and k != key and isinstance(figs[k], dict)]:
            figs[name] = _reported_block(figs[name])
    return figs, marked


def _reported_block(block: dict) -> dict:
    out = {k: v for k, v in block.items() if k not in ("failing", "judged")}
    if "failing" in block:
        out["under_bar"] = block["failing"]
    if isinstance(block.get("classes"), list):
        out["classes"] = [{**{k: v for k, v in row.items() if k != "judged"},
                           "counts_under_class_rule": row["judged"]} if isinstance(row, dict) and "judged" in row
                          else row for row in block["classes"]]
    out["judged"] = False
    return out


def _hour(inputs: Inputs, hour, codes: list[str]):
    """The hour every area is measured at: the one asked for, else the latest 20:00 UTC the files hold for the first
    code (the first market's)."""
    from ..load import default_hour

    if hour is not None:
        h = pd.Timestamp(hour)
        return h.tz_localize("UTC") if h.tzinfo is None else h.tz_convert("UTC")
    for code in codes:
        try:
            return default_hour(inputs.eia930, code)
        except ValueError:
            continue
    return None


def _layers(case: Case, labels_: list[str], inputs: Inputs, when, reported: set[str], say,
            county_weights: str | None = None) -> list[Layer]:
    """Measure the generation and load layer of each area in `labels_` (nothing is applied yet)."""
    from chatlmp.model.case import BR_STATUS, RATE_A

    from ..fleet import footprint, g1, place_units, read_units
    from ..load import allocate, county_centroids, read_hour, read_sales, read_territories
    from ..load.allocate import county_population, incident_capacity, stations

    try:
        units = read_units(inputs.eia860, cache_dir=inputs.cache) if inputs.eia860 is not None else None
        sales = read_sales(inputs.eia861) if inputs.eia861 is not None else None
        terr = read_territories(inputs.eia861) if inputs.eia861 is not None else None
    except ImportError as e:  # the EIA workbooks are .xlsx: pandas reads them with openpyxl
        raise MissingReader(f"reading the EIA-860 and EIA-861 workbooks needs a package that is not installed ({e})",
                            "install openpyxl into the environment that runs chatlmp (uv pip install openpyxl)") from e
    counties = county_centroids(inputs.counties) if inputs.counties is not None else None
    population = county_population(inputs.population) if inputs.population is not None else None
    kv = case.bus[:, 9]
    station = stations(case.bus_names)
    rating = np.where(case.branch[:, BR_STATUS] > 0, case.branch[:, RATE_A], 0.0)
    capacity = incident_capacity(case.nb, case.f, case.t, rating)
    out = []
    for label in labels_:
        rows = _area_rows(case, label)
        L = Layer(label, rows, area_codes(label, reported))
        out.append(L)
        if not L.codes:
            why = (f"EIA-930 reports no balancing authority for the area {label!r}" if inputs.eia930 else
                   "no EIA-930 file given")
            L.reasons.update(G1=why, L1=why, L2=why)
            continue
        # G1
        if units is None:
            L.reasons["G1"] = "no EIA-860 file given"
        elif case.bus_lat is None or case.bus_lon is None:
            L.reasons["G1"] = "the case has no bus coordinates to place units by"
        else:
            fp = footprint(units, list(L.codes))
            if fp.empty:
                L.reasons["G1"] = f"EIA-860 lists no operable unit with balancing authority {', '.join(L.codes)}"
            else:
                L.placed = place_units(fp, case.bus_lat, case.bus_lon, kv, rows)
                L.g1 = g1(L.placed)
        # L1: the hour, then the allocation (each code's sales spread by its own demand)
        if when is None:
            L.reasons["L1"] = L.reasons["L2"] = "no EIA-930 hour"
            continue
        try:
            L.hours = [read_hour(inputs.eia930, c, when) for c in L.codes]
        except ValueError as e:
            L.hours = []
            L.reasons["L1"] = L.reasons["L2"] = f"EIA-930: {e}"
            continue
        if sales is None or counties is None:
            L.reasons["L1"] = "the EIA-861 file or the Census county gazetteer is missing"
            continue
        w = np.zeros(case.nb)
        reports, methods = [], []
        total = sum(max(h.demand_mw, 0.0) for h in L.hours)
        for c, h in zip(L.codes, L.hours):
            a = allocate(sales, terr, counties, c, case.bus_lat, case.bus_lon, kv, rows, station=station,
                         sites=case.bus_sub, capacity=capacity, demand_mw=max(h.demand_mw, 0.0),
                         population=population, county_weights=county_weights)
            share = (max(h.demand_mw, 0.0) / total) if total > 0 else 1.0 / len(L.codes)
            w += share * a.weights
            reports.append(a.report)
            methods.append(a.method)
        L.weights = w / w.sum() if w.sum() > 0 else w
        L.allocation = reports[0] if len(reports) == 1 else _merge_reports(reports)
        L.method = methods[0] if len(set(methods)) == 1 else "; ".join(dict.fromkeys(methods))
    say(f"layers measured for {len(out)} area(s)")
    return out


def _merge_reports(reports: list[dict]) -> dict:
    sales = sum(r.get("sales_mwh") or 0.0 for r in reports)
    mapped = sum(r.get("sales_mapped_mwh") or 0.0 for r in reports)
    return {"codes": [r.get("ba") for r in reports], "sales_mwh": sales, "sales_mapped_mwh": mapped,
            "sales_mapped_share": mapped / sales if sales > 0 else None,
            "buses_with_load": max((r.get("buses_with_load") or 0) for r in reports), "parts": reports}


def _apply(case: Case, layers: list[Layer], boundary: np.ndarray | None = None) -> Case:
    """Put each layer that has both units and demand into the case, area by area. `boundary` (a slice's per-bus
    boundary injection, `cut.boundary_injections`) is added back to each replaced bus's load, so a slice keeps the
    equivalents of the system it reduced; L1 is measured on the load part alone."""
    from ..fleet import apply_fleet
    from ..load import apply_load, l1

    for L in layers:
        if L.placed is None or L.weights is None or not L.hours or not L.weights.sum() > 0:
            if L.codes and not L.reasons:
                L.reasons["L1"] = "the area's units or its load could not be built"
            continue
        nums = sorted({int(a) for a in case.bus[L.rows, BUS_AREA]})
        fuel_out: dict[str, float] = {}
        for h in L.hours:
            for f, v in h.by_fuel.items():
                fuel_out[f] = fuel_out.get(f, 0.0) + float(v)
        case, L.fleet = apply_fleet(case, L.placed, nums, output_mw=fuel_out)
        case, L.load = apply_load(case, L.weights, L.demand_mw, nums)
        L.applied = True
        model_mw = float(case.bus[L.rows, PD].sum())
        L.l1 = l1(model_mw, L.demand_mw, _Alloc(L.method, L.allocation or {}))
        L.l1.update(allocation=L.allocation, hour=_iso(L.hours[0].utc),
                    eia930_file=", ".join(sorted({h.source for h in L.hours})), adjusted=all(h.adjusted for h in L.hours))
        if boundary is not None:
            kept = boundary[L.rows]
            case.bus[L.rows, PD] += kept
            L.load = {**L.load, "boundary_kept_mw": round(float(kept.sum()), 3),
                      "boundary_buses": int(np.count_nonzero(np.abs(kept) > 1e-6))}
    return case


@dataclass
class _Alloc:  # the shape load.l1 reads
    method: str
    report: dict


def _g1_entry(L: Layer, inputs: Inputs) -> dict:
    if L.g1 is None:
        return not_measured("G1", L.reasons.get("G1", "not built"))
    g = {**L.g1, "what_it_measures": G1_MEASURES}
    return check("G1", "pass" if g["pass"] else "fail", g["share"], g,
                 reason="" if g["pass"] else _g1_reason(g), source=inputs.eia860.name if inputs.eia860 else "")


def _l1_entry(L: Layer) -> dict:
    if L.l1 is None:
        return not_measured("L1", L.reasons.get("L1", "the load layer was not applied"))
    r = L.l1
    if r["pass"] is None:
        return check("L1", "not_measured", figures=r, reason="EIA-930 gives no demand for the hour")
    return check("L1", "pass" if r["pass"] else "fail", r["ratio"], r,
                 reason="" if r["pass"] else f"the area's load is {r['ratio']} of EIA-930 demand",
                 source=r.get("eia930_file", ""),
                 by_construction="the area's load is set to EIA-930's demand for the hour, so the total matches by "
                                 "construction; the figure that can fail is how much of EIA-861's sales the "
                                 "allocation placed (sales_mapped_share)")


def _g1_reason(g: dict) -> str:
    bad = [f"{f} {v['share']:.2f}" for f, v in g["by_fuel"].items() if v["pass"] is False]
    head = f"{g['share']:.3f} of {g['footprint_mw']:,.0f} MW placed" if g["share"] is not None else "nothing to place"
    return head + (f"; fuels under {g['fuel_bar']}: {', '.join(bad)}" if bad else "")


def _s2_on_ac_case(case: Case, opf, ac_dir: Path, area_label: str, network_s2: dict) -> dict:
    """S2 on the market's AC case rebuilt at this run's injections (`cut.cut_at_ties`): the AC case's buses cut out of
    the solved network, its ties held at their DC-OPF flows, its units at their DC-OPF dispatch."""
    from chatlmp.model.case import PG

    from .cut import cut_at_ties, keep_mask

    ac = read_case(ac_dir)
    keep = keep_mask(case, ac)
    cut, summary = cut_at_ties(case, keep, opf.pg, opf.pf, case_id=ac.id)
    entry, result = C.s2_at(cut, cut.gen[:, PG], opf.theta[keep])
    if entry["status"] != "pass":  # the shared synthetic reactive compensation, reported as its own status
        entry, result = C.s2_with_compensation(cut, cut.gen[:, PG], opf.theta[keep], entry)
    entry = C.with_area(entry, cut, result, _area_rows(cut, area_label))
    entry["figures"].update(case=ac.id, ac_case_buses=int(ac.nb), ac_case_branches=int(ac.nl), cut=summary,
                            network_ac={k: network_s2["figures"].get(k) for k in ("converged", "iterations")})
    _to_network_rows(entry["figures"], np.flatnonzero(keep))
    return entry


def _to_network_rows(figs: dict, rows: np.ndarray) -> None:
    """Bus rows in S2's figures counted in the rebuilt AC case (never saved) become rows of the case verify measured,
    so a row in the document finds its bus there."""
    def to(i):
        return int(rows[int(i)]) if i is not None and 0 <= int(i) < len(rows) else i

    for part in (figs, figs.get("without_compensation") or {}, figs.get("with_synthetic_compensation") or {}):
        lm = part.get("last_mismatch")
        if isinstance(lm, dict) and lm.get("bus") is not None:
            part["last_mismatch"] = {**lm, "bus": to(lm["bus"])}  # a new dict: the parts may share one
    comp = figs.get("compensation") or {}
    comp["largest"] = [[to(r[0]), *r[1:]] for r in comp.get("largest", [])]
    comp["moved"] = [{**m, "bus": to(m.get("bus")), "to": to(m.get("to"))} for m in comp.get("moved", [])]


def _read_price_files(specs, prices: dict | None, location_maps: dict | None) -> dict:
    """market -> (published prices, location map) for each market given both files, read (and refused when malformed)
    before anything is solved."""
    from .prices import read_location_map, read_published

    out = {}
    for s in specs:
        p, m = (prices or {}).get(s.id), (location_maps or {}).get(s.id)
        if p is not None and m is not None and not s.no_prices:
            out[s.id] = (read_published(p), read_location_map(m))
    return out


def _match_ac_cases(case: Case, specs, ac_cases: dict | None, is_slice: bool) -> dict[str, tuple[str, str]]:
    """market -> (AC case id, its case.npz sha256) for each AC case whose every bus is a bus of `case` (`cut.match_rows`:
    the two come from one build), read before anything is solved. On a whole network an AC case that does not match
    is a ValueError (S2 could not be cut from it); on a slice, where S2 is not run on it, it is only left out of the
    ties."""
    from .cut import match_rows

    out = {}
    for s in specs:
        ac_dir = (ac_cases or {}).get(s.id)
        if ac_dir is None:
            continue
        ac = read_case(ac_dir)
        try:
            match_rows(case, ac)
        except ValueError as e:
            if not is_slice:
                raise ValueError(f"the AC case for {s.id} ({ac.id}): {e}") from None
            continue
        out[s.id] = (str(ac.id), file_sha256(Path(ac_dir) / "case.npz"))
    return out


NETWORK_CHECKS_LICENCE = {"licence": "ODbL-1.0", "credit": "the network build's N1-N4 checks (chatlmp_markets.network."
                          "checks), from OpenStreetMap data (© OpenStreetMap contributors) and EIA-930's pairs"}


def _network_reports(network_checks, case_dir: Path, specs, fp: str, case_ids: tuple, case_npz: dict,
                     ac_ties: dict) -> tuple[dict, dict]:
    """(market -> its N1-N4 entries, what was used: `files` market -> the inputs entry of its report, `reasons` market
    -> why it has none). A report given (`network_checks`) that does not tie to this case is a ValueError. Without one,
    each market's report is looked for with the case (`default_network_checks`), else where the release layout puts
    it (`release.layout.network_checks_file`: the east or west asset's `network-checks/<market>.json`); a report
    found that way and not tying to the case is left out, with the reason."""
    given = network_checks is not None
    beside = None if given else default_network_checks(case_dir)
    used: dict = {"files": {}, "reasons": {}}
    out = {}
    for s in specs:
        path = Path(network_checks) if given else beside or _layout_checks(s.id)
        if path is None:
            continue
        npz = dict(case_npz)
        if s.id in ac_ties:
            npz["AC case"] = ac_ties[s.id]
        try:
            out[s.id] = read_network_checks(path, s.id, fp, case_ids, npz)
        except (ValueError, OSError) as e:
            if given:
                raise
            used["reasons"][s.id] = (f"the network-check report found with the case ({path.name}) does not tie to it, "
                                     f"so it was not used: {e}")
            continue
        f = path / f"{s.id}.json" if path.is_dir() else path
        if out[s.id]:
            used["files"][s.id] = {"file": f.name, "sha256": file_sha256(f), **NETWORK_CHECKS_LICENCE,
                                   "found": "given (--network-checks)" if given else "found with the case"}
        else:
            used["reasons"][s.id] = f"the network-check report ({path.name}) holds none for {s.id}"
    return out, used


def _layout_checks(market: str) -> Path | None:
    """Where the release layout puts the market's N1-N4 report, when an unpacked asset holds it."""
    try:
        from chatlmp_markets.release.layout import network_checks_file
    except ImportError:  # an older release module without it
        return None
    return network_checks_file(market)


def _reproduce(s, case: Case, case_dir: Path, scope: str, hour: str | None, described: dict, ac_tie, net_file,
               core, prices, price_map, county_weights, markets: list[str]) -> dict:
    """The command that measures this document again, as `chatlmp markets verify` takes it: folders as placeholders
    (`folders` says what each is), input files by the names the run read (their sha256 under `inputs`), never a path."""
    cmd = ["chatlmp markets verify", "--market", s.id, "--case", "<case>"]
    folders = {"<case>": (f"the folder of the case measured ({case.id}, folder {case_dir.name}): its content must hash to "
                          f"case.fingerprint. Left out, verify measures {s.network} from the release layout, with "
                          f"{s.id}-ac-osm as the AC case")}
    if core is not None:
        cmd += ["--core", "<core>"]
        folders["<core>"] = "the network the slice was cut from"
    if ac_tie is not None:
        cmd += ["--ac-case", "<ac-case>"]
        folders["<ac-case>"] = f"the market's physical-branch case ({ac_tie[0]}), whose case.npz has sha256 {ac_tie[1]}"
    if net_file is not None:
        cmd += ["--network-checks", "<network-checks>"]
        folders["<network-checks>"] = (f"the network build's N1-N4 report, a folder holding {net_file['file']} (or "
                                       "that file): inputs.network_checks gives its sha256")
    cmd += ["--scope", scope]
    if hour:
        cmd += ["--hour", hour]
    for key in ("eia860", "eia861"):
        if key in described:
            cmd += [f"--{key}", described[key]["file"]]
    if "eia930" in described:
        for name in str(described["eia930"]["file"]).split(", "):
            cmd += ["--eia930", name]
    for key, flag in (("counties", "--counties"), ("population", "--population"), ("pudl_form1", "--pudl")):
        if key in described:
            cmd += [flag, described[key]["file"]]
    if county_weights:
        cmd += ["--county-weights", county_weights]
    if prices is not None or price_map is not None:
        cmd += ["--prices", "<your prices>", "--price-map", "<your location map>"]
        folders["<your prices>"] = "your own downloaded published prices (P1, local only: never shipped)"
        folders["<your location map>"] = "your own map from each published location to model buses"
    return {"command": " ".join(cmd), "folders": folders,
            "inputs": "each file as downloaded, by the name it was read under; its sha256 is under inputs",
            "one_solve": (f"this run measured {', '.join(markets)} from one solve of the network; the command for one "
                          "market solves the same network at the same injections, so it gives the same figures")}


def verify_many(markets: list[str], case_dir: str | Path, inputs: Inputs, hour=None, scope: str | None = None,
                network_checks: str | Path | None = None, prices: dict | None = None,
                location_maps: dict | None = None, ac_cases: dict | None = None, county_weights: str | None = None,
                core: str | Path | None = None, progress=None) -> tuple[dict[str, dict], dict]:
    """The verification documents of several markets of one network, from one solve. Returns ({market: document},
    the run's summary: scope, hour, and each area's layer). `ac_cases` (market -> folder of its physical-branch case,
    built from the same network) moves that market's S2 onto that case, rebuilt at this run's injections; without one,
    S2 is the whole network's AC solve. On a slice (a case whose outside system is reduced to boundary equivalents),
    the layers replace the market area's own load and units only, keeping each bus's boundary injection: computed from
    `core`, the network the slice was cut from, else read from the slice's own record (`meta.boundary`,
    `boundary_record`). With neither, the slice is measured as shipped (no layer applied), and L1 and L2 are not
    measured. A network-check report (`network_checks`, else `default_network_checks`) is tied to this run by its
    fingerprint or its listed cases' `case.npz` checksums (`read_network_checks`); a report given that does not tie
    is refused, one found by default and not tying is left out with the reason. Price files and the report are read
    and checked before anything is solved."""
    say = progress or (lambda msg: None)
    specs = [spec(m) for m in markets]
    for s in specs:  # refused before anything is read
        refuse_prices(s.id, (prices or {}).get(s.id), (location_maps or {}).get(s.id))
    inter = [Path(p).name for p in inputs.eia930 if "INTERCHANGE" in Path(p).name.upper()]
    if inter:
        raise ValueError(f"{', '.join(inter)}: an EIA-930 INTERCHANGE file holds the flows between pairs of balancing "
                         "authorities; verify reads the six-month BALANCE files (EIA930_BALANCE_<year>_Jan_Jun.csv or "
                         "_Jul_Dec.csv), which hold each one's demand, generation and net interchange")
    case_dir = Path(case_dir)
    case = read_case(case_dir)
    for s in specs:
        if not len(_area_rows(case, s.area)):
            present = sorted({v for v in case.area_names.values() if len(_area_rows(case, v))})
            raise ValueError(f"the case {case.id!r} has no bus in {s.name}'s area {s.area!r} (its areas: "
                             f"{', '.join(present) or 'none'}): measure {s.id} on the {s.network} network"
                             + (f"; verify covers {s.covers}" if s.covers else ""))
    is_slice = bool(case.meta.get("slice"))
    sl = case.meta.get("slice") if isinstance(case.meta.get("slice"), dict) else {}
    ties_fixed = is_slice and bool(sl.get("inject")) and not sl.get("ring")  # a `-ac` case: every tie a fixed injection
    scope = scope or ("market" if is_slice else "all")
    if scope not in SCOPES:
        raise ValueError(f"scope {scope!r}: one of {', '.join(SCOPES)}")
    boundary, apply_layers, case_ids, boundary_from = None, True, (case.id,), ""
    case_npz = {"case": (case.id, file_sha256(case_dir / "case.npz"))}
    if is_slice:
        if scope == "all":
            raise ValueError("--scope all replaces every area's load, and outside the market a slice's areas are "
                             "partly boundary equivalents of the network it was cut from: measure that network, or "
                             "use --scope market")
        if core is not None:
            from .cut import boundary_injections

            core_case = read_case(core)
            boundary = boundary_injections(core_case, case)
            case_ids += (core_case.id,)
            case_npz["core"] = (core_case.id, file_sha256(Path(core) / "case.npz"))
            boundary_from = "kept, computed from the network it was cut from (--core)"
            del core_case
        elif (boundary := boundary_record(case)) is not None:
            boundary_from = "kept, from the slice's own record (meta.boundary)"
        else:
            apply_layers = False
    fp = fingerprint(case_dir)
    # everything a run reads besides the EIA files is read and checked here, before the solve
    published = _read_price_files(specs, prices, location_maps)
    ac_ties = _match_ac_cases(case, specs, ac_cases, is_slice)
    net_by, net_used = _network_reports(network_checks, case_dir, specs, fp, case_ids, case_npz, ac_ties)
    from ..load import reported_bas

    reported = reported_bas(inputs.eia930) if inputs.eia930 else set()
    labels_ = ([s.area for s in specs if s.ba is not None] if scope == "market" else
               [v for k, v in sorted(case.area_names.items()) if len(_area_rows(case, v))])
    labels_ = list(dict.fromkeys(labels_))
    when = _hour(inputs, hour, [s.ba for s in specs if s.ba] + [c for v in labels_ for c in area_codes(v, reported)]) \
        if inputs.eia930 else None
    say(f"{case.id}: measuring the layers of {len(labels_)} area(s), scope {scope}, hour "
        f"{_iso(when) if when is not None else 'none'}")
    ratings = None
    if (inputs.pudl is not None and inputs.eia861 is not None and inputs.counties is not None and reported
            and case.bus_lat is not None):
        # line ratings by owner from FERC Form 1 first: the load spread within a county follows the ratings. Without
        # EIA-930 nothing says which areas are US ones, so no line takes a Form 1 rating.
        from ..form1 import rate_case
        from ..load import county_centroids, read_sales, read_territories
        from ..load.allocate import county_population

        say(f"{case.id}: line ratings by FERC Form 1 owner")
        # only lines in areas EIA-930 reports (US balancing authorities) take a US utility's Form 1 rating
        us_areas = {v for v in case.area_names.values() if area_codes(v, reported)}
        try:
            case, ratings = rate_case(case, inputs.pudl, read_sales(inputs.eia861), read_territories(inputs.eia861),
                                      county_centroids(inputs.counties),
                                      county_population(inputs.population) if inputs.population is not None else None,
                                      us_areas=us_areas)
        except ImportError as e:  # PUDL's table is parquet (pyarrow), EIA-861 a workbook (openpyxl)
            raise MissingReader(f"reading PUDL's Form 1 table or the EIA-861 workbook needs a package that is not "
                                f"installed ({e})", "install pyarrow and openpyxl into the environment that runs chatlmp, "
                                "or leave out --pudl") from e
    layers = _layers(case, labels_, inputs, when, reported, say, county_weights) if labels_ else []
    by_label = {L.label: L for L in layers}
    if apply_layers:
        case = _apply(case, layers, boundary)
    else:
        for L in layers:
            L.reasons["L1"] = L.reasons["L2"] = SLICE_WITHOUT_CORE
    applied = [L for L in layers if L.applied]
    if not applied:
        from chatlmp.model.costs import studio_gencost

        case.gencost = studio_gencost(case)  # S3 is on fuel-based costs either way
    kept = sorted(set(v for k, v in case.area_names.items() if len(_area_rows(case, v))) -
                  {L.label for L in applied})
    kept_rows = np.flatnonzero(np.isin(case.bus[:, BUS_AREA].astype(int),
                                       [k for k, v in case.area_names.items() if v in kept]))
    kept_gen = np.isin(case.gen_bus, kept_rows) & (case.gen[:, GEN_STATUS] > 0)
    summary = {"case": case.id, "scope": scope, "hour": _iso(when) if when is not None else None,
               "areas": [L.summary() for L in layers], "areas_kept": kept,
               "kept_load_mw": round(float(case.bus[kept_rows, PD].sum()), 3),
               "kept_pmax_mw": round(float(case.gen[kept_gen, PMAX].sum()), 3),
               "applied_demand_mw": round(float(sum(L.demand_mw or 0.0 for L in applied)), 3)}
    if ratings is not None:
        summary["ratings"] = ratings

    say(f"{case.id}: S3 DC-OPF")
    s3, opf = C.s3(case)
    say(f"{case.id}: S1 DC power flow at the DC-OPF's dispatch")
    s1, angles = C.s1_angles(case, opf)
    say(f"{case.id}: S2 AC power flow")
    s2, ac = C.s2(case, opf)
    summary.update(S1=s1["status"], S2=s2["status"], S3=s3["status"],
                   solve_seconds={"S1": s1["figures"].get("seconds"), "S3": s3["figures"].get("seconds"),
                                  "S2": s2["figures"].get("seconds")})

    built = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    described = inputs.describe()
    if ratings is None:
        described.pop("pudl_form1", None)  # given but not applied: not an input of this run
    docs = {}
    for s in specs:
        area = _area_rows(case, s.area)
        L = by_label.get(s.area)
        out: dict = {}
        if s.ba is None:
            for cid in ("G1", "L1", "L2"):
                out[cid] = not_measured(cid, s.no_eia)
        elif L is None:
            for cid in ("G1", "L1", "L2"):
                out[cid] = not_measured(cid, "the layer was not built for this area")
        else:
            out["G1"] = _g1_entry(L, inputs)
            out["L1"] = _l1_entry(L)
            if ties_fixed:
                out["L2"] = not_measured("L2", TIES_FIXED)
            elif not L.applied:
                out["L2"] = not_measured("L2", L.reasons.get("L2") or L.reasons.get("L1") or
                                         "the area's generation and load were not replaced, so its interchange is "
                                         "the network's own")
            else:
                out["L2"] = C.l2(case, opf, area, L.interchange_mw, _iso(L.hours[0].utc), L.l1.get("eia930_file", ""),
                                 boundary, demand_mw=L.demand_mw)
        out["S1"] = C.with_area(s1, case, angles, area)
        out["S3"] = C.with_area(s3, case, opf, area)
        ac_dir = (ac_cases or {}).get(s.id)
        if ac_dir is not None and is_slice:
            out["S2"] = not_measured("S2", "the physical-branch case is cut from the whole network, not from this "
                                           "slice: run verify on that network (--case) with --ac-case")
        elif ac_dir is not None and opf is not None:
            say(f"{s.id}: S2 on its AC case")
            out["S2"] = _s2_on_ac_case(case, opf, Path(ac_dir), s.area, s2)
            per_bus = out["S2"].pop("per_bus", None)
            if per_bus:
                summary.setdefault("synthetic_shunts", {})[s.id] = per_bus
        elif ac_dir is not None:
            out["S2"] = not_measured("S2", "the DC-OPF (S3) did not solve, so the AC case has no dispatch")
        else:
            out["S2"] = C.with_area(s2, case, ac, area)
        p, m = (prices or {}).get(s.id), (location_maps or {}).get(s.id)
        local = (p is not None or m is not None) and not s.no_prices
        if s.no_prices:
            out["P1"] = not_measured("P1", s.no_prices)
        elif local:
            if p is None or m is None:
                out["P1"] = not_measured("P1", "P1 needs both the published-price file and the location map")
            elif opf is None:
                out["P1"] = not_measured("P1", "the DC-OPF (S3) did not solve, so there are no model prices")
            else:
                from .prices import p1

                pub, pmap = published[s.id]
                out["P1"] = p1(case, [(summary["hour"], opf.lmp, opf.lam)], pub, pmap, source=Path(p).name)
        else:
            out["P1"] = not_measured("P1", "runs only on the user's machine from their own downloaded price files "
                                           "(--prices and --price-map), over at least 24 hours; this command solves "
                                           "one hour per run, so P1 cannot pass yet and no case can be verified")
        publishable = not local
        net = net_by.get(s.id) or {}
        why_not = (net_used["reasons"].get(s.id) or
                   "no network-check report was given (--network-checks) or found with the case")
        for cid in NETWORK_CHECKS:
            out[cid] = net.get(cid) or not_measured(cid, f"measured by the network build: {why_not}")
        checks_ = {cid: out[cid] for cid in CHECKS}
        own_load = "its placeholder load" if not is_slice else "its own load (placeholders and boundary equivalents)"
        kept_text = (f"{', '.join(kept)} keep the network's own injections (OpenStreetMap's plants, "
                     f"{summary['kept_pmax_mw']:,.0f} MW in service, and {own_load}, "
                     f"{summary['kept_load_mw']:,.0f} MW), re-costed on fuel." if kept else
                     "no area keeps the network's own injections.")
        caveats = [
            "Measured on the case in the folder named under case: re-measure whenever the network is rebuilt.",
            "Every figure describes a copy of that case with the layers below applied, not the injections the case "
            "ships with.",
            "Network reconstructed from OpenStreetMap: typical impedances by voltage class (line ratings as below), "
            "not the operator's model.",
            (f"Generation (EIA-860) and load (EIA-930 for {summary['hour']}, {summary['applied_demand_mw']:,.0f} MW) "
             f"replaced in {', '.join(x.label for x in applied) or 'no area'} (scope {scope}); " + kept_text),
        ]
        if s.ba is None:
            caveats.append(f"{s.area}: no public generator or load layer, so its own injections are the network's.")
        if applied:
            caveats.append("Load reactive power in the replaced areas: power factor 0.95 lagging (QD = PD x "
                           "tan(acos 0.95)), the shared load layer's rule; S2's synthetic compensation, where it runs, "
                           "states its own.")
        if s.covers:
            caveats.append(f"Scope: {s.covers}.")
        beside = [cid for cid in NETWORK_CHECKS if any(k.endswith("_note") and REPORTED_BESIDE in str(v) for k, v in
                                                        (net.get(cid, {}).get("figures") or {}).items())]
        if beside:
            caveats.append(f"{', '.join(beside)} also report figures of another footprint beside the market's own "
                           "(each block's note says which), marked judged: false: they never change the status.")
        if not angles.judged.all():
            caveats.append(f"S1's angle rule leaves out the slice's {int(np.sum(~angles.judged)):,} equivalent "
                           "branches, each a stand-in for an eliminated part of the network, not a branch: their "
                           "angles are reported, not judged.")
        if not is_slice:
            caveats.append("S1, S2 (without an AC case) and S3 solve the whole network once: their status and top "
                           "figures are the whole interconnection's, shared by every market measured on it; "
                           "`market_area` in each gives the market's own part.")
        caveats.append(f"G1: {G1_MEASURES}.")
        if ratings is not None:
            share = ratings["by_area"].get(s.area)
            caveats.append(f"Line ratings (FERC Form 1 via PUDL, CC-BY-4.0, {CC_BY}): {ratings['method']}; "
                           f"{share if share is not None else 0:.0%} of {s.area}'s line km rated from Form 1 "
                           f"({ratings['form1_km_share']:.0%} across the network).")
        else:
            caveats.append("Line ratings: typical values by voltage class (OpenStreetMap carries none).")
        if ac_dir is not None:
            caveats.append("S2 ran on the market's AC case rebuilt at these injections: its ties held at their DC-OPF "
                           "flows (no reactive power across them), its units at their DC-OPF dispatch.")
        doc_inputs = dict(described)
        net_file = net_used["files"].get(s.id)
        if net_file is not None:
            doc_inputs["network_checks"] = net_file
        doc = {
            "schema_version": SCHEMA_VERSION, "market": s.id, "name": s.name, "built": built,
            "case": {"id": case.id, "folder": case_dir.name, "fingerprint": fp,
                     "kind": "slice" if is_slice else "network",
                     "boundary": (boundary_from if boundary is not None else
                                  "not replaced: no layer applied" if is_slice else "none (a whole network)"),
                     "buses": int(case.nb),
                     "branches": int(case.nl), "generators": int(case.ng), "area": s.area, "area_buses": int(len(area))},
            # the hour every injection the solve used is for: a market with no layer of its own (IESO) is still
            # solved at the other areas' injections for that hour
            "hour": summary["hour"] if applied else None,
            "inputs": doc_inputs,
            "injections": {"scope": scope, "areas_applied": [x.label for x in applied], "areas_kept": kept,
                           "applied_demand_mw": summary["applied_demand_mw"],
                           "kept_load_mw": summary["kept_load_mw"], "kept_pmax_mw": summary["kept_pmax_mw"],
                           "kept_note": (("the kept areas' load is the network's placeholder (a share of its plants' "
                                          "capacity), not a measured demand" if not is_slice else
                                          "the kept areas' load is the slice's own: placeholders and the boundary "
                                          "equivalents") + "; kept_pmax_mw is their in-service units' Pmax"),
                           "fleet": L.fleet if L is not None else None, "load": L.load if L is not None else None},
            "ratings": ({"method": ratings["method"], "source": ratings["source"],
                         "form1_km_share_network": ratings["form1_km_share"],
                         "form1_km_share_market": ratings["by_area"].get(s.area, 0.0),
                         "outside_us_areas_km_share": ratings.get("outside_us_areas_km_share"),
                         "outside_us_areas": ratings.get("outside_us_areas"),
                         "owners_with_ratings": ratings["owners_with_ratings"],
                         "min_report_year": ratings.get("min_report_year"),
                         "report_years": ratings.get("report_years")} if ratings is not None else
                        {"method": "typical values by voltage class", "form1_km_share_market": 0.0}),
            "checks": checks_, "labels": labels(checks_, not s.no_prices), "label_meaning": meaning(s.iso or s.name),
            "price_comparison": not s.no_prices,
            "notice": (f"Approximate public reconstruction of the {s.iso or s.name} transmission network "
                       "(OpenStreetMap, ODbL; EIA and the U.S. Census Bureau, public domain"
                       + (f"; FERC Form 1 line ratings via PUDL, CC-BY-4.0, {CC_BY}" if ratings is not None else "")
                       + "). Not "
                       f"{s.iso or s.name}'s model, not endorsed by it, and not for operational, planning, investment "
                       "or trading decisions."),
            "publishable": publishable, "local_only": not publishable, "caveats": caveats,
            "reproduce": _reproduce(s, case, case_dir, scope, summary["hour"], described, ac_ties.get(s.id), net_file,
                                    core, p, m, county_weights, [x.id for x in specs]),
        }
        if s.no_eia:  # a permanent block, said once beside the label
            doc["ceiling"] = f"{s.name} cannot be matched by this verifier: {s.no_eia}."
        elif s.no_prices:
            doc["ceiling"] = f"At most \"matched, not price-verified\": {s.no_prices}."
        problems = validate(doc)
        if problems:
            raise RuntimeError(f"{s.id}: the verification document is malformed: " + "; ".join(problems))
        doc["summary"] = summary_line(doc)
        doc["headline"] = headline_line(doc)
        docs[s.id] = doc
    return docs, summary


def verify(market: str, case_dir: str | Path, inputs: Inputs, hour=None, prices: str | Path | None = None,
           location_map: str | Path | None = None, network_checks: str | Path | None = None, progress=None,
           scope: str | None = None, ac_case: str | Path | None = None, core: str | Path | None = None) -> dict:
    """The verification document for one market's case in `case_dir` (not written: `write` does that)."""
    m = spec(market).id
    docs, _ = verify_many([m], case_dir, inputs, hour=hour, scope=scope, network_checks=network_checks,
                          prices={m: prices} if prices is not None else None,
                          location_maps={m: location_map} if location_map is not None else None,
                          ac_cases={m: ac_case} if ac_case is not None else None, core=core, progress=progress)
    return docs[m]


def write(doc: dict, path: str | Path) -> Path:
    """Write the document atomically through the markets' hooked primitive (`_atomic.write_atomic`, test-hook point
    `markets.replace.<file name>`): a reader sees the old file or the new one, never a torn one."""
    from .._atomic import write_atomic

    path = Path(path)
    text = json.dumps(clean(doc), indent=1, allow_nan=False) + "\n"
    write_atomic(path, lambda t: t.write_text(text))
    return path


def clean(o):
    """The document as plain JSON values: numpy scalars and arrays converted, NaN and infinities as null."""
    if isinstance(o, dict):
        return {str(k): clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [clean(v) for v in o]
    if isinstance(o, np.ndarray):
        return [clean(v) for v in o.tolist()]
    if isinstance(o, (bool, np.bool_)):
        return bool(o)
    if isinstance(o, (int, np.integer)):
        return int(o)
    if isinstance(o, (float, np.floating)):
        return float(o) if math.isfinite(float(o)) else None
    if o is None or isinstance(o, str):
        return o
    return str(o)


def summary_line(doc: dict) -> str:
    """The line a market's provider quotes in its notice and case lists: the label, what blocks it, and what the label
    means and does not mean (printed beside every label)."""
    lab = doc["labels"]
    head = lab["label"] + (f" (blocking: {', '.join(lab['blocking'])})" if lab["blocking"] else "")
    if lab.get("counted_unmeasured"):
        head += f"; counted without a figure: {', '.join(lab['counted_unmeasured'])}"
    if doc.get("ceiling"):
        head += f". {doc['ceiling'].rstrip('.')}"
    return f"{head}. {doc['label_meaning']}" if doc.get("label_meaning") else head


def headline_line(doc: dict) -> str:
    """One line with every check's figure, or that it was not measured, in the checks' order, after the label: for
    pages and reports that quote the measurement."""
    c = doc["checks"]

    def st(cid):
        return c[cid]["status"]

    def v(cid, fmt="{:.3f}"):
        x = c[cid].get("value")
        return "-" if x is None else fmt.format(x)

    bits = [doc["labels"]["label"]]
    if st("N1") != "not_measured":
        unit = str(c["N1"]["figures"].get("measure") or "circuit_km").replace("_", "-")
        bits.append(f"N1 {unit} {v('N1')} of OpenStreetMap ({st('N1')})")
    if st("N2") not in ("not_measured", "not_applicable"):
        bits.append(f"N2 {v('N2')} of the official total ({st('N2')})")
    elif st("N2") == "not_applicable":
        bits.append("N2 no official total (counted toward matched without a figure)")
    if st("N3") != "not_measured":
        bits.append(f"N3 {v('N3')} of EIA-930 pairs ({st('N3')})")
    bits.append(f"G1 {v('G1')} of EIA-860 nameplate placed ({st('G1')})" if st("G1") != "not_measured"
                else "G1 not measured")
    if st("L1") != "not_measured":
        bits.append(f"L1 load {v('L1')} of EIA-930 demand ({st('L1')}, by construction)")
    else:
        bits.append("L1 not measured")
    f2 = c["L2"]["figures"]
    share = f2.get("gap_share_of_demand")
    bits.append(f"L2 net export {f2['model_mw']:,.0f} MW against EIA-930's {f2['eia930_mw']:,.0f} MW (gap "
                f"{abs(f2['error_mw']):,.0f} MW" + (f", {share:.1%} of the area's demand" if share is not None else "")
                + f"; {st('L2')})" if st("L2") != "not_measured" else "L2 not measured")
    f1 = c["S1"]["figures"]
    whole = "whole network" if doc.get("case", {}).get("kind") == "network" else "the case"
    if st("S1") != "not_measured":
        mine = f1.get("market_area") or {}
        bits.append(f"DC power flow ({whole}): {f1.get('islands')} island(s), {f1.get('branches_over_angle')} branches "
                    f"over {f1.get('angle_limit_deg', 30):g} degrees, the largest {f1.get('max_branch_angle_deg')}"
                    + (f"; {mine['branches_over_angle']} of them with an end in the market's area"
                       if "branches_over_angle" in mine else "") + f" ({st('S1')})")
    else:
        bits.append("S1 not measured")
    s3 = c["S3"]["figures"]
    mine3 = s3.get("market_area") or {}
    bits.append(f"DC-OPF ({whole}) {s3.get('violations', '-')} limits relaxed"
                + (f", {mine3['violations']} on branches with an end in the market's area" if "violations" in mine3
                   else "") + f" ({st('S3')})" if "violations" in s3 else f"DC-OPF {st('S3')}")
    s2 = c["S2"]
    w = s2["figures"].get("with_synthetic_compensation") or {}
    bits.append("AC converges with synthetic reactive compensation" if st("S2") == "converges_with_compensation" else
                "AC converges in band" if st("S2") == "pass" else
                f"AC converges only with synthetic reactive compensation, {w.get('buses_outside_band')} buses outside "
                "0.9-1.1 pu" if w.get("converged") else
                "AC does not converge, with or without synthetic reactive compensation" if w else f"AC {st('S2')}")
    p1 = c["P1"]["figures"]
    bits.append(f"prices over {p1.get('hours_compared')} hours, correlation {p1.get('price_correlation')} ({st('P1')}, "
                "on this machine only)" if st("P1") in ("pass", "fail") else
                "prices not measured (your own files, on your machine, over at least 24 hours: not reachable yet, as "
                "verify solves one hour per run)")
    return "; ".join(bits)


def summary_rows(doc: dict) -> list[tuple[str, str, str]]:
    """(check, status, figure or reason) per check, for a terminal; a pass that holds by construction says so."""
    rows = []
    for cid, c in doc["checks"].items():
        v = c.get("value")
        shown = "" if v is None else f"{v:.4g}"
        status = c["status"] + (" (by construction)" if c.get("by_construction") and c["status"] == "pass" else "")
        rows.append((cid, status, (shown + "  " + c.get("reason", "")).strip()))
    return rows


EIA_DEFAULTS = {"eia860": "<data>/eia860/eia860*.zip", "eia861": "<data>/eia861/f861*.zip",
                "eia930": "<data>/market/raw/eia/EIA930_BALANCE_*.csv", "counties": "<data>/census/*Gaz_counties*.zip"}


def missing_inputs(inputs: Inputs) -> str | None:
    """Why a verification cannot apply its generation and load layers, naming each missing file and where it is looked
    for by default, or None when the four it needs are there (EIA-860, EIA-861, EIA-930's BALANCE files, the Census
    gazetteer). Without them every area keeps the network's placeholder load and plants, so the commands refuse up
    front rather than solve that for minutes and label it."""
    gone = [k for k in ("eia860", "eia861", "counties") if getattr(inputs, k) is None]
    if not inputs.eia930:
        gone.insert(2, "eia930")
    if not gone:
        return None
    return ("verify needs " + ", ".join(f"--{k} (default {EIA_DEFAULTS[k]})" for k in gone) + ": without them every "
            "area keeps the network's placeholder load and plants, which is not what the checks measure")


__all__ = ["Inputs", "Layer", "SCOPES", "verify", "verify_many", "write", "read_network_checks",
           "default_network_checks", "missing_inputs", "summary_rows", "summary_line", "headline_line", "clean"]
