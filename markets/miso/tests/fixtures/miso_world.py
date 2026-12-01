"""A synthetic MISO with a known answer: three regions, masked offers, hidden commitment, the RDT, and MISO-format files.

Nothing here comes from a real MISO file. Hidden units in North, Central and South are committed by a rule that has
nothing to do with the inference MIP: a priority list on each unit's own average price plus noise, region by region.
The prices come from a merit-order bisection on the committed curves (two zones, North+Central and South, with the RDT
limits), which never touches `clearing.Problem` or `infer_commitment`, so the back-cast is checked against an answer
computed another way. Offers are slope curves, so the supply is continuous and the price unique.

What leaves the world, and only this: the masked stack (code, hour, curve, EcoMin, EcoMax, the published region),
aggregates by region and hour (with measurement noise), and files in the layouts the Readers' Guides show (invented
values; `miso_synth.py`): `da_exante_lmp`, `da_expost_lmp`, `rt_lmp` (final), `da_bc`, `da_pbc`. Known nodal structure: MLC = -MLSF x MEC, MCC = -sum SF x mu with RDT duals inside
every node's MCC through (region side minus the reference's weight on it).

`write(world, archive, masked)` files everything in the archive's layout (`chatlmp_miso.files`):
`<archive>/<product>/<day>/<name>`.
"""
from __future__ import annotations

import csv
import datetime as dt
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

from biff import xls
from miso_synth import (MARK, PBC_HEAD, RDT_NS, RDT_SN, _csv, _mdy, _mdy2, _n,  # MARK: the invented-data mark
                        pbc_line)

from chatlmp_markets.backcast import FleetUnit, MaskedDay, MaskedOffer
from chatlmp_markets.clearing.curves import Curve
from chatlmp_miso.backcast import masked as package
from chatlmp_markets.data import SYNTHETIC_FILE
from chatlmp_miso.rules import rdt
from chatlmp_miso.tables import value

REGIONS = ("North", "Central", "South")
AREA = {"North": "north", "Central": "central", "South": "south"}
START = dt.date(2026, 3, 2)  # a Monday, inside the tables
HOURS = tuple(range(1, 25))
SHARES = {"north": 0.30, "central": 0.45, "south": 0.25}  # constant, so the reference's weight on each side is too
NC_SHARE = SHARES["north"] + SHARES["central"]
RDT_REACH = 3300.0  # MW South is short in the evening hours: more than the limit, so the RDT binds
HUB = "SYN.TRADING.HUB"  # an invented hub: the package names no real one
PRICE_CAP = 10000.0
_BC_HEAD = ["Flowgate NERC ID", "Constraint_ID", "Constraint Name", "Branch Name ( Branch Type / From CA / To CA )",
            "Contingency Description", "Hour of Occurrence", "Shadow Price", "Constraint Description", "Override",
            "Curve Type", "BP1", "PC1", "BP2", "PC2"]  # the DA binding-constraint guide's Figure 1
_CURVE = ["PERCENT", 100.0, 700.0, 102.0, 1000.0]
_CONSTRAINTS = (("200001", "SYNN-SYNP FLO SYNQ", "SYNN SYNP_1 1 (LN/SYN/SYN)", "SYNQ 345"),
                ("200002", "SYNR T2 FLO SYNS", "SYNR T2 T2 (XF/SYN/*)", "SYNS 345/138"),
                ("200003", "SYNU-SYNV FLO SYNW", "SYNU SYNV_2 A (LN/SYN/SYN)", "SYNW 500"))
PENALTY_HOUR = 7  # the third constraint prices at the first TCDC step
ELMP_HOURS = (18, 19)  # the fast-start pricing run lifts ex-post MEC away from ex-ante
ELMP_LIFT = 3.25


@dataclass
class Unit:
    code: str
    region: str
    cap: float
    floor: float
    points: tuple[tuple[float, float], ...]
    order: float
    must_run: bool = False

    def curve(self, hour: int, premium: float) -> Curve:
        return Curve(tuple((q, round(p + premium, 3)) for q, p in self.points), "slope")


_PATTERN = ("North", "Central", "South", "Central", "North", "Central", "North", "Central", "South", "Central", "North",
            "Central", "South", "Central", "North", "Central", "South", "Central", "North", "South")  # about SHARES


