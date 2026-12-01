"""Generator cost models.

The public Texas2k June-2016 case ships placeholder economics: every unit has the same cost
(10 $/MWh + 0.01 $/MW²h), so an OPF on it only redistributes flow, never prices fuel. Chat LMP
therefore applies a documented, fuel-based marginal-cost table by default ("studio" costs) and keeps
the case's own costs one toggle away ("case" costs).

The studio table is deliberately simple and public-information only: typical marginal costs by fuel
(order of magnitude of EIA fuel prices x heat rates), gas units getting costlier as they get smaller
(combined cycles vs peakers), and a small deterministic per-unit spread so ties break the same way
every run. Each unit's marginal cost rises linearly across its range (a quadratic cost), which keeps
the OPF a convex QP with continuous LMPs.
"""
from __future__ import annotations

import math
import zlib
from pathlib import Path

import numpy as np

from .case import GEN_BUS, PMAX, Case

FUEL_ALIASES = {
    "natural gas": "gas", "gas": "gas", "ng": "gas",
    "coal": "coal", "lignite": "coal",
    "nuclear": "nuclear",
    "hydro": "hydro", "water": "hydro",
    "wind": "wind",
    "solar": "solar",
    "oil": "oil", "petroleum": "oil",
    "biomass": "biomass",
    "unknown": "other", "": "other",
}


def normalize_fuel(name: str) -> str:
    return FUEL_ALIASES.get(name.strip().lower(), "other")


# The studio table, $/MWh by fuel; gas is (floor, peaker premium, MW scale): floor + premium · exp(−Pmax / scale), a
# combined cycle near the floor and a small peaker near the top. The Build tool shows these (model/typical.py).
STUDIO_COST = {"nuclear": 9.0, "coal": 24.0, "hydro": 6.0, "wind": 0.5, "solar": 0.5, "oil": 110.0, "biomass": 35.0,
               "other": 45.0}
GAS_COST = (24.0, 36.0, 180.0)
STUDIO_JITTER = 1.5  # ±$/MWh, deterministic per unit


def studio_base_cost(fuel: str, pmax: float) -> float:
    """The studio table's marginal cost for a unit of this fuel and size, before its per-unit spread."""
    if fuel == "gas":
        floor, premium, scale = GAS_COST
        return floor + premium * math.exp(-max(pmax, 1.0) / scale)
    return STUDIO_COST.get(fuel, STUDIO_COST["other"])


def studio_marginal_cost(fuel: str, pmax: float, salt: str) -> float:
    jitter = (zlib.crc32(salt.encode()) % 1000) / 1000.0 * (2 * STUDIO_JITTER) - STUDIO_JITTER  # deterministic
    return max(0.1, studio_base_cost(fuel, pmax) + jitter)


def studio_gencost(case: Case) -> np.ndarray:
    """MATPOWER polynomial gencost rows (model 2, n=3): c2*P^2 + c1*P + c0, P in MW, cost in $/h."""
    rows = []
    for g in range(case.ng):
        fuel = normalize_fuel(case.gen_fuel[g])
        pmax = max(float(case.gen[g, PMAX]), 1.0)
        c1 = studio_marginal_cost(fuel, pmax, f"{int(case.gen[g, GEN_BUS])}:{g}")
        c2 = (0.15 * c1 + 1.0) / (2.0 * pmax)  # MC rises ~15% (+$1) across the range
        rows.append([2, 0, 0, 3, c2, c1, 0.0])
    return np.array(rows, dtype=float)


