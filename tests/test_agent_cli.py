"""The chatlmp CLI: golden results on the IEEE cases and Texas2k, exit codes, the cache, snapshots and edits.

Golden files live in tests/fixtures/agent/. They hold the stable part of each result (no timings, no provenance
times); regenerate them after an intended engine change with CHATLMP_UPDATE_GOLDEN=1.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from chatlmp import brand
from chatlmp.agent.cli import main
from chatlmp.agent.hashing import SCHEMA_VERSION
from chatlmp.agent.ops import run_op

GOLDEN = Path(__file__).parent / "fixtures" / "agent"
UPDATE = os.environ.get("CHATLMP_UPDATE_GOLDEN") == "1"
VOLATILE = {"solve_ms", "factor_ms", "timings", "ms", "provenance", "elapsed_s", "build_ms", "post_ms", "total_ms",
            "job", "warm_start"}
# Which engine solved: the golden files hold the kernel's results, and a run on another engine (CHATLMP_ENGINE=
# pypsa) must give the same numbers, so these say who solved and how, and are compared only between runs
# of one engine (tests/test_pypsa_exact.py holds the engines together at tighter tolerances).
ENGINE_FIELDS = {"engine", "backend", "iterations"}
# The platform the golden files are written on. Elsewhere (CI's Linux runner) BLAS and libm differ in the last bits,
# so, as with another engine, a value on a rounding boundary may show its neighbour.
GOLDEN_PLATFORM = "darwin"


def cli(capsys, *args) -> tuple[int, dict]:
    code = main(list(args))
    out = capsys.readouterr().out
    return code, json.loads(out)


def stable(x):
    if isinstance(x, dict):
        return {k: stable(v) for k, v in x.items() if k not in VOLATILE}
    if isinstance(x, list):
        return [stable(v) for v in x]
    return x


def _shown_unit(x: float) -> float:
    """One unit in the last decimal place a rounded output shows (0.1 for 3.8), 0 where the repr has an exponent."""
    r = repr(float(x))
    return 0.0 if "e" in r or "." not in r else 10.0 ** -len(r.split(".")[1])


def assert_close(a, b, path="$", shown=False):
    """`shown`: the run is another engine's, or another platform's, so a value on a rounding boundary of the output's
    precision (3.75 MW shown to 0.1) may round to the neighbouring shown value; the engines' own agreement is
    tests/test_pypsa_exact.py's."""
    if isinstance(b, dict):
        assert isinstance(a, dict) and set(a) == set(b), f"{path}: keys {sorted(set(a) ^ set(b))}"
        for k in b:
            assert_close(a[k], b[k], f"{path}.{k}", shown)
    elif isinstance(b, list):
        assert isinstance(a, list) and len(a) == len(b), f"{path}: length {len(a)} != {len(b)}"
        for i, (x, y) in enumerate(zip(a, b)):
            assert_close(x, y, f"{path}[{i}]", shown)
    elif isinstance(b, float) and isinstance(a, (int, float)):
        tol = max(1e-6, 1.000001 * _shown_unit(b)) if shown else 1e-6
        assert np.isclose(a, b, rtol=1e-6, atol=tol), f"{path}: {a} != {b}"
    else:
        assert a == b, f"{path}: {a!r} != {b!r}"


GOLDEN_CASES = {
    "ieee118-dc": ["dc", "--case", "ieee118", "--limit", "5"],
    "ieee118-ac": ["ac", "--case", "ieee118", "--limit", "5"],
    "ieee118-ac-edited": ["ac", "--case", "ieee118", "--limit", "5", "--edit", "branch_status branch=7 on=false",
                          "--edit", "load_scale area=1 factor=1.05"],
    "ieee118-ptdf": ["ptdf", "--case", "ieee118", "--source", "bus:10", "--sink", "bus:80", "--limit", "5"],
    "ieee118-lodf": ["lodf", "--case", "ieee118", "--outage", "8-30-1", "--limit", "5"],
    "ieee300-ac": ["ac", "--case", "ieee300", "--limit", "5"],
    "texas2k-dc": ["dc", "--case", "texas2k", "--limit", "5"],
    "texas2k-ac": ["ac", "--case", "texas2k", "--limit", "5"],
    "texas2k-opf": ["opf", "--case", "texas2k", "--limit", "5"],
    "texas2k-opf-windy": ["opf", "--case", "texas2k", "--limit", "5", "--edit", "renewables fraction=0.95"],
    "texas2k-otdf": ["otdf", "--case", "texas2k", "--source", "area:7", "--sink", "area:4", "--outage", "1834",
                     "--limit", "5"],
}


