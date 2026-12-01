"""DC-OPF cost resolution and the reported cost: `segments` (pieces per unit's offer curve) on every engine path and
output, and the no-load cost the LP's objective leaves out (`no_load_per_h`)."""
import numpy as np
import pytest
from fastapi.testclient import TestClient

from chatlmp.agent.cli import main
from chatlmp.agent.errors import AgentError
from chatlmp.agent.ops import run_op
from chatlmp.api.serialize import opf_payload
from chatlmp.engine.opf import solve_dc_opf
from chatlmp.model.case import PMAX, PMIN
from chatlmp.model.costs import quadratic_coeffs
from chatlmp.session import Session


def _quadratic_optimum(s: Session, demand: float) -> tuple[float, float]:
    """The economic dispatch with the units' exact quadratic costs (an unrated case: no network limit binds): (λ, cost
    above 0 MW), by bisection on λ."""
    st, topo = s.state, s.topo
    gens = np.flatnonzero(topo.gen_on & topo.live[topo.gen_bus])
    c2, c1 = quadratic_coeffs(s.gencost(), s.case.ng)
    c2, c1 = c2[gens], c1[gens]
    assert np.all(c2 > 0)
    hi = st.pmax[gens]
    lo = np.minimum(s.case.gen[gens, PMIN], hi)

    def p(lam):
        return np.clip((lam - c1) / (2 * c2), lo, hi)

    a, b = 0.0, 1e4
    for _ in range(200):
        m = 0.5 * (a + b)
        a, b = (m, b) if p(m).sum() < demand else (a, m)
    pg = p(0.5 * (a + b))
    return 0.5 * (a + b), float(np.sum(c2 * pg ** 2 + c1 * pg))


def test_segments_approach_the_quadratic_optimum(ieee118):
    """More pieces per unit approach the quadratic-cost answer from above, monotonically (each doubling nests the
    breakpoints of the last, and a piece priced at its midpoint's marginal cost is the curve's chord)."""
    s = Session("ieee118")
    runs = {n: s.opf(engine="kernel", segments=n) for n in (1, 2, 4, 8, 16, 32)}
    lam_q, cost_q = _quadratic_optimum(s, float(runs[4].pg.sum()))
    obj = [runs[n].objective for n in sorted(runs)]
    assert all(b <= a + 1e-6 * abs(a) for a, b in zip(obj, obj[1:])), obj
    assert obj[0] > obj[-1] + 1.0  # it really moves
    assert all(o >= cost_q - 1e-6 * abs(cost_q) for o in obj)
    assert obj[-1] - cost_q < (runs[4].objective - cost_q) / 10
    # λ is the marginal piece's price: within one piece's rise in marginal cost of the quadratic λ, 2·c2·(Pmax − Pmin)/N
    c2, _ = quadratic_coeffs(s.gencost(), s.case.ng)
    rise = float(np.max(2 * c2 * (s.state.pmax - np.minimum(s.case.gen[:, PMIN], s.state.pmax))))
    for n, r in runs.items():
        assert abs(r.lam - lam_q) <= rise / n + 1e-6, (n, r.lam, lam_q)
        assert r.segments == n
        k = solve_dc_opf(s.case, s.topo, pd=s.pd, gencost=s.gencost(), pmax=s.state.pmax,
                         pmin=np.minimum(s.case.gen[:, PMIN], s.state.pmax), segments=n)
        assert k.objective == pytest.approx(r.objective, rel=1e-12)


def test_kept_lp_is_kept_per_segments(ieee118):
    """The kernel's kept LP (`DCOPFModel`) is one per switching state and segment count: a re-solve at another count
    is that count's LP, not the last one's."""
    s = Session("ieee118")
    s.approx.opf_lp_reuse = True
    a = s.opf(engine="kernel", segments=4)
    b = s.opf(engine="kernel", segments=8)
    s.approx.opf_lp_reuse = False
    fresh = s.opf(engine="kernel", segments=8)
    assert b.objective == fresh.objective and b.objective < a.objective
    assert np.array_equal(b.pg, fresh.pg)


