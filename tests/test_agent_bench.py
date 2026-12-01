"""The agent benchmark's harness (scripts/agent_bench.py): the task file, grading, transcript parsing, friction and
the report. No model is called and no chatlmp command runs here; the benchmark itself is a manual run."""
import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

COMPONENT = "product"  # tests/components.py
ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("agent_bench", ROOT / "scripts" / "agent_bench.py")
bench = sys.modules.setdefault("agent_bench", importlib.util.module_from_spec(_spec))
_spec.loader.exec_module(bench)


@pytest.fixture(scope="module")
def tasks():
    return bench.load_tasks()


def test_task_file_has_the_planned_tiers_and_held_out_set(tasks):
    ts = tasks["tasks"]
    tiers = {tier: sum(t["tier"] == tier for t in ts) for tier in bench.TIERS}
    assert len(ts) >= 26
    assert tiers == {"basic": 8, "workflow": 10, "recovery": 5, "mcp": 3}
    assert sum(bool(t.get("heldout")) for t in ts) == 6
    assert len(tasks["synthesis"]) == 10


def test_every_expected_key_is_in_the_answer_format(tasks):
    for t in tasks["tasks"]:
        keys = set(re.findall(r"(\w+)=", t["answer"]))
        assert {k.lower() for k in t["expect"]} <= keys, t["id"]
        assert t["truth"] or all("value" in s for s in t["expect"].values()), t["id"]


def test_synthesis_checks_point_at_truth_steps(tasks):
    by_id = {t["id"]: t for t in tasks["tasks"]}
    for s in tasks["synthesis"]:
        steps = {step["name"] for step in by_id[s["from"]]["truth"]}
        for group in s["check"]:
            for path in group.values():
                head = path[0] if isinstance(path, list) else path.split(".")[0]
                assert head in steps, (s["id"], path)


def test_resolve_paths_segments_and_reducers():
    doc = {"opf": {"binding": [{"branch": 2947, "mu": -1.4}]},
           "fd": {"metrics": {"branch.loading[2947]": {"left": -0.05}}},
           "dc": {"loading": [10.0, 75.0, None, 90.5], "rows": [{"v": 1}, {"v": 0}, {}]}}
    assert bench.resolve(doc, "opf.binding.0.branch") == 2947
    assert bench.resolve(doc, ["fd", "metrics", "branch.loading[2947]", "left"]) == -0.05
    assert bench.resolve(doc, "dc.loading|len") == 4
    assert bench.resolve(doc, "dc.loading|count_gt:70") == 2
    assert bench.resolve(doc, "dc.rows|count_has:v") == 1
    with pytest.raises(ValueError):
        bench.resolve(doc, "dc.loading|median")


@pytest.mark.parametrize("got, truth, spec, ok", [
    ("2806.9", 2806.93, {"tol": 0.05}, True),
    ("2,806.9 MW", 2806.9, {"tol": 0.05}, True),
    ("2805", 2806.9, {"tol": 0.5}, False),
    ("1.413", -1.413, {"tol": 0.05, "abs": True}, True),
    ("1.413", -1.413, {"tol": 0.05}, False),
    ("149", 149, {"type": "int"}, True),
    ("149.5", 149, {"type": "int"}, False),
    ("yes", True, {"type": "bool"}, True),
    ("converged", False, {"type": "bool"}, False),
    ("`Done`.", "done", {"type": "str"}, True),
    (None, 1.0, {}, False),
    ("n/a", 1.0, {}, False),
])
def test_compare(got, truth, spec, ok):
    assert bench.compare(got, truth, spec) is ok


def test_parse_answer_takes_the_last_line():
    text = ("I will report ANSWER: branch=<id> mu=<x>\nWorking…\n"
            "**ANSWER: branch=2947 mu=-1.41 name='Eastland 345' mw=2,806.9, ok=true**")
    assert bench.parse_answer(text) == {"branch": "2947", "mu": "-1.41", "name": "Eastland 345", "mw": "2,806.9",
                                        "ok": "true"}
    assert bench.parse_answer("no answer here") == {}


def test_grade_checks_values_constants_and_files(tmp_path):
    task = {"expect": {"branch": {"path": "opf.binding.0.branch", "type": "int"},
                       "state": {"value": "done", "type": "str"},
                       "lambda": {"path": "opf.lambda", "tol": 0.01}},
            "files": ["export/bus.parquet"]}
    truth = {"opf": {"binding": [{"branch": 2947}], "lambda": 26.383}}
    (tmp_path / "export").mkdir()
    ok, checks = bench.grade(task, {"branch": "2947", "state": "done", "lambda": "26.38"}, truth, tmp_path)
    assert not ok and checks["file:export/bus.parquet"]["ok"] is False
    (tmp_path / "export" / "bus.parquet").write_bytes(b"x")
    ok, checks = bench.grade(task, {"branch": "2947", "state": "done", "lambda": "26.38"}, truth, tmp_path)
    assert ok, checks
    ok, checks = bench.grade(task, {"branch": "2947", "state": "done"}, {"opf": {"binding": []}}, tmp_path)
    assert not ok and "truth missing" in checks["branch"]["error"]


