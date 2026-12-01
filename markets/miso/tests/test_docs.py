"""The documentation an agent actually sees: every statement for all markets and for MISO is in the
guide, in a `miso.*` op's help, and for each generic op in its result and in `markets guide --market miso`; a generic op's
help shows the statements bearing on it, up to the engine's budget, and points at that guide. All of it is text an agent
reads from outside the repository. The benchmark tasks load with the core's loader and every truth step answers on the
synthetic world."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
import yaml

import core_suites
from conftest import WORLD, world_env
from test_ops import FULL, GENERIC, cli, document

ROOT = Path(__file__).resolve().parents[1]
GUIDE = ROOT / "docs" / "guide" / "miso.md"
AGENTS = ROOT / "AGENTS.md"
RECIPE = ROOT / "docs" / "skill-recipe.md"
MISO_OPS = ["miso rdt", "miso elmp-effect"]
GENERIC_OPS = ["markets list", "markets guide", "markets decompose", "markets constraints", "markets losses", "markets sf",
               "markets nodes", "markets backcast", "markets params"]
OPS = [*MISO_OPS, *GENERIC_OPS]

# (what must be stated, one phrase of it that must appear verbatim). Independent of notes.py on purpose: deleting a
# statement there must fail here.
MISO_OWN = [("components", "LMP = MEC + MLC + MCC at every node"), ("signs", "every sign +1"),
            ("reference", "load-weighted reference bus"), ("not lambda", "MEC is not lambda"),
            ("not a hub", "not a hub price"), ("ercot", "Never read MEC as an ERCOT system lambda"),
            ("what the data cannot say", "No op names the unit that set a price"),
            ("time base", "hour-ending EST"), ("no dst", "no DST"),
            ("settlement", "Ex-post (ELMP) prices settle"),
            ("no ex-ante vs ex-post", "Never score an ex-ante back-cast against ex-post prices"),
            ("structure", "SCUC and SCED are separate stages"), ("no look-ahead", "no dispatch look-ahead"),
            ("reserves cumulative", "Reserve MCPs are cumulative"),
            ("rdt in mcc", "RDT duals sit inside every node's MCC"),
            ("shortage switch", "2025-09-30"), ("offer lag", "three months late"),
            ("terms code", "miso-files:forbidden.none.forbidden"),
            ("no automated access", "forbid automated access, redistribution and derivative works"),
            ("by hand", "a person saves them by hand"), ("how to file", "chatlmp miso import --files"),
            ("no published comparison", "never publish a comparison of MISO's prices"),
            ("no raw", "Never paste raw MISO files"), ("inferred here", "E2's commitment")]
# What holds for every market: (what, in this package's words, in the markets plug-in's words). A generic op's help is
# that plug-in's, so it must say it there, once; a miso.* op and the guide say it themselves.
ALL_MARKETS = [("masked identity", "never attributed to a unit or a location", "never attributed to units"),
               ("network", "reconstructed from OpenStreetMap", "reconstructed from OpenStreetMap"),
               ("ceii", "CEII and must never be requested", "CEII and must never be requested"),
               ("inferred provenance", "provenance.inferred", "provenance.inferred")]
REQUIRED = [*MISO_OWN, *((what, ours) for what, ours, _ in ALL_MARKETS)]
# The statement a generic op's help must lead with: what its numbers depend on most.
LEAD = {"markets list": "LMP = MEC + MLC + MCC at every node", "markets guide": "forbid automated access",
        "markets decompose": "LMP = MEC + MLC + MCC at every node", "markets constraints": "RDT duals sit inside every node's MCC",
        "markets losses": "LMP = MEC + MLC + MCC at every node", "markets sf": "RDT duals sit inside every node's MCC",
        "markets nodes": "load-weighted reference bus", "markets backcast": "Never score an ex-ante back-cast against ex-post prices",
        "markets params": "2025-09-30"}


def flat(text: str) -> str:
    return " ".join(text.split())


def text_of_help(words: str) -> str:
    rec = cli(*words.split(), "--help")
    assert rec["code"] == 0, rec["stderr"]
    return rec["stdout"]


@pytest.fixture(scope="module")
def helps() -> dict[str, str]:
    return {w: text_of_help(w) for w in OPS}


@pytest.mark.parametrize("what,phrase", REQUIRED)
def test_the_guide_states_it(what, phrase):
    assert phrase in GUIDE.read_text(), f"docs/guide/miso.md must say {phrase!r} ({what})"


@pytest.mark.parametrize("op", MISO_OPS)
@pytest.mark.parametrize("what,phrase", REQUIRED)
def test_a_miso_op_help_states_it(helps, op, what, phrase):
    assert phrase in helps[op], f"`chatlmp {op} --help` must say {phrase!r} ({what})"


@pytest.mark.parametrize("op", GENERIC_OPS)
@pytest.mark.parametrize("what,theirs", [(what, theirs) for what, _, theirs in ALL_MARKETS])
def test_a_generic_op_help_states_the_all_row(helps, op, what, theirs):
    assert theirs in flat(helps[op]), f"`chatlmp {op} --help` must say {theirs!r} ({what})"


@pytest.mark.parametrize("op", GENERIC_OPS)
def test_a_generic_op_help_leads_with_what_bears_on_it_and_points_at_the_guide(helps, op):
    text = flat(helps[op])
    assert LEAD[op] in text, f"`chatlmp {op} --help` must lead with {LEAD[op]!r}"
    assert "markets guide --market miso" in text, op


@pytest.mark.parametrize("op", GENERIC_OPS)
def test_a_generic_op_help_has_its_miso_command(helps, op):
    assert re.search(rf"for miso: chatlmp {op}\b[^\n]*--market miso", helps[op]), f"`chatlmp {op} --help`: no --market miso next step"


@pytest.fixture(scope="module")
def guide_notes(world) -> dict[str, list[str]]:
    return document(cli("markets", "guide", "--market", "miso"))["market"]["notes"]


@pytest.mark.parametrize("op", GENERIC_OPS)
@pytest.mark.parametrize("what,phrase", MISO_OWN)
def test_the_market_guide_gives_every_statement_for_each_op(guide_notes, op, what, phrase):
    assert phrase in " ".join(guide_notes[op.replace(" ", ".")]), f"markets guide --market miso, {op}: must say {phrase!r} ({what})"


@pytest.fixture(scope="module")
def results(world) -> dict[str, dict]:
    return {n: document(cli(*n.split("."), *args)) for n, args in GENERIC.items()}


@pytest.mark.parametrize("op", GENERIC_OPS)
@pytest.mark.parametrize("what,phrase", MISO_OWN)
def test_a_generic_op_result_carries_every_statement(results, op, what, phrase):
    assert phrase in " ".join(results[op.replace(" ", ".")]["market_notes"]), f"{op}'s result must say {phrase!r} ({what})"


@pytest.mark.parametrize("op", GENERIC_OPS)
def test_a_generic_op_help_says_the_all_row_once(helps, op):
    """MISO's block sits on top of the markets plug-in's statements and does not repeat them."""
    for word in ("CEII", "OpenStreetMap"):
        assert helps[op].count(word) == 1, f"`chatlmp {op} --help` says {word!r} {helps[op].count(word)} times"
    assert "never attributed to a unit or a location" not in helps[op], op


def test_help_stands_alone_outside_the_repository(helps):
    """Agents read help from outside the repository: it points at no repository file, and has its own runnable example."""
    for op, text in helps.items():
        assert "docs/guide" not in text and "AGENTS.md" not in text, f"{op}: a pointer an installed agent cannot follow"
        assert re.search(rf"^\s+chatlmp {op}\b", text, re.M), f"{op}: no inline example"


def test_help_says_how_to_name_an_hour(helps):
    """`--interval` counts from 0, and an agent asked for the wrong hour when nothing said so."""
    assert "--interval counts from 0" in flat(helps["markets decompose"])


def test_a_marked_archive_is_marked_through_the_engine_and_the_tables_stay_real(tmp_path):
    from chatlmp_markets.data import SYNTHETIC_FILE
    from chatlmp_miso.backcast.data import MisoData

    data = MisoData(root=tmp_path)
    before = data.notes("markets.decompose")
    assert data.synthetic_mark("prices") is None
    (tmp_path / SYNTHETIC_FILE).write_text("invented\n")
    assert data.synthetic_mark("prices") == "invented"
    assert data.synthetic_mark("params") is None, "parameters are cited documents, not the archive"
    assert data.notes("markets.decompose") == before, "the engine's mark says it, not this package's statements"


TABLES_ONLY = {"markets.params", "markets.guide"}  # their contents are real, cited documents
ROWS = {"miso.rdt": "binding", "miso.elmp-effect": "intervals"}


@pytest.mark.parametrize("op", sorted(set(FULL) - TABLES_ONLY))
def test_every_op_that_reads_the_archive_says_in_its_provenance_that_it_is_invented(world, op):
    doc = document(cli(*op.split("."), *FULL[op]))
    assert list(doc)[2] == "synthetic" and "invented" in doc["synthetic"], (op, list(doc)[:5])
    prov = doc["provenance"]
    assert prov["synthetic"] is True and prov["basis"] == "synthetic" and "invented" in prov["synthetic_reason"], (op, prov)


@pytest.mark.parametrize("op", sorted(TABLES_ONLY))
def test_real_tables_are_not_marked_on_the_synthetic_world(world, op):
    """MISO's agent test: a caveat attached to real parameters is wrong too."""
    doc = document(cli(*op.split("."), *FULL[op]))
    assert "synthetic" not in doc and doc["provenance"]["synthetic"] is False and doc["provenance"]["basis"] != "synthetic", op


