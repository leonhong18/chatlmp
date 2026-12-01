"""A `markets.backcast` runner SIGKILLed at named points, then resumed (the core's tests/test_agent_crash.py method on this
market's job; docs/hardening.md): at `spp.e2.hour` (an hour about to re-clear, a day half done), at `jobs.result-written`
(the result on disk, its state not recorded) and at `store.replace.job.json` (job.json written, not renamed). The dead
runner reads `lost`, no result is reported as done, and `jobs resume` finishes to the uninterrupted run's scores."""
from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd
import pytest

from conftest import PLUGINS, SANDBOX, sandbox_env

sys.path.insert(0, str(Path(__file__).parent / "hardening"))
import core_suites  # noqa: E402
import world  # noqa: E402

pytestmark = pytest.mark.hardening

RUNNER = "chatlmp.agent.jobs"
BC = ("markets", "backcast", "--market", "spp", "--rung", "E2", "--days", "2")
POINTS = [("spp.e2.hour", 3), ("jobs.result-written", 1), ("store.replace.job.json", 1)]


@pytest.fixture(scope="module")
def arch():
    return world.build(SANDBOX / "crash-world")


def env_for(root: Path, arch: Path) -> dict:
    return sandbox_env(CHATLMP_PLUGINS=PLUGINS, CHATLMP_SPP_FILES=str(arch), CHATLMP_DATA=str(root / "data"))


def scores(doc: dict):
    return {"days": doc["days"], "rung": doc["rung"], "variant": doc["variant"], "scores": doc["scores"]}


@pytest.fixture(scope="module")
def reference(tmp_path_factory, arch):
    """The uninterrupted run, in a store of its own."""
    ap = core_suites.load("agent_procs")
    root = tmp_path_factory.mktemp("ref")
    box = ap.Box(root / "box", env_for(root, arch))
    doc = ap.check_cli(box.cli(*BC, "--wait-s", "300"), {0})
    return scores(doc)


def _parquet_ok(root: Path):
    parts = list((root / "data" / "spp" / "backcast").rglob("*.parquet"))  # files.results_dir()
    for p in parts:
        pd.read_parquet(p)  # a torn file raises
    return parts


@pytest.mark.parametrize("point,hit", POINTS, ids=[p[0] for p in POINTS])
def test_a_runner_killed_at_a_point_resumes_to_the_uninterrupted_result(point, hit, tmp_path, arch, reference, monkeypatch):
    ap = core_suites.load("agent_procs")
    box = ap.Box(tmp_path / "box", env_for(tmp_path, arch))
    hooks = box.hook({"main": RUNNER, "pause": {point: hit}})
    h = ap.check_cli(box.cli(*BC, "--detach"), {0})
    jid = h["job"] if isinstance(h["job"], str) else h["job"]["id"]
    pid = ap.reached(hooks, point)
    ap.kill(pid)
    box.unhook()
    monkeypatch.setenv("CHATLMP_AGENT_DATA", str(box.store))
    st = ap.check_cli(box.cli("jobs", "status", jid), {0})
    assert st["state"] == "lost", st
    r = box.cli("jobs", "results", jid)
    assert r["code"] == 7 and ap.check_cli(r)["error"]["code"] == "cancelled", r["stdout"][:500]
    ap.audit_store(box, monkeypatch, temp_ok=True)
    _parquet_ok(tmp_path)  # every stored day whole: a reader never sees a torn file

    out = ap.check_cli(box.cli("jobs", "resume", jid, "--wait-s", "300"), {0})
    assert out["job"]["id"] == jid and out["job"]["state"] == "done", out["job"]
    res = ap.check_cli(box.cli("jobs", "results", jid), {0})
    assert scores(res) == reference
    assert _parquet_ok(tmp_path)
    ap.audit_store(box, monkeypatch, temp_ok=True)


def test_resume_keeps_a_finished_day_and_clears_only_the_rest(tmp_path, arch, reference, monkeypatch):
    """Killed in day two's hours: day one is stored, and the resume re-clears only day two. A full restart would rewrite it."""
    ap = core_suites.load("agent_procs")
    box = ap.Box(tmp_path / "box", env_for(tmp_path, arch))
    hooks = box.hook({"main": RUNNER, "pause": {"spp.e2.hour": 30}})  # past the 24 hours of day one
    h = ap.check_cli(box.cli(*BC, "--detach"), {0})
    jid = h["job"] if isinstance(h["job"], str) else h["job"]["id"]
    ap.kill(ap.reached(hooks, "spp.e2.hour"))
    box.unhook()
    kept = _parquet_ok(tmp_path)
    assert len(kept) == 1, f"expected day one stored, found {kept}"
    before = kept[0].stat().st_mtime_ns
    assert ap.check_cli(box.cli("jobs", "resume", jid, "--wait-s", "300"), {0})["job"]["state"] == "done"
    assert scores(ap.check_cli(box.cli("jobs", "results", jid), {0})) == reference
    assert kept[0].stat().st_mtime_ns == before, "the resume re-cleared the finished day"
    assert len(_parquet_ok(tmp_path)) == 2


def test_a_foreground_job_killed_leaves_a_clean_store(tmp_path, arch, monkeypatch):
    """The CLI process runs a foreground E0 itself; killed at the result point it reads `lost`, and a later call is fine."""
    ap = core_suites.load("agent_procs")
    box = ap.Box(tmp_path / "box", env_for(tmp_path, arch))
    hooks = box.hook({"main": "chatlmp.agent.cli", "pause": {"jobs.result-written": 1}})
    proc = box.start("markets", "backcast", "--market", "spp", "--rung", "E0", "--days", "1", "--wait-s", "300")
    pid = ap.reached(hooks, "jobs.result-written", proc=proc)
    jid = next(d.name for d in box.run_dirs())
    ap.kill(pid)
    proc.communicate(timeout=30)
    box.unhook()
    assert ap.check_cli(box.cli("jobs", "status", jid), {0})["state"] == "lost"
    again = ap.check_cli(box.cli("markets", "backcast", "--market", "spp", "--rung", "E0", "--days", "1", "--wait-s", "120"), {0})
    assert again["rung"] == "E0" and again["ok"] is True
