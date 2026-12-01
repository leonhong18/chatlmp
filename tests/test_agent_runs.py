"""Runs: one index of jobs, sweeps, tunes and snapshots for the UI's Runs page, the API and `chatlmp runs …`.
Every reproduce command runs the same job again (same run id), "open" stores exactly the run's network (and nothing
when that network was another build of the case), and an MCP agent never sees an uploaded model's runs."""
import json
import os
import shlex
import time

import pytest


@pytest.fixture(scope="module", autouse=True)
def agent_data(tmp_path_factory):
    old = {k: os.environ.get(k) for k in ("CHATLMP_AGENT_DATA", "CHATLMP_WORKERS")}
    os.environ["CHATLMP_AGENT_DATA"] = str(tmp_path_factory.mktemp("agent-runs"))
    os.environ["CHATLMP_WORKERS"] = os.environ.get("CHATLMP_WORKERS") or "2"
    yield
    for k, v in old.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v


SWEEP = {"name": "area-1-load", "case": "ieee118", "command": "dc",
         "edits": [{"op": "load_scale", "area": 1, "factor": "$f"}, {"op": "branch_rating", "branch": 6, "mva": "$r"}],
         "parameters": {"f": {"range": [0.9, 1.1], "steps": 3}, "r": {"values": [100, 200]}},
         "metrics": ["summary.load_mw", "branch.p[7]"]}
TUNE = {"name": "fit-flow", "case": "ieee118", "command": "dc",
        "edits": [{"op": "load_scale", "area": 1, "factor": "$f"}],
        "parameters": {"f": {"bounds": [0.5, 1.5]}}, "objective": {"match": [{"metric": "branch.p[7]", "target": 50}]}, "max_evals": 12}


@pytest.fixture(scope="module")
def made(ieee118):
    """A snapshot, a sweep, a tune and a full AC N-1 with an edit (a run with no network, from a plug-in's caseless
    command, is tested in that plug-in's suite)."""
    from chatlmp.agent import jobs
    from chatlmp.agent.ops import run_op

    snap = run_op("snapshot.create", {"case": "ieee118", "edits": ["branch_status branch=8 on=false"], "label": "open 8"})
    sweep, done = jobs.submit("sweep.run", {"spec": SWEEP})
    assert done
    tune, done = jobs.submit("tune.run", {"spec": TUNE})
    assert done
    n1, done = jobs.submit("n1", {"case": "ieee118", "edits": [{"op": "load_scale", "area": 1, "factor": 1.05}],
                                  "ac_top_k": 0})
    assert done
    return {"snap": snap["snapshot"], "sweep": sweep["run"], "tune": tune["run"], "n1": n1["job"]["id"]}


def test_index_lists_every_kind_newest_first(made):
    from chatlmp.agent.runs import list_runs

    out = list_runs()
    ids = [r["id"] for r in out["runs"]]
    for k in ("snap", "sweep", "tune", "n1"):
        assert made[k] in ids
    by = {r["id"]: r for r in out["runs"]}
    assert by[made["sweep"]]["kind"] == "sweep" and by[made["sweep"]]["label"] == "area-1-load"
    assert by[made["tune"]]["kind"] == "tune" and by[made["tune"]]["snapshot"]  # the best point
    assert by[made["n1"]]["case"] == "ieee118" and by[made["n1"]]["state"] == "done"
    assert by[made["snap"]]["state"] == "saved" and by[made["snap"]]["label"] == "open 8"
    assert list_runs(limit=1)["runs"][0]["cli"] and "_inputs" not in list_runs(limit=1)["runs"][0]
    created = [r["created"] for r in out["runs"]]
    assert created == sorted(created, reverse=True)
    assert out["counts"]["kind"]["snapshot"] >= 2  # ours and the tune's best point
    assert out["total"] == len(out["runs"]) == out["matched"]


