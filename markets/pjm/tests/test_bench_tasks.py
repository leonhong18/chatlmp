"""`bench/tasks-pjm.yaml` and `bench/tasks-pjm-docs.yaml` are valid: each task's truth runs on the synthetic world and each
expected path resolves."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
BENCH = ROOT / "bench" / "tasks-pjm.yaml"
DOCS_BENCH = ROOT / "bench" / "tasks-pjm-docs.yaml"
CORE_TASKS = yaml.safe_load(BENCH.read_text())["tasks"]
DOCS_TASKS = yaml.safe_load(DOCS_BENCH.read_text())["tasks"]
TASKS = CORE_TASKS + DOCS_TASKS


def test_two_to_four_tasks_with_the_core_format():
    doc = yaml.safe_load(BENCH.read_text())
    assert doc["version"] == 1 and doc["system"].strip()
    assert 2 <= len(CORE_TASKS) <= 4
    for t in CORE_TASKS:
        assert t["prompt"].strip() and t["answer"] and t["truth"] and t["expect"], t["id"]


def test_the_docs_tasks_share_the_format_and_carry_a_rubric():
    doc = yaml.safe_load(DOCS_BENCH.read_text())
    assert doc["version"] == 1 and doc["system"] == yaml.safe_load(BENCH.read_text())["system"]
    assert not {t["id"] for t in CORE_TASKS} & {t["id"] for t in DOCS_TASKS}
    for t in DOCS_TASKS:
        assert t["prompt"].strip() and t["answer"] and t["truth"] and t["expect"] and t["rubric"], t["id"]


def _resolve(doc, path: str):
    node = doc
    for part in path.split("."):
        node = node[int(part)] if part.isdigit() else node[part]
    return node


@pytest.mark.parametrize("task", TASKS, ids=lambda t: t["id"])
def test_truth_runs_and_paths_resolve(task, env):
    docs = {}
    for step in task["truth"]:
        p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *step["argv"]], capture_output=True, text=True, env=env,
                           timeout=180, stdin=subprocess.DEVNULL)
        assert p.returncode == 0, p.stdout[-1000:]
        docs[step["name"]] = json.loads(p.stdout)
    for key, spec in task["expect"].items():
        name, _, rest = spec["path"].partition(".")
        v = _resolve(docs[name], rest)
        assert v is not None and (not isinstance(v, str) or v), (key, spec)
