"""A synthetic NYISO market in NYISO's file formats (format facts only), in the filed layout (`files.py`), with a known
answer (no NYISO data; every PTID is an invented seven-digit id).

    world = build(tmp_path)     # writes the files under `tmp_path`, returns the truth

What is known, and what each rung should find:
- **E0.** `LBMP = λ_R + loss - posted congestion` to the cent at every row of every file, and each zone is a known
  weighted mean of its generator buses, component by component. Two RTD-CAM intervals are irregular.
- **E1.** Every posted congestion is `Σ_k GF_ik · μ_k` and every posted constraint cost is `-μ_k`, with `GF` known;
  some hours bind one constraint alone, so the read-off works.
- **E2.** Hidden units with masked bids, committed by a priority list plus per-unit noise. `demand` and the interface
  flows give `generation = demand + net export`; the published reference price is the merit-order price of the
  committed units, so a re-clear on the right commitment reproduces it.

Days: two ordinary days of July 2026 (their bids are released) and the fall-back day 2026-11-01, E0 only.
"""
from __future__ import annotations

import io
import math
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
from chatlmp_markets.data import SYNTHETIC_FILE

from fixtures import make_fixtures as MF

DAYS = (date(2026, 7, 14), date(2026, 7, 15))
FALL = date(2026, 11, 1)
ZONES = (("WEST", 1990601), ("CENTRL", 1990603), ("CAPITL", 1990606), ("N.Y.C.", 1990610))  # invented PTIDs
# The other NYCA zones, named in the bid-load file only (zero MW), as a real file names all eleven.
QUIET_ZONES = (("GENESE", 1990602), ("NORTH", 1990604), ("MHK VL", 1990605), ("HUD VL", 1990607), ("MILLWD", 1990608),
               ("DUNWOD", 1990609), ("LONGIL", 1990611))
ZONE_OF = {g: z for z, gs in (("WEST", (0, 1, 2)), ("CENTRL", (3, 4)), ("CAPITL", (5, 6)), ("N.Y.C.", (7, 8, 9)))
           for g in gs}
GENS = tuple((f"SYNTH GEN_{i:02d}", 1910100 + i) for i in range(10))
REF = MF.REF
CONSTRAINTS = (("SYNTHC   345 SYNTHD   345 1", 1990201, " BASE CASE"),
               ("SYNTHE   230 SYNTHF   230 1", 1990202, "SYNTH CTG 7"))
# hour of day (local) the constraints bind: (constraint 0, constraint 1) -> μ per hour
BINDING = {9: (18.0, 0.0), 10: (22.0, 0.0), 11: (26.0, 0.0), 12: (30.0, 0.0),
           13: (0.0, 16.0), 14: (0.0, 24.0), 15: (0.0, 31.0), 17: (15.0, 12.0), 18: (20.0, 14.0)}
NSEED = 7
NUNITS = 42
SPIN_REQUIREMENT_HEADROOM = 1300.0


def _key(i: int) -> str:
    return f"{CONSTRAINTS[i][0]} / {CONSTRAINTS[i][2].strip()}"


@dataclass
class Unit:
    code: str
    cap: float
    floor: float
    blocks: tuple[tuple[float, float], ...]  # (end MW, $/MWh)
    no_load: float
    start_up: float
    min_up: int
    must_run: bool
    order: float


def units(seed: int = NSEED, n: int = NUNITS) -> list[Unit]:
    """`n` masked units with block curves, a must-run base unit first. The codes say nothing about the order."""
    rng = np.random.default_rng(seed)
    codes = [f"{x:08d}" for x in rng.choice(90000000, size=n, replace=False) + 10000000]
    out = []
    for i in range(n):
        cap = float(round(rng.uniform(120.0, 700.0) + (0.0 if i else 250.0), 1))
        floor = float(round(cap * rng.uniform(0.25, 0.45), 1))
        base = float(rng.uniform(16.0, 72.0))
        steps = int(rng.integers(3, 6))
        mw = np.linspace(floor, cap, steps + 1)[1:]
        prices = np.round(base + np.cumsum(rng.uniform(0.3, 2.6, steps)), 2)
        blocks = tuple((float(round(m, 1)), float(p)) for m, p in zip(mw, prices))
        out.append(Unit(codes[i], cap, floor, blocks, float(round(rng.uniform(100.0, 900.0), 2)),
                        float(round(rng.uniform(500.0, 4000.0), 2)), int(rng.integers(2, 5)), i == 0,
                        base + float(rng.normal(0.0, 1.6))))
    return out