def test_filters(made):
    from chatlmp.agent.errors import AgentError
    from chatlmp.agent.runs import list_runs

    assert {r["kind"] for r in list_runs(kind="sweep,tune")["runs"]} == {"sweep", "tune"}
    assert {r["state"] for r in list_runs(state="saved")["runs"]} == {"saved"}
    assert all(r["case"] == "ieee118" for r in list_runs(case="ieee118")["runs"])
    assert list_runs(case="texas2k")["runs"] == []
    one = list_runs(limit=1)
    assert len(one["runs"]) == 1 and one["matched"] == one["total"] > 1
    with pytest.raises(AgentError) as e:
        list_runs(kind="sweeps")
    assert e.value.code == "invalid_input" and "sweep" in e.value.fix
    with pytest.raises(AgentError):
        list_runs(state="finished")


def test_reproduce_commands_run_the_same_job(made):
    """Each row's command line, parsed by the CLI itself, resolves to the run's own id."""
    from chatlmp.agent import cli, jobs
    from chatlmp.agent.ops import get, validate
    from chatlmp.agent.runs import list_runs

    rows = {r["id"]: r for r in list_runs()["runs"]}
    for k in ("sweep", "tune", "n1"):
        line = rows[made[k]]["cli"]
        argv = shlex.split(line)
        assert argv[0] == "chatlmp"
        ns = cli.build_parser().parse_args(argv[1:])
        op = get(ns._op)
        assert jobs.job_id(op, validate(op, cli._inputs(ns))) == made[k], line
    assert rows[made["n1"]]["cli"] == "chatlmp n1 --case ieee118 --edit 'load_scale area=1 factor=1.05' --ac-top-k 0"
    assert "null" not in rows[made["tune"]]["cli"]  # defaults are left out


def test_edit_text_round_trips():
    from chatlmp.agent.runs import _edit_text
    from chatlmp.agent.target import parse_edit

    for e in [{"op": "branch_status", "branch": 1834, "on": False}, {"op": "branch_status", "branch": "5001-5002-1"},
              {"op": "transfer", "source": {"kind": "area", "id": 7}, "sink": {"kind": "buses", "id": [1, 2]}, "mw": 50.5},
              {"op": "constraint_limit", "interface": "WEST TO NORTH", "mw": 900.0},
              {"op": "constraint_limit", "interface": "12", "mw": 900.0}, {"op": "cost_model", "model": "studio"}]:
        assert parse_edit(_edit_text(e)) == parse_edit(e), _edit_text(e)
    assert _edit_text({"op": "cost_model", "model": "studio"}) == "cost_model model=studio"
    assert _edit_text({"op": "constraint_limit", "interface": "12", "mw": 900.0}).startswith("{")


def test_show_sweep(made):
    from chatlmp.agent.runs import show_run

    s = show_run(made["sweep"], limit=4)
    assert s["kind"] == "sweep" and s["inputs"]["spec"]["name"] == "area-1-load"
    assert s["provenance"]["run"] and s["mcp"]["tool"] == "sweep_run"
    sw = s["sweep"]
    assert sw["scenarios_done"] == 6 and sw["summary"]["ok"] == 6
    ch = sw["chart"]
    assert ch["metric"] in SWEEP["metrics"] and {b["param"] for b in ch["by"]} == {"f", "r"}
    f = next(b for b in ch["by"] if b["param"] == "f")
    assert f["x"] == [0.9, 1.0, 1.1] and f["n"] == [2, 2, 2]
    assert all(lo <= m <= hi for lo, m, hi in zip(f["lo"], f["mean"], f["hi"]))
    col = ch["column"]
    vals = [r[col] for r in sw["scenarios"]]
    assert len(vals) == 4 and vals == sorted(vals, reverse=True)
    assert s["open"]["available"]


