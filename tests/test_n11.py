"""N-1-1 (engine/n11.py, docs/n11.md): the rank-2 screen against re-factorization, natively and on PyPSA's own
matrices, every screening path against brute force, and the `n11` op through the agent interface."""
import json
import subprocess
import sys
import time

import numpy as np
import pytest
from jsonschema import Draft202012Validator

from chatlmp.agent import jobs
from chatlmp.agent.errors import AgentError
from chatlmp.agent.frame import select
from chatlmp.agent.ops import Ctx, evaluate, get, run_op, validate
from chatlmp.agent.target import resolve, session_for
from chatlmp.engine import n11 as N
from chatlmp.engine.acpf import ACOptions, ac_power_flow
from chatlmp.engine.dcpf import DCSolver
from chatlmp.engine.network import topology
from chatlmp.model.case import PD, PMAX, RATE_A
from chatlmp.session import Session
from chatlmp.testing.cases import have, market_cases

from test_islanding_outages import split118  # noqa: F401  (fixtures)
from test_scopf import rated118  # noqa: F401


@pytest.fixture(scope="module")
def tx(texas):
    s = Session("texas2k")
    solver = s.solver()
    return s, solver, solver.solve(s.state.pg, s.pd)


def brute(s, k1: int, k2: int) -> tuple[np.ndarray, int, float, float]:
    """Re-factorize the post-pair network, with the N-1 screen's island rule (`topology()`'s): a part stays live with
    both generation and load, under its own reference, and the rest is de-energized (its units off, its load gone).
    Returns (flows, buses de-energized, their load MW, their generation MW)."""
    c, topo = s.case, s.topo
    on = topo.branch_on.copy()
    on[[k1, k2]] = False
    t2 = topology(c, on, topo.gen_on)
    pf = DCSolver(c, t2).solve(s.state.pg, s.pd).pf
    cut = topo.live & ~t2.live
    return pf, int(cut.sum()), float(s.pd[cut].sum()), float(s.state.pg[topo.gen_on & cut[topo.gen_bus]].sum())


def loading(c, pf, *out):
    rate = c.branch[:, RATE_A]
    load = np.where(rate > 0, np.abs(pf) / np.where(rate > 0, rate, 1.0) * 100, 0.0)
    load[list(out)] = 0.0
    return load


def test_rank2_flows_match_refactorization(tx):
    """The acceptance check: post-pair flows from the base factor's rank-2 update equal a re-factorized solve."""
    s, solver, dc = tx
    c, topo = s.case, s.topo
    rng = np.random.default_rng(7)
    lines = np.flatnonzero(topo.branch_on & (c.branch_kind == "line"))
    err, n = 0.0, 0
    while n < 40:
        k1, k2 = (int(k) for k in rng.choice(lines, 2, replace=False))
        on = topo.branch_on.copy()
        on[[k1, k2]] = False
        t2 = topology(c, on, topo.gen_on)
        if not t2.live.all() or len(t2.refs) != len(topo.refs):
            continue  # islanding pairs: the screen's other paths, checked below
        exact = DCSolver(c, t2).solve(s.state.pg, s.pd).pf
        got = N.pair_flows(solver, dc.pf, k1, [k2])[:, 0]
        err = max(err, float(np.max(np.abs(got - exact) / c.branch[:, RATE_A])))
        n += 1
    assert err < 1e-9


