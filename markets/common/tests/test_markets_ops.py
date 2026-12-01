"""The generic `markets.*` ops held to the core's agent contract (the core's tests/test_agent_contract.py and
docs/agents.md "Output conventions" and "Conformance"), with the rules reused, not restated:

- **The output contract** (`check`): every op on a market with data runs as its own CLI process, the way an agent
  runs it: exit 0, empty stderr, one JSON document on stdout that validates against the op's own output schema
  (Draft 2020-12), no NaN or Infinity, a `provenance` block naming the tool. The job (`markets.backcast`) is also
  started with `--detach` and followed with `jobs status`, `jobs wait` and `jobs results`.
- **Refusals** (`check_error`): every data op on a market without that data is refused with `unavailable` (exit 4), a
  message naming what is missing and a fix; an unknown market is `not_found` (3), and so is ERCOT, which keeps its own
  ops until its migration.
- **Discovery**: every op's `--help` has an example and a next step, every example parses to that op, `commands`
  lists them, and every input and output schema (and MCP tool definition) is itself valid.
- **The op flags**: `side_effects` false for all (none writes beyond its result), `hash_extra` on every op,
  cancellation answered with `partial`, and inputs that forbid unknown fields.

The processes run with the sandbox environment (`conftest.sandbox_env`) and load exactly the `markets` plug-in and
the two fixture markets (`tests/fixtures/markets_world.py`): `fx_full`, with every kind of data, and `fx_bare`, with
none. Nothing contacts a host.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from conftest import SANDBOX, sandbox_env

PLUGINS = "chatlmp_markets.plugin,fx_mkt_full,fx_mkt_bare"
FX_ROOT = SANDBOX / "fixture-markets"
OPS = ["markets.list", "markets.decompose", "markets.constraints", "markets.losses", "markets.sf", "markets.nodes",
       "markets.backcast", "markets.params", "markets.mitigation", "markets.guide"]
FULL = {
    "markets.list": [],
    "markets.decompose": ["--market", "fx_full", "--day", "2026-01-05", "--limit", "5"],
    "markets.constraints": ["--market", "fx_full", "--day", "2026-01-05"],
    "markets.losses": ["--market", "fx_full", "--limit", "50"],
    "markets.sf": ["--market", "fx_full", "--limit", "3"],
    "markets.nodes": ["--market", "fx_full", "--day", "2026-01-05"],
    "markets.backcast": ["--market", "fx_full", "--rung", "E0"],
    "markets.params": ["--market", "fx_full", "--at", "2026-01-06", "--since", "2026-01-01"],
    "markets.mitigation": ["--market", "fx_full", "--case", "peak"],
    "markets.guide": ["--market", "fx_full"],
}
BARE = {  # what each data op says is missing on a market with no data
    "markets.decompose": "published prices", "markets.constraints": "published prices",
    "markets.losses": "published prices", "markets.sf": "published prices", "markets.nodes": "node registry",
    "markets.backcast": "published prices", "markets.params": "parameter tables",
    "markets.mitigation": "what-if mitigation cases",
}


def env(**extra) -> dict:
    return sandbox_env(CHATLMP_PLUGINS=PLUGINS, FX_MARKETS_ROOT=str(FX_ROOT), **extra)


def cli(*args: str, timeout: float = 300) -> dict:
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *args], capture_output=True, text=True, env=env(),
                       timeout=timeout, stdin=subprocess.DEVNULL)
    return {"argv": ["chatlmp", *args], "code": p.returncode, "stdout": p.stdout, "stderr": p.stderr}


def probe(code: str, timeout: float = 300) -> dict:
    """Run Python in a fresh process with the plug-ins loaded; it prints one JSON document."""
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env(), timeout=timeout,
                       stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stderr[-3000:]
    return json.loads(p.stdout.strip().splitlines()[-1])


# ---- the core's contract rules (tests/test_agent_contract.py of the core, reused as written there) ----------------
def _reject(token):
    raise ValueError(f"{token} is not JSON")


def document(rec: dict) -> dict:
    lines = [x for x in rec["stdout"].splitlines() if x.strip()]
    assert len(lines) == 1, f"{rec['argv']}: {len(lines)} lines on stdout"
    return json.loads(lines[0], parse_constant=_reject)


def check(rec: dict, schema: dict, code: int = 0) -> dict:
    where = " ".join(rec["argv"])
    assert rec["code"] == code, f"{where}: exit {rec['code']}\n{rec['stdout'][:2000]}\n{rec['stderr'][-2000:]}"
    assert rec["stderr"] == "", f"{where}: stderr is not empty:\n{rec['stderr'][-2000:]}"
    doc = document(rec)
    Draft202012Validator(schema).validate(doc)
    assert isinstance(doc.get("provenance"), dict) and doc["provenance"]["tool"]["name"] == "chatlmp", where
    return doc


EXIT = {"usage": 2, "invalid_input": 2, "not_found": 3, "unavailable": 4, "cancelled": 7, "refused": 8}


def check_error(rec: dict, code: str) -> dict:
    where = " ".join(rec["argv"])
    assert rec["code"] == EXIT[code], f"{where}: exit {rec['code']}, expected {EXIT[code]}\n{rec['stdout'][:2000]}"
    assert not re.search(r"Warning|Traceback", rec["stderr"]), f"{where}: {rec['stderr'][-2000:]}"
    doc = document(rec)
    err = doc["error"]
    assert err["code"] == code and isinstance(err["message"], str) and err["message"], where
    assert isinstance(err.get("fix"), str) and err["fix"], f"{where}: no fix"
    return doc


# ---- what the ops declare -----------------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def declared() -> dict:
    """Each op's flags, schemas, help and examples, read in one fresh process."""
    return probe(r"""
import json, shlex, io, contextlib
from jsonschema import Draft202012Validator
from chatlmp.agent.cli import _rewrite, build_parser, main
from chatlmp.agent.ops import batchable, owner, registry
from chatlmp.agent.mcp import Server, tool_def
from chatlmp_markets.commands.common import MarketOp
# the generic market ops (the verifier, markets.verify, is its own op: tests/test_verify_*.py)
ops = {n: o for n, o in registry().items() if n.startswith("markets.") and isinstance(o, MarketOp)}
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
    Draft202012Validator.check_schema(t["inputSchema"]); Draft202012Validator.check_schema(t["outputSchema"])
    out[n] = {"help_code": code, "help": buf.getvalue(), "examples": parsed, "next": o.next, "owner": owner(n),
              "side_effects": o.side_effects, "hash_extra": o.hash_extra is not None, "output": o.output is not None,
              "long": o.long, "forbid": o.input.model_config.get("extra"), "batchable": batchable(o),
              "group": o.group}
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    main(["--help"])
listed = [t["name"] for t in Server(None, all_tools=True).tool_list()]
print(json.dumps({"ops": out, "top_help": buf.getvalue(), "mcp": listed}))
""")


