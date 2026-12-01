"""What the docs and help text say about the product, held to what the code and CI do.

Each test pins one statement a reader acts on (a platform, a count, a figure, a command) to the thing that makes it
true, so the statement fails here when either side moves.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

COMPONENT = "docs"  # tests/components.py
ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "plugins"


def _guide(env: dict, plugins: str) -> str:
    """`chatlmp guide` in a process of its own with these plug-ins (`CHATLMP_PLUGINS`; "" is the core alone)."""
    e = dict(env, CHATLMP_PLUGINS=plugins,
             PYTHONPATH=os.pathsep.join([str(FIXTURES), env.get("PYTHONPATH", "")]).rstrip(os.pathsep))
    r = subprocess.run([sys.executable, "-c", "import sys; from chatlmp.agent.cli import main; sys.exit(main())",
                        "guide", "--format", "json"], env=e, capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stderr[-2000:]
    return json.loads(r.stdout)["text"]


def _flat(text: str) -> str:
    return " ".join(text.split())


def test_the_guide_names_each_plug_ins_commands_and_its_own_guide(env):
    """`chatlmp --help` says start with `chatlmp guide`, and the guide never said that plug-ins add commands, which
    they are, or that a market package has a guide of its own (`markets guide`): cold agents found those only by
    reading the whole command list."""
    text = _flat(_guide(env, "chatlmp_testplugins:GAMMA,chatlmp_testplugins:ALPHA"))
    assert "Gamma market (test)" in text and "`chatlmp gamma guide`" in text, text
    assert "Alpha market (test)" in text and "`alpha`" in text, text  # no guide of its own: its commands' word
    assert "in the groups gamma (`chatlmp commands --group <group>`" in text, text


def test_the_guide_lists_a_plug_in_with_no_commands_of_its_own_and_the_guide_it_names(env):
    """The guide's PLUG-INS section left out a plug-in that registers no commands (a seams package, served by its
    market package's), and pointed no plug-in at a guide it names (`Plugin.guide`): every loaded one is listed now."""
    text = _flat(_guide(env, "chatlmp_testplugins:NOTES,chatlmp_testplugins:QUIET"))
    assert "Quiet seam (test) (quiet) adds no commands of its own (it needs notes)" in text, text
    assert "start with `chatlmp notes pick --interval 0 --id quiet`" in text, text
    assert "Notes market (test) (notes) adds 41 commands: `notes`" in text, text


def test_a_guide_that_is_a_page_is_named_as_a_page_not_a_command(env):
    """A package whose `Plugin.guide` is a page (docs/….md) was printed as `chatlmp docs/….md`, a command that does not
    exist: the guide names it as the page it is now."""
    text = _flat(_guide(env, "chatlmp_testplugins:PAGED"))
    assert "Paged package (test) (paged) adds no commands of its own" in text, text
    assert "start with its guide, docs/paged.md (a page in its package's source repository)" in text, text
    assert "chatlmp docs/paged.md" not in text, text


def test_the_core_alone_says_plug_ins_add_commands(env):
    text = _flat(_guide(env, ""))
    assert "PLUG-INS None installed" in text, text


_TARGET = re.compile(r"--(case|snapshot|input)\b|@")


def _copyable(text: str):
    """Each `chatlmp <words> --flag …` command in a text (a code span, a code line or a hint): one with a flag is
    meant to be copied, a bare `chatlmp opf` names the command."""
    for m in re.finditer(r"(?<![\w/-])chatlmp ([a-z][^`|#\n;()]*)", text):
        cmd = m.group(1).strip()
        if " --" in f" {cmd}" and "--help" not in cmd:
            yield cmd


def _missing_target(cmd: str, targeted: list[str]) -> bool:
    words = next((w for w in targeted if cmd == w or cmd.startswith(w + " ")), None)
    return words is not None and not _TARGET.search(cmd)


