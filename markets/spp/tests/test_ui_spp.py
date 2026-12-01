"""SPP's sections of the Markets view (frontend-ext/) against the core's frontend: no view, tool or key of its own, each
section's id on the Markets view's own scheme (`spp:<panel>:<name>`, a panel the view has), and the core's typecheck and
extension self-test with this extension, alone and after chatlmp-markets'. Those run on this repository's `frontend/` and
`markets/common/frontend-ext` with `CHATLMP_SPP_UI_CHECKS=1`, and skip with the reason otherwise."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
EXT = ROOT / "frontend-ext"
CORE = ROOT.parents[1]  # the repository root: markets/spp sits in the core's uv workspace
MARKETS = CORE / "markets" / "common" / "frontend-ext"
UI_CHECKS = "CHATLMP_SPP_UI_CHECKS"  # opt-in: they build the repository's frontend, which other work may be using
PANELS = {"prices", "constraints", "losses", "reserves", "scoreboard"}  # the Markets view's panels (its state.ts)


def _sources() -> str:
    return "".join(f.read_text() for f in sorted(EXT.rglob("*.ts*")))


def test_no_view_tool_or_key_of_its_own():
    src = _sources()
    assert "registerPage(" not in src and "registerTool(" not in src
    assert not re.search(r"registerPanelSection\([^)]*\bkey:", src), "a section claims a keyboard key"


def test_the_readme_says_no_view_and_lists_every_section():
    readme = (EXT / "README.md").read_text()
    assert "no view, no tool and no key" in readme
    for sid in re.findall(r"registerPanelSection\(\{ id: '([^']+)'", _sources()):
        assert sid in readme, f"{sid} is not in the README's table"


def test_each_section_is_on_the_markets_view():
    sections = re.findall(r"registerPanelSection\(\{ id: '([^']+)', tool: '(\w+)'", _sources())
    assert sections, "no section registered"
    assert len({s for s, _ in sections}) == len(sections)
    assert {t for _, t in sections} == {"markets"}
    panels = {s.split(":")[1] for s, _ in sections}
    assert all(re.fullmatch(r"spp:\w+:[\w-]+", s) for s, _ in sections)
    assert panels <= PANELS and panels == {"prices", "constraints", "reserves", "scoreboard"}


def test_every_card_shows_spps_citation():
    """SPP's terms ask for a citation: every card carries `files.CREDIT`, visible (never in a collapsed `<details>`)."""
    from chatlmp_spp.files import CREDIT

    src = (EXT / "sections.tsx").read_text()
    assert f"const CREDIT = '{CREDIT}'" in src
    assert src.count("<Card ") == src.count("<Credit />") and src.count("<Card ") >= 5
    assert not re.search(r"<details[^>]*>\s*<summary>[^<]*</summary>\s*<Credit", src)


def test_every_section_reads_an_op_the_view_can_reach():
    for name in set(re.findall(r"useOp<[^>]+>\('([\w.-]+)'", _sources())):
        assert name.startswith(("markets.", "spp.")), name


def test_the_constraints_section_counts_market_to_market_rows_from_the_op():
    """`markets.constraints` counts them in `m2m_rows`. It gives a penalty class only on penalty-priced rows, so a count from
    that would always be 0."""
    assert "operating_m2m" not in _sources() and "m2m_rows" in _sources()


def test_money_is_labelled_from_the_results_currency():
    """A dollar sign may appear only in the symbol table and where the core's format is relabelled, and every `money(` call
    names a currency."""
    src = (EXT / "sections.tsx").read_text()
    written = [line for line in src.splitlines() if re.search(r"\$(?!\{)", line)]
    assert len(written) == 2 and "SYMBOLS" in written[0] and "F.usd" in written[1], written
    calls = re.findall(r"\bmoney\(([^()]*(?:\([^()]*\))?[^()]*)\)", src)
    assert len(calls) >= 7 and all("currency" in c for c in calls), calls


needs_node = pytest.mark.skipif(not shutil.which("node"), reason="no node on PATH to run frontend-ext/verdict.ts")


