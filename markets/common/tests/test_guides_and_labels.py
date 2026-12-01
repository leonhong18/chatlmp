"""What the shared package says and shows: guides, help text, claims, and the mark for invented data. Each test failed
on the code before its change for the reason its docstring or heading names. Synthetic data only."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import SANDBOX, sandbox_env
from test_markets_ops import check_error, document

PLUGINS = "chatlmp_markets.plugin,fx_mkt_full,fx_mkt_empty"
FX_ROOT = SANDBOX / "fx-labels"


def run(*args: str, plugins: str = PLUGINS, root=FX_ROOT, **extra) -> dict:
    env = sandbox_env(CHATLMP_PLUGINS=plugins, FX_MARKETS_ROOT=str(root), **extra)
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *args], capture_output=True, text=True, env=env,
                       timeout=600, stdin=subprocess.DEVNULL)
    return {"argv": ["chatlmp", *args], "code": p.returncode, "stdout": p.stdout, "stderr": p.stderr}


def ok(rec: dict) -> dict:
    assert rec["code"] == 0, f"{rec['argv']}: exit {rec['code']}\n{rec['stdout'][:2000]}\n{rec['stderr'][-2000:]}"
    return document(rec)


# ---- a back-cast window that holds no data is not found, as on the other ops ---------------------------------------
def test_a_backcast_window_with_no_data_exits_not_found_with_the_range():
    """`markets backcast --start` past the last day with prices exited 0 (`ok: false`, "nothing scored in the window"),
    while the same date mistake on `markets decompose --day` exits 3 with the range. Now the same exit and details."""
    err = check_error(run("markets", "backcast", "--market", "fx_full", "--rung", "E0", "--start", "2031-01-01",
                          "--days", "2"), "not_found")["error"]
    assert err["details"]["first"] == "2026-01-05" and err["details"]["last"] == "2026-01-06", err
    assert "2026-01-05" in err["fix"] and "2026-01-06" in err["fix"], err
    # a window that does reach a day with data still answers
    doc = ok(run("markets", "backcast", "--market", "fx_full", "--rung", "E0", "--start", "2026-01-06", "--days", "2"))
    assert doc["days"] == ["2026-01-06"]


# ---- rung E3 is not built, so the shared op refuses it -------------------------------------------------------------
def test_rung_e3_is_refused_as_not_built():
    """E3 had no implementation: the E2 harness ran under an E3 label for a package whose `scored("E3")` answered."""
    err = check_error(run("markets", "backcast", "--market", "fx_e3", "--rung", "E3",
                          plugins="chatlmp_markets.plugin,fx_mkt_e3"), "unavailable")["error"]
    assert "E3" in err["message"] and "not built" in err["message"], err
    assert "--rung E2" in err["fix"], err
    # the shared refusal speaks for every market, and some markets' E2 (IESO's, for one) is a model, never a re-clear,
    # so it says what all share and points to the market's own guide for what its E2 is
    said = err["message"] + " " + err["fix"]
    assert "copper-plate" not in said and "E2 re-clear" not in said and "E2's copper" not in said, err
    assert "markets guide --market fx_e3" in err["fix"] and "not built for any market" in err["message"], err


def test_the_guide_and_the_help_say_e3_is_not_built():
    from chatlmp_markets.commands.guide import guide_path

    text = guide_path().read_text()
    line = next(x for x in text.splitlines() if "**E3**" in x)
    assert "not built" in line, line
    help_ = run("markets", "backcast", "--help")["stdout"]
    assert "E3 is not built" in help_, help_[:3000]


# ---- a negative interval index is refused --------------------------------------------------------------------------
def test_a_negative_interval_index_is_refused():
    err = check_error(run("markets", "decompose", "--market", "fx_full", "--day", "2026-01-05", "--interval", "-1"),
                      "invalid_input")["error"]
    assert "counted from 0" in err["message"] and "use 0 to 23" in err["fix"], err


# ---- --location matches whatever the case ---------------------------------------------------------------------------
def test_location_matches_in_any_case():
    doc = ok(run("markets", "decompose", "--market", "fx_full", "--day", "2026-01-05", "--location", "n07"))
    assert [r["location"] for r in doc["locations"]] == ["N07"], doc["locations"]


# ---- every --source in a help example is one its market has ----------------------------------------------------------
def test_no_help_example_names_a_source_its_market_lacks():
    """`markets constraints --help` showed `--market nyiso --source rt_lmp`; NYISO has no source of that name (its
    sources are damlbmp_gen, damlbmp_zone, realtime_gen and realtime_zone)."""
    from chatlmp_markets.commands import markets as M

    # each market package's price sources, as its package defines them (chatlmp-<market> backcast ladder or provider)
    known = {"nyiso": {"damlbmp_gen", "damlbmp_zone", "realtime_gen", "realtime_zone"},
             "ieso": {"rt_lmp", "da_lmp", "da_intertie_lmp"}, "caiso": {"dam_lmp", "hasp_lmp", "fmm_lmp", "rtd_lmp"}}
    from chatlmp.agent import ops as core_ops

    assert M.run_constraints  # the module registers its ops on import
    bad = []
    core_ops._load()
    for op in core_ops.registry().values():
        for ex in getattr(op, "examples", ()) or ():
            m = re.search(r"--market (\w+).*--source (\w+)", ex)
            if m and m.group(1) in known and m.group(2) not in known[m.group(1)]:
                bad.append(ex)
    assert not bad, bad


# ---- an `unavailable` refusal's fix is the remedy the market names -------------------------------------------------
def test_a_no_data_refusal_fixes_with_the_markets_own_remedy():
    """For a member that found nothing, `fix` was the generic "`chatlmp markets list` lists the loaded markets", though the
    market's reason names the remedy (fx_empty: "file a day through the inbox")."""
    import fx_mkt_empty

    err = check_error(run("markets", "decompose", "--market", "fx_empty"), "unavailable")["error"]
    assert err["details"]["cause"] == "no_data"
    assert fx_mkt_empty.REASON in err["fix"], err