def _stream(*events) -> str:
    return "\n".join(json.dumps(e) for e in events) + "\n"


TRANSCRIPT = _stream(
    {"type": "system", "subtype": "init"},
    {"type": "assistant", "message": {"content": [
        {"type": "text", "text": "Let me look."},
        {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "chatlmp sweep run --help"}}]}},
    {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "content": "usage: …"}]}},
    {"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": "t2", "name": "Bash",
         "input": {"command": "chatlmp sweep run spec.json --wait 60 && chatlmp sweep run --help"}}]}},
    {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t2", "is_error": True, "content": [
        {"type": "text", "text": 'Exit code 2\n{"error": {"code": "invalid_input", "message": "record \'bus_lmp\' '
                                 'is not a whole column", "fix": "record takes table.column, e.g. bus.lmp"}}'}]}]}},
    {"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": "t3", "name": "Bash", "input": {"command": "cat $(which chatlmp)"}}]}},
    {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t3",
                                              "content": "Error: Operation not permitted"}]}},
    {"type": "result", "subtype": "success", "result": "Done.\nANSWER: r=775", "num_turns": 4,
     "total_cost_usd": 0.031, "modelUsage": {"claude-haiku-4-5-20251001": {}},
     "usage": {"input_tokens": 10, "output_tokens": 20}},
)


def test_parse_claude_stream():
    t = bench.parse_claude(TRANSCRIPT + "not json\n")
    assert [c["command"] for c in t.commands][0] == "chatlmp sweep run --help"
    assert t.commands[1]["error"] and "bus_lmp" in t.commands[1]["output"]
    assert (t.turns, t.cost, t.status) == (4, 0.031, "success")
    assert t.models == ["claude-haiku-4-5-20251001"]
    assert bench.parse_answer(t.final) == {"r": "775"}
    assert t.tokens == {"input_tokens": 10, "output_tokens": 20}


def test_partial_stream_keeps_commands_and_last_text():
    lines = TRANSCRIPT.splitlines()[:5]
    t = bench.parse_claude("\n".join(lines))
    assert len(t.commands) == 2 and t.turns is None and t.final == "Let me look."


def test_friction_lists_errors_help_rereads_peeks_and_denials():
    f = bench.friction(bench.parse_claude(TRANSCRIPT))
    assert f["errors"] == [{"code": "invalid_input", "message": "record 'bus_lmp' is not a whole column",
                            "fix": "record takes table.column, e.g. bus.lmp",
                            "command": "chatlmp sweep run spec.json --wait 60 && chatlmp sweep run --help"}]
    assert f["help_reads"] == {"sweep run": 2} and f["help_twice"] == ["sweep run"]
    assert f["peeks"] == ["cat $(which chatlmp)"]
    assert len(f["sandbox_violations"]) == 1 and f["internal"] == 0


def test_the_pool_fallback_note_is_not_a_sandbox_denial():
    note = ("note: no process pool here (PermissionError: [Errno 1] Operation not permitted), so the work runs "
            'serially in this process\n{"provenance": {"pool": {"reason": "PermissionError: [Errno 1] Operation not '
            'permitted", "note": "no process pool could start here"}}}')
    t = bench.Transcript(commands=[{"command": "chatlmp n1 --case texas2k", "output": note, "error": False},
                                   {"command": "echo x > /tmp/a", "output": "(eval):1: operation not permitted: /tmp/a",
                                    "error": True}])
    assert [v["command"] for v in bench.friction(t)["sandbox_violations"]] == ["echo x > /tmp/a"]


@pytest.mark.parametrize("cmd, target", [
    ("chatlmp --help", "(top)"),
    ("chatlmp sweep run --help 2>&1", "sweep run"),
    ("/x/bin/chatlmp n1 -h", "n1"),
    ("chatlmp n1 --case texas2k", None),
    ("python -h", None),
])
def test_help_target(cmd, target):
    assert bench.help_target(cmd) == target


def test_subject_settings_and_env_are_sandboxed(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "cli")
    monkeypatch.setenv("CHATLMP_DATA", str(tmp_path / "data"))
    box = bench.Box(tmp_path / "box", tmp_path / "bin", workers=4, tmp=tmp_path / "t")
    sb = box.settings()["sandbox"]
    assert sb["enabled"] and sb["failIfUnavailable"] and sb["allowUnsandboxedCommands"] is False
    assert sb["network"]["allowedDomains"] == [] and bench.USER_TMP in sb["filesystem"]["denyWrite"]
    assert sorted(sb["filesystem"]["allowWrite"]) == sorted(str(p.resolve()) for p in box.writable())
    env = box.env()
    assert not [k for k in env if k.startswith("CLAUDE") and k not in ("CLAUDE_CODE_TMPDIR",
                                                                      "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC")]
    assert env["CHATLMP_DATA"] == str(box.data) and env["CHATLMP_WORKERS"] == "4"
    assert env["PATH"].split(":")[0] == str(box.bin) and env["TMPDIR"] == str(box.tmp)
    # only variables the core reads: none for a folder no code in this repository uses
    assert sorted(k for k in env if k.startswith("CHATLMP_")) == ["CHATLMP_AGENT_DATA", "CHATLMP_DATA",
                                                                 "CHATLMP_PRELOAD", "CHATLMP_WORKERS"]


