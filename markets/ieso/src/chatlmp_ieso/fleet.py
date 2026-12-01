"""IESO's generator report, the placement of its units on a network's generators, and the G1 check.

**The report.** `PUB_GenOutputCapability_<yyyymmdd>[_v<N>].xml`, which the user downloads from IESO's public reports
site (nothing here fetches it): an `IMODocument` in the namespace `NS`, `IMODocBody/Date` the delivery day, and per
`Generators/Generator` its `GeneratorName`, `FuelType` and three hourly series, `Outputs/Output`,
`Capabilities/Capability` and `Capacities/AvailCapacity`, each entry an `Hour` (EST hour-ending 1 to 24, as every IESO
delivery hour) and an `EnergyMW`. An entry with no `EnergyMW` is missing, not zero. IESO re-issues the file through
the day, so a version may hold fewer than 24 hours (`GenReport.partial`).

**Nameplate proxy.** The report gives no nameplate. `nameplate_mw` is the day's largest hourly available capacity
(`AvailCapacity`), or capability where a unit has no available-capacity figure. For dispatchable units the two series
carry the same figures, so this is the day's maximum hourly capability. For wind and solar `Capability` is the
forecast output, while `AvailCapacity` is the capacity the unit could deliver, which is the closer proxy. Either way
it is what was available that day: a unit out of service all day has a proxy of 0 MW and adds nothing to G1's MW.

**Placement** (`place`): each IESO unit is matched to one network generator by name and fuel, with a deterministic,
documented rule and no table of IESO names (none may ship). Both names are reduced to a key by `name_key`:
upper case, text in parentheses dropped, hyphen-separated unit designators after the first segment dropped (`-G1`,
`-G1-G5`, `-T1`, `-LT.G1`, `-LT.AG_T1`: a segment with a digit, a dot or an underscore, or of three letters or fewer),
trailing digits cut from each word (`ALDER2` -> `ALDER`), bare numbers (unit numbers, kV) and single letters (unit
groups, `SS A`) dropped, generic plant and station words (`GENERIC`) dropped, and a generic plant suffix glued to the
last word (`GLUED`: `CGS`, `PGS`, `WGS`, `HGS`, `GS`, `WF`, `SF`) cut when at least four letters remain (`NAMECGS` ->
`NAME`).
The key is the remaining words and their concatenation. Two keys score:

| Score | Rule | When |
|---|---|---|
| 1.0 | `exact` | the concatenations are equal (`FERN HOLLOW` = `FERNHOLLOW`) |
| 0.9 | `tokens` | one key's words are all among the other's and a shared word of four letters or more is not a common place word (`PLACE_WORDS`: north, lake, river ...) |
| 0.8 | `prefix` | one concatenation starts the other, the shorter has five letters or more and the longer adds at most three (`NAMEB` and `NAME`) |
| 0.7 | `abbreviation` | the shorter concatenation's letters appear in order in the longer, with the same first and last letters, five letters or more, at least 60% of the longer's length, and not a mere truncation of it (`STRATHVLE` and `STRATHVILLE`) |

A unit is placed on the best-scoring network generator whose fuel is compatible (`COMPATIBLE`; a network generator
with no fuel label is compatible with all) when the score is at least `MIN_SCORE`. Ties go to the higher score, then
an exact fuel family, then the network generator whose Pmax is closest (by ratio) to the IESO station's total proxy
(every unit sharing the key), then the lower network row, so a station's units land together. A unit that is not
placed says why (`reason`) and names the best name match whatever its fuel. Several units may share one network
generator: placement puts MW on a bus, it does not split a plant.

**G1** (`g1`): the share of the proxy MW placed, overall (bar 0.95) and per IESO fuel (bar 0.90), with unit counts and
the largest unplaced units per fuel. Only the standard library, numpy and pandas are imported.
"""
from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

NS = "http://www.theIMO.com/schema"
EST = timezone(timedelta(hours=-5), "EST")
FILE_NAME = re.compile(r"^PUB_GenOutputCapability_(?P<day>\d{8})(?:_v(?P<version>\d+))?\.xml$", re.IGNORECASE)
SERIES = (("Outputs", "Output", "output_mw"), ("Capabilities", "Capability", "capability_mw"),
          ("Capacities", "AvailCapacity", "available_mw"))

