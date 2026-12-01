"""One identity rule (docs/flexibility.md, "Identity"): what a result names is what an edit takes.

After an edit removes an element, the kernels' positions move but a result's `branch` and `gen` are case rows and every
row carries `key`, the component name. Each ranked table's top row, fed back into an edit by number and by name, must
reach the element the row describes."""
from __future__ import annotations

import json

import numpy as np
import pytest

pytest.importorskip("pypsa")

from fastapi.testclient import TestClient  # noqa: E402

from chatlmp.agent.cli import main  # noqa: E402
from chatlmp.agent.errors import AgentError  # noqa: E402
from chatlmp.agent.frame import select  # noqa: E402
from chatlmp.agent.ops import Ctx, evaluate, get, run_op, validate  # noqa: E402
from chatlmp.agent.target import resolve, session_for  # noqa: E402
from chatlmp.api.app import app  # noqa: E402

REMOVE = "remove branch=3"  # an early row: every later branch's position moves up by one


def cli(capsys, *args) -> tuple[int, dict]:
    code = main(list(args))
    return code, json.loads(capsys.readouterr().out)


def opened(case: str, edits: list, ref) -> str:
    """The name of the branch that `branch_status branch=<ref> on=false` opens after `edits`."""
    s = session_for(resolve({"case": case, "edits": edits}), fresh=True)
    before = s.state.branch_on.copy()
    s = session_for(resolve({"case": case, "edits": [*edits, {"op": "branch_status", "branch": ref, "on": False}]}),
                    fresh=True)
    changed = np.flatnonzero(before != s.state.branch_on)
    assert len(changed) == 1, (ref, changed)
    return str(s.view.branch_names[changed[0]])


def unit(case: str, edits: list, ref) -> str:
    """The name of the unit that `set gen=<ref> pmax=…` changes after `edits`."""
    s = session_for(resolve({"case": case, "edits": edits}), fresh=True)
    before = s.state.pmax.copy()
    s = session_for(resolve({"case": case, "edits": [*edits, {"op": "set", "gen": ref, "pmax": 1234.5}]}), fresh=True)
    changed = np.flatnonzero(before != s.state.pmax)
    assert len(changed) == 1, (ref, changed)
    return str(s.view.gen_names[changed[0]])


def same_branch(case: str, edits: list, row: dict, key: str = "key", branch: str = "branch"):
    """A result row's branch, fed back by number and by name, is one element: the one its key names."""
    assert row[key], row
    assert opened(case, edits, row[branch]) == opened(case, edits, row[key]) == row[key], row


# ---- the bug F4 reproduced (IEEE 118) -------------------------------------------------------------------------------
def test_the_reported_case(capsys, ieee118):
    """Remove case row 3: the most loaded branch is the 8-9 line at position 5 but case row 6; the result says 6 and
    `branch_status branch=6` opens it (it used to say 5, which opens the 6-7 line)."""
    code, out = cli(capsys, "dc", "--case", "ieee118", "--edit", REMOVE, "--limit", "3")
    assert code == 0, out
    top = out["top_loaded"][0]
    assert (top["branch"], top["key"], top["from"], top["to"]) == (6, "8-9-1", 8, 9)
    same_branch("ieee118", [REMOVE], top)
    code, shown = cli(capsys, "cases", "show", "ieee118", "--elements", "branch", "--query", "8-9-1")
    assert code == 0 and shown["elements"]["rows"][0]["branch"] == 6 and shown["elements"]["rows"][0]["key"] == "8-9-1"


# ---- every ranked table, after a removal (Texas2k) ------------------------------------------------------------------
@pytest.fixture(scope="module")
def removed(texas):
    return [REMOVE]


def test_solves(capsys, removed):
    for cmd in ("dc", "ac"):
        code, out = cli(capsys, cmd, "--case", "texas2k", *sum((["--edit", e] for e in removed), []), "--limit", "2")
        assert code == 0, out
        same_branch("texas2k", removed, out["top_loaded"][0])
        assert out["summary"]["max_loading_branch"] == out["top_loaded"][0]["branch"]
        assert out["summary"]["max_loading_key"] == out["top_loaded"][0]["key"]
        if cmd == "ac":
            v = out["voltage"]["min"][0]
            assert v["key"] == str(v["bus"])  # a bus is its number, named by it
    out = run_op("opf", {"case": "texas2k", "edits": removed, "limit": 2})
    assert out["binding"], "the windless base case binds"
    same_branch("texas2k", removed, out["binding"][0])
    assert out["lmp"]["highest"][0]["key"] == str(out["lmp"]["highest"][0]["bus"])