# ---- worlds on disk --------------------------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def marked(tmp_path_factory) -> Path:
    """A root whose market archive carries the `SYNTHETIC` mark."""
    root = tmp_path_factory.mktemp("labels-marked")
    (root / "archive").mkdir()
    (root / "archive" / "SYNTHETIC").write_text("invented for the labels tests\n")
    return root


@pytest.fixture(scope="module")
def bare(tmp_path_factory) -> Path:
    """A root with no archive folder at all."""
    return tmp_path_factory.mktemp("labels-bare")


# ---- doctor names every market's archive --------------------------------------------------------------------------
DOCTOR_PLUGINS = "chatlmp_markets.plugin,fx_mkt_full,fx_mkt_empty"
REPO = Path(__file__).resolve().parents[3]


def _inputs(root: Path) -> dict:
    rec = run("doctor", "--no-ui", plugins=DOCTOR_PLUGINS, root=root)
    doc = document(rec)  # the sandbox has no case, so doctor exits 4 and carries its report in the details
    body = doc["error"]["details"] if rec["code"] == 4 else doc
    return {r["id"]: r for r in body["inputs"]}


def test_doctor_has_an_archive_input_for_each_market(bare, marked):
    """Only PJM's own package registered an archive input; for every other market doctor could not say an archive path
    was missing or wrong."""
    from chatlmp_markets.plugin import DOCS_GUIDE

    rows = _inputs(bare)
    row = rows["fx_full_archive"]
    assert row["present"] is False and "CHATLMP_FX_FULL_ARCHIVE" in " ".join(row["missing"]) + row["get"], row
    assert row["plugin"] == "markets" and row["doc"] == f"{DOCS_GUIDE}#your-own-files", row
    assert "fx_empty_archive" not in rows  # its package reads no archive: nothing to point at
    here = _inputs(marked)["fx_full_archive"]
    assert here["present"] is True and here["path"] == str(marked / "archive"), here