# IESO's FuelType values -> a fuel family; a network generator's fuel label is compared by family
FUELS = {"NUCLEAR": "nuclear", "GAS": "gas", "HYDRO": "hydro", "WIND": "wind", "SOLAR": "solar",
         "BIOFUEL": "biomass", "OTHER": "other"}
# network fuel labels each family accepts (lower case); `other` is IESO's class for storage and the rest
COMPATIBLE = {
    "nuclear": {"nuclear"},
    "gas": {"gas", "natural gas", "ng", "oil", "dual", "dual fuel", "fossil", "cogeneration", "chp"},
    "hydro": {"hydro", "water", "pumped hydro", "pumped_hydro", "pumped storage", "run of river", "ror"},
    "wind": {"wind", "onwind", "offwind", "wind onshore", "wind offshore"},
    "solar": {"solar", "pv", "solar pv", "photovoltaic"},
    "biomass": {"biomass", "biofuel", "biogas", "wood", "waste", "landfill gas"},
    "other": {"other", "storage", "battery", "batteries", "bess"},
}
UNKNOWN_FUEL = {"", "unknown", "none", "nan"}
MIN_SCORE = 0.7
G1_BAR = 0.95
G1_FUEL_BAR = 0.90

# generic plant, station and placeholder words: no name of a particular plant, in any market
GENERIC = frozenset("""
GENERATING GENERATION GENERATOR STATION STATIONS GS CGS PGS WGS HGS TGS SS TS DS MTS CTS SUBSTATION SUB
TRANSFORMER TRANSFER SWITCHING SWITCHYARD YARD DISTRIBUTION JUNCTION POSTE CENTRE CENTER ENERGY POWER PLANT
FACILITY FACILITIES FARM FARMS WF SF PARK WIND SOLAR HYDRO NUCLEAR GAS BESS BATTERY STORAGE PROJECT PHASE TIE
THE OF AND LP INC LTD CORP OSM UNMAPPED UNNAMED UNKNOWN KV
""".split())
GLUED = ("CGS", "PGS", "WGS", "HGS", "GS", "WF", "SF")
# common place words that alone never make two names one (rule `tokens`)
PLACE_WORDS = frozenset("""
NORTH SOUTH EAST WEST UPPER LOWER LAKE LAKES RIVER FALLS FALL ISLAND BAY CREEK POINT HILL HILLS MOUNTAIN MOUNT
PORT FORT SAINT NEW OLD GRAND LITTLE BIG GREAT VALLEY BEACH HARBOUR HARBOR
""".split())


class GenReportError(ValueError):
    """A generator report that does not read as the published format; the message names the file and the place."""


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _find(el: ET.Element, name: str) -> ET.Element | None:
    return el.find(f"{{{NS}}}{name}")


def _text(el: ET.Element, name: str) -> str | None:
    child = _find(el, name)
    return None if child is None or child.text is None else child.text.strip()


def hour_end(day: date, hour: int) -> datetime:
    """The UTC end of hour-ending `hour` (1 to 24, EST) of `day`."""
    if not 1 <= hour <= 24:
        raise ValueError(f"hour {hour} is outside 1..24 (IESO hours are EST hour-ending 1 to 24)")
    return (datetime(day.year, day.month, day.day, tzinfo=EST) + timedelta(hours=hour)).astimezone(timezone.utc)


@dataclass(frozen=True)
class GenReport:
    """One day's generator report. `units`: one row per generator (`name`, `fuel` as IESO writes it, `family`,
    `nameplate_mw` (the proxy), `max_capability_mw`, `max_available_mw`, `max_output_mw`, `hours`). `hourly`: one row
    per generator and hour (`name`, `fuel`, `hour`, `interval_end` UTC, `output_mw`, `capability_mw`,
    `available_mw`; NaN where the report has no figure)."""
    day: date
    created_at: str | None
    units: pd.DataFrame
    hourly: pd.DataFrame
    hours: tuple[int, ...]

    @property
    def partial(self) -> bool:
        return len(self.hours) < 24