def test_the_ten_generic_ops_are_registered_by_the_markets_plugin(declared):
    assert sorted(declared["ops"]) == sorted(OPS)
    assert {d["owner"] for d in declared["ops"].values()} == {"markets"}
    assert {f"markets_{n.split('.')[1]}" for n in OPS} <= set(declared["mcp"])


@pytest.mark.parametrize("name", OPS)
def test_help_examples_and_next(declared, name):
    d = declared["ops"][name]
    assert d["help_code"] == 0 and "examples:\n" in d["help"] and "\nnext:\n" in d["help"], d["help"]
    assert d["examples"] and all(w == "chatlmp" and op == name for w, op in d["examples"]), d["examples"]
    assert d["next"]


@pytest.mark.parametrize("name", OPS)
def test_flags_output_model_and_strict_inputs(declared, name):
    d = declared["ops"][name]
    assert d["output"], f"{name}: no output model"
    assert d["side_effects"] is (name == "markets.backcast") and d["hash_extra"], name  # only E2/E3 write beyond the result
    assert d["forbid"] == "forbid", f"{name}: its input model must forbid unknown fields (ops.Input)"
    assert d["long"] == (name == "markets.backcast")


def test_top_level_help_stays_short(declared):
    lines = declared["top_help"].rstrip("\n").splitlines()
    assert len(lines) <= 80 and re.search(r"\bmarkets\b", declared["top_help"])


