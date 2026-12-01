"""MISO's ops and the generic `markets.*` ops on `--market miso`, held to the core's agent contract (the core's
tests/test_agent_contract.py and docs/agents.md "Output conventions"): one JSON document on stdout that validates
against the op's own output schema, exit codes and error blocks, examples that parse, `next`, an output model, a refusal
with its reason, `partial` on cancellation, `side_effects`, `hash_extra`. Then what the ops answer on the synthetic world
(`tests/fixtures/miso_world.py`), which has a known answer. Every process runs in the sandbox with the world's archive."""
from __future__ import annotations

import datetime as dt
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from jsonschema import Draft202012Validator

from conftest import PLUGINS, SANDBOX, sandbox_env, world_env

import miso_world as W

MISO_OPS = ["miso.elmp-effect", "miso.rdt"]
GENERIC = {
    "markets.list": ["--market", "miso"],
    "markets.guide": ["--market", "miso"],
    "markets.decompose": ["--market", "miso", "--day", "2026-03-03", "--limit", "5"],
    "markets.constraints": ["--market", "miso", "--day", "2026-03-03"],
    "markets.losses": ["--market", "miso", "--limit", "5"],
    "markets.sf": ["--market", "miso", "--limit", "3"],
    "markets.nodes": ["--market", "miso", "--day", "2026-03-03"],
    "markets.backcast": ["--market", "miso", "--rung", "E0"],
    "markets.params": ["--market", "miso", "--at", "2026-03-03", "--prefix", "rdt."],
}
IMPORT = "miso.import"  # files a person's own files: not a job, and it writes (tests/test_inbox.py runs it)
FULL = {**{k: list(v) for k, v in GENERIC.items()}, "miso.rdt": ["--day", "2026-03-03"],
        "miso.elmp-effect": ["--day", "2026-03-03"]}


def cli(*args: str, env: dict | None = None, timeout: float = 300) -> dict:
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *args], capture_output=True, text=True,
                       env=env or world_env(), timeout=timeout, stdin=subprocess.DEVNULL)
    return {"argv": ["chatlmp", *args], "code": p.returncode, "stdout": p.stdout, "stderr": p.stderr}


def probe(code: str, env: dict | None = None, timeout: float = 300) -> dict:
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env or world_env(),
                       timeout=timeout, stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stderr[-3000:]
    return json.loads(p.stdout.strip().splitlines()[-1])


def document(rec: dict) -> dict:
    lines = [x for x in rec["stdout"].splitlines() if x.strip()]
    assert len(lines) == 1, f"{rec['argv']}: {len(lines)} lines on stdout\n{rec['stdout'][:2000]}"
    return json.loads(lines[0])


def check(rec: dict, schema: dict) -> dict:
    where = " ".join(rec["argv"])
    assert rec["code"] == 0, f"{where}: exit {rec['code']}\n{rec['stdout'][:2000]}\n{rec['stderr'][-2000:]}"
    assert rec["stderr"] == "", f"{where}: {rec['stderr'][-2000:]}"
    doc = document(rec)
    Draft202012Validator(schema).validate(doc)
    assert doc["provenance"]["tool"]["name"] == "chatlmp", where
    return doc


EXIT = {"usage": 2, "invalid_input": 2, "not_found": 3, "unavailable": 4}


def refused(rec: dict, code: str) -> dict:
    where = " ".join(rec["argv"])
    assert rec["code"] == EXIT[code], f"{where}: exit {rec['code']}\n{rec['stdout'][:2000]}\n{rec['stderr'][-1500:]}"
    assert not re.search(r"Traceback", rec["stderr"]), where
    err = document(rec)["error"]
    assert err["code"] == code and err["message"] and err.get("fix"), where
    return err


@pytest.fixture(scope="module")
def declared(world) -> dict:
    return probe(r"""
import json, io, contextlib
from jsonschema import Draft202012Validator
from chatlmp.agent.cli import main
from chatlmp.agent.ops import batchable, owner, registry
from chatlmp.agent.mcp import Server, tool_def
from chatlmp_markets.testing import check_op
out = {}
for n, o in registry().items():
    if not n.startswith(("miso.", "markets.")):
        continue
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = main([*n.split("."), "--help"])
    Draft202012Validator.check_schema(o.input_schema())
    Draft202012Validator.check_schema(o.output_schema())
    t = tool_def(o)
    Draft202012Validator.check_schema(t["inputSchema"]); Draft202012Validator.check_schema(t["outputSchema"])
    out[n] = {"help_code": code, "help": buf.getvalue(), "contract": check_op(o), "owner": owner(n),
              "side_effects": o.side_effects, "long": o.long, "batchable": batchable(o), "group": o.group,
              "first_example": o.examples[0], "description": t["description"]}
print(json.dumps({"ops": out, "mcp": [t["name"] for t in Server(None, all_tools=True).tool_list()]}))
""")


@pytest.fixture(scope="module")
def schemas(declared) -> dict:
    return probe(r"""
import json
from chatlmp.agent.ops import registry
print(json.dumps({n: o.output_schema() for n, o in registry().items() if n.startswith(("miso.", "markets."))}))
""")


