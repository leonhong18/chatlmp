"""`chatlmp_markets.testing` catches what it says it catches: each check is shown failing on a deliberately broken thing,
because a check that cannot fail would make every package using it look clean."""
from __future__ import annotations

import json
import random
import subprocess
import sys
from pathlib import Path

import pytest

import conftest as C
from chatlmp_markets import testing as kit
from chatlmp_markets.params import validate
from chatlmp_markets.model import Market

PLUGINS = "chatlmp_markets.plugin,fx_mkt_full"


def test_the_minimal_market_is_a_valid_market():
    assert isinstance(kit.minimal_market("x"), Market) and kit.minimal_market("x", time_base="EPT").time_base == "EPT"


def test_the_kit_stays_out_of_the_run_time_import_path():
    code = "import sys, chatlmp_markets.plugin; print('chatlmp_markets.testing' in sys.modules)"
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=C.sandbox_env(), timeout=120)
    assert p.stdout.strip() == "False", p.stderr


def test_check_op_finds_each_breach():
    code = r"""
import json
from pydantic import BaseModel
from chatlmp.agent.ops import Op, get, Input
from chatlmp_markets import testing as kit
class Loose(BaseModel):
    market: str
good = get("markets.params")
def fails(**kw):
    import dataclasses
    return kit.check_op(dataclasses.replace(good, **kw))
print(json.dumps({"clean": kit.check_op(good), "examples": fails(examples=[]), "next": fails(next=[]),
  "wrong": fails(examples=["chatlmp markets list"]), "output": fails(output=None), "loose": fails(input=Loose),
  "hash": fails(hash_extra=None), "pointer": fails(next=["see docs/guide/x.md"])}))
"""
    env = C.sandbox_env(CHATLMP_PLUGINS=PLUGINS)
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=120)
    assert p.returncode == 0, p.stderr[-2000:]
    doc = json.loads(p.stdout.strip().splitlines()[-1])
    assert doc.pop("clean") == []
    assert all(v for v in doc.values()), doc


def test_uncovered_reads_finds_a_read_with_no_stamp(tmp_path):
    code = r"""
import dataclasses, json
from chatlmp.agent.ops import get
from chatlmp_markets import testing as kit
from chatlmp_markets.commands import markets as M
op = get("markets.decompose")
inp = {"market": "fx_full", "day": "2026-01-05"}
weak = dataclasses.replace(op, hash_extra=lambda i: M._day_extra(i, "prices"))
print(json.dumps({"clean": kit.uncovered_reads(op, inp, "fx_full"), "weak": kit.uncovered_reads(weak, inp, "fx_full")}))
"""
    env = C.sandbox_env(CHATLMP_PLUGINS=PLUGINS, FX_MARKETS_ROOT=str(tmp_path / "fx"))
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=120)
    assert p.returncode == 0, p.stderr[-2000:]
    doc = json.loads(p.stdout.strip().splitlines()[-1])
    assert doc["clean"] == []
    assert any("aggregates" in x for x in doc["weak"]) and any("constraints" in x for x in doc["weak"])


def test_fuzz_parser_reports_an_exception_outside_the_allowed_ones():
    def fragile(text: str):
        return int(text.splitlines()[1].split(",")[0])

    good = "a,b\n1,2\n3,4\n"
    assert kit.fuzz_parser(fragile, [good], allowed=(ValueError,), n=200)  # an IndexError gets through
    assert not kit.fuzz_parser(fragile, [good], allowed=(ValueError, IndexError), n=200)


def test_ops_under_refuses_a_prefix_that_matches_nothing():
    """The kit's usage note loops over `ops_under("pjm.")`; a typo or a plug-in missing from CHATLMP_PLUGINS
    gave [] and a contract test that ran no assertion and passed."""
    with pytest.raises(LookupError, match="pmj"):
        kit.ops_under("pmj.")
    assert kit.ops_under("pmj.", allow_empty=True) == []


