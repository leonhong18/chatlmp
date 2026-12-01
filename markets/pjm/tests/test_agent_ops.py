"""PJM's agent ops held to the core's agent contract (docs/agents.md "Output conventions"; `agent_procs.check_cli`, used
unchanged), as processes on the synthetic world, and the generic `markets.*` ops with `--market pjm`. The hardening suites
exercise the same ops under load and crashes; this is the one-call-at-a-time contract.

The reader ops are held to: examples and `next`, an output model and valid schemas, refusals with reasons and the fill
path (no files folder, no file, bad day), `partial` on cancellation, `side_effects` false, `hash_extra` over the vintages
read, a provenance block naming what is inferred. `pjm.import` declares its side effects (tests/test_import.py runs it).
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

import core_suite
from chatlmp_pjm import files as F, guidance
from conftest import ENV, PLUGINS, SANDBOX, sandbox_env

OPS = ["pjm.contingency-graph", "pjm.reserves"]
DAY = "2026-08-04"
ARCHIVE = "CHATLMP_PJM_ARCHIVE"
RT5, RT60, DA = "rt_fivemin_hrl_lmps", "rt_hrl_lmps", "da_hrl_lmps"
procs = core_suite.load("agent_procs")
check_cli = procs.check_cli


def run(env: dict, *args: str, timeout: float = 300) -> dict:
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *args], capture_output=True, text=True, env=env,
                       timeout=timeout, stdin=subprocess.DEVNULL)
    return {"argv": ["chatlmp", *args], "code": p.returncode, "stdout": p.stdout, "stderr": p.stderr}


def probe(env: dict, code: str) -> dict:
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=300,
                       stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stderr[-3000:]
    return json.loads(p.stdout.strip().splitlines()[-1])


@pytest.fixture(scope="module")
def declared(env) -> dict:
    return probe(env, r"""
import json, io, contextlib
from jsonschema import Draft202012Validator
from chatlmp.agent.cli import main
from chatlmp.agent.ops import owner
from chatlmp.agent.mcp import Server, tool_def
from chatlmp_markets import testing as kit
out = {}
ops = {o.name: o for o in kit.ops_under('pjm.')}
for name, op in ops.items():
    Draft202012Validator.check_schema(op.input_schema()); Draft202012Validator.check_schema(op.output_schema())
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = main([*name.split('.'), '--help'])
    t = tool_def(op)
    out[name] = {'code': code, 'help': buf.getvalue(), 'side_effects': op.side_effects, 'owner': owner(name),
                 'problems': kit.check_op(op), 'long': op.long, 'tool': t['description'], 'schema': op.output_schema()}
