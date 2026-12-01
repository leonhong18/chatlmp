"""Agent-native documentation: every statement of the "all" row and IESO's row is where an agent will
see it. The canonical text is `notes.STATEMENTS`. The guide and each `ieso.*` op's help carry it verbatim; a generic
`markets.*` op's help shows its statements whole up to the shared budget, then points at `markets guide --market ieso`
(its result and that guide carry them all: `test_market_hooks.py`)."""
from __future__ import annotations

import json
import re
import subprocess
import sys
import tomllib
from datetime import date
from pathlib import Path

import pytest
import yaml

import kit
from chatlmp_markets.commands import common as _common

from chatlmp_ieso import guide
from chatlmp_ieso.market import table
from chatlmp_ieso.notes import BASE_COVERED, OP_STATEMENTS, STATEMENTS
from chatlmp_ieso.reports import ATTRIBUTION

ROOT = Path(__file__).resolve().parents[1]
NOTE = _common.NOTE
PROBE = r"""
import contextlib, io, json
from chatlmp.agent.cli import main
out = {}
for name in sys.argv[1:]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        main([*name.split("."), "--help"])
    out[name] = buf.getvalue()
print(json.dumps(out))
""".replace("import contextlib", "import contextlib, sys")
TODAY = date(2026, 11, 8)


def norm(t: str) -> str:
    return re.sub(r"\s+", " ", t)


