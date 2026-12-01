"""The test-only pause hook (`chatlmp.agent.testhooks`, docs/testing.md "The agent hardening suites") never outlives the
test that set it.

Job runners are started detached on purpose (`agent/jobs.py`, `start_new_session=True`), so a runner held at a pause
point whose test died before releasing it (a failed assertion, a wait that timed out under load, a killed pytest) was
re-parented to PID 1 and polled for `<point>.go` forever. A paused process now gives up and exits once its pause folder
is gone, once the process that set the pause (the spec's `owner`) is gone, or after the spec's `pause_s` (default
`testhooks.PAUSE_S`, longer than any test's own wait on a pause)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time

import pytest

from agent_procs import Box, check_cli, kill, reached

pytestmark = [pytest.mark.hardening, pytest.mark.cases("ieee118")]

RUNNER = "chatlmp.agent.jobs"
POINT = "store.replace.job.json"  # the runner's first rewrite of job.json
GONE_WITHIN = 10.0  # seconds: "by itself within a few seconds", with room for a loaded machine


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _gone_within(pid: int, seconds: float) -> bool:
    end = time.time() + seconds
    while time.time() < end:
        if not _alive(pid):
            return True
        time.sleep(0.05)
    return not _alive(pid)


def _paused_runner(box: Box, spec: dict) -> tuple[int, str]:
    """A detached N-1 runner held at POINT; the submitting CLI has exited, so nothing but the hook holds it."""
    hooks = box.hook({"main": RUNNER, "pause": {POINT: 1}, **spec})
    jid = check_cli(box.cli("n1", "--case", "ieee118", "--ac-top-k", "1", "--limit", "3", "--detach"), {0})["job"]
    return reached(hooks, POINT), jid


def test_a_paused_runner_exits_once_its_pause_folder_is_gone(tmp_path, env):
    """The test's tmp_path went (pytest's basetemp rotation keeps only the last three): the runner exits by itself, and
    the job reads lost (its run lock went with the process)."""
    box = Box(tmp_path / "box", env)
    pid, jid = _paused_runner(box, {})
    try:
        shutil.rmtree(box.root / "hooks")
        assert _gone_within(pid, GONE_WITHIN), f"runner {pid} still paused {GONE_WITHIN} s after its pause folder went"
    finally:
        kill(pid)  # ours either way: never leave it behind
    box.unhook()
    assert check_cli(box.cli("jobs", "status", jid), {0})["state"] == "lost"


def test_a_paused_runner_exits_once_the_test_that_paused_it_is_gone(tmp_path, env):
    """The process that set the pause (a killed pytest, here a stand-in we kill) is gone: the runner exits by itself."""
    owner = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"], env=env)
    box = Box(tmp_path / "box", env)
    try:
        pid, jid = _paused_runner(box, {"owner": owner.pid})
        try:
            owner.kill()
            owner.wait(timeout=30)
            assert _gone_within(pid, GONE_WITHIN), f"runner {pid} still paused {GONE_WITHIN} s after its owner went"
        finally:
            kill(pid)
    finally:
        if owner.poll() is None:
            owner.kill()
            owner.wait(timeout=30)
    assert (box.root / "hooks").is_dir()  # the folder stayed: the owner alone ended the wait
    box.unhook()
    assert check_cli(box.cli("jobs", "status", jid), {0})["state"] == "lost"


def _held(tmp_path, env, spec: dict, release: bool = False) -> subprocess.CompletedProcess:
    """A bare process paused at `p` (no `main`: any process), released or not, run to its end (or 60 s)."""
    d = tmp_path / "hooks"
    d.mkdir()
    if release:
        (d / "p.go").touch()
    (tmp_path / "hooks.json").write_text(json.dumps({"dir": str(d), "pause": {"p": 1}, **spec}))
    code = "from chatlmp.agent import testhooks; testhooks.at('p'); print('went on')"
    return subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60,
                          env=dict(env, CHATLMP_TEST_HOOKS=str(tmp_path / "hooks.json")))


def test_a_pause_gives_up_after_its_limit(tmp_path, env):
    """Folder and owner both still there, nothing releases it: the pause ends after `pause_s` with exit 75, the
    process never going on past the point (as if killed there)."""
    t = time.time()
    p = _held(tmp_path, env, {"owner": os.getpid(), "pause_s": 1})
    assert p.returncode == 75 and "went on" not in p.stdout, (p.returncode, p.stdout, p.stderr)
    assert "p" in p.stderr and time.time() - t < 30


def test_a_released_pause_goes_on(tmp_path, env):
    """The ordinary path is unchanged: `<point>.go` lets the process go on."""
    p = _held(tmp_path, env, {"owner": os.getpid()}, release=True)
    assert p.returncode == 0 and p.stdout.strip() == "went on", (p.returncode, p.stdout, p.stderr)


def test_the_default_limit_is_longer_than_any_tests_wait_on_a_pause():
    """The longest wait a test makes on a held pause today is 300 s (`tests/test_agent_stress.py`)."""
    from chatlmp.agent import testhooks

    assert testhooks.PAUSE_S >= 2 * 300
