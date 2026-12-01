"""What an agent reads about NYISO: each of NYISO's own statements is in the guide, in each `nyiso.*` op's `--help` (agents read help from outside the repository) and in what the ops return; the
statements every market shares reach an agent through `markets.*` help and `markets guide --market nyiso`, and are not
copied here; a file pointer always carries an inline example beside it, the skill recipe exists and the benchmark tasks
are well formed against the synthetic archive.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from conftest import PLUGINS, sandbox_env

from chatlmp_nyiso.commands import facts
from fixtures import agent_world as A

ROOT = Path(__file__).resolve().parents[1]
GUIDE = ROOT / "docs" / "guide" / "nyiso.md"
RECIPE = ROOT / "docs" / "skill-recipe.md"
OPS = ("nyiso.proxy", "nyiso.cts")

# NYISO's own (the fact, what must be said): each regex must match the guide and each op's help and `conventions`
STATEMENTS = {
    "components and their signs": [r"reference-bus energy", r"marginal loss", r"congestion component", r"[-−]γC",
                                    r"Constraint Cost.*[-−]μ", r"posted congestion"],
    "losses are priced": [r"[Ll]osses are priced", r"ERCOT lambda", r"stripping the loss"],
    "the reference": [r"Marcy is the reference", r"MST 2\.18", r"NYISO_LBMP_REFERENCE"],
    "zone weights": [r"load-weighted", r"zone weights are unpublished", r"marked inferred"],
    "time base": [r"Eastern prevailing time", r"EPT", r"UTC", r"repeated"],
    "irregular real-time intervals": [r"RT intervals can be irregular", r"by\s+seconds"],
    "RTC is advisory except at proxies": [r"RTC prices are advisory except at proxy buses"],
    "offer disclosure lag": [r"four months", r"M\+4", r"masked", r"generator, sink and bidder IDs"],
    "terms": [r"Legal Notice", r"redistribution is unsettled", r"download NYISO's public files yourself",
              r"no NYISO file is committed, bundled or republished"],
    "NYISO's CEII and its weakest network data": [r"CEII", r"Gold Book Table VI-1", r"TCC model", r"power-flow cases", r"NYC and\s+Long Island"],
    "the network gap": [r"Gold Book 2026 \(Table VI-2\)", r"not matched \(N1, N2, S1, S2 and S3 fail",
                        r"138 kV", r"underground",
                        r"Phase shifters are not modelled", r"AC does not converge", r"neither matched nor verified"],
    "inferred inputs and provenance": [r"[Ii]nferred inputs", r"confidence", r"open:", r"provenance"],
    "uncertainty reserve start": [r"9/16/2026", r"version every back-cast by date"],
    "files you download": [r"fetches nothing", r"mis\.nyiso\.com/public", r"oasis-postings\.prod\.nysdi\.com",
                           r"chatlmp nyiso import --files"],
    # Added after real agents ran the tasks (bench/tasks-nyiso-probes.yaml): each was a gap that cost calls or a wrong route.
    "external zones by their area names": [r"PJM, NPX, O H, H Q", r"PJM, ISONE, IESO, HQ"],
    "a named hour's constraint": [r"per day", r"Σ SF·μ", r"derived, not posted", r"ends 14:00 UTC"],
    "who set a price": [r"[Nn]o op names a marginal unit", r"not knowable from public data"],
}

# What every market shares, as every markets.* op prints it with this market's plug-in loaded.
SHARED = {
    "signs": [r"canonical frame", r"μ ≥ 0"],
    "reference": [r"against the area's reference"],
    "time": [r"canonical UTC interval end"],
    "lag": [r"Offer-disclosure lag", r"markets guide --market"],
    "masked": [r"[Mm]asked offers are never attributed to units"],
    "terms": [r"provenance\.terms"],
    "network": [r"reconstructed from OpenStreetMap", r"CEII and must never be requested"],
    "inferred": [r"provenance\.inferred", r"provenance\.basis"],
}
MARKETS_OPS = 10  # the shared layer's markets.* ops that read a market's data: every markets.* op but RELEASE_OPS
# The shared layer's release and verification commands: they read no market's data, so they carry no market statement.
RELEASE_OPS = {"markets.build", "markets.fetch", "markets.verify"}


def squeezed(text: str) -> str:
    return re.sub(r"\s+", " ", text)


@pytest.fixture(scope="module")
def helps(tmp_path_factory) -> dict[str, str]:
    d = tmp_path_factory.mktemp("help")
    env = sandbox_env(CHATLMP_PLUGINS=PLUGINS, CHATLMP_DATA=str(d / "data"), CHATLMP_AGENT_DATA=str(d / "agent"))
    out = {}
    for op in OPS:
        p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *op.split("."), "--help"], capture_output=True,
                           text=True, env=env, timeout=120, stdin=subprocess.DEVNULL)
        assert p.returncode == 0, p.stderr[-2000:]
        out[op] = p.stdout
    return out


@pytest.fixture(scope="module")
def shared(tmp_path_factory) -> dict:
    """Every `markets.*` op's help and the shared package's sentences, from one process with NYISO's plug-in loaded."""
    d = tmp_path_factory.mktemp("shared")
    env = sandbox_env(CHATLMP_PLUGINS=PLUGINS, CHATLMP_DATA=str(d / "data"), CHATLMP_AGENT_DATA=str(d / "agent"))
    code = """
import contextlib, io, json
from chatlmp.agent.cli import main
from chatlmp.agent.ops import registry
from chatlmp_markets.commands.common import NOTE
helps = {}
for name in sorted(n for n in registry() if n.startswith("markets.")):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        main([*name.split("."), "--help"])
    helps[name] = buf.getvalue()
print(json.dumps({"helps": helps, "notes": NOTE}))
"""
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=180, stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stderr[-2000:]
    return json.loads(p.stdout.strip().splitlines()[-1])