@pytest.fixture(scope="module")
def helps():
    env = kit.env(None)
    p = subprocess.run([sys.executable, "-c", PROBE, *OP_STATEMENTS, "markets.list", "markets.guide", "markets.nodes",
                        "markets.mitigation"], capture_output=True, text=True,
                       env=env, timeout=120, stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stderr[-3000:]
    return {k: norm(v) for k, v in json.loads(p.stdout).items()}


@pytest.mark.parametrize("key", sorted(STATEMENTS))
def test_every_statement_is_in_the_guide(key):
    assert norm(STATEMENTS[key]) in norm(guide.text()), key


@pytest.mark.parametrize("name,key", [(n, k) for n, keys in OP_STATEMENTS.items() if n.startswith("ieso.") for k in keys])
def test_an_ieso_ops_help_states_it(helps, name, key):
    assert norm(STATEMENTS[key]) in helps[name], f"{name} help lacks {key}"


def _as_shown(statement: str) -> str:
    return norm(statement.replace("%", " percent"))  # the shared help reads a bare % as a format character


@pytest.mark.parametrize("name", sorted(n for n in OP_STATEMENTS if n.startswith("markets.")))
def test_a_generic_ops_help_shows_the_first_statements_then_points_at_the_guide(helps, name):
    wanted = [STATEMENTS[k] for k in OP_STATEMENTS[name]]
    shown = [s for s in wanted if _as_shown(s) in helps[name]]
    assert shown and shown == wanted[: len(shown)], f"{name}: the budget keeps the first statements whole"
    assert len(shown) == len(wanted) or "markets guide --market ieso" in helps[name], name


@pytest.mark.parametrize("key", sorted(STATEMENTS))
def test_every_statement_has_an_op(helps, key):
    """IESO's own statements have an op through `OP_STATEMENTS`; the ones the shared help covers, through that help."""
    assert any(key in keys for keys in OP_STATEMENTS.values()) or norm(NOTE[BASE_COVERED[key]]) in helps["markets.backcast"], key


def _generic(helps):
    return [n for n in helps if n.startswith("markets.")]


@pytest.mark.parametrize("note", sorted(NOTE))
def test_every_markets_op_carries_the_shared_statements(helps, note):
    """Section 7.5's "all" row comes from the shared ops' own help; this package does not repeat it."""
    assert len(_generic(helps)) == 10  # the generic ops (fetch, build and verify are the release's and the verifier's)
    assert all(norm(NOTE[note]) in helps[name] for name in _generic(helps)), note


@pytest.mark.parametrize("key", sorted(BASE_COVERED))
def test_a_statement_the_shared_help_makes_is_not_repeated_on_top(helps, key):
    assert all(_as_shown(STATEMENTS[key]) not in helps[name] for name in _generic(helps)), key


def test_the_statements_match_the_tables():
    t = table()
    assert t.value("caps.settlement_floor", TODAY) == -100 and t.value("caps.mmcp", TODAY) == 2000
    assert float(t.value("data_terms.shadow_price_lag_days", TODAY)) >= 5
    assert t.value("data_terms.offers_published", TODAY) is False
    assert t.value("settlement.global_adjustment", TODAY) == "outside_market_clearing"
    assert ATTRIBUTION in STATEMENTS["attribution"] and "2004-2026" in ATTRIBUTION
    assert "chatlmp ieso import" in STATEMENTS["terms"] and "never downloads" in STATEMENTS["terms"]
    assert t.value("timeline.time_base", TODAY)


def test_the_guide_is_readable_outside_the_repository():
    env = kit.env(None)
    p = subprocess.run([sys.executable, "-m", "chatlmp_ieso.guide"], capture_output=True, text=True, env=env, timeout=60)
    assert p.returncode == 0 and "# IESO (Ontario) market guide" in p.stdout


def test_examples_sit_next_to_file_pointers_in_the_guide():
    assert "`python -m chatlmp_ieso.guide`" in guide.text()
    assert re.search(r"`chatlmp ieso interties --hour 18", guide.text())
    assert re.search(r"`chatlmp ieso import --files ", guide.text())
    assert "backcast.run" in guide.text() and "CHATLMP_IESO_FILES" in guide.text()


def test_the_guide_says_e2_is_a_model_with_runnable_commands():
    g = guide.text()
    assert "chatlmp markets backcast --market ieso --rung E2 --days 7" in g and "CHATLMP_IESO_FUNDAMENTAL" in g
    assert "stack.csv" in g and "neighbour_prices.csv" in g and "`provenance.inferred`" in g
    assert "never a re-clear" in g and "Offers are never public" in g.split("## The back-cast ladder")[1]


def test_the_skill_recipe_says_where_it_lives():
    t = (ROOT / "docs" / "skill-recipe.md").read_text(encoding="utf-8")
    assert "skills/chatlmp/SKILL.md" in t and "chatlmp ieso interties" in t and "python -m chatlmp_ieso.guide" in t



@pytest.fixture(scope="module")
def world(tmp_path_factory):
    root = tmp_path_factory.mktemp("bench")
    kit.write_world(root)
    return root


TASKS = yaml.safe_load((ROOT / "bench" / "tasks-ieso.yaml").read_text(encoding="utf-8"))["tasks"]
LIMIT_TASKS = yaml.safe_load((ROOT / "bench" / "tasks-ieso-limits.yaml").read_text(encoding="utf-8"))["tasks"]
FIELDS = ("id", "tier", "title", "prompt", "answer", "truth", "expect")


def test_what_agents_read_first_says_where_the_market_guide_is():
    """Agents under test read `markets guide` and `markets list` and never opened the market's own guide without this."""
    assert OP_STATEMENTS["markets.guide"][0] == OP_STATEMENTS["markets.list"][0] == "start_here"
    assert "python -m chatlmp_ieso.guide" in STATEMENTS["start_here"]


def test_the_help_of_a_data_op_warns_about_invented_data(helps):
    """The engine's mark says it, on every result that read marked files: nothing here names the fixtures any more."""
    assert all(norm(NOTE["synthetic"]) in helps[n] for n in ("markets.decompose", "markets.constraints"))
    assert not any("N00-LT" in text or "FIXTURE_CONT" in text for text in helps.values())
    assert "N00-LT" not in guide.text() and "FIXTURE_CONT" not in guide.text()


def test_a_wheel_ships_the_guide_where_the_engine_finds_it():
    """The engine's `package_guide` looks in `<package>/docs/guide/<id>.md`."""
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert project["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"] == {"docs/guide/ieso.md": "chatlmp_ieso/docs/guide/ieso.md"}


def test_the_guide_is_read_from_a_wheels_layout(tmp_path, monkeypatch):
    bundled = tmp_path / "docs" / "guide" / "ieso.md"
    bundled.parent.mkdir(parents=True)
    bundled.write_text("as the wheel carries it\n", encoding="utf-8")
    monkeypatch.setattr(guide, "HERE", tmp_path)
    assert guide.text() == "as the wheel carries it\n"


def test_the_guide_says_how_to_install_the_packages_and_supply_files():
    """An agent given only the installed tool learns which packages IESO needs (every one this package depends on in
    the workspace), how to install them, and where the files come from (downloaded by hand, then `ieso import`)."""
    text = guide.text()
    section = text.split("## Installing and pointing at data", 1)[1].split("\n## ", 1)[0]
    pins = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["uv"]["sources"]
    assert set(pins) == {"chatlmp", "chatlmp-markets"}
    for package in (*pins, "chatlmp-ieso"):
        assert f"`{package}`" in section, package
    assert "uv sync --package chatlmp-ieso" in section and "chatlmp markets list" in section
    for variable in ("CHATLMP_IESO_FILES", "$CHATLMP_DATA/ieso/files", "chatlmp ieso import --files", "ieso_archive"):
        assert variable in section, variable
    assert "recorder" not in text.lower()


def test_agents_md_does_not_say_invented_files_go_unmarked():
    """The fixtures carry the shared SYNTHETIC mark and IesoData reports it, so AGENTS.md must not say that
    nothing tells the tool whether its files are real."""
    from chatlmp_ieso.data.market_data import IesoData

    assert IesoData(ROOT / "tests" / "fixtures" / "synthetic").synthetic_mark()
    assert "Nothing tells the tool whether its files are real" not in (ROOT / "AGENTS.md").read_text(encoding="utf-8")


PAGE = ROOT.parents[1] / "docs" / "markets" / "ieso.md"  # the market's page in this repository


def test_the_page_takes_its_checks_and_bars_from_the_verifier():
    """Every check the page lists carries the shared verifier's own name and bar (`schema.CHECKS`, `schema.BARS`), so
    the page cannot promise a weaker bar than the code holds; it says which checks each label needs (`MATCHED`,
    `VERIFIED`), what the label does not mean, and the verify command that works with the defaults."""
    from chatlmp_markets.verify.schema import BARS, CHECKS, MATCHED, VERIFIED

    page = PAGE.read_text(encoding="utf-8")
    named = dict(re.findall(r"^\| ([NGLSP]\d) ([^|]*?) \| ", page, re.M))
    rows = dict(re.findall(r"^\| ([NGLSP]\d) [^|]*\| ([^|]*) \|", page, re.M))
    assert named == CHECKS and set(rows) == set(CHECKS), (named, sorted(rows))
    for cid, bar in BARS.items():
        assert rows[cid].strip() == bar, (cid, rows[cid], bar)
    flat = norm(page)
    added = [c for c in VERIFIED if c not in MATCHED]
    assert (f'"Matched" needs {", ".join(MATCHED[:-1])} and {MATCHED[-1]}' in flat
            and f'"verified" adds {", ".join(added[:-1])} and {added[-1]}' in flat), "the labels' checks"
    assert "does not mean its topology, impedances, ratings, flows or prices match IESO's" in flat
    assert "S1 does not pass by construction" in flat and "one hour per run" in flat
    assert "chatlmp markets verify --market ieso --network-checks <that folder>" in flat


def test_there_are_two_to_four_tasks():
    assert 2 <= len(TASKS) <= 4 and all(k in t for t in TASKS for k in FIELDS)


def test_the_limit_tasks_have_the_same_format():
    assert all(k in t for t in LIMIT_TASKS for k in FIELDS)
    assert not {t["id"] for t in TASKS} & {t["id"] for t in LIMIT_TASKS}


@pytest.mark.parametrize("task", [*TASKS, *LIMIT_TASKS], ids=[t["id"] for t in [*TASKS, *LIMIT_TASKS]])
def test_a_benchmark_task_has_a_ground_truth(task, world):
    outputs = {}
    for step in task["truth"]:
        env = kit.env(world, CHATLMP_AGENT_DATA=str(world.parent / "bench-agent"))
        p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *step["argv"]], capture_output=True, text=True,
                           env=env, timeout=120, stdin=subprocess.DEVNULL)
        assert p.returncode == 0, p.stdout[-1500:] + p.stderr[-1500:]
        outputs[step["name"]] = json.loads(p.stdout)
    for key, spec in task["expect"].items():
        node = outputs
        for part in spec["path"].split("."):
            node = node[int(part)] if isinstance(node, list) else node[part]
        kind = {"str": str, "int": int, "bool": bool}.get(spec.get("type", "num"), (int, float))
        assert isinstance(node, kind) and not (kind is int and isinstance(node, bool)), (key, spec, node)