def quadratic_coeffs(gencost: np.ndarray, ng: int) -> tuple[np.ndarray, np.ndarray]:
    """(c2, c1) per generator from MATPOWER gencost: a polynomial's own, a piecewise-linear curve's mean slope as c1.
    The mean slope is a summary only (a network's `marginal_cost` column, a reserve offer's base): the dispatch LPs
    offer a piecewise-linear curve piece by piece (`offer_curves` with `gencost`)."""
    c2 = np.zeros(ng)
    c1 = np.zeros(ng)
    for g in range(ng):
        row = gencost[g]
        model, n = int(row[0]), int(row[3])
        coef = row[4 : 4 + (2 * n if model == 1 else n)]
        if model == 2:
            # highest order first: ... c2 c1 c0
            if n >= 3:
                c2[g], c1[g] = coef[-3], coef[-2]
            elif n == 2:
                c1[g] = coef[-2]
        elif model == 1 and n >= 2:
            xs, ys = coef[0::2], coef[1::2]
            c1[g] = (ys[-1] - ys[0]) / max(xs[-1] - xs[0], 1e-9)
    return c2, c1


TIE_STEP = 1e-6  # $/MWh between units whose offers are identical: ten times HiGHS's dual feasibility tolerance


def pwl_points(row) -> tuple[np.ndarray, np.ndarray] | None:
    """A MATPOWER piecewise-linear (model 1) gencost row's breakpoints, (MW, $/h) in MW order; None for any other row
    or one with fewer than two points."""
    row = np.asarray(row, dtype=float)
    if len(row) < 4 or int(row[0]) != 1 or int(row[3]) < 2:
        return None
    n = int(row[3])
    pts = row[4: 4 + 2 * n]
    if len(pts) < 2 * n:
        return None
    xs, ys = pts[0::2], pts[1::2]
    o = np.argsort(xs, kind="stable")
    return xs[o], ys[o]


def _pwl_cost(xs: np.ndarray, ys: np.ndarray, p) -> np.ndarray:
    """The curve's cost at `p`: linear between its points, its first and last pieces extended beyond them (MATPOWER's
    reading of a curve that does not span the unit's range)."""
    p = np.asarray(p, dtype=float)
    keep = np.r_[True, np.diff(xs) > 0]  # a repeated MW value: its first point
    xs, ys = xs[keep], ys[keep]
    if len(xs) < 2:
        return np.full(p.shape, float(ys[0]))
    s0 = (ys[1] - ys[0]) / (xs[1] - xs[0])
    s1 = (ys[-1] - ys[-2]) / (xs[-1] - xs[-2])
    v = np.interp(p, xs, ys)
    v = np.where(p < xs[0], ys[0] + s0 * (p - xs[0]), v)
    return np.where(p > xs[-1], ys[-1] + s1 * (p - xs[-1]), v)


def _pwl_pieces(xs: np.ndarray, ys: np.ndarray, lo: float, hi: float) -> tuple[np.ndarray, np.ndarray]:
    """(width, slope) of each of the curve's own pieces between `lo` and `hi` (one empty piece when hi == lo, priced at
    the curve's slope just above lo)."""
    if not hi > lo:
        f = _pwl_cost(xs, ys, [lo, lo + 1.0])
        return np.zeros(1), np.array([f[1] - f[0]])
    bp = np.r_[lo, np.unique(xs[(xs > lo) & (xs < hi)]), hi]
    w = np.diff(bp)
    return w, np.diff(_pwl_cost(xs, ys, bp)) / w