def read_gen_output_capability(path: Path | str) -> GenReport:
    """Read one `PUB_GenOutputCapability` XML file. Raises `GenReportError` on another document, a missing day, a
    repeated generator or hour, an hour outside 1..24, or a day that differs from the one in the file's name."""
    path = Path(path)
    try:
        root = ET.parse(path).getroot()
    except (ET.ParseError, OSError) as e:
        raise GenReportError(f"{path.name}: not readable as XML ({e})") from e
    if root.tag != f"{{{NS}}}IMODocument":
        raise GenReportError(f"{path.name}: root is {root.tag!r}, not IMODocument in {NS}")
    body = _find(root, "IMODocBody")
    if body is None:
        raise GenReportError(f"{path.name}: no IMODocBody")
    try:
        day = date.fromisoformat(_text(body, "Date") or "")
    except ValueError as e:
        raise GenReportError(f"{path.name}: IMODocBody/Date is not YYYY-MM-DD") from e
    m = FILE_NAME.match(path.name)
    if m and m.group("day") != day.strftime("%Y%m%d"):
        raise GenReportError(f"{path.name}: the file's Date is {day}, not the day in its name")
    header = _find(root, "IMODocHeader")
    created = _text(header, "CreatedAt") if header is not None else None
    gens = _find(body, "Generators")
    if gens is None:
        raise GenReportError(f"{path.name}: no Generators")
    hourly, units, names, all_hours = [], [], set(), set()
    for g in gens.findall(f"{{{NS}}}Generator"):
        name = _text(g, "GeneratorName")
        if not name:
            raise GenReportError(f"{path.name}: a Generator has no GeneratorName")
        if name in names:
            raise GenReportError(f"{path.name}: generator {name!r} repeated")
        names.add(name)
        fuel = (_text(g, "FuelType") or "").upper()
        per: dict[int, dict[str, float]] = {}
        for outer, inner, col in SERIES:
            box = _find(g, outer)
            seen = set()
            for e in [] if box is None else box.findall(f"{{{NS}}}{inner}"):
                where = f"{path.name} {name} {outer}"
                try:
                    hour = int(_text(e, "Hour") or "")
                except ValueError as err:
                    raise GenReportError(f"{where}: an entry has no integer Hour") from err
                if not 1 <= hour <= 24:
                    raise GenReportError(f"{where}: hour {hour} is outside 1..24 (EST hour-ending)")
                if hour in seen:
                    raise GenReportError(f"{where}: hour {hour} repeated")
                seen.add(hour)
                raw = _text(e, "EnergyMW")
                try:
                    val = math.nan if raw in (None, "") else float(raw)
                except ValueError as err:
                    raise GenReportError(f"{where} hour {hour}: EnergyMW {raw!r} is not a number") from err
                per.setdefault(hour, {})[col] = val
        all_hours |= set(per)
        for hour in sorted(per):
            row = {"name": name, "fuel": fuel, "hour": hour, "interval_end": hour_end(day, hour)}
            row.update({col: per[hour].get(col, math.nan) for _, _, col in SERIES})
            hourly.append(row)
        cap = [per[h].get("capability_mw", math.nan) for h in per]
        avail = [per[h].get("available_mw", math.nan) for h in per]
        out = [per[h].get("output_mw", math.nan) for h in per]
        mx = lambda v: float(np.nanmax(v)) if v and not all(math.isnan(x) for x in v) else math.nan  # noqa: E731
        max_cap, max_avail = mx(cap), mx(avail)
        proxy = max_avail if not math.isnan(max_avail) else max_cap
        units.append({"name": name, "fuel": fuel, "family": FUELS.get(fuel, fuel.lower()),
                      "nameplate_mw": 0.0 if math.isnan(proxy) else max(proxy, 0.0),
                      "max_capability_mw": max_cap, "max_available_mw": max_avail, "max_output_mw": mx(out),
                      "hours": len(per)})
    if not names:
        raise GenReportError(f"{path.name}: no generators")
    hourly_frame = pd.DataFrame(hourly, columns=["name", "fuel", "hour", "interval_end",
                                                 *(c for _, _, c in SERIES)])
    hourly_frame["interval_end"] = pd.to_datetime(hourly_frame["interval_end"], utc=True)
    return GenReport(day=day, created_at=created, units=pd.DataFrame(units), hourly=hourly_frame,
                     hours=tuple(sorted(all_hours)))


