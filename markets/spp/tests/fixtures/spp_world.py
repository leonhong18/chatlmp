"""A synthetic SPP operating world with known answers, written as SPP-format files (no real market file is copied).

Two balancing areas (SWPP, SWPW), a hidden commitment of masked offers split between the areas by public fleet shares, a
West DC Tie limit (the 310 MW East-West transfer), hubs of equal-weight pnodes, and binding constraints, one of them
VRL-priced and one M2M-coordinated. Because the world is known, every rung has an exact answer:

- E0: LMP = MEC + MLC + MCC on every row; the hubs average their pnodes.
- E1: the shift factors `SF` and the loss factors `MLSF` the components were built from.
- E2: `published_smp`, a two-area merit-order clearing by a separate walk of the on-offers (not `clearing.Problem`, so the
  rung is not marking its own homework), with the true commitment in `truth`.

The MW of masked offers split by `SHARES` exactly as the placed copper plate spreads them, so the rung can recover them.
"""
from __future__ import annotations

import csv
import io
import math
import random
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from chatlmp_markets.data import SYNTHETIC_FILE

CPT = ZoneInfo("America/Chicago")
UTC = timezone.utc
AREAS = ("SWPP", "SWPW")
SHARES = {"SWPP": 0.86, "SWPW": 0.14}
TIE_LIMIT = 310.0  # Miles City 155 + Stegall 155 East-West (dc_tie.*): the same MW the Market carries
FIXED = {"SWPP": 50.0, "SWPW": -20.0}  # external schedules, net export
# Monday and Tuesday, so "peak" hours exist; the earliest days the market builds, away from a DST change.
DAYS = (date(2026, 11, 9), date(2026, 11, 10))
BUSES = {"SWPP": ["SYNB_E1", "SYNB_E2", "SYNB_E3", "SYNB_E4"], "SWPW": ["SYNB_W1", "SYNB_W2"]}
HUB = {"SPPNORTH_HUB": ["SYNB_E1", "SYNB_E2"], "SPPSOUTH_HUB": ["SYNB_E3", "SYNB_E4"], "SWPW_HUB": ["SYNB_W1", "SYNB_W2"]}
HUB_AREA = {"SPPNORTH_HUB": "SWPP", "SPPSOUTH_HUB": "SWPP", "SWPW_HUB": "SWPW"}
MLSF = {"SYNB_E1": 0.02, "SYNB_E2": -0.015, "SYNB_E3": 0.03, "SYNB_E4": -0.01, "SYNB_W1": 0.025, "SYNB_W2": -0.02}
CONSTRAINTS = ["SYNLINE_A@SYNSTN<C1>", "SYNLINE_B@SYNSTN<C2>", "SYNFLOWGATE9"]
SF = {
    "SYNB_E1": [0.30, 0.05, 0.10], "SYNB_E2": [-0.10, 0.25, -0.05], "SYNB_E3": [0.05, -0.20, 0.15],
    "SYNB_E4": [-0.25, 0.10, -0.15], "SYNB_W1": [0.20, 0.00, 0.05], "SYNB_W2": [-0.15, 0.15, 0.00],
}
VRL_HOUR = 14  # hour whose first constraint is relaxed at the $1,500 VRL
M2M_NERC = "9901"  # SYNFLOWGATE9's NERC id on the M2M list


def ends(day: date, seconds: int) -> list[datetime]:
    start = datetime(day.year, day.month, day.day, tzinfo=CPT).astimezone(UTC)
    nxt = day + timedelta(days=1)
    stop = datetime(nxt.year, nxt.month, nxt.day, tzinfo=CPT).astimezone(UTC)
    out, t = [], start + timedelta(seconds=seconds)
    while t <= stop:
        out.append(t)
        t += timedelta(seconds=seconds)
    return out


def us(t: datetime, local: bool = False) -> str:
    return (t.astimezone(CPT) if local else t).strftime("%m/%d/%Y %H:%M:%S")


def write(root: Path, name: str, header: list[str], rows: list[list]) -> Path:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(header)
    for r in rows:
        w.writerow(["" if v is None else v for v in r])
    p = root / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(buf.getvalue(), encoding="utf-8")
    return p


@dataclass(frozen=True)
class Code:
    code: str
    blocks: tuple[tuple[float, float], ...]  # (cumulative MW, $/MWh), rising

    @property
    def cap(self) -> float:
        return self.blocks[-1][0]

    @property
    def mean_price(self) -> float:
        prev, tot = 0.0, 0.0
        for mw, p in self.blocks:
            tot += (mw - prev) * p
            prev = mw
        return tot / self.cap


