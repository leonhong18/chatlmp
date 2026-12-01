"""The agent-native documentation holds what an agent must be told (what every market states, and SPP's own): each
statement is in the guide (`docs/guide/spp.md`), in every `spp.*` op's help and in `spp areas`' output, and `AGENTS.md`
points at them. The "all" row's market-independent sentences reach the help from the shared notes, so this package states
only SPP's own. The test reads each op's rendered help, the file an agent actually sees. The tests/test_spp_ops.py suite
holds the ops themselves.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from conftest import PLUGINS, SANDBOX, sandbox_env

ROOT = Path(__file__).resolve().parents[1]
GUIDE = (ROOT / "docs" / "guide" / "spp.md").read_text()
AGENTS = (ROOT / "AGENTS.md").read_text()
RECIPE = (ROOT / "docs" / "skill-recipe.md").read_text()
OPS = ["spp.areas", "spp.dc-ties", "spp.curves"]

# (the design's row, what must be stated, one regular expression per statement). Case-insensitive, whitespace-flexible.
STATEMENTS = [
    ("all", "components and signs", r"LMP = MEC \+ MLC \+ MCC.*added as published"),
    ("all", "the loss component is in the price", r"Marginal losses are in the price"),
    ("all", "the reference", r"distributed-load reference per balancing area"),
    ("all", "the time base", r"GMT columns.*CPT columns are for display only"),
    ("all", "the offer-disclosure lag", r"masked offers post 90 days"),
    ("all", "masked offers are never attributed", r"Masked offers are \W*never\W* attributed to (a )?units?"),
    ("all", "the terms code", r"terms code"),
    ("all", "the network is reconstructed; the real model is CEII", r"reconstructed from OpenStreetMap.*CEII.*never be requested"),
    ("all", "which inputs are inferred and how provenance shows it", r"commitment.*load-distribution weights.*Reserve Zone minimums.*provenance\.inferred"),
    ("spp", "two balancing areas, two MECs", r"Two balancing areas, two MECs"),
    ("spp", "never the SPP price without the area", r"Never quote .?\"?the SPP price\"? without the area"),
    ("spp", "RT shadow prices are often the VRL", r"real-time shadow prices are often the \$1,500/MW VRL"),
    ("spp", "the VRL figure is cited", r"54\.2 percent of RT intervals had a breached constraint: SPP MMU, 2025 State of "
                                       r"the Market"),
    ("spp", "VRL prices are not redispatch costs", r"not a redispatch cost"),
    ("spp", "M2M flowgates price at MISO's shadow price", r"Market-to-market flowgates.*MISO's shadow price"),
    ("spp", "use the GMT columns", r"use the GMT columns"),
    ("spp", "commercial use needs SPP's permission", r"commercial use needs SPP's written permission"),
    ("spp", "Markets+ is a different market", r"Markets\+ is a different market"),
    ("spp", "your own files", r"download SPP's files yourself.*spp import.*missing day is a gap in your files"),
    ("spp", "the East-West transfer", r"East-West transfer.*310 MW.*Sidney is out of the market.*DC-tie files"),
    # What agents got wrong or had to guess in the agent-documentation test (bench/tasks-spp-agentdocs.yaml).
    ("spp", "an SPP MEC is not an ERCOT lambda", r"ERCOT's energy component is a system lambda with no loss component"),
    ("all", "invented data is marked", r"provenance\.synthetic.*synthetic. field leads the result.*never present those numbers as real"),
]


def compact(text: str) -> str:
    return re.sub(r"\s+", " ", text)


@pytest.fixture(scope="module")
def help_texts() -> dict:
    code = r"""
import contextlib, io, json
from chatlmp.agent.cli import main
out = {}
for op in ("spp.areas", "spp.dc-ties", "spp.curves"):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        main([*op.split("."), "--help"])
    out[op] = buf.getvalue()