def _units(rng: np.random.Generator, n: int) -> list[Unit]:
    codes = [f"U{x:05d}" for x in rng.choice(90000, size=n, replace=False) + 10000]
    out = []
    for i in range(n):
        region = _PATTERN[i % len(_PATTERN)]
        cap = round(float(rng.uniform(500.0, 1800.0)), 1)
        floor = round(cap * float(rng.uniform(0.25, 0.4)), 1)
        base = float(rng.uniform(16.0, 55.0))
        steps = int(rng.integers(3, 6))
        mw = np.linspace(floor, cap, steps + 1)
        prices = base + np.cumsum(rng.uniform(0.4, 2.5, steps + 1))
        out.append(Unit(codes[i], region, cap, floor, tuple((round(float(q), 3), round(float(p), 3)) for q, p in
                                                            zip(mw, prices)),
                        float(prices.mean()) + float(rng.normal(0, 6.0)), must_run=i in (0, 1)))
    return out


def _premium(region: str, hour: int) -> float:
    """South offers dearly in the evening, so North and Central export up to the RDT limit in those hours."""
    return 45.0 if region == "South" and 16 <= hour <= 21 else 0.0


def _bisect(segs, target: float) -> tuple[float, float]:
    """(price, MW taken) for `target` MW over slope segments (width, start, slope); `target` at or below zero takes
    nothing and prices at the first segment."""
    if target <= 0:
        return min((p for _, p, _ in segs), default=0.0), 0.0
    lo, hi = -10.0, PRICE_CAP
    for _ in range(200):
        mid = 0.5 * (lo + hi)
        q = sum(min(max((mid - p) / m, 0.0), w) if m > 1e-12 else (w if mid >= p else 0.0) for w, p, m in segs)
        if q >= target:
            hi = mid
        else:
            lo = mid
    q = sum(min(max((hi - p) / m, 0.0), w) if m > 1e-12 else (w if hi >= p else 0.0) for w, p, m in segs)
    return hi, min(q, target)


def _segments(units: list[Unit], hour: int) -> list[tuple[float, float, float]]:
    return [(s.width, s.price, s.slope) for u in units for s in u.curve(hour, _premium(u.region, hour)).segments(u.floor, u.cap)]


@dataclass
class HourTruth:
    """The hidden hour: regional prices and generation, the RDT duals, MEC."""

    price: dict[str, float]
    generation: dict[str, float]
    flow_south: float
    eta_ns: float
    eta_sn: float
    mec: float


def _clear(on: list[Unit], demand: dict[str, float], hour: int, ns: float, sn: float) -> HourTruth:
    """The merit-order clearing of one hour: all regions as one zone, then North+Central and South if a limit binds."""
    nc = [u for u in on if u.region != "South"]
    south = [u for u in on if u.region == "South"]
    d_nc, d_s = demand["north"] + demand["central"], demand["south"]
    f_nc, f_s = sum(u.floor for u in nc), sum(u.floor for u in south)
    price, _ = _bisect(_segments(on, hour), d_nc + d_s - f_nc - f_s)
    q_nc = sum(min(max((price - p) / m, 0.0), w) if m > 1e-12 else (w if price >= p else 0.0) for w, p, m in _segments(nc, hour))
    flow = f_nc + q_nc - d_nc
    eta_ns = eta_sn = 0.0
    if flow > ns or flow < -sn:
        limit = ns if flow > ns else -sn
        price_nc, take_nc = _bisect(_segments(nc, hour), d_nc + limit - f_nc)
        price_s, take_s = _bisect(_segments(south, hour), d_s - limit - f_s)
        flow = limit
        prices = {"north": price_nc, "central": price_nc, "south": price_s}
        if limit > 0:
            eta_ns = price_s - price_nc
        else:
            eta_sn = price_nc - price_s
    else:
        take_s = d_s - flow - f_s
        take_nc = d_nc + flow - f_nc
        prices = {a: price for a in AREA.values()}
    gen = {"south": f_s + take_s}
    # North and Central take their shares of the North+Central generation by what each offered
    q_n = sum(min(max((prices["north"] - p) / m, 0.0), w) for u in nc if u.region == "North"
              for w, p, m in [(s.width, s.price, s.slope) for s in u.curve(hour, 0.0).segments(u.floor, u.cap)])
    f_n = sum(u.floor for u in nc if u.region == "North")
    gen["north"] = min(f_n + q_n, f_nc + take_nc)
    gen["central"] = f_nc + take_nc - gen["north"]
    w_nc = (demand["north"] + demand["central"]) / sum(demand.values())
    mec = w_nc * prices["north"] + (1 - w_nc) * prices["south"]
    return HourTruth(prices, gen, flow, eta_ns, eta_sn, mec)


