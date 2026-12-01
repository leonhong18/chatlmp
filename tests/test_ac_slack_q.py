"""The reference (slack) unit's reactive limit: never enforced (as in pandapower; MATPOWER moves the slack instead),
so a converged solve with limits on reports any excess, in the engine result, the `ac` op and the API alike."""
import numpy as np
import pytest
from fastapi.testclient import TestClient

from chatlmp.engine.acpf import ACOptions, ac_power_flow
from chatlmp.engine.network import topology
from chatlmp.model.case import QG, QMAX, QMIN, Case
from chatlmp.model.matpower import parse_matpower


def _matpower_text(ppc: dict) -> str:
    def matrix(a):
        return "\n".join("\t" + "\t".join(repr(float(x)) for x in row) + ";" for row in np.asarray(a, dtype=float))

    return (f"function mpc = case14\nmpc.version = '2';\nmpc.baseMVA = {float(ppc['baseMVA'])};\n"
            + "".join(f"mpc.{k} = [\n{matrix(ppc[k])}\n];\n" for k in ("bus", "gen", "branch")))


@pytest.fixture(scope="module")
def case14(tmp_path_factory) -> Case:
    """PYPOWER's case14 through the MATPOWER parser: its slack (bus 1, Qmin 0) absorbs about 16.5 MVAr."""
    pypower = pytest.importorskip("pypower.api")
    p = tmp_path_factory.mktemp("case14") / "case14.m"
    p.write_text(_matpower_text(pypower.case14()))
    m = parse_matpower(p)
    return Case(id="case14", name="case14", base_mva=float(m["baseMVA"]), bus=m["bus"], gen=m["gen"],
                branch=m["branch"])


def test_case14_reports_the_slack_below_qmin(case14):
    """MATPOWER (ENFORCE_Q_LIMS) limits this unit; the kernel, like pandapower, does not, and now says so."""
    pypower = pytest.importorskip("pypower.api")
    ref, ok = pypower.runpf(pypower.case14(), pypower.ppoption(VERBOSE=0, OUT_ALL=0, PF_TOL=1e-10))
    assert ok
    r = ac_power_flow(case14, topology(case14), opts=ACOptions(tol=1e-10))
    assert r.converged and r.q_limited == []
    assert abs(r.qg[0] - ref["gen"][0, QG]) < 1e-6  # the solve's numbers are MATPOWER's without limits
    assert len(r.ref_q) == 1
    row = r.ref_q[0]
    assert row["gen"] == 0 and row["bus"] == 1 and row["limit"] == "qmin" and row["qmin"] == 0.0
    assert row["excess_mvar"] == pytest.approx(case14.gen[0, QMIN] - r.qg[0]) and row["excess_mvar"] > 16
    # with limits off nothing is enforced anywhere, so nothing is reported
    assert ac_power_flow(case14, topology(case14), opts=ACOptions(enforce_q_limits=False)).ref_q == []


def test_every_island_reports_its_own_reference(case14):
    """Two copies of case14, unconnected: one reference each, one below Qmin and one above Qmax."""
    c = case14
    bus2, gen2, br2 = c.bus.copy(), c.gen.copy(), c.branch.copy()
    bus2[:, 0] += 100
    gen2[:, 0] += 100
    br2[:, :2] += 100
    gen2[0, QMIN], gen2[0, QMAX] = -100.0, -20.0  # its slack gives about -16.5: 3.5 MVAr above Qmax
    two = Case(id="case14x2", name="case14x2", base_mva=c.base_mva, bus=np.r_[c.bus, bus2], gen=np.r_[c.gen, gen2],
               branch=np.r_[c.branch, br2])
    topo = topology(two)
    assert len(topo.refs) == 2
    r = ac_power_flow(two, topo)
    assert r.converged
    rows = {row["bus"]: row for row in r.ref_q}
    assert set(rows) == {1, 101}
    assert rows[1]["limit"] == "qmin" and rows[101]["limit"] == "qmax"
    assert rows[101]["gen"] == c.ng and rows[101]["excess_mvar"] == pytest.approx(r.qg[c.ng] + 20.0)


def test_both_engines_report_it(ieee300):
    """IEEE 300's slack (bus 7049, Qmax 10) ends near 38.8 MVAr; the PyPSA engine's result reports it the same way."""
    from chatlmp.session import Session

    s = Session("ieee300")
    k = s.solve("ac", engine="kernel")["ac"]
    p = s.solve("ac", engine="pypsa")["ac"]
    assert k.converged and p.converged and p.engine == "pypsa"
    assert len(k.ref_q) == len(p.ref_q) == 1
    assert k.ref_q[0]["gen"] == p.ref_q[0]["gen"] and k.ref_q[0]["limit"] == p.ref_q[0]["limit"] == "qmax"
    assert abs(k.ref_q[0]["excess_mvar"] - p.ref_q[0]["excess_mvar"]) < 1e-6 and k.ref_q[0]["excess_mvar"] > 20
    assert s.solve("ac", engine="kernel", enforce_q_limits=False)["ac"].ref_q == []


def test_ac_op_warns(ieee300):
    from chatlmp.agent.ops import run_op

    out = run_op("ac", {"case": "ieee300"})
    assert out["converged"]
    (row,) = out["diagnostics"]["ref_q"]
    assert row["limit"] == "qmax" and row["excess_mvar"] > 20 and row["key"]
    (note,) = out["notes"]
    assert row["key"] in note and f"bus {row['bus']}" in note and f"{row['excess_mvar']} MVAr above its Qmax" in note
    off = run_op("ac", {"case": "ieee300", "enforce_q_limits": False})
    assert "notes" not in off and "ref_q" not in off["diagnostics"]


def test_api_ac_solve_warns(ieee300):
    from chatlmp.api.app import app

    with TestClient(app, base_url="http://127.0.0.1") as c:
        sid = c.post("/api/sessions", json={"case": "ieee300", "mode": "dc"}).json()["network"]["session"]
        res = c.post(f"/api/sessions/{sid}/solve", json={"mode": "ac"}).json()
        assert res["converged"]
        (row,) = res["diagnostics"]["ref_q"]
        assert row["limit"] == "qmax" and row["excess_mvar"] > 20 and row["key"]
        (note,) = res["notes"]
        assert row["key"] in note and f"bus {row['bus']}" in note and "MVAr above its Qmax" in note
        off = c.post(f"/api/sessions/{sid}/solve", json={"mode": "ac", "enforce_q_limits": False}).json()
        assert "notes" not in off and "ref_q" not in off["diagnostics"]
