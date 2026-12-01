"""N-1 counts what an outage adds to the base case, never the violations the base case already has.

IEEE 300's AC base case has buses outside their voltage limits, so every one of its outages carries violations; only
those that add one (or make one materially worse) count as outages "with violations", rank by it and are summarised
that way, in the engine, the HTTP API (blocking and job) and the `n1` op (CLI and MCP) alike. `with_any_violations`
keeps the raw count, `base_violations` says what the base case has and `violations_note` says how it is counted."""
import json
import subprocess
import sys
import time

import numpy as np
import pytest
from fastapi.testclient import TestClient

from chatlmp.agent.cli import main
from chatlmp.api.app import app
from chatlmp.engine.contingency import ContingencyOptions, rank_key
from chatlmp.model.case import RATE_A, VMAX, VMIN
from chatlmp.session import Session
from chatlmp.tools.builtin import ctg_payload

TOL = ContingencyOptions()


@pytest.fixture(scope="module")
def ieee300_n1(ieee300):
    s = Session("ieee300")
    out = s.contingency(None)  # full AC N-1
    return s, out, ctg_payload(s, out, len(out["outages"]))


def _base_voltage_violations(s: Session) -> int:
    with s.lock:
        base = s._solve_ac(engine="kernel")["ac"]
    vmin, vmax = s.case.bus[:, VMIN], s.case.bus[:, VMAX]
    return int(np.sum(s.topo.live & ((base.vm < vmin - 1e-6) | (base.vm > vmax + 1e-6))))


def _adds(o) -> bool:
    return (not o.ac["converged"]) or o.ac["new"] > 0 or o.ac["worsened"] > 0


def test_ieee300_counts_exclude_the_base_case(ieee300_n1):
    s, out, p = ieee300_n1
    n_base = _base_voltage_violations(s)
    assert n_base > 0, "the premise: IEEE 300's AC base case has buses outside their voltage limits"
    assert p["base_violations"] == n_base and p["base_violations_by_kind"]["voltage"] == n_base
    n = p["screened"]
    assert p["ac_confirmed"] == n == len(out["outages"])
    # every outage keeps the base case's violations (the raw count), but far from all of them add one
    assert p["with_any_violations"] == n
    assert p["with_violations"] == sum(1 for o in out["outages"] if _adds(o))
    assert p["with_new_violations"] <= p["with_violations"] < n
    assert 0 < p["with_violations"] < n // 2
    assert p["voltage_violations"] == sum(1 for o in out["outages"] if o.ac["converged"] and o.ac["voltage_added"])
    assert "base case are not counted" in p["violations_note"]


def test_ieee300_rows_mark_what_the_outage_adds(ieee300_n1):
    """The raw rows stay, each with its base value and whether the outage added (or materially worsened) it; an
    outage that adds nothing scores 0 and ranks behind every outage that adds something."""
    s, out, p = ieee300_n1
    base_only = 0
    for o in out["outages"]:
        a = o.ac
        if not a["converged"]:
            continue
        for b, vm, lim, bvm, added in a["voltage"]:
            low = vm < lim  # a row below its Vmin (else above its Vmax)
            was_out = bvm < lim - 1e-6 if low else bvm > lim + 1e-6  # on the same side in the base case
            further = (bvm - vm) if low else (vm - bvm)
            assert added == (not was_out or further > TOL.worsened_pu), (o.branch, b)
        for l, load, bl, added in a["overloads"]:
            assert added == (bl <= TOL.overload_pct or load - bl > TOL.worsened_pct), (o.branch, l)
        # rows the outage adds come first
        flags = [r[-1] for r in a["voltage"]]
        assert flags == sorted(flags, reverse=True)
        if not _adds(o):
            assert a["severity"] == 0.0 and not any(flags)
            if a["voltage"]:
                assert a["severity_all"] > 0
                base_only += 1
    assert base_only > 100  # most outages only repeat the base case's voltage violations
    ranked = sorted(out["outages"], key=rank_key)
    # with no load cut off, outages that add a violation rank before those that do not
    flags = [_adds(o) for o in ranked if o.lost_mw == 0 and o.ac["converged"]]
    assert flags == sorted(flags, reverse=True)
    # the payload carries the same per-row flags
    it = next(i for i in p["items"] if i["ac"]["converged"] and not i["ac"]["new"] and not i["ac"]["worsened"]
              and i["ac"]["voltage"])
    assert all(v["added"] is False and v["base"] is not None for v in it["ac"]["voltage"])