@dataclass
class DayWorld:
    day: dt.date
    stack: MaskedDay
    aggregates: pd.DataFrame
    truth_on: dict
    hours_truth: dict[int, HourTruth]
    demand: dict[int, dict[str, float]]
    mec: dict[int, float]
    mec_post: dict[int, float]
    mu: np.ndarray  # 24 x K transmission duals
    eta_ns: np.ndarray
    eta_sn: np.ndarray
    fleet: tuple = ()


@dataclass
class World:
    days: list[DayWorld]
    nodes: list[tuple[str, str]]  # (name, region)
    mlsf: np.ndarray
    sf: np.ndarray
    side: np.ndarray  # 1 for North/Central nodes
    w_nc: float
    hub_members: tuple[str, ...] = ()
    units: list[Unit] = field(default_factory=list)

    @property
    def dates(self) -> list[dt.date]:
        return [d.day for d in self.days]


def _nodes() -> tuple[list[tuple[str, str]], tuple[str, ...]]:
    out, hub = [], []
    for i in range(18):
        region = REGIONS[i % 3]
        name = f"SYN.{region[:1]}{i:02d}"
        out.append((name, region))
        if region == "Central" and len(hub) < 4:
            hub.append(name)
    return out, tuple(hub)


def _regional_targets(units, total, hour):
    """The hidden commitment: each region's priority list up to its need (North and Central carry more margin, so
    they can export up to the RDT limit in the hours South offers dear)."""
    chosen = {}
    for region in REGIONS:
        area = AREA[region]
        if 16 <= hour <= 21:  # South short by almost the limit; North and Central have the room to send it
            need = SHARES[area] * total + (-RDT_REACH + 100.0 if region == "South" else (RDT_REACH + 400.0) * SHARES[area] / NC_SHARE)
        else:
            need = 1.07 * SHARES[area] * total
        mine = sorted((u for u in units if u.region == region), key=lambda u: u.order)
        cum, on = 0.0, []
        for u in mine:
            if cum >= need and not u.must_run:
                continue
            on.append(u)
            cum += u.cap
        chosen[region] = on
    return [u for r in REGIONS for u in chosen[r]]