def make_codes(seed: int = 7, n: int = 42) -> list[Code]:
    rng = random.Random(seed)
    out = []
    for i in range(n):
        base = 14.0 + i * 1.3 + rng.uniform(-0.4, 0.4)
        cap = round(rng.uniform(160.0, 420.0), 1)
        first = round(cap * rng.uniform(0.45, 0.75), 1)
        out.append(Code(f"1_SYN{i:02d}", ((first, round(base, 2)), (cap, round(base + rng.uniform(0.4, 1.2), 2)))))
    return out


def merit_price(segments: list[tuple[float, float]], mw: float) -> tuple[float, float]:
    """(marginal price, MW served) walking price-sorted (MW, $/MWh) segments up to `mw`."""
    done = 0.0
    last = segments[0][1]
    for width, price in sorted(segments, key=lambda s: s[1]):
        last = price
        if done + width >= mw - 1e-9:
            return price, mw
        done += width
    return last, done


def segments(codes: list[Code], share: float) -> list[tuple[float, float]]:
    out = []
    for c in codes:
        prev = 0.0
        for mw, p in c.blocks:
            out.append(((mw - prev) * share, p))
            prev = mw
    return out


def two_area(codes: list[Code], demand: dict[str, float]) -> tuple[dict[str, float], float]:
    """Each area's published MEC and the East-to-West tie flow: one price while the tie has room, else each area
    clears on its own with the tie at its limit."""
    east, west = "SWPP", "SWPW"
    seg_e, seg_w = segments(codes, SHARES[east]), segments(codes, SHARES[west])
    lam, _ = merit_price(seg_e + seg_w, demand[east] + demand[west])
    gen_east = sum(w for w, p in seg_e if p < lam - 1e-9) + sum(w for w, p in seg_e if abs(p - lam) <= 1e-9) * _frac(
        seg_e + seg_w, demand[east] + demand[west], lam)
    flow = gen_east - demand[east]
    if abs(flow) <= TIE_LIMIT + 1e-9:
        return {east: lam, west: lam}, flow
    f = math.copysign(TIE_LIMIT, flow)
    pe, _ = merit_price(seg_e, demand[east] + f)
    pw, _ = merit_price(seg_w, demand[west] - f)
    return {east: pe, west: pw}, f


def _frac(segs, mw: float, lam: float) -> float:
    """The share of the marginal price's MW that clears at `lam` (equal shares of a marginal block in both areas)."""
    below = sum(w for w, p in segs if p < lam - 1e-9)
    at = sum(w for w, p in segs if abs(p - lam) <= 1e-9)
    return 0.0 if at <= 0 else min(max((mw - below) / at, 0.0), 1.0)


@dataclass
class Hour:
    hour: int
    interval_end: datetime
    on: list[Code]
    demand: dict[str, float]
    mec: dict[str, float]
    flow: float
    mu: list[float]


@dataclass
class World:
    root: Path
    codes: list[Code]
    days: tuple[date, ...]
    hours: dict[date, list[Hour]] = field(default_factory=dict)
    truth: dict[date, dict[tuple[tuple[str, int], int], bool]] = field(default_factory=dict)


def _load(day: date, hour: int) -> dict[str, float]:
    shape = 1.0 + 0.28 * math.sin((hour - 7) * math.pi / 13) if 7 <= hour <= 20 else 0.92
    jitter = 1.0 + 0.012 * ((day.toordinal() * 13 + hour * 7) % 7 - 3)
    east = round(6100.0 * shape * jitter, 1)
    west = round(980.0 * shape * (1.0 + 0.30 * math.sin(hour / 3.0)), 1)  # swings, so the tie binds in some hours
    return {"SWPP": east, "SWPW": west}


def _mu(hour: int) -> list[float]:
    """Published shadow prices per constraint: the first relaxed at the $1,500 VRL at `VRL_HOUR`, none in idle hours."""
    if hour in (2, 3, 4, 15):
        return [0.0, 0.0, 0.0]
    a = 6.0 + (hour * 5 % 9) * 2.5
    b = 3.0 + (hour * 7 % 11) * 1.75 if hour % 3 else 0.0
    c = (hour * 3 % 7) * 4.0 if hour % 2 else 0.0
    return [1500.0 if hour == VRL_HOUR else round(a, 2), round(b, 2), round(c, 2)]


