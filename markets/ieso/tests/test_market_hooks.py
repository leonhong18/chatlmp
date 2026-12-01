"""What this package gives the shared engine through `MarketData` and the ladder: IESO's statements and next steps on the
generic ops (`notes`, `next_steps`), its own reasons for an empty read (`no_data_reason`), its three price sources with the
day-ahead file the default, and what is readable but incomplete reported with the read (`Read`). Real CLI processes over a
synthetic world; nothing here comes from a real file."""
from __future__ import annotations

import json
import shlex
import subprocess
import sys
from datetime import date

import pytest

import kit
from chatlmp_markets.data import Read, unread

from chatlmp_ieso.backcast.run import run
from chatlmp_ieso.data.market_data import IesoData
from chatlmp_ieso.notes import NEXT_STEPS, OP_STATEMENTS, STATEMENTS
from chatlmp_ieso.reports import ATTRIBUTION

DAY = "2026-11-06"
DAYS = [date.fromisoformat(d) for d in (DAY, "2026-11-07", "2026-11-08")]
RT_PROCESS = "rt_lmp"
INTERTIE = "da_intertie_lmp"
TIME_OUT = 180
GENERIC = sorted(n for n in OP_STATEMENTS if n.startswith("markets."))


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    root = tmp_path_factory.mktemp("hooks-world")
    kit.write_world(root)
    return root


def cli(files, tmp_path, *argv):
    env = kit.env(files, CHATLMP_AGENT_DATA=str(tmp_path / "agent"))
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *argv], capture_output=True, text=True, env=env,
                       timeout=TIME_OUT, stdin=subprocess.DEVNULL)
    return p.returncode, json.loads(p.stdout.strip().splitlines()[-1])


def ok(files, tmp_path, *argv) -> dict:
    code, out = cli(files, tmp_path, *argv)
    assert code == 0, out
    return out


def refused(files, tmp_path, want, *argv) -> dict:
    code, out = cli(files, tmp_path, *argv)
    assert code == want, out
    return out["error"]


# ---- notes and next steps -------------------------------------------------------------------------------------------
def test_every_statement_of_a_generic_op_comes_from_the_hook():
    d = IesoData()
    assert all(list(d.notes(op)) == [STATEMENTS[k] for k in OP_STATEMENTS[op]] for op in GENERIC)
    assert not d.notes("markets.nodes")


@pytest.mark.parametrize("op,argv", [("markets.decompose", ["--day", DAY, "--limit", "1"]),
                                     ("markets.constraints", ["--day", DAY]),
                                     ("markets.params", ["--prefix", "caps.", "--limit", "1"]),
                                     ("markets.losses", ["--limit", "1"])])
def test_a_result_carries_its_statements_in_full(world, tmp_path, op, argv):
    out = ok(world, tmp_path, *op.split("."), "--market", "ieso", *argv)
    assert out["market_notes"] == [STATEMENTS[k] for k in OP_STATEMENTS[op]]
    assert out["credit"] == ATTRIBUTION  # IESO's notice, verbatim, at the top level (`IesoData.credit`)


def test_table_output_shows_iesos_notice(world, tmp_path):
    """The notice IESO's terms require is printed whole by `--format table`, where `market_notes` is cut."""
    env = kit.env(world, CHATLMP_AGENT_DATA=str(tmp_path / "agent"))
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", "markets", "decompose", "--market", "ieso", "--day", DAY,
                        "--limit", "1", "--format", "table"], capture_output=True, text=True, env=env, timeout=TIME_OUT,
                       stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stdout[-1500:] + p.stderr[-1500:]
    assert ATTRIBUTION in p.stdout


def test_the_market_guide_carries_every_statement(world, tmp_path):
    out = ok(world, tmp_path, "markets", "guide", "--market", "ieso")
    text = json.dumps(out)
    for op in GENERIC:
        assert all(json.dumps(STATEMENTS[k])[1:-1] in text for k in OP_STATEMENTS[op]), op


