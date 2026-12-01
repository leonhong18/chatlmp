"""The core's agent contract (its docs/agents.md, "Conformance"), mechanically, over the whole `markets.*` op list
(`testing.check_op`, `testing.uncovered_reads`): every op has examples and a next step, an output model and strict inputs; it refuses with the reason when anything it needs is
missing, and answers `unavailable` (never `internal`) when its market's provider breaks; a long op says `partial` on
cancellation; only an op that writes beyond its result declares `side_effects`, and one that does not writes nothing;
`hash_extra` names every vintage the op reads, per day; case providers give `sources()`."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

import conftest as C
from chatlmp_markets import testing as kit

PLUGINS = "chatlmp_markets.plugin,fx_mkt_full,fx_mkt_bare,fx_mkt_dated"
FX = C.SANDBOX / "fx-contract"
INPUTS = {  # the fixture market's inputs for every markets.* op (a new op must be added here)
    "markets.list": {"market": "fx_full"},
    "markets.guide": {"market": "fx_full"},
    "markets.decompose": {"market": "fx_full", "day": "2026-01-05"},
    "markets.constraints": {"market": "fx_full", "day": "2026-01-05"},
    "markets.losses": {"market": "fx_full", "day": "2026-01-05"},
    "markets.sf": {"market": "fx_full", "day": "2026-01-05"},
    "markets.nodes": {"market": "fx_full", "day": "2026-01-05"},
    "markets.params": {"market": "fx_full", "at": "2026-01-05"},
    "markets.mitigation": {"market": "fx_full", "case": "peak"},
    "markets.backcast": {"market": "fx_full", "rung": "E0"},
}
WRITES = {"markets.backcast"}
NEEDS = [("price_days", "markets.decompose", {"market": "fx_full"}, "published prices"),
         ("prices", "markets.decompose", {"market": "fx_full"}, "prices"),
         ("prices", "markets.losses", {"market": "fx_full"}, "prices"),
         ("prices", "markets.sf", {"market": "fx_full"}, "prices"),
         ("constraints", "markets.constraints", {"market": "fx_full"}, "binding constraints"),
         ("constraints", "markets.sf", {"market": "fx_full"}, "binding constraints"),
         ("nodes_dir", "markets.nodes", {"market": "fx_full"}, "node registry"),
         ("params_dir", "markets.params", {"market": "fx_full"}, "parameter tables"),
         ("mitigation_cases", "markets.mitigation", {"market": "fx_full"}, "what-if mitigation cases"),
         ("hour_model", "markets.backcast", {"market": "fx_full", "rung": "E2"}, "hour model"),
         ("results_root", "markets.backcast", {"market": "fx_full", "rung": "E2"}, "result store"),
         ("scored", "markets.backcast", {"market": "fx_full", "rung": "E2"}, "scoring")]
BROKEN = [("price_days", "markets.decompose"), ("prices", "markets.decompose"), ("constraints", "markets.constraints"),
          ("aggregates", "markets.decompose"), ("nodes_dir", "markets.nodes"), ("params_dir", "markets.params"),
          ("terms", "markets.decompose"), ("terms", "markets.nodes"), ("mitigation_cases", "markets.mitigation"),
          ("vintage", "markets.sf"), ("hour_model", "markets.backcast")]


def probe(code: str, timeout: float = 300) -> dict:
    """Run Python in a fresh process with the plug-ins loaded; it prints one JSON document."""
    env = C.sandbox_env(CHATLMP_PLUGINS=PLUGINS, FX_MARKETS_ROOT=str(FX))
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=timeout,
                       stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stderr[-3000:]
    return json.loads(p.stdout.strip().splitlines()[-1])


@pytest.fixture(scope="module")
def world() -> dict:
    """Everything this file asserts, computed once in one fresh process."""
    code = """
import json
from chatlmp.agent.errors import AgentError
from chatlmp.agent.ops import Ctx, get, registry, run_op, validate
from chatlmp_markets import testing as kit
from chatlmp_markets.data import MarketData
import markets_world as W
from chatlmp_markets.commands.common import MarketOp
INPUTS, WRITES, NEEDS, BROKEN = """ + json.dumps([INPUTS, sorted(WRITES), NEEDS, BROKEN]) + """
GENERIC = [o for o in kit.ops_under("markets.") if isinstance(o, MarketOp)]  # the verifier is held below on its own
out = {"ops": sorted(o.name for o in GENERIC)}
out["static"] = {o.name: kit.check_op(o) for o in GENERIC}
out["own_ops"] = {n: kit.check_op(get(n)) for n in ("markets.verify", "markets.fetch", "markets.build")}
out["long"] = sorted(o.name for o in GENERIC if o.long)
out["declares"] = {o.name: o.side_effects for o in GENERIC}
out["uncovered"] = {n: kit.uncovered_reads(get(n), i, i["market"]) for n, i in INPUTS.items()}
out["uncovered"]["markets.backcast.E2"] = kit.uncovered_reads(get("markets.backcast"), {"market": "fx_full", "rung": "E2"}, "fx_full")
out["uncovered"]["markets.backcast.E1"] = kit.uncovered_reads(get("markets.backcast"), {"market": "fx_full", "rung": "E1"}, "fx_full")
out["uncovered"]["dated.constraints"] = kit.uncovered_reads(get("markets.constraints"), {"market": "fx_dated", "day": "2026-01-05"}, "fx_dated")
out["uncovered"]["dated.params"] = kit.uncovered_reads(get("markets.params"), {"market": "fx_dated", "at": "2026-01-05"}, "fx_dated")
def err(name, inputs):
    try:
        run_op(name, inputs)
        return None
    except AgentError as e:
        return {"code": e.code, "message": e.message, "fix": e.fix}