def build(root: Path, seed: int = 7) -> World:
    """Write every file of the world under `root` and return the truth."""
    root.mkdir(parents=True, exist_ok=True)
    (root / SYNTHETIC_FILE).write_text("the SPP test world from tests/fixtures/spp_world.py: every price and flow is invented\n",
                                       encoding="utf-8")
    codes = make_codes(seed)
    world = World(root, codes, DAYS)
    order = sorted(codes, key=lambda c: c.mean_price)
    for day in DAYS:
        times = ends(day, 3600)
        hours, truth = [], {}
        for i, t in enumerate(times):
            h = i + 1
            d = _load(day, h)
            need = (d["SWPP"] + d["SWPW"] + FIXED["SWPP"] + FIXED["SWPW"]) * 1.2 + 500
            on, cap = [], 0.0
            for c in order:
                if cap < need:
                    on.append(c)
                    cap += c.cap
            for c in codes:
                truth[((c.code, 0), h)] = c in on
            plate = {a: d[a] + FIXED[a] for a in AREAS}  # the plate's fixed schedules add to the area's demand
            mec, flow = two_area(on, plate)
            hours.append(Hour(h, t, on, d, mec, flow, _mu(h)))
        world.hours[day] = hours
        world.truth[day] = truth
        _write_day(world, day, hours)
    _write_static(world)
    return world


def price_row(hour: Hour, bus: str, area: str) -> tuple[float, float, float, float]:
    """(LMP, MEC, MLC, MCC) of a bus at one hour, on the published 0.0001 grid: MCC = -sum(SF * mu), MLC = -MLSF * MEC."""
    mec = round(hour.mec[area], 4)
    mlc = round(-MLSF[bus] * hour.mec[area], 4)
    mcc = round(-sum(s * m for s, m in zip(SF[bus], hour.mu)), 4)
    return round(mec + mlc + mcc, 4), mec, mlc, mcc


def hub_row(hour: Hour, hub: str) -> tuple[float, float, float, float]:
    rows = [price_row(hour, b, HUB_AREA[hub]) for b in HUB[hub]]
    mec, mlc, mcc = (round(sum(r[k] for r in rows) / len(rows), 4) for k in (1, 2, 3))
    return round(mec + mlc + mcc, 4), mec, mlc, mcc


def f4(x: float) -> str:
    return f"{x:.4f}"


def _lmp_rows(hours: list[Hour], by_location: bool) -> list[list]:
    rows = []
    for hr in hours:
        for area, buses in BUSES.items():
            baa = "SPP" if area == "SWPP" else "SWPW"
            for b in buses:
                p = price_row(hr, b, area)
                rows.append([us(hr.interval_end, True), us(hr.interval_end), baa, *([b] if by_location else []), b,
                             *(f4(v) for v in (p[0], p[2], p[3], p[1]))])
        if by_location:
            for hub in HUB:
                baa = "SPP" if HUB_AREA[hub] == "SWPP" else "SWPW"
                p = hub_row(hr, hub)
                rows.append([us(hr.interval_end, True), us(hr.interval_end), baa, hub, hub, *(f4(v) for v in (p[0], p[2], p[3], p[1]))])
    return rows


def _constraint_rows(hours: list[Hour], rt: bool) -> list[list]:
    rows = []
    for hr in hours:
        for name, mu, nerc in zip(CONSTRAINTS, hr.mu, ("", "", M2M_NERC)):
            if mu == 0.0:
                continue
            common = [us(hr.interval_end, True), us(hr.interval_end), name, "FG" if nerc else "MA", nerc]
            if rt:
                rows.append(common + ["", "BINDING", f4(-mu), "SYN MON", "SYN CONT", "400", "380.5", "390", "E"])
            else:
                rows.append(common + ["BINDING", f4(-mu), "SYN MON", "SYN CONT", "CTG1", "E"])  # SPP posts -mu
    return rows


def _rt_hours(hours: list[Hour]) -> list[Hour]:
    """Five-minute intervals repeating each hour's prices, so RT files exist in their exact format."""
    out = []
    for hr in hours:
        for k in range(12):
            out.append(Hour(hr.hour, hr.interval_end - timedelta(minutes=5 * (11 - k)), hr.on, hr.demand, hr.mec, hr.flow, hr.mu))
    return out


