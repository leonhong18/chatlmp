"""A case rebuilt on disk while a process runs (a long-lived MCP server, the API) is reloaded on its next use, and a
job submitted before the rebuild refuses to solve the new network under the old id (docs/agents.md, "Jobs")."""
import json
import os
import shutil

import pytest


@pytest.fixture
def stale118(ieee118, tmp_path, monkeypatch):
    from chatlmp import cases
    from chatlmp.cases.builtin import MatpowerProvider

    monkeypatch.setenv("CHATLMP_AGENT_DATA", str(tmp_path / "agent"))
    src = cases.get_provider("ieee118").path
    p = MatpowerProvider("stale118", "IEEE 118 (a copy)", src.name, "")
    p.path = tmp_path / src.name
    shutil.copy(src, p.path)
    cases.register(p)
    yield p
    cases.forget(p.id)


def _rescale_first_branch(path) -> None:
    """Double the first branch's reactance in the MATPOWER text, as a rebuild would change a parameter."""
    lines = path.read_text().splitlines(keepends=True)
    i = next(k for k, line in enumerate(lines) if line.startswith("mpc.branch = [")) + 1
    cells = lines[i].split("\t")
    cells[4] = str(2 * float(cells[4]))
    lines[i] = "\t".join(cells)
    path.write_text("".join(lines))
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 10**9))  # a coarse clock still sees the change


def _p0(out) -> float:
    return out["tables"]["branch"]["p"][0]


def test_a_rebuilt_case_is_solved_as_rebuilt(stale118):
    from chatlmp.agent.ops import run_op

    before = run_op("dc", {"case": "stale118", "full": True, "no_cache": True})
    _rescale_first_branch(stale118.path)
    after = run_op("dc", {"case": "stale118", "full": True, "no_cache": True})
    assert after["provenance"]["case"]["fingerprint"] != before["provenance"]["case"]["fingerprint"]
    assert _p0(after) != pytest.approx(_p0(before), abs=0.05)


def test_a_job_submitted_before_a_rebuild_refuses_to_run_after_it(stale118):
    from chatlmp.agent import jobs
    from chatlmp.agent.errors import AgentError
    from chatlmp.agent.ops import get, validate

    op = get("n1")
    inp = validate(op, {"case": "stale118", "ac_top_k": 5})
    d = jobs.store.runs_dir("stale118") / jobs.job_id(op, inp)
    d.mkdir(parents=True)
    step, lock = jobs._submit(op, inp, d.name, d, detach=False, wait_s=None, restart=False)
    assert step == "execute"  # recorded, not yet run: the rebuild lands in between
    _rescale_first_branch(stale118.path)
    jobs.execute(d, lock=lock)  # the run lock the submitter took
    doc = json.loads((d / "job.json").read_text())
    assert doc["state"] == "failed" and "changed since this job was submitted" in doc["error"]["message"]
    with pytest.raises(AgentError) as e:  # nor does a resume mix the two
        jobs.resume(d)
    assert e.value.code == "invalid_input" and "changed since" in e.value.message


def test_a_sweep_submitted_before_a_rebuild_refuses_to_run_after_it(stale118):
    from chatlmp.agent import jobs
    from chatlmp.agent.ops import get, validate

    op = get("sweep.run")
    inp = validate(op, {"spec": {"name": "stale", "case": "stale118", "command": "dc",
                                 "edits": [{"op": "load_scale", "area": 1, "factor": "$f"}],
                                 "parameters": {"f": {"values": [1.0, 1.1]}}, "metrics": ["summary.losses_mw"]}})
    d = jobs.store.runs_dir("stale118") / jobs.job_id(op, inp)
    d.mkdir(parents=True)
    step, lock = jobs._submit(op, inp, d.name, d, detach=False, wait_s=None, restart=False)
    assert step == "execute"
    _rescale_first_branch(stale118.path)
    jobs.execute(d, lock=lock)  # the run lock the submitter took
    doc = json.loads((d / "job.json").read_text())
    assert doc["state"] == "failed" and "changed since this job was submitted" in doc["error"]["message"]


def test_labels_of_a_rebuilt_case_come_from_the_rebuilt_network(stale118):
    from chatlmp.agent.commands import network

    assert network._case_label("stale118", "1-2-1")
    assert "stale118" in network._CASE_LABELS
    _rescale_first_branch(stale118.path)
    network._case_label("stale118", "1-2-1")  # reloads the case, which drops and rebuilds its labels
    from chatlmp import cases

    assert network._CASE_LABELS["stale118"] and cases._STAMPS["stale118"] is not None
    calls = []
    cases.on_stale(lambda cid: calls.append(cid))
    _rescale_first_branch(stale118.path)
    cases.load_case("stale118")
    assert calls == ["stale118"] and "stale118" not in network._CASE_LABELS
