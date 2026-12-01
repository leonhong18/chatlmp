"""IESO's money is Canadian dollars, and nothing may read otherwise: the `Market`, the tables' units, the ladder's text, the
results, the scoreboard, the guide and the agent's statements. Nothing is ever converted."""
from __future__ import annotations

import csv
import json
import re
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest
from chatlmp_markets.model.money import symbol

import kit
from chatlmp_ieso import CURRENCY, PARAMS
from chatlmp_ieso.backcast import ladder
from chatlmp_ieso.backcast.run import run
from chatlmp_ieso.data.market_data import IesoData
from chatlmp_ieso.market import build
from chatlmp_ieso.notes import OP_STATEMENTS, STATEMENTS

ROOT = Path(__file__).resolve().parents[1]
BARE = re.compile(r"(?<![A-Za-z0-9_{}])\$(?=\d|/M)")  # `$0.02` or `$/MWh` with no C in front of it
DAY = date(2026, 11, 6)


def rows() -> list[tuple[str, dict]]:
    return [(f.name, r) for f in sorted(PARAMS.glob("*.csv")) for r in csv.DictReader(f.open(encoding="utf-8"))]


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    root = tmp_path_factory.mktemp("currency")
    kit.write_world(root)
    return root


def cli(world, *args: str) -> dict:
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *args], capture_output=True, text=True,
                       env=kit.env(world), timeout=180, stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stdout[-1500:] + p.stderr[-1500:]
    return json.loads(p.stdout)


def test_the_market_declares_canadian_dollars():
    assert CURRENCY == "CAD" and build(DAY).currency == "CAD" and symbol("CAD") == "C$"


def test_every_money_unit_in_the_tables_is_canadian():
    money = [(f, r) for f, r in rows() if "$" in r["unit"]]
    assert len(money) >= 64
    bad = [(f, r["key"], r["unit"]) for f, r in money if r["unit"] not in ("C$/MW", "C$/MWh")]
    assert not bad, bad


def test_keys_md_gives_the_same_units_and_says_so():
    t = (PARAMS / "KEYS.md").read_text(encoding="utf-8")
    for _, r in rows():
        if "$" in r["unit"]:
            assert re.search(rf"`{re.escape(r['key'])}` \|.*\| {re.escape(r['unit'])} \|", t), r["key"]
    assert "Canadian dollars" in t


def test_no_key_names_us_dollars():
    assert not [r["key"] for _, r in rows() if r["key"].endswith(".usd")]
    assert ".usd" not in (PARAMS / "KEYS.md").read_text(encoding="utf-8")


def test_a_bare_dollar_in_a_note_only_quotes_what_a_document_prints():
    """Our own words write C$. What is left is IESO's text as printed, and KEYS.md says that is Canadian too."""
    printed = re.compile(r"""prints (the price as )?\$/M|prints ""?\$|printed as \$/M|Price of \$2,000|may not fall below \$0|i\.e\., \$2000""")
    for f, r in rows():
        left = printed.sub("", r["note"])
        assert not BARE.search(left), (f, r["key"], r["note"][:200])


def test_the_ladders_bar_text_is_in_canadian_dollars():
    m = build(DAY)
    assert m.currency == "CAD"
    for rung in m.ladder:
        assert "C$" in rung.bar, rung.id
        assert not BARE.search(rung.bar), rung.bar
    assert "C$" in ladder.REPORT_ONLY["E1"]["loss_heldout"]["evidence"]
    assert not BARE.search(ladder.__doc__)


@pytest.mark.parametrize("path", ["docs/guide/ieso.md", "bench/tasks-ieso.yaml", "docs/skill-recipe.md", "AGENTS.md",
                                  "src/chatlmp_ieso/commands/ieso.py", "src/chatlmp_ieso/notes.py",
                                  "src/chatlmp_ieso/backcast/e2.py", "src/chatlmp_ieso/backcast/inputs.py"])
def test_nothing_an_agent_or_person_reads_writes_bare_dollars(path):
    t = (ROOT / path).read_text(encoding="utf-8")
    assert not BARE.search(t), BARE.search(t)


def test_the_agent_is_told_in_the_guide_and_on_the_ops_that_carry_money():
    assert "Canadian dollars" in STATEMENTS["currency"] and "CAD" in STATEMENTS["currency"]
    for op in ("ieso.interties", "ieso.oemp", "markets.decompose", "markets.constraints", "markets.losses", "markets.backcast",
               "markets.params"):
        assert OP_STATEMENTS[op][0] == "currency", op


def test_the_e2_inputs_say_nothing_converts_them():
    from chatlmp_ieso.backcast import inputs

    assert "Canadian dollars" in inputs.__doc__ and "converted" in inputs.__doc__
    assert "must be converted" in (ROOT / "docs" / "guide" / "ieso.md").read_text(encoding="utf-8")


def test_markets_list_and_the_guide_brief_say_cad(world):
    assert next(m for m in cli(world, "markets", "list", "--market", "ieso")["markets"] if m["id"] == "ieso")["currency"] == "CAD"
    brief = cli(world, "markets", "guide", "--market", "ieso")["market"]
    assert brief["currency"]["code"] == "CAD"


@pytest.mark.parametrize("op", [["ieso", "interties"], ["ieso", "oemp"]])
def test_an_ieso_op_says_the_currency_of_its_prices(world, op):
    assert cli(world, *op, "--limit", "1")["currency"] == "CAD"


def test_a_generic_result_and_the_scoreboard_carry_it(world):
    assert cli(world, "markets", "decompose", "--market", "ieso", "--day", kit.DAYS[0].isoformat(), "--limit", "1")["currency"] == "CAD"
    assert cli(world, "markets", "params", "--market", "ieso", "--prefix", "caps.mmcp")["currency"] == "CAD"
    r = run("E0", IesoData(world), source="da_lmp")
    assert r.board.currency == "CAD" and "C$/MWh" in r.board.to_markdown()
