"""CAISO's ops held to the core's agent contract (docs/agents.md "Output conventions"), and the generic `markets.*` ops
on CAISO: each runs as its own CLI process on a synthetic archive and prints one JSON document that validates against
its own schema, refuses with the reason on what it lacks, answers `partial` on cancellation, and declares `side_effects`
and `hash_extra`. Nothing is fetched."""
from __future__ import annotations

import datetime as dt
import json
import shlex
import subprocess
import sys
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

import caiso_world as CW
import hardening_support as H
import synthetic_caiso as SC
from chatlmp_caiso import files as F
from chatlmp_caiso.commands import notes as N
from chatlmp_markets.commands.markets import INCOMPLETE_LIST
from conftest import sandbox_env

RT_DAY = dt.date(2026, 3, 8)  # the day of the real-time fixture

CAISO_OPS = ["caiso.footprint", "caiso.ghg", "caiso.ir", "caiso.files", "caiso.import"]
EVERY = {
    "caiso.footprint": ["--on", "2026-11-01"],
    "caiso.ghg": ["--start", "2026-10-01", "--days", "3"],
    "caiso.ir": ["--start", "2026-11-01", "--days", "1"],
    "caiso.files": [],
    "markets.list": ["--market", "caiso"],
    "markets.decompose": ["--market", "caiso", "--day", "2026-10-01", "--limit", "3"],
    "markets.constraints": ["--market", "caiso", "--day", "2026-10-01"],
    "markets.losses": ["--market", "caiso", "--day", "2026-10-01", "--limit", "3"],
    "markets.sf": ["--market", "caiso", "--day", "2026-10-01", "--limit", "2"],
    "markets.backcast": ["--market", "caiso", "--rung", "E0", "--start", "2026-10-01", "--days", "3"],
    "markets.params": ["--market", "caiso", "--at", "2026-10-01", "--prefix", "ir.", "--limit", "3"],
    "markets.guide": ["--market", "caiso"],
}


@pytest.fixture(scope="module")
def world():
    root = H.SANDBOX / "pytest" / "world-ops"
    if root.exists():
        import shutil
        shutil.rmtree(root)
    CW.build_archive(root / "archive", pre_edam=True)
    return root / "archive", root / "results"


def run(world, *args, env=None, input_=None):
    a, r = world
    e = env or H.environment(a, r)
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *args], capture_output=True, text=True, env=e,
                       stdin=subprocess.DEVNULL, timeout=240, cwd=H.ROOT)
    return p


def doc_of(p):
    lines = [x for x in p.stdout.splitlines() if x.strip()]
    assert len(lines) == 1, p.stdout[:2000] + p.stderr[-2000:]
    return json.loads(lines[0], parse_constant=lambda t: pytest.fail(f"{t} is not JSON"))


def declared(world):
    code = r"""
import json, shlex, io, contextlib
from jsonschema import Draft202012Validator
from chatlmp.agent.cli import _rewrite, build_parser, main
from chatlmp.agent.ops import batchable, owner, registry, JobHandle
from chatlmp.agent.mcp import Server, tool_def
from chatlmp_markets import testing as kit
ops = {n: o for n, o in registry().items() if n.startswith(("markets.", "caiso."))}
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
        parsed.append([words[0], ns._op])
    Draft202012Validator.check_schema(o.input_schema())
    Draft202012Validator.check_schema(o.output_schema())
    t = tool_def(o)
    Draft202012Validator.check_schema(t["inputSchema"])
    out[n] = {"help_code": code, "help": buf.getvalue(), "examples": parsed, "next": o.next, "owner": owner(n),
              "side_effects": o.side_effects, "hash_extra": o.hash_extra is not None, "output": o.output is not None,
              "long": o.long, "forbid": o.input.model_config.get("extra"), "batchable": batchable(o),
              "schema": o.output_schema(), "result": o.output.model_json_schema() if o.output else None,
              "contract": kit.check_op(o)}
print(json.dumps({"ops": out, "handle": JobHandle.model_json_schema()}))
"""
    a, r = world
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=H.environment(a, r), timeout=240,
                       stdin=subprocess.DEVNULL, cwd=H.ROOT)
    assert p.returncode == 0, p.stderr[-3000:]
    return json.loads(p.stdout.strip().splitlines()[-1])