# ---- the output contract on a market with data --------------------------------------------------------------------
@pytest.fixture(scope="module")
def schemas(declared) -> dict:
    return probe(r"""
import json
from chatlmp.agent.ops import JobHandle, registry
print(json.dumps({"ops": {n: o.output_schema() for n, o in registry().items() if n.startswith("markets.")},
                  "result": registry()["markets.backcast"].output.model_json_schema(),
                  "handle": JobHandle.model_json_schema()}))
""")


@pytest.mark.parametrize("name", OPS)
def test_output_contract(schemas, name):
    doc = check(cli(*name.split("."), *FULL[name]), schemas["ops"][name])
    assert doc["command"] == name
    prov = doc["provenance"]
    assert isinstance(prov["inferred"], list) and prov["basis"] == ("inferred" if prov["inferred"] else "published"), name
    assert prov["terms"], f"{name}: no terms codes of what it read (the fixture's MarketData.terms)"
    if name != "markets.list":
        assert doc["provenance"]["market"]["id"] == "fx_full" and doc["provenance"]["run"]


def test_what_the_ops_answer_on_the_full_market(schemas):
    """The numbers behind each panel, on the synthetic world (schemas.pjm): E0 passes with the hub recomputed, the one
    shadow price at the penalty band is flagged, ℓ is placed where the registry has coordinates, E1 identifies every
    constraint, and the reserve requirement resolves on each side of its dated change."""
    dec = document(cli("markets", "decompose", "--market", "fx_full", "--day", "2026-01-05"))
    assert dec["ok"] and dec["aggregates"][0]["status"] == "ok" and len(dec["intervals"]) == 24
    assert dec["components"] == ["energy", "loss", "congestion"] and len(dec["energy_series"]) == 1
    con = document(cli("markets", "constraints", "--market", "fx_full", "--day", "2026-01-05"))
    assert con["penalty_priced_rows"] == 1 and sum(c["penalty_priced"] for c in con["constraints"]) == 1
    assert next(c for c in con["constraints"] if c["penalty_priced"])["penalty_class"] == "vrl"
    los = document(cli("markets", "losses", "--market", "fx_full", "--limit", "100"))
    assert los["total"] == 11 and los["placed"] == 9 and los["heldout"]["p99"] < 0.05
    sf = document(cli("markets", "sf", "--market", "fx_full"))
    assert sf["ok"] and not sf["identifiability"]["unidentified"] and len(sf["constraints"]) == 3
    one = document(cli("markets", "sf", "--market", "fx_full", "--constraint", "C1"))
    assert [c["constraint"] for c in one["constraints"]] == ["C1"] and len(one["constraints"][0]["sf"]) == 11
    req = {d: document(cli("markets", "params", "--market", "fx_full", "--at", d))["requirements"][0]["quantity"]
           for d in ("2026-01-05", "2026-01-06")}
    assert req == {"2026-01-05": 1200, "2026-01-06": 1350}


