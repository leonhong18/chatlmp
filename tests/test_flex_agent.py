"""Flexible edits through every surface: the API payload, the CLI (string and JSON edits, --edits-file,
`edit`), MCP, N-1 on the worker pool with added elements, transfer and hosting on the same session, and exports."""
from __future__ import annotations

import json
import subprocess
import sys

import numpy as np
import pytest

pytest.importorskip("pypsa")

from fastapi.testclient import TestClient  # noqa: E402

from chatlmp.agent.cli import main  # noqa: E402
from chatlmp.agent.errors import AgentError  # noqa: E402
from chatlmp.agent.ops import run_op  # noqa: E402
from chatlmp.agent.patch import diff  # noqa: E402
from chatlmp.agent.target import parse_edit, resolve, session_for  # noqa: E402
from chatlmp.api.app import app  # noqa: E402

# a new 345 kV station near Girvin with two ties and a 500 MW unit: each tie's outage overloads the other
PLAN = ["add_bus name='Pecos West 345' number=90001 kv=345 sub=1858",
        "add_branch name=tie-a from=90001 to=1858 x=0.004 r=0.0004 b=0.06 rate=300",
        "add_branch name=tie-b from=90001 to=1855 x=0.006 r=0.0006 b=0.08 rate=300",
        "add_gen name=my-ccgt bus=90001 pmax=500 pmin=150 p=450 fuel=gas cost=24.5",
        "add_load name=dc-1 bus=1857 pd=120 qd=30"]


def cli(capsys, *args) -> tuple[int, dict]:
    code = main(list(args))
    return code, json.loads(capsys.readouterr().out)


@pytest.fixture(scope="module")
def client(texas):
    with TestClient(app, base_url="http://127.0.0.1") as c:
        yield c


# ---- the API ------------------------------------------------------------------------------------------------------
def test_api_edits_payload_and_undo(client):
    s = client.post("/api/sessions", json={"case": "texas2k"}).json()
    sid, net0 = s["network"]["session"], s["network"]
    assert net0["network_version"] == 0 and not any(net0["branches"]["user"]) and net0["removed"] == {}
    assert len(net0["loads"]["key"]) == len(net0["loads"]["bus"]) and net0["branches"]["key"][0]
    out = None
    for e in PLAN:
        r = client.post(f"/api/sessions/{sid}/edit?solve=dc", json=parse_edit(e))
        assert r.status_code == 200, r.text
        out = r.json()
    assert out["network_version"] == 5 and out["structure"]["added"] == {"load": ["dc-1"]}
    assert out["result"]["summary"]["load_mw"] > 0 and out["history"]["network_version"] == 5
    net = client.get(f"/api/sessions/{sid}/network").json()
    b = net["branches"]
    k = b["key"].index("tie-a")
    assert b["user"][k] and net["buses"]["user"][net["buses"]["key"].index("Pecos West 345")]
    assert net["gens"]["user"][net["gens"]["key"].index("my-ccgt")] and len(b["f"]) == len(net0["branches"]["f"]) + 2
    # the UI addresses elements by position: an added branch's position is logged by name
    r = client.post(f"/api/sessions/{sid}/edit?solve=none", json={"op": "branch_status", "branch": k, "on": False})
    assert r.status_code == 200 and r.json()["history"]["undo"][-1]["op"]["branch"] == "tie-a"
    r = client.post(f"/api/sessions/{sid}/edit?solve=none", json={"op": "remove", "bus": 90001})
    st = r.json()["structure"]
    assert r.status_code == 200 and st["removed"]["bus"] == ["Pecos West 345"] and "tie-b" in st["removed"]["branch"]
    assert client.get(f"/api/sessions/{sid}/network").json()["removed"] == {}  # added, then removed: nothing of the case
    u = client.post(f"/api/sessions/{sid}/undo?solve=none").json()
    assert u["structure"]["added"]["bus"] == ["Pecos West 345"] and u["network_version"] > out["network_version"]
    bad = client.post(f"/api/sessions/{sid}/edit", json={"op": "add_gen", "name": "my-ccgt", "bus": 1857, "pmax": 10})
    assert bad.status_code == 400 and "my-ccgt-2" in bad.json()["detail"]
    missing = client.post(f"/api/sessions/{sid}/edit", json={"op": "remove", "gen": "nope"})
    assert missing.status_code == 404
    # the hand-off carries the structural edits: an agent gets the same network
    snap = client.post(f"/api/sessions/{sid}/snapshot", json={"label": "flex"}).json()
    assert snap["snapshot"] == resolve({"case": "texas2k", "edits": snap["edits"]}).snapshot_id  # case, base, edits
    ui = client.post(f"/api/sessions/{sid}/solve", json={"mode": "dc"}).json()
    agent = run_op("dc", {"snapshot": snap["snapshot"]})
    assert agent["summary"]["max_loading"] == ui["summary"]["max_loading"]
    assert agent["summary"]["load_mw"] == ui["summary"]["load_mw"]
    # a reset says what it took away (every added element) and put back (nothing of the case was left removed)
    r = client.post(f"/api/sessions/{sid}/edit?solve=none", json={"op": "reset"}).json()
    assert r["structure"]["removed"] == {"bus": ["Pecos West 345"], "branch": ["tie-a", "tie-b"], "gen": ["my-ccgt"],
                                         "load": ["dc-1"]} and r["structure"]["added"] == {}