def test_every_copyable_network_command_names_its_case():
    """A network command needs --case (or --snapshot): copied as the docs and hints printed them, `chatlmp dc --format
    parquet --out <dir>`, `chatlmp atc --source bus:<bus> --sink system:0` (hosting's next step) and `chatlmp ac
    --full` exit 2, "no case given"."""
    from chatlmp.agent.ops import registry

    ops = registry()
    targeted = sorted({o.name.replace(".", " ") for o in ops.values() if o.targeted}, key=len, reverse=True)
    bad = [f"{o.name} next/examples: {c}" for o in ops.values() for s in o.examples + o.next
           for c in _copyable(s) if _missing_target(c, targeted)]
    pages = [ROOT / "README.md", ROOT / "docs" / "agents.md", *sorted((ROOT / "docs" / "guide").rglob("*.md"))]
    for p in pages:
        for i, line in enumerate(p.read_text().splitlines(), 1):
            bad += [f"{p.relative_to(ROOT)}:{i}: {c}" for c in _copyable(line) if _missing_target(c, targeted)]
    assert not bad, "\n".join(bad)


def _pages() -> list[Path]:
    """Every Markdown page this package publishes: the README, docs/ (its examples link included once), skills/ and
    examples/."""
    found = {p.resolve() for d in ("docs", "skills", "examples") for p in (ROOT / d).rglob("*.md")}
    return [ROOT / "README.md", *sorted(found)]


def test_every_printed_result_carries_the_current_schema_version():
    """docs/guide/concepts/cases.md (and six other guide pages) printed results with `"schema_version": 1`, while every
    result says 2 since results carry case rows and component names."""
    from chatlmp.agent.hashing import SCHEMA_VERSION

    bad = [f"{p.relative_to(ROOT) if p.is_relative_to(ROOT) else p}:{i}: {m.group(0)}" for p in _pages()
           for i, line in enumerate(p.read_text().splitlines(), 1)
           for m in re.finditer(r'"schema_version":\s*(\d+)', line) if int(m.group(1)) != SCHEMA_VERSION]
    assert not bad, f"results print schema_version {SCHEMA_VERSION}:\n" + "\n".join(bad)


def test_no_page_calls_a_sample_case_the_default():
    """docs/guide/concepts/cases.md and the FAQ called `texas2k` "the UI's default", but `cases.default_case()` is a
    plug-in's reconstructed case, if one is built, or nothing: a sample case is never the default."""
    from chatlmp import cases

    samples = [p.id for p in cases.providers() if not getattr(p, "reconstructed", False)]
    assert "texas2k" in samples
    said = re.compile(r"the UI's default|the default case", re.IGNORECASE)

    # an id with a digit is never a word ("Texas2k" in prose is texas2k); an id without one counts only as code
    names = [re.compile(rf"\b{re.escape(s)}\b", re.IGNORECASE) if re.search(r"\d", s) else
             re.compile(rf"`{re.escape(s)}`") for s in samples]

    def subject(line: str, at: int) -> str:  # what the phrase is said of: its table cell or sentence, up to it
        return re.split(r"\||\.\s|;", line[:at])[-1]

    def calls_a_sample_the_default(line: str, at: int) -> bool:
        said_of = subject(line, at)
        return any(n.search(said_of) for n in names) and not re.search(r"\b(?:not|never)\b", said_of)

    bad = [f"{p.relative_to(ROOT) if p.is_relative_to(ROOT) else p}:{i}" for p in _pages()
           for i, line in enumerate(p.read_text().splitlines(), 1) for m in said.finditer(line)
           if calls_a_sample_the_default(line, m.start())]
    assert not bad, "a sample case named as the default:\n" + "\n".join(bad)


def test_the_round_trip_claim_names_the_cases_it_was_tested_on():
    """'a netCDF round trip gives equal frames, bit for bit, on every case' rested on the cases tests/test_pypsa_io.py
    round-trips (IEEE 118 and Texas2k, two RAW uploads, an edited session; a plug-in's cases in its own suite),
    and that file itself says a foreign or CSV import cannot be checked bit for bit."""
    for page in ("why-not-plain-pypsa.md", "import.md"):
        text = " ".join((ROOT / "docs" / page).read_text().split())
        for claim in re.findall(r"round trip gives equal frames, bit for bit,[^|.]*", text):
            assert "on every case" not in claim or "on every case tested" in claim, (page, claim)
    tested = (ROOT / "tests" / "test_pypsa_io.py").read_text()
    assert '["ieee118", "texas2k"]' in tested and "def test_edited_session_round_trip" in tested