@pytest.mark.parametrize("name", sorted(GOLDEN_CASES))
def test_golden(name, capsys, texas, ieee118, ieee300):
    code, out = cli(capsys, *GOLDEN_CASES[name])
    assert code == 0, out
    assert out["command"] == GOLDEN_CASES[name][0] and out["schema_version"] == SCHEMA_VERSION
    prov = out["provenance"]
    assert prov["tool"]["name"] == brand.COMMAND and prov["case"]["fingerprint"] and prov["topology"]
    path = GOLDEN / f"{name}.json"
    got = stable(out)
    if UPDATE:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(got, indent=1, sort_keys=True) + "\n")
    # a missing golden fails: written here and skipped, it would pass a fresh checkout, or CI, having checked nothing
    assert path.exists(), f"no golden file {path.name}: write it on purpose with CHATLMP_UPDATE_GOLDEN=1"
    want = json.loads(path.read_text())
    other = got.get("summary", {}).get("engine") != want.get("summary", {}).get("engine")
    # on the default engines (no CHATLMP_ENGINE) the golden file's engine, the kernel, is the one that solved
    assert not other or os.environ.get("CHATLMP_ENGINE"), (got["summary"].get("engine"), "solved by default")
    if other:
        for d in (got, want):
            d["summary"] = {k: v for k, v in d["summary"].items() if k not in ENGINE_FIELDS}
    assert_close(got, want, shown=other or sys.platform != GOLDEN_PLATFORM)


def test_n1_texas2k_matches_the_ui(capsys, texas):
    """The CLI's N-1 is the UI's: full AC over every outage, the README's counts."""
    code, out = cli(capsys, "n1", "--case", "texas2k", "--limit", "3")
    assert code == 0
    assert out["mode"] == "full" and out["screened"] == out["ac_confirmed"] == 3043
    assert out["with_violations"] == 149 and out["diverged"] == 12
    assert len(out["worst"]) == 3 and out["job"]["state"] == "done"


def test_cache_and_run_hash(capsys, ieee118):
    _, a = cli(capsys, "dc", "--case", "ieee118", "--edit", "gen_p gen=3 mw=50")
    _, b = cli(capsys, "dc", "--case", "ieee118", "--edit", '{"op": "gen_p", "gen": 3, "mw": 50}', "--limit", "2")
    assert b["provenance"]["cached"] and b["provenance"]["run"] == a["provenance"]["run"]  # presentation is not hashed
    assert b["summary"] == a["summary"]
    _, c = cli(capsys, "dc", "--case", "ieee118", "--edit", "gen_p gen=3 mw=50", "--no-cache")
    assert not c["provenance"]["cached"] and c["summary"]["max_loading"] == a["summary"]["max_loading"]


def test_a_solver_library_upgrade_is_a_new_run(ieee118, monkeypatch):
    """The run hash names the libraries a solve's numbers depend on: after a HiGHS or PyPSA upgrade, a degenerate
    LP may split tied units differently, so the cached answer of the old stack is not served as the new one's."""
    from chatlmp.agent import hashing, ops
    from chatlmp.agent.target import resolve

    op = ops.get("opf")
    inp = ops.validate(op, {"case": "ieee118"})
    before = ops.run_hash(op, inp, resolve(inp))
    monkeypatch.setattr(ops, "library_versions", lambda: {**hashing.library_versions(), "highspy": "99.0"})
    assert ops.run_hash(op, inp, resolve(inp)) != before