def gen_report_files(folder: Path | str) -> dict[date, Path]:
    """The generator report for each day anywhere under `folder`, by IESO's file name; the highest version wins
    (the unversioned name counts as version 0)."""
    best: dict[date, tuple[int, str, Path]] = {}
    root = Path(folder)
    for p in sorted(root.rglob("*")) if root.is_dir() else []:
        m = FILE_NAME.match(p.name)
        if not m or not p.is_file():
            continue
        try:
            d = datetime.strptime(m.group("day"), "%Y%m%d").date()
        except ValueError:
            continue
        rank = (int(m.group("version") or 0), str(p), p)
        if d not in best or rank[:2] > best[d][:2]:
            best[d] = rank
    return {d: r[2] for d, r in sorted(best.items())}


# --- names ----------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class NameKey:
    tokens: tuple[str, ...]
    squash: str


_PARENS = re.compile(r"\([^)]*\)")
_WORD = re.compile(r"[A-Z0-9]+")


def _unit_segment(seg: str) -> bool:
    s = seg.strip()
    return bool(re.search(r"[0-9._]", s)) or len(re.sub(r"[^A-Z]", "", s)) <= 3


def name_key(name: str | None) -> NameKey | None:
    """The comparable key of a unit, plant, station or bus name (module docstring), or None when nothing specific is
    left (a placeholder such as `OSM 123` or `Junction 7`)."""
    if not name:
        return None
    s = _PARENS.sub(" ", str(name).upper()).replace("&", " AND ")
    segs = s.split("-")
    keep = [segs[0]]
    for seg in segs[1:]:
        if _unit_segment(seg):
            break  # a unit designator and everything after it
        keep.append(seg)
    words = []
    for w in _WORD.findall(" ".join(keep)):
        w = re.sub(r"(?<=[A-Z])\d+$", "", w)  # ALDER2 -> ALDER
        if w.isdigit() or re.fullmatch(r"\d+KV", w) or len(w) < 2 or w in GENERIC:
            continue
        words.append(w)
    if words:
        last = words[-1]
        for suf in GLUED:
            if last.endswith(suf) and len(last) - len(suf) >= 4:
                words[-1] = last[: -len(suf)]
                break
    squash = "".join(words)
    if len(squash) < 3:
        return None
    return NameKey(tuple(words), squash)


def _subsequence(short: str, long: str) -> bool:
    it = iter(long)
    return all(ch in it for ch in short)


def name_score(a: NameKey | None, b: NameKey | None) -> tuple[float, str | None]:
    """(score, rule) of two keys by the table in the module docstring; (0.0, None) when no rule holds."""
    if a is None or b is None:
        return 0.0, None
    if a.squash == b.squash:
        return 1.0, "exact"
    ta, tb = set(a.tokens), set(b.tokens)
    shared = ta & tb
    if shared and (ta <= tb or tb <= ta) and any(len(w) >= 4 and w not in PLACE_WORDS for w in shared):
        return 0.9, "tokens"
    short, long = sorted((a.squash, b.squash), key=lambda s: (len(s), s))
    if len(short) >= 5 and long.startswith(short) and len(long) - len(short) <= 3:
        return 0.8, "prefix"
    if (len(short) >= 5 and short[0] == long[0] and short[-1] == long[-1] and not long.startswith(short)
            and len(short) >= 0.6 * len(long) and _subsequence(short, long)):
        return 0.7, "abbreviation"
    return 0.0, None


def _family(label) -> str:
    s = "" if label is None or (isinstance(label, float) and math.isnan(label)) else str(label).strip().lower()
    if s in UNKNOWN_FUEL:
        return ""
    for fam, labels in COMPATIBLE.items():
        if s == fam or s in labels:
            return fam
    return s


def fuel_compatible(ieso_family: str, network_fuel) -> tuple[bool, bool]:
    """(compatible, exact family) of an IESO fuel family and a network generator's fuel label."""
    fam = _family(network_fuel)
    if fam == "":
        return True, False
    return fam == ieso_family, fam == ieso_family


# --- the network side ---------------------------------------------------------------------------------------------