def test_the_markets_inputs_point_at_the_shared_guide_from_the_repository_root(bare):
    """`inputs[].doc` of the markets plug-in named `docs/interfaces.md`, then the command `chatlmp markets guide`: neither
    is a link that resolves from the repository's root. It is the shared guide's path from there, and each section named
    is one of its headings (an installed tool prints the same guide with `chatlmp markets guide`)."""
    from chatlmp_markets.commands.guide import guide_path

    heads = {re.sub(r"[^a-z0-9 -]", "", h.lower()).replace(" ", "-")
             for h in re.findall(r"(?m)^## (.+)$", guide_path().read_text())}
    rows = [r for r in _inputs(bare).values() if r["plugin"] == "markets"]
    assert rows
    for row in rows:
        page, _, section = row["doc"].partition("#")
        assert page == "markets/common/docs/guide/markets.md" and (REPO / page) == guide_path(), row
        assert section in heads, row


# ---- the guide's provenance is marked as the market's data is -------------------------------------------------------
def test_the_guide_says_where_a_marked_markets_mark_is(marked):
    """The guide said invented data sets `provenance.synthetic`; `markets guide --market <id>` on a marked world answers
    `provenance.synthetic: false`, with the mark in `market.synthetic`. The op is right (its text is real, cited documents:
    test_agent_surface.py `TABLES_ONLY`), so the statement now names it and where its mark is."""
    from chatlmp_markets.commands.guide import guide_path

    doc = ok(run("markets", "guide", "--market", "fx_full", root=marked))
    assert doc["market"]["synthetic"] == "invented for the labels tests" and doc["provenance"]["synthetic"] is False
    bullet = guide_path().read_text().split("- **What is invented.**", 1)[1].split("\n- **", 1)[0]
    assert "`markets guide`" in bullet and "`market.synthetic`" in bullet, bullet


# ---- a flat-layout checkout's guide is found -------------------------------------------------------------------------
def test_a_flat_checkout_ships_its_guide(tmp_path, monkeypatch):
    """NYISO's checkout is flat (`chatlmp_nyiso/` at the repository's root): `package_guide` looked in the package folder
    and two levels up, and said the package ships no guide."""
    from chatlmp import plugins
    from chatlmp_markets.commands import guide as G

    (tmp_path / "flatmk_pkg").mkdir()
    (tmp_path / "flatmk_pkg" / "__init__.py").write_text("")
    (tmp_path / "docs" / "guide").mkdir(parents=True)
    (tmp_path / "docs" / "guide" / "flatmk.md").write_text("# flat\n")
    monkeypatch.syspath_prepend(str(tmp_path))

    class P:
        name, module = "flatmk", "flatmk_pkg.plugin"

    monkeypatch.setattr(plugins, "loaded", lambda: [P()])
    assert G.package_guide("flatmk", "flatmk") == tmp_path / "docs" / "guide" / "flatmk.md"


# ---- the guide says how to install a market --------------------------------------------------------------------------
def test_the_guide_says_how_to_install_the_packages_together():
    """Nothing reachable named the set of packages or one command that installs them. The packages are members of the
    repository's workspace, so the guide gives the sync that installs one with the core and this package, says that
    ERCOT's package defines no market of this layer, and where a market's own files go and how doctor checks them."""
    from chatlmp_markets.commands.guide import guide_path, split_guide

    reader, _ = split_guide(guide_path().read_text())

    def section(title: str) -> str:
        return reader.split(f"## {title}", 1)[1].split("\n## ", 1)[0]

    install = section("Installing and pointing at data")
    for word in ("chatlmp-markets", "uv sync --package", "CHATLMP_PLUGINS", "chatlmp-market-ercot", "case package"):
        assert word in install, word
    # several packages in one sync: each `uv sync` replaces what the one before installed
    assert "--package chatlmp-pjm --package chatlmp-miso" in install and "removes" in install
    files = section("Your own files")
    # each market's own folder variable (they differ: PJM, MISO and NYISO name an archive, SPP, CAISO and IESO a files
    # folder), and doctor's input for it where the package declares one (not every package does)
    for word in ("CHATLMP_PJM_ARCHIVE", "CHATLMP_SPP_FILES", "chatlmp doctor", "declares its files folder"):
        assert word in files, word