@pytest.mark.slow
def test_engines_agree_at_other_segments(texas, monkeypatch):
    """Kernel and PyPSA give the same answer at any segment count, in this process and in the isolated one."""
    pytest.importorskip("pypsa")
    from chatlmp.pypsa_model import isolate

    s = Session("texas2k")
    s.apply({"op": "renewables", "fraction": 0.8})
    k = s.opf(engine="kernel", segments=7)
    p = s.opf(engine="pypsa", segments=7)
    k4 = s.opf(engine="kernel", segments=4)
    assert abs(k.objective - k4.objective) > 1.0
    seen = []

    def in_process(net, branch_on, gen_on, pd_, gencost, pmax, pmin, segments):
        seen.append(segments)
        return isolate._solve({"net": net, "branch_on": branch_on, "gen_on": gen_on, "pd": pd_, "gencost": gencost,
                               "pmax": pmax, "pmin": pmin, "segments": segments})

    monkeypatch.setattr(isolate, "isolate", lambda nb: True)
    monkeypatch.setattr(isolate, "opf", in_process)
    iso = s.opf(engine="pypsa", segments=7)
    assert seen == [7]
    live = s.topo.live & (s.pd != 0)
    gb = s.topo.gen_bus
    for other in (p, iso):
        assert other.segments == 7
        assert np.max(np.abs(k.lmp[live] - other.lmp[live])) <= 1e-6
        assert np.max(np.abs(np.bincount(gb, k.pg - other.pg, minlength=s.case.nb))) <= 1e-3
        assert abs(k.objective - other.objective) <= 1e-9 * abs(k.objective)
        assert other.no_load == k.no_load


def test_op_takes_segments(ieee118, capsys):
    base = run_op("opf", {"case": "ieee118"})
    fine = run_op("opf", {"case": "ieee118", "segments": 16})
    assert base["summary"]["segments"] == 4 and fine["summary"]["segments"] == 16
    assert fine["summary"]["cost_per_h"] < base["summary"]["cost_per_h"]
    assert fine["provenance"]["run"] != base["provenance"]["run"]
    assert "16-piece" in fine["summary"]["note"] and "segments" in fine["summary"]["note"]
    for bad in (0, 51):
        with pytest.raises(AgentError) as e:
            run_op("opf", {"case": "ieee118", "segments": bad})
        assert e.value.code == "invalid_input"
    assert main(["opf", "--case", "ieee118", "--segments", "16", "--limit", "1"]) == 0
    import json

    assert json.loads(capsys.readouterr().out)["summary"]["segments"] == 16
    assert main(["opf", "--case", "ieee118", "--segments", "0"]) != 0


def test_api_takes_segments(ieee118):
    from chatlmp.api.app import app

    client = TestClient(app, base_url="http://127.0.0.1")
    sid = client.post("/api/sessions", json={"case": "ieee118", "mode": "dc"}).json()["network"]["session"]
    a = client.post(f"/api/sessions/{sid}/opf", json={}).json()["summary"]
    b = client.post(f"/api/sessions/{sid}/opf", json={"segments": 16}).json()["summary"]
    assert a["segments"] == 4 and b["segments"] == 16 and b["cost_per_h"] < a["cost_per_h"]
    assert "4-piece" in a["note"] and "no-load" in a["note"]
    assert client.post(f"/api/sessions/{sid}/opf", json={"segments": 51}).status_code == 422


def _table(s: Session, c0: np.ndarray, pwl: int) -> dict:
    """A cost table over the units: each its case polynomial with no-load cost `c0`, and unit `pwl` a piecewise-linear
    curve whose cost at 0 MW is 50 $/h."""
    gc = s.gencost()
    c2, c1 = quadratic_coeffs(gc, s.case.ng)
    out = {}
    for g, name in enumerate(s.view.gen_names):
        out[str(name)] = [2, 0, 0, 3, float(c2[g]), float(c1[g]), float(c0[g])]
    hi = max(float(s.case.gen[pwl, PMAX]), 1.0)
    out[str(s.view.gen_names[pwl])] = [1, 0, 0, 3, 0.0, 50.0, hi / 2, 50.0 + 20.0 * hi / 2, hi, 50.0 + 50.0 * hi]
    return out


def test_no_load_cost_is_reported_beside_the_objective(ieee118):
    """The LP's objective is the units' cost above 0 MW; the no-load cost (a polynomial's c0, a piecewise-linear curve's
    cost at 0 MW) of the units it dispatches is `no_load_per_h`, and no LMP, dispatch or objective moves with it."""
    s = Session("ieee118")
    ng = s.case.ng
    c0 = 100.0 + np.arange(ng)
    off = int(np.flatnonzero(s.state.gen_on)[3])
    pwl = int(np.flatnonzero(s.state.gen_on)[0])
    s.apply({"op": "gen_status", "gen": off, "on": False})
    s.apply({"op": "cost_model", "model": "zero", "costs": _table(s, np.zeros(ng), pwl)})
    zero = s.opf(engine="kernel")
    s.apply({"op": "cost_model", "model": "noload", "costs": _table(s, c0, pwl)})
    r = s.opf(engine="kernel")
    on = s.topo.gen_on & s.topo.live[s.topo.gen_bus]
    want = float(c0[on].sum() - c0[pwl] + 50.0)
    assert r.no_load == pytest.approx(want, rel=1e-12) and zero.no_load == pytest.approx(50.0)
    assert r.objective == zero.objective
    assert np.array_equal(r.lmp, zero.lmp, equal_nan=True) and np.array_equal(r.pg, zero.pg)
    p = opf_payload(s, r)["summary"]
    assert p["no_load_per_h"] == pytest.approx(want, abs=0.01)
    assert p["cost_per_h"] == round(r.objective, 0)
    assert "no-load" in p["note"] and "no_load_per_h" in p["note"]