def test_a_set_of_the_operating_point_only_through_every_surface(client, capsys):
    """`set` of `on`, `p` or `v` alone: the API, a snapshot of it, run_op and the CLI."""
    sid = client.post("/api/sessions", json={"case": "texas2k"}).json()["network"]["session"]
    ops = [{"op": "set", "branch": 3, "on": False}, {"op": "set", "gen": 0, "p": 50},
           {"op": "set", "gen": 0, "v": 1.02}, {"op": "set", "gen": 2, "on": False}]
    for op in ops:
        r = client.post(f"/api/sessions/{sid}/edit?solve=dc", json=op)
        assert r.status_code == 200, r.text
        assert r.json()["network_version"] == 0 and r.json()["result"]["summary"]["load_mw"] > 0
    snap = client.post(f"/api/sessions/{sid}/snapshot", json={}).json()
    opened = client.post("/api/sessions", json={"snapshot": snap["snapshot"]})
    assert opened.status_code == 200, opened.text
    older = ["branch_status branch=3 on=false", "gen_p gen=0 mw=50", "gen_v gen=0 pu=1.02", "gen_status gen=2 on=false"]
    a, b = (run_op("dc", {"case": "texas2k", "edits": e})["summary"] for e in (ops, older))
    assert {k: v for k, v in a.items() if "_ms" not in k} == {k: v for k, v in b.items() if "_ms" not in k}
    code, out = cli(capsys, "ac", "--case", "texas2k", "--edit", "set gen=0 v=1.02", "--edit", "set branch=1 on=false")
    assert code == 0 and out["summary"]["method"] == "newton" and out["summary"]["dead_buses"] == 0, out


