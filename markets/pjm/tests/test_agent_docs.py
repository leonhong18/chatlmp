"""What an agent must be told (the statements every market makes, and PJM's own) is where an agent will see it. PJM's own
statements are in the guide, the help and MCP description of each PJM reader op, and AGENTS.md, with the numbers they
quote read from the tables; the shared statements are in the help of every `markets.*` op and not repeated in PJM's.
Help keeps inline examples and points at no file outside it."""
from __future__ import annotations

import io
import re
import subprocess
import sys
from pathlib import Path

import pytest

from chatlmp_markets.commands.common import NOTE
from chatlmp_pjm.guidance import (M2M_PENALTY, OP_NEXT, OP_NOTES, PJM_ROW, PJM_VALUES, QUOTED, STATEMENTS, WHY_HIGH, help_block,
                                  op_next, op_notes)
from chatlmp_pjm.tables import table
from conftest import PLUGINS, sandbox_env
from guidance_check import norm, statement_in
from private_words import leaks

ROOT = Path(__file__).resolve().parents[1]
GUIDE = (ROOT / "docs" / "guide" / "pjm.md").read_text()
AGENTS = (ROOT / "AGENTS.md").read_text()
OPS = ["pjm.contingency-graph", "pjm.reserves"]
SHARED_OPS = ["markets.list", "markets.decompose", "markets.constraints", "markets.losses", "markets.sf", "markets.backcast",
              "markets.params", "markets.nodes", "markets.mitigation", "markets.guide"]


def help_text() -> dict:
    code = ("import json,io,contextlib\n"
            "from chatlmp.agent.cli import main\n"
            "from chatlmp.agent.ops import registry\n"
            "from chatlmp.agent.mcp import tool_def\n"
            "out={}\n"
            f"for n in {tuple(OPS + SHARED_OPS)!r}:\n"
            "    b=io.StringIO()\n"
            "    with contextlib.redirect_stdout(b):\n"
            "        main([*n.split('.'),'--help'])\n"
            "    out[n]={'help':b.getvalue(),'tool':tool_def(registry()[n])['description'],'summary':registry()[n].summary}\n"
            "print(json.dumps(out))\n")
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=sandbox_env(CHATLMP_PLUGINS=PLUGINS),
                       timeout=180)
    assert p.returncode == 0, p.stderr[-2000:]
    import json

    return json.loads(p.stdout.strip().splitlines()[-1])


@pytest.fixture(scope="module")
def helps():
    return help_text()


def in_tool(s: str, h: dict) -> bool:
    """`s` reaches an MCP client: in the tool description, or, where the core cuts the description short, in the whole
    summary the description points at (`schema`)."""
    return statement_in(s, h["tool"]) or ("The whole summary: `schema`" in h["tool"] and statement_in(s, h["summary"]))


def test_statements_are_the_design_rows():
    assert set(PJM_VALUES) == {"components", "reference", "time_base", "offer_lag", "no_network"}
    assert set(PJM_ROW) == {"no_ercot_lambda", "not_a_hub", "pricing_run", "penalties", "dataminer_terms", "shortage", "hubs"}


@pytest.mark.parametrize("key", sorted(STATEMENTS))
def test_every_statement_is_in_the_guide_and_agents_md(key):
    s = STATEMENTS[key]
    assert statement_in(s, GUIDE), f"guide lacks: {s}"
    assert statement_in(s, AGENTS), f"AGENTS.md lacks: {s}"


@pytest.mark.parametrize("op", OPS)
@pytest.mark.parametrize("key", sorted(STATEMENTS))
def test_every_statement_is_in_the_op_help_and_tool_description(op, key, helps):
    s = STATEMENTS[key]
    assert statement_in(s, helps[op]["help"]), f"{op} --help lacks: {s}"
    assert in_tool(s, helps[op]), f"{op} MCP description lacks: {s}"


