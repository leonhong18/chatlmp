"""Piecewise-linear costs (MATPOWER gencost model 1) are offered piece for piece, never as one mean slope.

MATPOWER's model 1 gives a unit's cost as breakpoints (p_1, f_1), ..., (p_n, f_n): the cost is linear between
neighbouring points, so the marginal cost is the slope of the piece the unit is on. A dispatch LP that offers each
piece at its own slope prices an uncongested system at the slope of the marginal piece; flattening the curve to its
mean slope prices it at that mean instead, which is what the dispatch LPs did (model/costs.py `quadratic_coeffs`).

The hand-solved cases below give every IEEE 118 unit the same convex curve in fractions of its own Pmax (Pmin 0), so
the merit order fills every unit's first piece, then every unit's second, and so on: the system's marginal piece is
the one holding the load's share of the fleet's capacity, and with no branch limit binding every LMP is its slope.
"""
from __future__ import annotations

import re

import numpy as np
import pytest

from chatlmp.engine.network import topology
from chatlmp.engine.opf import DCOPFModel, solve_dc_opf
from chatlmp.engine.scopf import ScopfOptions, solve_scopf
from chatlmp.model.case import PD, PMAX, PMIN
from chatlmp.model.costs import offer_curves

# (fractions of Pmax at the breakpoints, slope of each piece in $/MWh): three pieces, and six (more than the four
# pieces a polynomial cost is offered as)
THREE = ([0.0, 0.3, 0.7, 1.0], [10.0, 30.0, 90.0])
SIX = ([0.0, 0.1, 0.2, 0.4, 0.6, 0.8, 1.0], [5.0, 10.0, 20.0, 40.0, 60.0, 90.0])


def pwl_gencost(pmax: np.ndarray, curve) -> np.ndarray:
    """One model-1 row per unit: the curve's breakpoints at its fractions of the unit's Pmax, cost 0 at p = 0."""
    fr, slopes = curve
    rows = []
    for p in pmax:
        xs = np.asarray(fr) * p
        ys = np.r_[0.0, np.cumsum(np.diff(xs) * np.asarray(slopes))]
        rows.append([1, 0, 0, len(xs), *np.column_stack([xs, ys]).ravel()])
    return np.array(rows, dtype=float)


def marginal_slope(load: float, fleet: float, curve) -> float:
    """The slope of the piece holding `load` when every unit fills its pieces in merit order (all alike in shares)."""
    fr, slopes = curve
    share = load / fleet
    k = int(np.searchsorted(np.asarray(fr)[1:], share))  # the piece whose upper breakpoint is the first above it
    return slopes[k]


@pytest.fixture(scope="module")
def flat_pmin(ieee118):
    c = ieee118.copy()
    c.gen[:, PMIN] = 0.0
    return c


@pytest.mark.parametrize("curve, expect", [(THREE, 30.0), (SIX, 40.0)])
def test_the_kernel_opf_prices_the_marginal_piece(flat_pmin, curve, expect):
    """Load 4,242 MW against a fleet of 9,966 MW: a 42.6 % share. THREE's pieces hold 0-30 %, 30-70 % and 70-100 %, so
    the second ($30/MWh) is marginal; SIX's hold 0-10-20-40-60-80-100 %, so the fourth ($40/MWh) is. The mean slopes the
    curves were flattened to are $42 (0.3·10 + 0.4·30 + 0.3·90) and $43.5, which every LMP showed."""
    c = flat_pmin
    pmax = c.gen[:, PMAX]
    load = float(c.bus[:, PD].sum())
    assert marginal_slope(load, float(pmax.sum()), curve) == expect
    gc = pwl_gencost(pmax, curve)
    topo = topology(c)
    r = solve_dc_opf(c, topo, gencost=gc)
    assert np.nanmax(np.abs(r.lmp - expect)) < 1e-3, (np.nanmin(r.lmp), np.nanmax(r.lmp))
    # every unit sits on the curve's pieces in merit order: none beyond the marginal piece's upper breakpoint
    fr = np.asarray(curve[0])
    top = fr[int(np.searchsorted(fr[1:], load / pmax.sum())) + 1]
    assert np.all(r.pg <= top * pmax + 1e-6)
    # the objective is the curve's own cost of that dispatch
    xs = gc[:, 4::2][:, :len(fr)]
    ys = gc[:, 5::2][:, :len(fr)]
    cost = sum(np.interp(r.pg[g], xs[g], ys[g]) for g in range(c.ng) if pmax[g] > 0)
    assert abs(r.objective - cost) < 1e-3 * max(1.0, cost)
    # the kept LP re-solved with these numbers is the same LP (DCOPFModel, the session's path)
    m = DCOPFModel(c, topo)
    m.solve(c.bus[:, PD], c.gencost)  # a polynomial solve first, then the curves
    again = m.solve(c.bus[:, PD], gc)
    assert np.allclose(again.lmp, r.lmp, atol=1e-6) and np.allclose(again.pg, r.pg, atol=1e-6)