out['tools'] = [t['name'] for t in Server(None, all_tools=True).tool_list()]
print(json.dumps(out))
""")


# ---- what each op declares ----------------------------------------------------------------------------------------
@pytest.mark.parametrize("name", OPS)
def test_each_op_has_the_contract_declared(declared, name):
    d = declared[name]
    assert not d["problems"], d["problems"]  # the shared contract: examples that parse to the op, next, output, hash_extra ...
    assert d["owner"] == "pjm" and d["code"] == 0 and d["side_effects"] is False
    assert "examples:\n" in d["help"] and "\nnext:\n" in d["help"]


def test_the_import_op_declares_its_side_effects(declared):
    d = declared["pjm.import"]
    assert not d["problems"], d["problems"]
    assert d["owner"] == "pjm" and d["code"] == 0 and d["side_effects"] is True and not d["long"]
    assert "examples:\n" in d["help"] and "never contacts PJM" in d["help"]


def test_no_new_op_beyond_the_three(declared):
    assert sorted(k for k in declared if k.startswith("pjm.")) == sorted([*OPS, "pjm.import"])
    assert {"pjm_contingency_graph", "pjm_reserves", "pjm_import"} <= set(declared["tools"])


# ---- results on the synthetic world ---------------------------------------------------------------------------------
def test_contingency_graph_result(env, declared):
    doc = check_cli(run(env, "pjm", "contingency-graph", "--station", "ALDERTON", "--q", "L500"), {0})
    Draft202012Validator(declared["pjm.contingency-graph"]["schema"]).validate(doc)
    assert doc["contingencies"] == {"total": 4, "active": 3, "inactive": 1, "equipment": {"CB": 6, "LN": 3, "XF": 1}}
    assert doc["graph"]["edges"] == 2 and doc["graph"]["left_out"] == {"not_exactly_one_line": 1, "inactive": 1}
    assert doc["graph"]["edges_total"] + sum(doc["graph"]["left_out"].values()) == doc["contingencies"]["total"]
    assert doc["station"]["found"] and doc["station"]["neighbours"] == [{"station": "BIRCHVAL", "kv": [230.0]}]
    prov = doc["provenance"]
    assert prov["inferred"] and prov["basis"] == "synthetic" and prov["read"]["file"] == "pjm-contingency-list.xml"
    assert prov["market"]["id"] == "pjm" and prov["tool"]["name"] == "chatlmp"
    assert prov["terms"] == [F.TERMS_CODE]  # read from a file you saved: its terms
    assert "partial" not in doc


def test_contingency_graph_filters(env):
    bykv = check_cli(run(env, "pjm", "contingency-graph", "--kv", "500"), {0})
    assert bykv["graph"]["edges"] == 1 and bykv["graph"]["by_kv"] == {"500": 1}
    gone = check_cli(run(env, "pjm", "contingency-graph", "--station", "NO SUCH"), {0})
    assert gone["station"]["found"] is False


def test_reserves_result(env, declared):
    doc = check_cli(run(env, "pjm", "reserves", "--day", DAY, "--days", "3"), {0})
    assert doc["run"] == "da" and doc["feed"] == "da_reserve_market_results"
    assert doc["days"] == [DAY, "2026-08-05", "2026-08-06"] and not doc["days_without_data"]
    rto = doc["requirement_sets"][0]
    assert rto["set"] == "rto" and rto["locale"] == "PJM_RTO"
    assert {r["id"] for r in rto["requirements"]} >= {"synchronized.rto", "primary.rto", "30min.rto"}
    sync = next(p for p in rto["products"] if p["product"] == "synchronized")
    assert sync["intervals"] == 72 and sync["cap"] == 1700.0 and sync["shortage_intervals"] == 0
    assert sync["price_at_or_above_step1_intervals"] == 0 and sync["price_step2_to_step1_intervals"] == 0
    assert doc["implied_mssc"]["inferred"] is True and doc["implied_mssc"]["mean"] == pytest.approx(150.0 / 1.2)
    assert doc["cascade"] == {"violations": 0, "examples": []}
    assert doc["provenance"]["inferred"] and doc["provenance"]["basis"] == "synthetic"
    Draft202012Validator(declared["pjm.reserves"]["schema"]).validate(doc)


def test_reserves_detach_and_job_flow(env):
    h = check_cli(run(env, "pjm", "reserves", "--day", DAY, "--detach"), {0})
    jid = h["job"]
    wait = check_cli(run(env, "jobs", "wait", jid, "--timeout-s", "120"), {0})
    assert wait["state"] == "done"
    res = check_cli(run(env, "jobs", "results", jid), {0})
    assert res["command"] == "pjm.reserves" and res["days"] == [DAY]


def _reserve_world(tmp_path, env, edit) -> dict:
    """A folder holding the first day of reserve results, each row's cells passed through `edit(cells, cols)`."""
    root = tmp_path / "w"
    root.mkdir()
    head, *lines = (Path(env[ARCHIVE]) / "da_reserve_market_results.csv").read_text().splitlines()
    cols = head.split(",")
    out = [head]
    for line in lines[:48]:
        c = line.split(",")
        edit(c, cols)
        out.append(",".join(c))
    (root / "da_reserve_market_results.csv").write_text("\n".join(out) + "\n")
    return {**env, ARCHIVE: str(root)}


def _sync(doc: dict) -> dict:
    return {x["product"]: x for x in doc["requirement_sets"][0]["products"]}["synchronized"]


def test_shortage_is_published_mw_below_the_requirement_and_cascade_violations_are_flagged(tmp_path, env):
    def edit(c, cols):
        sr = c[cols.index("service")] == "SR"
        c[cols.index("mcp")] = "855.00" if sr else "900.00"  # PR above SR: a cascade violation
        if sr:
            c[cols.index("total_mw")] = f"{float(c[cols.index('as_req_mw')]) - 10:.1f}"

    doc = check_cli(run(_reserve_world(tmp_path, env, edit), "pjm", "reserves", "--day", DAY), {0})
    p = _sync(doc)
    assert p["shortage_intervals"] == 24 and p["price_at_or_above_step1_intervals"] == 24
    assert doc["cascade"]["violations"] == 24 and any("sums every requirement" in n for n in doc["notes"])