def test_n1(removed):
    out = run_op("n1", {"case": "texas2k", "edits": removed, "ac_top_k": 0, "limit": 2})
    w = out["worst"][0]
    same_branch("texas2k", removed, w)
    assert w["branch_keys"] == [w["key"]] and w["branches"] == [w["branch"]]
    dc = w["dc"]
    same_branch("texas2k", removed, {"branch": dc["worst"], "key": dc["worst_key"]})
    if dc["overloads"]:
        same_branch("texas2k", removed, dc["overloads"][0])


def test_sensitivities(removed):
    out = run_op("ptdf", {"case": "texas2k", "edits": removed, "source": {"kind": "area", "id": 7},
                          "sink": {"kind": "area", "id": 4}, "limit": 2})
    same_branch("texas2k", removed, out["top"][0])
    same_branch("texas2k", removed, out["limit"])
    k = out["top"][0]["key"]
    for ref in (k, out["top"][0]["branch"]):  # an outage given either way is the same outage
        lo = run_op("lodf", {"case": "texas2k", "edits": removed, "outage": ref, "limit": 2})
        assert lo["outage"]["key"] == k and lo["outage"]["branch"] == out["top"][0]["branch"]
        same_branch("texas2k", removed, lo["top"][0])
    two = [out["top"][0]["key"], out["top"][1]["branch"]]
    lo = run_op("lodf", {"case": "texas2k", "edits": removed, "outage": two, "limit": 2})
    assert sorted(lo["outage"]["branch_keys"]) == sorted(out["top"][i]["key"] for i in (0, 1))
    assert all(f"lodf_{x}" in lo["top"][0] for x in lo["outage"]["branch_keys"])
    ot = run_op("otdf", {"case": "texas2k", "edits": removed, "source": {"kind": "area", "id": 7},
                         "sink": {"kind": "area", "id": 4}, "outage": k, "limit": 2})
    same_branch("texas2k", removed, ot["top"][0])
    same_branch("texas2k", removed, ot["limit"])
    d = run_op("sens.dlmp", {"case": "texas2k", "edits": removed, "at": {"kind": "area", "id": 7}, "limit": 2})
    same_branch("texas2k", removed, d["decomposition"]["congestion"][0])
    g = d["marginal_units"][0]
    assert unit("texas2k", removed, g["gen"]) == unit("texas2k", removed, g["key"]) == g["key"]


def test_transfer_hosting_and_scopf(removed):
    atc = run_op("atc", {"case": "texas2k", "edits": removed, "source": {"kind": "area", "id": 5},
                         "sink": {"kind": "area", "id": 7}, "ac_top": 0, "monitor_min_kv": 345, "limit": 2})
    lim = atc["directions"][0]["limiters"][0]
    same_branch("texas2k", removed, lim)
    assert len(lim["ctg_branch_keys"]) == len(lim["ctg_branches"])
    if lim["ctg_branches"]:
        same_branch("texas2k", removed, {"branch": lim["ctg_branches"][0], "key": lim["ctg_branch_keys"][0]})
    host = run_op("hosting", {"case": "texas2k", "edits": removed, "buses": [1858, 1855, 1857], "ac_top": 0,
                              "limit": 3, "full": True})
    site = next(r for r in host["gen"] if r.get("key"))
    same_branch("texas2k", removed, site)
    t = host["tables"]["bus"]
    i = t["bus"].index(site["bus"])
    assert (t["gen_branch"][i], t["gen_key"][i]) == (site["branch"], site["key"]) and t["key"][i] == str(site["bus"])
    sc = run_op("scopf", {"case": "texas2k", "edits": removed, "monitor_min_kv": 345, "limit": 2})
    pair = next(p for p in sc["pairs"] if p["key"])
    same_branch("texas2k", removed, pair)


def test_selectors_take_names(removed, texas):
    op = get("dc")
    frame, _ = evaluate(op, validate(op, {"case": "texas2k", "edits": removed}), Ctx())
    t = frame.tables["branch"]
    i = int(np.nanargmax(np.asarray(t["loading"], dtype=float)))
    row, key = int(t["branch"][i]), str(t["key"][i])
    assert select(frame, f"branch.loading[{row}]") == select(frame, f"branch.loading[{key}]") == t["loading"][i]
    f, to = int(t["from"][i]), int(t["to"][i])
    assert select(frame, f"branch.p[{f}-{to}-{t['ckt'][i]}]") == t["p"][i]
    with pytest.raises(AgentError) as e:
        select(frame, "branch.loading[3]")  # the removed row is in no result
    assert e.value.code == "not_found"