# ---- the listing and op help stay short with many packages loaded ---------------------------------------------------
NOTED = "chatlmp_markets.plugin,fx_mkt_full,fx_mkt_multi,fx_mkt_noted"


def test_the_listing_is_compact_by_default_and_full_on_request():
    """With every package installed `markets list` was 133 KB (each market's areas, components, requirements, penalty
    classes, ladder); a default row is now one market's id, what data it has and its days, and `--full` or `--market`
    gives the rest. The fields market packages read from the listing stay in the short row."""
    short = run("markets", "list", plugins=NOTED)
    full = run("markets", "list", "--full", plugins=NOTED)
    rows, wide = ok(short)["markets"], ok(full)["markets"]
    for row in rows:
        for key in ("id", "title", "currency", "has", "gives", "price_days", "price_sources", "default_source", "synthetic"):
            assert key in row, (row["id"], key)
        assert "components" not in row and "requirements" not in row and "penalty_classes" not in row, sorted(row)
    assert all("components" in r and "areas" in r for r in wide)
    assert len(short["stdout"]) * 2 < len(full["stdout"]), (len(short["stdout"]), len(full["stdout"]))
    one = ok(run("markets", "list", "--market", "fx_noted", plugins=NOTED))["markets"]
    assert len(one) == 1 and "components" in one[0], sorted(one[0])


def test_an_ops_help_with_market_shows_that_markets_statements_only():
    """`markets <op> --help` carried every loaded market's statements, one market asked or not."""
    from hooks_world import MARKET_NOTE

    import fx_mkt_noted

    every = " ".join(run("markets", "decompose", "--help", plugins=NOTED)["stdout"].split())
    assert fx_mkt_noted.NOTE in every and MARKET_NOTE in every
    one = " ".join(run("markets", "decompose", "--market", "fx_noted", "--help", plugins=NOTED)["stdout"].split())
    assert fx_mkt_noted.NOTE in one and MARKET_NOTE not in one, one[:2000]
    assert "fx_multi" in one  # the others are named, with where to read them


# ---- the mitigation step's prices say which run each is --------------------------------------------------------------
def test_the_as_offered_price_is_not_labelled_reference():
    """prices() gave {"reference": the as-offered LMP, "final": ...} while ConductImpact's reasons say "$30.00 at reference
    levels" of the final price. The case is markets_world FullData "peak" (120 MW of load; C offers 100 MW at $20, A 50 MW
    at $150 with a $30 reference level): A sets $150 as offered, and the re-clear with A at its reference level prices at
    $30, the numbers test_markets_ops.py's mitigation test holds. Only the labels are new here."""
    doc = ok(run("markets", "mitigation", "--market", "fx_full", "--case", "peak"))
    node = doc["prices"]["n"]
    assert doc["reference_run"] == "as offered"
    assert node["tested"] == pytest.approx(150.0) and node["final"] == pytest.approx(30.0), node
    assert node["reference"] == node["tested"]  # the earlier name, deprecated, is the same number