def test_show_tune_n1_snapshot_and_others(made):
    from chatlmp.agent.runs import show_run

    t = show_run(made["tune"])["tune"]
    assert t["best"]["snapshot"] and t["trace"] and t["trace"][-1]["eval"] == t["evaluations"] - 1
    assert "f" in t["trace"][0] and t["parameters"] == ["f"]
    n = show_run(made["n1"], limit=5)
    assert n["n1"]["summary"]["screened"] == 186 and len(n["n1"]["worst"]) == 5
    assert n["n1"]["worst"][0]["rank"] == 1 and "label" in n["n1"]["worst"][0]
    assert n["target"]["edits"] == [{"op": "load_scale", "area": 1, "factor": 1.05}]
    sn = show_run(made["snap"])
    assert sn["kind"] == "snapshot" and sn["edits"] == [{"op": "branch_status", "branch": 8, "on": False}]
    assert sn["reproduce"] == "chatlmp snapshot create --case ieee118 --edit 'branch_status branch=8 on=false' --label 'open 8'"
    assert sn["same_run"] is True and n["same_run"] is True and show_run(made["sweep"])["same_run"] is True
    assert sn["open"] == {"available": True, "snapshot": made["snap"]} and n["open"]["available"]
    assert show_run(made["tune"])["open"]["available"] and "stale" not in n["open"]


def test_open(made):
    import pyarrow.parquet as pq

    from chatlmp.agent import store
    from chatlmp.agent.errors import AgentError
    from chatlmp.agent.runs import open_run
    from chatlmp.agent.target import resolve

    o = open_run(made["n1"])
    assert o["case"] == "ieee118" and o["edits"] == [{"op": "load_scale", "area": 1, "factor": 1.05}]
    assert o["ui"].endswith(f"/?snapshot={o['snapshot']}")
    assert o["snapshot"] == resolve({"case": "ieee118", "edits": o["edits"]}).snapshot_id
    # a sweep scenario: the spec's edits with that scenario's parameter values
    row = pq.read_table(store.find_run(made["sweep"]) / "scenarios.parquet").to_pylist()[3]
    s = open_run(made["sweep"], scenario=3)
    assert s["edits"] == [{"op": "load_scale", "area": 1, "factor": row["f"]},
                          {"op": "branch_rating", "branch": 6, "mva": row["r"], "which": "a"}]
    assert s["snapshot"] == row["state"]  # the scenario's own snapshot-style hash
    assert open_run(made["sweep"])["edits"][0]["factor"] == 0.9  # scenario 0 by default
    with pytest.raises(AgentError) as e:
        open_run(made["sweep"], scenario=99)
    assert e.value.code == "not_found"
    t = open_run(made["tune"])
    assert t["snapshot"] == open_run(made["tune"])["snapshot"]
    assert open_run(made["snap"])["snapshot"] == made["snap"]
    with pytest.raises(AgentError) as e:
        open_run("nope-000000000000")
    assert e.value.code == "not_found"


def _copy_run(run_id: str, new_id: str, change) -> str:
    import shutil

    from chatlmp.agent import store

    d = store.runs_dir() / new_id
    shutil.copytree(store.find_run(run_id), d)
    doc = json.loads((d / "job.json").read_text())
    doc["id"] = new_id
    change(d, doc)
    (d / "job.json").write_text(json.dumps(doc))
    return new_id