@pytest.mark.parametrize("op", sorted(ROWS))
def test_a_miso_op_leads_with_notes_and_issues_on_the_bytes_printed(world, op):
    """The engine's field-order test covers its own ops. An agent that cuts a long result with `head -c` must still see these."""
    from chatlmp_markets.commands.common import READ_FIRST

    rec = cli(*op.split("."), *FULL[op])
    doc = document(rec)
    lead = [k for k in READ_FIRST if k in doc]
    assert "notes" in lead and list(doc)[:2 + len(lead)] == ["command", "schema_version", *lead], (op, list(doc)[:8])
    assert all(rec["stdout"].index(f'"{k}": ') < rec["stdout"].index(f'"{ROWS[op]}": ') for k in lead), op


@pytest.mark.parametrize("op", sorted(ROWS))
def test_a_stored_miso_result_keeps_the_order(world, op):
    from chatlmp_markets.commands.common import READ_FIRST

    job = document(cli(*op.split("."), *FULL[op], "--detach"))["job"]
    job = job["id"] if isinstance(job, dict) else job
    assert document(cli("jobs", "wait", job, "--timeout-s", "120"))["state"] == "done"
    doc = document(cli("jobs", "results", job))
    lead = [k for k in READ_FIRST if k in doc]
    assert "notes" in lead and list(doc)[:2 + len(lead)] == ["command", "schema_version", *lead], (op, list(doc)[:8])