def build(seed: int = 7, days: int = 2, n: int = 36, noise: float = 0.01) -> World:
    rng = np.random.default_rng(seed)
    units = _units(rng, n)
    fleet_cap = sum(u.cap for u in units)
    nodes, hub = _nodes()
    N = len(nodes)
    mlsf = np.round(rng.uniform(-0.05, 0.08, N), 4)
    sf = np.round(rng.uniform(-0.4, 0.4, (N, len(_CONSTRAINTS))), 4)
    side = np.array([0.0 if r == "South" else 1.0 for _, r in nodes])
    w_nc = SHARES["north"] + SHARES["central"]
    ns = float(value("rdt.limit.north_to_south", START))
    sn = float(value("rdt.limit.south_to_north", START))
    out = []
    for d in range(days):
        day = START + dt.timedelta(days=d)
        drng = np.random.default_rng(seed + 100 + d)
        shape = 0.62 + 0.26 * np.exp(-((np.array(HOURS) - 18.0) / 5.5) ** 2) + 0.05 * np.exp(-((np.array(HOURS) - 9.0) / 3.0) ** 2)
        total = 0.8 * fleet_cap * shape / shape.max() * float(drng.uniform(0.97, 1.0))
        truth_on, hour_truth, demand, rows = {}, {}, {}, []
        measure = np.random.default_rng(seed + 200 + d)
        for h, tot in zip(HOURS, total):
            on = _regional_targets(units, float(tot), h)
            dem = {a: float(tot) * s for a, s in SHARES.items()}
            ht = _clear(on, dem, h, ns, sn)
            hour_truth[h] = ht
            demand[h] = dem
            for u in units:
                truth_on[(u.code, 0), h] = u in on
            for region in REGIONS:
                a = AREA[region]
                cap = sum(u.cap for u in on if u.region == region)
                rows.append({"hour": h, "area": region, "demand": dem[a],
                             "capacity_available": round(cap * (1.0 + measure.normal(0.0, noise))),
                             "generation": round(ht.generation[a] * (1.0 + measure.normal(0.0, noise / 4))),
                             "net_interchange": round(ht.generation[a] - dem[a])})
        offers = []
        for u in units:
            for h in HOURS:
                offers.append(MaskedOffer(u.code, h, u.curve(h, _premium(u.region, h)), area=u.region, eco_min=u.floor,
                                          eco_max=u.cap, status="must_run" if u.must_run else "free"))
        stack = MaskedDay(day, HOURS, tuple(offers))
        T = len(HOURS)
        mu = np.zeros((T, len(_CONSTRAINTS)))
        for k in range(len(_CONSTRAINTS)):
            for t in range(T):
                if (t + k) % 4 == 0 or (t * (k + 1)) % 9 == 2:
                    mu[t, k] = round(float(drng.uniform(4.0, 60.0)), 2)
        mu[PENALTY_HOUR - 1, 2] = 700.0
        for t in (10, 14):  # hours with no transmission constraint: uncongested unless the RDT binds
            mu[t] = 0.0
        eta_ns = np.round(np.array([hour_truth[h].eta_ns for h in HOURS]), 2)
        eta_sn = np.round(np.array([hour_truth[h].eta_sn for h in HOURS]), 2)
        mec = {h: round(hour_truth[h].mec, 2) for h in HOURS}
        post = {h: round(mec[h] + (ELMP_LIFT if h in ELMP_HOURS else 0.0), 2) for h in HOURS}
        fleet = tuple(FleetUnit(f"plant-{i}", "eia860", round(u.cap, 0), area=AREA[u.region])
                      for i, u in enumerate(units))
        out.append(DayWorld(day, stack, pd.DataFrame(rows), truth_on, hour_truth, demand, mec, post, mu, eta_ns, eta_sn, fleet))
    return World(out, nodes, mlsf, sf, side, w_nc, hub, units)


# ---- MISO-format files ---------------------------------------------------------------------------------------------
def _prices(w: World, d: DayWorld, post: bool = False):
    """(MEC by hour, MLC, MCC): N x 24 arrays of the published components, rounded to the cent."""
    mec = np.array([(d.mec_post if post else d.mec)[h] for h in HOURS])
    T, N = len(HOURS), len(w.nodes)
    mlc = np.round(-w.mlsf[None, :] * mec[:, None], 2)
    mcc = -d.mu @ w.sf.T
    mcc = mcc - (w.side - w.w_nc)[None, :] * d.eta_ns[:, None] + (w.side - w.w_nc)[None, :] * d.eta_sn[:, None]
    return mec, mlc, np.round(mcc, 2)


def lmp_file(w: World, d: DayWorld, source: str) -> tuple[str, bytes]:
    post = source == "da_expost_lmp"
    fmt = _n
    title = {"da_exante_lmp": "Day Ahead Market ExAnte LMPs", "da_expost_lmp": "Day Ahead Market ExPost LMPs",
             "rt_lmp_final": "Real Time Final Market LMPs"}[source]
    lines = [f"{title},{MARK}", _mdy(d.day), "", ",,,All Hours-Ending are Eastern Standard Time (EST)",
             "Node,Type,Value," + ",".join(f"HE {h}" for h in HOURS)]
    mec, mlc, mcc = _prices(w, d, post)
    members = [i for i, (n, _) in enumerate(w.nodes) if n in w.hub_members]
    hub_mlc, hub_mcc = np.round(mlc[:, members].mean(axis=1), 2), np.round(mcc[:, members].mean(axis=1), 2)
    table = [(n, "Gennode", np.round(mec + mlc[:, i] + mcc[:, i], 2), mcc[:, i], mlc[:, i]) for i, (n, _) in enumerate(w.nodes)]
    table.append((HUB, "Hub", np.round(mec + hub_mlc + hub_mcc, 2), hub_mcc, hub_mlc))
    for value_name, pick in (("LMP", 2), ("MCC", 3), ("MLC", 4)):
        for row in table:
            lines.append(f"{row[0]},{row[1]},{value_name}," + ",".join(fmt(v) for v in row[pick]))
    return f"{d.day:%Y%m%d}_{source}.csv", _csv(lines)


