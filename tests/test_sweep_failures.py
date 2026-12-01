"""Sweeps that fail say so: a sweep with no solved scenario exits non-zero, its results name the failure instead of
"still running", the results SQL shows only the run's own views, and a spec naming a group of commands is refused as
one that cannot be swept."""
import json
import shutil
from pathlib import Path

import pytest

from chatlmp.agent import jobs, store
from chatlmp.agent import sweep as S
from chatlmp.agent.errors import AgentError
from chatlmp.agent.ops import run_op


def _spec(name: str, edit: str, values: list, command: str = "dc", metrics=("summary.losses_mw",)) -> dict:
    return {"name": name, "case": "ieee118", "command": command, "edits": [edit],
            "parameters": {"x": {"values": values}}, "metrics": list(metrics)}


def test_a_scenario_0_that_names_nothing_stops_the_sweep(ieee118, capsys, tmp_path):
    """`load_scale area=99` on a one-area case: every scenario failed with not_found, yet the sweep exited 0 as `done`.
    The first scenario's not_found now stops it, with the code `tune run` gives the same edit (exit 3)."""
    spec = _spec("g5-area-99", "load_scale area=99 factor=$x", [1.0, 1.1])
    with pytest.raises(AgentError) as e:
        jobs.submit("sweep.run", {"spec": spec})
    assert e.value.code == "not_found" and "area 99" in e.value.message, e.value.message
    jid = e.value.details["job"]
    assert jobs.status(store.find_run(jid))["state"] == "failed"
    from chatlmp.agent import cli

    p = tmp_path / "g5-area-99.json"
    p.write_text(json.dumps({**spec, "parameters": {"x": {"values": [1.2, 1.3]}}}))
    assert cli.main(["sweep", "run", str(p)]) == 3
    capsys.readouterr()


def test_a_sweep_where_every_scenario_failed_exits_with_their_error(ieee118):
    """Scenario 0 fails for a reason a later scenario need not share (an infeasible OPF), so the sweep runs on; when
    no scenario solved at all, the run is an error, not `ok: 0` with exit 0."""
    spec = _spec("g5-all-infeasible", "load_scale area=1 factor=$x", [2.5, 3.0], command="opf",
                 metrics=("summary.cost",))
    with pytest.raises(AgentError) as e:
        jobs.submit("sweep.run", {"spec": spec})
    assert e.value.code == "solve_failed" and "every scenario failed" in e.value.message, e.value.message
    d = store.find_run(e.value.details["job"])
    assert jobs.status(d)["state"] == "failed"
    # the failed rows are still there to read
    r = run_op("sweep.results", {"id": d.name, "sql": "select status, error from scenarios order by scenario"})
    assert [x["status"] for x in r["rows"]] == ["failed", "failed"]


def test_a_failed_sweep_with_no_rows_reports_its_error_not_pending(ieee118):
    """A metric the solve lacks stops the sweep at scenario 0; `sweep results` and `sweep summarize` then said
    "still running, poll again" (exit 6) for ever."""
    spec = _spec("g5-nosuch", "load_scale area=1 factor=$x", [1.0, 1.1], metrics=("summary.nosuch",))
    with pytest.raises(AgentError) as e:
        jobs.submit("sweep.run", {"spec": spec})
    jid = e.value.details["job"]
    for op in ("sweep.results", "sweep.summarize"):
        with pytest.raises(AgentError) as e:
            run_op(op, {"id": jid})
        assert e.value.code == "invalid_input" and "summary.nosuch" in e.value.message, (op, e.value.message)
    d = store.find_run(jid)
    doc = jobs.read(d)
    try:
        jobs.write(d, {**doc, "state": "cancelled", "error": None})
        with pytest.raises(AgentError) as e:
            run_op("sweep.results", {"id": jid})
        assert e.value.code == "cancelled" and "resume" in e.value.fix
        jobs.write(d, {**doc, "state": "running", "pid": 999999, "error": None})  # its runner is gone: lost
        with pytest.raises(AgentError) as e:
            run_op("sweep.summarize", {"id": jid})
        assert e.value.code == "cancelled"
    finally:
        jobs.write(d, doc)