@dataclass
class World:
    root: Path
    units: list[Unit]
    gf: dict[str, dict[str, float]]  # constraint key -> location -> GF
    df: dict[str, float]             # location -> delivery factor
    zone_weights: dict[str, dict[str, float]]
    lam: dict[tuple[date, int], float]                 # (day, hour label) -> λ_R of the truth
    commitment: dict[tuple[str, date, int], bool]      # (code, day, hour label) -> on
    demand: dict[tuple[date, int], float]
    net_export: dict[tuple[date, int], float]
    mu: dict[int, tuple[float, ...]] = field(default_factory=dict)
    proxies: tuple[tuple[str, int], ...] = ()              # extra generator-file rows (proxy buses; agent_world.py)
    ext_zones: dict[str, tuple[int, str]] = field(default_factory=dict)  # external zone -> (PTID, the proxy it copies)


# ---- the world ---------------------------------------------------------------------------------------------------
def _on_commitment(us: list[Unit], load: float, on: dict[int, bool], up: dict[int, int]) -> dict[int, bool]:
    order = sorted(range(len(us)), key=lambda i: us[i].order)
    decided = {i: on.get(i, False) and up.get(i, 0) > 0 for i in range(len(us))}
    cap = sum(us[i].cap for i, v in decided.items() if v)
    for i in order:
        if cap >= load + SPIN_REQUIREMENT_HEADROOM:
            break
        if not decided[i]:
            decided[i] = True
            cap += us[i].cap
    for i in range(len(us)):
        if us[i].must_run:
            decided[i] = True
    return decided


def _merit(us: list[Unit], on: dict[int, bool], load: float) -> tuple[float, dict[int, float]]:
    """Dispatch at the floors, then in merit order of the blocks; returns the marginal price and the MW."""
    dispatch = {i: us[i].floor for i, v in on.items() if v}
    left = load - sum(dispatch.values())
    pieces = []
    for i, v in on.items():
        if not v:
            continue
        start = us[i].floor
        for end, price in us[i].blocks:
            if end > start + 1e-9:
                pieces.append((price, end - start, i))
                start = end
    pieces.sort()
    price = pieces[0][0] if pieces else 0.0
    for p, w, i in pieces:
        if left <= 1e-9:
            break
        take = min(w, left)
        dispatch[i] += take
        left -= take
        price = p
    return price, dispatch


def _lam_rt(t: datetime) -> float:
    return round(30 + 8 * math.sin(MF.local(t).hour / 3.0) + (t.timestamp() % 311) / 311, 2)


def _demand(h: int, day_idx: int) -> float:
    return float(round(5200 + 1900 * math.sin((h - 6) / 24 * 2 * math.pi) + 60 * day_idx, 0))


def _net_export(h: int) -> float:
    return float(-320 - 25 * ((h * 3) % 7))


def build(root: str | Path, *, seed: int = NSEED, n: int = NUNITS, proxies: tuple = (), ext_zones: dict | None = None) -> World:
    """Write the world under `root` and return the truth. `proxies` and `ext_zones` add proxy-bus rows to the
    generator files and external zones that copy them to the zonal files (tests/fixtures/agent_world.py)."""
    root = Path(root)
    rng = np.random.default_rng(seed + 1)
    locs = [REF[0], *[n_ for n_, _ in GENS], *[z for z, _ in ZONES]]
    gf = {_key(i): {} for i in range(len(CONSTRAINTS))}
    for k in gf:
        for g, _ in GENS:
            gf[k][g] = float(round(rng.uniform(-0.45, 0.45), 4))
    df = {n_: float(round(rng.uniform(0.96, 1.05), 4)) for n_, _ in GENS}
    zone_weights = {}
    for z, _ in ZONES:
        members = [GENS[g][0] for g, zn in ZONE_OF.items() if zn == z]
        w = rng.uniform(0.2, 1.0, len(members))
        zone_weights[z] = {m: float(round(x / w.sum(), 4)) for m, x in zip(members, w)}
        # keep the weights summing to one exactly after rounding
        zone_weights[z][members[0]] = float(round(1.0 - sum(v for m, v in zone_weights[z].items() if m != members[0]), 4))
    us = units(seed, n)
    for k in gf:  # after every draw above, so the world without proxies keeps its numbers
        for name, _ in proxies:
            gf[k][name] = float(round(rng.uniform(-0.3, 0.3), 4))
    for name, _ in proxies:
        df[name] = float(round(rng.uniform(0.97, 1.04), 4))
    world = World(root, us, gf, df, zone_weights, {}, {}, {}, {}, proxies=tuple(proxies), ext_zones=dict(ext_zones or {}))
    for idx, day in enumerate(DAYS):
        _write_day(world, day, idx, full=True)
    _write_day(world, FALL, 0, full=False)
    _write_reference_files(world)
    _write_bids(world)
    (root / SYNTHETIC_FILE).write_text("invented NYISO test world: its prices, flows and bids are made up\n", encoding="utf-8")
    return world


