"""Re-clear one historical DAM hour from the public 60-Day DAM Disclosure (copper plate: energy + AS).

    min  sum offer cost - sum bid benefit + sum AS offer cost [- ASDC benefit]
    s.t. energy balance      sum supply - sum demand = 0                       (dual: System Lambda)
         AS balance          sum awards_p = Q_p, or = ASDC quantity            (dual: MCPC_p)
         headroom            p + up-AS <= cap,  p - RegDown >= LSL             (On-Line Generation Resources, ESRs)
         AS blocks           products priced in one offer block share its MW

Conventions, each checked against the disclosure's own awards:
- Offer and bid curves are piecewise LINEAR between the submitted points (DAM interpolates), taken in
  submitted order: two points at the same MW are a vertical price jump. Below the first point a curve is flat
  at its first price, above the last at its last price.
- Commitment is fixed from the awards: a three-part offer is On-Line iff its energy award is positive (output
  in [LSL, cap]); an energy curve without startup or minimum-energy offers is self-committed and ignores LSL
  (NP 4.4.9.1(3)), unless the resource also offers Off-Line Non-Spin that hour, when its award decides. Resource
  statuses are read through one table (`STATUS`): Off-Line AS needs an off-line unit (OFF, OFFQS, OFFNS, EMR) whose
  combined-cycle train has no configuration On-Line.
- Price-non-setting instruments (fixed and variable blocks, multi-hour blocks; NP 4.5.1(4)(c)(iii)(D)) are held
  at their awards when `fix_blocks`; PTP obligations net to zero on a copper plate.
- An On-Line ESR with AS offers and no energy curve sells them with a free base point: up-AS + Reg-Down <= HSL - LSL
  (`esr_nocurve`), which the disclosed awards obey.
- `cap`: "curve" bounds energy + up-AS by min(HSL, top MW of the energy curve) (the disclosed awards obey it in
  every On-Line row); "hsl" by HSL alone; "inferred" per resource from the 60-Day DAM Disclosure packages you have
  (`headroom.flags`).

The objective is piecewise quadratic (linear price segments). It is solved as an LP in two passes: every
quadratic segment is cut into sub-steps priced at their midpoints, coarsely to find the prices ($0.50, or 100 steps
on a segment spanning more than $50), then the parts of segments within $2 of each row's price (and of every
partially loaded segment's own price) are re-cut into $0.01 steps (at most 5,000 per segment). When a partially
loaded segment's coarse step is wider than that window, pass 1's prices can be off by a step (two steep elastic
segments crossing), so a middle pass first re-cuts such segments at $0.50 over 1.5 of their steps. The duals equal
the interpolated curve prices to within half a cent, and to about a cent where a marginal segment spans thousands
of dollars (`Options(two_pass=False)` is the single fine pass to compare against).

This is a copper plate only: no network rows. A nodal re-clear needs ERCOT's binding constraints mapped onto a network
model's branches, which the public case cannot do (`ladder.RUNGS`, E3).
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

import highspy
import numpy as np
import pandas as pd

from .disclosure import OFFLINE_OFFERS, PRODUCTS, UP, ASO_PRODUCTS, as_offers, curve

# COP resource statuses (NP 3.9.1): what each means for the energy curve and for AS offers. The energy decisions follow
# what the disclosed awards show:
#   energy  dispatch  the curve clears (a three-part offer committed by its award, a bare curve self-committed)
#           pinned    held at its award: EMR, ONRR, ONREG, ONSC and ONEMR curves are not awarded energy, and ESRs on
#                     test clear at their test award
#           excluded  OUT (a small share of the awarded energy)
#   AS      online    On-Line AS offers; without an energy curve they are self-committed (HSL applies)
#           offline   Off-Line AS offers (Off-Line Non-Spin, Off-Line ECRS): OFFNS ("off-line, available for
#                     Non-Spin") and EMR, with OFF/OFFQS
#           none      no AS (OUT; EMRSWGR, switchable generation, carries no AS offer but does clear energy)
# A status outside the table is excluded and counted in the result's info["unknown_status"].
STATUS = {"ON": ("dispatch", "online"), "ONOS": ("dispatch", "online"), "ONTEST": ("dispatch", "online"),
          "ONRR": ("pinned", "online"), "ONREG": ("pinned", "online"), "ONSC": ("pinned", "online"),
          "ONEMR": ("pinned", "online"),
          "OFF": ("dispatch", "offline"), "OFFQS": ("dispatch", "offline"), "OFFNS": ("dispatch", "offline"),
          "EMR": ("pinned", "offline"), "EMRSWGR": ("dispatch", "none"), "OUT": ("excluded", "none")}
ESR_STATUS = {"ON": ("dispatch", "online"), "ONOS": ("dispatch", "online"), "ONTEST": ("pinned", "none"),
              "OUT": ("excluded", "none")}
SLACK_COST = 1e5  # $/MW-h on each AS requirement's slack column; a product that uses it has no MCPC (NaN)


def status_class(status, table: dict = STATUS, side: int = 0) -> str:
    """The status's energy (side 0) or AS (side 1) class, "unknown" outside the table."""
    c = table.get(str(status).strip())
    return c[side] if c else "unknown"