out["missing"] = []
for member, name, inputs, words in NEEDS:
    orig = getattr(W.FullData, member)
    setattr(W.FullData, member, getattr(MarketData, member))
    try:
        out["missing"].append([member, name, words, err(name, inputs)])
    finally:
        setattr(W.FullData, member, orig)
out["broken"] = []
def boom(*a, **k): raise RuntimeError("provider exploded")
for member, name in BROKEN:
    orig = getattr(W.FullData, member, None) or getattr(MarketData, member)
    setattr(W.FullData, member, boom)
    inputs = dict(INPUTS[name], rung="E2") if name == "markets.backcast" else INPUTS[name]
    try:
        out["broken"].append([member, name, err(name, inputs)])
    finally:
        setattr(W.FullData, member, orig)
calls = []
def cancelled():
    calls.append(1)
    return len(calls) > 1
partial = {}
for o in GENERIC:
    if o.long:
        calls.clear()
        res = o.fn(validate(o, INPUTS[o.name]), Ctx(cancelled=cancelled))
        partial[o.name] = res.get("partial")
out["partial"] = partial
print(json.dumps(out, default=str))
"""
    return probe(code, timeout=420)


def test_every_op_is_in_the_contract_table(world):
    assert world["ops"] == sorted(INPUTS)


@pytest.mark.parametrize("name", sorted(INPUTS))
def test_examples_next_output_model_strict_inputs(world, name):
    assert world["static"][name] == []


@pytest.mark.parametrize("name", [*sorted(INPUTS), "markets.backcast.E2", "markets.backcast.E1", "dated.constraints", "dated.params"])
def test_hash_extra_names_every_vintage_read(world, name):
    assert world["uncovered"][name] == []


@pytest.mark.parametrize("name", ["markets.verify", "markets.fetch", "markets.build"])
def test_the_verifier_and_release_ops_meet_the_contract(world, name):
    assert world["own_ops"][name] == []


def test_an_op_that_writes_declares_it_and_no_other_does(world):
    assert {n for n, f in world["declares"].items() if f} == WRITES


def test_only_the_job_ops_are_long_and_each_says_partial(world):
    assert world["long"] == ["markets.backcast"]
    assert world["partial"] == {"markets.backcast": True}


def test_a_refusal_names_what_is_missing(world):
    assert len(world["missing"]) == len(NEEDS)
    for member, name, words, e in world["missing"]:
        assert e is not None, (member, name, "should have refused")
        assert e["code"] == "unavailable" and words in e["message"] and e["fix"], (member, name, e)
        assert f"MarketData.{member}" in e["fix"] or "MarketData." in e["fix"], (member, e["fix"])
        assert "e.g." in e["fix"] or member in ("price_days", "prices", "constraints"), (member, e["fix"])


def test_a_providers_failure_is_refused_with_the_reason(world):
    for member, name, e in world["broken"]:
        assert e is not None and e["code"] == "unavailable", (member, name, e)
        assert member in e["message"] and "RuntimeError" in e["message"], e


def test_side_effect_free_ops_write_nothing():
    """A fresh fixture root, every op declared side-effect free run on it, then the same listing."""
    FX2 = C.SANDBOX / "fx-readonly"
    code = """
import json, os
from pathlib import Path
from chatlmp.agent.ops import get, run_op
from chatlmp.agent.errors import AgentError
INPUTS = """ + json.dumps({k: v for k, v in INPUTS.items() if k not in WRITES}) + """
root = Path(os.environ["FX_MARKETS_ROOT"])
root.mkdir(parents=True, exist_ok=True)
def listing():
    return sorted((str(p.relative_to(root)), p.stat().st_size, p.stat().st_mtime_ns) for p in root.rglob("*") if p.is_file())
before = listing()
for n, i in INPUTS.items():
    try:
        run_op(n, i)
    except AgentError as e:  # a refusal writes nothing either
        assert e.code == "unavailable", (n, e.code, e.message)
print(json.dumps({"same": listing() == before, "after": listing(), "before": before}))
"""
    # without the dated fixture market, whose own params_dir() writes its table under the fixture root
    env = C.sandbox_env(CHATLMP_PLUGINS="chatlmp_markets.plugin,fx_mkt_full,fx_mkt_bare", FX_MARKETS_ROOT=str(FX2))
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=300, stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stderr[-2000:]
    doc = json.loads(p.stdout.strip().splitlines()[-1])
    assert doc["same"], (doc["before"], doc["after"])


def test_case_providers_give_sources(tmp_path, monkeypatch):
    """The shared release case a market package registers (`release.cases.ReleaseCase`) names the files it is read
    from once its files are there, on the invented asset of `fixtures/release_toy.py`; this package registers no case of
    its own (the interconnection cores are build inputs no package opens). The kit's check itself is exercised."""
    from chatlmp import config

    import release_toy as T
    from chatlmp_markets.plugin import PLUGIN

    assert not PLUGIN.cases  # no case of its own
    monkeypatch.setattr(config, "DATA", tmp_path)
    T.write_asset(tmp_path)
    for provider in T.CASES:
        assert not kit.check_case_provider(provider), provider

    class Good:
        id = "good"

        def sources(self):
            return [Path("a.csv")]

    class NoSources:
        id = "none"

    assert kit.check_case_provider(Good()) == []
    assert kit.check_case_provider(NoSources())