@pytest.fixture(scope="module")
def decl(world):
    return declared(world)


@pytest.mark.parametrize("name", CAISO_OPS)
def test_declarations(decl, name):
    d = decl["ops"][name]
    assert d["owner"] == "caiso" and d["help_code"] == 0
    assert "examples:\n" in d["help"] and "\nnext:\n" in d["help"]
    assert all(w == "chatlmp" for w, _ in d["examples"])
    assert d["side_effects"] is (name == "caiso.import")  # the only op that writes, and only into the files folder
    assert d["long"] == (name in ("caiso.ghg", "caiso.ir"))
    assert d["forbid"] == "forbid"


def test_every_op_meets_the_contract_with_caisos_help_added(decl):
    """`testing.check_op` over the `caiso.*` ops and the `markets.*` ops whose help and `next` lines this package extends
    (`notes.GENERIC`); the shared layer's other ops (`markets.fetch`, `build`, `verify`) are its own suite's to hold."""
    mine = {n: d for n, d in decl["ops"].items() if n.startswith("caiso.") or n in N.GENERIC}
    broken = {n: d["contract"] for n, d in mine.items() if d["contract"]}
    assert not broken, broken


def test_every_generic_read_is_stamped_by_its_hash_extra(world):
    """`testing.uncovered_reads`: what a `markets.*` op read through `CaisoData` and its `hash_extra` did not name."""
    code = r"""
import json
from chatlmp.agent.ops import get
from chatlmp_markets import testing as kit
d = "2026-10-01"
m = {"market": "caiso"}
cases = {"markets.decompose": {**m, "day": d}, "markets.constraints": {**m, "day": d}, "markets.losses": {**m, "day": d},
         "markets.sf": {**m, "day": d}, "markets.backcast": {**m, "rung": "E0", "start": d, "days": 3},
         "markets.params": {**m, "at": d}, "markets.guide": m}
print(json.dumps({n: kit.uncovered_reads(get(n), i, "caiso") for n, i in cases.items()}))
"""
    a, r = world
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=H.environment(a, r), timeout=240,
                       stdin=subprocess.DEVNULL, cwd=H.ROOT)
    assert p.returncode == 0, p.stderr[-3000:]
    out = json.loads(p.stdout.strip().splitlines()[-1])
    assert not any(out.values()), out


def test_the_guide_states_the_offer_disclosure_lag(world):
    doc = doc_of(run(world, "markets", "guide", "--market", "caiso"))
    assert doc["market"]["offer_disclosure"]["lag"] == "90 days" and doc["market"]["offer_disclosure"]["masked"] is True
    assert "T+90" in doc["market"]["offer_disclosure"]["note"]


@pytest.mark.parametrize("args", [
    ("caiso", "ghg", "--start", "2026-10-01", "--days", "3"),
    ("caiso", "ir", "--start", "2026-11-01", "--days", "1"),
    ("markets", "decompose", "--market", "caiso", "--day", "2026-10-01", "--limit", "3"),
    ("markets", "constraints", "--market", "caiso", "--day", "2026-10-01"),
], ids=lambda a: a[1])
def test_what_the_sections_read_names_its_currency(world, args):
    assert doc_of(run(world, *args))["currency"] == "USD"


def test_the_generic_e0_op_does_not_read_a_missing_row_as_unconstrained(tmp_path):
    """Through `markets backcast`: congestion in an hour with no published constraint, as a day-ahead file can show."""
    w = SC.energy_world()
    hour = next(he for (k, he), v in w["mu"].items() if k == SC.K1 and v)
    SC.write_prices(tmp_path, w)
    SC.write_constraints(tmp_path, {**w, "mu": {(k, he): v for (k, he), v in w["mu"].items() if he != hour}})
    d = doc_of(run((tmp_path, tmp_path / "results"), "markets", "backcast", "--market", "caiso", "--rung", "E0",
                   "--start", SC.DAY.isoformat(), "--days", "1"))
    assert d["ok"] and not [r for r in d["reasons"] if "unconstrained" in r], d["reasons"]
    assert INCOMPLETE_LIST in d["notes"], d["notes"]


