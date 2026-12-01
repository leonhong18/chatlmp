"""`compare`: deltas between two states agree with solving each, the patch round-trips to the same snapshot id, and
runs (a job, a sweep scenario) stand for their network and options. See docs/compare.md."""
import json
from pathlib import Path

import numpy as np
import pytest
from jsonschema import Draft202012Validator

from chatlmp import brand
from chatlmp.agent.cli import main
from chatlmp.agent.commands.compare import CompareOut, delta_frame, movers, switched
from chatlmp.agent.frame import Frame
from chatlmp.agent.ops import get, run_op
from chatlmp.agent.target import resolve, session_for

WEST = "load_scale area=5 factor=1.1"
CORRIDOR = "branch_rating branch=2947 mva=400"


def cli(capsys, *args) -> tuple[int, dict]:
    code = main(list(args))
    out = capsys.readouterr().out
    assert "NaN" not in out and "Infinity" not in out
    doc = json.loads(out)
    if doc.get("command") == "compare":
        Draft202012Validator(get("compare").output_schema()).validate(doc)  # the contract (test_agent_contract.py)
    return code, doc


def snap(capsys, *args) -> str:
    code, out = cli(capsys, "snapshot", "create", *args)
    assert code == 0, out
    return out["snapshot"]


@pytest.fixture(scope="module")
def states(texas):
    """Snapshot A (West +10%) and B (A, then the Houston corridor at 400 MVA): B extends A."""
    import contextlib
    import io

    def make(*args):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            assert main(["snapshot", "create", *args]) == 0
        return json.loads(buf.getvalue())["snapshot"]

    a = make("--case", "texas2k", "--edit", WEST, "--label", "west +10%")
    return a, make("--snapshot", a, "--edit", CORRIDOR)


def test_deltas_match_each_solve(capsys, states):
    a, b = states
    code, out = cli(capsys, "compare", "--base", a, "--other", b, "--command", "opf", "--limit", "5", "--full")
    assert code == 0, out
    CompareOut.model_validate(out)
    oa, ob = run_op("opf", {"snapshot": a, "full": True}), run_op("opf", {"snapshot": b, "full": True})
    lam = out["summary"]["lambda"]
    assert (lam["base"], lam["other"]) == (oa["lambda"], ob["lambda"])
    assert lam["delta"] == pytest.approx(ob["lambda"] - oa["lambda"], abs=1e-9)
    assert out["summary"]["summary.binding"] == {"base": 1, "other": 2, "delta": 1}
    # every element: base and other are the two solves, delta their difference
    for table, col in (("branch", "p"), ("bus", "lmp"), ("gen", "p")):
        t = out["tables"][table]
        assert t[f"{col}_base"] == oa["tables"][table][col]
        assert t[f"{col}_other"] == ob["tables"][table][col]
    t = out["tables"]["branch"]
    k = t["branch"].index(2947)
    assert (t["rating_base"][k], t["rating_other"][k]) == (oa["tables"]["branch"]["rating"][k], 400.0)
    assert out["changed"]["branch"]["rating"] == 1 and out["changed"]["branch"]["on"] == 0
    # movers: ranked by |delta|, with base + delta = other as shown
    for sel, rows in out["movers"].items():
        assert rows and len(rows) <= 5, sel
        mags = [abs(r["delta"]) for r in rows]
        assert mags == sorted(mags, reverse=True) and min(mags) > 0
        for r in rows:
            assert r["other"] == pytest.approx(r["base"] + r["delta"], abs=1e-6)
    assert any(r["branch"] == 2947 and r["other"] == -400.0 for r in out["movers"]["branch.p"])
    assert {r["branch"] for r in out["movers"]["branch.mu"]} >= {2947}
    assert out["base"]["kind"] == out["other"]["kind"] == "snapshot" and out["base"]["label"] == "west +10%"
    assert out["provenance"]["case"]["id"] == "texas2k"
    assert out["provenance"]["base"]["run"] == oa["provenance"]["run"]  # the same solve, so the same run hash