@pytest.mark.parametrize("mcp,step1,between", [("900.00", 24, 0), ("312.40", 0, 24), ("849.99", 0, 24)])
def test_a_price_at_a_step_with_the_requirement_met_is_not_a_shortage(tmp_path, env, mcp, step1, between):
    """A summed price can reach a step while every requirement is met (three step-2 prices stack to $900)."""
    def edit(c, cols):
        if c[cols.index("service")] == "SR":
            c[cols.index("mcp")] = mcp

    p = _sync(check_cli(run(_reserve_world(tmp_path, env, edit), "pjm", "reserves", "--day", DAY), {0}))
    assert p["shortage_intervals"] == 0
    assert (p["price_at_or_above_step1_intervals"], p["price_step2_to_step1_intervals"]) == (step1, between)


def test_shortage_is_null_when_the_file_has_no_mw(tmp_path, env):
    def edit(c, cols):
        c[cols.index("total_mw")] = ""

    p = _sync(check_cli(run(_reserve_world(tmp_path, env, edit), "pjm", "reserves", "--day", DAY), {0}))
    assert p["shortage_intervals"] is None


def test_an_unknown_locale_is_refused_and_names_the_locales_there(env):
    doc = check_cli(run(env, "pjm", "reserves", "--day", DAY, "--locale", "pjm_rto"), {3})
    assert doc["error"]["code"] == "not_found" and "PJM_RTO" in doc["error"]["fix"]


def test_reserves_takes_no_limit_so_a_stored_job_stays_whole(env):
    check_cli(run(env, "pjm", "reserves", "--day", DAY, "--limit", "1"), {2})


LIST = """<?xml version="1.0"?>
<Contingencies Timestamp="{stamp}">
{items}
</Contingencies>
"""


def _contingency(seq: int, equipment: list[tuple], active: str = "Y") -> str:
    eq = "".join(f'<ContingencyEquipment Action="OP" Type="{t}" b1="{s}" b2="{v}" b3="X"/>' for t, s, v in equipment)
    return (f'<Contingency><SeqNum>{seq}</SeqNum><Name>C{seq}</Name><ActiveFlag>{active}</ActiveFlag><DefaultFlag>Y</DefaultFlag>'
            f'<Equipment>{eq}</Equipment></Contingency>')


def test_left_out_accounts_for_every_contingency(env, tmp_path):
    items = [_contingency(1, [("LN", "A", "230 KV"), ("CB", "B", "230 KV")]),  # an edge
             _contingency(2, [("LN", "A", "230 KV"), ("CB", "B", "230 KV")], active="N"),
             _contingency(3, [("CB", "A", "230 KV")]),  # no line
             _contingency(4, [("LN", "A", "230 KV"), ("XF", "B", "230 KV")]),
             _contingency(5, [("LN", "A", ""), ("CB", "B", "230 KV")]),  # the line has no voltage
             _contingency(6, [("LN", "A", "230 KV"), ("CB", "A", "230 KV")]),  # one station at the kV
             _contingency(7, [("LN", "A", "230 KV"), ("CB", "B", "230 KV"), ("CB", "C", "138 KV")]),  # a third station
             _contingency(8, [("LN", "D", "34.5 KV"), ("CB", "E", "34.5 KV")])]
    (tmp_path / "pjm-contingency-list.xml").write_text(LIST.format(stamp="2026-01-01T00:00:00", items="".join(items)))
    doc = check_cli(run({**env, ARCHIVE: str(tmp_path)}, "pjm", "contingency-graph"), {0})
    g = doc["graph"]
    assert g["edges"] == g["edges_total"] == 2 and g["by_kv"] == {"230": 1, "34.5": 1}
    assert g["left_out"] == {"inactive": 1, "not_exactly_one_line": 1, "has_transformer": 1, "line_has_no_voltage": 1,
                             "not_two_stations_at_the_line_kv": 1, "equipment_at_a_third_station": 1}
    assert g["edges_total"] + sum(g["left_out"].values()) == doc["contingencies"]["total"] == 8
    filtered = check_cli(run({**env, ARCHIVE: str(tmp_path)}, "pjm", "contingency-graph", "--kv", "34.5"), {0})["graph"]
    assert filtered["edges"] == 1 and filtered["edges_total"] == 2