def offer_curves(c1: np.ndarray, c2: np.ndarray, lo: np.ndarray, hi: np.ndarray, segments: int,
                 gencost: np.ndarray | None = None):
    """The offer curves every dispatch LP uses (both engines' OPF and SCOPF, the PTDF-form OPF): each unit's quadratic
    cost as `segments` equal pieces from `lo` to `hi`, priced at its marginal cost at each piece's midpoint. Units are
    in case-row order. With `gencost` (the same units' MATPOWER rows), a piecewise-linear row (model 1) is offered as
    its own pieces between `lo` and `hi` instead, each at its own slope, exactly: its breakpoints are the pieces' ends,
    and a curve that stops short of `hi` (or starts above `lo`) continues at its last (first) slope, as in MATPOWER. A
    curve is convex as MATPOWER requires: an LP fills the cheaper pieces first. When a curve can have more pieces than
    `segments`, every unit gets that many (`offer_pieces`, which an LP's layout reads before its bounds are known):
    the pieces a unit does not use are empty (width 0).
    Returns (width per piece, MW; slope per piece, $/MWh), each units × pieces.

    Identical offers are tie-broken: among units whose pieces all cost the same (the studio table's units at its
    $0.1/MWh floor, a unit added beside others of its fuel and size), each later row's pieces cost `TIE_STEP` more
    than the one before it. Without that the LP's choice among them, tens of MW, follows the solver's path (a warm
    start, a kept basis, the engine), and every comparison of dispatch moves with it. The step grows with the tie's
    length (the last of n tied rows pays (n − 1) × TIE_STEP: 2.7e-4 $/MWh for a tie of 271
    rows), far below any displayed price; a unit's own curve stays convex (every piece of it moves by the same
    amount)."""
    n = len(lo)
    w = (hi - lo) / segments
    mids = lo[:, None] + w[:, None] * (np.arange(segments)[None, :] + 0.5)
    poly = c1[:, None] + 2.0 * c2[:, None] * mids
    own = {}
    if gencost is not None:
        for i in range(n):
            pts = pwl_points(gencost[i])
            if pts is not None:
                own[i] = _pwl_pieces(*pts, float(lo[i]), float(hi[i]))
    K = offer_pieces(gencost, segments)
    width = np.zeros((n, K))
    slope = np.empty((n, K))
    width[:, :segments] = w[:, None]
    slope[:, :segments] = poly
    slope[:, segments:] = poly[:, -1:]
    for i, (pw, ps) in own.items():
        width[i] = 0.0
        width[i, :len(pw)] = pw
        slope[i, :len(ps)] = ps
        slope[i, len(ps):] = ps[-1]
    return width, slope + TIE_STEP * tie_rank(slope)[:, None]


def offer_pieces(gencost: np.ndarray | None, segments: int) -> int:
    """How many pieces `offer_curves` gives each unit for these units' cost rows, whatever their bounds: `segments`,
    or as many as a piecewise-linear curve can have between any Pmin and Pmax (one more than its points: the pieces
    beyond its first and last point). An LP's layout reads it before a solve's bounds are known."""
    best = segments
    for row in () if gencost is None else gencost:
        pts = pwl_points(row)
        if pts is not None:
            best = max(best, len(np.unique(pts[0])) + 1)
    return best


def offer_cost(c1: np.ndarray, c2: np.ndarray, p: np.ndarray, gencost: np.ndarray | None = None) -> np.ndarray:
    """Each unit's offered cost at `p` above its cost at 0 MW ($/h; a polynomial's c0 is left out, and so is a
    piecewise-linear curve's cost at 0): the constant the dispatch LPs add for the output below their pieces."""
    out = c2 * p ** 2 + c1 * p
    for i in range(len(p)) if gencost is not None else ():
        pts = pwl_points(gencost[i])
        if pts is not None:
            f = _pwl_cost(*pts, [0.0, float(p[i])])
            out[i] = f[1] - f[0]
    return out


def no_load_cost(gencost: np.ndarray) -> np.ndarray:
    """Each row's cost at 0 MW ($/h): a polynomial's constant term (c0), a piecewise-linear curve's cost at 0 MW (its
    first piece extended, as `offer_cost` reads it). What `offer_cost`, and so every dispatch LP's objective, leaves
    out; MATPOWER's objective counts it for every committed unit."""
    out = np.zeros(len(gencost))
    for i, row in enumerate(gencost):
        row = np.asarray(row, dtype=float)
        pts = pwl_points(row)
        if pts is not None:
            out[i] = float(_pwl_cost(*pts, [0.0])[0])
        elif len(row) > 4 and int(row[0]) == 2 and 1 <= int(row[3]) <= len(row) - 4:
            out[i] = row[4 + int(row[3]) - 1]
    return out


