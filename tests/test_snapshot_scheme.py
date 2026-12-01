"""Snapshots across the fingerprint change: a case is now fingerprinted as its pypsa Network, so a snapshot stored
before this release says so when it is opened, and `snapshot_staleness` names why a stored snapshot no longer opens."""
import json

import pytest

from chatlmp.agent import store, target
from chatlmp.agent.errors import AgentError
from chatlmp.agent.hashing import FP_SCHEME


@pytest.fixture
def fresh(ieee118):
    r = target.resolve({"case": "ieee118", "edits": [{"op": "branch_status", "branch": 3, "on": False}]})
    return target.make_snapshot(r, "scheme test")


def test_a_new_snapshot_carries_the_scheme_and_opens(fresh):
    assert fresh["fp_scheme"] == FP_SCHEME
    assert target.snapshot_staleness(fresh) is None
    assert target.resolve({"snapshot": fresh["id"]}).case_id == "ieee118"


def test_a_pre_release_snapshot_says_the_scheme_changed(fresh):
    old = {k: v for k, v in fresh.items() if k != "fp_scheme"} | {"id": "5c4e3e0d0a11", "case_fp": "49df23258777"}
    store.atomic_write(store.snapshot_path("ieee118", old["id"]), json.dumps(old))
    with pytest.raises(AgentError) as e:
        target.resolve({"snapshot": old["id"]})
    assert e.value.code == "unavailable" and "fingerprint scheme changed in this release" in e.value.message
    assert "snapshot show" in e.value.fix
    assert target.snapshot_staleness(old) == "fingerprint scheme changed"


def test_a_rebuilt_case_is_named(fresh):
    moved = {**fresh, "case_fp": "ffffffffffff"}
    with pytest.raises(AgentError) as e:
        store.atomic_write(store.snapshot_path("ieee118", "5c4e3e0d0b22"), json.dumps({**moved, "id": "5c4e3e0d0b22"}))
        target.resolve({"snapshot": "5c4e3e0d0b22"})
    assert "another build" in e.value.message
    assert target.snapshot_staleness(moved) == "case rebuilt"


def test_snapshot_list_flags_stale_rows(fresh):
    from chatlmp.agent.ops import run_op

    old = {k: v for k, v in fresh.items() if k != "fp_scheme"} | {"id": "5c4e3e0d0c33", "case_fp": "49df23258777"}
    store.atomic_write(store.snapshot_path("ieee118", old["id"]), json.dumps(old))
    rows = {r["id"]: r for r in run_op("snapshot.list", {})["snapshots"]}
    assert rows[fresh["id"]]["stale"] is None
    assert rows[old["id"]]["stale"] == "fingerprint scheme changed"


def test_doctor_reports_the_engines_and_the_fork_guard(ieee118):
    from chatlmp.agent.ops import run_op

    out = run_op("doctor", {"ui": False})
    assert set(out["pypsa"]["engines"]) == {"dc", "ac", "opf", "scopf"}
    assert set(out["pypsa"]["engines"].values()) <= {"pypsa", "kernel"}
    guard = out["pypsa"]["fork_guard"]
    assert guard["available"] and guard["libproj"] and "pypsa" in out["versions"]
    # doctor builds no Network, so the guard is not in place in its own process: it says when it will be, not null
    assert guard.get("installed") is not None or "first Network" in guard["installs"], guard