def test_the_architecture_page_names_the_results_that_carry_an_engine():
    """docs/architecture.md said every result's `provenance.engine` names the engine; only the operations with an
    engine choice (their input has `engine`) set it, and ptdf, n1 and hosting results have none."""
    from chatlmp.agent.ops import registry

    text = " ".join((ROOT / "docs" / "architecture.md").read_text().split())
    assert "every result's `provenance.engine`" not in text
    sentence = re.search(r"each result of ([^.]*?) says in `provenance.engine`", text)
    assert sentence, "the architecture page no longer says which results name their engine"
    named = set(re.findall(r"`(\w+)`", sentence.group(1)))
    choice = {o.name for o in registry().values() if "engine" in o.input.model_fields}
    assert named == choice, (named, choice)


@pytest.mark.cases("ieee118")
def test_each_named_result_carries_its_engine():
    from chatlmp.agent.ops import run_op

    for op in ("dc", "ac", "opf"):
        assert run_op(op, {"case": "ieee118", "limit": 1})["provenance"]["engine"]["name"] == "kernel", op


def test_every_lab_row_was_measured_on_this_engine():
    """The session defaults and the README's exactness figures come from docs/approximations.json, and the project
    rule is to re-run the lab after any engine change; its rows once predated five engine commits, and nothing
    showed it. Each row now carries the hash of the code it measured (`lab.engine_source`): a row measured on
    other engine, cost or lab code fails here until `uv run python -m chatlmp.lab` (or `--only <row>`) re-runs it."""
    from chatlmp.lab import ENGINE_SOURCES, engine_source

    from importlib.util import find_spec

    lab = json.loads((ROOT / "docs" / "approximations.json").read_text())
    # a plug-in's rows also measure its package: checked where it is installed (the public core has no such rows' code)
    rows = [r for r in lab["experiments"] if find_spec(r.get("engine_package") or "chatlmp") is not None]
    stale = sorted({r["id"] for r in rows if r.get("engine_source") != engine_source(r.get("engine_package"))})
    assert not stale, (f"lab rows measured on other {', '.join(ENGINE_SOURCES)} code than this: {stale}; re-run "
                       "`uv run python -m chatlmp.lab` and commit docs/approximations.*")


def test_a_comment_or_docstring_edit_does_not_stale_the_lab():
    from chatlmp.lab import _code

    a = 'def f(x):\n    """Twice x."""\n    return 2 * x  # doubled\n'
    assert _code(a) == _code('def f(x):\n    """Two times x, reworded."""\n\n    return 2*x\n')
    assert _code(a) != _code('def f(x):\n    """Twice x."""\n    return 3 * x\n')


def _row(speedup, error=0.0, adopted=None, **kw):
    from chatlmp.lab.experiments import verdict

    ok, why = verdict("exact", error, speedup)
    return {"id": "opf_lp_reuse", "kind": "exact", "case": "texas2k", "error": error, "speedup": speedup,
            "adopted": ok if adopted is None else adopted, "verdict": why, "details": {"workers": 4}, **kw}


def test_a_loaded_run_never_moves_a_speed_verdict():
    """opf_lp_reuse measured 0.994x and 0.979x on a large case while six other workers loaded the machine, and
    the lab turned the shortcut off on that: a timing taken under load measures the machine, not the code."""
    from chatlmp.lab.__main__ import hold_speed

    prior = _row(1.04)
    r = _row(0.979)
    assert r["adopted"] is False
    hold_speed(r, prior, "2026-10-21T00:00:00", [11.5, 11.5])
    assert r["adopted"] is True and r["provisional"]["load_avg"] == [11.5, 11.5]
    assert r["speed_basis"]["speedup"] == 1.04 and r["speed_basis"]["details"] == {"workers": 4}
    assert "provisional" in r["verdict"] and "1.04" in r["verdict"]
    later = _row(0.5)  # a second loaded run keeps the first quiet measurement, never a loaded one
    hold_speed(later, r, "2026-11-11T22:00:00", [30.0, 30.0])
    assert later["speed_basis"]["speedup"] == 1.04 and later["adopted"] is True


def test_a_loaded_run_still_applies_its_exactness():
    from chatlmp.lab.__main__ import hold_speed

    r = _row(3.0, error=1e-3)  # not exact: off whatever the speed
    hold_speed(r, _row(5.0), "2026-10-21T00:00:00", [20.0, 20.0])
    assert r["adopted"] is False and r["provisional"]


