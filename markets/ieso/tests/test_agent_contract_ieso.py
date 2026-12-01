"""IESO's ops held to the core's agent contract (the core's docs/agents.md, "Output conventions" and "Conformance"):
every op as its own CLI process on the synthetic world, one JSON document validating against
its own output schema, a refusal with the reason, the declared flags, `partial` on cancellation, and a `hash_extra`
that moves when a file read changes. The generic `markets.*` ops are held to it here with `--market ieso`."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from chatlmp_markets.commands.common import READ_FIRST
from chatlmp_markets.data import SYNTHETIC_FILE
from jsonschema import Draft202012Validator

import kit
from chatlmp_ieso.reports import TERMS_CODE

TIME_OUT = 300
BARE = {
    "ieso.interties": ([], "unavailable", "DAHourlyIntertieLMP"),
    "ieso.oemp": ([], "unavailable", "DAHourlyOntarioZonalPrice"),
    "markets.decompose": (["--market", "ieso"], "unavailable", "published prices"),
    "markets.constraints": (["--market", "ieso"], "unavailable", "published prices"),
    "markets.losses": (["--market", "ieso"], "unavailable", "published prices"),
    "markets.sf": (["--market", "ieso"], "unavailable", "published prices"),
    "markets.nodes": (["--market", "ieso"], "unavailable", "node registry"),
    "markets.backcast": (["--market", "ieso"], "unavailable", "published prices"),
    "markets.mitigation": (["--market", "ieso"], "unavailable", "mitigation"),
}
PROBE = r"""
import contextlib, io, json, shlex, sys
from chatlmp.agent.cli import _rewrite, build_parser, main
from chatlmp.agent.mcp import tool_def
from chatlmp.agent.ops import owner, registry
from chatlmp_markets import testing as shared
ops = {n: o for n, o in registry().items() if n.startswith(("markets.", "ieso."))}
parser = build_parser()
out = {}
for n, o in ops.items():
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = main([*n.split("."), "--help"])
    parsed = []
    for ex in o.examples:
        words = shlex.split(ex, comments=True)
        ns = parser.parse_args(_rewrite(words[1:]))
        parsed.append({"example": ex, "first": words[0], "op": ns._op})
    tool_def(o)
    out[n] = {"help": buf.getvalue(), "help_exit": code, "examples": o.examples, "parsed": parsed, "next": o.next,
              "owner": owner(n), "side_effects": o.side_effects, "hash_extra": o.hash_extra is not None, "long": o.long,
              "output": o.output_schema(), "input": o.input_schema(),
              "forbids_extra": o.input.model_config.get("extra") == "forbid", "contract": shared.check_op(o)}
print(json.dumps(out))
"""
CANCEL = r"""
import json, sys
from chatlmp.agent.ops import Ctx, get, validate
name, inputs, after = sys.argv[1], json.loads(sys.argv[2]), int(sys.argv[3])
op = get(name)
calls = {"n": 0}
def cancelled():
    calls["n"] += 1
    return calls["n"] > after
print(json.dumps(op.fn(validate(op, inputs), Ctx(cancelled=cancelled, run_hash="x")), default=str))
"""
ROUTE = r"""
import json
from chatlmp_ieso.api import run
out = {"ok": run("oemp", {"lfda": 1.0, "limit": 1}), "bad": run("nope", {}), "input": run("oemp", {"bogus": 1}),
       "no_day": run("oemp", {"start": "2031-01-01", "limit": 1})}