@needs_node
def test_the_scoreboard_cell_shows_the_ops_verdict_for_every_rung():
    """The cell showed "report-only" whenever a rung had no bars, whatever `ok` and `reasons` said, so a failed or
    empty E1 or E2 run (the op's `ok: false`, "nothing scored in the window") looked like a normal report-only rung. The
    verdict now reads `ok` for every rung; the payloads are the op's shapes for each case."""
    cases = {
        "failed_no_bars": {"ok": False, "bars": [], "reasons": ["nothing scored in the window"]},
        "failed_bar": {"ok": False, "bars": [{"ok": False}], "reasons": ["E0 identity: max 0.5 > bar 0.0002"]},
        "not_checked": {"ok": None, "bars": [], "reasons": []},
        "passed_bars": {"ok": True, "bars": [{"ok": True}], "reasons": []},
    }
    script = ("import(process.argv[1]).then((m) => { const cases = JSON.parse(process.argv[2]); "
              "console.log(JSON.stringify(Object.fromEntries(Object.entries(cases).map(([k, v]) => [k, m.rungVerdict(v)])))) })")
    p = subprocess.run(["node", "--experimental-strip-types", "--no-warnings", "-e", script,
                        (EXT / "verdict.ts").as_uri(), json.dumps(cases)],
                       capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stderr[-2000:]
    got = json.loads(p.stdout)
    assert got["failed_no_bars"]["tone"] == "bad" and "nothing scored" in got["failed_no_bars"]["label"]
    assert got["failed_bar"]["tone"] == "bad" and "identity" in got["failed_bar"]["title"]
    assert got["not_checked"] == {"tone": "", "label": "not checked", "title": got["not_checked"]["title"]}
    assert "never a pass" in got["not_checked"]["title"]
    assert got["passed_bars"] == {"tone": "ok", "label": "bars met", "title": ""}
    assert not any(v["label"] == "report-only" for v in got.values())
    src = (EXT / "sections.tsx").read_text()
    rung_row = re.search(r"function RungRow\(.*?\n}\n", src, re.S).group(0)
    assert "rungVerdict(a.data)" in rung_row and "bars.length ?" not in rung_row  # the cell uses it, for every rung
    use_rung = re.search(r"function useRung\(.*?\n}\n", src, re.S).group(0)  # the board's read of each rung
    assert "start: on" in use_rung  # E0 and E1 score the day on screen


def test_an_extension_module_uses_no_private_absolute_path():
    home = "/" + "Users/"  # assembled, so this file does not name a home folder itself (tests/test_no_private_paths.py)
    assert home not in _sources() and "../../" not in _sources()


needs_core = pytest.mark.skipif(
    os.environ.get(UI_CHECKS) != "1" or not (CORE / "frontend" / "node_modules").is_dir() or not shutil.which("npm"),
    reason=f"the core frontend checks run only with {UI_CHECKS}=1 and the repository's frontend installed "
           "(npm --prefix frontend ci; frontend-ext/README.md)")
needs_markets = pytest.mark.skipif(not MARKETS.is_dir(), reason="no markets/common/frontend-ext (the Markets view)")


def _npm(script: str, ext: str) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if not k.startswith("CHATLMP_")}
    env.update(CHATLMP_UI_EXT=ext, npm_config_offline="true", npm_config_update_notifier="false")
    return subprocess.run([shutil.which("npm") or "npm", "--prefix", str(CORE / "frontend"), "run", script],
                          capture_output=True, text=True, env=env, timeout=600, stdin=subprocess.DEVNULL)


@needs_core
@pytest.mark.parametrize("after_markets", [False, True], ids=["alone", "after-markets"])
def test_core_typecheck_with_the_extension(after_markets):
    if after_markets and not MARKETS.is_dir():
        pytest.skip("no markets/common/frontend-ext (the Markets view)")
    ext = f"{MARKETS}{os.pathsep}{EXT}" if after_markets else str(EXT)
    p = _npm("typecheck", ext)
    assert p.returncode == 0, p.stdout[-4000:] + p.stderr[-2000:]
    assert "chatlmp-spp-ui" in p.stdout


SECTIONS = {"spp:prices:components", "spp:prices:terms", "spp:constraints:flags", "spp:reserves:sets",
            "spp:scoreboard:rungs"}


