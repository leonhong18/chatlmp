"""ptdf, otdf, atc, hosting, n1, ac and dc through the agent interface: dead or identical transfer ends are refused,
an unlimited transfer names no limiting branch, a vacuous thermal screen says why, unknown buses name the command that
lists them, and an explicit default engine is the same run as the default."""
import pytest

from chatlmp.agent.errors import AgentError
from chatlmp.agent.ops import get, run_hash, run_op, validate
from chatlmp.agent.target import resolve

pytestmark = pytest.mark.cases("ieee118")

OPEN_8_9 = ["branch_status branch=8-9-1 on=false"]  # buses 9 and 10 go dead
B = lambda n: {"kind": "bus", "id": n}  # noqa: E731


def _refused(name, inputs) -> AgentError:
    with pytest.raises(AgentError) as e:
        run_op(name, {"case": "ieee118", "no_cache": True, **inputs})
    return e.value


@pytest.mark.parametrize("name,extra", [("ptdf", {}), ("otdf", {"outage": "8-30-1"}),
                                        ("atc", {"contingencies": "none", "ac_top": 0})])
@pytest.mark.parametrize("src,snk", [(10, 80), (80, 10)], ids=["dead-source", "dead-sink"])
def test_dead_end_is_refused(ieee118, name, extra, src, snk):
    e = _refused(name, {"source": B(src), "sink": B(snk), "edits": OPEN_8_9, **extra})
    assert e.code == "invalid_input" and "dead island" in e.message


@pytest.mark.parametrize("name,extra", [("ptdf", {}), ("otdf", {"outage": "8-30-1"}),
                                        ("atc", {"contingencies": "none", "ac_top": 0})])
@pytest.mark.parametrize("end", [B(10), {"kind": "area", "id": 1}], ids=["bus", "area"])
def test_source_equal_to_sink_is_refused(ieee118, name, extra, end):
    e = _refused(name, {"source": end, "sink": end, **extra})
    assert e.code == "invalid_input" and "same" in e.message


@pytest.mark.parametrize("name,extra", [("ptdf", {}), ("otdf", {"outage": "8-30-1"})])
def test_unlimited_transfer_names_no_branch(ieee118, name, extra):
    out = run_op(name, {"case": "ieee118", "source": B(10), "sink": B(80), **extra})
    lim = out["limit"]
    assert lim["mw"] is None and lim["branch"] is None and lim.get("key") is None and lim["label"] is None


def test_nothing_monitored_is_said(ieee118):
    note = "no branch in ieee118 has a thermal rating: nothing is monitored"
    atc = run_op("atc", {"case": "ieee118", "source": B(10), "sink": B(80), "contingencies": "none", "ac_top": 0})
    assert note in atc["notes"]
    ho = run_op("hosting", {"case": "ieee118", "buses": [10, 80], "contingencies": "none", "ac_top": 0})
    assert note in ho["notes"]
    n1 = run_op("n1", {"case": "ieee118", "ac_top_k": 0, "limit": 2})
    assert any(n.startswith("no branch in ieee118 has a thermal rating") for n in n1["notes"])


def test_hosting_unknown_bus_names_the_lookup(ieee118):
    e = _refused("hosting", {"buses": [99999], "ac_top": 0})
    assert e.message == "no bus 99999 in ieee118 (a bus is its external number)"
    assert "cases show ieee118 --elements bus --query 99999" in e.fix


def test_directions_garbage_names_the_form():
    with pytest.raises(AgentError) as e:
        validate(get("atc"), {"case": "ieee118", "directions": ["garbage"]})
    assert "area:5>area:8" in e.value.message
    with pytest.raises(AgentError) as e:
        validate(get("atc"), {"case": "ieee118", "directions": ["nonsense>area:8"]})
    assert "area:5>area:8" in e.value.message


def test_pypsa_fast_decoupled_is_refused(ieee118):
    e = _refused("ac", {"engine": "pypsa", "method": "fdxb"})
    assert e.code == "invalid_input" and "fast-decoupled" in e.message


@pytest.mark.parametrize("name", ["dc", "ac", "opf", "scopf"])
def test_explicit_default_engine_is_the_same_run(ieee118, name):
    op = get(name)
    t = resolve({"case": "ieee118"})
    assert run_hash(op, validate(op, {"case": "ieee118"}), t) == \
        run_hash(op, validate(op, {"case": "ieee118", "engine": "kernel"}), t)
    assert run_hash(op, validate(op, {"case": "ieee118"}), t) != \
        run_hash(op, validate(op, {"case": "ieee118", "engine": "pypsa"}), t)


def test_radial_otdf_names_the_branch(ieee118):
    e = _refused("otdf", {"source": B(1), "sink": B(80), "outage": "8-9-1"})
    assert e.code == "invalid_input" and "8-9-1" in e.message and "[" not in e.message