print(json.dumps(out, default=str))
"""
NO_FILES = r"""
import json
from chatlmp_ieso.api import run
print(json.dumps({"interties": run("interties", {"limit": 1}), "oemp": run("oemp", {"limit": 1})}, default=str))
"""


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    root = tmp_path_factory.mktemp("ieso-agent-world")
    kit.write_world(root)
    return root


def _env(world, **extra):
    return kit.env(world, CHATLMP_AGENT_DATA=str(world.parent / f"agent-{os.getpid()}"), **extra)


def cli(env: dict, *args: str) -> dict:
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *args], capture_output=True, text=True, env=env,
                       timeout=TIME_OUT, stdin=subprocess.DEVNULL)
    return {"argv": ["chatlmp", *args], "code": p.returncode, "stdout": p.stdout, "stderr": p.stderr}


def _reject(token):
    raise ValueError(f"{token} is not JSON")


def doc_of(rec: dict) -> dict:
    lines = [x for x in rec["stdout"].splitlines() if x.strip()]
    assert len(lines) == 1, f"{rec['argv']}: {len(lines)} lines\n{rec['stdout'][:1000]}\n{rec['stderr'][-1000:]}"
    return json.loads(lines[0], parse_constant=_reject)


def check_ok(rec: dict, schema: dict) -> dict:
    assert rec["code"] == 0, f"{rec['argv']}: exit {rec['code']}\n{rec['stdout'][:1500]}\n{rec['stderr'][-1500:]}"
    assert rec["stderr"] == "", f"{rec['argv']}: stderr:\n{rec['stderr'][-1500:]}"
    doc = doc_of(rec)
    Draft202012Validator(schema).validate(doc)
    assert isinstance(doc.get("provenance"), dict) and doc["provenance"]["tool"]["name"] == "chatlmp"
    return doc


EXIT = {"usage": 2, "invalid_input": 2, "not_found": 3, "unavailable": 4, "cancelled": 7, "refused": 8}


def check_refused(rec: dict, code: str, says: str = "") -> dict:
    assert rec["code"] == EXIT[code], f"{rec['argv']}: exit {rec['code']}\n{rec['stdout'][:1500]}"
    assert "Traceback" not in rec["stdout"] + rec["stderr"], rec["stderr"][-1500:]
    err = doc_of(rec)["error"]
    assert err["code"] == code and err["message"] and err["fix"], err
    assert says in err["message"], err
    return err


@pytest.fixture(scope="module")
def declared(world):
    p = subprocess.run([sys.executable, "-c", PROBE], capture_output=True, text=True, env=_env(world), timeout=TIME_OUT,
                       stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stderr[-3000:]
    return json.loads(p.stdout)


@pytest.fixture(scope="module")
def ran(world):
    """Every op, once, as a process, on the world."""
    env = _env(world)
    with ThreadPoolExecutor(4) as pool:
        recs = list(pool.map(lambda kv: cli(env, *kv[0].split("."), *kv[1]), kit.OPS.items()))
    return dict(zip(kit.OPS, recs))


@pytest.mark.parametrize("name", sorted(kit.OPS))
def test_an_op_answers_with_its_own_schema(declared, ran, name):
    doc = check_ok(ran[name], declared[name]["output"])
    assert doc["command"] == name
    if name.startswith("ieso."):
        assert doc["market"] == "ieso" and doc["attribution"] and doc["provenance"]["terms"], doc["provenance"]


@pytest.mark.parametrize("name", sorted(kit.OPS))
def test_an_op_declares_the_contract(declared, name):
    d = declared[name]
    assert not d["contract"], d["contract"]  # the shared kit's reading of the op contract
    assert d["help_exit"] == 0 and "examples:\n" in d["help"] and "\nnext:\n" in d["help"]
    # markets.backcast writes beyond its result (E2 keeps its modelled hours in the result store), and ieso.import
    # copies the files it is given into the files folder
    assert d["side_effects"] is (name in ("markets.backcast", "ieso.import")), name
    Draft202012Validator.check_schema(d["input"])
    Draft202012Validator.check_schema(d["output"])
    assert all(p["first"] == "chatlmp" for p in d["parsed"]), d["parsed"]


READS = r"""
import json, sys
from chatlmp.agent.ops import get
from chatlmp_markets import testing as shared
print(json.dumps({name: shared.uncovered_reads(get(name), inputs, "ieso") for name, inputs in json.loads(sys.argv[1]).items()}))
"""
READ_INPUTS = {
    "markets.list": {"market": "ieso"},
    "markets.guide": {"market": "ieso"},
    "markets.decompose": {"market": "ieso", "day": "2026-11-06", "limit": 5},
    "markets.constraints": {"market": "ieso", "day": "2026-11-06"},
    "markets.losses": {"market": "ieso", "limit": 5},
    "markets.sf": {"market": "ieso", "limit": 3},
    "markets.params": {"market": "ieso", "prefix": "caps.", "limit": 3},
    "markets.backcast": {"market": "ieso", "rung": "E0", "days": 3},
    "ieso.interties": {"start": "2026-11-06", "days": 3, "limit": 5},
    "ieso.oemp": {"lfda": 1.25, "limit": 5},
}


def test_hash_extra_stamps_every_read_it_should(world):
    """The shared kit runs each op and its `hash_extra` on a recording provider: every member read must be stamped."""
    p = subprocess.run([sys.executable, "-c", READS, json.dumps(READ_INPUTS)], capture_output=True, text=True, env=_env(world),
                       timeout=TIME_OUT, stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stderr[-3000:]
    assert json.loads(p.stdout.strip().splitlines()[-1]) == {k: [] for k in READ_INPUTS}


# ---- invented data, and what leads a result (the engine's `test_agent_surface.py`, on this market's ops) ---------------
# they read the guide, cited tables, or the paths given (ieso.import), not the world
NOT_FILES = ("markets.guide", "markets.params", "ieso.import")


@pytest.mark.parametrize("name", sorted(kit.OPS))
def test_every_op_that_reads_the_files_says_they_are_invented(ran, name):
    doc = doc_of(ran[name])
    prov = doc["provenance"]
    if name in NOT_FILES:
        assert prov["synthetic"] is False and "synthetic" not in doc
        return
    assert prov["synthetic"] is True and prov["basis"] == "synthetic" and kit.S.MARK_REASON in prov["synthetic_reason"]
    assert list(doc)[2] == "synthetic" and doc["synthetic"].startswith("SYNTHETIC:") and kit.S.MARK_REASON in doc["synthetic"]


def test_the_guide_brief_says_the_files_are_invented(ran):
    assert doc_of(ran["markets.guide"])["market"]["synthetic"] == kit.S.MARK_REASON


@pytest.mark.parametrize("name", ["ieso.interties", "ieso.oemp", "markets.decompose"])
def test_a_folder_without_the_mark_is_not_called_invented_and_marking_it_is_a_new_run(tmp_path, name):
    root = tmp_path / "w"
    kit.write_world(root)
    (root / SYNTHETIC_FILE).unlink()
    env = kit.env(root, CHATLMP_AGENT_DATA=str(tmp_path / "agent"))
    plain = check_ok_doc(cli(env, *name.split("."), *kit.OPS[name]))
    assert plain["provenance"]["synthetic"] is False and plain["provenance"]["basis"] == "published" and "synthetic" not in plain
    kit.S.mark(root)
    marked = check_ok_doc(cli(env, *name.split("."), *kit.OPS[name]))
    assert marked["provenance"]["synthetic"] is True and marked["provenance"]["run"] != plain["provenance"]["run"]


def check_ok_doc(rec: dict) -> dict:
    assert rec["code"] == 0, f"{rec['argv']}: exit {rec['code']}\n{rec['stdout'][:1500]}\n{rec['stderr'][-1500:]}"
    return doc_of(rec)


def test_the_field_order_test_covers_every_op_of_this_market(declared):
    assert {n for n in declared if n.startswith("ieso.")} == {n for n in kit.OPS if n.startswith("ieso.")}


@pytest.mark.parametrize("name", sorted(kit.OPS))
def test_what_must_be_read_leads_the_result(ran, name):
    """Measured on the bytes printed, as agents cut a result with `head -c`: the `READ_FIRST` fields, in that order, right
    after the envelope and ahead of any array of rows."""
    doc, text = doc_of(ran[name]), ran[name]["stdout"]
    lead = [k for k in READ_FIRST if k in doc]
    keys = list(doc)
    assert keys[:2] == ["command", "schema_version"] and keys[2:2 + len(lead)] == lead, keys
    if name.startswith("ieso."):
        assert "notes" in lead, keys
    rows = [k for k, v in doc.items() if k != "market_notes" and isinstance(v, list) and v and isinstance(v[0], dict)]
    if rows:
        first_rows = min(text.index(f'"{k}":') for k in rows)
        assert all(text.index(f'"{k}":') < first_rows for k in lead), (keys, rows)


def test_the_market_ops_are_this_plugins(declared):
    assert declared["ieso.interties"]["owner"] == "ieso" == declared["ieso.oemp"]["owner"]
    assert declared["markets.decompose"]["owner"] == "markets"


@pytest.mark.parametrize("name", sorted(BARE))
def test_a_market_without_the_data_is_refused_with_the_reason(tmp_path, name):
    env = kit.env(tmp_path / "empty", CHATLMP_AGENT_DATA=str(tmp_path / "agent"))
    args, code, says = BARE[name]
    check_refused(cli(env, *name.split("."), *args), code, says)


@pytest.mark.parametrize("name", ["ieso.interties", "ieso.oemp"])
def test_the_refusal_says_how_to_supply_the_files(tmp_path, name):
    env = kit.env(tmp_path / "empty", CHATLMP_AGENT_DATA=str(tmp_path / "agent"))
    err = check_refused(cli(env, *name.split(".")), "unavailable")
    assert "chatlmp ieso import" in err["message"] and "chatlmp ieso import" in err["fix"]
    assert "reports-public.ieso.ca" in err["fix"] and "contacts" in err["fix"]


@pytest.mark.parametrize("args,code,says", [
    (["ieso", "interties", "--start", "2031-01-01"], "not_found", "from 2031-01-01"),
    (["ieso", "oemp", "--start", "2031-01-01"], "not_found", "from 2031-01-01"),
    (["ieso", "oemp", "--start", "9999-12-31", "--days", "5"], "not_found", "from 9999-12-31"),
    (["ieso", "interties", "--zone", "NOPE", "--days", "3"], "not_found", "no intertie zone 'NOPE'"),
    (["ieso", "interties", "--hour", "25"], "invalid_input", "hour"),
    (["ieso", "oemp", "--days", "0"], "invalid_input", "days"),
    (["ieso", "oemp", "--days", "367"], "invalid_input", "days"),  # above MAX_DAYS, a year per call
    (["ieso", "oemp", "--lfda", "nan"], "invalid_input", "lfda"),
    (["ieso", "oemp", "--lfda", "99999"], "invalid_input", "lfda"),
    (["ieso", "oemp", "--input", '{"bogus": 1}'], "invalid_input", "bogus"),
    (["markets", "backcast", "--market", "ieso", "--rung", "E2"], "unavailable", "never publishes offers"),
    # the shared op refuses E3 for every market before it asks the market (chatlmp-markets 4: no E3 model); IESO's own
    # reason reaches the agent in its statements (test_fundamental's E3 test)
    (["markets", "backcast", "--market", "ieso", "--rung", "E3"], "unavailable", "rung E3"),
    (["markets", "decompose", "--market", "nosuch"], "not_found", "no market"),
    (["markets", "constraints", "--market", "ieso", "--day", "2031-01-01"], "not_found", "no prices for 2031-01-01"),
])
def test_bad_requests_are_refused_cleanly(world, args, code, says):
    check_refused(cli(_env(world), *args), code, says)


def test_a_day_with_no_shadow_prices_says_so(tmp_path):
    kit.write_world(tmp_path / "w", shadow=False)
    env = kit.env(tmp_path / "w", CHATLMP_AGENT_DATA=str(tmp_path / "agent"))
    check_refused(cli(env, "markets", "constraints", "--market", "ieso", "--day", "2026-11-06"), "unavailable",
                  "binding constraints")
    doc = doc_of(cli(env, "markets", "backcast", "--market", "ieso", "--rung", "E1", "--days", "3"))
    assert not doc["days"] and doc["days_without_data"]


def _world_copy(tmp_path) -> tuple:
    root = tmp_path / "w"
    kit.write_world(root)
    return root, kit.env(root, CHATLMP_AGENT_DATA=str(tmp_path / "agent"))


def test_a_broken_day_is_reported_and_the_others_answer(tmp_path):
    root, env = _world_copy(tmp_path)
    (root / "PUB_DAHourlyIntertieLMP_20261107.xml").write_text("<garbage", encoding="utf-8")
    doc = doc_of(cli(env, "ieso", "interties", "--start", "2026-11-06", "--days", "3"))
    assert doc["days"] == ["2026-11-06", "2026-11-08"]
    assert [d["day"] for d in doc["days_without_data"]] == ["2026-11-07"] and "did not parse" in doc["days_without_data"][0]["reason"]


def test_no_day_readable_refuses(tmp_path):
    root, env = _world_copy(tmp_path)
    for p in root.glob("PUB_DAHourlyOntarioZonalPrice_*"):
        p.write_text("<garbage", encoding="utf-8")
    err = check_refused(cli(env, "ieso", "oemp"), "unavailable", "could be read")
    assert "did not parse" in err["message"]


def test_an_unknown_day_before_the_market_is_reported(tmp_path):
    root = tmp_path / "w"
    root.mkdir()
    text = kit.S.fixtures()["PUB_DAHourlyOntarioZonalPrice_20261106.xml"]
    for stamp, day in (("20250430", "2025-04-30"), ("20250501", "2025-05-01")):
        (root / f"PUB_DAHourlyOntarioZonalPrice_{stamp}.xml").write_bytes(text.replace("2026-11-06", day).encode())
    env = kit.env(root, CHATLMP_AGENT_DATA=str(tmp_path / "agent"))
    doc = doc_of(cli(env, "ieso", "oemp", "--start", "2025-04-30", "--days", "2"))
    assert doc["days"] == ["2025-05-01"]
    assert doc["days_without_data"] == [{"day": "2025-04-30", "reason": "before the renewed market's start (2025-05-01)"}]


def _dated_copy(root, name: str, old: str, new: str):
    """A copy of a report for another day: its file name and delivery dates moved."""
    text = (root / name).read_text(encoding="utf-8")
    (root / name.replace(old.replace("-", ""), new.replace("-", ""))).write_text(text.replace(old, new), encoding="utf-8")


def test_interties_answer_on_a_day_before_any_other_file(tmp_path):
    """The intertie locations come from the files themselves, never a dated table row: an earlier day answers too."""
    root, env = _world_copy(tmp_path)
    _dated_copy(root, "PUB_DAHourlyIntertieLMP_20261106.xml", "2026-11-06", "2026-11-05")
    doc = doc_of(cli(env, "ieso", "interties", "--start", "2026-11-05", "--days", "2"))
    assert doc["days"] == ["2026-11-05", "2026-11-06"] and not doc["days_without_data"]


def test_a_gap_in_a_start_window_is_reported_never_filled(tmp_path):
    root, env = _world_copy(tmp_path)
    (root / "PUB_DAHourlyIntertieLMP_20261107.xml").unlink()
    doc = doc_of(cli(env, "ieso", "interties", "--start", "2026-11-06", "--days", "3"))
    assert doc["days"] == ["2026-11-06", "2026-11-08"]
    assert doc["days_without_data"] == [{"day": "2026-11-07", "reason": "no DAHourlyIntertieLMP file for this day"}]
    check_refused(cli(env, "ieso", "interties", "--start", "2026-11-07", "--days", "1"), "not_found", "from 2026-11-07")


@pytest.mark.parametrize("argv,broken,says", [
    (["ieso", "oemp", "--lfda", "1"], "PUB_GlobalAdjustment_202611.xml", "the Global Adjustment is missing"),
    (["ieso", "interties", "--start", "2026-11-06"], "PUB_DAIntertieSchedLimits2_20261106.xml",
     "the scheduling limits are missing"),
    (["ieso", "interties", "--start", "2026-11-06"], "PUB_DAHourlyEnergyLMP_20261106_v1.csv", "no usable"),
])
def test_a_broken_optional_file_costs_a_note_not_the_prices(tmp_path, argv, broken, says):
    root, env = _world_copy(tmp_path)
    (root / broken).write_text("<garbage", encoding="utf-8")
    doc = doc_of(cli(env, *argv))
    assert doc["days"] == ["2026-11-06"] and not doc["days_without_data"]
    assert any(says in n for n in doc["notes"]), doc["notes"]


GONE = r"""
import sys
from chatlmp_ieso.data.market_data import IesoData
IesoData.zonal_prices = lambda self, day: []
IesoData.intertie_prices = lambda self, day: []
from chatlmp.agent.cli import main
sys.exit(main(sys.argv[1:]))
"""


@pytest.mark.parametrize("argv", [["ieso", "oemp"], ["ieso", "interties"]])
def test_a_file_gone_after_the_listing_is_a_refusal_not_a_crash(world, argv):
    """The listing says the day exists, the read finds no file (a person moved it in between)."""
    p = subprocess.run([sys.executable, "-c", GONE, *argv], capture_output=True, text=True, env=_env(world),
                       timeout=TIME_OUT, stdin=subprocess.DEVNULL)
    check_refused({"argv": argv, "code": p.returncode, "stdout": p.stdout, "stderr": p.stderr}, "unavailable", "gone since")


def test_a_rate_nobody_has_read_gets_no_all_in_cost(tmp_path):
    root, env = _world_copy(tmp_path)
    p = root / "PUB_GlobalAdjustment_202611.xml"
    p.write_text(p.read_text(encoding="utf-8").replace("FirstEstimateRate", "OtherRate"), encoding="utf-8")
    doc = doc_of(cli(env, "ieso", "oemp", "--lfda", "1"))
    assert doc["daily"][0]["all_in"] is None and doc["global_adjustment"][0]["used"] is None
    assert any("OtherRate" in n for n in doc["notes"])


def test_the_numbers_are_the_published_ones(ran):
    doc = doc_of(ran["ieso.interties"])
    for h in doc["hours"]:
        assert h["icp"] == pytest.approx(h["ext_congestion"] + h["nisl"])
        assert h["internal_lmp"] == pytest.approx(h["lmp"] - h["icp"])
        assert abs(h["identity_residual"]) <= 0.02
    assert {z["zone"] for z in doc["zones"]} == {"XASI", "XBSI"}
    assert doc["provenance"]["inputs"]["published"] == ["DAHourlyIntertieLMP", "DAIntertieSchedLimits2", "DAHourlyEnergyLMP"]
    assert doc["provenance"]["inputs"]["inferred"] == []
    assert doc["provenance"]["terms"] == [TERMS_CODE]
    xa = next(z for z in doc["zones"] if z["zone"] == "XASI")
    assert xa["limits"]["XASIN"] == {"hours": 24, "bounded_hours": 24, "min_mw": 1250.0, "max_mw": 1250.0}
    assert set(xa["limits"]) == {"XASIN", "XASIX"}  # a limit shared with another zone is not this zone's
    assert list(doc["other_limits"]) == ["XASI+XBSIN"] and doc["other_limits"]["XASI+XBSIN"]["bounded_hours"] == 0


def test_oemp_keeps_the_global_adjustment_outside(world, ran):
    doc = doc_of(ran["ieso.oemp"])
    row = doc["daily"][0]
    assert row["oemp_mean"] == pytest.approx(row["ozp_mean"] + 1.25, abs=1e-2)
    assert row["all_in"]["global_adjustment"] == 61.25 and row["all_in"]["labels"]["global_adjustment"] == "out of market"
    assert row["all_in"]["total"] == pytest.approx(row["all_in"]["oemp"] + 61.25 + row["all_in"]["other"], abs=1e-3)
    assert doc["global_adjustment"][0] == {"month": "2026-11", "rates": {"FirstEstimateRate": 61.25},
                                           "used": "FirstEstimateRate", "label": "out of market"}
    assert doc["provenance"]["inputs"]["assumed"] == ["lfda"]
    other_only = doc_of(cli(_env(world), "ieso", "oemp", "--other", "9"))
    assert other_only["provenance"]["inputs"]["assumed"] == []  # nothing used it without an LFDA
    plain = doc_of(cli(_env(world), "ieso", "oemp"))
    assert plain["lfda"]["status"] == "missing" and "--lfda" in plain["lfda"]["fix"] and plain["daily"][0]["oemp_mean"] is None
    assert all(h["oemp"] is None for h in plain["hours"]) and any("OEMP is not computed" in n for n in plain["notes"])


@pytest.mark.parametrize("name,inputs,after,days", [("ieso.interties", {"start": "2026-11-06", "days": 3}, 1, 1),
                                                     ("ieso.oemp", {"days": 1}, 0, 0)])
def test_cancellation_is_partial(world, name, inputs, after, days):
    p = subprocess.run([sys.executable, "-c", CANCEL, name, json.dumps(inputs), str(after)], capture_output=True,
                       text=True, env=_env(world), timeout=TIME_OUT, stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stderr[-2000:]
    out = json.loads(p.stdout.strip().splitlines()[-1])
    assert out["partial"] is True and len(out["days"]) == days


def test_a_changed_file_changes_the_run_hash(tmp_path):
    root, env = _world_copy(tmp_path)
    interties = ["ieso", "interties", "--start", "2026-11-06"]
    args = [(["ieso", "oemp"], "PUB_DAHourlyOntarioZonalPrice_20261106.xml"),
            (["ieso", "oemp"], "PUB_GlobalAdjustment_202611.xml"),
            (interties, "PUB_DAHourlyIntertieLMP_20261106.xml"),
            (interties, "PUB_DAIntertieSchedLimits2_20261106.xml"),
            (interties, "PUB_DAHourlyEnergyLMP_20261106_v1.csv"),
            (["markets", "constraints", "--market", "ieso", "--day", "2026-11-06"],
             "PUB_DAConstrShadowPrices_20261106_v1.xml")]
    for argv, file in args:
        before = doc_of(cli(env, *argv))["provenance"]["run"]
        time.sleep(0.05)
        p = root / file
        p.write_bytes(p.read_bytes())  # the same bytes, a new modification time
        os.utime(p, ns=(p.stat().st_atime_ns, p.stat().st_mtime_ns + 1_000_000))
        assert before != doc_of(cli(env, *argv))["provenance"]["run"], (argv, file)


@pytest.mark.parametrize("argv", [["ieso", "interties", "--days", "1", "--limit", "1"],
                                  ["markets", "constraints", "--market", "ieso", "--day", "2026-11-06"]])
def test_one_request_is_one_run_id_in_every_process(world, argv):
    """The shared `market_stamp` digests a canonical form (`definition_digest`), so a frozenset's order, which follows
    the process's hash seed, cannot give the same request another run id: a plain `Market`, no workaround here."""
    runs = {doc_of(cli(_env(world, PYTHONHASHSEED=str(seed)), *argv))["provenance"]["run"] for seed in (1, 2, 3)}
    assert len(runs) == 1, runs


