"""The PyPSA path's speed and memory work against PyPSA itself (docs/pypsa.md "Speed and memory"):

- `topology.determine_topology` gives PyPSA's sub-networks and bus controls without its dense adjacency;
- `topology.kirchhoff` gives PyPSA's KVL rows (the whole LP, entry for entry), plus the phase shifts on the right;
- the LOPF kept from the last solve and updated with new numbers (`solve.Lopf`) is the LP a fresh build makes, and its
  warm start and the isolated solve (`isolate.py`) give the same answers;
- the kernel solves each operation by default (the lab's accuracy gate can send one back to PyPSA),
  `CHATLMP_ENGINE` forces all of them, an explicit engine wins.
"""
import numpy as np
import pytest
import scipy.sparse as sp

from chatlmp import approx
from chatlmp.cases import adopt, forget, get_provider
from chatlmp.session import Session

pytest.importorskip("pypsa")
TINY_ID = "tiny-pypsaspeed"


@pytest.fixture(scope="module", autouse=True)
def tiny_case():
    from types import SimpleNamespace

    from test_pypsa_model import tiny

    t = tiny()
    t.id = TINY_ID
    adopt(SimpleNamespace(id=TINY_ID, title=t.name, description="speed suite", available=lambda: (True, ""),
                          load=lambda: t), t)
    yield
    forget(TINY_ID)


def _session(cid: str) -> Session:
    if not get_provider(cid).available()[0]:
        pytest.skip(f"{cid} not available")
    return Session(cid)


def _opf_copy(n):
    """The optimisation copy as `solve.Lopf` makes it (no snapshots but one, units free, no inactive branch)."""
    from chatlmp.pypsa_model.solve import NOW

    n = n.copy()
    n.set_snapshots([NOW])
    n.generators["p_set"] = np.nan
    for comp in ("Line", "Transformer"):
        df = n.c[comp].static
        df["s_nom_extendable"] = False
        off = df.index[~df["active"].astype(bool)]
        if len(off):
            n.remove(comp, list(off))
    return n


@pytest.mark.parametrize("cid", [TINY_ID, "ieee118", "texas2k"])
def test_topology_is_pypsas(cid):
    s = _session(cid)
    s.apply({"op": "branch_status", "branch": 1, "on": False})  # an open branch: active flags matter
    from chatlmp.pypsa_model import pypsa
    from chatlmp.pypsa_model.topology import determine_topology

    pypsa()
    base = s.pypsa_engine().n
    a, b = base.copy(), base.copy()
    a.determine_network_topology()
    determine_topology(b)
    assert a.buses["sub_network"].equals(b.buses["sub_network"])
    for comp in ("Line", "Transformer"):
        assert a.c[comp].static["sub_network"].equals(b.c[comp].static["sub_network"])
    assert list(a.sub_networks.index) == list(b.sub_networks.index)
    for sa, sb in zip(a.sub_networks.obj, b.sub_networks.obj):
        assert sa.slack_bus == sb.slack_bus and sa.slack_generator == sb.slack_generator
        assert list(sa.pvs) == list(sb.pvs) and list(sa.pqs) == list(sb.pqs)
        assert list(sa.buses_o) == list(sb.buses_o)


def _lp(m):
    M = m.matrices
    A = M.A.tocsc()
    A.sort_indices()
    return A, M


@pytest.mark.parametrize("cid", ["ieee118", "texas2k"])
def test_sparse_kvl_is_pypsas_lp(cid):
    """The whole LP of PyPSA's LOPF, built with PyPSA's KVL and with `topology.kirchhoff`: equal entry for entry
    (these cases have no phase shifters, where the two differ by design)."""
    from chatlmp.pypsa_model import pypsa

    pypsa()
    s = _session(cid)
    base = s.pypsa_engine().n
    own, mine = _opf_copy(base), _opf_copy(base)
    mine._gs_sparse_kvl = True
    A, Ma = _lp(own.optimize.create_model(include_objective_constant=False))
    B, Mb = _lp(mine.optimize.create_model(include_objective_constant=False))
    assert np.array_equal(Ma.vlabels, Mb.vlabels) and np.array_equal(Ma.clabels, Mb.clabels)
    assert A.shape == B.shape and (A != B).nnz == 0
    for k in ("b", "c", "lb", "ub", "sense"):
        assert np.array_equal(getattr(Ma, k), getattr(Mb, k)), k