def test_the_lab_page_marks_every_provisional_speed():
    from chatlmp.lab.__main__ import hold_speed
    from chatlmp.lab.report import markdown

    r = _row(0.979, title="Kernel DC-OPF re-solved in place", error_metric="identical", exact_ms=1.0, approx_ms=1.0,
             summary="0.98x faster here.")
    hold_speed(r, _row(1.04), "2026-10-21T00:00:00", [11.5, 11.5])
    text = markdown({"experiments": [r], "generated": "now", "machine": "m", "workers": 1, "quick": False,
                     "runtime_s": 1, "load_avg": [11.5, 11.5], "only": None})
    assert "were measured under load" in text
    assert "1.0× *(provisional: load 11.5" in text and "verdict on 1.0×" in text
    assert "every speed and time below is provisional" in text


def test_the_lab_stamps_its_results_in_utc():
    """The results file held the machine's local time with no offset ("2026-11-30T19:28:24"): a trace of where it ran,
    and an instant no reader could place. The lab writes UTC with its offset."""
    import datetime as dt

    from chatlmp.lab.__main__ import now

    stamp = now()
    assert stamp.endswith("+00:00") and dt.datetime.fromisoformat(stamp).utcoffset() == dt.timedelta(0)
    lab = json.loads((ROOT / "docs" / "approximations.json").read_text())
    assert dt.datetime.fromisoformat(lab["generated"]).utcoffset() == dt.timedelta(0), lab["generated"]


def test_the_lab_page_is_what_its_results_render():
    """docs/approximations.md is lab/report.py's rendering of docs/approximations.json: a page edited by hand (a figure,
    a note) is lost at the next run, and one the renderer was changed for without the page drifts from it. The PowerWorld
    agreement is measured by tests/test_powerflow.py, not the lab: the page names that test's bounds, no figure of its
    own."""
    from chatlmp.lab.report import markdown

    lab = json.loads((ROOT / "docs" / "approximations.json").read_text())
    page = (ROOT / "docs" / "approximations.md").read_text()
    assert page == markdown(lab), "re-render docs/approximations.md from docs/approximations.json with lab/report.py"
    assert "3.6e-4" not in page and "`tests/test_powerflow.py` holds (5e-4 p.u., 0.05°, 0.5 MW" in page
    assert "No case in this repository is learned from market outputs" in page


def _x(v: float) -> str:
    """A speedup as the README writes it: two significant figures under 10, whole numbers above."""
    return f"{v:.1f}".rstrip("0").rstrip(".") if v < 10 else f"{v:.0f}"


def test_the_readmes_lab_figures_are_the_labs():
    """The README's lab section quoted figures from older runs (LODF screening 95x where the lab said 83.9x, the pool
    8x where it said 2.5x, 23 shortcuts of 38). docs/approximations.json holds the core's rows alone (the ones
    a public checkout re-measures), so the README quotes only those."""
    lab = json.loads((ROOT / "docs" / "approximations.json").read_text())

    def speed(r: dict) -> dict:
        """What the README may quote: a speed measured under load never; the one its verdict rests on instead."""
        return (r.get("speed_basis") or {}) if r.get("provisional") else r

    row = {(r["id"], r["case"]): r for r in lab["experiments"]}
    sp = lambda i, c: _x(speed(row[(i, c)])["speedup"])  # noqa: E731
    dc = [speed(row[("dc_vs_ac", c)])["speedup"] for c in ("texas2k", "ieee300", "ieee118")]
    text = " ".join((ROOT / "README.md").read_text().split("### The approximation lab", 1)[1]
                    .split("\n### ", 1)[0].split())
    provisional = any(r.get("provisional") for r in lab["experiments"])
    assert ("was measured under load, so its speeds are provisional" in text) == provisional
    expected = [
        f"measures {len(lab['shortcuts'])} shortcuts",
        f"misses **{round(100 * (1 - row[('n1_ac_shortlist', 'texas2k')]['details']['recall']['25']))}%**",
        f"LODF screening: {sp('dc_lodf_n1', 'texas2k')}× faster",
        f"LU reuse per topology: {sp('dc_factor_reuse', 'texas2k')}×",
        f"The worker pool: {sp('n1_parallel', 'texas2k')}× ({speed(row[('n1_parallel', 'texas2k')])['details']['workers']} "
        "workers)",
        f"reactive-limit state: {sp('ac_qstart', 'texas2k')}×",
        f"Direct HiGHS assembly: {sp('opf_direct_highs', 'texas2k')}×",
        # IEEE 118 and 300 carry no ratings: the lab's error there is a share of max(|P|, base MVA), never a rating's
        f"DC in place of AC: {_x(min(dc))}-{_x(max(dc))}× faster, but up to "
        f"{round(100 * row[('dc_vs_ac', 'texas2k')]['error'])}% of a rating off on Texas2k. IEEE 118 and 300 carry no "
        "ratings, so there the error is a share of the larger of the branch's AC flow and the base MVA: up to "
        f"{round(100 * row[('dc_vs_ac', 'ieee118')]['error'])}% and {round(100 * row[('dc_vs_ac', 'ieee300')]['error'])}%",
        f"Fast-decoupled load flow: exact, but only {sp('fdlf', 'texas2k')}× Newton's speed",
    ]
    missing = [e for e in expected if e not in text]
    assert not missing, missing