@dataclass
class Options:
    cap: str = "curve"            # curve | hsl | inferred
    as_demand: str = "fixed"      # fixed | asdc
    fix_blocks: bool = True
    step: float = 0.01            # pass-2 price step, $/MWh
    window: float = 2.0           # pass-2 window around each row's pass-1 price, $/MWh
    coarse_dp: float = 0.5        # pass-1 price step, $/MWh
    two_pass: bool = True         # False: one pass, $0.01 cuts over every price in one_pass_range
    one_pass_range: tuple = (-50.0, 250.0)
    presolve: bool = False        # HiGHS presolve: off by default (faster on these LPs, with the same duals)
    warm: bool = True             # start pass 2 from pass 1's solution (feasible for it)
    pin: frozenset = frozenset()  # diagnostic: settlement points whose energy awards are held fixed
    fix_as: bool = False          # diagnostic: every resource's AS awards held at the disclosed values
    esr_nocurve: str = "range"    # AS offers of an On-Line ESR without an energy curve: range | hsl | off (below)
    aso: str = "disclosed"        # AS-only offers: disclosed (below) | all | none


@dataclass
class HourInputs:
    """Everything one hour's clearing reads (a caller may change any of these frames or numbers before clearing)."""
    he: int
    tables: dict                              # disclosure.hour(...) frames
    as_req: dict | None = None                # product -> MW (as_demand = "fixed")
    asdc: dict | None = None                  # product -> [(len, price_start, slope)] demand segments ("asdc")
    flags: dict = field(default_factory=dict)  # resource -> "curve" | "hsl" (cap = "inferred")
    as_long: dict = field(default_factory=dict)  # optional AS offers in long form per table, built once per day
    aso_awarded: frozenset | None = None      # products the day's AS-only awards file reports (None: this hour's)


@dataclass
class HourResult:
    he: int
    status: str
    lam: float
    mcpc: dict
    energy: pd.DataFrame       # resource, kind, sp, mw (Generation Resources and ESRs)
    virtual: pd.DataFrame      # sp, kind (eoo | eb), mw cleared on curves (blocks excluded)
    as_awards: pd.DataFrame    # resource, product, mw
    n_cols: int
    ms_build: float
    ms_solve: float
    as_slack_mw: float
    info: dict


