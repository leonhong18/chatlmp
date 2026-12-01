"""`sens dlmp` and `sens fd` on Texas2k: the price decomposition closes, the price is the marginal cost of load,
finite differences match the analytic factors, and OPF price steps are reported as kinks."""
import numpy as np
import pytest

from chatlmp.agent.errors import AgentError
from chatlmp.agent.ops import evaluate, get, run_op, validate

STRESSED = ["renewables fraction=0.95"]  # binding constraints, so prices separate


def frame(command: str, inputs: dict):
    op = get(command)
    return evaluate(op, validate(op, inputs))[0]


# ---- sens dlmp ---------------------------------------------------------------------------------------------
@pytest.mark.parametrize("at", [{"kind": "bus", "id": 476}, {"kind": "area", "id": 7}, {"kind": "zone", "id": 1},
                                {"kind": "buses", "id": [627, 628, 476]}])
def test_dlmp_decomposition_closes(texas, at):
    f = frame("sens.dlmp", {"case": "texas2k", "edits": STRESSED, "at": at})
    sc = f.scalars
    assert sc["binding"] >= 3
    assert abs(sc["residual"]) < 1e-3
    cong = f.tables["congestion"]
    assert len(cong["branch"]) == sc["binding"]
    assert np.allclose(cong["contribution"], -np.asarray(cong["mu"]) * np.asarray(cong["ptdf"]))
    # the energy term is the reference-bus price, the same as the OPF's λ on a single island
    opf = frame("opf", {"case": "texas2k", "edits": STRESSED})
    assert sc["energy"] == pytest.approx(opf.scalars["lambda"], abs=1e-3)
    lmp = np.asarray(opf.tables["bus"]["lmp"], dtype=float)
    buses = np.asarray(opf.tables["bus"]["bus"])
    b = f.tables["bus"]
    want = float(np.dot(b["weight"], [lmp[np.flatnonzero(buses == x)[0]] for x in b["bus"]]))
    assert sc["lmp"] == pytest.approx(want, abs=1e-9)
    if at["kind"] == "bus":
        assert abs(sc["congestion"]) > 1.0  # bus 476 sits behind a binding constraint


def test_dlmp_is_the_marginal_cost_of_load(texas):
    """The decomposition's price is d(cost)/d(load): re-solve the OPF with ±ε MW at the location."""
    from chatlmp.agent.target import resolve, session_for
    from chatlmp.engine.opf import solve_dc_opf
    from chatlmp.model.case import PMIN

    s = session_for(resolve({"case": "texas2k", "edits": STRESSED}))
    st = s.state
    pmin = np.where(st.gen_on, np.minimum(s.case.gen[:, PMIN], st.pmax), 0)
    for at in ({"kind": "bus", "id": 476}, {"kind": "area", "id": 7}):
        f = frame("sens.dlmp", {"case": "texas2k", "edits": STRESSED, "at": at})
        rows = np.array([s.case.bus_index(int(x)) for x in f.tables["bus"]["bus"]])
        w = np.asarray(f.tables["bus"]["weight"], dtype=float)
        eps = 0.5
        obj = []
        for sgn in (1, -1):
            pd = s.pd.copy()
            pd[rows] += sgn * eps * w
            obj.append(solve_dc_opf(s.case, s.topo, pd=pd, gencost=s.gencost(), pmax=st.pmax, pmin=pmin).objective)
        assert (obj[0] - obj[1]) / (2 * eps) == pytest.approx(f.scalars["lmp"], abs=1e-2)


def test_dlmp_marginal_units_set_the_prices(texas):
    f = frame("sens.dlmp", {"case": "texas2k", "edits": STRESSED, "at": {"kind": "area", "id": 7}})
    m = f.tables["marginal"]
    assert len(m["gen"]) >= 1
    # a unit strictly inside an offer segment is priced at its bus: its segment's slope is the bus LMP
    assert np.allclose(m["cost"], m["lmp"], atol=1e-6)
    assert np.all((np.asarray(m["p"]) > np.asarray(m["pmin"])) & (np.asarray(m["p"]) < np.asarray(m["pmax"])))


def test_dlmp_output_and_errors(texas):
    out = run_op("sens.dlmp", {"case": "texas2k", "edits": STRESSED, "at": {"kind": "area", "id": 7}, "limit": 2})
    assert out["at"]["label"] == "COAST" and out["at"]["weighting"] == "load"
    assert len(out["decomposition"]["congestion"]) == 2
    assert out["d_lmp_d_load"]["value"] == 0.0 and "basis" in out["d_lmp_d_load"]["valid_within"]
    assert out["provenance"]["case"]["id"] == "texas2k"
    with pytest.raises(AgentError) as e:
        run_op("sens.dlmp", {"case": "texas2k", "at": {"kind": "area", "id": 99}})
    assert e.value.code == "not_found"