# ---- what the ops declare ------------------------------------------------------------------------------------------
def test_the_miso_ops_register_with_the_plugin(declared):
    assert sorted(n for n in declared["ops"] if n.startswith("miso.")) == sorted([*MISO_OPS, IMPORT])
    assert all(declared["ops"][n]["owner"] == "miso" for n in [*MISO_OPS, IMPORT])
    assert {"miso_rdt", "miso_elmp_effect", "miso_import"} <= set(declared["mcp"])
    assert all(declared["ops"][n]["owner"] == "markets" for n in GENERIC)


def test_the_import_writes_is_no_job_and_says_it_only_files_hand_downloads(declared):
    d = declared["ops"][IMPORT]
    assert d["side_effects"] is True and d["long"] is False and d["group"] == "markets"
    assert "downloaded by hand" in d["help"] and "forbid automated access" in d["help"]


@pytest.mark.parametrize("name", [*MISO_OPS, IMPORT, *GENERIC])
def test_help_examples_and_next(declared, name):
    d = declared["ops"][name]
    assert d["help_code"] == 0 and "examples:\n" in d["help"] and "\nnext:\n" in d["help"], d["help"]
    assert not d["contract"], d["contract"]  # examples parse to this op, next steps, models, strict inputs, hash_extra


def test_the_mcp_descriptions_carry_the_statements_or_point_at_them(declared):
    """An MCP client cannot run --help. A miso tool's description has the statements; a generic tool, shared by every
    market, points at its whole summary through the schema tool, which carries MISO's statements and the pointer to
    `markets guide --market miso` (`test_the_schema_tool_returns_the_statements_over_mcp`)."""
    for name in MISO_OPS:
        assert "Never score an ex-ante back-cast" in declared["ops"][name]["description"], name
    # The core cuts a generic op's MCP description to a short brief (`Op.brief`, then "The whole summary: `schema` with
    # command ..."), so neither the statements MISO adds to a generic op's summary nor its pointer at the market's guide
    # fit in the description any more: the description points at the schema tool, and the whole summary (what `schema`
    # and --help give) holds the pointer at the guide.
    for name in GENERIC:
        d = declared["ops"][name]
        assert "`schema` with command" in d["description"] and "# MISO" not in d["first_example"], name
        assert "markets guide --market miso" in " ".join(d["help"].split()), name


def test_the_schema_tool_returns_the_statements_over_mcp(world):
    doc = json.dumps(document(cli("schema", "markets.backcast")))
    assert "Never score an ex-ante back-cast" in doc and "markets guide --market miso" in doc


@pytest.mark.parametrize("name", MISO_OPS)
def test_flags_output_model_and_strict_inputs(declared, name):
    d = declared["ops"][name]
    assert d["side_effects"] is False and d["long"] is True and d["batchable"] is None, name
    assert d["group"] == "markets"


# ---- the output contract --------------------------------------------------------------------------------------------
@pytest.mark.parametrize("name", sorted(FULL))
def test_output_contract(world, schemas, name):
    doc = check(cli(*name.split("."), *FULL[name]), schemas[name])
    assert doc["command"] == name
    if name not in ("markets.list", "markets.guide"):
        assert doc["provenance"]["market"]["id"] == "miso" and doc["provenance"]["run"]
    if name.startswith("miso."):
        assert doc["provenance"]["terms"] == ["miso-files:forbidden.none.forbidden@2026-11-07"]


def test_a_generic_result_names_the_terms_of_your_miso_files(world):
    """`MisoData.terms`: a `markets.*` result read from the files you saved names their terms code (the one every parse
    carries) in `provenance.terms`, and the listing names it as the market's; the parameter tables cite MISO's public
    governing documents, so a `markets.params` result names none."""
    from chatlmp_miso.data._meta import TERMS_CODE

    assert document(cli("markets", "decompose", *GENERIC["markets.decompose"][:4]))["provenance"]["terms"] == [TERMS_CODE]
    assert document(cli("markets", "params", *GENERIC["markets.params"]))["provenance"]["terms"] == []
    assert document(cli("markets", "list", "--market", "miso"))["markets"][0]["terms"] == [TERMS_CODE]


def test_a_re_clear_names_what_it_inferred(world):
    doc = document(cli("markets", "backcast", "--market", "miso", "--rung", "E2"))
    assert any("unit commitment" in x for x in doc["provenance"]["inferred"]), doc["provenance"]["inferred"]
    assert not any("does not say" in x for x in doc["provenance"]["inferred"])


def test_the_guide_states_the_offer_lag(world):
    brief = document(cli("markets", "guide", "--market", "miso"))["market"]
    assert brief["offer_disclosure"]["lag"] == "3 months" and brief["offer_disclosure"]["masked"] is True
    assert "region only" in brief["offer_disclosure"]["note"]


def test_the_jobs_detach_wait_and_results(world, schemas):
    h = check(cli("miso", "rdt", "--day", "2026-03-02", "--detach"), schemas["miso.rdt"])
    jid = h["job"]["id"] if isinstance(h["job"], dict) else h["job"]
    wait = document(cli("jobs", "wait", jid, "--timeout-s", "120"))
    assert wait["state"] == "done", wait
    assert document(cli("jobs", "results", jid))["days"] == ["2026-03-02"]