def test_dc_screen_base_overload_counts_only_when_worsened(ieee118):
    """DC-only N-1 on IEEE 118 with one branch rated below its base flow: outages that leave that overload within
    `worsened_pct` of its base loading do not count; those that push it further, or overload anything else, do."""
    s = Session("ieee118")
    with s.lock:
        f = s.solver().solve(s.state.pg, s.pd).pf
    k = int(np.argmax(np.abs(f)))
    s.apply({"op": "branch_rating", "branch": k, "mva": round(abs(float(f[k])) * 0.9, 3)})
    out = s.contingency(0)  # the DC screen only
    p = ctg_payload(s, out, len(out["outages"]))
    assert p["base"] == "dc" and p["ac_confirmed"] == 0
    assert p["base_violations"] == p["base_violations_by_kind"]["overloads"] == 1
    rated = s.case.branch[:, RATE_A] > 0
    assert rated.sum() == 1  # IEEE 118 carries no ratings: the one branch rated here is the only one that counts
    adds = [o for o in out["outages"] if o.dc_new or o.dc_worsened]
    assert p["with_violations"] == len(adds) < p["with_any_violations"]
    for o in out["outages"]:
        rows = {l: (load, bl, added) for l, load, bl, added in o.dc_overloads}
        if k in rows:
            load, bl, added = rows[k]
            assert bl == pytest.approx(100 / 0.9, rel=1e-3)
            assert added == (load - bl > TOL.worsened_pct)
            assert o.dc_worsened == int(added) and o.dc_new == 0
            assert o.severity == pytest.approx((load - bl if added else 0.0) + o.dc_max_loading * 1e-3)


def test_api_blocking_and_job_say_so(ieee300):
    with TestClient(app, base_url="http://127.0.0.1") as client:
        sid = client.post("/api/sessions", json={"case": "ieee300"}).json()["network"]["session"]
        r = client.post(f"/api/sessions/{sid}/contingency", json={"limit": 20}).json()
        assert r["with_any_violations"] == r["screened"] > r["with_violations"] > 0
        assert r["base_violations"] > 0 and "base case are not counted" in r["violations_note"]
        top = r["items"][0]["ac"]
        assert {"new", "worsened", "severity_all"} <= set(top)
        j = client.post(f"/api/sessions/{sid}/contingency/jobs", json={"limit": 20}).json()
        t0 = time.time()
        while j["job"]["state"] in ("pending", "screening", "running") and time.time() - t0 < 120:
            time.sleep(0.3)
            j = client.get(f"/api/sessions/{sid}/contingency/jobs/current?limit=20").json()
        assert j["job"]["state"] == "done"
        for key in ("with_violations", "with_new_violations", "with_any_violations", "base_violations",
                    "violations_note", "voltage_violations"):
            assert j[key] == r[key], key


def test_op_cli_and_mcp_say_so(capsys, ieee300, env):
    code = main(["n1", "--case", "ieee300", "--limit", "3", "--full"])
    out = json.loads(capsys.readouterr().out)
    assert code == 0
    assert out["with_any_violations"] == out["screened"] > out["with_violations"] > 0
    assert out["base_violations"] > 0 and out["base_violations_by_kind"]["voltage"] == out["base_violations"]
    assert "base case are not counted" in out["violations_note"]
    added = out["tables"]["outage"]["added"]
    assert sum(bool(x) for x in added) == out["with_violations"]
    # MCP: the same op through the stdio server
    req = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
           "params": {"name": "n1", "arguments": {"case": "ieee300", "limit": 3, "wait_s": 120}}}
    p = subprocess.Popen([sys.executable, "-m", "chatlmp.agent.mcp"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, env=env)
    try:
        p.stdin.write((json.dumps(req) + "\n").encode())
        p.stdin.flush()
        msg = json.loads(p.stdout.readline())
    finally:
        p.stdin.close()
        p.wait(60)
    r = msg["result"]["structuredContent"]
    for key in ("with_violations", "with_new_violations", "with_any_violations", "base_violations",
                "violations_note"):
        assert r[key] == out[key], key