def test_screen_matches_brute_force_on_every_path(tx):
    """Woodbury pairs, pairs that island a second outage's N-1 island, and re-factorized pairs (new islands, islands
    holding the reference): loading, worst branch, counts, added overload, lost load and generation all match brute
    force."""
    s, solver, dc = tx
    opts = N.N11Options(k=25, ac_top=0)
    outs, firsts = N.first_outages(solver, dc.pf, dc.pbus, opts)
    pairs, state, stats = N.screen(solver, dc.pf, s.pd, s.state.pg, outs, firsts, opts, threads=4)
    pairs = N.rank(pairs, firsts)
    n_on = int(s.topo.branch_on.sum())
    assert state == "done" and len(pairs["first"]) == 25 * (n_on - 1)
    assert stats["woodbury_pairs"] and stats["island_pairs"] and stats["refactored_pairs"]
    assert (pairs["new_islanded"] > 0).any()  # pairs that cut off buses neither outage cuts off alone
    rng = np.random.default_rng(1)
    sample = list(range(15))
    for code, n in ((0, 30), (1, 15), (2, 15)):
        sample += rng.choice(np.flatnonzero(pairs["method"] == code), n, replace=False).tolist()
    sample += np.flatnonzero(pairs["new_islanded"] > 0)[:5].tolist()
    for r in sample:
        k1, k2 = int(pairs["first"][r]), int(pairs["second"][r])
        pf, cut, lost, lost_gen = brute(s, k1, k2)
        pf1 = brute(s, k1, k1)[0]
        sc = N.score(loading(s.case, pf, k1, k2)[None, :], loading(s.case, pf1, k1), opts)
        assert pairs["loading"][r] == pytest.approx(sc["loading"][0], abs=1e-6), (r, k1, k2)
        assert pairs["added"][r] == pytest.approx(sc["added"][0], abs=1e-6)
        for col in ("overloads", "new", "worsened"):
            assert pairs[col][r] == sc[col][0], (col, r, k1, k2)
        assert pairs["islanded"][r] == cut and pairs["lost_mw"][r] == pytest.approx(lost, abs=1e-6)
        assert pairs["lost_gen_mw"][r] == pytest.approx(lost_gen, abs=1e-6)
    # ranked: pairs that add a violation first, the most added overload first
    v = N.violating(pairs)
    assert v[: v.sum()].all() and np.all(np.diff(pairs["added"][pairs["added"] > 0]) <= 0)
    isl = np.flatnonzero((pairs["added"] == 0) & (pairs["new_islanded"] > 0))  # ranked by lost load, then generation
    lost = list(zip(pairs["lost_mw"][isl], pairs["lost_gen_mw"][isl]))
    assert lost == sorted(lost, reverse=True)
    assert any(load == 0 and gen > 0 for load, gen in lost)  # a pair that cuts off a plant and no load


def test_screen_on_a_multi_island_base_matches_brute_force(split118):
    """The rated IEEE 118 with buses 1-30 cut off (three live islands): second outages 6 and 8 cut off island B's own
    reference, the island path's shortcut (`_Radial`) re-references that part, and every pair through it and a sample
    of the rest match brute force."""
    from types import SimpleNamespace

    c = split118
    topo = topology(c)
    rng = np.random.default_rng(3)
    s = SimpleNamespace(case=c, topo=topo, state=SimpleNamespace(pg=c.gen[:, PMAX] * rng.uniform(0.2, 0.9, c.ng)),
                        pd=c.bus[:, PD].copy())
    solver = DCSolver(c, topo)
    dc = solver.solve(s.state.pg, s.pd)
    opts = N.N11Options(k=25, ac_top=0)
    outs, firsts = N.first_outages(solver, dc.pf, dc.pbus, opts)
    pairs, state, _ = N.screen(solver, dc.pf, s.pd, s.state.pg, outs, firsts, opts)
    island = np.flatnonzero(pairs["method"] == 1)
    assert state == "done" and {6, 8} <= set(pairs["second"][island].tolist())
    sample = island.tolist() + rng.choice(np.flatnonzero(pairs["method"] != 1), 60, replace=False).tolist()
    for r in sample:
        k1, k2 = int(pairs["first"][r]), int(pairs["second"][r])
        pf, cut, lost, lost_gen = brute(s, k1, k2)
        sc = N.score(loading(c, pf, k1, k2)[None, :], loading(c, brute(s, k1, k1)[0], k1), opts)
        assert pairs["loading"][r] == pytest.approx(sc["loading"][0], abs=1e-6), (r, k1, k2)
        assert pairs["added"][r] == pytest.approx(sc["added"][0], abs=1e-6), (r, k1, k2)
        assert pairs["islanded"][r] == cut and pairs["lost_mw"][r] == pytest.approx(lost, abs=1e-6)
        assert pairs["lost_gen_mw"][r] == pytest.approx(lost_gen, abs=1e-6)