def test_a_new_mark_is_a_new_run_and_an_unmarked_copy_says_nothing(world, tmp_path):
    from chatlmp_markets.data import SYNTHETIC_FILE

    import miso_synth as S

    copy = tmp_path / "archive"
    shutil.copytree(WORLD / "archive", copy)
    (copy / SYNTHETIC_FILE).unlink()
    # the copy stands for real downloads: its files lose the invented-data mark too, which an archive not marked
    # invented refuses (tests/test_invented_files.py); the reports this op reads are CSV
    mark = S.MARK.encode()
    for f in copy.rglob("*.csv"):
        f.write_bytes(f.read_bytes().replace(b"," + mark, b"").replace(b" (" + mark + b")", b""))
    args = ("miso", "rdt", *FULL["miso.rdt"])
    marked, plain = document(cli(*args)), document(cli(*args, env=world_env(CHATLMP_MISO_ARCHIVE=str(copy))))
    assert "synthetic" not in plain and plain["provenance"]["synthetic"] is False and plain["provenance"]["basis"] != "synthetic"
    assert marked["provenance"]["run"] != plain["provenance"]["run"]


def test_the_guide_says_how_to_install_miso(world):
    """The core alone has no `markets` command: MISO's guide (what `chatlmp markets guide --market miso` prints) names the
    set of packages and the one command that installs them, and where the files are read from."""
    text = GUIDE.read_text()
    part = text[text.index("## Installing"):]
    part = part[:part.index("\n## ", 4)]
    for name in ("`chatlmp`", "`chatlmp-markets`", "`chatlmp-miso`", "uv tool install --from",
                 "--with <checkout>/markets/miso", "chatlmp markets list --market miso", "CHATLMP_MISO_ARCHIVE"):
        assert name in part, name
    printed = document(cli("markets", "guide", "--market", "miso"))["guide"]  # the package's own guide, as printed
    assert "--with <checkout>/markets/miso" in printed


def test_the_guide_states_the_terms_and_the_manual_path():
    """MISO's terms forbid automated access and derivative works: the guide says the package never downloads anything,
    that a person saves the files by hand and files them with `chatlmp miso import`, and that MISO's prices cannot be
    used for a published comparison."""
    text = " ".join(GUIDE.read_text().split())
    for phrase in ("MISO's website terms forbid automated access", "this package never downloads anything",
                   "You save the reports yourself, by hand, from MISO's public site",
                   "chatlmp miso import --files ~/Downloads/miso",
                   "MISO prices cannot be used for a published price comparison"):
        assert phrase in text, phrase