# ---- terms codes (MarketData.terms) ----------------------------------------------------------------------------------
def test_the_packages_terms_codes_reach_each_results_provenance():
    """`MarketData.terms` is how a package names the terms of what a result read: the fixture gives its files' code for
    what comes from its files and its registry's for the node registry, and each result's `provenance.terms` names
    exactly the codes of what that op read; the listing and the guide name every code; a market whose package states
    none names none, and says so in its guide."""
    import markets_world as W

    def terms(*args: str) -> list[str]:
        return document(cli(*args))["provenance"]["terms"]

    files, registry, both = [W.FILES_CODE], [W.REGISTRY_CODE], sorted([W.FILES_CODE, W.REGISTRY_CODE])
    assert terms("markets", "decompose", "--market", "fx_full", "--day", "2026-01-05") == files
    assert terms("markets", "params", "--market", "fx_full", "--at", "2026-01-05") == files
    assert terms("markets", "nodes", "--market", "fx_full", "--day", "2026-01-05") == registry
    assert terms("markets", "losses", "--market", "fx_full", "--limit", "5") == both  # ℓ is placed with the registry
    listed = document(cli("markets", "list", "--market", "fx_full"))
    assert listed["markets"][0]["terms"] == [W.FILES_CODE, W.REGISTRY_CODE] and listed["provenance"]["terms"] == both
    guide = document(cli("markets", "guide", "--market", "fx_full"))
    assert guide["market"]["terms"] == [W.FILES_CODE, W.REGISTRY_CODE] and guide["provenance"]["terms"] == both
    assert terms("markets", "list", "--market", "fx_bare") == []
    bare = document(cli("markets", "guide", "--market", "fx_bare"))
    assert "MarketData.terms" in bare["market"]["terms"]["note"] and bare["provenance"]["terms"] == []


def test_terms_codes_ask_the_package_with_what_was_read_and_its_sources():
    """`commands.common.terms_codes`: the kinds of data read and the price sources go to the package's `terms`, each
    code once in the order given; a provider whose `terms` takes no sources (one written without them) is asked
    without; a bare string is one code; the default states none."""
    from chatlmp_markets.commands.common import terms_codes
    from chatlmp_markets.data import MarketData

    asked = []

    class Sourced(MarketData):
        def terms(self, what="data", sources=()):
            asked.append((what, tuple(sources)))
            return [f"{what}:{'+'.join(sources) or 'any'}", "shared"]

    class Plain(MarketData):
        def terms(self, what):
            return "one-code"

    assert terms_codes(Sourced(), ["da"], ("prices", "constraints")) == ["prices:da", "shared", "constraints:da"]
    assert asked == [("prices", ("da",)), ("constraints", ("da",))]
    assert terms_codes(Sourced()) == ["data:any", "shared"] and asked[-1] == ("data", ())
    assert terms_codes(Sourced(), [None, ""], "nodes") == ["nodes:any", "shared"]  # an unnamed source is no source
    assert terms_codes(Plain(), ["da"], "prices") == ["one-code"]
    assert terms_codes(MarketData(), ["da"], "prices") == [] and list(MarketData().terms()) == []


def test_the_mitigation_op_runs_a_what_if_and_says_what_it_is(schemas):
    doc = check(cli("markets", "mitigation", "--market", "fx_full", "--case", "peak"), schemas["ops"]["markets.mitigation"])
    assert doc["shape"] == "conduct_impact" and "what-if" in doc["what_if_only"]
    assert "published prices" in doc["what_if_only"] and doc["cases"] == ["offpeak", "peak"]
    assert [m["offer"] for m in doc["mitigated"]] == ["A"] and doc["offers_changed"] == ["A"]
    assert doc["prices"]["n"]["reference"] == pytest.approx(150.0) and doc["prices"]["n"]["final"] == pytest.approx(30.0)
    assert doc["provenance"]["read"]["what_if"] is True


def test_the_mitigation_help_says_what_if_only(declared):
    text = " ".join(declared["ops"]["markets.mitigation"]["help"].split())
    assert "forward what-if runs only" in text and "replays read published prices" in text


def test_the_mitigation_op_takes_no_day():
    check_error(cli("markets", "mitigation", "--market", "fx_full", "--day", "2026-01-05"), "usage")


def test_the_mitigation_op_refuses_an_ambiguous_or_unknown_case():
    doc = check_error(cli("markets", "mitigation", "--market", "fx_full"), "invalid_input")
    assert "name one" in doc["error"]["message"]
    doc = check_error(cli("markets", "mitigation", "--market", "fx_full", "--case", "nope"), "not_found")
    assert "offpeak" in doc["error"]["fix"]


