"""`scopf` through the agent interface: the CLI/MCP op returns what the engine and the API return, its frame feeds
sweep selectors, and the run is cached by its hash."""
import numpy as np
import pytest

from chatlmp.agent.errors import AgentError
from chatlmp.agent.frame import select
from chatlmp.agent.ops import evaluate, get, run_op, validate
from chatlmp.engine.scopf import ScopfOptions, solve_scopf
from chatlmp.session import Session

ARGS = {"case": "texas2k", "monitor_min_kv": 345, "reserves": "fixed", "limit": 5}


def test_op_matches_engine_and_selectors(texas):
    out = run_op("scopf", ARGS)
    assert out["command"] == "scopf" and out["certified"] and out["solver_status"] == "Optimal"
    assert out["summary"]["binding_pairs"] >= 3 and len(out["pairs"]) <= 5
    assert set(out["reserves"]["mcpc"]) == {"REGUP", "REGDN", "RRS", "ECRS", "NSPIN"}
    s = Session("texas2k")
    r = s.scopf(ScopfOptions(monitor_min_kv=345, reserves="fixed"))
    assert out["lambda"] == pytest.approx(r.lam, abs=1e-3)
    op = get("scopf")
    frame = evaluate(op, validate(op, ARGS))[0]
    assert np.allclose(frame.tables["bus"]["lmp"], r.lmp, equal_nan=True, atol=1e-9)
    assert select(frame, "scopf.lambda") == pytest.approx(r.lam)
    assert select(frame, "reserves.mcpc.RRS") == pytest.approx(r.reserves["mcpc"]["RRS"], abs=1e-4)
    assert select(frame, "max(bus.congestion)") > 0
    again = run_op("scopf", ARGS)
    assert again["provenance"]["cached"] and again["provenance"]["run"] == out["provenance"]["run"]


@pytest.mark.cases("texas2k")
def test_bad_input_is_typed():
    with pytest.raises(AgentError) as e:
        run_op("scopf", {"case": "texas2k", "contingencies": "imported"})
    assert e.value.code == "invalid_input"


def test_cancel_returns_the_last_solved_dispatch(texas):
    """A SCOPF cancelled mid-run stops on the LP it last solved (the contract matrix found it crashing on duals of rows
    added after that solve); the run is partial, so it is never cached as the answer."""
    from chatlmp.agent.ops import Ctx

    op, args = get("scopf"), {"case": "texas2k", "limit": 3, "no_cache": True}
    calls = []
    frame, meta = evaluate(op, validate(op, args), Ctx(cancelled=lambda: calls.append(1) or len(calls) > 1),
                           use_cache=False)
    assert frame.scalars["status"] == "Cancelled" and frame.scalars["partial"] and not frame.scalars["certified"]
    assert len(frame.scalars["iterations"]) == 2 and np.isfinite(frame.scalars["lambda"])
    from chatlmp.agent import store

    cached = store.cache_get("texas2k", meta["run"])
    assert cached is None or not cached.scalars.get("partial")
    full = run_op("scopf", {"case": "texas2k", "limit": 3})
    assert full["solver_status"] == "Optimal" and full["certified"] and "partial" not in full
    # every kV monitored: penalty pockets below 345 kV, and the status counts the limits they relax
    n = full["summary"]["relaxed_limits"]
    assert n == full["summary"]["unenforced_pairs"] and full["summary"]["relaxed_mw"] > 0
    assert full["status"] == f"Optimal ({n:,} limit{'' if n == 1 else 's'} relaxed at penalty)", full["status"]