def test_patch_round_trip(capsys, tmp_path, states):
    """snapshot → patch → apply → the identical snapshot id, both when other extends base and when it does not."""
    a, b = states
    p = tmp_path / "patch.json"
    code, out = cli(capsys, "compare", "--base", a, "--other", b, "--patch-out", str(p))
    assert code == 0, out
    assert out["patch"]["exact"] and out["patch"]["apply_to"] == a and len(out["patch"]["edits"]) == 1
    assert out["patch"]["file"] == str(p.resolve())
    doc = json.loads(p.read_text())
    assert (doc["format"], doc["from"], doc["to"]) == ("edit-patch", a, b)
    assert snap(capsys, "--snapshot", a, "--edits-file", str(p)) == b
    # the same patch on another state is refused, and says where it applies
    code, err = cli(capsys, "snapshot", "create", "--case", "texas2k", "--edits-file", str(p))
    assert code == 2 and err["error"]["code"] == "invalid_input" and f"--snapshot {a}" in err["error"]["fix"]
    code, err = cli(capsys, "dc", "--snapshot", a, "--edit", WEST, "--edits-file", str(p))
    assert code == 2, err
    # reversed: other (a) does not extend base (b), so the patch is a's whole list on the bare case
    q = tmp_path / "back.json"
    code, out = cli(capsys, "compare", "--base", b, "--other", a, "--patch-out", str(q))
    assert code == 0 and not out["patch"]["exact"] and out["notes"]
    assert out["patch"]["apply"].startswith(f"{brand.COMMAND} snapshot create --case texas2k --edits-file")
    assert snap(capsys, "--case", "texas2k", "--edits-file", str(q)) == a
    # a patch missing a field is refused as a patch, not as a lookup
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({k: v for k, v in doc.items() if k != "exact"}))
    code, err = cli(capsys, "dc", "--case", "texas2k", "--edits-file", str(bad))
    assert code == 2 and err["error"]["code"] == "invalid_input" and "patch" in err["error"]["message"]
    # a plain JSON list of edits is the same as giving them inline
    e = tmp_path / "edits.json"
    e.write_text(json.dumps([WEST, {"op": "branch_status", "branch": 1834, "on": False}]))
    assert snap(capsys, "--case", "texas2k", "--edits-file", str(e)) == \
        snap(capsys, "--case", "texas2k", "--edit", WEST, "--edit", "branch_status branch=1834 on=false")
    # anything else is refused by line or position, never quoted (MCP agents name the file)
    secret = tmp_path / "secret.json"
    for text in ('[{"token": "s3cr3t"}]', '["s3cr3t key=value"]', '["gen_p s3cr3t"]', '[{"op": "gen_p", "gen": "s3cr3t"}]',
                 "- s3cr3t\n"):
        secret.write_text(text)
        code, err = cli(capsys, "dc", "--case", "texas2k", "--edits-file", str(secret))
        assert code == 2 and "s3cr3t" not in json.dumps(err), err
    assert "item 1" in err["error"]["message"] or "line 1" in err["error"]["message"]
    # an existing file that is not a patch is never overwritten
    keep = tmp_path / "keep.txt"
    keep.write_text("mine")
    code, err = cli(capsys, "compare", "--base", a, "--other", b, "--patch-out", str(keep))
    assert code == 8 and err["error"]["code"] == "refused" and keep.read_text() == "mine"


def test_edits_file_is_folded_into_the_job(capsys, tmp_path, states):
    """A detached job stores the file's edits, not its path (the runner starts in another directory)."""
    from chatlmp.agent import store

    a, b = states
    p = tmp_path / "patch.json"
    assert cli(capsys, "compare", "--base", a, "--other", b, "--patch-out", str(p))[0] == 0
    code, h = cli(capsys, "n1", "--snapshot", a, "--edits-file", str(p), "--ac-top-k", "0", "--detach")
    assert code == 0, h
    jid = h["job"]["id"] if isinstance(h["job"], dict) else h["job"]  # a result when the same job already ran
    doc = json.loads((store.find_run(jid) / "job.json").read_text())
    from chatlmp.agent.target import Resolved

    assert "edits_file" not in doc["inputs"] and Resolved(**doc["target"]).snapshot_id == b