# ---- an added generator ---------------------------------------------------------------------------------------------
ADD = ["add_gen name=my-ccgt bus=1858 pmax=500 pmin=150 p=450 fuel=gas cost=-5"]  # cheapest: marginal or at Pmax


def test_an_added_unit(capsys, texas):
    edits = ADD + ["remove gen=0"]  # and one of the case's units gone: every later unit's position moves
    code, out = cli(capsys, "dc", "--case", "texas2k", *sum((["--edit", e] for e in edits), []), "--full")
    assert code == 0, out
    g = out["tables"]["gen"]
    k = g["key"].index("my-ccgt")
    assert g["gen"][k] is None  # no case row
    assert 0 not in g["gen"] and g["gen"][0] == 1  # case rows, not positions
    for i in (0, k):  # a case unit and the added one, fed back by number (where it has one) and by name
        refs = [g["key"][i]] + ([g["gen"][i]] if g["gen"][i] is not None else [])
        assert {unit("texas2k", edits, r) for r in refs} == {g["key"][i]}
    op = get("opf")
    frame, _ = evaluate(op, validate(op, {"case": "texas2k", "edits": edits}), Ctx())
    assert select(frame, "gen.p[my-ccgt]") == pytest.approx(500.0)
    d = run_op("sens.dlmp", {"case": "texas2k", "edits": edits, "at": {"kind": "bus", "id": 1858}, "limit": 50})
    for u in d["marginal_units"][:3]:
        assert unit("texas2k", edits, u["key"]) == u["key"]
        if u["gen"] is not None:
            assert unit("texas2k", edits, u["gen"]) == u["key"]


def test_a_sweep_records_an_added_unit_by_name(capsys, tmp_path, ieee118):
    spec = tmp_path / "s.yaml"
    spec.write_text("name: t\ncase: ieee118\ncommand: dc\nedits:\n"
                    "  - {op: add_gen, name: new-unit, bus: 10, pmax: $size, p: $size}\n"
                    "parameters:\n  size: {values: [50, 100, 150]}\nmetrics: ['gen.p[new-unit]']\nrecord: [gen.p]\n")
    code, sw = cli(capsys, "sweep", "run", str(spec))
    assert code == 0, sw
    rid = sw["job"]["id"]
    code, s = cli(capsys, "sweep", "summarize", rid)
    assert code == 0, s
    assert s["metrics"][0]["min"] == 50.0 and s["metrics"][0]["max"] == 150.0
    top = s["records"][0]["top"]
    new = next(r for r in top if r["key"] == "new-unit")
    assert new["gen"] is None and new["range"] == 100.0
    code, q = cli(capsys, "sweep", "results", rid, "--sql", "select count(*) n from gen_p where key = 'new-unit' "
                                                            "and gen is null")
    assert code == 0 and q["rows"][0]["n"] == 3, q


# ---- the API: positions stay (the UI's), names beside them ----------------------------------------------------------
def test_api_rows_carry_keys(texas):
    with TestClient(app, base_url="http://127.0.0.1") as c:
        sid = c.post("/api/sessions", json={"case": "texas2k"}).json()["network"]["session"]
        assert c.post(f"/api/sessions/{sid}/edit?solve=none", json={"op": "remove", "branch": 3}).status_code == 200
        keys = c.get(f"/api/sessions/{sid}/network").json()["branches"]["key"]
        opf = c.post(f"/api/sessions/{sid}/opf", json={}).json()
        b = opf["binding"][0]
        assert keys[b["branch"]] == b["key"]  # a position in the payload the UI holds, and its name
        dc = c.post(f"/api/sessions/{sid}/solve", json={"mode": "dc"}).json()
        assert keys[dc["summary"]["max_loading_branch"]] == dc["summary"]["max_loading_key"]
        n1 = c.post(f"/api/sessions/{sid}/contingency", json={"ac_top_k": 0, "limit": 3}).json()
        w = n1["items"][0]
        assert keys[w["branch"]] == w["key"] and [keys[x] for x in w["branches"]] == w["branch_keys"]