def tie_rank(slope: np.ndarray) -> np.ndarray:
    """Per unit (a row of `slope`): how many earlier rows offer exactly the same pieces (to 1e-9 $/MWh)."""
    n = len(slope)
    if n < 2:
        return np.zeros(n)
    _, grp = np.unique(np.round(slope, 9), axis=0, return_inverse=True)
    grp = np.asarray(grp).ravel()
    o = np.lexsort((np.arange(n), grp))
    g = grp[o]
    first = np.r_[0, np.flatnonzero(g[1:] != g[:-1]) + 1]
    rank = np.empty(n)
    rank[o] = np.arange(n) - np.repeat(first, np.diff(np.r_[first, n]))
    return rank


# ---- imported models -----------------------------------------------------------------------------------
DEFAULT_COST_NOTICE = (
    "This model has no generator costs (PSS/E and CIM files carry none), so the OPF uses default costs: every "
    "unit priced like a gas unit of its size ($24-60/MWh, larger units cheaper), or by fuel where the file "
    "names one. Load real costs from a CSV, a MATPOWER gencost or a PowerWorld AUX file.")


def default_gencost(case: Case) -> np.ndarray:
    """Costs for a model that has none: the studio fuel table, with unknown fuels priced as gas of their size."""
    fuels = list(case.gen_fuel)
    case.gen_fuel = [f if normalize_fuel(f) != "other" else "gas" for f in fuels]
    try:
        return studio_gencost(case)
    finally:
        case.gen_fuel = fuels


def _gen_keys(case: Case) -> dict[tuple[int, str], int]:
    """(bus number, machine id) → generator row; ids default to "1", "2", … per bus in row order."""
    ids = case.meta.get("gen_ids") or []
    seen: dict[int, int] = {}
    out = {}
    for g, b in enumerate(case.gen[:, GEN_BUS].astype(int)):
        seen[b] = seen.get(b, 0) + 1
        gid = str(ids[g]).strip() if g < len(ids) else str(seen[b])
        out[(int(b), gid.upper())] = g
        out.setdefault((int(b), f"#{seen[b]}"), g)  # position at the bus, for files without ids
    return out


def _poly_row(c2: float, c1: float, c0: float) -> list[float]:
    return [2, 0, 0, 3, c2, c1, c0]


def costs_from_csv(text: str, case: Case, base: np.ndarray, report) -> np.ndarray:
    """Generator costs from a CSV. Columns (header names, any order): `bus` plus `id` (machine id) or `gen`
    (row number from 1), and either `c2,c1,c0` ($/MW²h, $/MWh, $/h) or `cost` (a flat $/MWh). Rows that match no
    generator are reported; generators without a row keep `base`."""
    import csv
    import io

    rows = list(csv.DictReader(io.StringIO(text)))
    out = np.array(base, dtype=float, copy=True)
    if out.shape[1] < 7:
        out = np.pad(out, ((0, 0), (0, 7 - out.shape[1])))
    keys = _gen_keys(case)
    hit = 0
    for i, r in enumerate(rows, 2):
        r = {(k or "").strip().lower(): (v or "").strip() for k, v in r.items()}
        g = None
        if r.get("gen"):
            g = int(float(r["gen"])) - 1
        elif r.get("bus"):
            g = keys.get((int(float(r["bus"])), (r.get("id") or "1").upper()))
        if g is None or not 0 <= g < case.ng:
            report.warn("cost row matches no generator", "csv-unmatched", f"line {i}")
            continue
        try:
            if "c1" in r and r["c1"] != "":
                row = _poly_row(float(r.get("c2") or 0), float(r["c1"]), float(r.get("c0") or 0))
            else:
                row = _poly_row(0.0, float(r["cost"]), 0.0)
        except (KeyError, ValueError):
            report.warn("cost row has no usable c1/cost value", "csv-bad", f"line {i}")
            continue
        out[g, :7] = row
        hit += 1
    report.count("generator costs", hit)
    if hit < case.ng:
        report.warn(f"{case.ng - hit} generators have no cost row and keep the default cost", "csv-missing")
    return out