def bc_file(d: DayWorld) -> tuple[str, bytes]:
    published = d.day - dt.timedelta(days=1)
    rows = [["Binding Constraints Report - Day-Ahead Market", MARK], [f"Market Date: {_mdy2(d.day)}"],
            [f"Publish Date: {_mdy2(published)}"], _BC_HEAD]
    for t, he in enumerate(HOURS):
        for k, (cid, name, branch, ctg) in enumerate(_CONSTRAINTS):
            if d.mu[t, k] > 0:
                rows.append([None, float(cid), name, branch, ctg, f"{he:02d}", -float(d.mu[t, k]), None, 0.0, *_CURVE])
    return f"{published:%Y%m%d}_da_bc.xls", xls(rows)


def pbc_file(d: DayWorld) -> tuple[str, bytes]:
    published = d.day - dt.timedelta(days=1)
    lines = [f"Day-Ahead Binding Sub-Regional Power Balance Constraints,{MARK}", f"Published Date {_mdy2(published)}",
             f"Market Date {_mdy2(d.day)}", "", PBC_HEAD]
    midnight = dt.datetime(d.day.year, d.day.month, d.day.day)
    for t, he in enumerate(HOURS):
        stamp = midnight + dt.timedelta(hours=he)
        if d.eta_ns[t] > 0:
            lines.append(pbc_line(stamp, RDT_NS, f"-{d.eta_ns[t]:.2f}", "MW,0,40,60,500,,,,"))
        if d.eta_sn[t] > 0:
            lines.append(pbc_line(stamp, RDT_SN, f"-{d.eta_sn[t]:.2f}", "MW,0,40,50,500,,,,"))
    return f"{published:%Y%m%d}_da_pbc.csv", _csv(lines)


def _file(archive: Path, product: str, day: dt.date, name: str, data: bytes) -> Path:
    folder = archive / product / day.isoformat()
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_bytes(data)
    return folder / name


def write(world: World, archive: Path, masked: Path, *, packages: bool = True, registry: bool = True) -> None:
    """File the world in the archive's layout (`<archive>/<product>/<day>/<name>`), the DA reports under their publish
    day, and each day's masked-supply package."""
    for d in world.days:
        for source, product in (("da_exante_lmp", "da_exante_lmp"), ("da_expost_lmp", "da_expost_lmp"),
                                ("rt_lmp_final", "rt_lmp")):
            name, data = lmp_file(world, d, source)
            _file(archive, product, d.day, name, data)
        prev = d.day - dt.timedelta(days=1)
        name, data = bc_file(d)
        _file(archive, "da_bc", prev, name, data)
        name, data = pbc_file(d)
        _file(archive, "da_pbc", prev, name, data)
        if packages:
            package.write_day(masked, d.stack, d.aggregates)
    if registry:
        _registry(world, archive / "nodes")
    (archive / SYNTHETIC_FILE).write_text("the synthetic MISO world of the tests and the benchmark: its prices, nodes and days are "
                                          "invented; parameters and terms stay real, cited\n")


def _registry(world: World, folder: Path) -> None:
    """The hub's members, in `chatlmp_markets.nodes.registry`'s format (a person supplies the real ones)."""
    from chatlmp_markets.nodes.registry import AGGREGATE_COLUMNS, MEMBERSHIP_COLUMNS, NODE_COLUMNS

    folder.mkdir(parents=True, exist_ok=True)
    first = world.dates[0].isoformat()

    def table(name, columns, rows):
        with (folder / name).open("w", newline="") as f:
            writer = csv.DictWriter(f, columns)
            writer.writeheader()
            writer.writerows(rows)

    table("nodes.csv", NODE_COLUMNS, [{"id": n, "kind": "bus", "effective_from": first, "source": "synthetic"}
                                      for n in world.hub_members])
    table("aggregates.csv", AGGREGATE_COLUMNS, [{"id": HUB, "kind": "hub", "rule": "equal", "effective_from": first,
                                                 "source": "synthetic"}])
    table("memberships.csv", MEMBERSHIP_COLUMNS, [{"aggregate": HUB, "node": n, "effective_from": first,
                                                   "source": "synthetic"} for n in world.hub_members])