# ---- stale jobs, stored results and selectors ------------------------------------------------------------------------
def _wait(c, url: str, busy=("screening", "running")) -> dict:
    import time

    for _ in range(1200):
        j = c.get(url).json()
        if j["job"]["state"] not in busy:
            return j
        time.sleep(0.05)
    raise AssertionError(f"{url} did not finish")


def test_stale_api_jobs_keep_their_own_names(texas):
    """A finished N-1 or SCOPF job made stale by a removal still names its rows from the network it ran on (the
    stale SCOPF view used to fail on mismatched branch counts)."""
    with TestClient(app, base_url="http://127.0.0.1") as c:
        sid = c.post("/api/sessions", json={"case": "texas2k"}).json()["network"]["session"]
        c.post(f"/api/sessions/{sid}/contingency/jobs", json={"ac_top_k": 0, "limit": 5})
        n1 = _wait(c, f"/api/sessions/{sid}/contingency/jobs/current?limit=5")
        c.post(f"/api/sessions/{sid}/scopf/jobs", json={"monitor_min_kv": 345, "limit": 5})
        sc = _wait(c, f"/api/sessions/{sid}/scopf/jobs/current?limit=5", busy=("running",))
        assert n1["job"]["state"] == sc["job"]["state"] == "done"
        assert c.post(f"/api/sessions/{sid}/edit?solve=none", json={"op": "remove", "branch": 0}).status_code == 200
        n1b = c.get(f"/api/sessions/{sid}/contingency/jobs/current?limit=5").json()
        scb = c.get(f"/api/sessions/{sid}/scopf/jobs/current?limit=5").json()
        assert n1b["job"]["stale"] and scb["job"]["stale"]
        pick = lambda it: (it["branch"], it["key"], it["label"])  # noqa: E731
        assert [pick(x) for x in n1b["items"]] == [pick(x) for x in n1["items"]]
        assert [pick(x) for x in scb["result"]["binding"]] == [pick(x) for x in sc["result"]["binding"]]
        assert [(p["branch"], p["key"]) for p in scb["result"]["scopf"]["pairs"]] == \
            [(p["branch"], p["key"]) for p in sc["result"]["scopf"]["pairs"]]


def test_a_result_stored_before_schema_2_says_so(ieee118):
    """A job stored by an older release holds positions without names: it is shown as schema 1, with a note, never
    as schema 2."""
    from chatlmp.agent.frame import Frame
    from chatlmp.agent.hashing import SCHEMA_VERSION
    from chatlmp.agent.ops import present

    op = get("dc")
    inp = validate(op, {"case": "ieee118", "edits": [REMOVE]})
    frame, meta = evaluate(op, inp, Ctx())
    assert present(op, frame, inp, meta)["schema_version"] == SCHEMA_VERSION == 2
    old = Frame({k: v for k, v in frame.scalars.items() if k != "_identity"}, frame.tables)
    out = present(op, old, inp, meta)
    assert out["schema_version"] == 1 and "positions" in out["note"]
    market = run_op("cases.show", {"id": "ieee118"})  # a result without a frame keeps the current version
    assert market["schema_version"] == SCHEMA_VERSION


def test_a_misspelled_element_is_an_error_not_a_null(capsys, tmp_path, ieee118):
    """A selector names an element of the base network or one the spec's edits add; anything else is invalid_input
    before any solve. An element that a scenario removes stays a null in that scenario."""
    def spec(metric: str) -> str:
        p = tmp_path / "s.yaml"
        p.write_text("name: t\ncase: ieee118\ncommand: dc\nedits:\n"
                     "  - {op: add_gen, name: my-ccgt, bus: 10, pmax: 100}\n  - {op: remove, branch: $b}\n"
                     f"parameters:\n  b: {{values: [3, 6]}}\nmetrics: ['{metric}']\n")
        return str(p)

    for typo in ("gen.p[my-ccgtt]", "branch.p[typo]", "bus.lmp[99999]", "branch.p[999-998-1]"):
        code, out = cli(capsys, "sweep", "run", spec(typo))
        assert code == 2 and out["error"]["code"] == "invalid_input" and typo.split("[")[1][:-1] in out["error"]["message"]
    code, out = cli(capsys, "sweep", "run", spec("gen.p[my-ccgt]"))
    assert code == 0, out
    code, out = cli(capsys, "sweep", "run", spec("branch.p[8-9-1]"))  # removed in the second scenario: null there
    assert code == 0, out
    code, res = cli(capsys, "sweep", "results", out["job"]["id"], "--sql", "select b, status from scenarios order by b")
    assert code == 0 and [r["status"] for r in res["rows"]] == ["ok", "ok"]
    tune = tmp_path / "t.yaml"
    tune.write_text("name: t\ncase: ieee118\ncommand: dc\nedits:\n  - {op: load_scale, area: 1, factor: $f}\n"
                    "parameters:\n  f: {bounds: [0.9, 1.1]}\nobjective: {minimize: 'branch.p[nope]'}\n")
    code, out = cli(capsys, "tune", "run", str(tune))
    assert code == 2 and out["error"]["code"] == "invalid_input"
    with pytest.raises(AgentError) as e:
        run_op("sens.fd", {"case": "ieee118", "param": "load_scale area=1 factor=$x", "at": 1.0,
                           "metrics": ["gen.p[nope]"]})
    assert e.value.code == "invalid_input"