@pytest.mark.parametrize("op", SHARED_OPS)
@pytest.mark.parametrize("key", sorted(NOTE))
def test_every_shared_statement_is_in_each_markets_ops_help(op, key, helps):
    assert statement_in(NOTE[key], helps[op]["help"]), f"{op} --help lacks: {NOTE[key]}"


def test_pjms_notes_are_for_generic_ops_and_name_real_statements():
    assert set(OP_NOTES) <= set(SHARED_OPS) and set(OP_NEXT) <= set(SHARED_OPS)
    assert all(op_notes(op) for op in OP_NOTES)
    assert not OP_NOTES.keys() & {"markets.guide", "markets.mitigation"}, "the guide lists them; PJM has no what-if case"


@pytest.mark.parametrize("op", sorted(OP_NOTES))
def test_pjms_first_note_reaches_that_ops_help_and_tool_description(op, helps):
    first = op_notes(op)[0]
    assert "For pjm: " in helps[op]["help"], f"{op} --help lacks PJM's statements"
    assert statement_in(first, helps[op]["help"]), f"{op} --help lacks: {first}"
    assert in_tool(first, helps[op]), f"{op} MCP description lacks: {first}"


@pytest.mark.parametrize("op", sorted(OP_NEXT))
def test_pjms_next_steps_reach_that_ops_help(op, helps):
    for line in op_next(op):
        assert statement_in(f"for pjm: {line}", helps[op]["help"]), f"{op} --help lacks: {line}"


def test_why_a_price_was_high_reaches_decompose_help_and_the_guide(helps):
    assert statement_in(WHY_HIGH, GUIDE)
    assert statement_in(WHY_HIGH, helps["markets.decompose"]["help"]), "past the help budget: shorten it or move it up"
    assert in_tool(WHY_HIGH, helps["markets.decompose"])


def test_what_a_pjm_backcast_verdict_means_reaches_backcast_help_and_the_guide(helps):
    """E2's `ok` covers only solving and empty windows, and no PJM bar can fail it: the statement leads
    `markets.backcast`'s help for PJM and is in the guide."""
    from chatlmp_pjm.guidance import E2_VERDICT

    assert op_notes("markets.backcast")[0] == E2_VERDICT
    assert statement_in(E2_VERDICT, GUIDE)
    assert statement_in(E2_VERDICT, helps["markets.backcast"]["help"]), "past the help budget: shorten it or move it up"
    assert in_tool(E2_VERDICT, helps["markets.backcast"])


def test_the_interval_index_is_the_hour_the_statement_says(env):
    """What `time_base` tells an agent `--interval <n>` means: n = 7 on an ordinary day is the hour beginning 7:00 EPT."""
    import json

    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", "markets", "decompose", "--market", "pjm", "--day", "2026-08-05",
                        "--interval", "7", "--location", "hub.BRAVO", "--limit", "1"],
                       capture_output=True, text=True, env=env, timeout=180, stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stdout[-1000:]
    assert json.loads(p.stdout)["interval"] == "2026-08-05T12:00:00+00:00"  # ends 8:00 EDT


def test_the_market_to_market_conflict_is_stated_in_the_guide():
    assert "open conflict in PJM's documents" in GUIDE and "open conflict in PJM's documents" in M2M_PENALTY


@pytest.mark.parametrize("op", OPS)
def test_pjm_help_points_at_the_shared_rules_and_does_not_repeat_them(op, helps):
    text = helps[op]["help"]
    assert "chatlmp markets guide --market pjm" in text
    assert not [k for k, note in NOTE.items() if statement_in(note, text)]


def test_the_guide_and_agents_md_point_at_the_shared_rules():
    assert "chatlmp markets guide" in GUIDE and "chatlmp markets guide" in AGENTS
    assert not [k for k, note in NOTE.items() if statement_in(note, GUIDE)]