def test_the_e0_source_can_be_named(world):
    args = ("markets", "backcast", "--market", "caiso", "--rung", "E0", "--start", "2026-10-01", "--days", "3")
    plain = doc_of(run(world, *args))
    named = doc_of(run(world, *args, "--source", "dam_lmp"))
    assert plain["ok"] and named["ok"] and plain["scores"] == named["scores"]


@pytest.mark.parametrize("name", list(EVERY))
def test_output_contract(world, decl, name):
    p = run(world, *name.split("."), *EVERY[name])
    assert p.returncode == 0, p.stdout[-1500:] + p.stderr[-1500:]
    assert p.stderr == ""
    doc = doc_of(p)
    Draft202012Validator(decl["ops"][name]["schema"]).validate(doc)
    assert doc["provenance"]["tool"]["name"] == "chatlmp" or name == "markets.list"
    assert doc["command"] == name
    # CAISO's credit at the top level, where table output shows it: its own ops write the OASIS one, and the shared
    # layer puts the general one on every markets.* result on CAISO (`CaisoData.credit`), whose rows may come from the
    # tariff and manuals rather than OASIS (`markets params`)
    assert doc["credit"] == (N.CREDIT if name.startswith("caiso.") else F.MARKET_CREDIT)


@pytest.mark.parametrize("name", [n for n in EVERY if n.startswith("caiso.")] + ["markets.decompose", "markets.params"])
def test_table_output_shows_caisos_credit(world, name):
    p = run(world, *name.split("."), *EVERY[name], "--format", "table")
    assert p.returncode == 0, p.stdout[-1500:] + p.stderr[-1500:]
    assert (N.CREDIT if name.startswith("caiso.") else F.MARKET_CREDIT) in p.stdout


def test_ghg_answers_from_the_synthetic_world(world):
    doc = doc_of(run(world, "caiso", "ghg", "--start", "2026-10-01", "--days", "3", "--limit", "2"))
    assert doc["days"] == ["2026-10-01", "2026-10-02", "2026-10-03"] and not doc["days_without_data"]
    by = {r["area"]: r for r in doc["areas"]}
    assert by["PACE"]["max"] == 0 and by["CISO"]["max"] > 0
    assert doc["regulation_areas"]["2026-10-01"] == ["CA"] and doc["dam_component_possible"]["2026-10-01"] is True
    assert doc["allowance"] and doc["allowance"][0]["value"] == 31.5 and len(doc["series"]) == 3 and not doc["flags"]


def test_a_nonzero_day_ahead_ghg_before_edam_is_flagged(world):
    doc = doc_of(run(world, "caiso", "ghg", "--start", "2026-04-15", "--days", "1", "--baa", "CISO"))
    assert doc["days"] == ["2026-04-15"] and doc["dam_component_possible"]["2026-04-15"] is False
    assert any("before the EDAM" in f for f in doc["flags"])


def test_ir_reads_the_capacity_prices_and_requirements(world):
    doc = doc_of(run(world, "caiso", "ir", "--start", "2026-11-01", "--days", "1", "--limit", "100"))
    assert doc["days"] == ["2026-11-01"]
    assert {r["product"] for r in doc["products"]} == {"IRU", "IRD", "RCU", "RCD"}
    assert all(abs(r["max_residual"]) <= 1e-3 for r in doc["products"])
    assert doc["parameters"]["deployment_factor"] == 0.45 and doc["parameters"]["ir_in_as_cascade"] is False
    assert {(r["region"], r["product"]) for r in doc["requirements"]} == {("CISO", "IRU"), ("PACE", "IRU")}
    assert any("opposite signs" in n and "never add" in n for n in doc["notes"]), doc["notes"]  # RCU/RCD sign convention