# ---- answers on the world, against what it knows -----------------------------------------------------------------------
def test_rdt_day_ahead(world, schemas):
    doc = check(cli("miso", "rdt", "--day", "2026-03-03", "--limit", "1000"), schemas["miso.rdt"])
    d = world.days[1]
    bound = {h: d.eta_ns[i] for i, h in enumerate(W.HOURS) if d.eta_ns[i] > 0}
    assert {r["hour_ending"] for r in doc["binding"]} == set(bound)
    assert all(r["direction"] == "north_to_south" for r in doc["binding"])
    assert doc["summary"]["by_direction"] == {"north_to_south": len(bound), "south_to_north": 0}
    for r in doc["binding"]:
        eta = bound[r["hour_ending"]]
        assert r["posted"] == pytest.approx(-eta) and r["mu"] == pytest.approx(eta)
        assert r["penalty_priced"] is False and r["north_central_weight"] == pytest.approx(W.NC_SHARE)
        mec = d.mec[r["hour_ending"]]
        assert r["mec"] == pytest.approx(mec, abs=0.006)
        assert r["north_central"] == pytest.approx(mec - (1 - W.NC_SHARE) * eta, abs=0.01)
        assert r["south"] == pytest.approx(mec + W.NC_SHARE * eta, abs=0.01)
        assert r["rdt_in_mcc"]["north_central"] == pytest.approx(r["north_central"] - r["mec"], abs=1e-3)
        assert r["rdt_in_mcc"]["south"] == pytest.approx(r["south"] - r["mec"], abs=1e-3)
    assert doc["limits"]["north_to_south_mw"] == 3000 and doc["limits"]["names"]["north_to_south"] == "RDT_MW_SO"
    assert doc["penalty"]["class"] == "rdt" and doc["penalty"]["bands"]
    assert doc["provenance"]["inferred"], "the weight's source must be marked inferred"
    assert "RDT duals sit inside every node's MCC" in doc["notes"][0]


def test_rdt_weight_override_marks_provenance_and_moves_prices(world):
    doc = document(cli("miso", "rdt", "--day", "2026-03-03", "--north-central-weight", "0.5", "--limit", "1000"))
    assert any("given by the caller" in x for x in doc["provenance"]["inferred"])
    r = doc["binding"][0]
    assert r["north_central_weight"] == 0.5 and r["south"] == pytest.approx(r["mec"] + 0.5 * r["mu"], abs=1e-3)


def test_rdt_real_time_reads_the_rt_report(world):
    day = world.dates[-1]
    doc = document(cli("miso", "rdt", "--run", "rt", "--day", day.isoformat(), "--limit", "1000"))
    assert doc["run"] == "rt" and doc["summary"]["binding_intervals"] == 6
    r = doc["binding"][0]
    assert "north_central" not in r and "flow_mw" in r
    assert any("ex-post" in n for n in doc["notes"])


def test_rdt_scheduled_flow_is_joined_when_the_file_lists_the_constraint(world, tmp_path):
    """The fixture's flow file reports the other direction, so the join is proved on a copy reporting the same one."""
    import miso_synth as S

    day = world.dates[-1]
    published = day + dt.timedelta(days=1)
    root = tmp_path / "archive"
    shutil.copytree(world_archive(), root)
    name, data = S.irsf(published)
    folder = root / "rt_irsf" / published.isoformat()
    (folder / name).write_bytes(data.replace(b"RDT_SO_MW", b"RDT_MW_SO"))
    env = world_env(CHATLMP_MISO_ARCHIVE=str(root))
    doc = document(cli("miso", "rdt", "--run", "rt", "--day", day.isoformat(), "--limit", "1000", env=env))
    assert sum(r["flow_mw"] is not None for r in doc["binding"]) >= 1


def world_archive() -> Path:
    from conftest import WORLD

    return WORLD / "archive"


def test_rdt_penalty_flag_from_the_posted_curve(world):
    """A binding row priced exactly at a step of its posted curve is flagged; the world has none, so it is proved on
    the parser's fixture."""
    from chatlmp_miso.commands.rdt import _is_penalty
    from chatlmp_miso.data import parse
    from chatlmp_miso.data.records import BindingConstraint

    from conftest import SYNTHETIC

    rec: BindingConstraint = parse(SYNTHETIC / "20261102_rt_pbc.csv").records[0]
    assert not _is_penalty(12.0, rec, [(0.0, 40.0)])
    assert _is_penalty(40.0, rec, [(0.0, 40.0)]) and _is_penalty(500.0, rec, [])  # a step of the row's curve


def test_elmp_effect(world, schemas):
    doc = check(cli("miso", "elmp-effect", "--day", "2026-03-03", "--limit", "100"), schemas["miso.elmp-effect"])
    assert doc["settles"] == "ex_post" and doc["flag_usd"] == 1.0
    flagged = [r["hour_ending"] for r in doc["intervals"] if r["flagged"]]
    assert flagged == list(W.ELMP_HOURS)
    for r in doc["intervals"]:
        assert r["delta_mec"] == pytest.approx(W.ELMP_LIFT if r["flagged"] else 0.0, abs=0.006)
    assert doc["summary"]["flagged_intervals"] == 2 and doc["summary"]["mean_delta_mec"] == pytest.approx(
        2 * W.ELMP_LIFT / 24, abs=1e-3)
    assert doc["total_locations"] == len(world.nodes) + 1
    assert doc["locations"][0]["delta_lmp"] == pytest.approx(2 * W.ELMP_LIFT / 24, abs=0.02)
    assert any("Never score" in n for n in doc["notes"])
    assert doc["provenance"]["inferred"]