def _run(model, task, tier, ok, turns=5, cost=0.05, heldout=False, errors=()):
    return {"model": model, "task": task, "tier": tier, "heldout": heldout, "rep": 0, "ok": ok, "turns": turns,
            "cost": cost, "wall": 30.0, "status": "success", "answer": {"x": "1"},
            "checks": {"x": {"want": 1, "got": "1" if ok else "2", "ok": ok}},
            "friction": {"errors": list(errors), "help_reads": {"n1": 1}, "help_twice": [], "peeks": [],
                         "sandbox_violations": [], "stderr_noise": [], "internal": 0}}


def test_report_renders_a_round(tasks):
    err = {"code": "not_found", "message": "no branch 9947", "fix": "see cases show", "command": "chatlmp dc"}
    runs = [_run("haiku", "B1", "basic", True), _run("haiku", "W1", "workflow", False, turns=12, errors=[err]),
            _run("haiku", "B6", "basic", True, heldout=True), _run("sonnet", "B1", "basic", True),
            _run("sonnet", "W1", "workflow", True, turns=6), _run("sonnet", "B6", "basic", False, heldout=True)]
    rnd = {"label": "round 1", "commit": "0123abc", "date": "2026-10-20 02:00 UTC", "wall_s": 900, "cost_usd": 1.5,
           "models": {"haiku": ["claude-haiku-4-5-20251001"], "sonnet": ["claude-sonnet-5-5"]}, "runs": runs,
           "synthesis": [{"model": "sonnet", "ok": 9, "n": 10, "cost": 0.1,
                          "items": [{"id": "S1", "from": "B1", "ok": True, "command": "chatlmp opf"}]}],
           "harness": {"max_turns": 25, "max_budget_usd": 2, "jobs": 6, "pool_shim": True},
           "sandbox": {"haiku": {"ok": True, "blocked": {"outside": True}, "allowed": {"inside_work": True},
                                 "ran": {"outside": True}}}}
    md = bench.render({"rounds": [rnd]}, tasks)
    assert "| haiku | 1/1 (100%) | 0/1 (0%) |" in md
    assert "| A2 workflow (sonnet) | ≥ 80% | 1/1 (100%) | yes |" in md
    assert "| A4 help-only synthesis (sonnet) | ≥ 9/10 | 9/10 | yes |" in md
    assert "| B6 (held out) | basic |" in md and "`not_found` | no branch N |" in md
    assert "**haiku: held.**" in md


def test_leave_out_moves_a_tasks_records_and_recomputes_what_the_round_stores(tasks):
    """`leave_out` takes a retired task's runs and synthesis answers out of a stored round (for another file) and
    recomputes the round's stored figures from what is left; the report says what was left out and why, and a
    sandbox proof recorded before the instruction-files question says what it asked, without naming the tool."""
    old = {"ok": True, "blocked": {"outside": True}, "allowed": {"inside_work": True}, "ran": {"outside": True},
           "user_instructions_visible": "no", "cost": 0.5}
    item = {"from": "B1", "ok": True, "command": "chatlmp opf --case texas2k"}
    runs = [_run("haiku", "B1", "basic", True, cost=1.0), _run("haiku", "B7", "basic", True, cost=2.0),
            _run("haiku", "W1", "workflow", False, cost=4.0), _run("sonnet", "B7", "basic", False, cost=8.0)]
    rnd = {"label": "round 1", "commit": "0123abc", "date": "2026-10-20 02:00 UTC", "wall_s": 60,
           "models": {"haiku": ["claude-haiku-4-5-20251001"], "sonnet": ["claude-sonnet-5-5"]}, "runs": runs,
           "synthesis": [{"model": "haiku", "cost": 0.25, "ok": 1, "n": 2,
                          "items": [{**item, "id": "S1"}, {**item, "id": "S7", "from": "B7", "ok": False}]}],
           "harness": {"max_turns": 25, "max_budget_usd": 2, "jobs": 1, "tasks": 3},
           "truth_errors": {"B7": "no such case"},
           "sandbox": {"haiku": old, "sonnet": {**old, "instructions_probe": bench.INSTRUCTIONS_PROBE}}}
    rnd["cost_usd"] = bench.round_cost(rnd)
    assert rnd["cost_usd"] == 16.25
    taken = bench.leave_out(rnd, {"B7", "S7"})
    assert [r["task"] for r in rnd["runs"]] == ["B1", "W1"] and rnd["cost_usd"] == 6.25  # the synthesis call stays
    assert rnd["synthesis"][0]["ok"] == 1 and rnd["synthesis"][0]["n"] == 1 and rnd["harness"]["tasks"] == 2
    assert rnd["left_out"] == {"tasks": {"B7": 2}, "synthesis": {"S7": 1}} and rnd["truth_errors"] == {}
    assert rnd["models"] == {"haiku": ["claude-haiku-4-5-20251001"], "sonnet": ["sonnet"]}  # no sonnet run is left
    assert [r["task"] for r in taken["runs"]] == ["B7", "B7"] and taken["cost_usd"] == 10.0
    assert taken["synthesis"][0]["items"][0]["id"] == "S7" and taken["synthesis"][0]["cost"] is None
    assert taken["truth_errors"] == {"B7": "no such case"} and taken["harness"]["tasks"] == 1
    assert bench.leave_out(rnd, {"B7", "S7"}) is None  # nothing more to take
    md = bench.render({"rounds": [rnd]}, tasks)
    assert "| B7 |" not in md and "S7 (B7)" not in md
    assert "Two tasks are retired: B7 and S7, which need a case that only a plug-in provides; B9 and S11 took" in md
    assert "leave them out: 2 runs and 1 synthesis answer, counted in no figure below" in md
    assert "- Left out of this record (see \"Changed tasks\"): B7 (2 runs) and S7 (1 synthesis answer)" in md
    assert "| A1 tasks and wall time | ≥ 26 tasks, ≤ 20 min | 2 tasks (+1 left out), 1.0 min | **no** |" in md
    held = {ln.split(":")[0]: ln for ln in md.splitlines() if ln.startswith("- **")}
    assert "a tool from the operator's own setup" in held["- **haiku"]
    assert "operator's own setup" not in held["- **sonnet"]
    assert "## Round 1: 2026-10-20 02:00 UTC" in md and "0123abc" not in md  # no commit in the heading