def test_edits_file_in_a_sweep_or_tune_spec(capsys, tmp_path, monkeypatch, states):
    """A spec's `inputs.edits_file` is read when the spec is loaded, into its edits after the spec's own: the detached
    runner (started in its run directory) needs no file, and a changed file is a new run."""
    from chatlmp.agent import store, sweep, tune

    a, b = states
    monkeypatch.chdir(tmp_path)
    Path("extra.json").write_text(json.dumps([CORRIDOR]))
    corridor = {"op": "branch_rating", "branch": 2947, "mva": 400}
    sw = {"name": "f1", "case": "texas2k", "command": "dc", "edits": ["load_scale area=5 factor=$f"],
          "inputs": {"edits_file": "extra.json"}, "parameters": {"f": {"values": [1.0, 1.1]}},
          "metrics": ["summary.max_loading"]}
    Path("s.json").write_text(json.dumps(sw))
    spec = sweep.load_spec("s.json")
    assert "edits_file" not in spec["inputs"] and spec["edits"][-1] == corridor
    code, h = cli(capsys, "sweep", "run", "s.json", "--detach")
    assert code == 0, h
    assert cli(capsys, "jobs", "wait", h["job"])[1]["state"] == "done"
    code, res = cli(capsys, "compare", "--base", f"{h['job']}/0", "--other", f"{h['job']}/1")
    assert code == 0 and res["base"]["edits"] == 2, res
    Path("extra.json").write_text(json.dumps([CORRIDOR.replace("400", "500")]))  # a changed file is another sweep
    code, h2 = cli(capsys, "sweep", "run", "s.json", "--detach")
    assert code == 0 and h2["job"] != h["job"]
    cli(capsys, "jobs", "cancel", h2["job"])
    # a tune (the first-overload root): its stored spec holds the edits, and the detached runner finishes
    Path("extra.json").write_text(json.dumps([CORRIDOR]))
    tu = {"name": "f1-tune", "case": "texas2k", "command": "dc", "inputs": {"edits_file": "extra.json"},
          "edits": [{"op": "transfer", "source": {"kind": "area", "id": 7}, "sink": {"kind": "area", "id": 8},
                     "mw": "$mw"}],
          "parameters": {"mw": {"bounds": [0, 5000]}},
          "objective": {"root": {"metric": "branch.loading[2947]", "target": 100}}}
    Path("t.json").write_text(json.dumps(tu))
    assert tune.load_spec("t.json").edits[-1] == CORRIDOR  # a tune keeps edits as written
    code, h = cli(capsys, "tune", "run", "t.json", "--detach")
    assert code == 0, h
    assert cli(capsys, "jobs", "wait", h["job"])[1]["state"] == "done"
    doc = json.loads((store.find_run(h["job"]) / "job.json").read_text())
    assert "edits_file" not in doc["inputs"]["spec"]["inputs"] and doc["inputs"]["spec"]["edits"][-1] == CORRIDOR
    # a patch in a spec applies only to its state, which the spec's own parameter edits would vary
    assert cli(capsys, "compare", "--base", a, "--other", b, "--patch-out", "p.json")[0] == 0
    one = {**sw, "case": None, "snapshot": a, "edits": [], "inputs": {"edits_file": "p.json", "limit": "$f"},
           "parameters": {"f": {"values": [3, 4]}}}
    assert sweep.load_spec(one)["edits"] == json.loads(Path("p.json").read_text())["edits"]
    from chatlmp.agent.errors import AgentError

    with pytest.raises(AgentError, match="applies to one state"):
        sweep.load_spec({**one, "edits": ["load_scale area=5 factor=$f"], "inputs": {"edits_file": "p.json"}})


def test_default_base_and_same_state(capsys, states):
    a, _ = states
    code, out = cli(capsys, "compare", "--other", a, "--limit", "3")
    assert code == 0 and out["solve"] == "dc" and out["base"]["kind"] == "case" and out["base"]["edits"] == 0
    assert out["summary"]["summary.load_mw"]["delta"] > 0
    assert set(out["summary"]["summary.max_loading_branch"]) == {"base", "other"}  # an element id: no delta
    assert out["patch"]["exact"] and out["patch"]["edits"][0]["op"] == "load_scale"
    code, out = cli(capsys, "compare", "--base", a, "--other", a)
    assert code == 0 and out["movers"] == {} and out["switched"] == {} and out["patch"]["edits"] == []
    assert all(v.get("delta") in (0, 0.0, None) for v in out["summary"].values())