def test_a_detached_backcast_is_followed_to_its_result(world, declared):
    env = _env(world)
    handle = doc_of(cli(env, "markets", "backcast", "--market", "ieso", "--rung", "E0", "--days", "2", "--detach"))
    jid = handle["job"]["id"] if isinstance(handle["job"], dict) else handle["job"]
    assert doc_of(cli(env, "jobs", "wait", jid, "--timeout-s", "120"))["state"] == "done"
    res = doc_of(cli(env, "jobs", "results", jid, "--limit", "3"))
    assert res["command"] == "markets.backcast" and res["market"] == "ieso" and res["ok"]
    Draft202012Validator(declared["markets.backcast"]["output"]).validate(res)


def test_the_view_route_serves_the_ops(world):
    p = subprocess.run([sys.executable, "-c", ROUTE], capture_output=True, text=True, env=_env(world), timeout=TIME_OUT,
                       stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stderr[-2000:]
    out = json.loads(p.stdout.strip().splitlines()[-1])
    assert out["ok"][0] == 200 and out["ok"][1]["command"] == "ieso.oemp"
    assert out["bad"][0] == 404 and out["bad"][1]["error"]["code"] == "not_found"
    assert out["input"][0] == 400 and out["input"][1]["error"]["code"] == "invalid_input"
    assert out["no_day"][0] == 200 and out["no_day"][1]["error"]["code"] == "not_found", "an expected refusal stays off the console"


def test_the_view_route_answers_a_market_with_no_files_with_200_and_the_reason(tmp_path):
    p = subprocess.run([sys.executable, "-c", NO_FILES], capture_output=True, text=True, env=_env(tmp_path / "empty"),
                       timeout=TIME_OUT, stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stderr[-2000:]
    for name, (status, doc) in json.loads(p.stdout.strip().splitlines()[-1]).items():
        assert status == 200 and doc["error"]["code"] == "unavailable", name
        assert doc["error"]["fix"], name


def test_the_provider_sees_new_files_and_has_no_archive(tmp_path, monkeypatch):
    from chatlmp_ieso.data import market_data as MD

    monkeypatch.setattr(MD, "RESCAN_S", 0.0)
    root = tmp_path / "w"
    root.mkdir()
    d = MD.IesoData(root)
    assert d.report_days("DATotals") == [] and d.archive() is None
    # what is read from your files names IESO's terms code; the cited parameter tables name none
    assert list(d.terms("prices", sources=["rt_lmp"])) == list(d.terms()) == [TERMS_CODE] and not d.terms("params")
    name ="PUB_DATotals_20261106.xml"
    (root / name).write_bytes(kit.S.fixtures()[name].encode())
    assert [x.isoformat() for x in d.report_days("DATotals")] == ["2026-11-06"]
    assert d.stamp(["DATotals"], d.report_days("DATotals"))[0][0] == name
    assert d.archive() is None  # no downloader ships: a files folder is never an archive


def test_the_monthly_global_adjustment_is_found_by_month(tmp_path):
    from datetime import date

    from chatlmp_ieso.data.market_data import IesoData

    root = tmp_path / "w"
    root.mkdir()
    name = "PUB_GlobalAdjustment_202611.xml"
    (root / name).write_bytes(kit.S.fixtures()[name].encode())
    rates = IesoData(root).global_adjustment(date(2026, 11, 1))
    assert rates[0].name == "FirstEstimateRate" and rates[0].value == 61.25
    assert IesoData(root).global_adjustment(date(2026, 10, 1)) is None


def test_a_file_gone_since_the_listing_refuses(tmp_path, monkeypatch):
    from chatlmp.agent.errors import AgentError

    from chatlmp_ieso.data import market_data as MD

    monkeypatch.setattr(MD, "RESCAN_S", 1e6)  # keep the listing
    kit.write_world(tmp_path)
    d = MD.IesoData(tmp_path)
    assert d.report_days("DAHourlyOntarioZonalPrice")
    (tmp_path / "PUB_DAHourlyOntarioZonalPrice_20261106.xml").unlink()
    with pytest.raises(AgentError, match="could not be read"):
        d.zonal_prices(d.report_days("DAHourlyOntarioZonalPrice")[0])