def _write_day(w: World, day: date, hours: list[Hour]) -> None:
    root = w.root
    d = day.strftime("%Y%m%d")
    lmp_h = ["Interval", "GMTIntervalEnd", "BAA", "Settlement Location", "Pnode", "LMP", "MLC", "MCC", "MEC"]
    bus_h = ["Interval", "GMTIntervalEnd", "BAA", "Pnode", "LMP", "MLC", "MCC", "MEC"]
    write(root, f"da/DA-LMP-SL-{d}0100.csv", lmp_h, _lmp_rows(hours, True))
    write(root, f"da/DA-LMP-B-{d}0100.csv", bus_h, _lmp_rows(hours, False))
    rt = _rt_hours(hours)
    write(root, f"rt/RTBM-LMP-DAILY-SL-{d}.csv", lmp_h, _lmp_rows(rt, True))
    write(root, f"rt/RTBM-LMP-DAILY-BUS-{d}.csv", bus_h, _lmp_rows(rt, False))
    bc_h = ["Interval", "GMTIntervalEnd", "Constraint Name", "Constraint Type", "NERCID", "State", "Shadow Price",
            "Monitored Facility", "Contingent Facility", " Contingency Name", "Interconnect"]
    write(root, f"da/DA-BC-{d}0100.csv", bc_h, _constraint_rows(hours, False))
    rt_bc_h = ["Interval", "GMTIntervalEnd", "Constraint Name", "Constraint Type", "NERCID", "TLR Level", "State",
               "Shadow Price", "Monitored Facility", "Contingent Facility", "Source Limit", "Real Time Effective Limit",
               "Initial Effective Limit", "Interconnect"]
    write(root, f"rt/RTBM-DAILY-BC-{d}.csv", rt_bc_h, _constraint_rows(rt, True))
    # market clearing per BAA: cleared demand is the plate demand; generation balances it with the schedules and tie.
    mc_h = ["Interval", "GMTIntervalEnd", "BAA", "Generation", "Cleared DR", "Cleared Demand Bid", "Cleared Fixed Demand Bid",
            "Cleared Virtual Bid", "Cleared Virtual Offer", "Total Demand", "NSI", "SMP", "Min LMP", "Max LMP", "RegUP", "RegDN",
            "RampUP", "RampDN", "UncUP", "Spin", "Supp", "Capacity Available", "Fixed Obligation", "Net Capacity",
            "Curtailed Fixed Demand Bid"]
    rows = []
    ties = []
    for hr in hours:
        for tie in ("MILES_CITY", "STEGALL"):  # one row per direction; the MW is signed east to west
            ties.append([tie, us(hr.interval_end), f"{max(hr.flow, 0.0) / 2:.3f}", "0.0000", "EW"])
            ties.append([tie, us(hr.interval_end), f"{min(hr.flow, 0.0) / 2:.3f}", "0.0000", "WE"])
        for a in AREAS:
            baa = "SPP" if a == "SWPP" else "SWPW"
            cap = SHARES[a] * sum(c.cap for c in hr.on)
            out = hr.flow if a == "SWPP" else -hr.flow
            nsi = FIXED[a] + out
            gen = hr.demand[a] + FIXED[a] + out
            rows.append([us(hr.interval_end, True), us(hr.interval_end), baa, f"{gen:.3f}", "0", "0", f"{hr.demand[a]:.3f}", "0", "0",
                         f"{hr.demand[a]:.1f}", f"{nsi:.1f}", f4(hr.mec[a]), "0", "0",
                         f"{30.0 * SHARES[a]:.1f}", f"{20.0 * SHARES[a]:.1f}", "0", "0", "0", f"{40.0 * SHARES[a]:.1f}", "0",
                         f"{cap:.3f}", "0", "0", "0"])
    write(root, f"da/DA-MC-{d}0100.csv", mc_h, rows)
    write(root, f"da/DA-DC-TIEFLOW-{d}.csv", ["DC TIE NAME", "HOUR END", "MW", "SHADOW PRICE", "DIRECTION"], ties)
    # the masked file: every code, every hour (the idle ones too); nothing but curves.
    off_h = ["CPTHourEnd", "GMTHourEnd", "RCode"] + [c for i in range(1, 11) for c in (f"MW{i}", f"Price{i}")] + ["Use_Bid_Slope"]
    off_rows = []
    for hr in hours:
        for c in w.codes:
            cells = [us(hr.interval_end, True), us(hr.interval_end), c.code]
            for k in range(10):
                if k < len(c.blocks):
                    cells += [f"{c.blocks[k][0]:.3f}", f"{c.blocks[k][1]:.2f}"]
                else:
                    cells += ["", ""]
            off_rows.append(cells + ["0"])
    write(root, f"offers/DA-ENERGY-OFFERS-{d}0100.csv", off_h, off_rows)
    write(root, f"m2m/M2M-Current-Flowgate-List-{d}.csv", ["NERCID", "Constraint Name", "Monitoring RTO", "NON Monitoring RTO"],
          [[M2M_NERC, CONSTRAINTS[2], "MISO", "SWPP"]])


def _write_static(w: World) -> None:
    rows = []
    for hub, members in HUB.items():
        baa = "SPP" if HUB_AREA[hub] == "SWPP" else "SWPW"
        rows += [[hub, f"{hub}_P", b, "1", "HUB", baa] for b in members]
    write(w.root, "registry/Hub_Definitions.csv", ["Settlement Location Name", "Parent PNode", "Child PNode", "Weighting Factor",
                                                   "Settlement Location Type", "BAA"], rows)
    write(w.root, "spp-fleet.csv", ["id", "source", "capacity_mw", "area", "status"],
          [["u_e", "eia860", SHARES["SWPP"] * 1000, "SWPP", "operating"],
           ["u_w", "market_list", SHARES["SWPW"] * 1000, "SWPW", "operating"]])