def test_switched_elements(capsys, ieee118):
    s = snap(capsys, "--case", "ieee118", "--edit", "branch_status branch=7 on=false")
    code, out = cli(capsys, "compare", "--base", "ieee118", "--other", s, "--command", "ac", "--limit", "5")
    assert code == 0 and out["converged"] is True
    (row,) = out["switched"]["branch.on"]
    assert (row["branch"], row["base"], row["other"]) == (7, True, False) and row["label"]
    assert "bus.vm" in out["movers"] and "branch.loading" not in out["movers"]  # IEEE 118 is unrated
    code, out = cli(capsys, "compare", "--base", "ieee118", "--other", s, "--command", "opf")  # NaN loadings: null
    assert code == 0 and "summary.max_loading" not in out["summary"] and out["summary"]["lambda"]


def test_runs_stand_for_their_state_and_options(capsys, tmp_path, states):
    a, b = states
    code, job = cli(capsys, "scopf", "--snapshot", a, "--monitor-min-kv", "345", "--limit", "1")
    assert code == 0, job
    code, out = cli(capsys, "compare", "--base", job["job"]["id"], "--other", b, "--limit", "3")
    assert code == 0, out
    assert out["solve"] == "scopf" and out["base"]["kind"] == "run" and out["base"]["snapshot"] == a
    assert out["base"]["options"] == out["other"]["options"] == {"monitor_min_kv": 345.0}
    assert out["summary"]["lambda"]["base"] == job["lambda"]
    assert out["provenance"]["base"]["run"] == job["provenance"]["run"]  # the job's own solve (and cache entry)
    pairs = out["movers"]["pair.shadow_price"]
    assert pairs and {r["in"] for r in pairs} <= {"both", "base", "other"}
    # a sweep scenario: <run>/<n>, solved with the sweep's command
    spec = tmp_path / "s.yaml"
    spec.write_text("name: t\ncase: texas2k\ncommand: dc\nedits:\n  - {op: load_scale, area: 5, factor: $f}\n"
                    "parameters:\n  f: {values: [1.0, 1.2]}\nmetrics: [summary.max_loading]\n")
    code, sw = cli(capsys, "sweep", "run", str(spec))
    assert code == 0, sw
    rid = sw["job"]["id"]
    code, out = cli(capsys, "compare", "--base", f"{rid}/0", "--other", f"{rid}/1")
    assert code == 0 and out["solve"] == "dc" and out["base"]["kind"] == "scenario"
    assert out["summary"]["summary.load_mw"]["delta"] > 0
    # solved as the sweep solved them (sweeps use the kernels), so both are the sweep's own cache entries
    assert out["base"]["options"] == out["other"]["options"] == {"engine": "kernel"} and out["provenance"]["cached"]
    assert out["provenance"]["base"]["engine"]["name"] == "kernel"
    code, err = cli(capsys, "compare", "--base", rid, "--other", f"{rid}/1")
    assert code == 2 and f"{rid}/<n>" in err["error"]["message"]
    code, err = cli(capsys, "compare", "--base", job["job"]["id"], "--other", f"{rid}/1")
    assert code == 2 and "--command" in err["error"]["fix"]  # scopf run vs dc scenario: say which solve


def test_diverged_side(capsys, texas):
    s = snap(capsys, "--case", "texas2k", "--edit", "renewables fraction=0.99")
    code, out = cli(capsys, "compare", "--other", s, "--command", "ac")
    assert code == 5 and out["converged"] is False and out["other"]["converged"] is False
    assert out["error"]["code"] == "solve_failed"  # beside the result, as for `ac`
    assert out["hint"].startswith("other's AC solve") and out["movers"] == {}
    assert "vm" not in out["changed"]["bus"]  # no flows on one side is not a change


