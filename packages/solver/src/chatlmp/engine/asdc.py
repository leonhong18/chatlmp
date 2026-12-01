"""ERCOT's AS demand curves from an hour's AS Plan, by Nodal Protocols 4.4.12(4)-(9).

`rebuild(req)` turns one hour's requirement per product into ASDC points {product: (Q, P)}: the Minimum
Contingency Level split, the AORDC points in 1 MW steps beyond it, the minimum-price spacing and the $15 floor.
`segments` turns those points into demand segments for an LP. The formulas are public arithmetic, not data; the SCOPF's
reserves (`reserves.py`) read them from here.

`AORDC` holds regression parameters from ERCOT's posted AORDC workbook ("AORDC Regression Fit Parameters for RTC+B
Go-Live"): mu* = 675, sigma* = 1,524 with VOLL $5,000 (HCAP); mu* = 532, sigma* = 1,634 with $2,000 (LCAP/ECAP). The
core ships these four numbers as defaults and reads no ERCOT file. They are ERCOT's contents, four parameters
reproduced unmodified from that workbook (source: ERCOT), redistributed under ERCOT's Terms of Use,
https://www.ercot.com/help/terms, item 5 (the package's NOTICE).
"""
from __future__ import annotations

import numpy as np
from scipy.stats import norm

AORDC = {5000.0: (675.0, 1524.0), 2000.0: (532.0, 1634.0)}  # VOLL -> (mu*, sigma*), from the AORDC workbook
MCL = 3000.0
PCT = {"RUPCT": 0.90, "RRSPCTMAX": 0.90, "ECRSPCTMAX": 0.30}
ECRSMWMIN, NSMWMIN = 40.0, 10.0
MAX_PRICE_ADDER = {"REGUP": 4052.0, "RRS": 2051.0, "ECRS": 50.0, "NSPIN": 0.0}
MIN_PRICE = {"REGUP": 250.0, "RRS": 100.0}
FLOOR = 15.0


def _r(x: float) -> int:
    """ERCOT rounds MW half up (2218.5 -> 2219); Python's round() is half-to-even."""
    return int(np.floor(x + 0.5))