# ---- the CLI and MCP ---------------------------------------------------------------------------------------------
def test_cli_string_json_and_file_edits_agree(capsys, tmp_path, texas):
    plan = tmp_path / "plan.json"
    for e in PLAN:
        words = e.split(" ", 1)
        kind = {"add_bus": "bus", "add_branch": "line", "add_gen": "gen", "add_load": "load"}[words[0]]
        import shlex

        code, out = cli(capsys, "edit", "add", kind, *shlex.split(words[1]), "--edits-file", str(plan))
        assert code == 0 and out["op"] == parse_edit(e) | ({"kind": "line"} if kind == "line" else {})
    code, out = cli(capsys, "edit", "set", "gen=12", "pmax=400", "cost=22", "--edits-file", str(plan))
    assert code == 0 and out["count"] == 6 and out["edit"].startswith('--edit "set gen=12')
    code, lst = cli(capsys, "edit", "list", "--edits-file", str(plan))
    assert code == 0 and lst["count"] == 6 and lst["edits"][0]["shorthand"].startswith("add_bus name='Pecos West 345'")
    code, chk = cli(capsys, "edit", "check", "--case", "texas2k", "--edits-file", str(plan))
    assert code == 0 and chk["network"]["added"]["branch"] == ["tie-a", "tie-b"] and chk["islands"]["dead_buses"] == 0
    ops = [json.dumps(x["op"]) for x in lst["edits"]]
    _, by_file = cli(capsys, "dc", "--case", "texas2k", "--edits-file", str(plan))
    _, by_json = cli(capsys, "dc", "--case", "texas2k", *sum((["--edit", o] for o in ops), []))
    _, by_text = cli(capsys, "dc", "--case", "texas2k", *sum((["--edit", x["shorthand"]] for x in lst["edits"]), []))
    assert by_file["provenance"]["state"] == by_json["provenance"]["state"] == by_text["provenance"]["state"] == chk["snapshot"]
    assert by_file["summary"]["max_loading"] == by_json["summary"]["max_loading"] == by_text["summary"]["max_loading"]
    code, out = cli(capsys, "dc", "--case", "texas2k", "--edit", "remove branch=tie-a")
    assert code == 3 and out["error"]["code"] == "not_found" and out["error"]["fix"]
    code, out = cli(capsys, "edit", "add", "gen", "name=x", "bus=1857", "pmax=10", "pmin=20")
    assert code == 2 and out["error"]["code"] == "invalid_input"
    code, out = cli(capsys, "edits")
    ops = {e["op"]: e for e in out["edits"]}
    assert {"add_bus", "add_branch", "add_gen", "add_load", "remove", "set"} <= set(ops)
    assert ops["add_gen"]["pypsa"].startswith('n.add("Generator"') and ops["set"]["example"]
    assert any(a["attr"] == "pmax" and a["pypsa"] == "p_nom" for a in ops["set"]["attributes"]["gen"])


def test_edit_reads_and_writes_the_targets_edits_file(capsys, tmp_path, texas):
    """One --edits-file: `edit list` and `edit check` read it as every command does (after the --edit's; a JSON list or
    a patch), and `edit add` appends only to a JSON list."""
    plan, first = tmp_path / "plan.json", "branch_status branch=3 on=false"
    code, _ = cli(capsys, "edit", "add", "gen", "name=g1", "bus=1858", "pmax=50", "--edits-file", str(plan))
    assert code == 0
    code, lst = cli(capsys, "edit", "list", "--edit", first, "--edits-file", str(plan))
    assert code == 0 and [x["op"]["op"] for x in lst["edits"]] == ["branch_status", "add_gen"]
    code, chk = cli(capsys, "edit", "check", "--case", "texas2k", "--edit", first, "--edits-file", str(plan))
    assert code == 0 and [x["op"]["op"] for x in chk["applied"]] == ["branch_status", "add_gen"]
    _, by_dc = cli(capsys, "dc", "--case", "texas2k", "--edit", first, "--edits-file", str(plan))
    assert by_dc["provenance"]["state"] == chk["snapshot"]
    doc = diff(resolve({"case": "texas2k"}), resolve({"case": "texas2k", "edits": [first]}))
    patch = tmp_path / "patch.json"
    patch.write_text(json.dumps(doc))
    before = patch.read_text()
    code, out = cli(capsys, "edit", "add", "load", "name=d1", "bus=1857", "pd=5", "--edits-file", str(patch))
    assert code == 8 and out["error"]["code"] == "refused" and patch.read_text() == before
    code, chk = cli(capsys, "edit", "check", "--case", "texas2k", "--edits-file", str(patch))
    assert code == 0 and chk["snapshot"] == doc["to"]
    code, out = cli(capsys, "edit", "check", "--case", "texas2k", "--edit", first, "--edits-file", str(patch))
    assert code == 2 and out["error"]["code"] == "invalid_input"  # a patch only on the state it applies to