def test_the_scopf_prices_the_marginal_piece(flat_pmin):
    c = flat_pmin
    gc = pwl_gencost(c.gen[:, PMAX], THREE)
    r = solve_scopf(c, topology(c), c.bus[:, PD], gc, None, None, ScopfOptions(contingencies="none"))
    lmp = np.asarray(r.lmp, dtype=float)
    assert np.nanmax(np.abs(lmp - 30.0)) < 1e-3, (np.nanmin(lmp), np.nanmax(lmp))


def test_offer_curves_carry_the_breakpoints():
    """A curve with breakpoints off the equal pieces, Pmin inside its first piece and Pmax past its last point:
    the offer is its own pieces between Pmin and Pmax, the last one extended at its slope (as MATPOWER does)."""
    gc = np.array([[1, 0, 0, 3, 0.0, 0.0, 30.0, 300.0, 80.0, 1300.0]])  # 10 $/MWh to 30 MW, then 20 $/MWh to 80
    lo, hi = np.array([12.0]), np.array([100.0])
    w, s = offer_curves(np.zeros(1), np.zeros(1), lo, hi, 4, gencost=gc)
    keep = w[0] > 0
    assert np.allclose(w[0][keep], [18.0, 50.0, 20.0]) and np.allclose(s[0][keep], [10.0, 20.0, 20.0])
    assert abs(float(w.sum()) - 88.0) < 1e-9


def _matpower_with(text: str, gencost: np.ndarray) -> str:
    rows = "\n".join("\t" + "\t".join(f"{v:.10g}" for v in r) + ";" for r in gencost)
    return re.sub(r"mpc\.gencost\s*=\s*\[.*?\];", lambda _m: f"mpc.gencost = [\n{rows}\n];", text, flags=re.S)


@pytest.fixture(scope="module")
def pwl_upload(tmp_path_factory, ieee118):
    """IEEE 118 uploaded as a MATPOWER file whose gencost is THREE in model 1 and every Pmin 0 (as a user meets it)."""
    from chatlmp.agent.ops import run_op
    from chatlmp.cases import get_provider
    from chatlmp.cases import uploads as U

    src = get_provider("ieee118").path.read_text()
    pmax = ieee118.gen[:, PMAX]
    text = _matpower_with(src, pwl_gencost(pmax, THREE))
    # every unit's Pmin (column 10 of mpc.gen) to 0, so the hand-solved merit order holds
    head, _, rest = text.partition("mpc.gen = [")
    body, _, tail = rest.partition("];")
    lines = []
    for ln in body.splitlines():
        vals = ln.strip().rstrip(";").split()
        if len(vals) >= 10:
            vals[9] = "0"
            ln = "\t" + "\t".join(vals) + ";"
        lines.append(ln)
    text = head + "mpc.gen = [" + "\n".join(lines) + "];" + tail
    f = tmp_path_factory.mktemp("pwl") / "case118pwl.m"
    f.write_text(text)
    out = run_op("cases.import", {"files": [str(f)], "title": "pwl"})
    cid = out["case"]["id"]
    yield cid
    U.delete(cid.removeprefix(U.PREFIX))


@pytest.mark.parametrize("engine", ["kernel", "pypsa"])
def test_an_uploaded_piecewise_case_prices_the_marginal_piece(pwl_upload, engine):
    """The user's path: `chatlmp opf --case upload-…` on a MATPOWER file with model-1 costs, on both engines."""
    if engine == "pypsa":
        pytest.importorskip("pypsa")
    from chatlmp.agent.ops import run_op

    out = run_op("opf", {"case": pwl_upload, "engine": engine, "full": True})
    lmp = np.asarray(out["tables"]["bus"]["lmp"], dtype=float)
    assert np.nanmax(np.abs(lmp - 30.0)) < 1e-2, (engine, np.nanmin(lmp), np.nanmax(lmp))


def test_the_marginal_units_are_on_the_marginal_piece(pwl_upload):
    """`sens dlmp` names the units strictly inside an offer piece: on this curve the second piece, at $30/MWh."""
    from chatlmp.agent.ops import run_op

    out = run_op("sens.dlmp", {"case": pwl_upload, "at": "bus:1", "full": True})
    m = out["tables"]["marginal"]
    assert len(m["gen"]) >= 1
    assert np.allclose(np.asarray(m["cost"], dtype=float), 30.0, atol=1e-2) and set(m["segment"]) == {2}