def test_open_on_another_build_writes_nothing(made):
    """A run made on an earlier build of its case is refused (409) before any snapshot is stored."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    from chatlmp.agent import store
    from chatlmp.agent.errors import AgentError
    from chatlmp.agent.runs import open_run, show_run

    def stale_target(d, doc):
        doc["target"]["case_fp"] = "0000stalefp0"

    def stale_scenarios(d, doc):
        t = pq.read_table(d / "scenarios.parquet")
        i = t.schema.get_field_index("state")
        pq.write_table(t.set_column(i, "state", pa.array(["0000stale"] * t.num_rows)), d / "scenarios.parquet")

    import shutil

    n1 = _copy_run(made["n1"], "n1-0000deadbeef", stale_target)
    sw = _copy_run(made["sweep"], "sw-0000deadbeef", stale_scenarios)
    try:
        before = len(store.list_snapshots())
        for rid, kw in ((n1, {}), (sw, {"scenario": 2})):
            with pytest.raises(AgentError) as e:
                open_run(rid, **kw)
            assert e.value.code == "unavailable" and "another build" in e.value.message
            assert f"runs show {rid}" in e.value.fix
        assert len(store.list_snapshots()) == before
        assert show_run(n1)["same_run"] is False
        o = show_run(n1)["open"]  # the detail says so before anyone tries
        assert not o["available"] and o["stale"] == "case rebuilt" and "another build of ieee118" in o["how"]
    finally:  # the other tests count the module's runs
        for rid in (n1, sw):
            shutil.rmtree(store.find_run(rid))


def test_snapshot_from_before_the_network_fingerprint(made):
    """A snapshot stored before case fingerprints were the PyPSA Network's (no `fp_scheme`) is listed, but its detail
    says it no longer opens and why, as `snapshot list` does, and opening it is refused."""
    from chatlmp.agent import store
    from chatlmp.agent.errors import AgentError
    from chatlmp.agent.runs import open_run, show_run

    doc = {k: v for k, v in store.load_snapshot(made["snap"]).items() if k != "fp_scheme"}
    old = store.save_snapshot({**doc, "id": "0000000000aa", "case_fp": "0123456789abcdef"})
    try:
        d = show_run(old["id"])
        assert d["kind"] == "snapshot" and d["same_run"] is False
        assert not d["open"]["available"] and d["open"]["stale"] == "fingerprint scheme changed"
        assert "PyPSA Network" in d["open"]["how"] and "Copy command" in d["open"]["how"]
        with pytest.raises(AgentError) as e:
            open_run(old["id"])
        assert e.value.code == "unavailable" and "predates this release" in e.value.message
    finally:  # the other tests count the module's snapshots
        store.snapshot_path(old["case"], old["id"]).unlink()


def test_uploads_stay_sealed_over_mcp(made, tmp_path, monkeypatch):
    """`runs_list` over MCP leaves out an uploaded model's jobs and snapshots, and its counts do not reveal them."""
    import io

    from chatlmp.agent import ops
    from chatlmp.agent.errors import AgentError
    from chatlmp.agent.mcp import Server
    from chatlmp.agent.runs import list_runs
    from chatlmp.cases import uploads

    monkeypatch.setattr(uploads, "UPLOADS", tmp_path / "uploads")
    up = tmp_path / "uploads" / "abcdef12" / "agent"
    job = up / "runs" / "n1-0123456789ab"
    job.mkdir(parents=True)
    t = time.time() + 60  # the newest rows
    job.joinpath("job.json").write_text(json.dumps({
        "id": job.name, "command": "n1", "state": "done", "created": t, "updated": t,
        "inputs": {"case": "upload-abcdef12", "edits": [{"op": "branch_status", "branch": "LICENSED A - B 345", "on": False}]},
        "target": {"case_id": "upload-abcdef12", "edits": [], "snapshot": None, "case_fp": "x"}}))
    (up / "snapshots").mkdir()
    (up / "snapshots" / "feedbeef0001.json").write_text(json.dumps({
        "id": "feedbeef0001", "case": "upload-abcdef12", "case_fp": "x", "edits": [], "label": "SSWG summer peak",
        "created": t}))
    hidden = {"n1-0123456789ab", "feedbeef0001"}
    everything = list_runs(limit=1000)  # the UI and the CLI list uploads
    assert hidden <= {r["id"] for r in everything["runs"]}

    def call(server, args):
        return server.call(ops.get("runs.list"), args)

    sealed = Server(io.BytesIO())
    out = call(sealed, {"limit": 1000})
    assert not hidden & {r["id"] for r in out["runs"]}
    assert "upload-abcdef12" not in out["cases"] and "LICENSED" not in json.dumps(out)
    assert out["total"] == everything["total"] - 2 == out["matched"] == len(out["runs"])
    assert out["counts"]["kind"]["n1"] == everything["counts"]["kind"]["n1"] - 1
    assert out["counts"]["state"]["saved"] == everything["counts"]["state"]["saved"] - 1
    assert call(sealed, {"kind": "n1"})["matched"] == everything["counts"]["kind"]["n1"] - 1
    with pytest.raises(AgentError) as e:
        call(sealed, {"case": "upload-abcdef12"})
    assert e.value.code == "refused"
    assert hidden <= {r["id"] for r in call(Server(io.BytesIO(), allow_uploads=True), {"limit": 1000})["runs"]}