@pytest.fixture(scope="module")
def op_documents(tmp_path_factory) -> dict:
    """The documents SPP's sections read, from the marked synthetic world through the real CLI, keyed by op name (one per
    op: the scoreboard's four rungs share E0's, as the kit keys answers by name)."""
    import sys

    sys.path.insert(0, str(ROOT / "tests" / "hardening"))
    import world
    from test_spp_ops import cli, doc, env

    archive = world.build(tmp_path_factory.mktemp("ui-marks") / "archive")
    e = {**env(archive), "CHATLMP_DATA": str(tmp_path_factory.mktemp("ui-marks-data"))}
    price, extra = "2026-11-09", "2026-11-07"
    runs = {"spp.areas": ("spp", "areas", "--day", price), "spp.dc-ties": ("spp", "dc-ties", "--catalogue", "--day", price),
            "spp.curves": ("spp", "curves", "--day", extra, "--interval", "0"),
            "markets.constraints": ("markets", "constraints", "--market", "spp", "--day", price, "--limit", "200"),
            "markets.list": ("markets", "list", "--market", "spp"),
            "markets.params": ("markets", "params", "--market", "spp", "--prefix", "data.terms."),
            "markets.backcast": ("markets", "backcast", "--market", "spp", "--rung", "E0", "--days", "1", "--wait-s", "300")}
    return {name: doc(cli(e, *args, timeout=600)) for name, args in runs.items()}


@needs_core
@needs_markets
def test_every_section_shows_the_invented_data_mark_of_each_document_it_reads(op_documents):
    """No section read `synthetic`: on a fixture archive the view showed invented prices, curves and verdicts with no
    mark, and no test could see it. The shared kit (`kit.ui_marks`) renders each SPP section on its own with every
    request answered by this package's own documents, each stamped with marks naming its op, and `missing_marks` names
    any section that read one and does not show that document's own `synthetic`. Every section is checked, each must
    have read at least one document, and each shows SPP's citation (`files.CREDIT`)."""
    from chatlmp_spp.files import CREDIT
    from chatlmp_markets import testing as kit

    row = op_documents["markets.list"]["markets"][0]
    result = kit.ui_marks(CORE / "frontend", MARKETS, also=[EXT], market=row, day="2026-11-09", answers=op_documents)
    sections = result["sections"]
    assert set(sections) == SECTIONS, sorted(sections)
    assert all(piece["answered"] and not piece["errors"] for piece in sections.values()), sections
    assert not kit.missing_marks({"sections": sections}), kit.missing_marks({"sections": sections})
    # and each section's issues and notes, where its document carries them
    assert not kit.missing_marks({"sections": sections}, sections=("synthetic", "issues", "notes"))
    assert all(CREDIT in piece["text"] for piece in sections.values()), "a section shows no citation"
    # SPP's own ops put what the files said in `notes`, and the MEC statistics say how many intervals they cover,
    # so one hour read is never taken for the day
    areas, text = op_documents["spp.areas"], sections["spp:prices:components"]["text"]
    assert areas["notes"] and all(n in text for n in areas["notes"]), areas["notes"]
    assert "MEC intervals" in text
    # counts no other part of the section prints, so each can only come from its area's row
    odd = {**areas, "mec": [{**m, "intervals": 9137 + 2 * i} for i, m in enumerate(areas["mec"])]}
    again = kit.ui_marks(CORE / "frontend", MARKETS, also=[EXT], market=row, day="2026-11-09",
                         answers={**op_documents, "spp.areas": odd})["sections"]["spp:prices:components"]["text"]
    assert len(odd["mec"]) == 2 and all(str(m["intervals"]) in again for m in odd["mec"]), again


@needs_core
@needs_markets
def test_core_extension_selftest_loads_it_without_a_conflict():
    p = _npm("test:ext", f"{MARKETS}{os.pathsep}{EXT}")
    assert p.returncode == 0, p.stdout[-4000:] + p.stderr[-2000:]
    assert "ext-selftest: all passed" in p.stdout
    real = next(line for line in p.stdout.splitlines() if "CHATLMP_UI_EXT loads with no conflict" in line)
    assert '"chatlmp-markets-ui"' in real and '"chatlmp-spp-ui"' in real