@pytest.mark.parametrize("args,code,kind", [
    (["--other", "no-such-thing"], 3, "not_found"),
    (["--base", "ieee118", "--other", "texas2k"], 2, "invalid_input"),
    (["--other", "texas2k", "--command", "n1"], 2, "invalid_input"),
    (["--other", "texas2k", "--options", '{"edits": []}'], 2, "invalid_input"),
    (["--base", "texas2k"], 2, "invalid_input"),
])
def test_errors(capsys, texas, ieee118, args, code, kind):
    c, out = cli(capsys, "compare", *args)
    assert (c, out["error"]["code"]) == (code, kind) and out["error"].get("fix")


def test_delta_frame_matches_elements_by_key():
    """Engine-agnostic: rows are matched on the table's key, so named components that one state adds or removes
    (PyPSA's add/remove) are kept and marked, and nothing is compared by position."""
    def frame(names, p, on):
        return Frame({"summary": {"gen_mw": float(sum(p))}, "_digits": {"p": 1}},
                     {"gen": {"gen": np.array(names), "bus": np.array([1] * len(names)),
                              "fuel": np.array(["gas"] * len(names)), "on": np.array(on), "p": np.array(p, dtype=float)}})

    fb = frame(["G1", "G2", "G3"], [100.0, 50.0, 20.0], [True, True, True])
    fo = frame(["G3", "G1", "G4"], [25.0, 100.0, 40.0], [True, False, True])
    d = delta_frame(fb, fo)
    g = d.tables["gen"]
    assert g["gen"].tolist() == ["G3", "G1", "G4", "G2"] and g["in"].tolist() == ["both", "both", "other", "base"]
    assert g["p_delta"][0] == 5.0 and np.isnan(g["p_delta"][2]) and np.isnan(g["p_other"][3])
    assert d.scalars["changed"]["gen"] == {"added": 1, "removed": 1, "on": 1, "p": 1}
    assert d.scalars["summary"]["summary.gen_mw"] == {"base": 170.0, "other": 165.0, "delta": -5.0}
    rows = movers(d, 10)["gen.p"]
    assert [(r["gen"], r["in"], r["delta"]) for r in rows] == [("G3", "both", 5.0)]
    assert [r["gen"] for r in switched(d, 10)["gen.on"]] == ["G1"]  # G4 was added, not switched


# ---- states whose edits add or remove elements (docs/flexibility.md): branches and units matched by name (`key`) ----
def _by(t: dict, key: str) -> dict:
    """A --full delta table as {element: {column: value}}."""
    return {k: {c: v[i] for c, v in t.items()} for i, k in enumerate(t[key])}


def test_a_removed_branch_differs_alone(capsys, texas):
    """A removal moves the positions after it: matched by name, removing a branch gives exactly the deltas of opening
    it, with the branch itself in base only and labelled as it was."""
    names = session_for(resolve({"case": "texas2k"})).view.branch_names
    opened = snap(capsys, "--case", "texas2k", "--edit", "branch_status branch=2947 on=false")
    removed = snap(capsys, "--case", "texas2k", "--edit", "remove branch=2947")
    _, o = cli(capsys, "compare", "--other", opened, "--full")
    code, r = cli(capsys, "compare", "--other", removed, "--full")
    assert code == 0, r
    tr, to, gone = _by(r["tables"]["branch"], "key"), _by(o["tables"]["branch"], "key"), str(names[2947])
    assert tr[gone]["in"] == "base" and tr[gone]["p_other"] is None and tr[gone]["label"] == to[gone]["label"]
    assert tr[gone]["branch"] == to[gone]["branch"] == 2947  # one identity in both states: the case row and the name
    assert len(tr) == len(to) and all(row["in"] == "both" for k, row in tr.items() if k != gone)
    for k, row in to.items():
        if k != gone:
            assert (tr[k]["branch"], tr[k]["p_delta"]) == (row["branch"], row["p_delta"]), k
    cr, co = r["changed"]["branch"], o["changed"]["branch"]
    assert cr["removed"] == 1 and "added" not in cr and cr["on"] == 0 and cr["p"] == co["p"] - 1
    assert r["changed"]["gen"] == o["changed"]["gen"] and r["switched"] == {}
    moved = [(m["branch"], m["key"], m["label"], m["delta"]) for m in o["movers"]["branch.p"] if m["branch"] != 2947]
    assert [(m["branch"], m["key"], m["label"], m["delta"]) for m in r["movers"]["branch.p"]][: len(moved)] == moved