def test_elmp_location_filter_and_limit(world):
    doc = document(cli("miso", "elmp-effect", "--day", "2026-03-03", "--location", "HUB", "--limit", "5"))
    assert [x["location"] for x in doc["locations"]] == [W.HUB]


def test_the_limit_is_presentation_not_part_of_the_run(world):
    """The limit never changes the run: a later call with a higher limit shows more, from the same job."""
    a = document(cli("miso", "rdt", "--day", "2026-03-03", "--limit", "1"))
    b = document(cli("miso", "rdt", "--day", "2026-03-03", "--limit", "4"))
    assert a["provenance"]["run"] == b["provenance"]["run"]
    assert len(a["binding"]) == 1 and len(b["binding"]) > 1 and a["total"] == b["total"]


def test_rdt_ranges_across_a_window(world):
    doc = document(cli("miso", "rdt", "--day", "2026-03-03", "--days", "2", "--limit", "1"))
    assert doc["days"] == ["2026-03-02", "2026-03-03"]


# ---- refusals ----------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("name,what", [("rdt", "da_pbc"), ("elmp-effect", "da_exante_lmp")])
def test_a_missing_archive_is_refused_with_the_reason(tmp_path, name, what):
    env = sandbox_env(CHATLMP_PLUGINS=PLUGINS, CHATLMP_MISO_ARCHIVE=str(tmp_path / "nothing"))
    err = refused(cli("miso", name, env=env), "unavailable")
    assert what in err["message"] and "nothing is filed" in err["message"]
    assert "chatlmp miso import --files" in err["fix"] and "forbid automated access" in err["fix"]


@pytest.mark.parametrize("name", ["rdt", "elmp-effect"])
def test_no_markets_plugin_means_no_market_ops_at_all(name):
    rec = cli("miso", name, env=sandbox_env(CHATLMP_PLUGINS="chatlmp_markets.plugin"))
    assert rec["code"] == 2 and document(rec)["error"]["code"] == "usage"


def test_a_day_without_prices_is_not_found(world):
    err = refused(cli("miso", "rdt", "--day", "2026-03-20"), "not_found")
    assert "no prices for 2026-03-20" in err["message"] and "2026-03-02" in err["fix"]


def test_a_day_without_its_power_balance_report_is_refused(world, tmp_path):
    root = tmp_path / "archive"
    shutil.copytree(world_archive(), root)
    shutil.rmtree(root / "da_pbc" / "2026-03-02")
    err = refused(cli("miso", "rdt", "--day", "2026-03-03", env=world_env(CHATLMP_MISO_ARCHIVE=str(root))), "unavailable")
    assert "da_pbc" in err["message"] and "2026-03-03" in err["message"] and "chatlmp miso import" in err["fix"]


def test_one_day_of_a_window_missing_is_reported_not_fatal(world, tmp_path):
    root = tmp_path / "archive"
    shutil.copytree(world_archive(), root)
    shutil.rmtree(root / "da_expost_lmp" / "2026-03-02")
    doc = document(cli("miso", "elmp-effect", "--day", "2026-03-03", "--days", "2", env=world_env(CHATLMP_MISO_ARCHIVE=str(root))))
    assert doc["days"] == ["2026-03-03"] and doc["days_without_data"][0]["day"] == "2026-03-02"
    assert "da_expost_lmp" in doc["days_without_data"][0]["reason"]


def test_a_filed_report_with_no_rows_means_the_rdt_did_not_bind(world, tmp_path):
    import miso_synth as S

    root = tmp_path / "archive"
    shutil.copytree(world_archive(), root)
    day = world.dates[0]
    published = day - dt.timedelta(days=1)
    name, data = S.pbc("da", published, binding=False)
    folder = root / "da_pbc" / published.isoformat()
    for f in folder.iterdir():
        f.unlink()
    (folder / name).write_bytes(data)
    doc = document(cli("miso", "rdt", "--day", day.isoformat(), env=world_env(CHATLMP_MISO_ARCHIVE=str(root))))
    assert doc["binding"] == [] and doc["total"] == 0 and doc["days"] == [day.isoformat()]


@pytest.mark.parametrize("args,code,words", [
    (["miso", "rdt", "--run", "dam"], "invalid_input", "da"),
    (["miso", "rdt", "--days", "0"], "invalid_input", "days"),
    (["miso", "rdt", "--north-central-weight", "1.5"], "invalid_input", "north_central_weight"),
    (["miso", "elmp-effect", "--frobnicate", "1"], "usage", "unrecognized"),
])
def test_error_contract(world, args, code, words):
    err = refused(cli(*args), code)
    assert words in err["message"], err


def test_the_rt_run_has_no_elmp_effect_flag(declared):
    """Real time has no ex-ante file: the op takes no --run at all."""
    assert not re.search(r"--run\b", declared["ops"]["miso.elmp-effect"]["help"])