def _section(path: Path, heading: str) -> str:
    text = path.read_text()
    return " ".join(text.split(heading, 1)[1].split("\n## ", 1)[0].split())


def test_the_install_docs_say_the_tool_is_the_core_and_plug_ins_add_commands():
    """The only install line (`uv tool install --from <checkout> chatlmp`) gives the core alone, with no plug-in's
    commands, and neither the README's agent section nor docs/agents.md's quick start said that plug-in packages exist
    or add commands."""
    quick = _section(ROOT / "docs" / "agents.md", "## Quick start")
    assert "core alone" in quick and "plug-in packages" in quick, quick
    readme = " ".join((ROOT / "README.md").read_text().split())
    start = readme.index("Everything above is also a command of the `chatlmp` CLI")
    agents = readme[start:readme.index("**Shell, no server.**", start)]
    assert "Plug-in packages" in agents and "core alone" in agents, agents


def test_the_guide_does_not_say_every_number_is_a_solve_when_a_plug_in_estimates(env):
    """The guide opened with "Every number is a real solve ... nothing is learned or interpolated", while a plug-in's
    commands may estimate from prices, forecast or infer: the claim holds for the network commands only, and the guide
    says so."""
    for plugins in ("", "chatlmp_testplugins:GAMMA"):
        opening = _flat(_guide(env, plugins).split("\n\n", 1)[0])
        assert "Every number is a real solve" not in opening, opening
        assert "network command" in opening and "plug-in" in opening, opening


def test_the_guide_says_only_solves_need_no_cutting(env):
    """"Results are already compact ... so there is no need to cut them with head" was said of every command; a
    listing (`commands`, or a plug-in's own) is whole and can run to 100 KB or more."""
    out = _flat(_guide(env, "").split("\nOUTPUT\n", 1)[1].split("\nTARGETS", 1)[0])
    assert "Results are already compact" not in out, out
    assert "`commands --group" in out, out


def _ci_platforms() -> set[str]:
    """The operating systems the test jobs run on (`.github/workflows/ci.yml`'s matrices)."""
    text = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
    names = {"ubuntu": "Linux", "macos": "macOS", "windows": "Windows"}
    found = set()
    for runner in re.findall(r"\b(ubuntu|macos|windows)-[\w.]+", text):
        found.add(names[runner])
    return found


def test_ci_runs_every_frontend_check_the_package_defines():
    """The frontend's unit tests were run only where its packages are installed: no CI job ran `test:unit`, though
    tests/test_ui_unit.py said the frontend job did."""
    scripts = json.loads((ROOT / "frontend" / "package.json").read_text())["scripts"]
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
    for name in ("typecheck", "test:ext", "test:unit"):
        assert name in scripts and f"npm run {name}" in ci, name


def test_the_platforms_the_agent_docs_name_are_the_ones_ci_runs():
    """docs/agents.md says where the CLI and MCP run. The agent store locks with `fcntl` (POSIX only), so a platform
    the CI matrix does not run is a claim nothing backs (on Windows every command failed at import)."""
    line = next(l for l in (ROOT / "docs" / "agents.md").read_text().splitlines() if l.startswith("| Interface |"))
    ours = re.search(r"CLI and MCP on ([^;(]+)", line).group(1)  # the platforms named, before any aside
    named = {p for p in ("macOS", "Linux", "Windows") if p in ours}
    assert named, ours
    assert named <= _ci_platforms(), f"docs/agents.md names {sorted(named - _ci_platforms())}, which CI never runs"