def test_an_added_unit_shows_on_the_edited_side_only(capsys, texas):
    added = snap(capsys, "--case", "texas2k", "--edit", "add_gen name=new-unit bus=1858 pmax=100")
    code, out = cli(capsys, "compare", "--other", added, "--full")
    assert code == 0, out
    g = _by(out["tables"]["gen"], "key")
    assert g["new-unit"]["in"] == "other" and g["new-unit"]["pmax_other"] == 100.0 and g["new-unit"]["pmax_base"] is None
    assert g["new-unit"]["gen"] is None  # an added unit has no case row; the case's own keep theirs
    assert sorted(row["gen"] for k, row in g.items() if k != "new-unit") == list(range(len(g) - 1))
    assert all(row["in"] == "both" for k, row in g.items() if k != "new-unit")
    assert {k: v for k, v in out["changed"]["gen"].items() if v} == {"added": 1}  # it runs at p = pmin = 0
    assert not any(out["changed"]["branch"].values()) and not any(out["changed"]["bus"].values())
    assert "in" not in out["tables"]["branch"] and out["movers"] == {} and out["switched"] == {}


def test_both_sides_restructured_differently(capsys, texas):
    """Each side removes its own branch and adds its own unit: each element is on the side that has it, and every
    other branch moves as when the two branches are opened instead."""
    names = session_for(resolve({"case": "texas2k"})).view.branch_names
    k1, k2 = 2947, 1834
    base = snap(capsys, "--case", "texas2k", "--edit", f"remove branch={k1}",
                "--edit", "add_gen name=g-base bus=1858 pmax=100")
    other = snap(capsys, "--case", "texas2k", "--edit", f"remove branch={k2}",
                 "--edit", "add_gen name=g-other bus=1855 pmax=100")
    base_o = snap(capsys, "--case", "texas2k", "--edit", f"branch_status branch={k1} on=false")
    other_o = snap(capsys, "--case", "texas2k", "--edit", f"branch_status branch={k2} on=false")
    code, r = cli(capsys, "compare", "--base", base, "--other", other, "--full")
    assert code == 0, r
    _, o = cli(capsys, "compare", "--base", base_o, "--other", other_o, "--full")
    tr, to = _by(r["tables"]["branch"], "key"), _by(o["tables"]["branch"], "key")
    a, b = str(names[k1]), str(names[k2])
    assert (tr[a]["in"], tr[b]["in"]) == ("other", "base") and (tr[a]["branch"], tr[b]["branch"]) == (k1, k2)
    assert (tr[a]["p_other"], tr[b]["p_base"]) == (to[a]["p_other"], to[b]["p_base"])
    for k, row in to.items():
        if k not in (a, b):
            assert tr[k]["in"] == "both" and tr[k]["p_delta"] == row["p_delta"], k
    g = _by(r["tables"]["gen"], "key")
    assert (g["g-base"]["in"], g["g-other"]["in"]) == ("base", "other")
    assert r["changed"]["branch"]["added"] == r["changed"]["branch"]["removed"] == 1
    assert r["changed"]["gen"]["added"] == r["changed"]["gen"]["removed"] == 1
    assert r["switched"] == {} and {s["branch"] for s in o["switched"]["branch.on"]} == {k1, k2}
    assert not r["patch"]["exact"]  # other does not extend base
    ids = r["summary"]["summary.max_loading_key"]
    assert isinstance(ids["base"], str) and isinstance(ids["other"], str) and {ids["base"], ids["other"]} <= set(tr)
    rows = r["summary"]["summary.max_loading_branch"]
    assert (rows["base"], rows["other"]) == (tr[ids["base"]]["branch"], tr[ids["other"]]["branch"])