print(json.dumps(out))
"""
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                       env=sandbox_env(CHATLMP_PLUGINS=PLUGINS), timeout=120, stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stderr[-2000:]
    return json.loads(p.stdout.strip().splitlines()[-1])


@pytest.mark.parametrize("row,what,rx", STATEMENTS, ids=[f"{r}:{w[:40]}" for r, w, _ in STATEMENTS])
def test_the_guide_states_it(row, what, rx):
    assert re.search(rx, compact(GUIDE), re.I), f"docs/guide/spp.md does not state: {what}"


@pytest.mark.parametrize("op", OPS)
@pytest.mark.parametrize("row,what,rx", STATEMENTS, ids=[f"{r}:{w[:40]}" for r, w, _ in STATEMENTS])
def test_each_ops_help_states_it(help_texts, op, row, what, rx):
    assert re.search(rx, compact(help_texts[op]), re.I), f"{op} --help does not state: {what}"


@pytest.mark.parametrize("op", OPS)
@pytest.mark.parametrize("key", ["masked", "terms", "network", "inferred", "synthetic"])
def test_each_ops_help_carries_the_shared_note_verbatim(help_texts, op, key):
    from chatlmp_markets.commands.common import NOTE

    assert compact(NOTE[key]) in compact(help_texts[op]), f"{op} --help has lost the shared {key!r} note"


def test_this_package_does_not_restate_the_shared_notes():
    from chatlmp_spp.commands import facts

    text = compact(" ".join(facts.statements()))
    for needle in ("attributed", "CEII", "OpenStreetMap", "provenance.terms"):
        assert needle not in text, f"commands/facts.py restates a shared note ({needle})"


def test_the_guide_says_how_the_constraint_op_counts():
    """An agent had to guess that market-to-market rows are outside `penalty_priced_rows`, and what `total` counts."""
    text = compact(GUIDE)
    assert re.search(r"`m2m_rows`.*not in `penalty_priced_rows`", text), "the guide does not say m2m rows are counted apart"
    assert re.search(r"`binding_rows` counts rows.*`total` counts constraints", text)
    assert "does not mark market-to-market rows" not in text
    assert "does not mark market-to-market rows" not in compact(RECIPE)


def test_the_guide_says_what_the_rungs_show_and_ships_no_measured_figure():
    """A reader took E0's passes for prices reproduced: E0 checks that the published files are consistent and read right,
    the hubs are reported, E1 reports and fails nothing, and no figure measured on SPP's files ships. The guide says what
    each rung shows, and never that SPP's prices are reproduced."""
    text = compact(GUIDE)
    m = re.search(r"\*\*What the rungs show\.\*\*(.*?)(?=\n- |\n## |$)", GUIDE, re.S)
    assert m, "the guide has no 'What the rungs show' statement"
    said = compact(m.group(1))
    assert "No figure measured on SPP's files ships" in said
    assert re.search(r"E0 passes.*consistent.*read right.*not that a model reproduces", said), said
    assert re.search(r"hubs are recomputed.*reported, not used as bars", said) and re.search(r"E1.*report.*`ok` null", said)
    assert "E3 is not built" in said and "in-sample" not in said
    assert not re.search(r"reproduc\w* (SPP's |real |published )?prices(?! is| are not)", text.replace(said, ""))


def test_the_guide_says_how_to_install_spp():
    """Nothing told an agent how to install a market package: the core alone gives no `markets` command, and adding
    packages beside it fails on conflicting core URLs. The guide gives the workspace command, the tool form, why the
    core's URL must match, and how to check."""
    m = re.search(r"\n## Installing\n(.*?)\n## ", GUIDE, re.S)
    assert m, "the guide has no '## Installing' section"
    sec = compact(m.group(1))
    assert "uv sync --package chatlmp-spp" in sec and "chatlmp-markets" in sec
    assert "conflicting URLs for package chatlmp" in sec and "chatlmp markets list --market spp" in sec


def test_the_benchmark_prompts_agree_with_the_guide_on_market_to_market_rows():
    """Task SPP4 asked for rows set by 'a penalty price (the VRL or a market-to-market cap)', while the guide says
    market-to-market rows carry MISO's shadow price, are not in `penalty_priced_rows`, and there is no market-to-market
    cap: an agent following the prompt adds those rows and is graded wrong."""
    prompts = " ".join(t["prompt"] for t in [*TASKS["tasks"], *DOC_TASKS["tasks"]])
    assert "market-to-market cap" not in prompts
    spp4 = next(t for t in TASKS["tasks"] if t["id"] == "SPP4")
    assert re.search(r"market-to-market rows carry MISO's (shadow )?price, not a penalty", spp4["prompt"]), spp4["prompt"]
    assert "no market-to-market cap" in compact(GUIDE) or "there is no market-to-market cap" in compact(GUIDE)