def test_snapshot_round_trip(capsys, texas):
    edits = ["--edit", "branch_rating branch=1834 mva=300", "--edit", "load_scale zone=1 factor=1.02"]
    _, snap = cli(capsys, "snapshot", "create", "--case", "texas2k", *edits, "--label", "test")
    _, again = cli(capsys, "snapshot", "create", "--case", "texas2k", *edits)
    assert snap["snapshot"] == again["snapshot"] and snap["ui"].endswith(snap["snapshot"])
    _, via_snap = cli(capsys, "opf", "--snapshot", snap["snapshot"])
    _, via_edits = cli(capsys, "opf", "--case", "texas2k", *edits)
    assert via_snap["summary"] == via_edits["summary"]
    assert via_snap["provenance"]["state"] == snap["snapshot"] == via_edits["provenance"]["state"]
    _, shown = cli(capsys, "snapshot", "show", snap["snapshot"])
    assert shown["case"] == "texas2k" and len(shown["edits"]) == 2


def test_edits_change_the_solve(texas):
    base = run_op("dc", {"case": "texas2k", "limit": 1})
    k = base["top_loaded"][0]["branch"]
    rating = texas.branch[k, 5]
    half = run_op("dc", {"case": "texas2k", "edits": [f"branch_rating branch={k} mva={rating / 2}"], "limit": 1})
    assert half["top_loaded"][0]["branch"] == k
    assert np.isclose(half["top_loaded"][0]["loading"], 2 * base["top_loaded"][0]["loading"], rtol=2e-3)
    full = run_op("dc", {"case": "texas2k", "full": True})["tables"]["branch"]
    line = (np.array(full["kv"]) >= 345) & (texas.branch_kind == "line")
    m = int(np.argmax(np.where(line, np.abs(np.array(full["p"], dtype=float)), 0)))  # meshed, unlike step-ups
    stiff = run_op("dc", {"case": "texas2k", "edits": [f"branch_impedance branch={m} x_scale=0.5"], "full": True})
    loose = run_op("dc", {"case": "texas2k", "edits": [f"branch_impedance branch={m} x_scale=2"], "full": True})
    assert abs(stiff["tables"]["branch"]["p"][m]) > abs(full["p"][m]) > abs(loose["tables"]["branch"]["p"][m])
    t = run_op("dc", {"case": "texas2k", "edits": ["transfer source=area:7 sink=area:4 mw=500"]})
    assert t["summary"]["gen_mw"] == base["summary"]["gen_mw"]  # an injection, not a dispatch change
    zone = run_op("dc", {"case": "texas2k", "edits": ["load_scale zone=1 factor=1.1"]})
    assert zone["summary"]["load_mw"] > base["summary"]["load_mw"]
    # no place given scales every load: on Texas2k, one zone, the same as zone=1; two places are refused
    every = run_op("dc", {"case": "texas2k", "edits": ["load_scale factor=1.1"]})
    assert every["summary"]["load_mw"] == pytest.approx(zone["summary"]["load_mw"], abs=1e-6)
    assert every["summary"]["load_mw"] == pytest.approx(1.1 * base["summary"]["load_mw"], abs=0.1)  # shown to 0.1 MW
    with pytest.raises(Exception, match="at most one of area, zone or bus"):
        run_op("dc", {"case": "texas2k", "edits": ["load_scale area=7 zone=1 factor=1.1"]})


def test_patched_ratings_reach_the_pool(texas):
    """An agent's rating edit must hold in the N-1 worker processes, not only in the parent."""
    edits = ["branch_rating branch=1834 mva=50"]
    par = run_op("n1", {"case": "texas2k", "edits": edits, "ac_top_k": 60, "limit": 60, "no_cache": True})
    from chatlmp.agent.ops import Ctx, evaluate, get, validate

    op = get("n1")
    frame, _ = evaluate(op, validate(op, {"case": "texas2k", "edits": edits, "ac_top_k": 60, "no_cache": True}),
                        Ctx(parallel=False), use_cache=False)
    ser = frame.scalars["worst"]
    assert [w["label"] for w in par["worst"][:20]] == [w["label"] for w in ser[:20]]
    assert [w["ac"]["max_loading"] for w in par["worst"][:20]] == [w["ac"]["max_loading"] for w in ser[:20]]


