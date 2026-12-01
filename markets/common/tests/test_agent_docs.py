"""What an agent must be told (every markets.* op's notes) is stated where an agent will actually see it: in the guide
`chatlmp markets guide` prints, in `AGENTS.md`, and in the `--help` of every op it is relevant to. Each module of the
package that exists has documentation an agent can find; help never leaves a bare file pointer."""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

import conftest as C

ROOT = Path(__file__).resolve().parents[1]
GUIDE = (ROOT / "docs/guide/markets.md").read_text()
AGENTS = (ROOT / "AGENTS.md").read_text()
PLUGINS = "chatlmp_markets.plugin,fx_mkt_full,fx_mkt_bare"
# each item of the "all" row: (name, words that must all appear, ignoring case)
ALL_ROW = [("components and signs", ["components", "signs"]), ("the reference", ["reference"]),
           ("the time base", ["time base", "utc interval end"]), ("the offer-disclosure lag", ["offer-disclosure lag"]),
           ("masked offers", ["masked offers", "never attributed to units"]), ("terms code", ["terms code"]),
           ("reconstructed network", ["openstreetmap", "ceii", "must never be requested"]),
           ("inferred inputs", ["provenance.inferred", "provenance.basis"])]
NOTE = {"components and signs": "signs", "the reference": "reference", "the time base": "time",
        "the offer-disclosure lag": "lag", "masked offers": "masked", "terms code": "terms",
        "reconstructed network": "network", "inferred inputs": "inferred"}
LAYOUT = ["plugin.py", "registry.py", "model", "params", "clearing", "losses", "externals", "infer", "backcast", "forecast",
          "timeline", "nodes", "network", "research", "commands"]


def low(text: str) -> str:
    return " ".join(text.lower().split())


def probe(code: str, tmp) -> dict:
    env = C.sandbox_env(CHATLMP_PLUGINS=PLUGINS, FX_MARKETS_ROOT=str(tmp))
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=240, stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stderr[-3000:]
    return json.loads(p.stdout.strip().splitlines()[-1])


@pytest.fixture(scope="module")
def seen(tmp_path_factory) -> dict:
    return probe(r"""
import contextlib, io, json
from chatlmp.agent.cli import main
from chatlmp.agent.ops import registry, run_op
from chatlmp_markets.commands.common import NOTE, MarketOp
out = {"help": {}}
for n in sorted(x for x, o in registry().items() if x.startswith("markets.") and isinstance(o, MarketOp)):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        main([*n.split("."), "--help"])
    out["help"][n] = buf.getvalue()
out["note"] = NOTE
out["guide"] = run_op("markets.guide", {})
out["brief"] = run_op("markets.guide", {"market": "fx_full"})
out["bare"] = run_op("markets.guide", {"market": "fx_bare"})
print(json.dumps(out, default=str))
""", tmp_path_factory.mktemp("fx-docs"))


@pytest.mark.parametrize("name,words", ALL_ROW, ids=[r[0] for r in ALL_ROW])
def test_the_guide_states_it(name, words):
    assert all(w in low(GUIDE) for w in words), name


@pytest.mark.parametrize("name,words", ALL_ROW, ids=[r[0] for r in ALL_ROW])
def test_the_guide_op_prints_it(seen, name, words):
    assert all(w in low(seen["guide"]["text"]) for w in words), name


@pytest.mark.parametrize("name,words", ALL_ROW, ids=[r[0] for r in ALL_ROW])
def test_agents_md_states_it(name, words):
    assert all(w in low(AGENTS) for w in words), name


@pytest.mark.parametrize("name,words", ALL_ROW, ids=[r[0] for r in ALL_ROW])
def test_the_help_text_itself_says_it(seen, name, words):
    assert all(w in low(seen["note"][NOTE[name]]) for w in words), (name, seen["note"][NOTE[name]])


def test_every_ops_help_states_every_item(seen):
    assert len(seen["help"]) == 10
    for op, text in seen["help"].items():
        for name, words in ALL_ROW:
            assert low(seen["note"][NOTE[name]]) in low(text), (op, name)


def test_the_market_brief_gives_the_markets_own_values(seen):
    m = seen["brief"]["market"]
    assert [c["id"] for c in m["components"]] == ["energy", "loss", "congestion"] and m["components"][0]["sign"]
    assert m["references"][0]["day_ahead"]["kind"] and m["references"][0]["real_time"]["kind"]
    assert m["time_base"]["canonical"] == "UTC interval ends"
    assert m["terms"] and all(isinstance(t, str) and t for t in m["terms"])  # the package's MarketData.terms("data")
    assert "must never be requested" in m["network"] and "never attributed to units" in m["masked"]


def test_a_market_that_states_no_lag_says_so_rather_than_guessing(seen):
    d = seen["brief"]["market"]["offer_disclosure"]
    assert d["lag"] is None and "do not assume" in d["note"]
    assert "note" in seen["bare"]["market"]["terms"]  # no terms codes stated: said, not invented