def test_edit_check_reports_islands_repeats_and_errors(texas):
    out = run_op("edit", {"command": ["check"], "case": "texas2k",
                          "edits": ["add_bus name=lonely number=90002 kv=138 sub=1857", "add_load name=x bus=lonely pd=48",
                                    "set gen=12 cost=20", "set gen=12 cost=21", "set gen=12 cost=20"]})
    assert out["islands"]["dead_load_mw"] == pytest.approx(48.0) and "lonely" in out["islands"]["dead_loaded_buses"]
    assert out["applied"][1]["islanded"] == {"buses": ["lonely"], "load_mw": 48.0}
    assert out["repeated"] == [{"i": 5, "same_as": 3, "op": {"op": "set", "gen": 12, "cost": 20.0}}]
    assert [o["i"] for o in out["overridden"]] == [4, 5]
    with pytest.raises(AgentError) as e:
        run_op("edit", {"command": ["check"], "case": "texas2k", "edits": ["remove bus=1857", "remove load=L1857"]})
    assert e.value.code == "not_found" and e.value.details["index"] == 2


def test_mcp_edit_tool(texas, env):
    p = subprocess.Popen([sys.executable, "-m", "chatlmp.agent.mcp"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, env=env, text=True)

    def rpc(i, method, params):
        p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": i, "method": method, "params": params}) + "\n")
        p.stdin.flush()
        while True:
            m = json.loads(p.stdout.readline())
            if m.get("id") == i:
                return m

    try:
        rpc(0, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}})
        tools = {t["name"]: t for t in rpc(1, "tools/list", {})["result"]["tools"]}
        assert "edit" in tools and "command" in tools["edit"]["inputSchema"]["properties"]
        r = rpc(2, "tools/call", {"name": "edit", "arguments": {"command": ["add gen name=g bus=1857 pmax=50"]}})
        assert r["result"]["structuredContent"]["op"] == {"op": "add_gen", "name": "g", "bus": 1857, "pmax": 50.0}
        r = rpc(3, "tools/call", {"name": "dc", "arguments": {"case": "texas2k", "edits": PLAN, "limit": 1}})
        assert r["result"]["isError"] is False and r["result"]["structuredContent"]["summary"]["dead_buses"] == 0
    finally:
        p.stdin.close()
        p.wait(30)


# ---- the pool, transfer and hosting on an edited session -----------------------------------------------------------
def test_n1_on_the_pool_includes_the_added_branch(texas, monkeypatch):
    monkeypatch.setenv("CHATLMP_WORKERS", "2")
    s = session_for(resolve({"case": "texas2k", "edits": PLAN}), fresh=True)
    rows = {str(x): i for i, x in enumerate(s.view.branch_names)}
    a, b = rows["tie-a"], rows["tie-b"]
    out = s.contingency(ac_top_k=50)  # over 40 outages: the worker pool, which replays the edits
    assert out["screened"] == int(s.topo.branch_on.sum()) and out["ac_confirmed"] == 50
    solved = {o.branch: o for o in out["outages"] if o.ac is not None}
    assert a in solved and b in solved, "each added tie's outage overloads the other one: both are AC-confirmed"
    assert solved[a].ac["max_loading"] > 100 and solved[b].ac["max_loading"] > 100


def test_transfer_and_hosting_run_on_the_edited_session(texas):
    edits = PLAN
    atc = run_op("atc", {"case": "texas2k", "edits": edits, "source": {"kind": "bus", "id": 90001},
                         "sink": {"kind": "area", "id": 5}, "ac_top": 0, "limit": 2})
    assert atc["directions"][0]["limiters"] and atc["provenance"]["edits"] == [parse_edit(e) for e in edits]
    host = run_op("hosting", {"case": "texas2k", "edits": edits, "buses": [90001, 1858, 1855], "ac_top": 0, "limit": 3})
    assert host["summary"]["candidates"] == 3 and len(host["gen"]) == 3