def network_generators(gen_bus: Sequence, gen_fuel: Sequence, gen_pmax: Sequence, *,
                       bus_names: dict | None = None, gen_names: Sequence | None = None,
                       plant_names: Sequence | None = None, gen_ids: Sequence | None = None) -> pd.DataFrame:
    """A network's generators as `place` reads them: `gen` (id, default the row), `bus`, `fuel`, `pmax_mw` and
    `labels`, a tuple of every name the case has for the generator (its own name, its plant's, its bus's, in that
    order; empty ones left out). `bus_names` maps a bus id to its name. Give only the market's own generators."""
    n = len(gen_bus)
    for what, seq in (("gen_fuel", gen_fuel), ("gen_pmax", gen_pmax), ("gen_names", gen_names),
                      ("plant_names", plant_names), ("gen_ids", gen_ids)):
        if seq is not None and len(seq) != n:
            raise ValueError(f"{what} has {len(seq)} entries for {n} generators")
    rows = []
    for i in range(n):
        labels = []
        for src in (gen_names, plant_names):
            if src is not None and src[i] not in (None, "") and not (isinstance(src[i], float) and math.isnan(src[i])):
                labels.append(str(src[i]))
        if bus_names is not None and gen_bus[i] in bus_names and bus_names[gen_bus[i]]:
            labels.append(str(bus_names[gen_bus[i]]))
        rows.append({"gen": gen_ids[i] if gen_ids is not None else i, "bus": gen_bus[i], "fuel": gen_fuel[i],
                     "pmax_mw": float(gen_pmax[i]), "labels": tuple(dict.fromkeys(labels))})
    return pd.DataFrame(rows, columns=["gen", "bus", "fuel", "pmax_mw", "labels"])


# --- placement ----------------------------------------------------------------------------------------------------

PLACEMENT_COLUMNS = ["name", "fuel", "family", "nameplate_mw", "key", "placed", "gen", "bus", "label", "score",
                     "rule", "reason", "best_label", "best_score", "best_fuel"]


def place(units: pd.DataFrame, network: pd.DataFrame, *, min_score: float = MIN_SCORE) -> pd.DataFrame:
    """Match every IESO unit (`GenReport.units`, or any frame with `name`, `fuel`, `nameplate_mw`) to one network
    generator (`network_generators`) by the rule of the module docstring. One row per unit, in the units' order:
    `placed`, the network `gen`, `bus`, the `label` matched, `score`, `rule`, and, when not placed, `reason`;
    `best_label`/`best_score`/`best_fuel` name the best name match whatever its fuel, for review."""
    if not {"name", "fuel", "nameplate_mw"} <= set(units.columns):
        raise ValueError("units need the columns name, fuel and nameplate_mw")
    # distinct network label keys -> the network rows carrying them
    by_key: dict[NameKey, list[tuple[int, str]]] = {}
    for r, labels in enumerate(network["labels"] if len(network) else []):
        for label in labels:
            k = name_key(label)
            if k is not None:
                by_key.setdefault(k, []).append((r, label))
    keys = list(by_key)
    net = network.reset_index(drop=True)
    unit_keys = [name_key(n) for n in units["name"]]
    families = [FUELS.get(str(f).upper(), str(f).lower()) for f in units["fuel"]]
    station_mw: dict[tuple[NameKey | None, str], float] = {}
    for k, fam, mw in zip(unit_keys, families, units["nameplate_mw"]):
        station_mw[(k, fam)] = station_mw.get((k, fam), 0.0) + float(mw)
    scored: dict[NameKey, list[tuple[float, str, NameKey]]] = {}
    out = []
    for (_, u), k, fam in zip(units.iterrows(), unit_keys, families):
        row = {"name": u["name"], "fuel": u["fuel"], "family": fam, "nameplate_mw": float(u["nameplate_mw"]),
               "key": None if k is None else k.squash, "placed": False, "gen": None, "bus": None, "label": None,
               "score": 0.0, "rule": None, "reason": None, "best_label": None, "best_score": 0.0, "best_fuel": None}
        if k is None:
            row["reason"] = "the unit's name leaves no specific word to match"
            out.append(row)
            continue
        if k not in scored:
            hits = []
            for nk in keys:
                s, rule = name_score(k, nk)
                if s > 0:
                    hits.append((s, rule, nk))
            scored[k] = hits
        target = station_mw[(k, fam)]
        best_any, best_ok = None, None  # (rank, score, rule, network row, label)
        for s, rule, nk in scored[k]:
            for r, label in by_key[nk]:
                fuel = net.at[r, "fuel"]
                ok, exact = fuel_compatible(fam, fuel)
                pm = float(net.at[r, "pmax_mw"])
                ratio = abs(math.log(pm / target)) if pm > 0 and target > 0 else math.inf
                if best_any is None or (-s, ratio, r) < best_any[0]:
                    best_any = ((-s, ratio, r), s, rule, r, label)
                rank = (-s, 0 if exact else 1, ratio, r)
                if ok and (best_ok is None or rank < best_ok[0]):
                    best_ok = (rank, s, rule, r, label)
        if best_any is not None:
            row.update(best_label=best_any[4], best_score=best_any[1], best_fuel=net.at[best_any[3], "fuel"])
        if best_ok is not None and best_ok[1] >= min_score:
            r = best_ok[3]
            row.update(placed=True, gen=net.at[r, "gen"], bus=net.at[r, "bus"], label=best_ok[4], score=best_ok[1],
                       rule=best_ok[2])
        elif best_any is None:
            row["reason"] = "no network generator's name matches"
        elif best_ok is None:
            row["reason"] = (f"the name matches only generators of another fuel (best: {best_any[4]!r}, "
                             f"{row['best_fuel']})")
        else:
            row["reason"] = f"the best name match of a compatible fuel scores {best_ok[1]:.1f}, below {min_score}"
        out.append(row)
    frame = pd.DataFrame(out, columns=PLACEMENT_COLUMNS)
    for c in ("key", "gen", "bus", "label", "rule", "reason", "best_label", "best_fuel"):
        frame[c] = frame[c].astype(object).where(frame[c].notna(), None)  # None, never NaN, for an empty field
    return frame