def test_cli_and_mcp_reach_runs(made, capsys):
    from chatlmp.agent import cli
    from chatlmp.agent.ops import registry

    assert cli.main(["runs", "list", "--kind", "sweep"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert [r["id"] for r in out["runs"]] == [made["sweep"]]
    assert cli.main(["runs", "show", made["n1"], "--limit", "2"]) == 0
    assert len(json.loads(capsys.readouterr().out)["n1"]["worst"]) == 2
    assert cli.main(["runs", "open", made["sweep"], "--scenario", "1"]) == 0
    assert json.loads(capsys.readouterr().out)["scenario"] == 1
    assert cli.main(["runs", "show", "nope-000000000000"]) == 3
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "not_found"
    tools = {op.tool_name for op in registry().values() if op.mcp}
    assert {"runs_list", "runs_show", "runs_open"} <= tools


def test_the_connect_line_runs_an_installed_tool_not_a_package_folder(env, monkeypatch, tmp_path):
    """Installed as a package (no source checkout around it), GET /api/agent gave `uv run --directory
    <env>/lib/python3.13 chatlmp mcp`: uv then looked upward from site-packages for a project and re-synced whichever
    it found. Installed, the line runs the install's own command; the guide and doctor give the same one."""
    import subprocess

    from fastapi.testclient import TestClient

    from chatlmp import config
    from chatlmp.agent.commands import discovery
    from chatlmp.api.app import app

    monkeypatch.setattr(config, "REPO", tmp_path / "lib" / "python3.13")  # an installed package's parent
    run = discovery.launch()
    assert run[0] != "uv" and "--directory" not in run, run
    with TestClient(app, base_url="http://127.0.0.1") as c:
        a = c.get("/api/agent").json()
    assert a["mcp_add"] == f"claude mcp add chatlmp -- {shlex.join([*run, 'mcp'])}" and "python3.13" not in a["mcp_add"]
    assert a["mcp_json"]["mcpServers"]["chatlmp"] == {"command": run[0], "args": [*run[1:], "mcp"]}
    assert a["cli"] == shlex.join(run) and discovery._launch() == shlex.join([*run, "mcp"])
    r = subprocess.run([*run, "version"], env=env, capture_output=True, text=True, timeout=300)
    assert r.returncode == 0 and json.loads(r.stdout)["cli"] == "chatlmp", r.stderr[-2000:]


def test_api(made, ieee118):
    from fastapi.testclient import TestClient

    from chatlmp.api.app import app

    with TestClient(app, base_url="http://127.0.0.1") as c:
        r = c.get("/api/runs", params={"kind": "sweep,n1"})
        assert r.status_code == 200
        assert {x["kind"] for x in r.json()["runs"]} == {"sweep", "n1"}
        assert c.get("/api/runs", params={"kind": "bogus"}).status_code == 400
        d = c.get(f"/api/runs/{made['sweep']}", params={"limit": 3}).json()
        assert d["sweep"]["chart"]["by"] and len(d["sweep"]["scenarios"]) == 3
        assert c.get("/api/runs/nope-000000000000").status_code == 404
        o = c.post(f"/api/runs/{made['sweep']}/open", json={"scenario": 2}).json()
        s = c.post("/api/sessions", json={"snapshot": o["snapshot"]})  # the UI's ?snapshot= path opens it
        assert s.status_code == 200 and len(s.json()["history"]["undo"]) == 2
        a = c.get("/api/agent").json()
        assert a["mcp_add"].startswith("claude mcp add chatlmp -- uv run --directory ") and a["mcp_add"].endswith(" chatlmp mcp")
        assert a["mcp_json"]["mcpServers"]["chatlmp"]["args"][-2:] == ["chatlmp", "mcp"]