# ---- cancellation and hashing ------------------------------------------------------------------------------------------
def test_a_cancelled_job_is_partial_with_the_days_it_finished(world):
    doc = probe(r"""
import json
from chatlmp.agent.ops import Ctx, get, validate
res = {}
for name, inputs in (("miso.rdt", {"day": "2026-03-03", "days": 2}), ("miso.elmp-effect", {"day": "2026-03-03", "days": 2})):
    calls = []
    def cancelled():
        calls.append(1)
        return len(calls) > 1
    op = get(name)
    out = op.fn(validate(op, inputs), Ctx(cancelled=cancelled))
    res[name] = {"partial": out.get("partial"), "days": out["days"]}
print(json.dumps(res))
""")
    assert doc == {n: {"partial": True, "days": ["2026-03-02"]} for n in ("miso.rdt", "miso.elmp-effect")}


def test_a_job_cancelled_before_its_first_day_answers_partial_not_a_refusal(world):
    doc = probe(r"""
import json
from chatlmp.agent.ops import Ctx, get, validate
op = get("miso.rdt")
out = op.fn(validate(op, {"day": "2026-03-03"}), Ctx(cancelled=lambda: True))
print(json.dumps({"partial": out.get("partial"), "days": out["days"], "binding": out["binding"]}))
""")
    assert doc == {"partial": True, "days": [], "binding": []}


RUN_HASH = [(("miso", "elmp-effect", "--day", "2026-03-03"), "da_exante_lmp/2026-03-03"),
            (("miso", "elmp-effect", "--day", "2026-03-03"), "da_expost_lmp/2026-03-03"),
            (("miso", "rdt", "--day", "2026-03-03"), "da_pbc/2026-03-02"),
            (("miso", "rdt", "--day", "2026-03-03"), "da_exante_lmp/2026-03-03"),
            (("miso", "rdt", "--run", "rt", "--day", "2026-03-03"), "rt_pbc/2026-03-04"),
            (("miso", "rdt", "--run", "rt", "--day", "2026-03-03"), "rt_irsf/2026-03-04")]


@pytest.mark.parametrize("args,folder", RUN_HASH, ids=[f"{a[1]}-{f.split('/')[0]}" for a, f in RUN_HASH])
def test_the_run_hash_follows_each_file_it_reads(world, tmp_path, args, folder):
    root = tmp_path / "archive"
    shutil.copytree(world_archive(), root, copy_function=shutil.copy2)
    env = world_env(CHATLMP_MISO_ARCHIVE=str(root))
    before = document(cli(*args, env=env))["provenance"]["run"]
    assert document(cli(*args, env=env))["provenance"]["run"] == before, "not stable across processes"
    f = next(p for p in (root / folder).iterdir() if p.is_file())
    f.write_bytes(f.read_bytes() + b"\n")  # a re-filed version of the report: a changed vintage
    assert document(cli(*args, env=env))["provenance"]["run"] != before


def test_the_run_hash_follows_the_masked_package(world, tmp_path):
    from conftest import WORLD

    masked = tmp_path / "masked"
    shutil.copytree(WORLD / "masked", masked, copy_function=shutil.copy2)
    env = world_env(CHATLMP_MISO_MASKED=str(masked))
    before = document(cli("miso", "rdt", "--day", "2026-03-03", env=env))["provenance"]["run"]
    f = next(masked.rglob("aggregates.csv"))
    f.write_bytes(f.read_bytes() + b"\n")
    assert document(cli("miso", "rdt", "--day", "2026-03-03", env=env))["provenance"]["run"] != before


def test_the_ops_do_not_write_the_archive(world):
    root = world_archive()
    stamp = lambda: sorted((str(p), p.stat().st_mtime_ns, p.stat().st_size) for p in root.rglob("*") if p.is_file())
    before = stamp()
    document(cli("miso", "rdt", "--day", "2026-03-03"))
    document(cli("miso", "elmp-effect", "--day", "2026-03-03"))
    assert stamp() == before


# ---- the view's route -----------------------------------------------------------------------------------------------------
def test_the_view_route_answers_with_the_op_documents(world):
    doc = probe(r"""
import json
from fastapi.testclient import TestClient
from chatlmp.api.app import app
c = TestClient(app, base_url="http://127.0.0.1:8770")
out = {}
r = c.post("/api/miso/op/miso.rdt", json={"day": "2026-03-03", "limit": 2})
out["rdt"] = [r.status_code, r.json()["days"], len(r.json()["binding"]), r.json()["total"]]
r = c.post("/api/miso/op/elmp-effect", json={"day": "2026-03-03", "limit": 2})
out["elmp"] = [r.status_code, len(r.json()["locations"])]
r = c.post("/api/miso/op/miso.rdt", json={"day": "2026-01-01"})
out["refused"] = [r.status_code, r.json()["error"]["code"]]
r = c.post("/api/miso/op/dc", json={})
out["other"] = [r.status_code]
r = c.post("/api/miso/op/rdt", json={"bogus": 1})
out["bad"] = [r.status_code, r.json()["error"]["code"]]
r = c.post("/api/miso/op/miso.rdt", json={}, headers={"Origin": "http://evil.example"})
out["foreign"] = [r.status_code]
print(json.dumps(out))
""")
    assert doc["rdt"][0] == 200 and doc["rdt"][1] == ["2026-03-03"] and doc["rdt"][2] == 2 and doc["rdt"][3] > 2
    assert doc["elmp"] == [200, 2] and doc["refused"] == [200, "not_found"] and doc["other"] == [404]
    assert doc["bad"] == [400, "invalid_input"] and doc["foreign"] == [403]