def test_sparse_kvl_without_transformers():
    """No transformer at all (PyPSA then defines no `Transformer-s`) and a pair of opposed parallel lines."""
    from chatlmp.pypsa_model import pypsa

    n = pypsa().Network()
    n.set_snapshots(["now"])
    n.add("Bus", ["a", "b", "c", "d"], v_nom=138.0)
    n.add("Line", ["ab", "bc", "ca", "cd", "dc"], bus0=["a", "b", "c", "c", "d"], bus1=["b", "c", "a", "d", "c"],
          x=[1.0, 2.0, 1.5, 1.0, 1.2], r=0.1, s_nom=100)
    n.add("Generator", ["g1", "g2"], bus=["a", "d"], p_nom=200, marginal_cost=[10, 20])
    n.add("Load", ["l1", "l2"], bus=["b", "c"], p_set=[50, 60])
    own, mine = n.copy(), n.copy()
    mine._gs_sparse_kvl = True
    A, _ = _lp(own.optimize.create_model())
    B, _ = _lp(mine.optimize.create_model())
    assert A.shape == B.shape and (A != B).nnz == 0 and "Transformer-s" not in mine.model.variables


def test_sparse_kvl_puts_the_phase_shift_on_the_right():
    """Tiny's loop runs through a 3° shifter: the rows are PyPSA's, the right-hand side −Σ C·φ·1e5 (PyPSA's own LOPF
    leaves the shift out)."""
    from chatlmp.pypsa_model import pypsa

    pypsa()
    s = _session(TINY_ID)
    base = s.pypsa_engine().n
    own, mine = _opf_copy(base), _opf_copy(base)
    mine._gs_sparse_kvl = True
    mo = own.optimize.create_model(include_objective_constant=False)
    mm = mine.optimize.create_model(include_objective_constant=False)
    ko, km = mo.constraints["Kirchhoff-Voltage-Law"], mm.constraints["Kirchhoff-Voltage-Law"]
    assert np.allclose(np.asarray(ko.rhs.values), 0.0)
    C = own.cycle_matrix(apply_weights=False)
    phi = np.array([np.deg2rad(own.transformers.at[nm, "phase_shift"]) if c == "Transformer" else 0.0
                    for c, nm in C.index])
    want = -(C.to_numpy(float).T @ phi) * 1e5
    assert np.abs(want).max() > 1e3  # the shift is really there
    assert np.allclose(np.asarray(km.rhs.values).ravel(), want, rtol=1e-14, atol=1e-9)
    A, _ = _lp(mo)
    B, _ = _lp(mm)
    assert (A != B).nnz == 0


def _lp_equal(a: dict, b: dict) -> bool:
    for k in a:
        x, y = a[k], b[k]
        if sp.issparse(x):
            x, y = x.tocsc(), y.tocsc()
            x.sort_indices()
            y.sort_indices()
            if x.shape != y.shape or (x != y).nnz:
                return False
        elif not np.array_equal(x, y):
            return False
    return True


@pytest.mark.parametrize("cid", [TINY_ID, "texas2k"])
def test_kept_lopf_is_a_fresh_build(cid):
    """Build at one state, re-solve at another (loads, unit limits, cost coefficients): the LP HiGHS holds is the one
    a fresh build makes there, and so is the answer."""
    s = _session(cid)
    eng = s.pypsa_engine()
    gc, pmax = s.gencost(), s.state.pmax
    pmin = np.where(s.state.gen_on, np.minimum(s.case.gen[:, 9], pmax), 0)
    eng.opf(s.pd, gc, pmax, pmin)
    built = eng.lopf
    poly = gc[:, 0] == 2
    gc2 = gc.copy()
    gc2[poly, 4] *= 0.8  # c2
    gc2[poly, 5] *= 1.25  # c1
    pmax2 = pmax * np.where(np.arange(len(pmax)) % 3 == 0, 0.9, 1.0)
    pmin2 = np.minimum(pmin, pmax2)
    pd2 = s.pd * 1.04
    r = eng.opf(pd2, gc2, pmax2, pmin2)
    assert eng.lopf is built and r.timings["reused"]
    kept = {k: (v.copy() if hasattr(v, "copy") else v) for k, v in built.lp().items()}
    fresh = eng.opf(pd2, gc2, pmax2, pmin2, reuse=False, warm=False)
    assert eng.lopf is not built
    assert _lp_equal(kept, eng.lopf.lp())
    m = s.topo.live & ((pd2 != 0) | np.isin(np.arange(s.case.nb), s.topo.gen_bus[s.topo.gen_on]))
    assert np.max(np.abs(r.lmp[m] - fresh.lmp[m])) <= 1e-6 and np.max(np.abs(r.pg - fresh.pg)) <= 1e-3
    assert abs(r.objective - fresh.objective) <= 1e-6 * max(1.0, abs(fresh.objective))
    k = s.opf(engine="kernel")  # and both are the kernel's answer at the session's own state
    p = eng.opf(s.pd, gc, pmax, pmin)
    m0 = s.topo.live & ((s.pd != 0) | np.isin(np.arange(s.case.nb), s.topo.gen_bus[s.topo.gen_on]))
    assert np.max(np.abs(k.lmp[m0] - p.lmp[m0])) <= 1e-6