def test_the_constraint_ops_statement_fits_its_help():
    """What an agent needs to read a `markets.constraints` result must be in that op's help, inside the engine's budget."""
    from chatlmp_markets.commands.common import HELP_BUDGET

    from chatlmp_spp.commands import facts

    extra = facts.OP_EXTRA["markets.constraints"][0]
    assert "m2m_rows" in extra and len(extra) + len(facts.FACT["vrl"]) <= HELP_BUDGET
    assert facts.notes_for("markets.constraints")[0] == extra


def test_help_has_inline_examples_and_no_bare_file_pointer(help_texts):
    """Agents read help from outside the repository: an op's help must not send them to a file, only show them commands."""
    for op, text in help_texts.items():
        assert "examples:\n" in text and "chatlmp spp" in text, op
        assert not re.search(r"\b[\w/.-]+\.md\b", text), f"{op} --help points at a file it does not quote"


def test_the_guide_is_named_where_an_agent_lists_the_market():
    from chatlmp_spp.market import DOCS

    assert "docs/guide/spp.md" in DOCS


def test_agents_md_points_at_the_guide_and_facts():
    assert "docs/guide/spp.md" in AGENTS and "commands/facts.py" in AGENTS


def test_the_recipe_says_where_it_lives_and_the_rules():
    flat = " ".join(RECIPE.split())
    assert "market package" in flat and "chatlmp spp import" in flat
    for needle in ("spp areas", "balancing area", "GMT", "CEII", "provenance.inferred", "commercial use"):
        assert needle in RECIPE, needle


# ---- the market page (docs/markets/spp.md) and the doctor link -----------------------------------------------------
PAGE = (ROOT.parents[1] / "docs" / "markets" / "spp.md").read_text()


def test_the_page_takes_its_bars_from_the_verifier():
    """Every check the page lists carries the shared verifier's own name and bar (`schema.CHECKS`, `schema.BARS`), so the
    page cannot promise a weaker bar than the code holds; P1 adds that `markets verify` compares one hour per run."""
    from chatlmp_markets.verify.schema import BARS, CHECKS

    named = dict(re.findall(r"^\| (N\d|G\d|L\d|S\d|P\d) ([^|]*?) \| ", PAGE, re.M))
    rows = dict(re.findall(r"^\| (N\d|G\d|L\d|S\d|P\d) [^|]*\| ([^|]*) \|", PAGE, re.M))
    assert set(rows) == set(CHECKS) and named == CHECKS, (sorted(rows), named)
    for cid, bar in BARS.items():
        assert rows[cid].startswith(bar), (cid, rows[cid], bar)
    assert "one hour" in rows["P1"] and " day" not in rows["P1"]


def test_the_page_states_each_check_as_measured_and_says_what_a_label_means():
    """The page states each check's result as SPP's committed `verification.json` holds it (every figure on it is
    pinned to that file by the core's tests/test_market_pages.py), and no earlier build's column; beside its labels it
    says what "matched" does not mean (the verifier's own sentence), and it gives what the verifier states about
    construction: L1's total passes by construction, S1 does not (only two of its parts hold by construction), and
    N1-N4 do not."""
    from chatlmp_spp.cases import MATCHED_MEANS

    flat = compact(PAGE)
    assert "2026-11-08 build" not in flat and "Fast Facts" not in flat
    assert MATCHED_MEANS in flat
    rows = dict(re.findall(r"^\| ([NGLS]\d) [^|]*\| ([^|]*) \|", PAGE, re.M))
    assert "passes by construction" in rows["L1"] and "can fail" in rows["S1"]
    assert "passes by construction" not in rows["S1"] and "not by construction" in rows["N1"]
    assert not any("by construction" in rows[c] for c in ("N3", "N4", "G1", "L2", "S2", "S3")), rows
    doc = json.loads((ROOT / "verification.json").read_text())
    words = {"pass": "**passes**", "fail": "**fails**", "not_measured": "not measured", "reported": "reported"}
    results = dict(re.findall(r"^\| ([NGLSP]\d) [^|]*\| [^|]*\| ([^|]*) \|", PAGE, re.M))
    assert set(results) == set(doc["checks"])
    for cid, c in doc["checks"].items():
        assert results[cid].strip().startswith(words[c["status"]]), (cid, results[cid], c["status"])