def test_vintages_a_bad_old_list_does_not_block_a_good_new_one(env, tmp_path):
    item = _contingency(1, [("LN", "A", "230 KV"), ("CB", "B", "230 KV")])
    day = tmp_path / "static-contingency-list"
    for folder, stamp, body in (("2026-09-01", "2026-09-01T00:00:00", "<Contingencies broken"),
                                ("2026-11-01", "2026-11-01T01:00:00", LIST.format(stamp="2026-11-01T01:00:00", items=item))):
        (day / folder).mkdir(parents=True)
        text = body if body.startswith("<?") else f'<Contingencies Timestamp="{stamp}"><broken'
        (day / folder / "pjm-contingency-list.xml").write_text(text)
    (tmp_path / "pjm-contingency-list.xml.bak").write_text("not a list")
    e = {**env, ARCHIVE: str(tmp_path)}
    assert check_cli(run(e, "pjm", "contingency-graph"), {0})["as_of"] == "2026-11-01T01:00:00"
    bad = check_cli(run(e, "pjm", "contingency-graph", "--on", "2026-10-01"), {4})["error"]
    assert "static-contingency-list/2026-09-01/pjm-contingency-list.xml" in bad["message"] and "pjm.com" in bad["fix"]


def test_same_day_vintages_are_ordered_by_their_own_time(env, tmp_path):
    item = _contingency(1, [("LN", "A", "230 KV"), ("CB", "B", "230 KV")])
    day = tmp_path / "static-contingency-list"
    for folder, stamp in (("a", "2026-11-01T23:00:00"), ("b", "2026-11-01T01:00:00")):  # the later-written file is older
        (day / folder).mkdir(parents=True)
        (day / folder / "pjm-contingency-list.xml").write_text(LIST.format(stamp=stamp, items=item))
    assert check_cli(run({**env, ARCHIVE: str(tmp_path)}, "pjm", "contingency-graph"), {0})["as_of"] == "2026-11-01T23:00:00"


def test_a_missing_feed_refusal_gives_the_whole_fill_path(env, tmp_path):
    fix = check_cli(run({**env, ARCHIVE: str(tmp_path)}, "pjm", "reserves"), {4})["error"]["fix"]
    assert "Data Miner 2 website" in fix and "chatlmp pjm import --files" in fix and "nothing here fetches" in fix


# ---- partial on cancellation ----------------------------------------------------------------------------------------
def test_reserves_partial_on_cancel(env):
    doc = probe(env, r"""
import json
from chatlmp.agent.ops import get, run_op, Ctx
n = {'k': 0}
def cancelled():
    n['k'] += 1
    return n['k'] > 1
print(json.dumps(run_op('pjm.reserves', {'day': '2026-08-04', 'days': 3}, Ctx(cancelled=cancelled)), default=str))
""")
    assert doc["partial"] is True and doc["days"] == ["2026-08-04"]
    assert doc["provenance"]["read"]["days"] == ["2026-08-04"], "a partial result names only the days it read"


def test_contingency_graph_partial_on_cancel(env):
    doc = probe(env, r"""
import json
from chatlmp.agent.ops import run_op, Ctx
print(json.dumps(run_op('pjm.contingency-graph', {}, Ctx(cancelled=lambda: True)), default=str))
""")
    assert doc["partial"] is True and doc["graph"]["edges"] == 0


# ---- refusals with the reason ----------------------------------------------------------------------------------------
@pytest.mark.parametrize("args,needs", [
    (("pjm", "reserves"), "CHATLMP_PJM_ARCHIVE"), (("pjm", "contingency-graph"), "CHATLMP_PJM_ARCHIVE")])
def test_no_archive_is_refused_with_the_reason(env, args, needs):
    e = {k: v for k, v in env.items() if k != ARCHIVE}
    doc = check_cli(run(e, *args), {4})
    assert doc["error"]["code"] == "unavailable" and needs in doc["error"]["message"] and needs in doc["error"]["fix"]


def test_an_empty_folder_names_the_fill_path(env, tmp_path):
    e = {**env, ARCHIVE: str(tmp_path)}
    doc = check_cli(run(e, "pjm", "reserves"), {4})
    assert "among its files" in doc["error"]["message"] and "chatlmp pjm import" in doc["error"]["fix"]
    doc = check_cli(run(e, "pjm", "contingency-graph"), {4})
    assert "static-contingency-list" in doc["error"]["message"] and "chatlmp pjm import" in doc["error"]["fix"]


def test_bad_day_is_not_found_with_the_range(env):
    doc = check_cli(run(env, "pjm", "reserves", "--day", "2026-01-01"), {3})
    assert doc["error"]["code"] == "not_found" and "2026-08-04" in doc["error"]["fix"]