def test_the_listing_says_which_market_has_what_if_cases():
    has = {m["id"]: m["has"] for m in document(cli("markets", "list"))["markets"]}
    assert has["fx_full"]["mitigation"] and not has["fx_bare"]["mitigation"]


def test_the_backcast_job_detached(schemas):
    """`--detach`, then `jobs status`, `jobs wait` and `jobs results`, each in its own process (the core's matrix)."""
    h = check(cli("markets", "backcast", "--market", "fx_full", "--rung", "E1", "--detach"), schemas["ops"]["markets.backcast"])
    jid = h["job"]["id"] if isinstance(h["job"], dict) else h["job"]
    st = check(cli("jobs", "status", jid), schemas["ops"]["markets.backcast"])
    assert st["command"] == "markets.backcast" and st["state"] in ("queued", "running", "done")
    assert check(cli("jobs", "wait", jid, "--timeout-s", "300"), schemas["handle"])["state"] == "done"
    res = check(cli("jobs", "results", jid), schemas["result"])
    assert res["rung"] == "E1" and res["ok"] and res["days"] == ["2026-01-05", "2026-01-06"]


def test_e2_reclears_through_the_hour_model_then_reads_back(schemas):
    first = check(cli("markets", "backcast", "--market", "fx_full", "--rung", "E2"), schemas["ops"]["markets.backcast"])
    assert first["ok"] and first["bars"][0]["value"] == 0.25 and first["variant"] == "base"
    again = check(cli("markets", "backcast", "--market", "fx_full", "--rung", "E2", "--stored"),
                  schemas["ops"]["markets.backcast"])
    assert again["scores"] == first["scores"] and again["days"] == first["days"]


# ---- refusals ------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("name", sorted(BARE))
def test_a_market_without_the_data_is_refused_with_the_reason(name):
    args = [*name.split("."), "--market", "fx_bare"] + (["--rung", "E0"] if name == "markets.backcast" else [])
    err = check_error(cli(*args), "unavailable")["error"]
    assert "fx_bare" in err["message"] and BARE[name] in err["message"], err
    assert "MarketData." in err["fix"], err


@pytest.mark.parametrize("args,code,words", [
    (["markets", "decompose", "--market", "nowhere"], "not_found", "no market 'nowhere'"),
    (["markets", "losses", "--market", "ercot"], "not_found", "no market 'ercot'"),
    (["markets", "decompose", "--market", "fx_full", "--day", "2026-03-01"], "not_found", "no prices for 2026-03-01"),
    (["markets", "decompose", "--market", "fx_full", "--source", "rt_lmp"], "invalid_input", "no price source"),
    (["markets", "decompose", "--market", "fx_full", "--interval", "99"], "invalid_input", "outside the day"),
    (["markets", "backcast", "--market", "fx_bare", "--rung", "E2"], "unavailable", "hour model"),
    (["markets", "backcast", "--market", "fx_full", "--rung", "E2", "--variant", "nope"], "invalid_input", "variant"),
    (["markets", "decompose", "--market", "fx_full", "--frobnicate", "1"], "usage", "unrecognized"),
])
def test_error_contract(args, code, words):
    err = check_error(cli(*args), code)["error"]
    assert words in err["message"], err


def test_list_says_what_each_market_has(schemas):
    doc = check(cli("markets", "list"), schemas["ops"]["markets.list"])
    has = {m["id"]: m["has"] for m in doc["markets"]}
    assert has["fx_full"]["prices"] and has["fx_full"]["backcast"] and has["fx_full"]["nodes"]
    assert not any(has["fx_bare"].values())