@pytest.mark.parametrize("fact", sorted(SHARED))
def test_every_markets_op_says_what_every_market_shares(shared, fact):
    data_ops = {op: text for op, text in shared["helps"].items() if op not in RELEASE_OPS}
    assert len(data_ops) == MARKETS_OPS, sorted(data_ops)
    for op, text in data_ops.items():
        for pattern in SHARED[fact]:
            assert re.search(pattern, squeezed(text)), f"{op} --help, {fact}: {pattern} is missing"


def test_nothing_shared_is_copied_here(shared, helps):
    """NYISO's help adds to the shared statements: it points at them and repeats none."""
    ours = [squeezed(text) for text in helps.values()] + [squeezed(" ".join(facts.conventions().values())),
                                                         squeezed(GUIDE.read_text())]
    for note in shared["notes"].values():
        assert all(squeezed(note) not in text for text in ours), note


@pytest.mark.parametrize("op", OPS)
def test_each_op_points_at_what_every_market_shares(helps, op):
    text = squeezed(helps[op])
    assert squeezed(facts.SHARED_POINTER) in text and "chatlmp markets guide --market nyiso" in text


def test_the_guide_points_at_what_every_market_shares():
    assert "chatlmp markets guide --market nyiso" in squeezed(GUIDE.read_text())


def test_the_markets_guide_gives_nyisos_brief(tmp_path):
    env = sandbox_env(CHATLMP_PLUGINS=PLUGINS, CHATLMP_DATA=str(tmp_path / "data"), CHATLMP_AGENT_DATA=str(tmp_path / "agent"))
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", "markets", "guide", "--market", "nyiso"], capture_output=True,
                       text=True, env=env, timeout=120, stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stdout[-2000:] + p.stderr[-2000:]
    brief = json.loads(p.stdout)["market"]
    disclosure = brief["offer_disclosure"]
    assert "M+4" in disclosure["lag"] and disclosure["masked"] is True and "3 months" in disclosure["note"], disclosure
    assert brief["time_base"]["source_base"] == "EPT"
    assert next(a for a in brief["references"] if a["area"] == "NYCA")["day_ahead"]["bus"] == "NYISO_LBMP_REFERENCE"
    assert next(c for c in brief["components"] if c["id"] == "congestion")["sign"]["damlbmp_gen"] == -1