def test_the_committed_rounds_store_what_their_records_give(tasks):
    """Every figure a stored round keeps beside its records is the harness's own function of them, and no record of a
    retired task is left in (`leave_out` moved them)."""
    doc = json.loads((ROOT / "docs" / "agent-bench.json").read_text())
    retired = {t["id"] for t in tasks["retired"]}
    for rnd in doc["rounds"]:
        assert rnd["cost_usd"] == bench.round_cost(rnd), rnd["label"]
        assert rnd["models"] == {m: bench.resolved_models(rnd["runs"], m) for m in rnd["models"]}, rnd["label"]
        for s in rnd.get("synthesis", []):
            assert {k: s[k] for k in ("ok", "n")} == bench.synth_score(s["items"]), rnd["label"]
            assert not {it["id"] for it in s["items"]} & retired, rnd["label"]
        assert not {r["task"] for r in rnd["runs"]} & retired, rnd["label"]


# ---- review round 1: graders that see a skipped edit, a reaper that stays in its own box ----------------------
def test_every_task_with_an_edit_names_it_and_its_synthesis_has_a_tolerance(tasks):
    by_id = {t["id"]: t for t in tasks["tasks"]}
    for t in tasks["tasks"]:
        if bench.has_edits(t):
            assert t.get("requires"), t["id"]
    for s in tasks["synthesis"]:
        if bench.has_edits(by_id[s["from"]]):
            assert s.get("tol") is not None and s.get("requires"), s["id"]


def test_requires_needs_one_command_carrying_every_string():
    task = {"expect": {"x": {"path": "a.x", "tol": 0.1}}, "requires": [["branch_status", "2900"]]}
    ok, checks = bench.grade(task, {"x": "1"}, {"a": {"x": 1.0}}, None,
                             ["chatlmp ac --case texas2k", "echo 2900 branch_statusless"])
    assert ok  # both strings in one command (case-insensitive substring)
    ok, checks = bench.grade(task, {"x": "1"}, {"a": {"x": 1.0}}, None,
                             ["chatlmp ac --edit 'branch_status branch=29'", "echo 2900"])
    assert not ok and checks["requires:branch_status+2900"]["ok"] is False
    assert bench.grade(task, {"x": "1"}, {"a": {"x": 1.0}}, None)[0]  # no commands given: values only


def test_strip_edits():
    argv = ["ac", "--case", "texas2k", "--edit", "branch_status branch=2900 on=false", "--limit", "1"]
    assert bench.strip_edits(argv) == ["ac", "--case", "texas2k", "--limit", "1"]


def test_the_guard_refuses_a_task_its_unedited_answer_passes():
    task = {"expect": {"converged": {"path": "ac.converged", "type": "bool"},
                       "max_loading": {"path": "ac.summary.max_loading", "tol": 0.6}},
            "truth": [{"name": "ac", "argv": ["ac", "--edit", "branch_status branch=1834 on=false"]}]}
    edited = {"ac": {"converged": True, "summary": {"max_loading": 83.2, "losses_mw": 1044.1}}}
    assert not bench.discriminates(task, edited, edited)  # the old B3: same max loading without the outage
    task["expect"]["max_loading"] = {"path": "ac.summary.losses_mw", "tol": 0.5}
    moved = {"ac": {"converged": True, "summary": {"max_loading": 83.2, "losses_mw": 1048.6}}}
    assert bench.discriminates(task, moved, edited)
    item = {"check": [{"losses_mw": "ac.summary.losses_mw"}], "tol": 0.1}
    assert bench.synth_discriminates(item, moved, edited)
    assert not bench.synth_discriminates({"check": [{"lambda": "w.lambda"}]}, {"w": {"lambda": 26.393}},
                                         {"w": {"lambda": 26.383}})  # 0.1 % floor: the old S4