class _LP:
    def __init__(self):
        self.cols: list[tuple] = []  # (name, kind, a, b, ub, group)
        self.rows: dict[str, list] = {}
        self.rhs: dict[str, tuple] = {}
        self.lb: dict[int, float] = {}  # columns with a lower bound other than 0 (never cut into sub-steps)
        self.price_of = None  # optional: (col, pass-1 duals) -> the column's own marginal price for pass 2

    def col(self, name, kind, a, b, ub, group="balance"):
        self.cols.append((name, kind, float(a), float(b), float(ub), group))
        return len(self.cols) - 1

    def add(self, row, j, coef):
        self.rows.setdefault(row, []).append((j, coef))

    # --- solving -------------------------------------------------------------------------------------------
    def solve(self, opt: Options):
        """Two-pass (default) or single fine pass. Returns (status, x, duals)."""
        n_coarse = lambda b, ub: int(min(100, max(1, np.ceil(abs(b) * ub / opt.coarse_dp))))
        coarse = lambda a, b, ub: np.linspace(0.0, ub, n_coarse(b, ub) + 1)

        def fine(a, b, ub, kind, lo_p, hi_p, dp=opt.step):
            base = coarse(a, b, ub)
            sgn = -1.0 if kind in ("eb", "asd") else 1.0      # price = sgn * (a + b*s)
            p0, p1 = sgn * a, sgn * (a + b * ub)
            lo, hi = max(min(p0, p1), lo_p), min(max(p0, p1), hi_p)
            if hi <= lo:
                return base
            s0, s1 = sorted(((sgn * lo - a) / b, (sgn * hi - a) / b))
            s0, s1 = max(0.0, s0), min(ub, s1)
            n = int(min(5000, max(1, np.ceil(abs(b) * (s1 - s0) / dp))))
            return np.unique(np.concatenate([base[base < s0], np.linspace(s0, s1, n + 1), base[base > s1]]))

        if not opt.two_pass:
            lo_p, hi_p = opt.one_pass_range
            return self._robust(lambda j, a, b, ub, kind, group: fine(a, b, ub, kind, lo_p, hi_p), opt.presolve)
        st, x1, du1 = self._robust(lambda j, a, b, ub, kind, group: coarse(a, b, ub), opt.presolve)
        if st != "Optimal":  # no prices to refine around (infeasible, or the time limit)
            return st, x1, du1
        partial = lambda x, j, ub: 1e-6 < x[j] < ub - 1e-6
        # A segment wider than 100 coarse steps is cut coarser than coarse_dp, so where one is marginal (partially
        # loaded) the pass-1 prices can be off by up to its step (two steep elastic segments crossing). Such hours
        # get a middle pass first: those segments re-cut at coarse_dp over 1.5 of their steps around their own
        # price, then the usual $0.01 pass around the middle pass's prices.
        steep = any(partial(x1, j, u) and abs(b) * u / n_coarse(b, u) > opt.window / 1.5
                    for j, (_, _, a, b, u, _) in enumerate(self.cols) if b > 1e-12 and 0 < u < np.inf)

        def refine(x, du, wide: bool):
            def cut(j, a, b, ub, kind, group):
                w, dp = opt.window, opt.step
                if partial(x, j, ub):   # partially loaded: re-cut around its own marginal price
                    c = (-1.0 if kind in ("eb", "asd") else 1.0) * (a + b * x[j])
                    if wide and abs(b) * ub / n_coarse(b, ub) > opt.window / 1.5:
                        w, dp = 1.5 * abs(b) * ub / n_coarse(b, ub), opt.coarse_dp
                elif self.price_of is not None and group == "balance":
                    c = self.price_of(j, du)
                else:
                    c = du.get(group, 0.0)
                return fine(a, b, ub, kind, c - w, c + w, dp)
            return cut

        if steep:
            st, x1, du1 = self._robust(refine(x1, du1, True), opt.presolve, x1 if opt.warm else None)
            if st != "Optimal":
                return st, x1, du1
        return self._robust(refine(x1, du1, False), opt.presolve, x1 if opt.warm else None)

    def _robust(self, cut, presolve=False, hint=None):
        """One LP pass; a pass HiGHS leaves neither Optimal nor Infeasible (status Unknown: stuck just above its dual
        tolerance, seen from a warm start) is solved again cold, then with presolve. Both are exact: the optimum and
        its duals do not depend on the start or on presolve."""
        st, x, du = self._lp(cut, presolve, hint)
        if st not in ("Optimal", "Infeasible") and hint is not None:
            st, x, du = self._lp(cut, presolve, None)
        if st not in ("Optimal", "Infeasible") and not presolve:
            st, x, du = self._lp(cut, True, None)
        return st, x, du

    def _lp(self, cut, presolve=False, hint=None):
        cost, ub, owner = [], [], []
        for j, (name, kind, a, b, u, group) in enumerate(self.cols):
            if b > 1e-12 and u > 0:
                c = cut(j, a, b, u, kind, group)
                # merge cut points closer than 1e-9 MW (float near-duplicates of the re-cut): such sub-steps change
                # nothing in the optimum but leave HiGHS unable to clear its dual tolerance (status Unknown)
                c = c[np.r_[True, np.diff(c) > 1e-9]]
                c[-1] = u
                w = np.diff(c)
                mids = 0.5 * (c[1:] + c[:-1])
                cost.extend(a + b * mids)
                ub.extend(w)
                owner.extend([j] * len(w))
            else:
                cost.append(a)
                ub.append(u)
                owner.append(j)
        owner = np.asarray(owner)
        names = list(self.rows)
        rix = {r: i for i, r in enumerate(names)}
        per_col = [[] for _ in self.cols]
        for rn in names:
            for j, v in self.rows[rn]:
                per_col[j].append((rix[rn], v))
        lens = np.array([len(per_col[j]) for j in owner])
        starts = np.concatenate([[0], np.cumsum(lens)]).astype(np.int32)
        idx = np.fromiter((r for j in owner for r, _ in per_col[j]), dtype=np.int32, count=int(starts[-1]))
        val = np.fromiter((v for j in owner for _, v in per_col[j]), dtype=float, count=int(starts[-1]))
        h = highspy.Highs()
        h.setOptionValue("output_flag", False)
        # one thread, like engine/opf.py: HiGHS's global scheduler is fixed by the first instance in a process,
        # and parallelism comes from the worker pool
        h.setOptionValue("threads", 1)
        h.setOptionValue("time_limit", 300.0)
        if not presolve:
            h.setOptionValue("presolve", "off")
        lp = highspy.HighsLp()
        n = len(cost)
        lp.num_col_, lp.num_row_ = n, len(names)
        lp.col_cost_ = np.asarray(cost, float)
        lower = np.zeros(n)
        if self.lb:
            single = np.r_[True, np.diff(owner) != 0] & np.r_[np.diff(owner) != 0, True]
            for j, v in self.lb.items():
                lower[np.flatnonzero((owner == j) & single)] = v
        lp.col_lower_ = lower
        lp.col_upper_ = np.asarray(ub, float)
        lp.row_lower_ = np.array([self.rhs[r][0] for r in names], float)
        lp.row_upper_ = np.array([self.rhs[r][1] for r in names], float)
        lp.a_matrix_.format_ = highspy.MatrixFormat.kColwise
        lp.a_matrix_.start_ = starts
        lp.a_matrix_.index_ = idx
        lp.a_matrix_.value_ = val
        h.passModel(lp)
        if hint is not None:
            # each original column's value poured into its sub-steps in order (cheapest first): feasible for
            # this LP because pass 2 only re-cuts pass 1's columns
            ubv = np.asarray(ub, float)
            inf = ~np.isfinite(ubv)  # uncut unbounded columns take their value as is
            ubf = np.where(inf, 0.0, ubv)
            first = np.r_[0, np.flatnonzero(np.diff(owner)) + 1]
            cum = np.cumsum(ubf) - np.repeat(np.cumsum(ubf)[first] - ubf[first], np.diff(np.r_[first, n]))
            xv = np.clip(np.asarray(hint)[owner] - (cum - ubf), 0.0, ubv)
            xv[inf] = np.maximum(np.asarray(hint)[owner[inf]], lower[inf])
            sol0 = highspy.HighsSolution()
            sol0.col_value = list(xv)
            sol0.value_valid = True
            h.setSolution(sol0)
        h.run()
        st = h.modelStatusToString(h.getModelStatus())
        sol = h.getSolution()
        x = np.bincount(owner, weights=np.asarray(sol.col_value), minlength=len(self.cols))
        self.n_lp_cols = n
        return st, x, dict(zip(names, np.asarray(sol.row_dual)))