# ---- a pass that clears on offers mitigated in an earlier pass says so -----------------------------------------------
def test_later_passes_name_the_carried_mitigated_offers():
    """Pass 1's hook mitigates `quick` and carries it; passes 2, 4 and 5 clear on it (pass 2 dispatches it at $25 ahead
    of the $30 unit, test_passes.py), but only pass 1 had a mitigation note, so the price-setting pass 5 published a
    mitigated price with no mark."""
    from test_passes import graph, problem, demand

    from chatlmp_markets.clearing import Mitigated, Offer
    from chatlmp_markets.clearing.curves import Curve

    def amp(ctx):
        o = ctx.problem.offers["quick"]
        return Mitigated({"quick": Offer("quick", "n", Curve.blocks([(50, 25.0)]), three_part=o.three_part)})

    res = graph(mitigation="amp", mitigations={"amp": amp}).solve(problem(), demand())
    assert "mitigation" in res["p1"].notes and "mitigated_offers" not in res["p1"].notes
    for pid in ("p2", "p4", "p5"):
        assert res[pid].notes["mitigated_offers"] == {"quick": "p1"}, (pid, res[pid].notes)
    plain = graph().solve(problem(), demand())
    assert all("mitigated_offers" not in plain[p].notes for p in ("p1", "p2", "p4", "p5"))


# ---- the Markets view shows the invented-data mark (the shared part) ------------------------------------------------
def _core_frontend() -> Path:
    from chatlmp_markets.testing import core_root

    try:
        return core_root(Path(__file__).resolve().parents[1]) / "frontend"
    except RuntimeError:
        return Path(__file__).resolve().parents[1] / "no-core-checkout" / "frontend"


CORE_FRONTEND = _core_frontend()
EXT = Path(__file__).resolve().parents[1] / "frontend-ext"
needs_core = pytest.mark.skipif(not (CORE_FRONTEND / "node_modules").is_dir() or not shutil.which("node"),
                                reason="the core's frontend is not installed (frontend-ext/README.md, \"Checking it\")")


@pytest.fixture(scope="module")
def rendered() -> dict:
    p = subprocess.run([shutil.which("node") or "node", str(Path(__file__).parent / "fixtures" / "ui_render.mjs"),
                        str(CORE_FRONTEND), str(EXT)], capture_output=True, text=True, timeout=300,
                       env={k: v for k, v in sandbox_env().items() if not k.startswith("CHATLMP_UI")}, stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stdout[-3000:] + p.stderr[-3000:]
    return json.loads(p.stdout.strip().splitlines()[-1])


@needs_core
def test_every_shared_panel_shows_a_results_invented_data_mark_issues_and_market_notes(rendered):
    """Every markets.* result leads with `synthetic` on an invented world, and carries `issues` and `market_notes`; no
    panel read any of them, so a synthetic world's prices showed with no sign they were invented. Every shared panel shows
    its answer through `Answered` (panels/common.tsx), which now puts the marks above the panel's own content."""
    shown = rendered["answered"]
    assert "invented test data" in shown and "Never present these numbers as real" in shown, shown
    assert "a row repeated" in shown and "congestion with its sign flipped" in shown, shown
    assert shown.index("invented test data") < shown.index("THE PANEL"), shown
    real = rendered["answeredReal"]
    assert "THE PANEL" in real and "nvented" not in real and "SYNTHETIC" not in real, real
    assert "no prices" in rendered["answeredRefused"]


@needs_core
def test_the_view_marks_an_invented_market_above_every_panel(rendered):
    """The view's banner reads `markets list` (each market's `synthetic`), so a package's own sections, which the core
    gives no import path to the shared panels' marks, sit under it too."""
    assert rendered["banner"] and "invented for a demo" in rendered["banner"], rendered
    assert rendered["bannerReal"] == "", rendered
    assert "Unknown whether this data is real" in rendered["bannerUnknown"], rendered  # a failed check is not "invented"
    page = (EXT / "markets.tsx").read_text()
    body = page.split("function MarketsPage()", 1)[1]
    assert body.index("<InventedData") < body.index("<Panel "), "the banner must sit above the panel"