@pytest.mark.parametrize("args,code,kind", [
    (["dc", "--case", "nope"], 3, "not_found"),
    (["dc", "--case", "ieee118", "--edit", "branch_status branch=9999"], 3, "not_found"),
    (["dc", "--case", "ieee118", "--edit", "teleport bus=1"], 2, "invalid_input"),
    (["dc", "--case", "ieee118", "--limit", "0"], 2, "invalid_input"),
    (["warp"], 2, "usage"),
    (["dc", "--frobnicate"], 2, "usage"),
    (["snapshot", "show", "000000000000"], 3, "not_found"),
    (["jobs", "status", "sw-000000000000"], 3, "not_found"),
])
def test_errors_and_exit_codes(capsys, ieee118, args, code, kind):
    got, out = cli(capsys, *args)
    assert got == code and out["error"]["code"] == kind and out["error"]["message"]
    if kind != "usage":
        assert out["error"].get("fix") or kind == "not_found"


def test_discovery(capsys):
    _, cmds = cli(capsys, "commands")
    names = {c["command"] for c in cmds["commands"]}
    assert {"dc", "ac", "opf", "n1", "ptdf", "lodf", "otdf", "cases list", "snapshot create", "jobs status"} <= names
    _, sch = cli(capsys, "schema", "opf")
    assert sch["input"]["type"] == "object" and "edits" in sch["input"]["properties"]
    assert "binding" in sch["output"]["properties"]
    _, ed = cli(capsys, "edits")
    assert {"branch_rating", "branch_impedance", "constraint_limit", "transfer", "load_scale"} <= {e["op"] for e in ed["edits"]}
    _, v = cli(capsys, "version")
    assert v["cli"] == brand.COMMAND and v["engine"]


def test_a_long_text_does_not_pad_every_line_of_a_table():
    """`commands --format table` was 827 KB with plug-ins: each of its lines was padded to the longest summary (7,147
    characters). A cell is cut at output.CELL characters, said so above the table, and no line ends in padding."""
    from chatlmp.agent.output import CELL, table

    text = table({"commands": [{"command": "a", "summary": "word " * 1500, "plugin": "notes"},
                               {"command": "dc", "summary": "DC power flow", "plugin": "core"}]})
    lines = text.splitlines()
    assert max(len(x) for x in lines) <= CELL + 40, max(len(x) for x in lines)
    assert all(x == x.rstrip() for x in lines)
    assert "the JSON form has them whole" in lines[0] and "…" in text
    assert any(x.startswith("dc ") for x in lines)  # still one row per command


def test_a_diverged_ac_solves_fix_is_worded_from_its_own_request(capsys, ieee118):
    """The error's fix said "relax the edits, start from --flat, or solve dc" to a flat, unedited request; it now gives
    only what that request has not tried (`diagnostics.try`, which the hint words too), says when the mismatch grew
    while the iteration limit ran out, and quotes what the case itself says about AC."""
    from types import SimpleNamespace

    from chatlmp import brand
    from chatlmp.agent.commands.network import _diverged_hint, diverged_tries

    dc = f"`{brand.COMMAND} dc`"
    code, out = cli(capsys, "ac", "--case", "ieee118", "--edit", "load_scale factor=3", "--flat")
    assert code == 5 and out["error"]["fix"] == f"try --no-enforce-q-limits, fewer edits, or {dc}", out["error"]
    assert out["diagnostics"]["try"] == ["--no-enforce-q-limits", "fewer edits", dc] and "--flat" not in out["hint"]
    code, out = cli(capsys, "ac", "--case", "ieee118", "--edit", "load_scale factor=3")
    assert code == 5 and out["error"]["fix"] == f"try --no-enforce-q-limits, --flat, fewer edits, or {dc}", out["error"]
    bare = SimpleNamespace(flat=True, enforce_q_limits=False, edits=[])  # nothing edited, already flat, no limits
    assert diverged_tries(bare) == [dc]
    sc = {"diagnostics": {"message": "did not converge in 30 iterations",
                          "history": [{"p": 1.0, "q": 2.0}, {"p": 40.0, "q": 3.0}]},
          "ac_caveats": ["AC does not converge on it yet at the placeholder injections"]}
    hint = _diverged_hint(sc, bare)
    assert "the mismatch was growing over its last iterations (from 2 to 40), not shrinking" in hint
    assert "the case itself says: AC does not converge on it yet" in hint and "--flat" not in hint