def segments(q, p, lo, hi):
    """Split a piecewise-linear curve on [lo, hi] into (len, a, b) with price(x0 + s) = a + b*s.
    Points are taken in submitted order (equal MW = vertical jump); flat beyond the first and last points."""
    m = ~np.isnan(q) & ~np.isnan(p)
    q, p = q[m], p[m]
    if hi <= lo + 1e-9 or len(q) == 0:
        return []
    pieces = [(-np.inf, q[0], p[0], p[0])]
    for k in range(len(q) - 1):
        if q[k + 1] > q[k] + 1e-9:
            pieces.append((q[k], q[k + 1], p[k], p[k + 1]))
    pieces.append((q[-1], np.inf, p[-1], p[-1]))
    out = []
    for x0, x1, p0, p1 in pieces:
        s0, s1 = max(x0, lo), min(x1, hi)
        if s1 <= s0 + 1e-9:
            continue
        finite = np.isfinite(x0) and np.isfinite(x1)
        slope = (p1 - p0) / (x1 - x0) if finite else 0.0
        a = p0 + slope * (s0 - x0) if np.isfinite(x0) else p0
        out.append((s1 - s0, a, slope))
    return out


def _f(v, default=0.0):
    v = float(v) if v is not None else np.nan
    return default if np.isnan(v) else v