def costs_from_matpower(path, case: Case, base: np.ndarray, report) -> np.ndarray:
    """Generator costs from a MATPOWER case's gencost, matched by bus number and order at the bus."""
    from .matpower import parse_matpower

    mpc = parse_matpower(path)
    gc = mpc.get("gencost")
    if gc is None:
        raise ValueError(f"{Path(path).name}: no mpc.gencost")
    out = np.array(base, dtype=float, copy=True)
    width = max(out.shape[1], gc.shape[1])
    out = np.pad(out, ((0, 0), (0, width - out.shape[1])))
    keys = _gen_keys(case)
    seen: dict[int, int] = {}
    hit = 0
    for k, b in enumerate(mpc["gen"][:, GEN_BUS].astype(int)):
        seen[b] = seen.get(b, 0) + 1
        g = keys.get((int(b), f"#{seen[b]}"))
        if g is None or k >= len(gc):
            report.warn("MATPOWER gencost row matches no generator", "m-unmatched", f"gen {k + 1} at bus {b}")
            continue
        out[g] = 0
        out[g, : gc.shape[1]] = gc[k]
        hit += 1
    report.count("generator costs", hit)
    return out


AUX_COST_FIELDS = ("GenFuelCost", "GenCostMultiplier", "GenIOA", "GenIOB", "GenIOC", "GenIOD", "GenVariableOM",
                   "GenFixedCost")


def costs_from_aux(path, case: Case, base: np.ndarray, report) -> np.ndarray:
    """Generator costs from a PowerWorld AUX Gen block: the cubic input-output curve times the fuel cost plus
    variable O&M, kept to its quadratic part ((IOC·fuel) P² + (IOB·fuel + VOM) P + IOA·fuel + fixed)."""
    from .powerworld_aux import read_aux, to_float

    out = np.array(base, dtype=float, copy=True)
    keys = _gen_keys(case)
    hit, cubic = 0, 0
    for obj, rows in read_aux(path, {"Gen"}):
        if not rows or "GenIOB" not in rows[0]:
            continue
        for r in rows:
            g = keys.get((int(r["BusNum"]), str(r.get("GenID", "1")).strip().upper()))
            if g is None:
                report.warn("AUX cost row matches no generator", "aux-unmatched", f"{r['BusNum']} {r.get('GenID')}")
                continue
            bad = [f"{k}={r[k]!r}" for k in AUX_COST_FIELDS
                   if str(r.get(k) or "").strip() and not np.isfinite(to_float(r.get(k)))]
            if bad:  # a mistyped cost (a decimal comma, say) is not a free unit: it keeps its default cost
                report.warn("AUX cost field is not a number: that unit keeps its default cost", "aux-cost-bad",
                            f"{r['BusNum']} {r.get('GenID', '1')}: {', '.join(bad)}")
                continue
            fuel = to_float(r.get("GenFuelCost"), 1.0)
            fuel = 1.0 if not np.isfinite(fuel) else fuel
            mult = to_float(r.get("GenCostMultiplier"), 1.0)
            mult = 1.0 if not np.isfinite(mult) or mult == 0 else mult
            a, b, c, d = (to_float(r.get(f"GenIO{x}"), 0.0) for x in "ABCD")
            vom = to_float(r.get("GenVariableOM"), 0.0)
            fixed = to_float(r.get("GenFixedCost"), 0.0)
            vals = [0.0 if not np.isfinite(v) else v for v in (a, b, c, d, vom, fixed)]
            a, b, c, d, vom, fixed = vals
            cubic += d != 0
            out[g, :7] = _poly_row(c * fuel * mult, (b * fuel + vom) * mult, (a * fuel + fixed) * mult)
            hit += 1
    if not hit:
        raise ValueError(f"{Path(path).name}: no Gen cost fields (GenIOA..GenIOD, GenFuelCost)")
    if cubic:
        report.warn(f"{cubic} cubic cost terms (GenIOD) dropped: the OPF takes quadratic costs", "aux-cubic")
    report.count("generator costs", hit)
    return out