def test_cases_show_counts_and_lists_the_same_areas(ieee118, monkeypatch):
    """`cases show` gave `case.areas: 21` beside a 23-entry `areas` map: the case named two areas no bus is in. The
    map holds the areas the count counts; a named area without a bus is listed apart."""
    from chatlmp.agent.commands import discovery as D
    from chatlmp.agent.ops import run_op

    c = ieee118.copy()
    c.area_names = {**c.area_names, 98: "Named, empty", 99: "Also empty"}
    monkeypatch.setattr(D, "load_case_checked", lambda case_id: c)
    out = run_op("cases.show", {"id": "ieee118"})
    assert len(out["areas"]) == out["case"]["areas"] and "98" not in out["areas"]
    assert out["areas_without_buses"] == {"98": "Named, empty", "99": "Also empty"}
    monkeypatch.setattr(D, "load_case_checked", lambda case_id: ieee118)
    assert "areas_without_buses" not in run_op("cases.show", {"id": "ieee118"})


def test_a_table_prints_notices_and_statements_whole():
    """A case's notice ends with what it must say ("not endorsed …"), and a market's statements carry its terms: a table
    never cuts them, in a row (each row's text follows its table) or as a list (one per line). A labelled status
    ("Optimal (1 limit relaxed at penalty)") stands alone: the bare solver word, the JSON's field to test, is not
    printed beside it."""
    from chatlmp.agent.output import CELL, table

    notice = ("Approximate public reconstruction of a transmission network from OpenStreetMap (ODbL): its lines, "
              "stations and positions only, with a placeholder load; not endorsed by any grid operator.")
    terms = "Quoted content is not under Apache-2.0 and is not sublicensable; prices are in CAD, " + "x" * 80
    text = table({"cases": [{"id": "m-osm", "available": True, "notice": notice},
                            {"id": "ieee118", "available": True, "notice": None}],
                  "market_notes": [terms, "short"], "status": "Optimal (1 limit relaxed at penalty)",
                  "solver_status": "Optimal",
                  "hours": [{"ts": "T01", "status": "Optimal (2 limits relaxed at penalty)", "solver_status": "Optimal"}]})
    assert len(notice) > CELL and f"m-osm: {notice}" in text and "not endorsed by any grid operator." in text
    assert terms in text and "…" not in text
    assert "solver_status" not in text and "Optimal (2 limits relaxed at penalty)" in text
    assert [x for x in text.splitlines() if x.startswith("status ")] == ["status  Optimal (1 limit relaxed at penalty)"]
    assert "ieee118:" not in text  # a row with no notice prints none


def test_formats(capsys, tmp_path, ieee118):
    assert main(["dc", "--case", "ieee118", "--format", "table", "--limit", "2"]) == 0
    text = capsys.readouterr().out
    assert "top_loaded" in text and "summary.load_mw" in text
    code, out = cli(capsys, "dc", "--case", "ieee118", "--format", "parquet", "--out", str(tmp_path))
    assert code == 0
    import pyarrow.parquet as pq

    t = pq.read_table(tmp_path / "branch.parquet")
    assert t.num_rows == 186 and {"branch", "from", "to", "p", "loading"} <= set(t.column_names)