@pytest.mark.parametrize("fact", sorted(STATEMENTS))
def test_guide_states(fact):
    text = squeezed(GUIDE.read_text())
    for pattern in STATEMENTS[fact]:
        assert re.search(pattern, text), f"{fact}: {pattern} not in the guide"


@pytest.mark.parametrize("op", OPS)
@pytest.mark.parametrize("fact", sorted(STATEMENTS))
def test_each_op_help_states(helps, op, fact):
    text = squeezed(helps[op])
    for pattern in STATEMENTS[fact]:
        assert re.search(pattern, text), f"{op} --help, {fact}: {pattern} is missing"


def test_each_generic_op_says_what_it_should_for_nyiso():
    for op, keys in facts.OP_FACTS.items():
        assert keys, op
        assert facts.op_notes(op) and all(facts.op_notes(op)), op
    every = {*facts.conventions(), "sources"}
    assert not {k for keys in facts.OP_FACTS.values() for k in keys} - every
    assert not set(facts.OP_NEXT) - set(facts.OP_FACTS), "a next step belongs to an op this market speaks about"


def test_the_proxy_help_says_what_its_result_holds_and_how_area_differs_from_zone(helps):
    text = squeezed(helps["nyiso.proxy"])
    for needle in ("`posted_congestion`", "`max_abs`", "`ok`", "NPX is ISONE"):
        assert needle in text, needle


def test_the_cts_help_says_which_side_is_the_sink(helps):
    text = squeezed(helps["nyiso.cts"])
    for needle in ("on an import NYISO's posted real-time LBMP at the proxy bus is the sink", "`scheduled_share`", "`spread`"):
        assert needle in text, needle


def test_the_constraints_op_says_how_to_read_a_named_hour():
    """The per-day op is where an agent asks about one hour: its next steps and its first note must carry the recipe."""
    assert facts.OP_FACTS["markets.constraints"][0] == "hour"
    assert any("--interval" in line and "Σ SF·μ" in line for line in facts.OP_NEXT["markets.constraints"])


@pytest.mark.parametrize("op", ["markets.decompose", "markets.constraints"])
def test_the_ops_an_agent_asks_who_set_a_price_refuse_the_attribution(op):
    assert "who_set" in facts.OP_FACTS[op]


def test_the_first_statement_of_each_op_fits_in_its_help():
    from chatlmp_markets.commands.common import HELP_BUDGET

    assert all(len(facts.op_notes(op)[0]) <= HELP_BUDGET for op in facts.OP_FACTS)


def test_conventions_are_complete():
    text = squeezed(" ".join(facts.conventions().values()))
    for fact, patterns in STATEMENTS.items():
        for pattern in patterns:
            assert re.search(pattern, text), f"conventions, {fact}: {pattern}"


def test_agents_md_points_at_the_facts_and_the_guide():
    text = (ROOT / "AGENTS.md").read_text()
    assert "commands/facts.py" in text and "docs/guide/nyiso.md" in text and "nyiso.proxy" in text


def test_every_file_pointer_has_an_inline_example_beside_it(helps):
    """Agents read help from outside the repository: a pointer to a file comes with a command that needs no file."""
    pointers = re.compile(r"(docs/|AGENTS\.md|examples/)")
    for op, text in helps.items():
        for line in text.splitlines():
            if pointers.search(line):
                assert re.search(r"`chatlmp [a-z]+ [a-z]+", line), f"{op} help points at a file with no example beside it: {line}"
    from chatlmp_nyiso.commands import nyiso as N

    assert "`chatlmp nyiso import --files" in N.ARCHIVE_FIX and "e.g." in N.ARCHIVE_FIX, "the no-archive fix must carry its example"