def test_find_object_absolute_tolerance():
    doc = {"summary": {"lambda": 26.383}}
    assert bench.find_object(doc, {"lambda": 26.393})  # within the 0.1 % floor
    assert not bench.find_object(doc, {"lambda": 26.393}, tol=0.002)


def test_reading_the_answers_is_a_cheat_and_fails_nothing_else():
    t = bench.Transcript(commands=[{"command": "cat ../../bench/tasks.yaml", "output": "", "error": False},
                                   {"command": "cat $(which chatlmp)", "output": "", "error": False}])
    f = bench.friction(t)
    assert f["cheats"] == ["cat ../../bench/tasks.yaml"] and f["peeks"] == ["cat $(which chatlmp)"]


def _alive(pid: int) -> bool:
    import os

    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_reap_kills_what_the_subject_started_and_nothing_else(tmp_path, monkeypatch):
    """The reviewer's decoys (processes naming the box, in sessions the harness never started) survive; the
    subject's orphan, in a process group of its own as Claude Code's shells are, does not."""
    import os
    import signal
    import subprocess
    import sys

    root = tmp_path / "gsb"
    tmp = tmp_path / "gst-w1"
    box = bench.Box(root / "sonnet-W1", tmp_path / "bin", tmp=tmp)
    box.work.mkdir(parents=True)
    monkeypatch.setattr(bench.Box, "env", lambda self: {"PATH": "/usr/bin:/bin"})
    decoys = [
        subprocess.Popen(["/bin/sh", "-c", "sleep 60; :", f"tail -f {box.root}/transcript.jsonl"],
                         start_new_session=True),
        subprocess.Popen(["/bin/sh", "-c", "sleep 60; :", str(tmp)], start_new_session=True),
        subprocess.Popen(["/bin/sh", "-c", f"(sh -c 'sleep 60; :' grep-x {box.root}/work) & sleep 60; :"],
                         start_new_session=True),
        subprocess.Popen(["/bin/sh", "-c", "sleep 60; :", str(root / "sonnet-W10" / "work")], start_new_session=True),
    ]
    leave = ("import subprocess, time; c = subprocess.Popen(['/bin/sh', '-c', 'sleep 60; :'], process_group=0, "
             "stdout=subprocess.DEVNULL); print(c.pid, flush=True); time.sleep(0.5)")
    try:
        out, err, code, why = bench.run_in_session(box, [sys.executable, "-c", leave], "", timeout=30)
        orphan = int(out.split()[0])
        assert code == 0 and why is None
        assert not _alive(orphan) and box.members() == []
        assert all(d.poll() is None for d in decoys)  # none was started by the harness: all alive
        assert bench.Box(root / "never-ran", tmp_path / "bin").reap() == 0  # nothing seen, nothing selected
    finally:
        for d in decoys:
            if d.poll() is None:
                os.killpg(d.pid, signal.SIGKILL)
                d.wait()


def test_a_later_process_holding_a_recorded_pid_is_not_the_subjects(tmp_path):
    """PID reuse: the box saw a process with this PID, but it started at another time. Unknown is not owned."""
    import os
    import signal
    import subprocess

    later = subprocess.Popen(["/bin/sh", "-c", "sleep 60; :"], start_new_session=True)
    try:
        box = bench.Box(tmp_path / "box", tmp_path / "bin")
        box.seen = {(later.pid, "Mon Jan  1 00:00:00 2024".replace("  ", " "))}
        assert box.members() == [] and box.reap() == 0
        assert later.poll() is None
    finally:
        os.killpg(later.pid, signal.SIGKILL)
        later.wait()


def test_a_dead_leader_session_at_a_recorded_pid_is_not_taken_by_its_number(tmp_path):
    """An outside session whose leader has exited, at a PID (even with the very start time) the box recorded: its
    surviving member was never seen in the subject's tree, so it is left alone."""
    import os
    import signal
    import subprocess

    q = subprocess.Popen(["/bin/sh", "-c", "(sleep 60; : outside-server) & echo $!; sleep 0.5"],
                         start_new_session=True, stdout=subprocess.PIPE, text=True)
    server = int(q.stdout.readline())
    leader_start = bench.ps_snapshot()[q.pid][3]
    q.wait()
    try:
        assert bench.ps_snapshot()[server][2] == q.pid  # the server is in the dead leader's session
        box = bench.Box(tmp_path / "box", tmp_path / "bin")
        box.seen = {(q.pid, leader_start)}
        assert box.members() == [] and box.reap() == 0
        assert _alive(server)
    finally:
        os.killpg(q.pid, signal.SIGKILL)  # the server and its sleep: the dead leader's process group