def _components(world: World, t: datetime, lam: float, mu: tuple[float, ...]) -> dict[str, tuple[float, float, float]]:
    """{location: (LBMP, posted losses, posted congestion)} at interval `t`, all rounded to the cent."""
    out = {REF[0]: (round(lam, 2), 0.0, 0.0)}
    comp = {}
    for g, _ in [*GENS, *world.proxies]:
        loss = round((world.df[g] - 1.0) * lam, 2)
        cong = round(sum(world.gf[_key(k)][g] * mu[k] for k in range(len(mu))), 2)
        comp[g] = (lam + loss - cong, loss, cong)
        out[g] = (round(lam + loss - cong, 2), loss, cong)
    for z, _ in ZONES:
        w = world.zone_weights[z]
        loss = round(sum(w[g] * comp[g][1] for g in w), 2)
        cong = round(sum(w[g] * comp[g][2] for g in w), 2)
        out[z] = (round(lam + loss - cong, 2), loss, cong)
    for z, (_, proxy) in world.ext_zones.items():
        out[z] = out[proxy]
    return out


def _write_day(world: World, day: date, idx: int, full: bool) -> None:
    root = world.root
    hours = MF.hours(day)
    us = world.units
    on_state: dict[int, bool] = {}
    up_left: dict[int, int] = {}
    day_rows_da, cons_da, zonal, flows, asp_rows = [], [], [], [], []
    for h_ix, t in enumerate(hours):
        label = h_ix + 1
        local = MF.local(t)
        h = local.hour
        d = _demand(h, idx)
        net = _net_export(h)
        load = d + net
        world.demand[(day, label)] = d
        world.net_export[(day, label)] = net
        on = _on_commitment(us, load, on_state, up_left)
        for i, v in on.items():
            if v and not on_state.get(i, False):
                up_left[i] = us[i].min_up
            elif v:
                up_left[i] = max(up_left.get(i, 1) - 1, 0)
        on_state = dict(on)
        for i, v in on.items():
            world.commitment[(us[i].code, day, label)] = v
        lam, _ = _merit(us, on, load)
        world.lam[(day, label)] = lam
        mu = BINDING.get(h, (0.0, 0.0))
        world.mu[h] = mu
        comp = _components(world, t, lam, mu)
        for name, ptid in [REF, *GENS, *world.proxies]:
            x, lo, c = comp[name]
            day_rows_da.append(f"{MF.stamp(t, False)},{name},{ptid},{x:.2f},{lo:.2f},{c:.2f}")
        for k in range(2):
            if mu[k] > 0:
                f, p, c = CONSTRAINTS[k]
                cons_da.append(f"{MF.stamp(t, False)},{MF.tzname(t)},{f},{p},{c},{-mu[k]:.2f}")
        for i, (n_, p) in enumerate(ZONES):
            zonal.append(f'"{MF.stamp(t, True)}","{MF.tzname(t)}","{n_}",{p},{d * 0.2:.0f},{d * 0.05:.0f},{d * 0.0:.0f},'
                         f'{d * 0.01:.0f},{-d * 0.01:.0f}')
        for n_, p in QUIET_ZONES:  # a real bid-load file names every NYCA zone; these carry no load in this world
            zonal.append(f'"{MF.stamp(t, True)}","{MF.tzname(t)}","{n_}",{p},0,0,0,0,0')
        if label == 1:
            _ = None
        # one row per scheduled external interface, per 5 minutes: net interchange is (minus) their sum
        for k in range(12):
            b = t + timedelta(minutes=5 * k)
            flows.append(f"{MF.stamp(b, False)},SCH - SYNTH - NY,1990301,{-net:.2f},4000,-4000")
            flows.append(f"{MF.stamp(b, False)},SYNTH EAST,1990101,{1000 + 3.0 * k:.2f},2800,-9999")
        asp_rows.append(f"{MF.stamp(t, False)},{MF.tzname(t)},WEST,1990601,3.00,3.00,2.00,9.50")
        for n_, p in ZONES[1:]:
            asp_rows.append(f"{MF.stamp(t, False)},{MF.tzname(t)},{n_},{p},3.00,3.00,2.00,9.50")
    d0 = f"{day:%Y%m%d}"
    _write(root, "dam-lbmp-gen", day, f"{d0}damlbmp_gen.csv", MF.lines([MF.HDR] + day_rows_da))
    _write(root, "dam-constraints", day, f"{d0}DAMLimitingConstraints.csv", MF.lines(
        ["Time Stamp,Time Zone,Limiting Facility,Facility PTID,Contingency,Constraint Cost($)"] + cons_da))
    zone_rows = []
    for h_ix, t in enumerate(hours):
        comp = _components(world, t, world.lam[(day, h_ix + 1)], BINDING.get(MF.local(t).hour, (0.0, 0.0)))
        for n_, p in [*ZONES, *((z, v[0]) for z, v in world.ext_zones.items())]:
            x, lo, c = comp[n_]
            zone_rows.append(f"{MF.stamp(t, False)},{n_},{p},{x:.2f},{lo:.2f},{c:.2f}")
    _write(root, "dam-lbmp-zone", day, f"{d0}damlbmp_zone.csv", MF.lines([MF.HDR] + zone_rows))
    if full:
        _write(root, "dam-asp", day, f"{d0}damasp.csv", MF.lines([
            "Time Stamp,Time Zone,Name,PTID,10 Min Spinning Reserve ($/MWHr),10 Min Non-Synchronous Reserve ($/MWHr),"
            "30 Min Operating Reserve ($/MWHr),NYCA Regulation Capacity ($/MWHr)"] + asp_rows))
        _write(root, "zonal-bid-load", day, f"{d0}zonalBidLoad.csv", MF.lines([
            '"Time Stamp","Time Zone","Name","PTID","Energy Bid Load","Bilateral Load","Price Cap Load",'
            '"Virtual Load","Virtual Supply"'] + zonal))
        _write(root, "interface-flows", day, f"{d0}ExternalLimitsFlows.csv", MF.lines([
            "Timestamp,Interface Name,Point ID,Flow (MWH),Positive Limit (MWH),Negative Limit (MWH)"] + flows))
    _write_rt(world, day)