# ---- cancellation, hashing, read-only ------------------------------------------------------------------------------
def test_a_cancelled_backcast_is_partial():
    """The job's function sees the cancel between days and answers with the days it finished, marked partial."""
    doc = probe(r"""
import json
from chatlmp.agent.ops import Ctx, get, validate
op = get("markets.backcast")
calls = []
def cancelled():
    calls.append(1)
    return len(calls) > 1   # the first day runs, the second is cancelled
res = []
for rung in ("E0", "E2"):
    calls.clear()
    out = op.fn(validate(op, {"market": "fx_full", "rung": rung}), Ctx(cancelled=cancelled))
    res.append({"rung": rung, "partial": out.get("partial"), "days": out["days"]})
print(json.dumps(res))
""")
    assert doc == [{"rung": r, "partial": True, "days": ["2026-01-05"]} for r in ("E0", "E2")]


def test_the_run_hash_follows_the_day_and_the_data(tmp_path):
    a = document(cli("markets", "decompose", "--market", "fx_full", "--day", "2026-01-05"))["provenance"]["run"]
    b = document(cli("markets", "decompose", "--market", "fx_full", "--day", "2026-01-06"))["provenance"]["run"]
    c = document(cli("markets", "decompose", "--market", "fx_full", "--day", "2026-01-05"))["provenance"]["run"]
    assert a != b and a == c
    p1 = document(cli("markets", "params", "--market", "fx_full", "--at", "2026-01-05"))["provenance"]["run"]
    assert document(cli("markets", "params", "--market", "fx_full", "--at", "2026-01-06"))["provenance"]["run"] != p1


# ---- the Markets view's route ----------------------------------------------------------------------------------------
def test_the_view_route_answers_with_the_op_documents():
    """POST /api/markets/op/<name> on the core's own API app (the plug-in's router mounted the way the core mounts
    every plug-in's): the op's document, refusals with their status, and the core's Origin guard."""
    doc = probe(r"""
import json
from fastapi.testclient import TestClient
from chatlmp.api.app import app
c = TestClient(app, base_url="http://127.0.0.1:8770")
out = {}
r = c.post("/api/markets/op/markets.list", json={})
out["list"] = [r.status_code, [m["id"] for m in r.json()["markets"]]]
r = c.post("/api/markets/op/decompose", json={"market": "fx_full", "day": "2026-01-05", "limit": 2})
out["short_name"] = [r.status_code, r.json().get("ok"), len(r.json().get("locations", []))]
r = c.post("/api/markets/op/markets.backcast", json={"market": "fx_full", "rung": "E0", "stored": True})
out["backcast"] = [r.status_code, r.json().get("days")]
r = c.post("/api/markets/op/markets.nodes", json={"market": "fx_bare"})
out["bare"] = [r.status_code, r.json()["error"]["code"]]
r = c.post("/api/markets/op/markets.decompose", json={"market": "nowhere"})
out["unknown"] = [r.status_code, r.json()["error"]["code"]]
r = c.post("/api/markets/op/markets.decompose", json={"market": "fx_full", "bogus": 1})
out["bad"] = [r.status_code, r.json()["error"]["code"]]
r = c.post("/api/markets/op/dc", json={})
out["other"] = [r.status_code]
r = c.post("/api/markets/op/markets.list", json={}, headers={"Origin": "http://evil.example"})
out["foreign"] = [r.status_code]
print(json.dumps(out))
""")
    assert doc["list"] == [200, ["fx_bare", "fx_full"]]
    assert doc["short_name"] == [200, True, 2]
    assert doc["backcast"] == [200, ["2026-01-05", "2026-01-06"]]
    assert doc["bare"] == [200, "unavailable"] and doc["unknown"] == [200, "not_found"]  # expected: no 4xx in the console
    assert doc["bad"] == [400, "invalid_input"] and doc["other"] == [404]
    assert doc["foreign"][0] == 403


def test_no_op_writes_outside_the_sandbox():
    """Everything the ops wrote this session is under the sandbox (the fixture root and the agent data)."""
    assert str(FX_ROOT).startswith(str(SANDBOX)) and os.environ["CHATLMP_AGENT_DATA"].startswith(str(SANDBOX))
    assert Path(env()["CHATLMP_DATA"]).resolve().is_relative_to(SANDBOX.resolve())