def test_no_list_before_the_day(env):
    doc = check_cli(run(env, "pjm", "contingency-graph", "--on", "2020-01-01"), {3})
    assert doc["error"]["code"] == "not_found" and "--on" in doc["error"]["fix"]


def test_a_corrupt_file_is_refused_not_an_internal_error(env, tmp_path):
    (tmp_path / "pjm-contingency-list.xml").write_text("<notxml")
    e = {**env, ARCHIVE: str(tmp_path)}
    doc = check_cli(run(e, "pjm", "contingency-graph"), {4})
    assert doc["error"]["code"] == "unavailable" and "does not parse" in doc["error"]["message"]


@pytest.mark.parametrize("name,args", [
    ("da_reserve_market_results.csv", ("pjm", "reserves")),
    ("da_hrl_lmps.csv", ("markets", "decompose", "--market", "pjm")),
    ("da_hrl_lmps.csv", ("markets", "backcast", "--market", "pjm", "--rung", "E0", "--days", "1")),
    ("energy_market_offers.csv", ("markets", "backcast", "--market", "pjm", "--rung", "E2", "--start", DAY, "--days", "1"))])
def test_a_corrupt_saved_file_names_the_file_and_how_to_replace_it(env, tmp_path, name, args):
    """From every path: not the shared guard's "report it against the package", a bad file is not a package bug."""
    root = tmp_path / "w"
    shutil.copytree(env[ARCHIVE], root)
    (root / name).write_text("garbage\n1,2\n")
    err = check_cli(run({**env, ARCHIVE: str(root), "CHATLMP_PJM_RESULTS": str(tmp_path / "res")}, *args), {4})["error"]
    assert err["code"] == "unavailable" and "does not parse" in err["message"] and name in err["message"]
    assert "replace that file" in err["fix"] and "chatlmp pjm import" in err["fix"] and "report it" not in err["fix"]


@pytest.mark.parametrize("args,code", [(("pjm", "reserves", "--run", "xx"), 2), (("pjm", "contingency-graph", "--limit", "0"), 2),
                                       (("pjm", "reserves", "--frobnicate"), 2)])
def test_bad_flags_are_a_usage_or_input_error(env, args, code):
    check_cli(run(env, *args), {code})


# ---- hash_extra names every vintage read -----------------------------------------------------------------------------
READS = [("pjm.contingency-graph", {}), ("pjm.reserves", {"day": DAY}), ("markets.decompose", {"market": "pjm", "day": DAY}),
         ("markets.constraints", {"market": "pjm", "day": DAY}), ("markets.losses", {"market": "pjm", "day": DAY}),
         ("markets.sf", {"market": "pjm", "day": DAY}), ("markets.backcast", {"market": "pjm", "rung": "E0", "start": DAY, "days": 1}),
         ("markets.decompose", {"market": "pjm", "day": DAY, "source": RT5}),
         ("markets.constraints", {"market": "pjm", "day": DAY, "source": RT5}),
         ("markets.sf", {"market": "pjm", "day": DAY, "source": RT5}),
         ("markets.backcast", {"market": "pjm", "rung": "E0", "source": RT5, "start": DAY, "days": 1})]


@pytest.mark.parametrize("op,inputs", READS, ids=[r[0] for r in READS])
def test_hash_extra_stamps_every_read(env, op, inputs):
    got = probe(env, f"""
import json
from chatlmp.agent.ops import get
from chatlmp_markets import testing as kit
print(json.dumps(kit.uncovered_reads(get({op!r}), {inputs!r}, 'pjm')))
""")
    assert got == [], got


def test_run_hash_follows_the_file_read(env, tmp_path):
    root = tmp_path / "w"
    shutil.copytree(env[ARCHIVE], root)
    e = {**env, ARCHIVE: str(root)}
    first = check_cli(run(e, "pjm", "contingency-graph"), {0})["provenance"]["run"]
    assert first == check_cli(run(e, "pjm", "contingency-graph", "--limit", "1"), {0})["provenance"]["run"], "limit is presentation"
    p = root / "pjm-contingency-list.xml"
    p.write_text(p.read_text().replace("2026-01-01", "2026-01-02"))
    assert first != check_cli(run(e, "pjm", "contingency-graph"), {0})["provenance"]["run"]


# ---- the generic ops with --market pjm --------------------------------------------------------------------------------
GENERIC = {"markets.list": ["--market", "pjm"], "markets.decompose": ["--market", "pjm", "--day", DAY, "--limit", "5"],
           "markets.constraints": ["--market", "pjm", "--day", DAY], "markets.losses": ["--market", "pjm", "--day", DAY, "--limit", "5"],
           "markets.sf": ["--market", "pjm", "--day", DAY, "--limit", "2"], "markets.params": ["--market", "pjm", "--prefix", "reserve.", "--limit", "3"],
           "markets.backcast": ["--market", "pjm", "--rung", "E0", "--days", "1"]}