def test_objective_plus_no_load_is_the_full_cost(ieee118):
    """With piecewise-linear costs (offered exactly) the objective plus `no_load` is MATPOWER's objective: Σ each unit's
    curve at its dispatch."""
    s = Session("ieee118")
    rng = np.random.default_rng(3)
    table = {}
    for g, name in enumerate(s.view.gen_names):
        hi = max(float(s.case.gen[g, PMAX]), 1.0)
        y0, m1, m2 = float(rng.uniform(0, 500)), float(rng.uniform(10, 30)), float(rng.uniform(31, 60))
        table[str(name)] = [1, 0, 0, 3, 0.0, y0, hi / 2, y0 + m1 * hi / 2, hi, y0 + m1 * hi / 2 + m2 * hi / 2]
    s.apply({"op": "cost_model", "model": "pwl", "costs": table})
    r = s.opf(engine="kernel")
    on = s.topo.gen_on & s.topo.live[s.topo.gen_bus]
    full = 0.0
    for g in np.flatnonzero(on):
        xs, ys = np.array(table[str(s.view.gen_names[g])][4::2]), np.array(table[str(s.view.gen_names[g])][5::2])
        full += float(np.interp(r.pg[g], xs, ys))
    assert r.objective + r.no_load == pytest.approx(full, rel=1e-9)
    assert "exactly" in opf_payload(s, r)["summary"]["note"]


RATED = ["branch_rating branch=6 mva=200"]  # one rated IEEE 118 branch: something to monitor, nothing on penalty


def test_scopf_op_says_the_same(ieee118):
    """SCOPF dispatches on the same offer curves with the same no-load-free objective: its op says so in the OPF's
    words, on both engines, and a clean run still has no warning `notes`."""
    opf = run_op("opf", {"case": "ieee118", "segments": 16})["summary"]
    for engine in ("kernel", "pypsa"):
        out = run_op("scopf", {"case": "ieee118", "edits": RATED, "segments": 16, "engine": engine, "limit": 1})
        sm = out["summary"]
        assert out["certified"] and "notes" not in out
        assert sm["segments"] == 16 and sm["no_load_per_h"] == 0.0 and sm["note"] == opf["note"]


def test_scopf_api_says_the_same(ieee118):
    from chatlmp.api.app import app

    client = TestClient(app, base_url="http://127.0.0.1")
    sid = client.post("/api/sessions", json={"case": "ieee118", "mode": "dc"}).json()["network"]["session"]
    opf = client.post(f"/api/sessions/{sid}/opf", json={"segments": 8}).json()["summary"]
    r = client.post(f"/api/sessions/{sid}/scopf", json={"limit": 1, "segments": 8}).json()
    for sm in (r["summary"], r["scopf"]):
        assert sm["segments"] == 8 and sm["no_load_per_h"] == 0.0 and sm["note"] == opf["note"]


def test_scopf_reports_no_load_cost(ieee118):
    """The SCOPF's no-load cost is the OPF's, on both engines, and leaves its prices and objective alone."""
    from chatlmp.engine.scopf import ScopfOptions

    s = Session("ieee118")
    ng = s.case.ng
    pwl = int(np.flatnonzero(s.state.gen_on)[0])
    s.apply({"op": "cost_model", "model": "zero", "costs": _table(s, np.zeros(ng), pwl)})
    zero = s.scopf(ScopfOptions(), engine="kernel")
    s.apply({"op": "cost_model", "model": "noload", "costs": _table(s, 100.0 + np.arange(ng), pwl)})
    opf = s.opf(engine="kernel")
    for engine in ("kernel", "pypsa"):
        r = s.scopf(ScopfOptions(), engine=engine)
        assert r.no_load == pytest.approx(opf.no_load, rel=1e-12) and r.no_load > 1000
        assert r.cost == pytest.approx(zero.cost, rel=1e-9)
        assert np.allclose(r.lmp, zero.lmp, atol=1e-6, equal_nan=True)
