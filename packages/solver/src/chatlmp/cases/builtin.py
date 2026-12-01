"""Built-in cases: Texas2k (ACTIVSg2000, geographic), IEEE 118 and IEEE 300 (schematic). A plug-in registers its
own cases (docs/extending.md "Plug-ins"), and uploads are their own providers (`uploads.py`)."""
from __future__ import annotations

from collections import defaultdict
from pathlib import Path

import numpy as np

from ..config import CASES_DIR
from ..model.case import (
    BRANCH_LINE,
    BRANCH_TRANSFORMER,
    BUS_AREA,
    BUS_I,
    F_BUS,
    GEN_BUS,
    PG,
    PMAX,
    PMIN,
    T_BUS,
    ZONE,
    Case,
    classify_branches,
)
from ..model.costs import normalize_fuel, studio_gencost
from ..model.layout import schematic_layout
from ..model.matpower import parse_matpower
from ..model.powerworld_aux import read_aux, to_float
from .. import brand
from . import register

# what an installed tool can run (scripts/fetch_cases.py is a checkout's wrapper of the same command)
FETCH_HINT = (f"run `{brand.COMMAND} cases fetch` to download the public cases, or `{brand.COMMAND} cases import "
              "<file>` for a model of your own")


class MatpowerProvider:
    """A MATPOWER case with no geography; buses get a deterministic schematic layout."""

    notice = None  # declared: none, so a result is never held up loading the case to find that out

    def __init__(self, case_id: str, title: str, filename: str, description: str, quick: str | None = None,
                 caveats: list[str] | None = None):
        self.id, self.title, self.description = case_id, title, description
        self.quick = quick  # the welcome view's line for it in "Start here" (cases/__init__.py)
        self.caveats = caveats  # `meta["caveats"]`: what the published file lacks (`cases show` lists them)
        self.path = CASES_DIR / case_id / filename

    def available(self) -> tuple[bool, str]:
        return (True, "") if self.path.is_file() else (False, f"{self.path} missing; {FETCH_HINT}")

    def sources(self) -> list[Path]:
        return [self.path]

    def load(self) -> Case:
        mpc = parse_matpower(self.path)
        gencost = mpc.get("gencost")
        case = Case(
            id=self.id,
            name=self.title,
            base_mva=float(mpc["baseMVA"]),
            bus=mpc["bus"],
            gen=mpc["gen"],
            branch=mpc["branch"],
            gencost=gencost[: mpc["gen"].shape[0]] if gencost is not None else None,
            bus_names=list(mpc.get("bus_name") or []),
            meta={"source": str(self.path), "costs": "case",
                  "terms": "IEEE test case via MATPOWER (outside MATPOWER's BSD-3-Clause code licence)"},
        )
        case.bus_names = case.bus_names or [f"Bus {b}" for b in case.bus_ids]
        lon, lat = schematic_layout(case)
        case.bus_lon, case.bus_lat, case.geo = lon, lat, False
        case.bus_sub = np.arange(case.nb)
        case.area_names = {int(a): f"Area {int(a)}" for a in np.unique(case.bus[:, BUS_AREA])}
        case.zone_names = {int(z): f"Zone {int(z)}" for z in np.unique(case.bus[:, ZONE])}
        case.meta["cost_models"] = {"case": case.gencost}
        if self.caveats:
            case.meta["caveats"] = list(self.caveats)
        return case