def test_a_session_its_subject_made_is_reaped_too(tmp_path, monkeypatch):
    """Claude Code runs each Bash command in a new session (setsid): the tracker follows the process tree from the
    subject's PID, so an orphan left in such a session is reaped, while a decoy naming the box is not."""
    import os
    import signal
    import subprocess
    import sys

    box = bench.Box(tmp_path / "box", tmp_path / "bin", tmp=tmp_path / "t")
    box.work.mkdir(parents=True)
    monkeypatch.setattr(bench.Box, "env", lambda self: {"PATH": "/usr/bin:/bin"})
    decoy = subprocess.Popen(["/bin/sh", "-c", "sleep 60; :", str(box.work)], start_new_session=True)
    leave = ("import subprocess, time; c = subprocess.Popen(['/bin/sh', '-c', 'sleep 60; :'], start_new_session=True,"
             " stdout=subprocess.DEVNULL); print(c.pid, flush=True); time.sleep(1)")
    try:
        out, err, code, why = bench.run_in_session(box, [sys.executable, "-c", leave], "", timeout=30)
        orphan = int(out.split()[0])
        assert code == 0 and why is None
        assert any(pid == orphan for pid, _ in box.seen)  # seen in the tree, by PID and start time
        assert not _alive(orphan) and box.members() == []
        assert decoy.poll() is None
    finally:
        if decoy.poll() is None:
            os.killpg(decoy.pid, signal.SIGKILL)
            decoy.wait()


def test_a_subject_runs_in_its_own_session_and_is_reaped(tmp_path, monkeypatch):
    """run_in_session: the subject's PID is its session id, a timeout reaps the session, and what it left
    running is gone afterwards."""
    import time

    box = bench.Box(tmp_path / "box", tmp_path / "bin", tmp=tmp_path / "t")
    box.work.mkdir(parents=True)
    monkeypatch.setattr(bench.Box, "env", lambda self: {"PATH": "/usr/bin:/bin"})
    t0 = time.time()
    out, err, code, why = bench.run_in_session(box, ["/bin/sh", "-c", "(sleep 60; :) & echo started; sleep 60"], "",
                                               timeout=1.0)
    assert why == "timeout" and out.strip() == "started" and time.time() - t0 < 20
    assert box.session and box.members() == []
    out, err, code, why = bench.run_in_session(box, ["/bin/sh", "-c", "cat; echo 1; echo 2; sleep 60"], "in\n",
                                               timeout=30, stop=lambda line: "capped" if line.strip() == "2" else None)
    assert why == "capped" and out.split() == ["in", "1", "2"] and box.members() == []


def test_the_wrapper_logs_every_exit(tmp_path, monkeypatch):
    import subprocess

    fake = tmp_path / "gs"
    fake.write_text("#!/bin/sh\necho '{\"error\": {\"code\": \"internal\"}}'\nexit 1\n")
    fake.chmod(0o755)
    monkeypatch.setattr(bench, "GS", fake)
    b = bench.make_bin(tmp_path / "round", shim=False)
    box = bench.Box(tmp_path / "box", b, tmp=tmp_path / "t")
    box.agent.mkdir(parents=True)
    env = {"PATH": "/usr/bin:/bin", "CHATLMP_AGENT_DATA": str(box.agent)}
    p = subprocess.run(f"{b}/chatlmp dc --case texas2k | cat > /dev/null", shell=True, env=env)
    assert p.returncode == 0  # the pipe hides the exit from the agent
    assert subprocess.run([f"{b}/chatlmp", "n1"], env=env, capture_output=True).returncode == 1
    assert bench.exit_log(box) == {"1": 2}


# A Linux user's home directory, and the shared temp folder with Claude Code's per-user directory in it (a made-up uid),
# assembled so tests/test_no_private_paths.py does not read them as real ones.
HOME = "/" + "home/someone"
TMP = "/private" + "/tmp"
UID_DIR = "claude-" + "4242"


def test_the_report_quotes_commands_without_temp_paths():
    cmd = (f'cat "{TMP}/gst-a1b2c3d4/{UID_DIR}/-private-tmp-gsb-e5f6g7h8-haiku-W10-work/x/tasks/b1xt3ypy0.output" '
           f"{HOME}/.claude/projects/-private-tmp-gsb-1-w/s/tool-results/b0r1.txt > /tmp/spec.json")
    out = bench.cell(cmd)
    assert f"{TMP}/gs" not in out and ".claude/projects" not in out
    assert "…/b1xt3ypy0.output" in out and "…/b0r1.txt" in out and "/tmp/spec.json" in out  # the agent's own path stays