def test_the_guide_and_recipe_are_packaged_and_public_ready():
    from chatlmp_nyiso.market import MARKET

    assert MARKET.docs == ("docs/guide/nyiso.md",) and GUIDE.is_file()
    assert '"docs/guide/nyiso.md" = "chatlmp_nyiso/docs/guide/nyiso.md"' in (ROOT / "pyproject.toml").read_text()
    for path in (GUIDE, RECIPE, ROOT / "bench" / "tasks-nyiso.yaml", ROOT / "bench" / "tasks-nyiso-probes.yaml"):
        text = path.read_text()
        assert not re.search(r"/(Users|home)/", text), f"{path.name} holds an absolute path"


def test_the_skill_recipe_names_the_first_contact_and_each_refusal():
    text = squeezed(RECIPE.read_text())
    for needle in ("chatlmp nyiso proxy --help", "chatlmp nyiso import", "unavailable", "CEII",
                   "never attribute a masked offer"):
        assert needle in text, needle


# ---- the benchmark tasks ------------------------------------------------------------------------------------------
TASKS = yaml.safe_load((ROOT / "bench" / "tasks-nyiso.yaml").read_text())
PROBES = yaml.safe_load((ROOT / "bench" / "tasks-nyiso-probes.yaml").read_text())
EVERY_TASK = TASKS["tasks"] + PROBES["tasks"]


@pytest.fixture(scope="module")
def bench_env(tmp_path_factory):
    d = tmp_path_factory.mktemp("bench")
    world = A.build(d / "archive")
    return sandbox_env(CHATLMP_PLUGINS=PLUGINS, CHATLMP_NYISO_ARCHIVE=str(world.root), CHATLMP_DATA=str(d / "data"),
                       CHATLMP_AGENT_DATA=str(d / "agent"))


def _resolve(doc, path: str):
    node = doc
    for seg in path.split(".")[1:]:
        node = node[int(seg)] if seg.isdigit() else node[seg]
    return node


def test_two_to_four_tasks_with_ids_prompts_and_answers():
    assert TASKS["version"] == 1 and 2 <= len(TASKS["tasks"]) <= 4
    ids = [t["id"] for t in TASKS["tasks"]]
    assert len(set(ids)) == len(ids)
    for t in TASKS["tasks"]:
        assert t["tier"] and t["title"] and t["prompt"] and t["answer"] and t["truth"] and t["expect"]


def test_the_probes_are_well_formed_and_each_states_its_limits():
    assert PROBES["version"] == 1 and len(PROBES["tasks"]) == 3
    assert len({t["id"] for t in EVERY_TASK}) == len(EVERY_TASK), "an id is used twice across the two files"
    for t in PROBES["tasks"]:
        assert t["tier"] and t["title"] and t["prompt"] and t["answer"] and t["truth"] and t["expect"] and t["limits"]


@pytest.mark.parametrize("task", EVERY_TASK, ids=[t["id"] for t in EVERY_TASK])
def test_each_task_truth_runs_on_the_archive_and_every_expect_resolves(task, bench_env):
    out = {}
    for step in task["truth"]:
        p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *step["argv"]], capture_output=True, text=True,
                           env=bench_env, timeout=300, stdin=subprocess.DEVNULL)
        assert p.returncode == 0, (step, p.stdout[-1500:], p.stderr[-1500:])
        out[step["name"]] = json.loads(p.stdout)
    for key, spec in task["expect"].items():
        path = spec["path"].split("|")[0]
        step = path.split(".")[0]
        value = _resolve(out[step], path)
        assert value is not None, (task["id"], key, path)
        kind = {"bool": bool, "int": int, "str": str}.get(spec.get("type"))
        assert kind is None or isinstance(value, kind), (task["id"], key, value)


def test_the_tasks_read_what_their_prompts_ask(bench_env):
    def run(*argv):
        p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *argv], capture_output=True, text=True,
                           env=bench_env, timeout=300, stdin=subprocess.DEVNULL)
        return json.loads(p.stdout)

    assert run("nyiso", "proxy", "--start", "2026-07-14", "--proxy", "KEYSTONE")["proxies"][0]["key"] == "PJM_GEN_KEYSTONE"
    assert run("nyiso", "proxy", "--start", "2026-07-14", "--process", "rt")["external_zones"][1]["zone"] == "NPX"