def test_the_route_answers_an_expected_refusal_with_200_and_the_error_document(tmp_path):
    """A browser logs every 4xx as a console error, and a market with no file for the day is an ordinary day."""
    doc = probe(r"""
import json
from fastapi.testclient import TestClient
from chatlmp.api.app import app
r = TestClient(app, base_url="http://127.0.0.1:8770").post("/api/miso/op/miso.rdt", json={})
print(json.dumps([r.status_code, r.json()["error"]["code"], r.json()["error"]["message"]]))
""", env=sandbox_env(CHATLMP_PLUGINS=PLUGINS, CHATLMP_MISO_ARCHIVE=str(tmp_path / "none")))
    assert doc[:2] == [200, "unavailable"] and "miso" in doc[2]


def test_a_failure_that_is_no_ordinary_refusal_keeps_its_status(monkeypatch):
    import chatlmp.agent.ops as ops
    from chatlmp.agent.errors import AgentError
    from chatlmp_miso import api

    monkeypatch.setattr(ops, "registry", lambda: {"miso.boom": None})
    for code, status in (("refused", 403), ("invalid_input", 400), ("internal", 500)):
        def fail(*_a, **_k):
            raise AgentError(code, "no")
        monkeypatch.setattr(ops, "run_op", fail)
        got, doc = api.run("miso.boom", {})
        assert (got, doc["error"]["code"]) == (status, code)


@pytest.mark.parametrize("name, args", [("rdt", ["--day", "2026-03-03"]), ("elmp-effect", ["--day", "2026-03-03"])])
def test_a_result_with_money_says_its_currency(world, name, args):
    assert document(cli("miso", name, *args))["currency"] == "USD"


@pytest.mark.parametrize("name", ["miso.rdt", "miso.elmp-effect"])
def test_the_currency_is_read_from_the_market_not_assumed(world, name):
    doc = probe(rf"""
import json
from chatlmp.agent.ops import get, validate
from chatlmp_markets.commands import common as K
K.market_currency = lambda m, day=None: "CAD"
import chatlmp_miso.plugin
class Ctx:
    progress = None
    def cancelled(self): return False
op = get({name!r})
print(json.dumps(op.fn(validate(op, {{"day": "2026-03-03"}}), Ctx())["currency"]))
""")
    assert doc == "CAD"


def test_the_regional_prices_keep_the_load_weighted_mean():
    """Each side's price, weighted by the reference's shares, is MEC again, for the extreme weights too."""
    from chatlmp_miso.rules import rdt

    for w in (0.0, 0.3, 1.0):
        out = rdt.regional_prices(50.0, 10.0, 0.0, w)
        assert np.isclose(w * out[rdt.FROM] + (1 - w) * out[rdt.TO], 50.0)


# ---- damaged archives, missing inputs, silent results ------------------------------------------------------------------
def copied(tmp_path) -> tuple[Path, dict]:
    root = tmp_path / "archive"
    shutil.copytree(world_archive(), root)
    return root, world_env(CHATLMP_MISO_ARCHIVE=str(root))


def damage(folder: Path) -> Path:
    f = next(p for p in folder.iterdir() if p.is_file())
    f.write_bytes(b"this is not a report\n")
    return f


def test_a_damaged_report_is_reported_for_its_day_and_the_window_goes_on(world, tmp_path):
    root, env = copied(tmp_path)
    f = damage(root / "da_pbc" / "2026-03-01")
    doc = document(cli("miso", "rdt", "--day", "2026-03-03", "--days", "2", env=env))
    assert doc["days"] == ["2026-03-03"] and f.name in doc["days_without_data"][0]["reason"]


@pytest.mark.parametrize("args,folder", [(("miso", "rdt", "--day", "2026-03-02"), "da_pbc/2026-03-01"),
                                         (("miso", "elmp-effect", "--day", "2026-03-02"), "da_expost_lmp/2026-03-02"),
                                         (("markets", "decompose", "--market", "miso", "--day", "2026-03-02"),
                                          "da_exante_lmp/2026-03-02")], ids=["rdt", "elmp", "decompose"])
def test_a_damaged_report_alone_is_refused_naming_it_with_a_real_fix(world, tmp_path, args, folder):
    root, env = copied(tmp_path)
    f = damage(root / folder)
    err = refused(cli(*args, env=env), "unavailable")
    assert f.name in err["message"] and "chatlmp miso import" in err["fix"] and "schema" not in err["fix"]