def test_the_numbers_quoted_are_the_tables():
    t = table()
    from chatlmp_pjm.market import AS_OF

    for key, want in QUOTED.items():
        assert t.value(key, AS_OF) == want, key
    assert not [k for k in t.keys() if k.endswith((".bus_count", ".pnode_id")) or k.startswith("locations.hub")
                or k in ("locations.zone_names", "interchange.interface_pricing_points")], \
        "PJM's locations, ids and members are PJM's files, not rows"
    assert not [r for k in t.keys() for r in t.history(k) if r.cite.doc.endswith((".xlsx", ".xml", ".csv"))], \
        "no row's source is a PJM data file"
    assert t.history("tcpf.da_pricing_run")[0].effective_from.isoformat() == "2021-09-01"  # "since ... 2021-09-01"
    assert t.history("tcpf.da_dispatch_cut_to_2000_posted")[0].effective_from.isoformat() == "2022-11-12"


def test_the_terms_and_the_offer_lag_quoted_are_the_tables():
    t = table()
    rate = t.history("access.rate_limit_non_member")[-1].value
    assert f"{rate:g} requests a minute for non-members" in STATEMENTS["dataminer_terms"]
    assert "chatlmp pjm import --files" in STATEMENTS["dataminer_terms"]
    assert t.history("access.masked_offer_lag")[-1].value == "4_months" and "four months" in STATEMENTS["offer_lag"]


@pytest.mark.parametrize("op", OPS)
def test_help_has_inline_examples_and_no_file_pointers(op, helps):
    text = helps[op]["help"]
    assert "examples:\n" in text
    examples = re.search(r"examples:\n(.*?)\n\nnext:", text, re.S).group(1)
    assert examples.count("chatlmp pjm") >= 2
    assert not re.search(r"\bdocs/|AGENTS\.md|\.md\b", text), "help names a file agents outside the repo cannot read"


def test_the_guide_gives_inline_examples():
    for needle in ("chatlmp markets decompose --market pjm", "chatlmp markets constraints --market pjm", "chatlmp pjm reserves",
                   "chatlmp pjm contingency-graph", "chatlmp markets backcast --market pjm --rung E0"):
        assert needle in GUIDE, needle


def test_doctor_links_name_the_guide_from_the_repository_root_and_one_of_its_headings():
    """`chatlmp doctor` prints `<guide>#<doc>` for each input: a path from the repository root and a heading's anchor."""
    from chatlmp_pjm.plugin import _needs

    def slug(heading: str) -> str:
        return re.sub(r"[^\w\- ]", "", heading.strip().lower()).replace(" ", "-")

    anchors = {slug(h) for h in re.findall(r"^#+ (.+)$", GUIDE, re.M)}
    for n in _needs():
        assert n.guide == "markets/pjm/docs/guide/pjm.md" and (ROOT.parents[1] / n.guide).is_file(), n.guide
        assert n.doc in anchors, (n.id, n.doc, sorted(anchors))


def test_the_skill_recipe_covers_the_rules():
    recipe = (ROOT / "docs" / "skill-recipe.md").read_text()
    for needle in ("pjm import --files", "pjm reserves", "ERCOT lambda", "CEII", "provenance.inferred"):
        assert needle in recipe, needle


def test_help_block_lists_every_statement():
    block = help_block()
    for s in STATEMENTS.values():
        assert s in block


def test_public_readiness_of_the_new_text():
    for f in [ROOT / "docs" / "guide" / "pjm.md", ROOT / "docs" / "skill-recipe.md", ROOT / "AGENTS.md", ROOT / "bench" / "tasks-pjm.yaml", ROOT / "bench" / "tasks-pjm-docs.yaml",
              *sorted((ROOT / "frontend-ext").iterdir()), *sorted((ROOT / "src" / "chatlmp_pjm" / "commands").glob("*.py")),
              ROOT / "src" / "chatlmp_pjm" / "guidance.py", ROOT / "src" / "chatlmp_pjm" / "api.py"]:
        found = leaks(f.read_text())  # home-folder paths, then the list kept outside the repository
        assert not found, (f, found)