def test_parquet_exits_as_json_does(capsys, tmp_path, ieee118, monkeypatch):
    """`--format parquet` exited 0 for a diverged AC solve and for a cancelled job, without the `error` block every
    non-zero result carries; the tables are still written, as JSON still prints the result."""
    diverged = ["ac", "--case", "ieee118", "--edit", "load_scale area=1 factor=3"]
    code, out = cli(capsys, *diverged)
    assert code == 5 and out["error"]["code"] == "solve_failed"
    code, out = cli(capsys, *diverged, "--format", "parquet", "--out", str(tmp_path / "ac"))
    assert code == 5 and out["error"]["code"] == "solve_failed" and out["written"]
    assert json.loads((tmp_path / "ac" / "scalars.json").read_text())["converged"] is False

    from chatlmp.agent import jobs, store
    from chatlmp.agent.ops import evaluate, get, validate

    frame, _ = evaluate(get("dc"), validate(get("dc"), {"case": "ieee118"}))
    d = store.runs_dir("ieee118") / "n1-0c0c0c0c0c0c"  # a cancelled N-1's partial frame, as its runner leaves it
    d.mkdir(parents=True, exist_ok=True)
    (d / "job.json").write_text(json.dumps({"id": d.name, "command": "n1", "state": "cancelled"}))
    with open(d / "frame.npz", "wb") as fh:
        np.savez(fh, **frame.to_npz())
    handle = {"job": {"id": d.name, "state": "cancelled", "dir": str(d)}, "provenance": None}
    monkeypatch.setattr(jobs, "submit", lambda *a, **k: (handle, True))
    code, out = cli(capsys, "n1", "--case", "ieee118", "--format", "parquet", "--out", str(tmp_path / "n1"))
    assert code == 7 and out["error"]["code"] == "cancelled" and "resume" in out["error"]["fix"] and out["written"]


def test_cases_show_and_export(capsys, tmp_path, ieee118):
    _, out = cli(capsys, "cases", "show", "ieee118", "--elements", "branch", "--query", "8-30", "--limit", "3")
    assert out["case"]["buses"] == 118 and out["elements"]["rows"][0]["from"] == 8
    p = tmp_path / "x.m"
    code, out = cli(capsys, "cases", "export", "--case", "ieee118", "--edit", "load_scale area=1 factor=1.1", "--to",
                    "m", "--path", str(p))
    assert code == 0 and p.read_text().startswith("function mpc")
    from chatlmp.model.matpower import parse_matpower

    m = parse_matpower(p)
    assert np.isclose(m["bus"][:, 2].sum(), run_op("dc", {"case": "ieee118", "edits": ["load_scale area=1 factor=1.1"]})
                      ["summary"]["load_mw"], atol=0.5)