def test_an_unreadable_report_is_refused_not_a_bug(world, tmp_path):
    root, env = copied(tmp_path)
    env = {**env, "CHATLMP_AGENT_DATA": str(tmp_path / "agent")}  # permissions are no vintage: no earlier run answers
    f = next((root / "da_pbc" / "2026-03-01").iterdir())
    f.chmod(0)
    try:
        err = refused(cli("miso", "rdt", "--day", "2026-03-02", env=env), "unavailable")
    finally:
        f.chmod(0o600)
    assert f.name in err["message"]


def with_masked(tmp_path, edit) -> dict:
    from conftest import WORLD

    masked = tmp_path / "masked"
    shutil.copytree(WORLD / "masked", masked)
    edit(masked)
    return world_env(CHATLMP_MISO_MASKED=str(masked))


def test_one_unpublished_hour_blanks_only_that_hour(world, tmp_path):
    import pandas as pd

    day = world.dates[1]
    hours = [i + 1 for i, v in enumerate(world.days[1].eta_ns) if v > 0]
    def edit(masked):
        f = next(p for p in masked.rglob("aggregates.csv") if day.isoformat() in str(p))
        t = pd.read_csv(f)
        t.loc[t["hour"] == hours[0], "demand"] = None
        t.to_csv(f, index=False)
    doc = document(cli("miso", "rdt", "--day", day.isoformat(), "--limit", "1000", env=with_masked(tmp_path, edit)))
    blank = [r for r in doc["binding"] if r["hour_ending"] == hours[0]]
    assert blank[0]["north_central"] is None and blank[0]["mec"] is not None
    assert all(r["north_central"] is not None for r in doc["binding"] if r["hour_ending"] != hours[0])
    assert any("no regional prices" in n for n in doc["notes"])


def test_a_day_without_a_weight_keeps_its_rows_and_says_so(world, tmp_path):
    day = world.dates[0]
    def edit(masked):
        shutil.rmtree(next(p for p in masked.iterdir() if p.name == day.isoformat()))
    doc = document(cli("miso", "rdt", "--day", world.dates[1].isoformat(), "--days", "2", "--limit", "1000",
                       env=with_masked(tmp_path, edit)))
    rows = [r for r in doc["binding"] if r["day"] == day.isoformat()]
    assert rows and all(r["mec"] is not None and r["north_central"] is None for r in rows)
    assert any("no regional prices" in n and day.isoformat() in n for n in doc["notes"])


def test_a_bad_masked_package_does_not_refuse_the_rdt(world, tmp_path):
    day = world.dates[1]
    def edit(masked):
        f = next(p for p in masked.rglob("aggregates.csv") if day.isoformat() in str(p))
        f.write_text(f.read_text().replace("demand", "dmd"))
    doc = document(cli("miso", "rdt", "--day", day.isoformat(), "--limit", "1000", env=with_masked(tmp_path, edit)))
    assert doc["binding"] and doc["binding"][0]["north_central"] is None
    assert any("masked-supply package could not be read" in n for n in doc["notes"])


def test_the_published_load_share_is_the_first_source_of_the_weight(world, tmp_path):
    import miso_synth as S

    root, env = copied(tmp_path)
    day = world.dates[1]
    name, data = S.la_rg(day)
    folder = root / "sr_la_rg" / day.isoformat()
    folder.mkdir(parents=True)
    (folder / name).write_bytes(data)
    doc = document(cli("miso", "rdt", "--day", day.isoformat(), "--limit", "1000", env=env))
    assert "sr_la_rg" in doc["provenance"]["read"]["products"]
    assert any("sr_la_rg" in x for x in doc["provenance"]["inferred"])
    assert doc["binding"][0]["north_central_weight"] != pytest.approx(W.NC_SHARE)  # not the masked aggregates' share


def rewrite_pbc(root: Path, folder: str, old: str, new: str) -> None:
    f = next((root / "da_pbc" / folder).iterdir())
    text = f.read_text()
    assert old in text
    f.write_text(text.replace(old, new, 1))


def first_posted(root: Path, folder: str) -> str:
    f = next((root / "da_pbc" / folder).iterdir())
    line = next(x for x in f.read_text().splitlines() if "RDT_MW_SO" in x)
    return line.split(",")[2].strip()


def test_a_positive_posted_shadow_price_is_noted_not_fatal(world, tmp_path):
    root, env = copied(tmp_path)
    posted = first_posted(root, "2026-03-02")
    rewrite_pbc(root, "2026-03-02", posted, posted.lstrip("-"))
    doc = document(cli("miso", "rdt", "--day", "2026-03-03", "--limit", "1000", env=env))
    assert all(r["mu"] > 0 for r in doc["binding"]) and any("positive shadow price" in n for n in doc["notes"])
    assert any("unverified" in x for x in doc["provenance"]["inferred"])


def test_a_row_priced_at_a_penalty_step_is_flagged(world, tmp_path):
    root, env = copied(tmp_path)
    rewrite_pbc(root, "2026-03-02", first_posted(root, "2026-03-02"), "-40.00")
    doc = document(cli("miso", "rdt", "--day", "2026-03-03", "--limit", "1000", env=env))
    assert doc["summary"]["penalty_priced"] == 1
    assert [r["mu"] for r in doc["binding"] if r["penalty_priced"]] == [40.0]