@pytest.mark.parametrize("op", sorted(GENERIC))
def test_generic_ops_answer_for_pjm(op, env):
    doc = check_cli(run(env, *op.split("."), *GENERIC[op], timeout=300), {0})
    assert doc["command"] == op
    prov = doc["provenance"]
    assert prov["basis"] == ("synthetic" if prov["synthetic"] else "inferred" if prov["inferred"] else "published")
    if op != "markets.list":
        assert doc["market"] == "pjm" if op != "markets.backcast" else doc["market"] == "pjm" and doc["rung"] == "E0"


def test_the_generic_guide_states_pjms_offer_lag_from_the_tables(env):
    brief = check_cli(run(env, "markets", "guide", "--market", "pjm"), {0})["market"]
    assert brief["offer_disclosure"]["lag"] == "4 months" and brief["offer_disclosure"]["masked"] is True


def test_the_e2_back_cast_names_what_it_inferred(env, tmp_path):
    e = {**env, "CHATLMP_PJM_RESULTS": str(tmp_path / "res")}
    prov = check_cli(run(e, "markets", "backcast", "--market", "pjm", "--rung", "E2", "--start", DAY, "--days", "1"), {0})["provenance"]
    assert prov["basis"] == "synthetic" and any(x.startswith("commitment:") for x in prov["inferred"])


def test_markets_nodes_refuses_with_the_reason_until_the_registry_exists(env):
    doc = check_cli(run(env, "markets", "nodes", "--market", "pjm"), {4})
    assert "node registry" in doc["error"]["message"]


# ---- what PJM's package says through the generic ops' hooks ---------------------------------------------------------------
@pytest.mark.parametrize("op,args", [("markets.decompose", ["--day", DAY]), ("markets.constraints", ["--day", DAY]),
                                     ("markets.params", ["--prefix", "tcpf.", "--limit", "3"])])
def test_a_generic_result_carries_pjms_notes_for_that_op_in_full(env, op, args):
    doc = check_cli(run(env, *op.split("."), "--market", "pjm", *args), {0})
    assert doc["market_notes"] == list(guidance.op_notes(op)) and doc["market_notes"]


def test_a_generic_result_names_the_terms_of_your_pjm_files(env):
    """`PjmData.terms`: a result read from the files you saved names their terms code in `provenance.terms`, and the
    listing names it as the market's; the parameter tables cite PJM's public documents, so a `markets.params` result
    names none."""
    dec = check_cli(run(env, "markets", "decompose", "--market", "pjm", "--day", DAY, "--limit", "5"), {0})
    assert dec["provenance"]["terms"] == [F.TERMS_CODE]
    par = check_cli(run(env, "markets", "params", "--market", "pjm", "--prefix", "reserve.", "--limit", "3"), {0})
    assert par["provenance"]["terms"] == []
    assert check_cli(run(env, "markets", "list", "--market", "pjm"), {0})["markets"][0]["terms"] == [F.TERMS_CODE]


def test_the_guide_lists_pjms_notes_per_op(env):
    brief = check_cli(run(env, "markets", "guide", "--market", "pjm"), {0})["market"]
    assert brief["notes"] == {op: list(guidance.op_notes(op)) for op in guidance.OP_NOTES}


@pytest.mark.parametrize("args,reason", [
    (("markets", "decompose", "--market", "pjm"), "CHATLMP_PJM_ARCHIVE"),
    (("markets", "backcast", "--market", "pjm", "--rung", "E2"), "CHATLMP_PJM_ARCHIVE"),
    (("markets", "nodes", "--market", "pjm"), "CHATLMP_PJM_NODES")])
def test_no_archive_refuses_a_generic_op_in_pjms_own_words(env, args, reason):
    e = {k: v for k, v in env.items() if k != ARCHIVE}
    err = check_cli(run(e, *args), {4})["error"]
    assert err["code"] == "unavailable" and reason in err["message"]
    assert "job" in err["details"] or reason in err["details"]["reason"], "a job's refusal carries its handle in details"