def test_rank2_on_pypsa_matrices_matches_pypsa(tx):
    """The port: the same rank-2 code fed with the case Network's own B and H (`SubNetwork.calculate_B_H` on the
    session's PyPSA solve copy, docs/pypsa.md) gives PyPSA's linear power flow on the post-pair network (both branches
    inactive), and the native screen's flows."""
    from scipy.sparse.linalg import splu

    from chatlmp.pypsa_model.solve import NOW

    s, solver, dc = tx
    c, view = s.case, s.view
    eng = s.pypsa_engine()
    assert np.max(np.abs(eng.dc(s.state.pg, s.pd).pf - dc.pf)) < 1e-6
    (sub,) = eng.subs_with_branches  # Texas2k is one island
    sub.calculate_B_H()
    idx = sub.branches_i(active_only=True)  # the rows of H
    comp, names = idx.get_level_values(0), idx.get_level_values(1)
    row = {cn: k for k, cn in enumerate(zip(view.branch_comp, view.branch_names))}
    order = np.array([row[cn] for cn in idx])  # Chat LMP row of each PyPSA branch
    at = np.full(c.nl, -1)
    at[order] = np.arange(len(order))

    def p0(n):  # PyPSA's flows in H's row order
        out = np.empty(len(idx))
        for cname in ("Line", "Transformer"):
            m = np.asarray(comp == cname)
            if m.any():
                out[m] = n.c[cname].dynamic["p0"].loc[NOW, names[m]].to_numpy(float)
        return out

    lu, H, K = splu(sub.B[1:, 1:].tocsc()), sub.H.tocsr(), sub.K.tocsc()

    def phi(ks):  # Φ[:, ks] in PyPSA's branch order, the slack (first bus) removed
        Y = np.zeros((K.shape[0], len(ks)))
        Y[1:] = lu.solve(K[:, at[ks]].toarray()[1:])
        return H @ Y

    f = p0(eng.n)
    rate = c.branch[:, RATE_A]
    rng = np.random.default_rng(3)
    lines = np.flatnonzero(s.topo.branch_on & (c.branch_kind == "line"))
    checked = 0
    while checked < 3:
        k1, k2 = (int(k) for k in rng.choice(lines, 2, replace=False))
        P1, P2 = phi(np.array([k1]))[:, 0], phi(np.array([k2]))
        out, reduced = N.rank2_flows(f, P1, P2.T, P1[at[k1]], P2[at[k1]], P1[at[[k2]]], P2[at[k2], [0]], f[at[k1]],
                                     f[at[[k2]]])
        if abs(reduced[0]) < 1e-6:
            continue  # the pair islands buses
        checked += 1
        got = np.zeros(c.nl)
        got[order] = out[0]
        got[[k1, k2]] = 0.0
        n2 = eng.n.copy()
        for k in (k1, k2):
            n2.c[view.branch_comp[k]].static.loc[view.branch_names[k], "active"] = False
        n2.lpf()
        ref = np.zeros(c.nl)
        ref[order] = p0(n2)
        ref[[k1, k2]] = 0.0  # PyPSA leaves the last p0 on inactive branches
        assert np.max(np.abs(got - ref) / rate) < 1e-9
        assert np.max(np.abs(got - N.pair_flows(solver, dc.pf, k1, [k2])[:, 0]) / rate) < 1e-9


# ---- the agent op -----------------------------------------------------------------------------------------------
TX = {"case": "texas2k", "limit": 5}


