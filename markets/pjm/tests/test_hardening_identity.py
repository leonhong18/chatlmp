"""The same request across processes (a cross-process same-request test for `markets.backcast`, after the core's
identity suite). Processes released together and an MCP server asking the same thing: the outcome is one answer, the
store holds each hour once, and repeats answer from it. `markets.backcast` is one run and one job across processes
under different hash seeds, the bar the base's canonical `market_stamp` meets."""
from __future__ import annotations

import shutil

import pandas as pd
import pytest

import core_suite

pytestmark = pytest.mark.hardening
procs = core_suite.load("agent_procs")
Box, check_cli, released, tool_error = procs.Box, procs.check_cli, procs.released, procs.tool_error
DAY = "2026-08-04"
BC = ("markets", "backcast", "--market", "pjm", "--rung", "E2", "--days", "3", "--start", DAY)
RES = ("pjm", "reserves", "--day", DAY)
PROCESSES = 5


def _untimed(doc: dict) -> dict:
    return {k: doc[k] for k in ("market", "rung", "days", "ok", "bars", "scores", "notes") if k in doc}


def test_pjm_reserves_is_one_run_across_processes(tmp_path, env):
    box = Box(tmp_path, env)
    recs = released(box, [(*RES, "--detach")] * PROCESSES)
    docs = [check_cli(r, {0}) for r in recs]
    assert len({d["job"] for d in docs}) == 1, [d["job"] for d in docs]
    assert len(box.run_dirs()) == 1


@pytest.mark.parametrize("args", [("pjm", "contingency-graph"), ("pjm", "contingency-graph", "--limit", "1")])
def test_contingency_graph_is_one_run_in_fresh_processes(tmp_path, env, args):
    box = Box(tmp_path, env)
    runs = {check_cli(box.cli(*args), {0})["provenance"]["run"] for _ in range(2)}
    runs.add(check_cli(box.cli("pjm", "contingency-graph"), {0})["provenance"]["run"])
    assert len(runs) == 1, runs


def test_a_changed_file_is_a_new_run(tmp_path, env):
    root = tmp_path / "w"
    shutil.copytree(env["CHATLMP_PJM_ARCHIVE"], root)
    e = {**env, "CHATLMP_PJM_ARCHIVE": str(root)}
    box = Box(tmp_path / "box", e)
    first = check_cli(box.cli(*RES), {0})["provenance"]["run"]
    f = root / "da_reserve_market_results.csv"
    text = f.read_text()
    f.write_text(text.rstrip("\n") + "\n" + text.splitlines()[-1] + "\n")
    assert check_cli(box.cli(*RES), {0})["provenance"]["run"] != first


@pytest.mark.parametrize("rung", ["E0", "E2"])
def test_markets_backcast_same_request_from_many_processes_agrees(tmp_path, env, rung, monkeypatch):
    """Every process and an MCP server end at the same answer under one job id, and the store holds each hour once."""
    res = tmp_path / "res"
    box = Box(tmp_path / "box", {**env, "CHATLMP_PJM_RESULTS": str(res)})
    args = ("markets", "backcast", "--market", "pjm", "--rung", rung, "--days", "3", "--start", DAY)
    m = box.mcp()
    try:
        m.init()
        mcp_args = {"market": "pjm", "rung": rung, "days": 3, "start": DAY, "wait_s": 240}
        msg = m.call_msg("markets_backcast", mcp_args)
        recs = released(box, [args] * PROCESSES, then=lambda: m.send(msg), timeout=240)
        docs = [check_cli(r, {0}) for r in recs]
        reply = m.collect([msg["id"]], timeout=240)[msg["id"]]
    finally:
        m.close()
    m.check_stream()
    assert tool_error(reply) is None
    all_docs = [_untimed(d) for d in docs] + [_untimed(reply["result"]["structuredContent"])]
    assert all(d == all_docs[0] for d in all_docs[1:]), "the same request gave different answers"
    assert all_docs[0]["days"] == [DAY, "2026-08-05", "2026-08-06"]
    assert len(box.run_dirs()) == 1, "the same request made more than one job"
    if rung == "E2":
        for f in (res / "inferred").glob("*.parquet"):
            frame = pd.read_parquet(f)
            assert frame["hour"].is_unique, f.name  # each hour once, however many processes re-cleared it
            assert frame["stamp"].nunique() == 1, f.name
        assert not list((res / "inferred").glob(".*.tmp"))


def test_markets_backcast_same_request_is_one_run_and_job_across_processes(tmp_path, env):
    """Different hash seeds, so a digest that followed a set's order (what a market holds) could not pass."""
    box = Box(tmp_path, env)
    args = ("markets", "backcast", "--market", "pjm", "--rung", "E0", "--days", "3", "--start", DAY)
    docs = []
    for seed in ("1", "2", "3"):
        box.env["PYTHONHASHSEED"] = seed
        docs.append(check_cli(box.cli(*args), {0}))
    assert len({d["provenance"]["run"] for d in docs}) == 1, [d["provenance"]["run"] for d in docs]
    assert len(box.run_dirs()) == 1, "the same request made more than one job"