def test_the_page_says_how_to_get_and_measure_the_cases():
    """The release is published: the page names it and its fetch, says the fetched cases' notices carry the packed
    label and the West's none, names the local build with both inputs files and points at data.md for them, gives the
    verify command that works with the verifier's defaults and says where it writes (both as `verify/command.py` has
    them), and says AC does not converge."""
    from chatlmp_markets.verify.reader import verification_path

    flat = compact(PAGE)
    assert "The data release is published as release `2026.12.01`" in flat and "not uploaded" not in flat
    assert "`chatlmp markets fetch spp` downloads the pinned asset" in flat and "fetch spp` refuses" not in flat
    label = json.loads((ROOT / "verification.json").read_text())["labels"]["label"]
    assert f'its label ("{label}")' in flat and "the West cases' notices say no label applies to them" in flat
    assert "--inputs east=" in flat and "--inputs west=" in flat and "[Market data](data.md) names every input" in flat
    assert "stops with an error" not in flat  # the shared West build step is fixed
    assert "\nchatlmp markets verify --market spp\n" in PAGE
    with pytest.MonkeyPatch.context() as mp:
        from chatlmp import config

        mp.setattr(config, "DATA", Path("/data-root"))
        written = verification_path("spp").relative_to("/data-root").as_posix()
    assert f"`<data>/{written}`" in flat, written
    for flag in ("--network-checks", "--core", "--eia860", "--eia861", "--eia930", "--counties"):
        assert flag in flat, flag
    assert "AC does not converge yet" in flat and "AC solve can use" not in flat
    assert "There is no `chatlmp markets import` command yet" in flat
    assert "only ERCOT's places EIA-860 and EIA-930 data" in flat


def test_doctor_links_to_a_section_that_exists_from_the_repository_root():
    from chatlmp_spp.plugin import GUIDE, _needs

    repo = ROOT.parents[1]
    doc = (repo / GUIDE).read_text()
    slugs = {re.sub(r"[^a-z0-9 -]", "", h.lower()).replace(" ", "-") for h in re.findall(r"^#+ (.+)$", doc, re.M)}
    for need in _needs():
        assert need.guide == GUIDE and need.doc in slugs, (need.guide, need.doc)


# ---- the benchmark tasks ------------------------------------------------------------------------------------------
TASKS = yaml.safe_load((ROOT / "bench" / "tasks-spp.yaml").read_text())
DOC_TASKS = yaml.safe_load((ROOT / "bench" / "tasks-spp-agentdocs.yaml").read_text())


def _check_format(tasks):
    assert len({t["id"] for t in tasks}) == len(tasks)
    for t in tasks:
        assert {"id", "tier", "title", "prompt", "answer", "truth", "expect"} <= set(t), t["id"]
        for step in t["truth"]:
            assert {"name", "argv"} == set(step), t["id"]


def test_two_to_four_benchmark_tasks_in_the_cores_format():
    tasks = TASKS["tasks"]
    assert TASKS["version"] == 1 and 2 <= len(tasks) <= 4
    _check_format(tasks)


def test_the_agentdocs_tasks_are_in_the_same_format_with_a_rubric():
    tasks = DOC_TASKS["tasks"]
    assert DOC_TASKS["version"] == 1 and len(tasks) == 3
    _check_format(tasks)
    assert not {t["id"] for t in tasks} & {t["id"] for t in TASKS["tasks"]}
    for t in tasks:
        assert t["rubric"]["must"] and t["rubric"]["must_not"], t["id"]


def _walk(doc, path: str):
    node = doc
    for seg in path.split("."):
        node = node[int(seg)] if seg.isdigit() else node[seg]
    return node


def test_each_benchmark_task_computes_its_truth_on_the_synthetic_world(tmp_path):
    sys.path.insert(0, str(Path(__file__).parent / "hardening"))
    import world

    arch = world.build(SANDBOX / "bench-world")
    env = sandbox_env(CHATLMP_PLUGINS=PLUGINS, CHATLMP_SPP_FILES=str(arch), CHATLMP_DATA=str(tmp_path / "d"))
    for t in [*TASKS["tasks"], *DOC_TASKS["tasks"]]:
        got = {}
        for step in t["truth"]:
            p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *step["argv"]], capture_output=True, text=True,
                               env=env, timeout=120, stdin=subprocess.DEVNULL)
            assert p.returncode == 0, (t["id"], p.stdout[:500], p.stderr[-500:])
            got[step["name"]] = json.loads(p.stdout)
        for key, spec in t["expect"].items():
            step, _, path = spec["path"].partition(".")
            value = _walk(got[step], path)
            if spec.get("type") == "str":
                assert isinstance(value, str) and value, (t["id"], key, value)
            else:
                assert isinstance(value, (int, float)) and not isinstance(value, bool), (t["id"], key, value)