def test_n11_op_texas2k(texas):
    """The acceptance run (K = 25, M = 50 on Texas2k in under 60 s), its ranking, selectors, cache and job id; and the
    AC confirmation against an independent AC solve with both branches out."""
    t0 = time.perf_counter()
    out = run_op("n11", TX)
    assert time.perf_counter() - t0 < 60
    json.dumps(out, allow_nan=False)
    s = out["summary"]
    n_on = int((texas.branch[:, 10] > 0).sum())
    assert s["first_outages"] == 25 and s["pairs"] == 25 * (n_on - 1) and s["base"] == "ac"
    assert s["ac_confirmed"] == 50 and sum(s["methods"].values()) == s["pairs"] and s["violating"] > 0
    w = out["worst"]
    assert [r["pair"] for r in w] == [1, 2, 3, 4, 5] and all(r["ac_solved"] for r in w)
    assert all(a["added"] >= b["added"] for a, b in zip(w, w[1:]))
    assert len(out["first_outages"]) == 5 and out["first_outages"][0]["pairs"] == n_on - 1
    op = get("n11")
    inp = validate(op, TX)
    frame, meta = evaluate(op, inp)
    assert meta["cached"] and select(frame, "n11.summary.violating") == s["violating"]
    assert select(frame, "pair.added[1]") == pytest.approx(w[0]["added"], abs=0.05)
    assert select(frame, "max(pair.loading)") >= w[0]["loading"] - 0.05
    assert jobs.job_id(op, inp).startswith("n11-")
    # AC: the first converged confirmation equals a cold AC solve of the post-pair network
    pair = frame.tables["pair"]
    r = int(np.flatnonzero(pair["ac_converged"])[0])
    k1, k2 = int(pair["first_branch"][r]), int(pair["second_branch"][r])  # no edits: case rows are positions
    on = texas.branch[:, 10] > 0
    on[[k1, k2]] = False
    ses = Session("texas2k")
    ref = ac_power_flow(texas, topology(texas, on, ses.state.gen_on), pg=ses.state.pg, vg=ses.state.vg, pd=ses.pd,
                        qd=ses.qd, opts=ACOptions())
    assert ref.converged
    assert pair["ac_loading"][r] == pytest.approx(np.nanmax(ref.loading), abs=1e-4)
    assert pair["ac_vmin"][r] == pytest.approx(ref.vm[topology(texas, on, ses.state.gen_on).live].min(), abs=1e-6)


def test_n11_on_an_edited_network(texas):
    """Network edits (a branch removed and one added through the edit log, docs/flexibility.md): every branch a row
    names, by its name and by its integer (a case row; agent/identity.py), is the branch its label shows, so the `next`
    hints open the pair the row describes; the screen counts the new branch, and the AC pool's workers replay the
    edits, so its confirmations equal cold AC solves of the edited case."""
    base = Session("texas2k")
    gone = next(int(k) for k in np.flatnonzero(texas.branch_kind == "line") if not base.lodf(int(k))["radial"])
    a, b = (int(texas.bus[i, 0]) for i in (base.topo.f[gone], base.topo.t[gone]))
    inp = {"case": "texas2k", "k": 3, "ac_top": 45, "limit": 3,  # > 40 pairs: the pool path
           "edits": [f"remove branch={gone}", f"add_branch name=n11-test from={a} to={b} x=0.01 rate=500"]}
    op = get("n11")
    frame, _ = evaluate(op, validate(op, inp))
    ses = session_for(resolve(validate(op, inp)), fresh=True)
    c = ses.case
    assert c.nl == texas.nl
    s = frame.scalars["summary"]
    assert s["pairs"] == 3 * (int(ses.topo.branch_on.sum()) - 1) and s["ac_confirmed"] == 45
    pair = frame.tables["pair"]
    pos = {}
    for r in range(len(pair["pair"])):
        for side in ("first", "second"):
            key, row = str(pair[f"{side}_key"][r]), int(pair[f"{side}_branch"][r])
            k = ses.branch_index(key)  # what `--edit "branch_status branch=<first_key> on=false"` opens
            assert c.branch_label(k) == pair[f"{side}_label"][r], (r, side, key)
            assert (row < 0) == (key == "n11-test")  # an added branch has a name and no case row
            if row >= 0:
                assert ses.branch_index(row) == k  # the integer opens the same branch
            pos[r, side] = k
    assert gone not in set(pair["first_branch"]) | set(pair["second_branch"])
    conv = np.flatnonzero(pair["ac_converged"])[:3]
    assert len(conv)
    for r in conv:
        k1, k2 = pos[r, "first"], pos[r, "second"]
        on = ses.topo.branch_on.copy()
        on[[k1, k2]] = False
        ref = ac_power_flow(c, topology(c, on, ses.state.gen_on), pg=ses.state.pg, vg=ses.state.vg, pd=ses.pd,
                            qd=ses.qd, opts=ACOptions())
        assert ref.converged
        assert pair["ac_loading"][r] == pytest.approx(np.nanmax(ref.loading), abs=1e-4), (k1, k2)