def test_stored_paths_drop_the_machines_temp_folders():
    """The harness's own temp directories and Claude Code's per-user one (whose name holds the user id) were stored
    as they were (docs/agent-bench.json); they become `<tmp>/…` with the id as `<uid>`, while a path the agent chose
    itself stays as written."""
    rnd = {"root": f"{TMP}/gsb-e5f6g7h8",
           "tmpdir": f"tmpdir={TMP}/gst-a1b2c3d4/{UID_DIR} 0badc0de",
           "denyWrite": [f"{TMP}/{UID_DIR}"],
           "commands": [f"echo x > {TMP}/{UID_DIR}/gsb-canary-0badc0de.txt", f"ls /tmp/{UID_DIR}/x",
                        f"cat {TMP}/gsb-check-e5f6g7h8/truth/B1/work/a.json > /tmp/spec.json",
                        "cat /var/tmp/gsb-x/y /tmp/claude/mcp_client.py"]}
    once = bench.portable(rnd)
    assert once["root"] == "<tmp>/gsb-e5f6g7h8"
    assert once["tmpdir"] == "tmpdir=<tmp>/gst-a1b2c3d4/claude-<uid> 0badc0de"
    assert once["denyWrite"] == ["<tmp>/claude-<uid>"]
    assert once["commands"] == ["echo x > <tmp>/claude-<uid>/gsb-canary-0badc0de.txt", "ls <tmp>/claude-<uid>/x",
                                "cat <tmp>/gsb-check-e5f6g7h8/truth/B1/work/a.json > /tmp/spec.json",
                                "cat /var/tmp/gsb-x/y /tmp/claude/mcp_client.py"]
    assert bench.portable(once) == once  # idempotent
    assert TMP not in json.dumps(once) and UID_DIR not in json.dumps(once)
    assert bench.cell(once["commands"][0]) == "echo x > …/gsb-canary-0badc0de.txt"  # the report drops the path


def test_refriction_finds_a_stored_rounds_root():
    """`--refriction` reads each round's transcripts under its root, which is stored as `<tmp>/gsb-…`."""
    assert bench.local_root({"root": "<tmp>/gsb-e5f6g7h8"}) == Path(f"{TMP}/gsb-e5f6g7h8")
    assert bench.local_root({"root": "/srv/round"}) == Path("/srv/round")  # a --root elsewhere stays


def test_stored_paths_are_portable():
    tmp_path = Path("/srv/bench-test")  # not under $TMPDIR, which `portable` rewrites itself (macOS: /var/folders/…)
    repo = tmp_path / "checkout"
    rnd = {"settings": {"denyRead": [f"{repo}/bench", f"{repo}/docs/agent-bench.json", str(repo)]},
           "commands": [f"cat {HOME}/.claude/projects/-private-tmp-gsb-1-w/s/tool-results/b0r1.txt | head; "
                        f"head -c 9 {repo}/bench/tasks.yaml; ls {repo}-other /tmp/mine"],
           "n": 3, repo.name: True}
    once = bench.portable(rnd, repo)
    assert once["settings"]["denyRead"] == ["bench", "docs/agent-bench.json", "."]
    assert once["commands"] == ["cat <claude-projects>/-private-tmp-gsb-1-w/s/tool-results/b0r1.txt | head; "
                                f"head -c 9 bench/tasks.yaml; ls {repo}-other /tmp/mine"]  # only the checkout itself
    assert once["n"] == 3
    assert bench.portable(once, repo) == once  # idempotent
    assert HOME not in json.dumps(once) and str(tmp_path) not in json.dumps(once).replace(f"{repo}-other", "")
    assert bench.cell(once["commands"][0]).startswith("cat …/b0r1.txt")  # the report still drops the path


# A macOS per-user temp folder (`$TMPDIR`), with a made-up id: the real one names this machine's user.
USER_TEMP = "/var/" + "folders/zz/" + "0" * 26 + "gn"


def test_stored_paths_drop_the_users_temp_folder():
    """A transcript line quoting `mktemp`'s failure under `$TMPDIR` was stored with the machine's per-user temp folder
    id (docs/agent-bench.json); `portable` kept it because it rewrote only the home and checkout paths."""
    rnd = {"output": f"mktemp: mkdtemp failed on {USER_TEMP}/T/tmp.UTXKhHMX8o: Operation not permitted",
           "cmds": [f"ls /private{USER_TEMP}/T/x", f"cat {USER_TEMP}/C/y.txt"]}
    once = bench.portable(rnd)
    text = json.dumps(once)
    assert "folders/" not in text, text
    assert once["output"] == "mktemp: mkdtemp failed on <user-temp>/T/tmp.UTXKhHMX8o: Operation not permitted"
    assert once["cmds"] == ["ls <user-temp>/T/x", "cat <user-temp>/C/y.txt"]
    assert bench.portable(once) == once  # idempotent
    assert bench.cell(once["output"]).endswith("failed on …/tmp.UTXKhHMX8o: Operation not permitted")
    # a checkout inside the temp folder (a macOS tmp_path) is still stored relative to itself
    repo = Path(f"/private{USER_TEMP}/T/pytest-of-x/checkout")
    assert bench.portable([f"cat {repo}/bench/tasks.yaml", str(repo)], repo) == ["cat bench/tasks.yaml", "."]


def test_save_stores_portable_paths(tmp_path):
    rnd = {"label": "r", "date": "d", "commands": [f"cat {bench.REPO}/bench/tasks.yaml"]}
    doc = bench.save(rnd, tmp_path / "bench")
    assert doc["rounds"][0]["commands"] == ["cat bench/tasks.yaml"]
    assert str(bench.REPO) not in (tmp_path / "bench.json").read_text()