def test_ir_leaves_out_nodes_unpriced_in_the_capacity_file():
    """A node at $0 in every item and hour of the capacity file (a transfer node named for its BAA) is not priced there,
    as in the day-ahead prices; averaged in at $0 it would pull `caiso ir`'s mean down. Here PACE has one
    invented priced node at IRU $2.00 and one such node: the mean is $2.00, the node count 1, and the notes name what was
    left out."""
    import hardening_support as HS

    root = HS.fresh("ir-unpriced")
    a = root / "archive"
    CW.build_archive(a)

    def two_pace_nodes(name, text):
        rows = [x for x in text.splitlines() if ",ALDER_1_N001,IRU," in x]
        priced = [x.replace("ALDER_1_N001,IRU,", "PACE_SYN_1,IRU,").rsplit(",", 5)[0] + ",2,2,0,,1" for x in rows]
        zero = [x.replace("ALDER_1_N001,IRU,", "PACE_XFER_1,").rsplit(",", 5)[0] + f",{p},0,0,0,,1"
                for x in rows for p in ("IRU", "IRD", "RCU", "RCD")]
        return text.rstrip("\n") + "\n" + "\n".join(priced + zero) + "\n"

    folder = a / "dam-cap-prc-grp" / CW.IR_DAY.isoformat()
    for f in folder.iterdir():
        f.unlink()  # this test's own copy of the world, rebuilt with the two PACE nodes
    CW._zip(a, "dam-cap-prc-grp", CW.IR_DAY, "DAM_CAP_PRC_GRP", transform=two_pace_nodes)
    doc = doc_of(run((a, root / "results"), "caiso", "ir", "--start", CW.IR_DAY.isoformat(), "--days", "1", "--baa", "PACE",
                     "--product", "IRU"))
    pace = [r for r in doc["products"] if r["area"] == "PACE" and r["product"] == "IRU"]
    assert len(pace) == 1 and pace[0]["nodes"] == 1 and pace[0]["mean"] == 2.0, pace
    assert any("PACE_XFER_1" in n and "$0 in every item" in n for n in doc["notes"]), doc["notes"]


def test_footprint_by_date(world):
    doc = doc_of(run(world, "caiso", "footprint", "--on", "2026-09-30", "--limit", "100"))
    by = {r["baa"]: r for r in doc["areas"]}
    assert by["PGE"]["role"] == "WEIM" and "da" not in by["PGE"]["processes"]  # EDAM from 2026-10-01
    assert any(u["baa"] == "PGE" and u["market"] == "EDAM" and u["day"] == "2026-10-01" for u in doc["upcoming"])
    doc = doc_of(run(world, "caiso", "footprint", "--on", "2026-11-01", "--limit", "100"))
    by = {r["baa"]: r for r in doc["areas"]}
    assert by["PGE"]["role"] == "EDAM" and by["AZPS"]["role"] == "WEIM" and by["CISO"]["role"] == "CAISO"
    # nothing is inferred, so `inferred` is empty, as the shared guide says `basis` follows from it
    assert doc["provenance"]["inferred"] == {} and doc["provenance"]["basis"] in ("published", "synthetic")
    atl = doc["atl_check"]  # the ELAP starts come from the (invented) list in the folder, none from the tables
    assert atl["file_day"] == "2026-11-01" and atl["elaps_found"] == 1  # ELAP_SYNB names no footprint area
    assert by["PACE"]["elap_start"] == "2020-01-01"
    assert by["AVA"]["elap_start"] is None and by["AZPS"]["elap_start"] is None
    assert doc["provenance"]["credit"] == N.CREDIT