def test_the_guide_says_no_rung_has_run_on_a_real_day():
    """For MISO no rung has run on a real day in the tests (nothing is filed: the recorded-day test skips) and E0 is the
    consistency of published files. The guide's ladder says so, and says what E0's 'verified' label means, so neither
    reads as a real-day result."""
    text = " ".join(GUIDE.read_text().split())
    assert "No rung has been run on a real MISO day" in text
    assert 'E0\'s "verified" label means' in text and "never that a model reproduces MISO's prices" in text
    import test_ladder_recorded

    assert "pytest.skip(reason)" in Path(test_ladder_recorded.__file__).read_text()  # the test the statement names


def test_a_wheel_carries_the_guide():
    """A checkout finds it at the repository's root; a wheel only because of this line."""
    built = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["hatch"]["build"]["targets"]["wheel"]
    assert built["force-include"]["docs/guide/miso.md"] == "chatlmp_miso/docs/guide/miso.md"
    assert (ROOT / "docs/guide/miso.md").is_file()


def test_the_guide_has_inline_examples_of_every_op():
    text = GUIDE.read_text()
    for op in ("chatlmp miso rdt --day", "chatlmp miso elmp-effect --day", "chatlmp markets backcast --market miso",
               "chatlmp markets decompose --market miso"):
        assert op in text, op


def test_the_examples_in_the_guide_parse_as_real_commands():
    code = r"""
import json, sys
from chatlmp.agent.cli import _rewrite, build_parser
parser = build_parser()
out = []
for line in json.loads(sys.argv[1]):
    words = line.split("#", 1)[0].split()
    parser.parse_args(_rewrite(words[1:]))
    out.append(words[1])
print(json.dumps(out))
"""
    lines = [x.strip() for x in GUIDE.read_text().splitlines() if x.strip().startswith("chatlmp ")]
    p = subprocess.run([sys.executable, "-c", code, json.dumps(lines)], capture_output=True, text=True, env=world_env(),
                       timeout=120)
    assert p.returncode == 0, p.stderr[-2000:]
    assert len(json.loads(p.stdout.strip().splitlines()[-1])) >= 8


def test_the_agents_file_and_the_recipe_point_at_the_ops():
    agents = AGENTS.read_text()
    assert "miso.rdt" in agents and "docs/guide/miso.md" in agents and "frontend-ext" in agents
    recipe = RECIPE.read_text()
    assert "chatlmp miso rdt" in recipe and "chatlmp miso elmp-effect" in recipe and "chatlmp miso import" in recipe


# ---- the benchmark tasks -------------------------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def bench():
    return core_suites.load("agent_bench")


def test_the_bench_file_loads_with_the_cores_loader(bench):
    doc = bench.load_tasks(ROOT / "bench" / "tasks-miso.yaml")
    assert 2 <= len(doc["tasks"]) <= 4
    assert {t["tier"] for t in doc["tasks"]} <= {"basic", "workflow", "recovery"}


def test_the_documentation_tasks_load_with_the_cores_loader(bench):
    doc = bench.load_tasks(ROOT / "bench" / "tasks-miso-docs.yaml")
    assert [t["id"] for t in doc["tasks"]] == ["M5", "M6", "M7"]


@pytest.mark.parametrize("name", ["tasks-miso.yaml", "tasks-miso-docs.yaml"])
def test_every_truth_step_answers_on_the_world(world, bench, name):
    """The harness's own `resolve` finds every expected value in a truth step's real output."""
    doc = yaml.safe_load((ROOT / "bench" / name).read_text())
    env = world_env()
    for task in doc["tasks"]:
        outputs = {}
        for step in task["truth"]:
            p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *step["argv"]], capture_output=True, text=True,
                               env=env, timeout=300, stdin=subprocess.DEVNULL)
            assert p.returncode == 0, (task["id"], step, p.stdout[-1500:], p.stderr[-1000:])
            outputs[step["name"]] = json.loads(p.stdout)
        for key, spec in task["expect"].items():
            value = bench.resolve(outputs, spec["path"]) if "path" in spec else spec["value"]
            assert value is not None, (task["id"], key)


def test_the_seed_script_files_the_world_under_a_data_directory(tmp_path):
    env = world_env()
    p = subprocess.run([sys.executable, str(ROOT / "bench" / "seed.py"), str(tmp_path)], capture_output=True, text=True,
                       env=env, timeout=300)
    assert p.returncode == 0, p.stderr[-2000:]
    assert any((tmp_path / "miso" / "archive" / "da_exante_lmp").iterdir())