def test_a_feed_not_saved_names_it_and_the_way_to_fill_it(env, tmp_path):
    (tmp_path / "unrelated.txt").write_text("x")
    err = check_cli(run({**env, ARCHIVE: str(tmp_path)}, "markets", "decompose", "--market", "pjm"), {4})["error"]
    assert f"{DA} is not among the PJM files" in err["details"]["reason"]
    assert "chatlmp pjm import --files" in err["details"]["reason"]


def test_a_day_without_rows_says_how_far_the_feed_runs(env):
    err = check_cli(run(env, "markets", "decompose", "--market", "pjm", "--day", "2026-01-01"), {3})["error"]
    assert err["code"] == "not_found" and f"{DA} has no rows for 2026-01-01" in err["details"]["reason"] and DAY in err["details"]["reason"]


def test_a_real_time_constraints_file_not_saved_is_named(env, tmp_path):
    root = tmp_path / "w"
    shutil.copytree(env[ARCHIVE], root)
    (root / "rt_marginal_value.csv").unlink()
    err = check_cli(run({**env, ARCHIVE: str(root)}, "markets", "sf", "--market", "pjm", "--day", DAY, "--source", RT5), {4})["error"]
    assert "rt_marginal_value is not among the PJM files" in err["details"]["reason"]


# ---- the price sources -------------------------------------------------------------------------------------------------
def test_the_market_lists_every_source_and_the_default(env):
    doc = check_cli(run(env, "markets", "list", "--market", "pjm"), {0})
    pjm = next(m for m in doc["markets"] if m["id"] == "pjm")
    assert pjm["price_sources"] == [DA, RT60, RT5] and pjm["default_source"] == DA


def test_an_unqualified_call_reads_day_ahead_and_a_named_source_reads_real_time(env):
    bare = check_cli(run(env, "markets", "decompose", "--market", "pjm", "--day", DAY), {0})
    rt = check_cli(run(env, "markets", "decompose", "--market", "pjm", "--day", DAY, "--source", RT5), {0})
    assert (bare["source"], rt["source"]) == (DA, RT5) and bare["ok"] is True and rt["ok"] is True
    assert bare["provenance"]["run"] != rt["provenance"]["run"]


def test_each_source_reads_its_own_binding_constraints(env):
    da = check_cli(run(env, "markets", "constraints", "--market", "pjm", "--day", DAY), {0})
    rt = check_cli(run(env, "markets", "constraints", "--market", "pjm", "--day", DAY, "--source", RT5), {0})
    assert rt["binding_rows"] == 12 * da["binding_rows"] and da["binding_rows"], "the same shadow prices, every five minutes"


def test_real_time_runs_through_the_shared_rungs(env):
    sf = check_cli(run(env, "markets", "sf", "--market", "pjm", "--day", DAY, "--source", RT5, "--limit", "2"), {0})
    assert sf["source"] == RT5 and sf["ok"] is True  # three-valued (interface v3): True only when E1 tested something
    bc = check_cli(run(env, "markets", "backcast", "--market", "pjm", "--rung", "E0", "--source", RT5, "--start", DAY, "--days", "1"), {0})
    assert bc["source"] == RT5 and bc["days"] == [DAY] and bc["ok"] is True


def test_hourly_real_time_prices_refuse_five_minute_constraints_with_the_reason(env):
    err = check_cli(run(env, "markets", "sf", "--market", "pjm", "--day", DAY, "--source", RT60), {4})["error"]
    assert "every 5 minutes and rt_hrl_lmps every 60" in err["details"]["reason"]
    doc = check_cli(run(env, "markets", "decompose", "--market", "pjm", "--day", DAY, "--source", RT60), {0})
    assert doc["ok"] is True and any("every 5 minutes" in i for i in doc["issues"]), "E0 only uses them as a check"


def test_a_source_pjm_does_not_list_is_refused_naming_them(env):
    err = check_cli(run(env, "markets", "decompose", "--market", "pjm", "--source", "rt_unverified_fivemin_lmps"), {2})["error"]
    assert err["code"] == "invalid_input" and RT5 in err["fix"]


# ---- findings travel with the read ------------------------------------------------------------------------------------
def _duplicate_last_row(path: Path) -> None:
    lines = path.read_text().splitlines(keepends=True)
    path.write_text("".join([*lines, lines[-1]]))


