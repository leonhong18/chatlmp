"""What this package gives the generic `markets.*` ops through `MarketData` (chatlmp-markets docs/interfaces.md, "Market
data and the generic ops"): the market's own no-data reason, every price source beside the default, and what was noticed
reading a file. The statements and next steps are held in tests/test_docs.py."""
from __future__ import annotations

import datetime as dt
import os
import shutil

import pytest
from chatlmp_markets.data import Read
from conftest import PLUGINS, sandbox_env, world_env
from test_ops import cli, document, refused, world_archive

from chatlmp_miso.backcast import ladder as L
from chatlmp_miso.backcast.data import MisoData
from chatlmp_miso.commands import notes as N

DAY = dt.date(2026, 3, 3)
OTHER = "da_expost_lmp"


def copied(tmp_path):
    root = tmp_path / "archive"
    shutil.copytree(world_archive(), root)
    return root, world_env(CHATLMP_MISO_ARCHIVE=str(root))


# ---- the market's own no-data reason ---------------------------------------------------------------------------------
def test_a_generic_op_with_nothing_filed_gives_the_gate_as_its_reason(tmp_path):
    env = sandbox_env(CHATLMP_PLUGINS=PLUGINS, CHATLMP_MISO_ARCHIVE=str(tmp_path / "nothing"))
    err = refused(cli("markets", "decompose", "--market", "miso", env=env), "unavailable")
    assert "nothing is filed" in err["message"] and "chatlmp miso import" in err["message"], err
    assert "forbid automated access" in err["details"]["reason"]


def test_a_day_without_a_report_names_the_report(world, tmp_path):
    root, env = copied(tmp_path)
    shutil.rmtree(root / "da_bc")
    shutil.rmtree(root / "da_pbc")
    err = refused(cli("markets", "constraints", "--market", "miso", "--day", "2026-03-03", env=env), "unavailable")
    assert "da_bc" in err["details"]["reason"] and "2026-03-03" in err["details"]["reason"]


def test_no_registry_says_why_there_are_no_hubs(world):
    assert "not public" in MisoData(root=world_archive()).no_data_reason("nodes_dir")


# ---- several price sources, one default -------------------------------------------------------------------------------
def test_the_market_lists_every_source_and_its_default(world):
    m = document(cli("markets", "list", "--market", "miso"))["markets"][0]
    assert m["default_source"] == L.SCORING_SOURCE and m["price_sources"] == [L.SCORING_SOURCE, *(s for s in L.ALL_SOURCES if s != L.SCORING_SOURCE)]


def test_a_call_without_a_source_reads_the_default(world):
    doc = document(cli("markets", "decompose", "--market", "miso", "--day", "2026-03-03", "--limit", "2"))
    assert doc["source"] == L.SCORING_SOURCE


def test_another_source_is_read_by_name(world):
    doc = document(cli("markets", "decompose", "--market", "miso", "--day", "2026-03-03", "--limit", "2", "--source", OTHER))
    assert doc["source"] == OTHER and doc["ok"] is True, doc["reasons"]


def test_an_unknown_source_is_refused(world):
    err = refused(cli("markets", "decompose", "--market", "miso", "--source", "nope"), "invalid_input")
    assert L.SCORING_SOURCE in err["fix"]


def test_e1_on_another_source_is_refused_with_why(world):
    err = refused(cli("markets", "sf", "--market", "miso", "--day", "2026-03-03", "--source", OTHER), "unavailable")
    assert "dispatch run" in err["message"] and L.SCORING_SOURCE in err["message"]


def test_price_days_are_each_sources_own(world):
    d = MisoData(root=world_archive())
    assert d.price_days(OTHER) == d.price_days() and d.price_days("rt_lmp_prelim") == []


def test_constraints_answer_for_the_default_source_only(world):
    d = MisoData(root=world_archive())
    assert d.constraint_frame(DAY, L.SCORING_SOURCE) is not None and d.constraints(DAY, OTHER) is None
    assert d.vintage("constraints", DAY, OTHER) == [] and d.vintage("constraints", DAY)


def test_the_vintage_follows_the_source(world):
    d = MisoData(root=world_archive())
    assert d.vintage("prices", DAY, OTHER)[0][0] != d.vintage("prices", DAY)[0][0]


# ---- findings travel with the read ------------------------------------------------------------------------------------
def test_a_clean_read_has_no_findings(world):
    d = MisoData(root=world_archive())
    assert d.prices(DAY).issues == () and d.constraints(DAY).issues == ()


def test_a_report_filed_twice_is_a_finding_in_the_result(world, tmp_path):
    root, env = copied(tmp_path)
    original = next((root / L.SCORING_SOURCE / DAY.isoformat()).iterdir())
    again = original.with_name(f"{original.stem}__0123456789ab{original.suffix}")
    again.write_bytes(original.read_bytes())
    os.utime(again, (original.stat().st_atime + 60, original.stat().st_mtime + 60))
    data = MisoData(root=root)
    read = data.prices(DAY)
    assert isinstance(read, Read) and any("filed 2 times" in x and again.name in x for x in read.issues), read.issues
    assert data.vintage("prices", DAY)[0][0] == again.name  # the later version is the one in force, and it parses
    doc = document(cli("markets", "decompose", "--market", "miso", "--day", "2026-03-03", "--limit", "2", env=env))
    assert any("filed 2 times" in x for x in doc["issues"]), doc["issues"]


@pytest.mark.parametrize("gone", ["da_pbc", "da_bc"])
def test_one_constraint_report_missing_serves_no_half_list(world, tmp_path, gone):
    """With one of the two reports filed, the half list was served (with an issue), so E0 read every interval
    only the other report's constraints bound as unconstrained and said MISO's prices were inconsistent ('228 of 342
    location-intervals are priced away'). This test asserted the half list; the list is now the two reports together,
    and the reason names the missing one."""
    root, env = copied(tmp_path)
    shutil.rmtree(root / gone)
    data = MisoData(root=root)
    assert data.constraints(DAY) is None
    assert gone in data.no_data_reason("constraints", DAY) and "unconstrained" in data.no_data_reason("constraints", DAY)
    doc = document(cli("markets", "backcast", "--market", "miso", "--rung", "E0", "--start", DAY.isoformat(), "--days",
                       "1", env=env))
    assert doc["ok"] is True and not any("unconstrained" in r for r in doc["reasons"]), doc["reasons"]


# ---- nothing edits a generic op ---------------------------------------------------------------------------------------
def test_every_statement_is_given_to_each_generic_op():
    own = {text for _, text in N.MISO_OWN}
    for op in N._FIRST:
        assert set(N.statements_for(op)) == own and len(N.statements_for(op)) == len(own), op
    assert N.statements_for("miso.rdt") == () and N.statements_for("markets.nope") == ()


def test_the_market_does_not_change_a_generic_ops_own_text():
    """The market speaks through its hooks: the op's own summary and examples are what the `markets` plug-in wrote."""
    code = """
import json
from chatlmp.agent.ops import registry
from chatlmp_markets.commands.common import MarketOp
ops = {n: o for n, o in registry().items() if isinstance(o, MarketOp)}
print(json.dumps({n: {"summary": o._summary, "examples": o.examples} for n, o in ops.items()}))
"""
    from test_ops import probe

    with_miso, without = probe(code, world_env()), probe(code, world_env(CHATLMP_PLUGINS="chatlmp_markets.plugin"))
    assert with_miso == without