def test_multi_outage_columns_are_selectable_and_recordable(capsys, tmp_path, ieee118):
    """`lodf` with several outages names a column per outage by its key (`lodf_4-5-1`): selectors and `record:` reach
    it, and it is shown at the factors' precision."""
    from chatlmp.agent.frame import Frame

    op = get("lodf")
    frame, _ = evaluate(op, validate(op, {"case": "ieee118", "outage": ["4-5-1", "3-5-1"]}), Ctx())
    t = frame.tables["branch"]
    assert "lodf_4-5-1" in t and "lodf_3-5-1" in t
    i = list(t["key"]).index("5-11-1")
    assert select(frame, "branch.lodf_4-5-1[5-11-1]") == t["lodf_4-5-1"][i]
    row = frame.rows("branch", [i], ["branch", "lodf_4-5-1"])[0]
    assert row["lodf_4-5-1"] == round(float(t["lodf_4-5-1"][i]), 4)
    # a float column whose name ends in _key is a number, not a name: its negative values are not "none"
    f = Frame({}, {"x": {"x": np.array([0, 1]), "lodf_my_key": np.array([-0.5, 0.25])}})
    assert [r["lodf_my_key"] for r in f.rows("x")] == [-0.5, 0.25]
    spec = tmp_path / "s.yaml"
    spec.write_text("name: t\ncase: ieee118\ncommand: lodf\ninputs: {outage: ['4-5-1', '3-5-1']}\nedits:\n"
                    "  - {op: load_scale, area: 1, factor: $f}\nparameters:\n  f: {values: [1.0, 1.1]}\n"
                    "metrics: ['branch.lodf_4-5-1[5-11-1]']\nrecord: [branch.lodf_3-5-1]\n")
    code, out = cli(capsys, "sweep", "run", str(spec))
    assert code == 0, out
    code, s = cli(capsys, "sweep", "summarize", out["job"]["id"])
    assert code == 0 and s["metrics"][0]["n"] == 2 and s["records"][0]["record"] == "branch.lodf_3-5-1", s


def test_a_stored_sweep_still_opens_when_a_metric_no_longer_resolves(capsys, tmp_path, ieee118):
    """Selectors are checked when a sweep is first run, not when a stored one is read: a sweep whose metric names an
    element a rebuild renamed still opens in compare, `jobs results` and `runs open`."""
    from chatlmp.agent import store

    spec = tmp_path / "s.yaml"
    spec.write_text("name: t\ncase: ieee118\ncommand: dc\nedits:\n  - {op: load_scale, area: 1, factor: $f}\n"
                    "parameters:\n  f: {values: [1.0, 1.05]}\nmetrics: ['gen.p[10-1]']\n")
    code, sw = cli(capsys, "sweep", "run", str(spec))
    assert code == 0, sw
    rid = sw["job"]["id"]
    d = store.find_run(rid)
    for name, at in (("sweep.json", ("spec",)), ("job.json", ("inputs", "spec"))):
        doc = json.loads((d / name).read_text())
        node = doc
        for k in at:
            node = node[k]
        node["metrics"] = ["gen.p[unit-renamed-by-a-rebuild]"]
        (d / name).write_text(json.dumps(doc))
    code, out = cli(capsys, "compare", "--base", f"{rid}/0", "--other", f"{rid}/1")
    assert code == 0, out
    code, out = cli(capsys, "jobs", "results", rid)
    assert code == 0, out
    code, out = cli(capsys, "runs", "open", rid, "--scenario", "1")
    assert code == 0, out