def _write_rt(world: World, day: date) -> None:
    root, d0 = world.root, f"{day:%Y%m%d}"
    ends = MF.rt_ends(day, cam=day == DAYS[0])
    rows_gen, rows_zone, cons = [MF.QHDR], [MF.QHDR], []
    tw: dict[str, list] = {}
    prev = None
    for t in ends:
        secs = int((t - prev).total_seconds()) if prev else 300
        prev = t
        mu = BINDING.get(MF.local(t - timedelta(seconds=1)).hour, (0.0, 0.0))
        lam = _lam_rt(t)
        comp = _components(world, t, lam, mu)
        for name, ptid in [REF, *GENS, *world.proxies]:
            x, lo, c = comp[name]
            rows_gen.append(f'"{MF.stamp(t, True)}","{name}",{ptid},{x:.2f},{lo:.2f},{c:.2f}')
        for n_, p in ZONES:
            x, lo, c = comp[n_]
            rows_zone.append(f'"{MF.stamp(t, True)}","{n_}",{p},{x:.2f},{lo:.2f},{c:.2f}')
            tw.setdefault(n_, []).append((t, secs, x))
        for z, (p, _) in world.ext_zones.items():
            x, lo, c = comp[z]
            rows_zone.append(f'"{MF.stamp(t, True)}","{z}",{p},{x:.2f},{lo:.2f},{c:.2f}')
        for k in range(2):
            if mu[k] > 0:
                f, p, c = CONSTRAINTS[k]
                cons.append(f"{MF.stamp(t, True)},{MF.tzname(t)},{f},{p},{c},{-mu[k]:.2f}")
    _write(root, "rt-lbmp-gen", day, f"{d0}realtime_gen.csv", MF.lines(rows_gen))
    _write(root, "rt-lbmp-zone", day, f"{d0}realtime_zone.csv", MF.lines(rows_zone))
    _write(root, "rt-constraints", day, f"{d0}LimitingConstraints.csv", MF.lines(
        ["Time Stamp,Time Zone,Limiting Facility,Facility PTID,Contingency,Constraint Cost($)"] + cons))
    # the hourly time-weighted file (P-4A): hour beginning, each hour's seconds-weighted mean of the RTD intervals
    rows = [MF.QHDR]
    for hour_start in MF.hours(day):
        hour_end = hour_start + timedelta(hours=1)
        for n_, p in ZONES:
            acc = secs_acc = 0.0
            for t, secs, x in tw[n_]:
                a, b = max(t - timedelta(seconds=secs), hour_start), min(t, hour_end)
                seg = (b - a).total_seconds()
                if seg > 0:
                    acc += x * seg
                    secs_acc += seg
            rows.append(f'"{MF.stamp(hour_start, False)}","{n_}",{p},{acc / secs_acc:.2f},0.00,0.00')
    _write(root, "rt-tw-lbmp-zone", day, f"{d0}rtlbmp_zone.csv", MF.lines(rows))