def test_fuzz_parser_reports_a_parser_that_adds_repeated_rows():
    """fuzz_parser checked only the exception type, so a parser that accepts repeated rows and silently adds
    them was reported clean. A de-duplicating parser stays clean; `stable=()` keeps only the exception rule."""
    def adds(text: str) -> int:
        return sum(int(line.split(",")[1]) for line in text.splitlines()[1:] if line.count(",") == 1
                   and line.split(",")[1].isdigit())

    def dedupes(text: str) -> int:
        rows = {line for line in text.splitlines()[1:] if line.count(",") == 1 and line.split(",")[1].isdigit()}
        return sum(int(line.split(",")[1]) for line in rows)

    good = "a,b\n1,2\n3,4\n"
    found = kit.fuzz_parser(adds, [good], allowed=(ValueError,), n=300)
    assert found and all(x.startswith("repeated-rows: parsed to a different value") for x in found), found
    assert not kit.fuzz_parser(dedupes, [good], allowed=(ValueError,), n=300)
    assert not kit.fuzz_parser(adds, [good], allowed=(ValueError,), n=300, stable=())


def test_fuzz_parser_compares_frames_in_composite_values_by_their_rows():
    """A correct de-duplicating parser that returns (frame, notes), or keeps the second copy's index
    labels, must stay clean; one that keeps the repeats inside the same shape is still reported."""
    import pandas as pd

    def frame(text: str):
        rows = [r.split(",") for r in text.splitlines()[1:] if r.count(",") == 1 and r.split(",")[1].isdigit()]
        return pd.DataFrame(rows, columns=["a", "b"])

    def dedupes(text: str):
        f = frame(text)
        return f.drop_duplicates(keep="last"), ["read"]

    def keeps(text: str):
        return frame(text), ["read"]

    good = "a,b\n1,2\n3,4\n"
    assert not kit.fuzz_parser(dedupes, [good], allowed=(ValueError,), n=300)
    assert kit.fuzz_parser(keeps, [good], allowed=(ValueError,), n=300)


def test_fuzz_parser_applies_the_callers_invariant():
    def parse(text: str) -> list[str]:
        return [line for line in text.splitlines() if line]

    good = "a,b\n1,2\n3,4\n"
    found = kit.fuzz_parser(parse, [good], allowed=(ValueError,), n=200,
                            invariant=lambda name, v: None if v and v[0] == "a,b" else "the header is gone")
    assert any(x.endswith("the header is gone") for x in found), found


def test_the_csv_variants_cover_what_the_design_names():
    names = {n for n, _ in kit.csv_variants("hour,price\n1,20\n2,21\n", random.Random(1))}
    assert {"truncated", "reordered-columns", "repeated-rows", "empty", "bom", "crlf"} <= names


def test_the_param_mutations_match_the_loader(tmp_path):
    for i, (name, rows, want) in enumerate(kit.param_mutations(kit.good_param_rows())):
        d = tmp_path / str(i)
        d.mkdir()
        (d / "p.csv").write_text(kit.param_csv(rows))
        levels = {x.level for x in validate(d, "t")}
        assert ("error" in levels) == (want == "error"), name


def test_dst_days_are_the_change_days():
    assert kit.dst_days(2026, "EPT") == (__import__("datetime").date(2026, 3, 8), __import__("datetime").date(2026, 11, 1))


def test_the_core_suite_is_read_from_the_workspace_checkout():
    procs = kit.core_suite(C.ROOT, "agent_procs")
    assert hasattr(procs, "Box") and hasattr(procs, "released")
    core = kit.core_root(C.ROOT)
    assert Path(procs.__file__).resolve().is_relative_to(core / "tests") and C.ROOT.is_relative_to(core)
    assert kit.core_clone is kit.core_root  # the name market packages' suites call


def test_core_root_is_the_nearest_chatlmp_project_above(tmp_path):
    core = tmp_path / "repo"
    (core / "tests").mkdir(parents=True)
    (core / "pyproject.toml").write_text('[project]\nname = "chatlmp"\n')
    pkg = core / "markets" / "toy"
    pkg.mkdir(parents=True)
    (pkg / "pyproject.toml").write_text('[project]\nname = "chatlmp-toy"\n')
    assert kit.core_root(pkg) == core.resolve()


def test_core_root_refuses_outside_a_core_checkout_and_reaches_no_network(tmp_path):
    """A package outside the workspace (an installed one) has no core checkout: refused, naming why; nothing is cloned."""
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "chatlmp-toy"\n')
    with pytest.raises(RuntimeError, match="not inside a checkout of the core"):
        kit.core_root(tmp_path)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["pyproject.toml"]