# ---- refusals ------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("args,code,exit_,says", [
    (["caiso", "footprint", "--on", "2010-01-01"], "invalid_input", 2, "WEIM go-live"),
    (["caiso", "footprint", "--baa", "NOPE"], "not_found", 3, "NOPE"),
    (["caiso", "ghg", "--start", "2030-01-01"], "not_found", 3, "2030-01-01"),
    (["caiso", "ghg", "--start", "2026-01-05", "--days", "1"], "not_found", 3, "2026-01-05"),
    (["caiso", "ir", "--start", "2026-10-01", "--days", "1"], "not_found", 3, "2026-10-01"),
    (["caiso", "ir", "--baa", "AZPS", "--start", "2026-11-01"], "not_found", 3, "real time only"),
    (["caiso", "ghg", "--baa", "AZPS", "--start", "2026-10-01"], "not_found", 3, "real time only"),
    (["caiso", "ghg", "--source", "rtd_lmp"], "unavailable", 4, "chatlmp caiso import"),
    (["caiso", "import", "--input", '{"files": []}'], "invalid_input", 2, "files"),
    (["caiso", "ghg", "--source", "nope"], "invalid_input", 2, "source"),
    (["caiso", "ir", "--start", "2026-01-01"], "invalid_input", 2, "only from"),
    (["caiso", "ir", "--baa", "NOPE"], "not_found", 3, "NOPE"),
    (["caiso", "ir", "--product", "XX"], "invalid_input", 2, "product"),
    (["markets", "nodes", "--market", "caiso"], "unavailable", 4, "node registry"),
    (["markets", "backcast", "--market", "caiso", "--rung", "E0", "--source", "nope"], "invalid_input", 2, "no price source"),
])
def test_refusals(world, args, code, exit_, says):
    p = run(world, *args)
    assert p.returncode == exit_, p.stdout[-1500:] + p.stderr[-1500:]
    err = doc_of(p)["error"]
    assert err["code"] == code and says in err["message"] and err["fix"], err


@pytest.mark.parametrize("op", [n for n in N.GENERIC if n in EVERY])  # markets.nodes has no result yet: no node registry
def test_a_generic_result_carries_every_caiso_note_for_its_op(world, op):
    assert doc_of(run(world, *op.split("."), *EVERY[op]))["market_notes"] == N.facts(N.GENERIC[op])


def test_the_guide_carries_every_generic_note(world):
    got = doc_of(run(world, "markets", "guide", "--market", "caiso"))["market"]["notes"]
    assert got == {op: N.facts(ids) for op, ids in N.GENERIC.items()}


def test_what_the_adapter_found_comes_back_with_the_read(world):
    doc = doc_of(run(world, "markets", "decompose", "--market", "caiso", "--day", "2026-10-01", "--limit", "3"))
    assert any("WEIM-only" in x for x in doc["issues"]), doc["issues"]
    doc = doc_of(run(world, "caiso", "ghg", "--start", "2026-10-01", "--days", "1"))
    assert any("WEIM-only" in x for x in doc["notes"]), doc["notes"]


NO_ARCHIVE = H.SANDBOX / "pytest" / "world-missing"
GENERIC_NO_DATA = [(["markets", "decompose", "--market", "caiso"], "dam-lmp-grp"),
                   (["markets", "decompose", "--market", "caiso", "--source", "rtd_lmp"], "rtd-lmp-apnodes")]


@pytest.mark.parametrize("args,product", GENERIC_NO_DATA)
def test_a_generic_refusal_gives_the_markets_own_reason(args, product):
    p = run(("a", "b"), *args, env=H.environment(NO_ARCHIVE, H.SANDBOX / "pytest" / "world-missing-res"))
    assert p.returncode == 4, p.stdout
    err = doc_of(p)["error"]
    assert product in err["message"] and "chatlmp caiso import" in err["message"], err
    assert err["details"]["reason"] in err["message"]


def test_a_day_with_unreadable_files_says_why(world):
    root = H.fresh("ops-unreadable")
    archive = CW.clone(world[0], root / "archive")
    for f in (archive / "dam-lmp-grp" / "2026-10-01").glob("*.zip"):
        f.write_bytes(b"not a zip")
    err = doc_of(run((archive, root / "r"), "markets", "decompose", "--market", "caiso", "--day", "2026-10-01"))["error"]
    assert err["code"] == "unavailable" and "not readable" in err["details"]["reason"], err
    doc = doc_of(run((archive, root / "r"), "caiso", "ghg", "--start", "2026-10-01", "--days", "1"))
    assert "not readable" in doc.get("error", {}).get("message", "") or "not readable" in doc["days_without_data"][0]["reason"]


