"""What this package tells an agent or a reader, held where they read it: one regression test per earlier defect, each
saying what went wrong. Synthetic data only. The node gate is `test_node_gate.py`, the reader's time base
`test_ept_reader.py`, the Markets view `test_ui_marks.py`.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from chatlmp_pjm import guidance as G
from guidance_check import statement_in

ROOT = Path(__file__).resolve().parents[1]
GUIDE = (ROOT / "docs" / "guide" / "pjm.md").read_text()


def _cli(env, *args: str) -> tuple[int, dict]:
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *args], capture_output=True, text=True, env=env,
                       timeout=300, stdin=subprocess.DEVNULL)
    return p.returncode, json.loads(p.stdout)


# ---- what the rungs prove, and that none has run on a real PJM day --------------------------------------------------
def test_the_backcast_says_no_pjm_rung_has_run_on_a_real_day(env):
    """E0 proves only that a file's published parts add up and were read right, and no PJM price file has been read at
    all: `markets backcast --market pjm` and the guide say so, and the statement says what E0 is."""
    REAL_DAYS = getattr(G, "REAL_DAYS", "")
    assert "compares no model price with a real one" in REAL_DAYS and "no real price" in REAL_DAYS
    assert REAL_DAYS in G.op_notes("markets.backcast")
    assert statement_in(REAL_DAYS, GUIDE)
    code, out = _cli(env, "markets", "backcast", "--market", "pjm", "--rung", "E0", "--days", "1", "--stored")
    assert any(statement_in(REAL_DAYS, n) for n in out.get("market_notes", [])), out.get("market_notes")


# ---- installing the package set, and finding the files -----------------------------------------------------------------
def _pyproject() -> dict:
    import tomllib

    return tomllib.loads((ROOT / "pyproject.toml").read_text())


def test_every_package_the_source_imports_is_declared_and_no_downloader():
    """Every `chatlmp*` module the source imports is a declared dependency, each a workspace member; no automated
    downloader is a dependency, optional or not, and none is imported."""
    import re

    imported = {m.group(1) for f in (ROOT / "src").rglob("*.py")
                for m in re.finditer(r"^\s*(?:from|import) (chatlmp\w*)", f.read_text(), re.M)} - {"chatlmp_pjm"}
    py = _pyproject()
    deps = {re.split(r"[ <>=!\[;]", d)[0] for d in py["project"]["dependencies"]}
    for module in sorted(imported):
        assert module.replace("_", "-") in deps, f"{module} is imported but not declared"
    assert imported <= {"chatlmp", "chatlmp_markets"}, imported
    assert not py["project"].get("optional-dependencies"), "no extras"
    sources = py["tool"]["uv"]["sources"]
    assert sources == {"chatlmp": {"workspace": True}, "chatlmp-markets": {"workspace": True}}
    assert py["project"]["license"] == "Apache-2.0" and not py["project"].get("classifiers")


def test_the_guide_says_how_to_install_the_package_set():
    """A cold agent needs the packages a working tool takes and the one command that installs them."""
    assert "## Installing" in GUIDE
    for name in ("chatlmp-markets", "chatlmp-pjm", "uv sync --all-packages"):
        assert name in GUIDE, name


def test_doctor_names_pjms_files_folder_once(env):
    """chatlmp-markets adds `<id>_archive` for every market that has none, and PJM keeps its own: `doctor` lists
    `pjm_archive` once, at the default folder when `$CHATLMP_PJM_ARCHIVE` is unset, saying how to fill it."""
    bare = {k: v for k, v in env.items() if k != "CHATLMP_PJM_ARCHIVE"}
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", "doctor"], capture_output=True, text=True, env=bare,
                       timeout=300, stdin=subprocess.DEVNULL)
    doc = json.loads(p.stdout)
    inputs = (doc.get("error", {}).get("details") or doc).get("inputs", [])
    pjm = [i for i in inputs if i["id"].endswith("_archive") and "PJM" in json.dumps(i)]
    assert [i["id"] for i in pjm] == ["pjm_archive"], pjm
    assert pjm[0]["path"] == str(Path(bare["CHATLMP_DATA"]) / "pjm" / "files") and pjm[0]["missing"]
    assert "chatlmp pjm import" in json.dumps(pjm[0])


# ---- a default run says what it did not run -----------------------------------------------------------------------------
def test_a_default_run_counts_the_real_file_tests_it_skipped_and_says_how_to_run_them():
    """Every real-file test skips unless `$CHATLMP_PJM_REAL_SAMPLES` is set; without a count a parser that broke on the
    real format would stay green unnoticed. The summary counts them and gives the command (and does the same for the
    saved-day and frontend tiers)."""
    from conftest import sandbox_env

    env = {k: v for k, v in sandbox_env().items() if k != "CHATLMP_PJM_REAL_SAMPLES"}
    p = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "no:randomly",
                        "tests/test_real_files.py"], capture_output=True, text=True, env=env, cwd=ROOT, timeout=300,
                       stdin=subprocess.DEVNULL)
    import re

    skipped = int(re.search(r"(\d+) skipped", p.stdout).group(1))
    line = next((x for x in p.stdout.splitlines() if x.startswith("not run here:")), "")
    assert skipped > 0 and line.startswith(f"not run here: {skipped} real-file test(s)"), p.stdout[-1500:]
    assert ("CHATLMP_PJM_REAL_SAMPLES=<a folder of PJM's public model files you saved> uv run pytest -q "
            "tests/test_real_files.py") in line


def test_only_the_frontend_tests_count_as_frontend():
    """A hardening skip must never be counted as a frontend test with the wrong command."""
    from conftest import NOT_RUN

    def tier(reason: str):
        return next((t for key, t, _ in NOT_RUN if key in reason), None)

    assert tier("no installed core frontend (frontend-ext/README.md, \"Checking it\")") == "frontend"
    assert tier("the core's hardening suites are read from the repository's tests/ folder: agent_procs.py is not "
                "there") is None


# ---- definitions dated after the day ------------------------------------------------------------------------------------
def test_hubs_recomputed_from_a_later_definition_say_so(env):
    """With no hub-definitions file dated on or before the day, E0 recomputes the hubs from the earliest file, dated
    later, and the day's issues name that file's date. The synthetic world's hub file is as of 2026-09-16 and its days
    are in August; its interface file (2023-08-23) is in force, and draws no issue."""
    code, out = _cli(env, "markets", "decompose", "--market", "pjm", "--day", "2026-08-05", "--limit", "1")
    assert code == 0
    later = [i for i in out["issues"] if "dated after" in i]
    assert len(later) == 1 and "lmp-hub-definitions.xlsx" in later[0] and "2026-09-16" in later[0], out["issues"]


def test_a_damaged_definitions_workbook_never_stops_a_price_read(world_root, tmp_path):
    """The date check must not let a damaged hub workbook refuse `markets sf`, `losses` or E1, which read no aggregate:
    the workbook's refusal stays the aggregates' own."""
    import datetime as dt
    import shutil

    from chatlmp.agent.errors import AgentError
    from chatlmp_pjm.backcast.provider import PjmData

    root = tmp_path / "w"
    shutil.copytree(world_root, root)
    (root / "lmp-hub-definitions.xlsx").write_bytes(b"not a workbook")
    d = PjmData(root)
    got = d.prices(dt.date(2026, 8, 5))
    assert got is not None and len(got.frame) > 0
    try:
        d.aggregates(dt.date(2026, 8, 5))
    except AgentError as e:
        assert "lmp-hub-definitions.xlsx" in str(e)


# ---- what the contingency graph's station names are -------------------------------------------------------------------
def test_the_station_names_note_claims_no_machine_boundary_nothing_enforces(env):
    """The op is on the MCP surface (and the CLI's agent reads its output too): nothing keeps the station names on this
    machine, and the list is a public pjm.com file whose terms grant no licence. The note and the guide say so."""
    code, out = _cli(env, "pjm", "contingency-graph", "--limit", "3")
    assert code == 0
    notes = " ".join(out["notes"])
    assert "private to this machine" not in notes and "private to this machine" not in GUIDE
    assert "do not republish them" in notes and "MCP client" in notes and "may run off this machine" in notes
    assert statement_in("pjm.com files confer no licence: use them, and anything built from them, for your own work and "
                        "do not republish them.", GUIDE)


# ---- a refusal's fix is the next step -----------------------------------------------------------------------------------
def test_refusals_fix_names_the_step_to_take(env, tmp_path):
    """Each fix names the step: the five-minute source to pass, or the file to save and how to file it."""
    code, out = _cli(env, "markets", "sf", "--market", "pjm", "--source", "rt_hrl_lmps", "--day", "2026-08-04")
    assert code == 4 and "`--source rt_fivemin_hrl_lmps`" in out["error"]["fix"], out["error"]
    bare = {k: v for k, v in env.items() if k != "CHATLMP_PJM_ARCHIVE"}
    code, out = _cli(bare, "pjm", "contingency-graph")
    assert code == 4 and "pjm-contingency-list.xml" in out["error"]["fix"], out["error"]
    assert "chatlmp pjm import --files" in out["error"]["fix"]


# ---- the pivotal test is not wired into any run -------------------------------------------------------------------------
def test_the_pivotal_test_says_it_is_wired_into_no_run():
    """No run, what-if included, calls the three-pivotal-supplier test or the schedule swap: the rule table and the pass
    graph's note say so."""
    from types import SimpleNamespace

    from chatlmp_pjm import rules
    from chatlmp_pjm.backcast import runs
    from chatlmp_pjm.rules import tps

    row = next(line for line in rules.__doc__.splitlines() if line.startswith("| `tps`"))
    assert "not wired" in row
    assert "Not wired into any run" in tps.__doc__
    ctx = SimpleNamespace(notes={})
    runs._no_mitigation(ctx)
    assert "not wired into any run, what-if or replay" in ctx.notes["tps"]


# ---- E2 reads a dated row by the operating day --------------------------------------------------------------------------
def test_e2_reads_the_fast_start_row_of_the_operating_day(world_root, monkeypatch, tmp_path):
    """E2 must read `fast_start.eligible_min_run_or_min_down_max` on the operating day, not the UTC date of the interval
    end (the hours ending from 20:00 EDT on would read the next day's row). On 2026-08-05 hour 21 ends at 01:00Z on
    08-06: it reads 08-05's."""
    import datetime as dt

    from chatlmp_pjm.backcast.e2 import NOT_FAST, PjmE2Model, PjmE2Source, _elapsed
    from chatlmp_pjm.backcast.provider import PjmData

    monkeypatch.setenv("CHATLMP_PJM_RESULTS", str(tmp_path / "res"))
    source = PjmE2Source(PjmData(world_root))
    model = PjmE2Model(source)
    day = dt.date(2026, 8, 5)
    inp = source.hour(day, 21)
    assert inp.interval_end.date() == dt.date(2026, 8, 6)
    asked = []
    real = source.t.value
    monkeypatch.setattr(source.t, "value", lambda key, on, *a, **k: (asked.append((key, on)), real(key, on, *a, **k))[1])
    model._plate(inp, source.masked(day), None, _elapsed(None, 21))
    assert (NOT_FAST, day) in asked and (NOT_FAST, dt.date(2026, 8, 6)) not in asked