def _write_reference_files(world: World) -> None:
    rows = ['"Generator Name","Generator PTID","Aggregation PTID","Subzone","Zone","Latitude","Longitude","Active"']
    for i, (n_, p) in enumerate(GENS):
        rows.append(f'"{n_}",{p},,"SYNTH SUB {i}","{ZONES[list(z for z,_ in ZONES).index(ZONE_OF[i])][0]}",41.0,-74.0,Y')
    _write(world.root, "generators", DAYS[0], "generator.csv", MF.lines(rows))


def _write_bids(world: World) -> None:
    rows_gen, rows_uc = [MF.GEN_HDR], [MF.UC_HDR]
    us = world.units
    for u in us:
        for day in DAYS:
            for label, t in enumerate(MF.hours(day), start=1):
                st = t.strftime("%d%b%Y:%H:%M:%S").upper()
                mw_cells = [MF.pad(m) for m, _ in u.blocks] + [""] * (12 - len(u.blocks))
                px_cells = [MF.pad(f"{p:.2f}") for _, p in u.blocks] + [""] * (12 - len(u.blocks))
                sc = [MF.pad(f"{u.floor:.1f}"), " ", " ", " "] if u.must_run else [" ", " ", " ", " "]
                spin = u.cap - u.floor
                # NYISO's "Fixed Min Gen Cost" is the unit's whole cost at its minimum (MPUG): the no-load cost plus
                # the minimum's MW at the first block's price, so E2 recovers `u.no_load` above the curve
                fmg_cost = u.no_load + u.floor * u.blocks[0][1]
                rows_gen.append(",".join([MF.pad(u.code, 32), f" {st}", " 1", " DAM", " ", MF.pad(f"{u.cap:.1f}"),
                                          MF.pad(f"{u.cap:.1f}"), " ", " ", "N", " Y", MF.pad("6.0"),
                                          MF.pad(f"{u.floor:.1f}"), MF.pad(f"{fmg_cost:.2f}", 15), " BLOCK", *mw_cells,
                                          *px_cells, " ", " ", " ", " ", *sc,
                                          MF.pad(".00"), MF.pad(".00"), MF.pad(f"{spin:.1f}"), MF.pad("1.50"), " ", " ", " ", " ",
                                          " ", " ", MF.pad("22222250", 32), " "]))
        rows_uc.append(",".join([u.code, f"{u.min_up:8.2f}", "    1.00", "    2", "     .00", "    8.00", "   24.00", " ", " ",
                                 " ", " ", f"{u.start_up:11.2f}", f"{u.start_up * 1.4:11.2f}", " ", " ", " ", " ", "     .00",
                                 " ", " ", " ", " ", " ", "     .00", " ", " ", " ", " ", " ", " 22222250"]))
    month = DAYS[0].replace(day=1)
    _write_zip(world.root, "bids-gen", month, "20260701biddata_genbids_csv.zip", "20260701biddata_genbids.csv",
               MF.lines(rows_gen))
    _write_zip(world.root, "bids-uc", month, "20260701biddata_ucdata_csv.zip", "20260701biddata_ucdata.csv",
               MF.lines(rows_uc))


# ---- writers -------------------------------------------------------------------------------------------------------
def _write(root: Path, product: str, day: date, name: str, text: str) -> None:
    folder = root / product / day.isoformat()
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(text, encoding="utf-8", newline="")


def _write_zip(root: Path, product: str, day: date, name: str, member: str, text: str) -> None:
    folder = root / product / day.isoformat()
    folder.mkdir(parents=True, exist_ok=True)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(member, text)
    (folder / name).write_bytes(buf.getvalue())