def rebuild(req: dict, voll: float = 5000.0) -> dict:
    """ASDC points {product: (Q, P)} from one hour's AS Plan (NP 4.4.12(4)-(9))."""
    mu, sigma = AORDC[voll]
    ru, rrs, ecrs, ns = (float(req.get(p, 0.0)) for p in ("REGUP", "RRS", "ECRS", "NSPIN"))
    # (7)(a) the Minimum Contingency Level split
    rumw = PCT["RUPCT"] * ru
    if rumw + PCT["RRSPCTMAX"] * rrs + PCT["ECRSPCTMAX"] * ecrs + NSMWMIN < MCL:
        ecrsmw, rrsmw = PCT["ECRSPCTMAX"] * ecrs, PCT["RRSPCTMAX"] * rrs
        nsmw = MCL - rumw - rrsmw - ecrsmw
        residual = "NSPIN"
    elif rumw + PCT["RRSPCTMAX"] * rrs + ECRSMWMIN + NSMWMIN > MCL:
        ecrsmw, nsmw = ECRSMWMIN, NSMWMIN
        rrsmw = PCT["RRSPCTMAX"] * rrs - (PCT["RRSPCTMAX"] * rrs + rumw - (MCL - ECRSMWMIN - NSMWMIN))
        residual = "RRS"
    else:
        over = 0.5 * (rumw + PCT["RRSPCTMAX"] * rrs + PCT["ECRSPCTMAX"] * ecrs - (MCL - NSMWMIN))
        rrsmw, ecrsmw, nsmw = PCT["RRSPCTMAX"] * rrs - over, PCT["ECRSPCTMAX"] * ecrs - over, NSMWMIN
        residual = "ECRS"
    mcl = {"REGUP": _r(rumw), "RRS": _r(rrsmw), "ECRS": _r(ecrsmw), "NSPIN": _r(nsmw)}
    # the four points sum to the MCL: the branch's residual product absorbs the rounding (NSPIN and RRS are the
    # formulas' own residuals in the first two branches; in the third, ECRS takes what independent rounding leaves,
    # which matched ERCOT's posted curves in the hours compared when this was written)
    mcl[residual] = int(MCL) - sum(v for p, v in mcl.items() if p != residual)
    # (6)(c) AORDC points in 1 MW steps beyond the MCL, while the price is above $0.01
    k = np.arange(0, 20000)
    price = voll * (1.0 - norm.cdf(k, mu, sigma))
    K = int(np.searchsorted(-price, -0.01, side="left"))
    price = np.round(price[:K], 2)
    taken = np.zeros(K, bool)
    seg: dict[str, list[int]] = {p: [] for p in ("REGUP", "RRS", "ECRS", "NSPIN")}

    def spaced(p, n, kmin):
        """(7)(b)(i)-(ii): n evenly spaced segments from the first free one to the product's minimum price."""
        kend = int(np.searchsorted(-price, -MIN_PRICE[p], side="right")) - 1
        free = np.where(~taken[: kend + 1])[0]
        free = free[free >= kmin]
        if n <= 0 or len(free) == 0:
            return
        pick = free[np.unique(np.floor(np.linspace(0, len(free) - 1, min(n, len(free))) + 0.5).astype(int))]  # half up
        taken[pick] = True
        seg[p] = list(pick)

    spaced("REGUP", _r(ru) - mcl["REGUP"], 0)
    spaced("RRS", _r(rrs) - mcl["RRS"], 0)
    # (iii) ECRS and Non-Spin alternate over the remaining segments until both requirements are met, (iv) the rest
    need = {"ECRS": _r(ecrs) - mcl["ECRS"], "NSPIN": _r(ns) - mcl["NSPIN"]}
    turn = "ECRS"
    for kk in np.where(~taken)[0]:
        if need["ECRS"] <= 0 and need["NSPIN"] <= 0:
            seg["NSPIN"].append(kk)
            continue
        if need[turn] <= 0:
            turn = "NSPIN" if turn == "ECRS" else "ECRS"
        seg[turn].append(kk)
        need[turn] -= 1
        turn = "NSPIN" if turn == "ECRS" else "ECRS"
    out = {}
    for p in ("REGUP", "RRS", "ECRS", "NSPIN"):
        top = voll + MAX_PRICE_ADDER[p]
        prices = price[np.asarray(seg[p], int)] if seg[p] else np.zeros(0)
        q = np.concatenate([[0.0, mcl[p]], mcl[p] + 1.0 + np.arange(len(prices))])
        pr = np.concatenate([[top, top], prices])
        reqp = float(req.get(p, 0.0))
        pr = np.where(q <= reqp + 1e-9, np.maximum(pr, FLOOR), pr)   # (9) the $15 floor over the plan quantity
        out[p] = (q, pr)
    rd = float(req.get("REGDN", 0.0))
    out["REGDN"] = (np.array([0.0, rd]), np.array([voll, voll]))   # (4) Reg-Down: VOLL over its plan
    return out


def segments(Q: np.ndarray, P: np.ndarray, sa_pos: float = 0.0, sa_neg: float = 0.0) -> list[tuple]:
    """Demand segments (len, price_start, slope) through the curve points, after self-arranged netting."""
    segs = []
    if sa_neg > 0:
        segs.append((sa_neg, float(P[0]), 0.0))
    for k in range(len(Q) - 1):
        q0, q1 = Q[k] - sa_pos, Q[k + 1] - sa_pos
        if q1 <= 1e-9 or Q[k + 1] <= Q[k] + 1e-9:
            continue
        p0, p1 = P[k], P[k + 1]
        if q0 < 0:                       # the self-arranged MW cover the start of this piece
            p0 = p0 + (p1 - p0) * (-q0) / (q1 - q0)
            q0 = 0.0
        segs.append((q1 - q0, float(p0), float((p1 - p0) / (q1 - q0))))
    return segs