def clear(inp: HourInputs, opt: Options = Options()) -> HourResult:
    t0 = time.perf_counter()
    T = inp.tables
    L = _LP()
    bal = "balance"
    fixed_net = 0.0
    fixed_sp: dict[str, float] = {}  # MW held fixed at each settlement point (floors, pins, blocks)
    info = {}

    def fix(sp_, mw):
        fixed_sp[sp_] = fixed_sp.get(sp_, 0.0) + mw

    # ---- Generation Resources ----
    g = T["gen"]
    Q, P = curve(g)
    has = ~np.isnan(Q[:, 0])
    aw = g["Awarded Quantity"].fillna(0).to_numpy(float)
    su = g["Start Up Hot"].notna().to_numpy()
    HSL = g["HSL"].to_numpy(float)
    LSL = g["LSL"].fillna(0).to_numpy(float)
    names = g["Resource Name"].to_numpy()
    sps = g["Settlement Point Name"].to_numpy()
    status = g["Resource Status"].to_numpy()
    gtype = g["Resource Type"].astype(str).to_numpy()
    res: dict[str, dict] = {}   # resource -> {"kind","sp","cols","c0","hi","lo","fixed"}
    unknown = {str(x) for x in pd.unique(status) if status_class(x) == "unknown"}
    # NP 4.4.9.1(3): a curve without a startup offer is self-committed "unless an Off-Line Non-Spin offer is also
    # submitted"; then, as for a three-part offer, the energy award says whether it is On-Line
    ga = inp.as_long.get("gen_as")
    if ga is None:
        ga = as_offers(T["gen_as"], "Generation Resource Name") if "gen_as" in T and not T["gen_as"].empty else None
    offline_ns = set(ga.name[ga.offer == "OFFLINE NONSPIN"]) if ga is not None and len(ga) else set()
    for i in np.where(has)[0]:
        ec = status_class(status[i])
        if ec in ("excluded", "unknown"):
            continue
        qmax = np.nanmax(Q[i])
        hsl = HSL[i] if not np.isnan(HSL[i]) else qmax
        on = aw[i] > 1e-6 if (su[i] or names[i] in offline_ns or ec == "pinned") else True
        if not on:
            continue
        lo = min(LSL[i] if su[i] else 0.0, min(hsl, qmax))
        top = min(hsl, qmax)
        mode = inp.flags.get(names[i], "curve") if opt.cap == "inferred" else opt.cap
        cap = top if mode == "curve" else max(hsl, top)
        ent = {"kind": "gen", "sp": sps[i], "c0": lo, "hi": cap, "lo": lo, "type": gtype[i]}
        if sps[i] in opt.pin or ec == "pinned":
            fixed_net += aw[i]
            fix(sps[i], aw[i])
            ent |= {"fixed": aw[i], "cols": []}
        else:
            fixed_net += lo
            fix(sps[i], lo)
            ent["cols"] = [L.col(names[i], "gen", a, b, ln) for ln, a, b in segments(Q[i], P[i], lo, top)]
            for j in ent["cols"]:
                L.add(bal, j, 1.0)
        res[names[i]] = ent
    # an awarded row with no curve (a package can award a unit with every curve field blank): the DAM cleared it, so it
    # is a price-taker held at its award, as pinned rows and blocks are; dropping it would leave the copper plate short
    # and λ high
    held_nc = 0
    for i in np.where(~has & (aw > 1e-6))[0]:
        if status_class(status[i]) in ("excluded", "unknown") or names[i] in res:
            continue
        fixed_net += aw[i]
        fix(sps[i], aw[i])
        res[names[i]] = {"kind": "gen", "sp": sps[i], "c0": aw[i], "hi": HSL[i] if not np.isnan(HSL[i]) else aw[i],
                         "lo": min(LSL[i], aw[i]), "type": gtype[i], "fixed": aw[i], "cols": []}
        held_nc += 1
    info["gen_award_without_curve"] = held_nc
    info["gen_on"] = sum(1 for e in res.values() if e["kind"] == "gen")

    # ---- ESRs: one bid/offer curve from LSL (charging) to HSL ----
    e = T.get("esr")
    if e is not None and not e.empty:
        unknown |= {str(x) for x in pd.unique(e["Resource Status"]) if status_class(x, ESR_STATUS) == "unknown"}
        Qe, Pe = curve(e)
        awe = e["Awarded Quantity"].fillna(0).to_numpy(float)
        held_esr = 0
        for i in range(len(e)):
            nm, st_ = e["Resource Name"].iat[i], e["Resource Status"].iat[i]
            sc = status_class(st_, ESR_STATUS)  # energy class
            if sc in ("excluded", "unknown"):
                continue
            if np.isnan(Qe[i, 0]):
                if abs(awe[i]) > 1e-6:  # awarded with no curve: held at its award, as a generator is (above)
                    fixed_net += awe[i]
                    fix(e["Settlement Point Name"].iat[i], awe[i])
                    res[nm] = {"kind": "esr", "sp": e["Settlement Point Name"].iat[i], "c0": awe[i], "hi": _f(e["HSL"].iat[i]),
                               "lo": min(_f(e["LSL"].iat[i]), awe[i]), "type": "ESR", "fixed": awe[i], "cols": []}
                    held_esr += 1
                continue
            hsl, lsl = _f(e["HSL"].iat[i]), _f(e["LSL"].iat[i])
            lo, top = max(lsl, np.nanmin(Qe[i])), min(hsl, np.nanmax(Qe[i]))
            mode = inp.flags.get(nm, "curve") if opt.cap == "inferred" else opt.cap
            ent = {"kind": "esr", "sp": e["Settlement Point Name"].iat[i], "c0": lo,
                   "hi": top if mode == "curve" else hsl, "lo": lsl, "type": "ESR"}
            if ent["sp"] in opt.pin or sc == "pinned":
                fixed_net += awe[i]
                fix(ent["sp"], awe[i])
                ent |= {"fixed": awe[i], "cols": []}
            else:
                fixed_net += lo
                fix(ent["sp"], lo)
                ent["cols"] = [L.col(nm, "esr", a, b, ln) for ln, a, b in segments(Qe[i], Pe[i], lo, top)]
                for j in ent["cols"]:
                    L.add(bal, j, 1.0)
            res[nm] = ent
        info["esr_award_without_curve"] = held_esr
    else:
        info["esr_award_without_curve"] = 0

    # ---- Energy-only offers and energy bids ----
    vcols: list[tuple[int, str, str]] = []

    def virtual(tab, awtab, awcol, sign, kind, pre):
        nonlocal fixed_net
        t, a = T[tab], T[awtab]
        if t.empty:
            return 0, 0
        idc = next(c for c in t.columns if c.endswith(" ID"))
        ida = next(c for c in a.columns if c.endswith(" ID"))
        amap = a.groupby([ida, "Settlement Point", "QSE Name"])[awcol].sum()
        Qv, Pv = curve(t, f"{pre} MW", f"{pre} Price")
        n_curve = n_fixed = 0
        for i in range(len(t)):
            sp = t["Settlement Point"].iat[i]
            awv = abs(float(amap.get((t[idc].iat[i], sp, t["QSE Name"].iat[i]), 0.0)))
            bc, mh = t["Block/Curve indicator"].iat[i], t["Multi-Hour Block Indicator"].iat[i]
            q, p = Qv[i], Pv[i]
            m = ~np.isnan(q)
            q, p = np.abs(q[m]), p[m]
            if sp in opt.pin or mh == "Y" or bc == "F" or (bc != "C" and opt.fix_blocks) or len(q) == 0:
                fixed_net += sign * awv
                fix(sp, sign * awv)
                n_fixed += 1
                continue
            if bc != "C":                      # variable block, free: one step at its price
                segs = [(q[0], p[0], 0.0)]
            else:
                segs = [(q[0], p[0], 0.0)] + [(q[k + 1] - q[k], p[k], (p[k + 1] - p[k]) / (q[k + 1] - q[k]))
                                              for k in range(len(q) - 1) if q[k + 1] > q[k] + 1e-9]
            for ln, a0, b0 in segs:
                if kind == "eoo":
                    j = L.col(sp, "eoo", a0, b0, ln)
                    L.add(bal, j, 1.0)
                else:  # bid: minimise -benefit (price non-increasing, b0 <= 0)
                    j = L.col(sp, "eb", -a0, -b0, ln)
                    L.add(bal, j, -1.0)
                vcols.append((j, sp, kind))
            n_curve += 1
        return n_curve, n_fixed

    info["eoo_curve"], info["eoo_fixed"] = virtual("eoo", "eoo_aw", "Energy Only Offer Award in MW", +1, "eoo", "Energy Only Offer")
    info["eb_curve"], info["eb_fixed"] = virtual("eb", "eb_aw", "Energy Only Bid Award in MW", -1, "eb", "Energy Only Bid")
    L.rhs[bal] = (-fixed_net, -fixed_net)

    # ---- AS ----
    ascols: list[tuple[int, str, str]] = []  # (col, resource, product)
    if opt.fix_as:
        _hold_as(L, T, res)
    else:
        info |= _as_rows(L, T, res, inp, opt, ascols)
    ms_build = (time.perf_counter() - t0) * 1e3

    t1 = time.perf_counter()
    st, x, du = L.solve(opt)
    ms_solve = (time.perf_counter() - t1) * 1e3

    # ---- results ----
    # A non-Optimal LP has no prices and no dispatch; a product whose requirement used its slack column has no
    # MCPC (its dual is the slack cost), so both come back NaN and the scoreboard leaves them out.
    ok = st == "Optimal"
    if not ok:
        x = np.full(len(L.cols), np.nan)
    slack_p = {}
    for j, c in enumerate(L.cols):
        if c[1] == "slack" and ok and x[j] > 1e-6:
            slack_p[c[5][3:]] = float(x[j])
    info["as_slack"] = slack_p
    if unknown:
        info["unknown_status"] = sorted(unknown)
    rows = []
    for nm, ent in res.items():
        mw = ent["fixed"] if "fixed" in ent else ent["c0"] + float(sum(x[j] for j in ent["cols"]))
        rows.append((nm, ent["kind"], ent["sp"], mw if ok else np.nan))
    energy = pd.DataFrame(rows, columns=["resource", "kind", "sp", "mw"])
    virt = pd.DataFrame([(sp, k, x[j]) for j, sp, k in vcols], columns=["sp", "kind", "mw"])
    virt = virt.groupby(["sp", "kind"], as_index=False).mw.sum() if len(virt) else virt
    asa = pd.DataFrame([(r, p, x[j]) for j, r, p in ascols if x[j] > 1e-9], columns=["resource", "product", "mw"])
    asa = asa.groupby(["resource", "product"], as_index=False).mw.sum() if len(asa) else asa
    slack = float(sum(slack_p.values()))
    return HourResult(inp.he, st, float(du.get(bal, np.nan)) if ok else np.nan,
                      {p: (float(du.get(f"as:{p}", np.nan)) if ok and p not in slack_p else np.nan) for p in PRODUCTS},
                      energy, virt, asa, getattr(L, "n_lp_cols", 0), ms_build, ms_solve, slack, info)