def test_the_guide_covers_every_section_the_brief_asks_for():
    for section in ("How a market plugs in", "exactness ladder", "Refusals", "Masked-offer limits", "Provenance and inference",
                    "Reconstructed networks", "Terms codes", "Hardening"):
        assert section.lower() in GUIDE.lower(), section
    for rung in ("E0", "E1", "E2", "E3"):
        assert f"**{rung}**" in GUIDE, rung


def test_the_wheel_carries_the_guide():
    py = (ROOT / "pyproject.toml").read_text()
    assert '"docs/guide/markets.md" = "chatlmp_markets/docs/guide/markets.md"' in py


@pytest.mark.parametrize("name", [n for n in LAYOUT if (ROOT / "src/chatlmp_markets" / n).exists()])
def test_each_module_of_the_layout_has_documentation_an_agent_can_find(name):
    p = ROOT / "src/chatlmp_markets" / name
    source = p if p.is_file() else p / "__init__.py"
    head = source.read_text().lstrip()
    assert head.startswith('"""') and len(head.split('"""')[1].strip()) > 20, f"{name}: no module docstring"
    assert f"`{name}" in GUIDE, f"{name}: not in the guide's module table"


def test_the_guide_says_no_downloader_ships_and_where_your_own_files_go():
    own = GUIDE.split("## Your own files", 1)[1].split("\n## ", 1)[0]
    assert "No automated downloader" in own
    # each market's import command, its folder variable and its default folder (outside the release asset)
    for m, var in (("pjm", "ARCHIVE"), ("miso", "ARCHIVE"), ("spp", "FILES"), ("nyiso", "ARCHIVE"),
                   ("caiso", "FILES"), ("ieso", "FILES")):
        assert f"chatlmp {m} import --files" in own and f"CHATLMP_{m.upper()}_{var}" in own, m
        assert f"<data>/{m}/" in own, m


POINTER = re.compile(r"(?<![\w.-])(?:docs|examples)/[\w./-]+|[\w-]+\.md\b")


def test_no_refusal_or_note_is_a_bare_file_pointer():
    """Agents read these from outside the repository: a file pointer needs a command or inline example beside it."""
    for f in (ROOT / "src/chatlmp_markets/commands").glob("*.py"):
        for m in re.finditer(r'(?:AgentError|refuse)\((?:[^()]|\([^()]*\))*\)', f.read_text()):
            text = m.group(0)
            hit = POINTER.search(text)
            assert not hit or "chatlmp " in text or "e.g." in text, (f.name, text[:200])


# What no file may name (a home folder, a local URL, an address, the private word list kept outside the repository) is
# checked over every file of the package, these included, by tests/test_guards_boundaries.py.


# ---- the benchmark tasks -----------------------------------------------------------------------------------------------
TASKS = yaml.safe_load((ROOT / "bench/tasks-markets.yaml").read_text())


def test_the_benchmark_file_follows_the_cores_format():
    assert 2 <= len(TASKS["tasks"]) <= 4 and TASKS["version"] == 1 and TASKS["system"]
    from chatlmp_markets import testing as kit

    bench = kit.core_clone(ROOT) / "scripts" / "agent_bench.py"
    tiers = re.search(r"TIERS\s*=\s*(.+)", bench.read_text()).group(1)
    for t in TASKS["tasks"]:
        assert t["tier"] in tiers and t["id"].startswith("MK") and t["prompt"] and t["answer"] and t["truth"] and t["expect"]
        assert "{" not in t["prompt"] or t.get("setup"), t["id"]


@pytest.fixture(scope="module")
def bench_steps(tmp_path_factory) -> dict:
    """Each truth step run as the harness runs it: a CLI process, its JSON document."""
    root = tmp_path_factory.mktemp("fx-bench")
    env = C.sandbox_env(CHATLMP_PLUGINS=PLUGINS, FX_MARKETS_ROOT=str(root))
    out = {}
    for t in TASKS["tasks"]:
        for s in t["truth"]:
            p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *s["argv"]], capture_output=True, text=True, env=env,
                               timeout=240, stdin=subprocess.DEVNULL)
            out[(t["id"], s["name"])] = json.loads(p.stdout.strip().splitlines()[-1])
    return out


@pytest.mark.parametrize("task", TASKS["tasks"], ids=[t["id"] for t in TASKS["tasks"]])
def test_each_benchmark_answer_resolves_in_the_tools_own_output(task, bench_steps):
    def resolve(doc, path):
        path, _, reducer = path.partition("|")
        v = doc
        for s in path.split("."):
            v = v[int(s)] if isinstance(v, list) else v[s]
        return len(v) if reducer == "len" else v

    steps = {s["name"]: bench_steps[(task["id"], s["name"])] for s in task["truth"]}
    for key, spec in task["expect"].items():
        got = resolve(steps, spec["path"])
        assert got is not None, (task["id"], key)