class Texas2kProvider:
    id = "texas2k"
    title = "Texas2k · ACTIVSg2000"
    description = (
        "Texas A&M synthetic 2,000-bus grid on the ERCOT footprint (June 2016 release). "
        "Full AC data with substation coordinates. Synthetic: it does not represent the real grid."
    )
    quick = "Sample: a small synthetic grid, for trying things without building data"
    notice = None  # declared: none, so a result is never held up loading the case to find that out

    def __init__(self) -> None:
        self.dir = CASES_DIR / "texas2k"
        self.m = self.dir / "Texas2000_June2016.m"
        self.aux = self.dir / "Texas2000_June2016.AUX"

    def available(self) -> tuple[bool, str]:
        missing = [p.name for p in (self.m, self.aux) if not p.is_file()]
        return (False, f"{', '.join(missing)} missing in {self.dir}; {FETCH_HINT}") if missing else (True, "")

    def sources(self) -> list[Path]:
        return [self.m, self.aux]

    def load(self) -> Case:
        mpc = parse_matpower(self.m)
        blocks = read_aux(self.aux, {"Bus", "Substation", "Area", "Zone", "Transformer", "Gen", "Branch"})
        bus_sub: dict[int, int] = {}
        sub_ll: dict[int, tuple[float, float]] = {}
        sub_names: dict[int, str] = {}
        areas: dict[int, str] = {}
        zones: dict[int, str] = {}
        xfmr_pairs: set[tuple[int, int]] = set()
        xfmr_records = 0
        gen_fuel: dict[tuple[int, str], str] = {}
        gen_order: dict[int, list[str]] = defaultdict(list)
        branch_ckts: dict[tuple[int, int], list[str]] = defaultdict(list)
        for obj, rows in blocks:
            if obj == "Bus" and rows and "SubNum" in rows[0]:
                for r in rows:
                    bus_sub[int(r["BusNum"])] = int(r["SubNum"])
            elif obj == "Substation":
                for r in rows:
                    s = int(r["SubNum"])
                    sub_ll[s] = (to_float(r["Longitude"]), to_float(r["Latitude"]))
                    sub_names[s] = r.get("SubName", str(s))
            elif obj == "Area" and rows and "AreaName" in rows[0]:
                areas = {int(r["AreaNum"]): r["AreaName"].strip() for r in rows}
            elif obj == "Zone" and rows and "ZoneName" in rows[0]:
                zones = {int(r["ZoneNum"]): r["ZoneName"].strip() for r in rows}
            elif obj == "Transformer":
                for r in rows:
                    xfmr_pairs.add((int(r["BusNum"]), int(r["BusNum:1"])))
                    xfmr_records += 1
            elif obj == "Gen" and rows and "GenFuelType" in rows[0] and "GenStatus" in rows[0]:
                for r in rows:
                    b = int(r["BusNum"])
                    gen_fuel[(b, r["GenID"])] = r["GenFuelType"]
                    gen_order[b].append(r["GenID"])
            elif obj == "Branch" and rows and "LineCircuit" in rows[0] and "LineR" in rows[0]:
                for r in rows:
                    branch_ckts[(int(r["BusNum"]), int(r["BusNum:1"]))].append(r["LineCircuit"].strip())

        bus = mpc["bus"]
        ids = bus[:, BUS_I].astype(int)
        lon = np.array([sub_ll[bus_sub[b]][0] for b in ids])
        lat = np.array([sub_ll[bus_sub[b]][1] for b in ids])
        # Generators: the .m lists them in the AUX order, bus by bus.
        seen: dict[int, int] = defaultdict(int)
        fuels = []
        for b in mpc["gen"][:, GEN_BUS].astype(int):
            gid = gen_order[b][seen[b]] if seen[b] < len(gen_order[b]) else "1"
            seen[b] += 1
            fuels.append(normalize_fuel(gen_fuel.get((b, gid), "unknown")))
        # Circuit ids: the AUX Branch block uses the same order as the .m branch table.
        used: dict[tuple[int, int], int] = defaultdict(int)
        ckts = []
        for row in mpc["branch"]:
            key = (int(row[F_BUS]), int(row[T_BUS]))
            lst = branch_ckts.get(key, [])
            ckts.append(lst[used[key]] if used[key] < len(lst) else str(used[key] + 1))
            used[key] += 1
        kinds = classify_branches(bus, mpc["branch"], xfmr_pairs)
        case = Case(
            id=self.id,
            name=self.title,
            base_mva=float(mpc["baseMVA"]),
            bus=bus,
            gen=mpc["gen"],
            branch=mpc["branch"],
            gencost=mpc.get("gencost"),
            bus_names=list(mpc.get("bus_name") or []),
            bus_lon=lon,
            bus_lat=lat,
            geo=True,
            bus_sub=np.array([bus_sub[b] for b in ids]),
            sub_names=sub_names,
            area_names=areas,
            zone_names=zones,
            branch_kind=kinds,
            branch_ckt=ckts,
            gen_fuel=fuels,
            meta={
                "source": str(self.m),
                "terms": "Synthetic; free for commercial or non-commercial use (TAMU). "
                "Cite Birchfield et al., IEEE Trans. Power Systems 32(4), 2017.",
                "aux_transformers": xfmr_records,
            },
        )
        # Renewables: the case's dispatch is the available output (Pmax in the file is nameplate, kept in
        # meta so the session's wind-availability control can scale it); they can always turn down to 0.
        case.meta["pmax_nameplate"] = case.gen[:, PMAX].copy()
        for g, fuel in enumerate(case.gen_fuel):
            if fuel in ("wind", "solar"):
                case.gen[g, PMAX] = max(case.gen[g, PG], 0.0)
                case.gen[g, PMIN] = 0.0
        case.meta["cost_models"] = {"studio": studio_gencost(case), "case": case.gencost}
        case.gencost = case.meta["cost_models"]["studio"]
        case.meta["costs"] = "studio"
        return case


UNRATED = ("the published case carries no branch thermal ratings, so thermal limits are not monitored on it: SCOPF, "
           "ATC, hosting and N-1 loading find no limit to bind")

register(Texas2kProvider())
register(MatpowerProvider("ieee118", "IEEE 118-bus", "case118.m",
                          "IEEE 118-bus test system (MATPOWER). Schematic layout; verification case.",
                          quick="Sample: the IEEE 118-bus test system", caveats=[UNRATED]))
register(MatpowerProvider("ieee300", "IEEE 300-bus", "case300.m",
                          "IEEE 300-bus test system (MATPOWER). Schematic layout; verification case.",
                          caveats=[UNRATED]))

__all__ = ["BRANCH_LINE", "BRANCH_TRANSFORMER", "Path"]