def test_only_a_power_balance_report_says_the_prices_are_missing(world, tmp_path):
    root, env = copied(tmp_path)
    shutil.rmtree(root / "da_exante_lmp")
    err = refused(cli("miso", "rdt", env=env), "unavailable")
    assert "no da_exante_lmp reports are filed" in err["message"] and "nothing is filed" not in err["message"]


def test_the_real_time_default_day_is_the_last_with_its_report(world, tmp_path):
    import miso_synth as S

    root, env = copied(tmp_path)
    shutil.rmtree(root / "rt_pbc")
    first = world.dates[0]
    published = first + dt.timedelta(days=1)
    name, data = S.pbc("rt", published)
    folder = root / "rt_pbc" / published.isoformat()
    folder.mkdir(parents=True)
    (folder / name).write_bytes(data)
    assert document(cli("miso", "rdt", "--run", "rt", env=env))["days"] == [first.isoformat()]


def test_a_missing_flow_report_is_said(world, tmp_path):
    root, env = copied(tmp_path)
    shutil.rmtree(root / "rt_irsf")
    doc = document(cli("miso", "rdt", "--run", "rt", "--day", world.dates[-1].isoformat(), env=env))
    assert all(r["flow_mw"] is None for r in doc["binding"]) and any("rt_irsf" in n for n in doc["notes"])
    assert "rt_irsf" not in doc["provenance"]["read"]["products"]


def test_the_weight_override_is_refused_on_the_real_time_run(world):
    err = refused(cli("miso", "rdt", "--run", "rt", "--north-central-weight", "0.5"), "invalid_input")
    assert "day-ahead" in err["message"]


def test_a_location_filter_ignores_case_and_says_when_nothing_matches(world):
    assert [x["location"] for x in document(cli("miso", "elmp-effect", "--day", "2026-03-03", "--location", "hub"))["locations"]] == [W.HUB]
    doc = document(cli("miso", "elmp-effect", "--day", "2026-03-03", "--location", "NOPE"))
    assert doc["locations"] == [] and any("no CPNode name contains" in n for n in doc["notes"])


def test_nodes_in_only_one_file_are_said(world, tmp_path):
    root, env = copied(tmp_path)
    f = next((root / "da_expost_lmp" / "2026-03-03").iterdir())
    f.write_text(f.read_text().replace("SYN.N00", "SYN.X00"))
    doc = document(cli("miso", "elmp-effect", "--day", "2026-03-03", env=env))
    assert any("only in" in n for n in doc["notes"])


def test_a_real_jobs_cancel_marks_a_miso_job_partial(world, tmp_path):
    """A runner held before its first day, cancelled through the CLI, then let go: a cancelled job, its result partial."""
    import json as J
    import time

    hooks = tmp_path / "hooks"
    hooks.mkdir()
    spec = tmp_path / "spec.json"
    point = "store.replace.job.json"
    spec.write_text(J.dumps({"dir": str(hooks), "main": "chatlmp.agent.jobs", "pause": {point: 1}}))
    env = world_env(CHATLMP_AGENT_DATA=str(tmp_path / "agent"), CHATLMP_TEST_HOOKS=str(spec))
    jid = document(cli("miso", "rdt", "--day", "2026-03-03", "--days", "2", "--detach", env=env))["job"]
    jid = jid["id"] if isinstance(jid, dict) else jid
    end = time.time() + 120
    while not (hooks / point).exists():
        assert time.time() < end, "the runner never reached its point"
        time.sleep(0.02)
    plain = {k: v for k, v in env.items() if k != "CHATLMP_TEST_HOOKS"}
    assert document(cli("jobs", "cancel", jid, env=plain))["job"] == jid
    (hooks / f"{point}.go").touch()
    cli("jobs", "wait", jid, "--timeout-s", "120", env=plain)
    assert document(cli("jobs", "status", jid, env=plain))["state"] == "cancelled"
    out = document(cli("jobs", "results", jid, env=plain))
    assert out["partial"] is True and out["days"] == [] and out["job"]["state"] == "cancelled"


def test_every_read_of_market_data_is_in_the_run_hash(world):
    """The shared kit runs each op's `hash_extra` and then the op on a recording `MarketData`: what the op read and the hash
    did not stamp would answer a stale result from an old run."""
    out = probe(r"""
import json
from chatlmp.agent.ops import registry
from chatlmp_markets import testing as kit
ops = registry()
day = "2026-03-03"
one_day = {"market": "miso", "day": day}
cases = {"markets.decompose": one_day, "markets.constraints": one_day, "markets.losses": one_day, "markets.sf": one_day,
         "markets.nodes": one_day, "markets.params": {"market": "miso", "at": day},
         "markets.guide": {"market": "miso"}, "markets.list": {"market": "miso"},
         "markets.backcast": {"market": "miso", "rung": "E1"}, "miso.rdt": {"day": day}, "miso.elmp-effect": {"day": day}}
print(json.dumps({n: kit.uncovered_reads(ops[n], i, "miso") for n, i in cases.items()}))
""")
    assert not {n: v for n, v in out.items() if v}, out


def test_the_market_pickles_for_a_process_pool():
    import pickle

    from chatlmp_markets import Market
    from chatlmp_miso.market import MARKET

    again = pickle.loads(pickle.dumps(MARKET))
    assert type(again) is Market and again == MARKET