def test_extendable_units_are_dispatched_not_sized():
    """An imported PyPSA network can mark units `p_nom_extendable` (capacity expansion), which makes PyPSA write
    `Generator-ext-*` rows: the optimisation copy fixes them, so the OPF is the kernel's dispatch and the kept LOPF is
    still re-solved in place."""
    s = _session(TINY_ID)
    eng = s.pypsa_engine()
    eng.n.generators["p_nom_extendable"] = True
    gc, pmax = s.gencost(), s.state.pmax
    pmin = np.where(s.state.gen_on, np.minimum(s.case.gen[:, 9], pmax), 0)
    k = s.opf(engine="kernel")
    p = eng.opf(s.pd, gc, pmax, pmin)
    assert eng.lopf.reusable and np.max(np.abs(k.pg - p.pg)) <= 1e-6
    again = eng.opf(s.pd * 1.02, gc, pmax, pmin)
    assert again.timings["reused"]
    fresh = eng.opf(s.pd * 1.02, gc, pmax, pmin, reuse=False)
    assert np.max(np.abs(again.lmp[s.topo.live] - fresh.lmp[s.topo.live])) <= 1e-9


def test_warm_start_matches_cold():
    s = _session("texas2k")
    s.apply({"op": "renewables", "fraction": 0.8})  # congested: binding branches move with the load
    gc, pmax = s.gencost(), s.state.pmax
    pmin = np.where(s.state.gen_on, np.minimum(s.case.gen[:, 9], pmax), 0)
    eng = s.pypsa_engine()
    eng.opf(s.pd, gc, pmax, pmin)
    for f in (1.02, 0.97, 1.05, 1.0):
        warm = eng.opf(s.pd * f, gc, pmax, pmin, warm=True)
        cold = eng.opf(s.pd * f, gc, pmax, pmin, warm=False)
        m = s.topo.live & ((s.pd != 0) | np.isin(np.arange(s.case.nb), s.topo.gen_bus[s.topo.gen_on]))
        assert np.max(np.abs(warm.lmp[m] - cold.lmp[m])) <= 1e-6
        assert np.max(np.abs(warm.pg - cold.pg)) <= 1e-3
        assert np.array_equal(warm.mu > 0, cold.mu > 0)


def test_isolated_opf_is_the_in_process_one(monkeypatch):
    """`CHATLMP_PYPSA_ISOLATE=always`: the OPF runs in a short-lived process and comes back with its network."""
    from chatlmp.pypsa_model import isolate

    s = _session("ieee118")
    here = s.opf(engine="pypsa")
    monkeypatch.setenv("CHATLMP_PYPSA_ISOLATE", "always")
    there = s.opf(engine="pypsa")
    assert there.timings["isolated"] or isolate.FALLBACK  # a sandbox without processes runs it here, and says so
    assert np.max(np.abs(here.lmp - there.lmp)) <= 1e-6 and np.max(np.abs(here.pg - there.pg)) <= 1e-6
    n = s.last_network
    assert np.allclose(n.generators_t.p.loc["now", n.generators.index[n.generators.active]].sum(), there.pg.sum())