def test_the_adapters_findings_reach_the_result_naming_the_file(env, tmp_path):
    root = tmp_path / "w"
    shutil.copytree(env[ARCHIVE], root)
    _duplicate_last_row(root / f"{DA}.csv")
    _duplicate_last_row(root / "da_marginal_value.csv")
    e = {**env, ARCHIVE: str(root)}
    decomposed = check_cli(run(e, "markets", "decompose", "--market", "pjm", "--day", "2026-08-06"), {0})
    assert any(i.startswith(f"{DA}.csv: ") and "duplicate" in i for i in decomposed["issues"]), decomposed["issues"]
    assert any(i.startswith("da_marginal_value.csv: ") and "duplicate" in i for i in decomposed["issues"]), decomposed["issues"]
    bound = check_cli(run(e, "markets", "constraints", "--market", "pjm", "--day", "2026-08-06"), {0})
    assert any("da_marginal_value.csv" in i for i in bound["issues"]), bound["issues"]


def test_a_finding_is_reported_for_the_days_its_file_gave(tmp_path, world_root):
    from datetime import date

    from chatlmp_pjm.backcast.provider import PjmData

    root = tmp_path / "w"
    shutil.copytree(world_root, root)
    header, *rows = (root / f"{DA}.csv").read_text().splitlines(keepends=True)
    last_day = [r for r in rows if "2026-08-06" in r or "8/6/2026" in r]
    assert last_day
    (root / f"{DA}_20260806.csv").write_text("".join([header, *last_day, last_day[-1]]))
    d = PjmData(root)
    late, early = d.prices(date(2026, 8, 6)), d.prices(date(2026, 8, 4))
    assert any(f"{DA}_20260806.csv" in i and "duplicate" in i for i in late.issues), late.issues
    assert not any("20260806" in i for i in early.issues), early.issues


def test_constraints_flag_the_da_pricing_penalty(env, tmp_path):
    root = tmp_path / "w"
    shutil.copytree(env[ARCHIVE], root)
    f = root / "da_marginal_value.csv"
    head, row, *rest = f.read_text().splitlines()
    c = head.split(",").index("shadow_price")
    cells = row.split(",")
    cells[c] = "2000.00"
    f.write_text("\n".join([head, ",".join(cells), *rest]) + "\n")
    doc = check_cli(run({**env, ARCHIVE: str(root)}, "markets", "constraints", "--market", "pjm", "--day", DAY, "--limit", "20"), {0})
    assert doc["penalty_priced_rows"] == 1
    hit = [x for x in doc["constraints"] if x["penalty_priced"]]
    assert hit and hit[0]["penalty_class"] == "da_pricing"
    assert {p["class"]: p["prices"] for p in doc["penalty_prices"]}["da_dispatch"] == [30000.0]


def test_the_route_serves_the_pjm_ops_to_the_view(env):
    doc = probe(env, r"""
import json
from chatlmp_pjm.api import run
print(json.dumps([run('reserves', {'day': '2026-08-04'}), run('nope', {}), run('pjm.reserves', {'frobnicate': 1})], default=str))
""")
    assert doc[0][0] == 200 and doc[0][1]["command"] == "pjm.reserves"
    assert doc[1][0] == 404 and doc[2][0] == 400


def test_the_route_answers_expected_refusals_with_200_and_the_error_document(env):
    """A browser logs every 4xx as a console error, and these two happen on ordinary days."""
    wrong_day, no_locale = probe(env, r"""
import json
from chatlmp_pjm.api import run
print(json.dumps([run('reserves', {'day': '2001-01-01'}), run('reserves', {'day': '2026-08-04', 'locale': 'NOPE'})], default=str))
""")
    unarchived = probe({k: v for k, v in env.items() if k != ARCHIVE}, r"""
import json
from chatlmp_pjm.api import run
print(json.dumps(run('reserves', {}), default=str))
""")
    assert wrong_day[0] == 200 and wrong_day[1]["error"]["code"] == "not_found"
    assert no_locale[0] == 200 and no_locale[1]["error"]["code"] == "not_found"
    assert unarchived[0] == 200 and unarchived[1]["error"]["code"] == "unavailable" and unarchived[1]["error"]["fix"]


def test_reserves_money_is_labelled_from_the_market(env):
    """The section labels from this field, so it has to follow the market and not be a literal."""
    plain = check_cli(run(env, "pjm", "reserves", "--day", DAY), {0})
    assert plain["currency"] == "USD"
    relabelled = probe(env, r"""
import dataclasses, json
from chatlmp_pjm.api import run
from chatlmp_pjm.commands import pjm as P
real = P._market()
P._market = lambda: dataclasses.replace(real, currency='CAD')
print(json.dumps(run('reserves', {'day': '2026-08-04'}), default=str))
""")
    assert relabelled[0] == 200 and relabelled[1]["currency"] == "CAD"
