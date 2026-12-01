"""`atc` and `hosting` through the agent interface: the ops return what the engine returns, their frames feed sweep
selectors, runs are cached by hash and jobs carry their prefix, and both work as a sweep's command."""
import numpy as np
import pytest

from chatlmp.agent import jobs
from chatlmp.agent.errors import AgentError
from chatlmp.agent.frame import select
from chatlmp.agent.ops import evaluate, get, run_op, validate
from chatlmp.engine.hosting import HostingOptions, hosting
from chatlmp.engine.network import topology
from chatlmp.engine.sensitivity import make_group
from chatlmp.engine.sensitivity_service import cached_solver
from chatlmp.engine.transfer import AtcOptions, build_screen, fcitc
from chatlmp.model.case import PD, PG

ATC = {"case": "texas2k", "source": {"kind": "area", "id": 5}, "sink": {"kind": "area", "id": 8}, "reverse": True,
       "ac_top": 1, "limit": 4}
HOST = {"case": "texas2k", "min_kv": 345, "ac_top": 0, "limit": 3}


def test_atc_op_matches_engine_and_selectors(texas):
    out = run_op("atc", ATC)
    assert out["command"] == "atc" and len(out["directions"]) == 2
    d0, d1 = out["directions"]
    assert d0["label"] == "WEST → SOUTH" and d1["label"] == "SOUTH → WEST"
    assert len(d0["limiters"]) == 4 and d0["limiters"][0]["status"] == "binding"
    assert d0["limiters"][0]["ac"]["status"] in ("converged", "collapse", "not_reached")
    assert d0["limiters"][1]["ac"] is None  # ac_top=1
    topo = topology(texas)
    sc = build_screen(texas, topo, cached_solver(texas, topo), texas.gen[:, PG], texas.bus[:, PD], AtcOptions())
    g = lambda a: make_group(texas, topo.gen_on, "area", a)  # noqa: E731
    ref = fcitc(sc, [(g(5), g(8)), (g(8), g(5))], AtcOptions())
    assert d0["fcitc"] == pytest.approx(ref[0].fcitc, abs=0.05) and d1["fcitc"] == pytest.approx(ref[1].fcitc, abs=0.05)
    op = get("atc")
    frame = evaluate(op, validate(op, ATC))[0]
    assert select(frame, "atc.fcitc") == pytest.approx(ref[0].fcitc, abs=0.05)
    assert select(frame, "direction.fcitc[1]") == pytest.approx(ref[1].fcitc, abs=1e-6)
    assert select(frame, "min(limiter.mw)") == pytest.approx(min(ref[0].fcitc, ref[1].fcitc), abs=1e-6)
    again = run_op("atc", ATC)
    assert again["provenance"]["cached"] and again["provenance"]["run"] == out["provenance"]["run"]


@pytest.mark.cases("texas2k")
def test_atc_directions_shorthand_and_errors():
    op = get("atc")
    inp = validate(op, {"case": "texas2k", "directions": ["area:5>area:8", "bus:1802>system:0"]})
    assert inp.directions[1].source.kind == "bus" and inp.directions[1].sink.kind == "system"
    with pytest.raises(AgentError) as e:
        run_op("atc", {"case": "texas2k", "source": {"kind": "area", "id": 5}})
    assert e.value.code == "invalid_input"
    with pytest.raises(AgentError) as e:
        run_op("atc", {"case": "texas2k", "source": {"kind": "area", "id": 99}, "sink": {"kind": "area", "id": 8}})
    assert e.value.code == "not_found" and "area 99" in e.value.message and "areas: " in e.value.fix


def test_hosting_op_matches_engine_and_selectors(texas):
    out = run_op("hosting", HOST)
    assert out["command"] == "hosting" and len(out["gen"]) == 3 and len(out["load"]) == 3
    s = out["summary"]
    assert s["candidates"] == int((texas.bus[:, 9] >= 345).sum()) and s["contingencies"] > 2000
    topo = topology(texas)
    r = hosting(texas, topo, cached_solver(texas, topo), texas.gen[:, PG], texas.bus[:, PD],
                HostingOptions(min_kv=345, ac_top=0), parallel=False)
    op = get("hosting")
    frame = evaluate(op, validate(op, HOST))[0]
    bus = int(texas.bus[r.buses[7], 0])
    assert select(frame, f"bus.gen_mw[{bus}]") == pytest.approx(r.gen.mw[7], abs=1e-6)
    assert select(frame, "max(bus.load_mw)") == pytest.approx(r.load.mw.max(), abs=1e-6)
    assert select(frame, "hosting.summary.gen_median") == pytest.approx(np.median(r.gen.mw), abs=0.05)
    assert out["gen"][0]["mw"] == pytest.approx(r.gen.mw.max(), abs=0.05)
    assert out["gen"][0]["element"] and out["gen"][0]["contingency"]
    assert frame.tables["bus"]["gen_element"][7] != ""


def test_jobs_have_prefixes_and_sweeps_use_them(texas):
    out, done = jobs.submit("hosting", {**HOST, "max_mw": 2500})
    assert done and out["job"]["id"].startswith("ho-")
    spec = {"case": "texas2k", "command": "atc",
            "inputs": {"source": {"kind": "area", "id": 5}, "sink": {"kind": "area", "id": 8}, "ac_top": 0,
                       "contingency_min_kv": 345},
            "edits": [{"op": "load_scale", "area": 8, "factor": "$f"}],
            "parameters": {"f": {"values": [0.95, 1.05]}}, "metrics": ["atc.fcitc", "direction.pairs[0]"]}
    sw, done = jobs.submit("sweep.run", {"spec": spec})
    assert done and (sw["scenarios"], sw["ok"]) == (2, 2)