def test_isolated_opf_survives_a_dead_child(monkeypatch):
    """A child killed between solves (out of memory, a signal) leaves its pool broken for good: the next isolated OPF
    drops it, retries on a fresh one and says so; the one after runs normally."""
    import os
    from concurrent.futures.process import BrokenProcessPool

    from chatlmp.pypsa_model import isolate

    s = _session("ieee118")
    monkeypatch.setenv("CHATLMP_PYPSA_ISOLATE", "always")
    first = s.opf(engine="pypsa")
    if not first.timings["isolated"]:
        pytest.skip(f"no process can start here ({isolate.FALLBACK})")
    pool = isolate._pool()
    with pytest.raises(BrokenProcessPool):
        pool.submit(os._exit, 1).result()  # the worker dies
    again = s.opf(engine="pypsa")
    assert again.timings["isolated"] and "BrokenProcessPool" in again.timings["isolate_retry"]
    assert isolate._pool() is not pool
    assert np.max(np.abs(again.lmp - first.lmp)) <= 1e-6 and np.max(np.abs(again.pg - first.pg)) <= 1e-6
    third = s.opf(engine="pypsa")
    assert third.timings["isolated"] and third.timings["isolate_retry"] is None


def test_isolated_opf_gives_up_after_two_dead_children(monkeypatch):
    """A solve whose child dies on two fresh pools is not run in the server's own process (it would take the server
    with it): the error says what to do, and the broken pool is gone for the next solve."""
    from concurrent.futures.process import BrokenProcessPool

    from chatlmp.pypsa_model import isolate

    class Dead:
        def submit(self, *a, **k):
            raise BrokenProcessPool("A child process terminated abruptly")

        def shutdown(self, **k):
            pass

    made = []
    monkeypatch.setattr(isolate, "_new_pool", lambda: made.append(Dead()) or made[-1])
    monkeypatch.setattr(isolate, "_POOL", None)
    monkeypatch.setattr(isolate, "FALLBACK", None)
    s = _session("ieee118")
    monkeypatch.setenv("CHATLMP_PYPSA_ISOLATE", "always")
    with pytest.raises(isolate.IsolatedSolveError, match="died twice"):
        s.opf(engine="pypsa")
    assert len(made) == 2 and isolate._POOL is None and isolate.FALLBACK is None


def test_isolate_modes(monkeypatch):
    from chatlmp.pypsa_model import isolate

    monkeypatch.setenv("CHATLMP_PYPSA_ISOLATE", "auto")
    assert not isolate.isolate(2000) and isolate.isolate(isolate.ISOLATE_BUSES)
    monkeypatch.setenv("CHATLMP_PYPSA_ISOLATE", "never")
    assert not isolate.isolate(10**6)
    monkeypatch.setenv("CHATLMP_PYPSA_ISOLATE", "sometimes")
    with pytest.raises(ValueError):
        isolate.mode()


def test_the_kernel_solves_by_default(monkeypatch):
    """The decision of 2026-10-20 ("Our engine solves"; docs/pypsa.md "The end state"): the kernel is every
    operation's default, with or without the lab's results, whatever their speedups; only a failed accuracy gate
    (an engine row not adopted) sends an operation back to PyPSA."""
    monkeypatch.delenv("CHATLMP_ENGINE", raising=False)
    kernel = {op: "kernel" for op in approx.ENGINE_OPS}
    assert set(approx.ENGINE_OPS) == {"dc", "ac", "opf", "scopf"}
    assert {op: approx.ApproxSettings().engine(op) for op in approx.ENGINE_OPS} == kernel
    monkeypatch.setattr(approx, "lab_results", lambda: {})
    assert approx.engine_defaults() == kernel
    slow = {f"engine_{op}": {"adopted": True, "speedup": 2.0} for op in approx.ENGINE_OPS}
    monkeypatch.setattr(approx, "lab_results", lambda: {"shortcuts": slow})
    assert approx.engine_defaults() == kernel
    failed = {**slow, "engine_ac": {"adopted": False}, "engine_scopf": {"adopted": False}}
    monkeypatch.setattr(approx, "lab_results", lambda: {"shortcuts": failed})
    gated = {**kernel, "ac": "pypsa", "scopf": "pypsa"}
    assert approx.engine_defaults() == gated
    monkeypatch.setenv("CHATLMP_ENGINE", "lab")
    assert approx.engine_defaults() == gated
    monkeypatch.setenv("CHATLMP_ENGINE", "pypsa")
    assert set(approx.engine_defaults().values()) == {"pypsa"}
    monkeypatch.setenv("CHATLMP_ENGINE", "kernel")
    assert approx.engine_defaults() == kernel
    monkeypatch.setenv("CHATLMP_ENGINE", "fast")
    with pytest.raises(ValueError):
        approx.default_settings()