RELAXED = [{"op": "branch_rating", "branch": 10, "mva": 1}]  # IEEE 118 balances only over this 1 MVA limit


def test_dlmp_says_when_its_opf_relaxed_limits(ieee118):
    """The decomposition rests on the OPF's duals: when that OPF relaxed a limit at its penalty, `sens dlmp` words its
    status as `opf` does, never the solver's bare "Optimal", and counts the limits."""
    out = run_op("sens.dlmp", {"case": "ieee118", "edits": RELAXED, "at": {"kind": "area", "id": 1}})
    assert out["status"] == "Optimal (1 limit relaxed at penalty)" and out["relaxed_limits"] == 1
    assert out["solver_status"] == "Optimal"
    assert run_op("opf", {"case": "ieee118", "edits": RELAXED})["status"] == out["status"]
    clean = run_op("sens.dlmp", {"case": "ieee118", "at": {"kind": "area", "id": 1}})
    assert (clean["status"], clean["relaxed_limits"]) == ("Optimal", 0)


def test_fd_counts_points_that_relaxed_limits(ieee118):
    """A finite difference over relaxed points differentiates the penalty: `sens fd` still answers, but counts and
    names those points."""
    out = run_op("sens.fd", {"case": "ieee118", "edits": RELAXED, "command": "opf",
                             "param": "load_scale area=1 factor=$x", "at": 1.0, "step": 0.01, "max_halvings": 0,
                             "metrics": ["opf.lambda"]})
    assert out["relaxed"] == out["evaluations"] >= 2 and "penalty" in out["notes"][0]


# ---- sens fd -----------------------------------------------------------------------------------------------
def test_fd_matches_the_analytic_ptdf(texas):
    """DC flows are linear in a transfer, so d(flow)/d(MW) is the PTDF and the error estimate is ~0."""
    ptdf = frame("ptdf", {"case": "texas2k", "source": {"kind": "area", "id": 7}, "sink": {"kind": "area", "id": 4}})
    v = np.asarray(ptdf.tables["branch"]["ptdf"], dtype=float)
    top = [int(k) for k in np.argsort(-np.abs(v))[:3]]
    out = run_op("sens.fd", {"case": "texas2k", "param": "transfer source=area:7 sink=area:4 mw=$x", "at": 0.0,
                             "metrics": [f"branch.p[{k}]" for k in top]})
    for k in top:
        m = out["metrics"][f"branch.p[{k}]"]
        assert m["derivative"] == pytest.approx(v[k], abs=1e-6)
        assert m["error_estimate"] < 1e-6 and m["converged"] and m["kink"] is False
    assert out["evaluations"] == 5  # x0, ±h, ±h/2 shared by every metric
    again = run_op("sens.fd", {"case": "texas2k", "param": {"op": "transfer", "source": {"kind": "area", "id": 7},
                                                             "sink": {"kind": "area", "id": 4}, "mw": "$x"},
                               "at": 0.0, "metrics": [f"branch.p[{top[0]}]"]})
    assert again["cache_hits"] == again["evaluations"]  # every point came from the run cache
    assert again["metrics"][f"branch.p[{top[0]}]"]["derivative"] == out["metrics"][f"branch.p[{top[0]}]"]["derivative"]


def test_fd_load_scale_gives_the_area_load(texas):
    from chatlmp.model.case import BUS_AREA, PD

    load = float(texas.bus[texas.bus[:, BUS_AREA] == 7, PD].sum())
    out = run_op("sens.fd", {"case": "texas2k", "param": "load_scale area=7 factor=$x", "at": 1.0,
                             "metrics": ["sum(bus.pd)", "summary.load_mw"]})
    m = out["metrics"]["sum(bus.pd)"]
    assert m["derivative"] == pytest.approx(load, rel=1e-6)
    assert m["converged"] and m["error_estimate"] < 1e-6 * load
    s = out["metrics"]["summary.load_mw"]  # the frame keeps the summary at full precision (shown to 0.1 MW)
    assert s["derivative"] == pytest.approx(load, rel=1e-6)


def test_fd_reports_kinks_in_opf_prices(texas):
    """LP prices are piecewise constant in load: a step that crosses a basis change is a kink, not a derivative."""
    found = None
    for k in range(10):
        x0 = 1.0 + 0.004 * k
        out = run_op("sens.fd", {"case": "texas2k", "edits": STRESSED, "command": "opf",
                                 "param": "load_scale area=7 factor=$x", "at": x0, "step": 0.01, "max_halvings": 0,
                                 "metrics": ["bus.lmp[476]"]})
        m = out["metrics"]["bus.lmp[476]"]
        if m["kink"]:
            found = m
            break
    assert found is not None, "no basis change within 10 points of 0.004"
    assert found["left"] != pytest.approx(found["right"], abs=1e-6)
    assert not found["converged"] and "note" in found