class _InMemory:
    """A case registered in memory (`cases.adopt`, as tests/test_voltage_controls.py does)."""

    def __init__(self, case_id: str, path):
        self.id, self.title, self.description, self.path = case_id, case_id, "", path

    def available(self):
        return True, ""

    def load(self):
        from chatlmp.importers.psse import read_raw

        return read_raw(self.path, self.id)[0]


@pytest.fixture(scope="module")
def controls_id():
    """The voltage-controls fixture: two tap changers and a switched shunt the base AC solve moves."""
    from pathlib import Path

    from chatlmp import cases

    p = _InMemory("n11-controls", Path(__file__).parent / "fixtures" / "psse" / "v33_controls.raw")
    cases.adopt(p, p.load())
    yield p.id
    cases.forget(p.id)


def test_n11_holds_the_voltage_controls(controls_id):
    """On a case with voltage controls every pair holds the base AC solve's tap and shunt positions, as N-1's outages
    do (`Session.held_case`): each AC confirmation equals a cold AC solve of the held case with both branches out,
    which is not the solve at the file's positions, and the output says the positions were held. The fixture's open
    third transformer is closed by an edit, so that every pair leaves some of the network live to compare."""
    inp = {"case": controls_id, "k": 3, "ac_top": 10, "limit": 10, "edits": ["branch_status branch=6 on=true"]}
    out = run_op("n11", inp)
    op = get("n11")
    frame, meta = evaluate(op, validate(op, inp))
    assert meta["cached"] and frame.scalars["controls"] == out["controls"]
    s = session_for(resolve(validate(op, inp)), fresh=True)
    base = s.solve("ac", engine="kernel")["controls"]
    sm = base.summary()
    assert base.moved and out["controls"] == {"held_at_base": True, "ltc_moves": sm["ltc_moves"],
                                               "shunt_moves": sm["shunt_moves"], "converged": True}
    held = s.held_case(base)
    pair = frame.tables["pair"]
    rows = np.flatnonzero(pair["ac_converged"])
    assert len(rows) >= 5
    moved = 0.0
    for r in rows:
        on = s.topo.branch_on.copy()
        on[[int(pair["first_branch"][r]), int(pair["second_branch"][r])]] = False
        vmin = []
        for c in (held, s.case):
            t = topology(c, on, s.state.gen_on)
            ref = ac_power_flow(c, t, pg=s.state.pg, vg=s.state.vg, pd=s.pd, qd=s.qd, opts=ACOptions())
            vmin.append(ref.vm[t.live].min() if ref.converged else np.nan)
        assert pair["ac_vmin"][r] == pytest.approx(vmin[0], abs=1e-6), r
        moved = np.nanmax([moved, abs(vmin[1] - vmin[0])])
    assert moved > 1e-3  # the file's positions give other voltages: the check tells the two apart