@pytest.mark.parametrize("line", sorted({x for lines in NEXT_STEPS.values() for x in lines}))
def test_every_next_step_is_runnable(line):
    words = shlex.split(line)
    if words[:2] == ["python", "-m"]:
        assert words[2] == "chatlmp_ieso.guide"
        return
    code = ("import sys\nfrom chatlmp.agent.cli import _rewrite, build_parser\nprint(build_parser().parse_args(_rewrite(sys.argv[1:]))._op)")
    p = subprocess.run([sys.executable, "-c", code, *words[1:]], capture_output=True, text=True, env=kit.env(None),
                       timeout=TIME_OUT, stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stderr[-2000:]


def test_next_steps_reach_the_generic_ops_help():
    code = ("import contextlib, io, sys\nfrom chatlmp.agent.cli import main\nbuf = io.StringIO()\n"
            "with contextlib.redirect_stdout(buf):\n    main(['markets', 'decompose', '--help'])\nprint(buf.getvalue())")
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=kit.env(None), timeout=TIME_OUT,
                       stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stderr[-2000:]
    assert "for ieso: chatlmp ieso interties" in p.stdout


def test_nothing_is_appended_to_a_generic_op():
    """The shared op stays as the engine wrote it: its examples name no IESO statement."""
    code = ("import json\nfrom chatlmp.agent.ops import registry\n"
            "print(json.dumps({n: o.examples for n, o in registry().items() if n.startswith('markets.')}))")
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=kit.env(None), timeout=TIME_OUT,
                       stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stderr[-2000:]
    assert "IESO:" not in p.stdout


# ---- the market's own reason -----------------------------------------------------------------------------------------
def test_no_files_says_why_in_the_markets_words(tmp_path):
    err = refused(tmp_path / "none", tmp_path, 4, "markets", "decompose", "--market", "ieso")
    assert "chatlmp ieso import" in err["details"]["reason"] and "files folder" in err["details"]["reason"]


def test_reasons_by_day(world):
    d = IesoData(world)
    assert "before the renewed market's start" in d.no_data_reason("prices", date(2025, 4, 30))
    assert "did not run" in d.no_data_reason("prices", date(2025, 5, 2))
    assert "did not run" in d.no_data_reason("prices", date(2025, 5, 2), INTERTIE)
    assert "did not run" not in d.no_data_reason("prices", date(2025, 5, 2), RT_PROCESS)  # real time ran
    assert "only for a limited time" in d.no_data_reason("prices", date(2026, 1, 5))
    assert "CHATLMP_IESO_NODES" in d.no_data_reason("nodes_dir")  # where the registry comes from


def test_an_intertie_day_without_its_energy_file_names_the_join(tmp_path):
    kit.write_world(tmp_path)
    (tmp_path / "PUB_DAHourlyEnergyLMP_20261106_v1.csv").unlink()
    assert "DAHourlyEnergyLMP" in IesoData(tmp_path).no_data_reason("prices", DAYS[0], INTERTIE)


def test_a_recent_day_is_refused_with_the_shadow_price_lag(tmp_path):
    root = tmp_path / "w"
    import synthetic_backcast as W

    W.write(root, shadow=False)
    err = refused(root, tmp_path, 4, "markets", "constraints", "--market", "ieso", "--day", DAY)
    assert "at least 5 calendar days" in err["details"]["reason"] and "at least 5 calendar days" in err["message"]


def test_the_reasons_tables_exist():
    """The rows the reasons read exist in the table."""
    from chatlmp_ieso.market import table

    t = table()
    assert t.history("timeline.time_base") and t.history("timeline.dam_failed_trade_dates")
    assert t.history("data_terms.shadow_price_lag_days")


# ---- three price sources, day-ahead the default ------------------------------------------------------------------------
def test_the_market_lists_its_sources_and_default(world, tmp_path):
    m = ok(world, tmp_path, "markets", "list", "--market", "ieso")
    row = m["markets"][0] if "markets" in m else m
    assert row["price_sources"] == ["da_lmp", RT_PROCESS, INTERTIE] and row["default_source"] == "da_lmp"


@pytest.mark.parametrize("source", [None, "da_lmp", RT_PROCESS, INTERTIE])
def test_decompose_reads_each_source_and_the_default_day_ahead(world, tmp_path, source):
    extra = ["--source", source] if source else []
    out = ok(world, tmp_path, "markets", "decompose", "--market", "ieso", "--day", DAY, "--limit", "1", *extra)
    assert out["ok"] and out["source"] == (source or "da_lmp")


def test_constraints_follow_the_source(world, tmp_path):
    da = ok(world, tmp_path, "markets", "constraints", "--market", "ieso", "--day", DAY, "--limit", "200")
    rt = ok(world, tmp_path, "markets", "constraints", "--market", "ieso", "--day", DAY, "--source", RT_PROCESS, "--limit", "200")
    assert da["intervals"] <= 24 < rt["intervals"]


def test_an_intertie_source_has_no_constraint_list_and_says_why(world, tmp_path):
    err = refused(world, tmp_path, 4, "markets", "constraints", "--market", "ieso", "--day", DAY, "--source", INTERTIE)
    assert "internal network" in err["details"]["reason"] and "ieso interties" in err["details"]["reason"]


@pytest.mark.parametrize("source", ["da_lmp", RT_PROCESS, INTERTIE])
def test_the_backcast_scores_each_source(world, tmp_path, source):
    out = ok(world, tmp_path, "markets", "backcast", "--market", "ieso", "--rung", "E0", "--start", DAY, "--days", "3",
             "--source", source)
    assert out["ok"] and out["source"] == source and out["days"] == [d.isoformat() for d in DAYS]


def test_real_time_e1_reads_real_time_constraints(world, tmp_path):
    out = ok(world, tmp_path, "markets", "backcast", "--market", "ieso", "--rung", "E1", "--start", DAY, "--days", "1",
             "--source", RT_PROCESS)
    assert out["source"] == RT_PROCESS and out["days"] == [DAY]


def test_a_source_the_market_does_not_list_is_refused(world, tmp_path):
    err = refused(world, tmp_path, 2, "markets", "decompose", "--market", "ieso", "--source", "nope")
    assert "rt_lmp" in err["fix"]


def test_hash_extra_stamps_what_a_named_source_reads(world):
    code = """
import json
from chatlmp.agent.ops import get
from chatlmp_markets import testing as shared
inputs = {"market": "ieso", "day": "2026-11-06", "source": "rt_lmp"}
print(json.dumps({n: shared.uncovered_reads(get(n), {**inputs, "limit": 1}, "ieso")
                  for n in ("markets.decompose", "markets.constraints", "markets.losses", "markets.sf")}))
"""
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=kit.env(world), timeout=TIME_OUT,
                       stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stderr[-2000:]
    assert not any(json.loads(p.stdout.strip().splitlines()[-1]).values())


# ---- what the adapters noticed, with the read ----------------------------------------------------------------------
def test_a_complete_day_has_no_findings(world):
    d = IesoData(world)
    assert not isinstance(d.prices(DAYS[0], RT_PROCESS), Read)
    assert not isinstance(d.constraints(DAYS[0], price_source=RT_PROCESS), Read)


def test_a_real_time_day_missing_hours_says_so(tmp_path):
    kit.write_world(tmp_path)
    for he in (3, 4):
        (tmp_path / f"PUB_RealtimeEnergyLMP_20261106{he:02d}_v12.csv").unlink()
    frame, issues = unread(IesoData(tmp_path).prices(DAYS[0], RT_PROCESS))
    assert len(frame) and len(issues) == 1 and "[3, 4]" in issues[0]
    out = ok(tmp_path, tmp_path, "markets", "decompose", "--market", "ieso", "--day", DAY, "--source", RT_PROCESS, "--limit", "1")
    assert any("[3, 4]" in x for x in out["issues"])


def test_a_version_still_being_filled_is_a_finding(tmp_path):
    kit.write_world(tmp_path)
    name = "PUB_RealtimeEnergyLMP_2026110601_v12.csv"
    lines = (tmp_path / name).read_bytes().decode("utf-8").split("\r\n")
    head = next(i for i, x in enumerate(lines) if x.startswith("Delivery") or "Interval" in x)
    col = lines[head].split(",").index("Interval")
    kept = lines[: head + 1] + [x for x in lines[head + 1:] if x and int(x.split(",")[col]) <= 6]
    (tmp_path / name).write_bytes("\r\n".join([*kept, ""]).encode("utf-8"))
    _, issues = unread(IesoData(tmp_path).prices(DAYS[0], RT_PROCESS))
    assert len(issues) == 1 and "[1]" in issues[0] and "being filled" in issues[0]


def test_missing_real_time_constraint_versions_are_a_finding(tmp_path):
    kit.write_world(tmp_path)
    (tmp_path / "PUB_RealtimeConstrShadowPrices_20261106_v5.xml").unlink()
    frame, issues = unread(IesoData(tmp_path).constraints(DAYS[0], price_source=RT_PROCESS))
    assert len(frame) and "23 of 24" in issues[0]
    out = ok(tmp_path, tmp_path, "markets", "constraints", "--market", "ieso", "--day", DAY, "--source", RT_PROCESS)
    assert any("23 of 24" in x for x in out["issues"])


def test_the_ladder_run_keeps_the_findings(tmp_path):
    kit.write_world(tmp_path)
    (tmp_path / "PUB_RealtimeEnergyLMP_2026110603_v12.csv").unlink()
    r = run("E0", IesoData(tmp_path), source=RT_PROCESS, days=[DAYS[0]])
    assert r.days == [DAYS[0]] and any("[3]" in x for x in r.issues)