def _as_rows(L: _LP, T, res, inp: HourInputs, opt: Options, ascols) -> dict:
    for p in PRODUCTS:
        if opt.as_demand == "asdc" and inp.asdc is not None:
            L.rhs[f"as:{p}"] = (0.0, 0.0)
            for ln, a0, b0 in inp.asdc.get(p, []):
                j = L.col(f"asd:{p}", "asd", -a0, -b0, ln, group=f"as:{p}")
                L.add(f"as:{p}", j, -1.0)
        else:
            q = float((inp.as_req or {}).get(p, 0.0))
            L.rhs[f"as:{p}"] = (q, q)

    def block(rname, tab, cap):
        rows_, blks, offs, prods, mws, prices = (tab[c].to_numpy() for c in ("row", "block", "offer", "product", "mw", "price"))
        order = np.lexsort((blks, rows_))
        groups: dict[tuple, list[int]] = {}
        for i in order:
            groups.setdefault((rows_[i], blks[i]), []).append(i)
        for (row, blk), idx in groups.items():
            mw = float(mws[idx[0]])
            js = []
            for i in idx:
                j = L.col(f"a:{rname}:{offs[i]}", "as", prices[i], 0.0, mw, group=f"as:{prods[i]}")
                L.add(f"as:{prods[i]}", j, 1.0)
                js.append((j, prods[i]))
                ascols.append((j, rname, prods[i]))
            if len(js) > 1:
                for j, _ in js:
                    L.add(f"blk:{rname}:{row}:{blk}", j, 1.0)
                L.rhs[f"blk:{rname}:{row}:{blk}"] = (-np.inf, mw)
            if cap:
                for j, prod in js:
                    L.add(f"{'hi' if prod in UP else 'lo'}:{rname}", j, 1.0)

    g = T["gen"]
    gst = dict(zip(g["Resource Name"], g["Resource Status"]))
    gsp = dict(zip(g["Resource Name"], g["Settlement Point Name"]))
    gty = dict(zip(g["Resource Name"], g["Resource Type"].astype(str)))
    ghsl = dict(zip(g["Resource Name"], g["HSL"]))
    et = T.get("esr")
    et = et if et is not None and not et.empty else pd.DataFrame(columns=["Resource Name", "Resource Status", "HSL", "LSL"])
    est = dict(zip(et["Resource Name"], et["Resource Status"]))
    ehsl = dict(zip(et["Resource Name"], et["HSL"]))
    elsl = dict(zip(et["Resource Name"], et["LSL"]))
    n_nocurve = n_norow = 0
    # Combined-cycle configurations share the train's logical Resource Node; with one configuration On-Line,
    # no configuration of that train can sell Off-Line AS (one configuration per train per hour, NP 3.9.1(6)).
    train_on = {e["sp"] for r, e in res.items() if e["kind"] == "gen" and str(e.get("type", "")).startswith("CC")}
    for tabname, namecol in (("gen_as", "Generation Resource Name"), ("esr_as", "Resource Name")):
        t = T.get(tabname)
        if t is None or t.empty:
            continue
        off = inp.as_long[tabname] if tabname in inp.as_long else as_offers(t, namecol)
        for rname, tab in off.groupby("name"):
            ent = res.get(rname)
            if ent is None:
                sc = status_class(gst.get(rname, ""), side=1)
                if tabname == "gen_as" and sc == "offline" and not (
                        gty.get(rname, "").startswith("CC") and gsp.get(rname) in train_on):
                    t2 = tab[tab.offer.isin(OFFLINE_OFFERS)]
                    if len(t2):
                        block(rname, t2, cap=False)
                elif tabname == "esr_as" and rname not in est:
                    n_norow += 1  # AS offers of an ESR with no ESR row this hour: no status, HSL or award
                elif tabname == "esr_as" and status_class(est.get(rname, ""), ESR_STATUS, side=1) == "online" \
                        and opt.esr_nocurve != "off":
                    # An On-Line ESR with AS offers and no energy curve: no DAM energy, so its base point is free
                    # in [LSL, HSL]. "range": up-AS + Reg-Down <= HSL - LSL, the rule the disclosed awards obey
                    # (up-AS reaches HSL - LSL, twice HSL where LSL = -HSL); "hsl": up-AS <= HSL and Reg-Down <=
                    # -LSL, a base point of 0.
                    t2 = tab[~tab.offer.isin(OFFLINE_OFFERS)]
                    if len(t2):
                        block(rname, t2, cap=True)
                        hsl, lsl = max(0.0, _f(ehsl.get(rname))), min(0.0, _f(elsl.get(rname)))
                        if opt.esr_nocurve == "range":
                            L.rows[f"rng:{rname}"] = L.rows.pop(f"hi:{rname}", []) + L.rows.pop(f"lo:{rname}", [])
                            L.rhs[f"rng:{rname}"] = (-np.inf, hsl - lsl)
                        else:
                            L.rhs[f"hi:{rname}"] = (-np.inf, hsl)
                            L.rhs[f"lo:{rname}"] = (-np.inf, -lsl)
                        n_nocurve += 1
                elif tabname == "gen_as" and sc == "online":
                    # On-Line in the COP with no DAM energy offer: its On-Line AS offers are self-committed
                    # (NP 4.4.7.2(8)), so only HSL applies: up-AS <= HSL.
                    t2 = tab[~tab.offer.isin(OFFLINE_OFFERS)]
                    if len(t2):
                        block(rname, t2, cap=True)
                        if f"hi:{rname}" in L.rows:
                            L.rhs[f"hi:{rname}"] = (-np.inf, max(0.0, _f(ghsl.get(rname))))
                        L.rows.pop(f"lo:{rname}", None)
                continue
            t2 = tab[~tab.offer.isin(OFFLINE_OFFERS)]
            if not len(t2):
                continue
            block(rname, t2, cap=True)
            for side in ("hi", "lo"):
                rn = f"{side}:{rname}"
                if rn not in L.rows:
                    continue
                if "fixed" in ent:
                    L.rhs[rn] = (-np.inf, max(0.0, ent["hi"] - ent["fixed"]) if side == "hi" else max(0.0, ent["fixed"] - ent["lo"]))
                else:
                    for j in ent["cols"]:
                        L.add(rn, j, 1.0 if side == "hi" else -1.0)
                    # clamped at 0: an ESR whose LSL sits above its curve top has no up-AS headroom, not a
                    # negative one (which made the LP infeasible)
                    L.rhs[rn] = (-np.inf, max(0.0, ent["hi"] - ent["c0"]) if side == "hi" else max(0.0, ent["c0"] - ent["lo"]))
    la = T.get("load_as")
    if la is not None and not la.empty:
        lo_ = inp.as_long["load_as"] if "load_as" in inp.as_long else as_offers(la, "Load Resource Name")
        for rname, tab in lo_.groupby("name"):
            block(rname, tab, cap=False)
    # Under fixed demand the requirement is the disclosed awards, so an AS-only offer can clear only for a product
    # whose AS-only awards the day's file reports: older packages report no RRS or ECRS award there (NPRR1322 completed
    # the disclosure), and those offers would fill a requirement that never counted them. Against the AS
    # demand curves every AS-only offer clears. "all" and "none" override.
    held: set = set()
    if opt.aso == "none":
        held = set(PRODUCTS)
    elif opt.aso == "disclosed" and not (opt.as_demand == "asdc" and inp.asdc is not None):
        awarded = inp.aso_awarded
        if awarded is None and T.get("aso_aw") is not None:
            from .disclosure import aso_awarded
            awarded = aso_awarded(T)
        if awarded is not None:
            held = set(PRODUCTS) - set(awarded)
    n_held = 0
    ao = T.get("aso")
    if ao is not None and not ao.empty:
        for _, r in ao.iterrows():
            prod = ASO_PRODUCTS.get(str(r["AS Type"]).strip())
            if prod is None:
                continue
            if prod in held:
                n_held += 1
                continue
            # up to five independent blocks, each its own price and quantity (NP 4.4.7.2.1(1)(g)), not a
            # cumulative curve: the awards file awards each block up to its own MW (Quantity1..5 Award)
            for k in range(1, 6):
                mw, pr = r.get(f"AS Only Offer MW{k}"), r.get(f"AS Only Offer Price{k}")
                if pd.isna(mw) or pd.isna(pr) or mw <= 0:
                    continue
                j = L.col("aso", "as", pr, 0.0, mw, group=f"as:{prod}")
                L.add(f"as:{prod}", j, 1.0)
                ascols.append((j, f"ASO:{r['QSE Name']}", prod))
    for p in PRODUCTS:  # keeps the LP feasible if a requirement has no supply; flagged in the result
        j = L.col(f"slack:{p}", "slack", SLACK_COST, 0.0, 1e5, group=f"as:{p}")
        L.add(f"as:{p}", j, 1.0)
    return {"esr_nocurve": n_nocurve, "esr_as_without_row": n_norow, "aso_held": n_held}


def _hold_as(L: _LP, T, res):
    """Diagnostic: shrink each resource's energy range by its disclosed AS awards; no AS rows."""
    for tab in ("gen", "esr"):
        t = T.get(tab)
        if t is None or t.empty:
            continue
        t = t.drop_duplicates("Resource Name").set_index("Resource Name")
        for rname, ent in res.items():
            if "fixed" in ent or rname not in t.index:
                continue
            up = sum(_f(t.at[rname, c]) for p in UP for c in _award_cols(p) if c in t.columns)
            dn = _f(t.at[rname, "RegDown Awarded"]) if "RegDown Awarded" in t.columns else 0.0
            for side, rhs in (("hi", ent["hi"] - ent["c0"] - up), ("lo", ent["c0"] - ent["lo"] - dn)):
                rn = f"fx{side}:{rname}"
                for j in ent["cols"]:
                    L.add(rn, j, 1.0 if side == "hi" else -1.0)
                L.rhs[rn] = (-np.inf, max(rhs, 0.0))


def _award_cols(p):
    from .disclosure import AWARD_COLS
    return AWARD_COLS[p]