def test_a_day_the_archive_lacks_says_so(world):
    err = doc_of(run(world, "markets", "decompose", "--market", "caiso", "--day", "2026-10-09"))["error"]
    assert err["code"] == "not_found" and err["details"]["reason"] == "your files folder has no dam-lmp-grp files for 2026-10-09"


def test_no_node_registry_says_why(world):
    err = doc_of(run(world, "markets", "nodes", "--market", "caiso"))["error"]
    assert "not built" in err["details"]["reason"], err


@pytest.fixture(scope="module")
def world_rt(world):
    """The op world plus one real-time day (no day-ahead files that day)."""
    root = H.fresh("ops-rt")
    archive = CW.clone(world[0], root / "archive")
    CW._zip(archive, "rtd-lmp-apnodes", RT_DAY, "PRC_INTVL_LMP")
    return archive, root / "results"


def test_the_market_lists_its_sources_and_the_default(world_rt):
    m = doc_of(run(world_rt, "markets", "list", "--market", "caiso"))["markets"][0]
    assert m["default_source"] == "dam_lmp" and m["price_sources"] == ["dam_lmp", "hasp_lmp", "fmm_lmp", "rtd_lmp"]


def test_a_real_time_source_is_scored_and_nothing_gates_it(world_rt):
    day = RT_DAY.isoformat()
    args = ("markets", "backcast", "--market", "caiso", "--rung", "E0", "--start", day, "--days", "1")
    doc = doc_of(run(world_rt, *args, "--source", "rtd_lmp"))
    assert doc["source"] == "rtd_lmp" and doc["days"] == [day] and doc["scores_total"] > 0, doc
    assert doc["bars"] == [] and doc["ok"] is True, doc  # report-only until measured on recorded days
    plain = doc_of(run(world_rt, "markets", "backcast", "--market", "caiso", "--rung", "E0", "--start", "2026-10-01", "--days", "1"))
    assert plain["source"] == "dam_lmp" and [b["metric"] for b in plain["bars"]] == ["identity"], plain


def test_a_real_time_sources_prices_decompose_and_its_constraints_are_refused(world_rt):
    day = RT_DAY.isoformat()
    doc = doc_of(run(world_rt, "markets", "decompose", "--market", "caiso", "--day", day, "--source", "rtd_lmp", "--limit", "3"))
    assert doc["source"] == "rtd_lmp" and any("binding constraints not read" in x for x in doc["notes"]), doc["notes"]
    err = doc_of(run(world_rt, "markets", "constraints", "--market", "caiso", "--day", day, "--source", "rtd_lmp"))["error"]
    assert err["code"] == "unavailable" and "constraints(day, price_source)" in err["details"]["needs"], err


@pytest.mark.parametrize("args,what", [(["caiso", "ghg"], "dam_lmp"), (["caiso", "ir"], "imbalance reserve")])
def test_no_files_names_the_import(tmp_path, args, what):
    e = H.environment(H.SANDBOX / "pytest" / "world-missing", H.SANDBOX / "pytest" / "world-missing-res")
    p = run(("a", "b"), *args, env=e)
    assert p.returncode == 4, p.stdout
    err = doc_of(p)["error"]
    assert what in err["message"] and "chatlmp caiso import" in err["fix"]
    assert "oasis.caiso.com" in err["fix"]  # a job carries only its `job` id in `details`


def test_a_window_is_calendar_days_and_never_another_day(world):
    doc = doc_of(run(world, "caiso", "ghg", "--start", "2026-10-03", "--days", "2"))
    assert doc["days"] == ["2026-10-03"] and doc["days_without_data"][0]["day"] == "2026-10-04"
    doc = doc_of(run(world, "caiso", "ir", "--start", "2026-11-01", "--days", "3"))
    assert doc["days"] == ["2026-11-01", "2026-11-02"] and [x["day"] for x in doc["days_without_data"]] == ["2026-11-03"]


def test_only_pre_edam_capacity_files_are_refused_with_the_rule(tmp_path):
    root = H.fresh("ops-pre-edam")
    CW.add_capacity(root / "archive", dt.date(2026, 4, 30))
    p = run((root / "archive", root / "results"), "caiso", "ir")
    assert p.returncode == 2, p.stdout[-800:]
    assert "exist only from" in doc_of(p)["error"]["message"]