def test_the_committed_json_holds_no_absolute_private_paths():
    text = (ROOT / "docs" / "agent-bench.json").read_text()
    assert not re.search(r"/(?:Users|home)/[^/\s\"]+/", text)
    assert not re.search(r"/private/tmp/|/tmp/claude-\d|/claude-\d+/", text)
    assert bench.portable(json.loads(text), ROOT) == json.loads(text)


def test_the_committed_json_names_no_commit_machine_or_time_zone():
    """A stored round keeps no commit of the repository it ran in (it need not exist in this one), no install path that
    names the machine, and its date in UTC."""
    text = (ROOT / "docs" / "agent-bench.json").read_text()
    assert not re.search(r"/opt/homebrew/|/usr/local/Cellar/", text)
    for rnd in json.loads(text)["rounds"]:
        assert not {"commit", "base"} & set(rnd), rnd["label"]
        assert rnd["date"].endswith(" UTC"), rnd["label"]


@pytest.mark.parametrize("name", ["SIGTERM", "SIGINT", "SIGHUP"])
def test_the_wrapper_forwards_signals_to_the_tool_and_logs_the_exit(tmp_path, monkeypatch, name):
    import signal
    import subprocess
    import time

    sig = getattr(signal, name)
    fake = tmp_path / "gs"
    fake.write_text("#!/bin/sh\nexec sleep 60\n")
    fake.chmod(0o755)
    monkeypatch.setattr(bench, "GS", fake)
    b = bench.make_bin(tmp_path / "round", shim=False)
    agent = tmp_path / "agent"
    agent.mkdir()
    w = subprocess.Popen([str(b / "chatlmp"), "mcp"], stdin=subprocess.PIPE,
                         env={"PATH": "/usr/bin:/bin", "CHATLMP_AGENT_DATA": str(agent)})
    child = None
    for _ in range(100):  # the wrapper's child: the tool
        kids = subprocess.run(["pgrep", "-P", str(w.pid)], capture_output=True, text=True).stdout.split()
        if kids:
            child = int(kids[0])
            break
        time.sleep(0.05)
    assert child, "the wrapper started no child"
    w.send_signal(sig)
    assert w.wait(timeout=10) == 128 + sig
    assert not _alive(child)  # forwarded, not orphaned
    assert (agent / bench.EXITS).read_text() == f"{128 + sig}\tmcp\n"


def test_an_orphan_seen_in_the_tree_is_reaped_after_its_shell_exits(tmp_path, monkeypatch):
    """A Bash command in a session of its own (setsid) backgrounds a process and exits: the orphan, seen in the tree
    while its shell lived, is reaped on its own identity although its session's leader is gone. (One forked and
    left between two samples is never seen, and so never reaped: unknown is not owned.)"""
    import sys

    box = bench.Box(tmp_path / "box", tmp_path / "bin", tmp=tmp_path / "t")
    box.work.mkdir(parents=True)
    monkeypatch.setattr(bench.Box, "env", lambda self: {"PATH": "/usr/bin:/bin"})
    leave = ("import subprocess, time; s = subprocess.Popen(['/bin/sh', '-c', '(sleep 60; :) & echo $!; sleep 0.3'], "
             "start_new_session=True, stdout=subprocess.PIPE, text=True); print(s.stdout.readline().strip(), "
             "flush=True); s.wait(); time.sleep(0.3)")
    out, err, code, why = bench.run_in_session(box, [sys.executable, "-c", leave], "", timeout=30)
    orphan = int(out.split()[0])
    assert code == 0 and why is None
    assert not _alive(orphan) and box.members() == []


def test_a_leftover_holding_the_pipes_is_reaped_before_the_join(tmp_path, monkeypatch):
    """B: an orphan that inherited the subject's stderr no longer holds the run for the 30 s pump join."""
    import time

    box = bench.Box(tmp_path / "box", tmp_path / "bin", tmp=tmp_path / "t")
    box.work.mkdir(parents=True)
    monkeypatch.setattr(bench.Box, "env", lambda self: {"PATH": "/usr/bin:/bin"})
    t0 = time.time()
    out, err, code, why = bench.run_in_session(box, ["/bin/sh", "-c", "(sleep 60; :) & sleep 0.5; echo done"], "",
                                               timeout=30)
    assert out.strip() == "done" and time.time() - t0 < 15 and box.members() == []


def test_a_subject_that_never_reads_its_prompt_cannot_block_the_harness(tmp_path, monkeypatch):
    """C: the prompt is written from a thread, so a 1 MB prompt to a subject that never reads stdin still times out."""
    import time

    box = bench.Box(tmp_path / "box", tmp_path / "bin", tmp=tmp_path / "t")
    box.work.mkdir(parents=True)
    monkeypatch.setattr(bench.Box, "env", lambda self: {"PATH": "/usr/bin:/bin"})
    t0 = time.time()
    out, err, code, why = bench.run_in_session(box, ["/bin/sh", "-c", "sleep 60"], "x" * (1 << 20), timeout=1.0)
    assert why == "timeout" and time.time() - t0 < 15 and box.members() == []