def test_n11_a_pair_that_cuts_off_every_unit(controls_id):
    """The voltage-controls fixture as the file has it (its third transformer open): its one unit is tied in by
    branches 0 and 2, so that pair leaves generation with no load on one side and load with no generation on the other.
    Nothing stays live: the pair islands every bus, all 145 MW of load and the unit's 150 MW, and ranks first among the
    islanding pairs. The study used to stop with "attempt to get argmax of an empty sequence"."""
    op = get("n11")
    frame, _ = evaluate(op, validate(op, {"case": controls_id, "k": 3, "ac_top": 10, "limit": 50}))
    assert frame.scalars["state"] == "done"
    pair = frame.tables["pair"]
    hit = [r for r in range(len(pair["first_branch"]))
           if {int(pair["first_branch"][r]), int(pair["second_branch"][r])} == {0, 2}]
    assert hit and hit[0] == 0
    for r in hit:
        assert pair["islanded"][r] == 6 and pair["new_islanded"][r] == 6
        assert pair["lost_mw"][r] == pytest.approx(145.0) and pair["lost_gen_mw"][r] == pytest.approx(150.0)


def test_n11_op_unrated_case_and_market(ieee118):
    """IEEE 118 has no ratings: no loadings (null, never NaN), but the pairs that island buses still rank first."""
    out = run_op("n11", {"case": "ieee118", "ac_top": 5, "limit": 3})
    json.dumps(out, allow_nan=False)
    assert out["summary"]["monitored"] == 0 and out["summary"]["islanding"] > 0
    top = out["worst"][0]
    assert top["worst_branch"] is None and top["worst_key"] is None and top["loading"] is None
    assert top["new_islanded"] > 0 and top["lost_mw"] > 0
    assert top["ac_islanded"] == top["islanded"]  # cut off from the main network, as in DC
    assert out["first_outages"][0]["n1_worst_branch"] is None
    for market in filter(have, market_cases()):  # a case with no network (a plug-in's market case) is refused
        with pytest.raises(AgentError) as e:
            run_op("n11", {"case": market})
        assert e.value.code == "invalid_input"


def test_n11_cancel_keeps_nothing_in_the_cache(texas):
    op = get("n11")
    inp = validate(op, {"case": "texas2k", "k": 3, "ac_top": 0})
    frame, _ = evaluate(op, inp, Ctx(cancelled=lambda: True))
    assert frame.scalars["state"] == "cancelled" and frame.scalars["partial"]
    assert not evaluate(op, inp, Ctx(cancelled=lambda: True))[1]["cached"]


def test_n11_over_mcp(ieee118, env):
    """A generic stdio client: the tool is listed with both schemas and runs."""
    p = subprocess.Popen([sys.executable, "-m", "chatlmp.agent.mcp", "--all-tools"], stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, env=env, text=True)

    def ask(i, method, params):
        p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": i, "method": method, "params": params}) + "\n")
        p.stdin.flush()
        while True:
            msg = json.loads(p.stdout.readline())
            if msg.get("id") == i:
                return msg["result"]

    try:
        ask(1, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}})
        tool = {t["name"]: t for t in ask(2, "tools/list", {})["tools"]}["n11"]
        assert {"k", "ac_top", "wait_s", "case"} <= set(tool["inputSchema"]["properties"])
        schema = tool["outputSchema"]  # a job: its result, or its handle when it has not finished
        assert {"summary", "worst", "first_outages"} <= set(schema["$defs"]["N11Out"]["properties"])
        r = ask(3, "tools/call", {"name": "n11", "arguments": {"case": "ieee118", "k": 5, "ac_top": 0, "wait_s": 120}})
        assert r["isError"] is False, r
        assert r["structuredContent"]["command"] == "n11" and r["structuredContent"]["summary"]["first_outages"] == 5
        Draft202012Validator(schema).validate(r["structuredContent"])
    finally:
        p.stdin.close()
        p.wait(30)