def test_element_ids_are_names_after_a_removal(capsys, tmp_path, texas):
    """Two sweep scenarios that remove different branches: the most loaded branch is one branch, at position 2631 in
    one state and 2630 in the other (removing row 1834 moves every later position); the summary gives it as one case
    row and one name in both."""
    spec = tmp_path / "s.yaml"
    spec.write_text("name: t\ncase: texas2k\ncommand: dc\nedits:\n  - {op: remove, branch: $b}\n"
                    "parameters:\n  b: {values: [2947, 1834]}\nmetrics: [summary.max_loading]\n")
    code, sw = cli(capsys, "sweep", "run", str(spec))
    assert code == 0, sw
    rid = sw["job"]["id"]
    code, out = cli(capsys, "compare", "--base", f"{rid}/0", "--other", f"{rid}/1", "--full")
    assert code == 0, out
    assert out["summary"]["summary.max_loading_branch"] == {"base": 2631, "other": 2631}
    assert out["summary"]["summary.max_loading_key"] == {"base": "1688-1799-1", "other": "1688-1799-1"}
    assert "1688-1799-1" in out["tables"]["branch"]["key"]


def test_deterministic_and_sealed_over_mcp(capsys, states):
    from chatlmp.agent.errors import AgentError
    from chatlmp.agent.mcp import redact

    a, b = states
    runs = [cli(capsys, "compare", "--base", a, "--other", b, "--command", "opf")[1] for _ in range(2)]
    for r in runs:
        r["provenance"].pop("created"), r["provenance"].pop("cached")
    assert runs[0] == runs[1]
    out = runs[0]
    out["provenance"]["case"]["id"] = "upload-0123456789ab"  # what an uploaded model's result carries
    with pytest.raises(AgentError) as e:
        redact("compare", out)
    assert e.value.code == "refused"
    # and the seal refuses an upload's state before solving anything
    from chatlmp.agent.mcp import sealed

    assert sealed({"base": a, "other": "upload-0123456789ab"}) and sealed({"base": "upload-0123456789ab", "other": b})
    assert sealed({"base": a, "other": b}) is None


def test_mcp_tool():
    from chatlmp.agent.mcp import tool_def
    from chatlmp.agent.ops import get, registry

    t = tool_def(get("compare"))
    assert t["name"] == "compare" and t["inputSchema"]["required"] == ["other"]
    assert {"base", "other", "command", "options", "patch_out"} <= set(t["inputSchema"]["properties"])
    assert "edits_file" in tool_def(get("dc"))["inputSchema"]["properties"]
    assert "compare" in registry()
    assert Path(__file__).parents[1].joinpath("docs", "compare.md").is_file()


def test_scopf_pairs_are_keyed_by_component_names_not_labels(ieee118):
    """Twin circuits share a label ("A 345 – B 345 #1") and their contingencies' names with it: keyed by labels,
    "A after losing B" and "B after losing A" were one pair, and one of them was dropped."""
    import numpy as np

    from chatlmp.agent.commands.compare import _by_name, _pairs
    from chatlmp.agent.frame import Frame
    from chatlmp.agent.target import resolve

    pair = {"element": np.array(["A 345 – B 345 #1", "A 345 – B 345 #1"]), "branch": np.array([28, 29]),
            "key": np.array(["5535-5586-1", "5535-5586-1/2"]),
            "contingency": np.array(["A 345 – B 345 #1", "A 345 – B 345 #1"]), "contingency_id": np.array([4, 3]),
            "outaged": np.array(["5535-5586-1/2", "5535-5586-1"]), "tripped": np.array(["", ""]),
            "shadow_price": np.array([3.0, 4.0])}
    keyed = _by_name(Frame({}, {"pair": pair}), resolve({"case": "ieee118"})).tables["pair"]["pair"]
    assert len(set(keyed.tolist())) == 2
    assert len(set(_pairs(dict(pair))["pair"].tolist())) == 2  # the positional fallback too


def test_the_scopf_pair_table_names_the_outaged_elements(capsys, ieee118):
    code, out = cli(capsys, "scopf", "--case", "ieee118", "--edit", "branch_rating branch=6 mva=200", "--full",
                    "--limit", "3")
    assert code == 0, out
    pair = out["tables"]["pair"]
    assert "outaged" in pair and "tripped" in pair
    k = [i for i, c in enumerate(pair["contingency_id"]) if c >= 0]
    assert all(pair["outaged"][i] for i in k)  # a branch contingency names its branch