def test_an_unreadable_file_says_so(tmp_path):
    root = H.fresh("ops-garbage")
    archive = CW.build_archive(root / "archive")
    for product, day in (("dam-lmp-grp", CW.D1), ("dam-cap-prc-grp", CW.IR_DAY)):
        next((archive / product / day.isoformat()).glob("*.zip")).write_bytes(b"garbage" * 40)
    doc = doc_of(run((archive, root / "r"), "caiso", "ghg", "--start", "2026-10-01", "--days", "2"))
    assert doc["days"] == ["2026-10-02"] and "not readable" in doc["days_without_data"][0]["reason"]
    doc = doc_of(run((archive, root / "r"), "caiso", "ir", "--start", "2026-11-01", "--days", "2"))
    assert doc["days"] == ["2026-11-02"] and "not readable" in doc["days_without_data"][0]["reason"]


def test_partial_on_cancellation(world):
    """A job cancelled between days answers `partial` with what it finished (`Ctx.cancelled`, the call the runner makes
    for a real `jobs cancel`; `test_hardening_crash.test_jobs_cancel_answers_partial` drives that one)."""
    code = r"""
import json, datetime as dt
from pathlib import Path
from chatlmp.agent.ops import Ctx, get, run_op
for op, inputs in (("caiso.ghg", {"start": "2026-10-01", "days": 3}), ("caiso.ir", {"start": "2026-11-01", "days": 2})):
    n = {"c": 0}
    def cancelled():
        n["c"] += 1
        return n["c"] > 1
    print(json.dumps(run_op(op, inputs, Ctx(cancelled=cancelled))))
"""
    a, r = world
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=H.environment(a, r), timeout=240,
                       stdin=subprocess.DEVNULL, cwd=H.ROOT)
    assert p.returncode == 0, p.stderr[-3000:]
    lines = [json.loads(x) for x in p.stdout.splitlines() if x.strip()]
    assert lines[0]["partial"] is True and lines[0]["days"] == ["2026-10-01"]
    assert lines[1]["partial"] is True and lines[1]["days"] == ["2026-11-01"]


HASH = r"""
import json, os, sys
from pathlib import Path
from chatlmp.agent.ops import get, run_hash, validate
op, inputs, target = sys.argv[1], json.loads(sys.argv[2]), Path(sys.argv[3])
o = get(op)
h = lambda: run_hash(o, validate(o, inputs), None)
a = h()
st = target.stat()
os.utime(target, ns=(st.st_atime_ns, st.st_mtime_ns + 1000))
print(json.dumps([a, h(), sorted(o.hash_extra(validate(o, inputs)))]))
"""


@pytest.mark.parametrize("op,inputs,product,day", [
    ("caiso.ghg", {"start": "2026-10-01", "days": 1}, "dam-lmp-grp", "2026-10-01"),
    ("caiso.ghg", {"start": "2026-10-01", "days": 1}, "ghg-allowance", "2026-10-01"),
    ("caiso.ir", {"start": "2026-11-01", "days": 1}, "dam-cap-prc-grp", "2026-11-01"),
    ("caiso.ir", {"start": "2026-11-01", "days": 1}, "dam-cap-req-awrd", "2026-11-01"),
    ("caiso.footprint", {"on": "2026-11-01"}, "atl-apnode", "2026-11-01"),
])
def test_the_run_hash_changes_when_a_file_it_reads_changes(world, op, inputs, product, day):
    a, r = world
    f = next((a / product / day).glob("*.zip"))
    p = subprocess.run([sys.executable, "-c", HASH, op, json.dumps(inputs), str(f)], capture_output=True, text=True,
                       env=H.environment(a, r), timeout=120, stdin=subprocess.DEVNULL, cwd=H.ROOT)
    assert p.returncode == 0, p.stderr[-2000:]
    before, after, keys = json.loads(p.stdout.strip().splitlines()[-1])
    assert before != after, (op, product)
    assert "params" in keys, keys  # the dated tables are read too