@pytest.fixture(scope="module")
def mixed(ieee118):
    """A sweep whose scenario 1 fails (no area 7) while scenario 0 solves."""
    spec = {"name": "g5-mixed", "case": "ieee118", "command": "dc", "edits": ["load_scale area=$a factor=1.01"],
            "parameters": {"a": {"values": [1, 7]}}, "metrics": ["summary.losses_mw"], "record": ["bus.va"]}
    out, done = jobs.submit("sweep.run", {"spec": spec})
    assert done
    return out


def test_a_scenarios_error_keeps_its_fix(mixed):
    assert (mixed["ok"], mixed["failed"]) == (1, 1)
    err = mixed["errors"][0]["error"]
    assert err.startswith("not_found: ") and "fix:" in err, err
    r = run_op("sweep.results", {"id": mixed["run"], "sql": "select error from scenarios where status = 'failed'"})
    assert "fix:" in r["rows"][0]["error"]


def test_results_sql_shows_only_the_runs_views(mixed):
    run = mixed["run"]
    d = Path(mixed["job"]["dir"])
    names = {x["name"] for x in run_op("sweep.results", {"id": run, "sql": "show tables"})["rows"]}
    assert names == {"scenarios", "bus_va"}, names
    for sql in ("select * from __scenarios_0", "select * from __bus_va_0"):
        with pytest.raises(AgentError) as e:
            run_op("sweep.results", {"id": run, "sql": sql})
        assert e.value.code == "invalid_input"
    # parts left beside the merged tables (a crash during consolidation): still one row per scenario, still no
    # internal tables, and the views stay de-duplicated
    (d / "parts").mkdir(exist_ok=True)
    for f in d.glob("*.parquet"):
        shutil.copy(f, d / "parts" / f"{f.stem}-1.parquet")
    try:
        names = {x["name"] for x in run_op("sweep.results", {"id": run, "sql": "show tables"})["rows"]}
        assert names == {"scenarios", "bus_va"}, names
        assert run_op("sweep.results", {"id": run, "sql": "select count(*) n from scenarios"})["rows"][0]["n"] == 2
        n = run_op("sweep.results", {"id": run, "sql": "select count(*) n from bus_va"})["rows"][0]["n"]
        assert n == 118
    finally:
        shutil.rmtree(d / "parts", ignore_errors=True)


def test_results_sql_errors_quote_what_the_user_wrote(mixed):
    run = mixed["run"]
    with pytest.raises(AgentError) as e:
        run_op("sweep.results", {"id": run, "sql": "INSTALL httpfs"})
    assert "INSTALL" in e.value.message and "LOAD" not in e.value.message, e.value.message
    with pytest.raises(AgentError) as e:
        run_op("sweep.results", {"id": run, "sql": "select nope from scenarios"})
    assert "nope" in e.value.message and "_q" not in e.value.message and "count(*)" not in e.value.message, \
        e.value.message
    # the sandbox is as strict as before: no file reads, no writes
    for sql in ("select * from read_csv('/etc/hosts')", "copy (select 1) to 'x.csv'", "attach 'x.db' as x"):
        with pytest.raises(AgentError) as e:
            run_op("sweep.results", {"id": run, "sql": sql})
        assert e.value.code == "invalid_input", sql


@pytest.mark.parametrize("command", ["sweep", "tune", "jobs"])
def test_a_spec_naming_a_group_of_commands_cannot_be_swept_or_tuned(command):
    """`command: sweep` was refused as "unknown command" with a list of every op."""
    from chatlmp.agent import tune

    with pytest.raises(AgentError) as e:
        S.load_spec(_spec("g5-group", "load_scale area=1 factor=$x", [1.0], command=command))
    assert e.value.code == "invalid_input" and "cannot be swept" in e.value.message, e.value.message
    with pytest.raises(AgentError) as e:
        tune.load_spec({"name": "x", "case": "ieee118", "command": command, "edits": ["load_scale area=1 factor=$x"],
                        "parameters": {"x": {"bounds": [1, 2]}}, "objective": {"minimize": "summary.losses_mw"}})
    assert e.value.code == "invalid_input" and "cannot tune over" in e.value.message, e.value.message


def test_a_group_with_solves_in_it_names_them():
    with pytest.raises(AgentError) as e:
        S.load_spec(_spec("g5-sens", "load_scale area=1 factor=$x", [1.0], command="sens"))
    assert e.value.code == "invalid_input" and "sens.fd" in e.value.message, e.value.message