def test_console_script():
    """The installed command (named by brand.py) runs and returns JSON with an exit code."""
    exe = Path(sys.executable).parent / brand.COMMAND
    if not exe.exists():
        pytest.skip("console script not installed (uv sync)")
    r = subprocess.run([str(exe), "version"], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and json.loads(r.stdout)["cli"] == brand.COMMAND
    r = subprocess.run([str(exe), "dc", "--case", "nope"], capture_output=True, text=True, timeout=60)
    assert r.returncode == 3 and json.loads(r.stdout)["error"]["code"] == "not_found"


def test_rating_edits_reach_a_cached_solver(ieee118):
    """A session that solved before a rating edit must not keep loading against the old ratings."""
    from chatlmp.session import Session

    s = Session("ieee118")
    s.solve("dc")
    s.apply({"op": "branch_rating", "branch": 7, "mva": 50})
    after = s.solve("dc")["dc"].loading[7]
    fresh = Session("ieee118")
    fresh.apply({"op": "branch_rating", "branch": 7, "mva": 50})
    assert np.isfinite(after) and after == fresh.solve("dc")["dc"].loading[7]
    s.undo()
    assert np.isnan(s.solve("dc")["dc"].loading[7])  # IEEE 118 is unrated


def test_ac_method_does_not_stick(ieee118):
    fd = run_op("ac", {"case": "ieee118", "method": "fdxb"})
    nr = run_op("ac", {"case": "ieee118"})
    assert fd["summary"]["method"] == "fast-decoupled" and nr["summary"]["method"] == "newton"


def test_input_guards():
    from chatlmp.agent.commands.discovery import _local
    from chatlmp.agent.errors import AgentError
    from chatlmp.agent.target import parse_edit

    assert parse_edit("load_scale factor=1.1") == {"op": "load_scale", "factor": 1.1}  # no place: every load
    with pytest.raises(AgentError):
        parse_edit("load_scale area=1 zone=2 factor=1.1")
    with pytest.raises(AgentError) as e:
        _local("http://127.0.0.1:1@example.com/")
    assert e.value.code == "refused"
    assert _local("http://127.0.0.1:8770/") == "http://127.0.0.1:8770"


@pytest.mark.parametrize("edit", [
    "gen_p gen=3 mw=NaN", "gen_v gen=3 pu=NaN", "transfer source=bus:1 sink=bus:10 mw=Infinity",
    '{"op": "gen_p", "gen": 3, "mw": 1e999}', "load_scale area=1 factor=-Infinity",
    "branch_impedance branch=8 x=Infinity", "branch_impedance branch=8 x=1e308", "branch_impedance branch=8 x_scale=1e300",
])
def test_non_finite_and_absurd_edit_values_are_refused(capsys, ieee118, edit):
    """A NaN edit once exited 0 with `converged: true` and every flow null (and was cached); an impedance too large
    to factor was an internal error."""
    got, out = cli(capsys, "dc", "--case", "ieee118", "--no-cache", "--edit", edit)
    assert got == 2 and out["error"]["code"] == "invalid_input", out


def test_a_singular_network_is_a_solve_failure_not_a_bug():
    from chatlmp.agent.errors import from_exception

    e = from_exception(RuntimeError("Factor is exactly singular"))
    assert e.code == "solve_failed" and "singular" in e.message


def test_multi_element_outage_is_exact(texas):
    """A double-circuit outage through the Woodbury identity equals re-solving the network with both circuits open."""
    out = run_op("lodf", {"case": "texas2k", "outage": [2944, 2945], "full": True})
    assert not out["radial"] and out["outage"]["branches"] == [2944, 2945]
    post = np.array(out["tables"]["branch"]["post_flow"], dtype=float)
    ref = run_op("dc", {"case": "texas2k", "edits": ["branch_status branch=2944 on=false",
                                                       "branch_status branch=2945 on=false"], "full": True})
    assert np.allclose(post, np.array(ref["tables"]["branch"]["p"], dtype=float), atol=0.1 + 1e-9)  # both shown to 0.1 MW
    from chatlmp.agent.target import resolve, session_for
    from chatlmp.agent.commands.network import outage_factors

    s = session_for(resolve({"case": "texas2k"}))
    _, _, _, exact = outage_factors(s, [2944, 2945])
    s2 = session_for(resolve({"case": "texas2k", "edits": ["branch_status branch=2944 on=false",
                                                           "branch_status branch=2945 on=false"]}))
    assert np.abs(exact - s2.solve("dc")["dc"].pf).max() < 1e-8
    t = run_op("otdf", {"case": "texas2k", "source": {"kind": "area", "id": 7}, "sink": {"kind": "area", "id": 8},
                        "outage": [2944, 2945]})
    assert t["limit"]["mw"] is not None and t["outage"]["branches"] == [2944, 2945]


@pytest.mark.parametrize("args", [
    ["dc", "--case", "ieee118", "--edit", "branch_status branch=5001-5002-1 on=false"],
    ["dc", "--case", "ieee118", "--edit", "gen_status gen=no-such-unit on=false"],
    ["ptdf", "--case", "ieee118", "--source", "bus:99999", "--sink", "bus:1"],
])
def test_a_fix_line_names_the_case_it_is_about(capsys, ieee118, args):
    """The case and the element are known where the error is raised: the fix is a command to run as it stands, not a
    template with `<case>` and `<text>` to fill in."""
    got, out = cli(capsys, *args)
    assert got == 3 and out["error"]["code"] == "not_found", out
    fix = out["error"]["fix"]
    assert "<case>" not in fix and "<text>" not in fix and "cases show ieee118" in fix, fix


def test_a_network_command_needs_its_case(capsys, ieee118):
    """Without --case (or --snapshot) a command once answered from the synthetic Texas2k grid, with `case: texas2k`
    only in its provenance: a question about another grid got a synthetic answer. It is a usage error that lists the
    cases."""
    got, out = cli(capsys, "dc")
    assert got == 2 and out["error"]["code"] == "invalid_input" and "--case" in out["error"]["message"]
    assert "ieee118" in out["error"]["fix"] and "cases list" in out["error"]["fix"]
    from chatlmp.agent import sweep, tune
    from chatlmp.agent.errors import AgentError

    with pytest.raises(AgentError) as e:
        sweep.plan(sweep.load_spec({"name": "x", "command": "dc", "edits": [{"op": "gen_p", "gen": 3, "mw": "$z"}],
                                    "parameters": {"z": {"values": [1, 2]}}}))
    assert e.value.code == "invalid_input" and "case" in e.value.message
    with pytest.raises(AgentError) as e:
        tune.load_spec({"name": "x", "command": "dc", "edits": [{"op": "gen_p", "gen": 3, "mw": "$z"}],
                        "parameters": {"z": {"bounds": [1, 2]}}, "objective": {"minimize": "summary.max_loading"}})
    assert e.value.code == "invalid_input" and "case" in e.value.message


@pytest.mark.parametrize("args,why", [
    (["dc", "--case", "ieee118", "--input", "@/"], "is a directory"),  # a missing one: tests/test_cli_output_parsing.py
    (["n1", "--case", "ieee118", "--format", "parquet", "--out", "/no/such/dir", "--detach"], "--detach"),
])
def test_caller_mistakes_are_usage_errors(capsys, ieee118, args, why):
    """An unreadable --input file is the caller's mistake (it read as unavailable, "build or fetch the data first"), and
    --format parquet silently ran a --detach job in the foreground."""
    got, out = cli(capsys, *args)
    assert got == 2 and out["error"]["code"] == "usage" and why in out["error"]["message"], out


def test_the_group_shorthand_is_json_too(ieee118):
    """MCP descriptions show `--source area:7`: the same string in JSON (MCP, --input, a spec) is the group."""
    a = run_op("ptdf", {"case": "ieee118", "source": "bus:10", "sink": "area:1"})
    b = run_op("ptdf", {"case": "ieee118", "source": {"kind": "bus", "id": 10}, "sink": {"kind": "area", "id": 1}})
    assert a["top"] == b["top"]
    from chatlmp.agent.target import parse_edit

    assert parse_edit({"op": "transfer", "source": "buses:10,12", "sink": "system:0", "mw": 5})["source"] == {
        "kind": "buses", "id": [10, 12]}
    from jsonschema import Draft202012Validator

    from chatlmp.agent.ops import get

    Draft202012Validator(get("ptdf").input_schema()).validate({"case": "ieee118", "source": "bus:10", "sink": "area:1"})


def test_a_failed_cases_import_leaves_no_upload_and_same_named_files_are_refused(tmp_path):
    """`cases import` that fails removes the upload it made (the CLI has no delete); two inputs with one file name
    would overwrite each other in the upload, so they are refused before anything is made."""
    from chatlmp.agent.errors import AgentError
    from chatlmp.cases import uploads as U

    before = {m["id"] for m in U.list_uploads()}
    bad = tmp_path / "bad.raw"
    bad.write_text("garbage\n")
    with pytest.raises(AgentError) as e:
        run_op("cases.import", {"files": [str(bad)]})
    assert e.value.code == "invalid_input" and "import failed" in e.value.message
    assert {m["id"] for m in U.list_uploads()} == before
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    for d in ("a", "b"):
        (tmp_path / d / "model.raw").write_text("x\n")
    with pytest.raises(AgentError) as e:
        run_op("cases.import", {"files": [str(tmp_path / "a" / "model.raw"), str(tmp_path / "b" / "model.raw")]})
    assert e.value.code == "invalid_input" and "model.raw" in e.value.message
    (tmp_path / "b" / "model.raw").rename(tmp_path / "b" / "Model.raw")  # one file on macOS's file system
    with pytest.raises(AgentError) as e:
        run_op("cases.import", {"files": [str(tmp_path / "a" / "model.raw"), str(tmp_path / "b" / "Model.raw")]})
    assert e.value.code == "invalid_input" and "several files named alike" in e.value.message
    assert {m["id"] for m in U.list_uploads()} == before