# ---- exports ------------------------------------------------------------------------------------------------------
def test_export_round_trips(capsys, tmp_path, texas):
    from chatlmp.importers.psse import read_raw
    from chatlmp.pypsa_model import io

    nc = tmp_path / "edited.nc"
    code, out = cli(capsys, "cases", "export", "--case", "texas2k", *sum((["--edit", e] for e in PLAN), []),
                    "--edit", "set gen=12 pmax=400", "--to", "pypsa", "--path", str(nc))
    assert code == 0 and out["format"] == "pypsa" and out["buses"] == 2008
    s = session_for(resolve({"case": "texas2k", "edits": PLAN + ["set gen=12 pmax=400"]}))
    want = s.export_network()
    got = io.load(nc)
    for comp in ("Bus", "Line", "Transformer", "Generator", "Load", "ShuntImpedance"):
        x, y = want.c[comp].static, got.c[comp].static
        cols = [c for c in x.columns if c in y.columns and (c.startswith("gs_") or c in ("bus", "bus0", "bus1", "x", "r",
                                                                                         "b", "s_nom", "p_nom", "p_set",
                                                                                         "active", "v_nom"))]
        assert list(x.index) == list(y.index), comp
        for c in cols:  # netCDF keeps a missing string as ""
            fx = x[c].where(x[c].notna(), "") if x[c].dtype == object else x[c]
            fy = y[c].where(y[c].notna(), "") if y[c].dtype == object else y[c]
            assert (fx.astype(str) == fy.astype(str)).all(), (comp, c)
    s = session_for(resolve({"case": "texas2k", "edits": PLAN}))
    raw = tmp_path / "edited.raw"
    code, out = cli(capsys, "cases", "export", "--case", "texas2k", *sum((["--edit", e] for e in PLAN), []),
                    "--to", "raw", "--path", str(raw))
    assert code == 0
    case, _ = read_raw(raw.read_bytes(), "rt")
    c = s.case  # the view's arrays (with the operating point baked in by the export)

    def rows(a, cols):  # rows in a canonical order (the importer may order elements its own way)
        a = np.asarray(a, float)[:, cols]
        return a[np.lexsort(a.T[::-1])]

    assert case.nb == c.nb and case.nl == c.nl and case.ng == c.ng
    assert np.allclose(rows(case.bus, [0, 4, 5, 9, 11, 12]), rows(c.bus, [0, 4, 5, 9, 11, 12]), rtol=0, atol=1e-9)
    def branches(cs):  # MATPOWER's tap 0 is a tap of 1
        b = np.asarray(cs.branch, float).copy()
        b[b[:, 8] == 0, 8] = 1.0
        return b

    br = [0, 1, 2, 3, 4, 5, 8, 9]
    assert np.allclose(rows(branches(case), br), rows(branches(c), br), rtol=0, atol=1e-9)
    assert np.allclose(rows(case.gen, [0, 3, 4, 9]), rows(c.gen, [0, 3, 4, 9]), rtol=0, atol=1e-9)


def test_the_help_examples_run_in_order(capsys, tmp_path, texas):
    """`chatlmp edit --help`'s examples are one runnable plan on Texas2k, and every op's example in `edits` parses."""
    import shlex

    from chatlmp.agent.commands.edit import EXAMPLES
    from chatlmp.agent.target import EDIT_EXAMPLES, EDITS

    plan = tmp_path / "plan.json"
    for ex in EXAMPLES:
        argv = [str(plan) if a == "plan.json" else a for a in shlex.split(ex)[1:]]
        code, out = cli(capsys, *argv)
        assert code == 0, (ex, out)
    assert out["action"] == "check" and out["edits"] == 5 and out["islands"]["dead_buses"] == 0
    for op in EDITS:
        assert parse_edit(EDIT_EXAMPLES[op])["op"] == op