def test_the_committed_lab_results_pass_the_accuracy_gate(monkeypatch):
    """docs/approximations.json, which the session defaults read: every engine row is exact on every case the lab ran,
    so the kernel solves dc, ac, opf and scopf by default. A failure here is a kernel that disagrees with PyPSA (the
    referee): fix the kernel; the lab's report names the case and the error."""
    monkeypatch.delenv("CHATLMP_ENGINE", raising=False)
    rows = [r for r in approx.lab_results()["experiments"] if r["id"].removeprefix("engine_") in approx.ENGINE_OPS]
    assert {r["id"] for r in rows} == {f"engine_{op}" for op in approx.ENGINE_OPS}
    bad = [(r["id"], r["case"], r["error"]) for r in rows if not (r["details"]["exact_ok"] and r["adopted"])]
    assert not bad, bad
    assert approx.engine_defaults() == {op: "kernel" for op in approx.ENGINE_OPS}


def test_a_default_opf_names_the_kernel(ieee118, monkeypatch):
    """`opf` with no engine solves on the kernel, and its provenance and summary say so, on a session, the CLI/MCP op
    and the API."""
    from fastapi.testclient import TestClient

    from chatlmp.agent.ops import run_op
    from chatlmp.api.app import app

    monkeypatch.delenv("CHATLMP_ENGINE", raising=False)
    assert Session("ieee118").opf().engine == "kernel"
    out = run_op("opf", {"case": "ieee118", "no_cache": True})
    assert out["provenance"]["engine"]["name"] == out["summary"]["engine"] == "kernel"
    assert run_op("doctor", {})["pypsa"]["engines"] == {op: "kernel" for op in approx.ENGINE_OPS}
    with TestClient(app, base_url="http://127.0.0.1") as cl:
        sid = cl.post("/api/sessions", json={"case": "ieee118", "mode": "dc"}).json()["network"]["session"]
        st = cl.get(f"/api/sessions/{sid}/approximations").json()["settings"]
        assert {st[f"engine_{op}"] for op in approx.ENGINE_OPS} == {"kernel"}


def test_an_explicit_engine_wins(ieee118):
    s = Session("ieee118")
    s.approx.set_engine("kernel")
    assert s.engine("dc") == "kernel" and s.engine("dc", "pypsa") == "pypsa"
    assert s.solve("dc", engine="pypsa")["engine"] == "pypsa"
    s.approx.engine_opf = "pypsa"
    assert s.opf().engine == "pypsa" and s.opf(engine="kernel").engine == "kernel"
    with pytest.raises(ValueError):
        s.engine("dc", "fast")


def test_api_sets_one_or_every_engine(ieee118):
    from fastapi.testclient import TestClient

    from chatlmp.api.app import app

    with TestClient(app, base_url="http://127.0.0.1") as cl:
        sid = cl.post("/api/sessions", json={"case": "ieee118", "mode": "dc"}).json()["network"]["session"]
        r = cl.put(f"/api/sessions/{sid}/approximations", json={"engine": "pypsa"})
        assert {r.json()["settings"][f"engine_{op}"] for op in approx.ENGINE_OPS} == {"pypsa"}
        r = cl.put(f"/api/sessions/{sid}/approximations", json={"engine_ac": "kernel"})
        st = r.json()["settings"]
        assert (st["engine_dc"], st["engine_ac"], st["engine_opf"]) == ("pypsa", "kernel", "pypsa")
        rows = {x["id"]: x for x in r.json()["catalogue"]}
        assert rows["engine_ac"]["active"] and not rows["engine_dc"]["active"]
        assert cl.put(f"/api/sessions/{sid}/approximations", json={"engine_dc": "fast"}).status_code == 400
        assert cl.put(f"/api/sessions/{sid}/approximations", json={"engine": "fast"}).status_code == 400
        assert cl.put(f"/api/sessions/{sid}/approximations", json={"set_engine": "kernel"}).status_code == 400


def test_engine_bench_runs(ieee118):
    from chatlmp.lab.engine_bench import run_one

    r = run_one("ieee118", "dc", "kernel", clicks=1)
    assert r["clicks"] == 1 and r["click_ms"] > 0 and r["api_click_ms"] > 0 and r["peak_mb"] >= r["rss_case_mb"] > 0