def test_fd_errors(texas):
    def code(inputs):
        with pytest.raises(AgentError) as e:
            run_op("sens.fd", {"case": "texas2k", "metrics": ["summary.max_loading"], "at": 1.0, **inputs})
        return e.value

    assert code({"param": "load_scale area=7 factor=1.1"}).code == "invalid_input"  # no $x
    assert code({"param": "load_scale area=7 factor=$x", "command": "commands"}).code == "invalid_input"
    assert code({"param": "load_scale area=7 factor=$x", "inputs": {"case": "ieee118"}}).code == "invalid_input"
    e = code({"param": "load_scale area=7 factor=$x", "at": 2.9995, "step": 0.01})  # factor > 3 on the right
    assert e.code == "invalid_input" and "x=3.0095" in e.message
    assert code({"param": "load_scale area=7 factor=$x", "metrics": ["nope.what"]}).code == "invalid_input"
    # at the bound, a one-sided scheme works and says the other side could not be checked
    out = run_op("sens.fd", {"case": "texas2k", "param": "load_scale area=7 factor=$x", "at": 3.0, "step": 0.01,
                             "scheme": "backward", "metrics": ["sum(bus.pd)"]})
    m = out["metrics"]["sum(bus.pd)"]
    assert m["converged"] and "note" in m and m["kink"] is None


def test_lodf_of_a_single_islanding_outage_ranks_by_the_flow_it_moves(ieee118):
    """Branch 8 is the only link to bus 10: its LODF is undefined, so the factors are null (−1 on the outage itself)
    and the branches are ranked by how much the re-solved post-outage flow moves, as for several outages."""
    from chatlmp.agent.ops import run_op

    out = run_op("lodf", {"case": "ieee118", "outage": 8, "limit": 5, "full": True})
    assert out["radial"] is True
    deltas = [abs(r["post_flow"] - r["base_flow"]) for r in out["top"]]
    assert deltas == sorted(deltas, reverse=True) and deltas[0] > 400
    assert all(r["lodf"] is None for r in out["top"])
    lodf = out["tables"]["branch"]["lodf"]
    assert lodf[8] == -1 and all(v is None for i, v in enumerate(lodf) if i != 8)


def test_a_partly_rated_case_ranks_unrated_branches_by_flow(ieee118):
    """With one rating on IEEE 118, the rated branch led and the rest followed in row order (branches 0-3) while
    branches 6 and 8 carried 450 MW."""
    from chatlmp.agent.ops import run_op

    out = run_op("dc", {"case": "ieee118", "edits": [{"op": "branch_rating", "branch": 100, "mva": 500}], "limit": 4})
    rows = out["top_loaded"]
    assert rows[0]["branch"] == 100
    flows = [abs(r["p"]) for r in rows[1:]]
    assert flows == sorted(flows, reverse=True) and flows[0] > 400


def test_every_ranked_row_has_its_label_past_the_first_200(texas):
    from chatlmp.agent.ops import run_op

    out = run_op("ptdf", {"case": "texas2k", "source": "area:7", "sink": "area:8", "limit": 260})
    assert len(out["top"]) == 260 and not any(r["label"].startswith("branch ") for r in out["top"])


def test_the_resolution_of_large_values_is_their_own_precision():
    """Values of 5e5 and more read as rounded to 1e-6, which put a false noise term into `sens fd`."""
    from chatlmp.agent.commands.sens import _resolution

    assert _resolution([512345.6789123, 512346.1234567]) == 0.0
    assert _resolution([1234.5678912, 99.1]) == 0.0
    assert _resolution([1.2, 3.4, 400000.1]) == 0.1
    assert _resolution([550123.0, 7.0]) == 1.0


def test_summary_scalars_keep_full_precision_for_selectors_and_show_the_apis(texas):
    """`summary.*` was rounded to 0.1 MW before the frame was built, so a tune or `sens fd` saw a staircase."""
    from chatlmp.agent.ops import evaluate, get, present, validate
    from chatlmp.agent.scenario import run_scenario

    r = run_scenario({"command": "ac", "case": "texas2k", "metrics": ["summary.losses_mw", "summary.gen_mw"],
                      "edits": [{"op": "load_scale", "area": 1, "factor": 1.0123}]})
    assert r["status"] == "ok"
    assert any(abs(v * 10 - round(v * 10)) > 1e-6 for v in r["metrics"].values()), r["metrics"]
    op = get("ac")
    inp = validate(op, {"case": "texas2k", "edits": [{"op": "load_scale", "area": 1, "factor": 1.0123}]})
    shown = present(op, *evaluate(op, inp)[:1], inp, evaluate(op, inp)[1])["summary"]
    assert shown["losses_mw"] == round(shown["losses_mw"], 1) and shown["gen_mw"] == round(shown["gen_mw"], 1)