# --- G1 -----------------------------------------------------------------------------------------------------------

def _share(frame: pd.DataFrame, bar: float) -> dict:
    total = float(frame["nameplate_mw"].sum())
    placed = float(frame.loc[frame["placed"], "nameplate_mw"].sum())
    share = placed / total if total > 0 else None
    return {"units_placed": int(frame["placed"].sum()), "units_total": int(len(frame)),
            "units_zero_proxy": int((frame["nameplate_mw"] <= 0).sum()),
            "mw_placed": round(placed, 3), "mw_total": round(total, 3),
            "share_mw": None if share is None else round(share, 4), "bar": bar,
            "passes": None if share is None else bool(share >= bar),
            **({"not_measured": "no nameplate proxy MW for these units"} if share is None else {})}


def g1(placement: pd.DataFrame, *, bar: float = G1_BAR, fuel_bar: float = G1_FUEL_BAR, largest: int = 5) -> dict:
    """G1 from a `place` result: the share of nameplate-proxy MW placed on buses, overall (`bar`) and per IESO fuel
    (`fuel_bar`), with unit counts and the `largest` unplaced units per fuel. `passes` is True only when the overall
    and every per-fuel share meet their bars; None when there is no MW to measure."""
    if placement.empty:
        return {"overall": None, "by_fuel": {}, "passes": None, "not_measured": "no units"}
    overall = _share(placement, bar)
    by_fuel = {f: _share(fr, fuel_bar) for f, fr in placement.groupby("fuel", sort=True)}
    unplaced = {}
    for f, fr in placement[~placement["placed"]].groupby("fuel", sort=True):
        top = fr.sort_values(["nameplate_mw", "name"], ascending=[False, True]).head(largest)
        unplaced[f] = [{"name": r["name"], "nameplate_mw": r["nameplate_mw"], "reason": r["reason"],
                        "best_label": r["best_label"], "best_score": r["best_score"]} for _, r in top.iterrows()]
    verdicts = [overall["passes"], *(v["passes"] for v in by_fuel.values() if v["passes"] is not None)]
    passes = None if overall["passes"] is None else all(verdicts)
    rules = placement.loc[placement["placed"], "rule"].value_counts().to_dict()
    return {"overall": overall, "by_fuel": by_fuel, "passes": passes, "placed_by_rule": rules,
            "unplaced_largest": unplaced,
            "nameplate_proxy": "day's maximum hourly available capacity (capability where absent)"}
