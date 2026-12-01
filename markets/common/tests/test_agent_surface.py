"""What real agents showed about the agent-facing surface (M17): a market's own guide within reach, invented data said to
be invented on every op, what must be read ahead of bulky arrays (measured on the bytes a result prints, on every market
op), one interval's binding constraints, and the wording agents misread.

The processes run as an agent runs them: real CLI processes in the sandbox, on the synthetic world `markets_world.py`.
Nothing contacts a host."""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

import conftest as C
from test_markets_ops import check_error, document

ROOT = Path(__file__).resolve().parents[1]
MARKETS = "chatlmp_markets.plugin,fx_mkt_full,fx_mkt_bare"
MARKET_CALLS = {
    "markets.list": [],
    "markets.guide": ["--market", "fx_full"],
    "markets.decompose": ["--market", "fx_full", "--day", "2026-01-05", "--limit", "5"],
    "markets.constraints": ["--market", "fx_full", "--day", "2026-01-05"],
    "markets.losses": ["--market", "fx_full", "--limit", "50"],
    "markets.sf": ["--market", "fx_full", "--limit", "3"],
    "markets.nodes": ["--market", "fx_full", "--day", "2026-01-05"],
    "markets.backcast": ["--market", "fx_full", "--rung", "E0"],
    "markets.params": ["--market", "fx_full", "--at", "2026-01-06", "--since", "2026-01-01"],
    "markets.mitigation": ["--market", "fx_full", "--case", "peak"],
}


def env(root: Path, **extra) -> dict:
    return C.sandbox_env(**{"CHATLMP_PLUGINS": MARKETS, "FX_MARKETS_ROOT": str(root), **extra})


def cli(root: Path, *args: str, **extra) -> dict:
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *args], capture_output=True, text=True, env=env(root, **extra),
                       timeout=300, stdin=subprocess.DEVNULL)
    return {"argv": ["chatlmp", *args], "code": p.returncode, "stdout": p.stdout, "stderr": p.stderr}


def ok(rec: dict) -> dict:
    assert rec["code"] == 0, f"{rec['argv']}: exit {rec['code']}\n{rec['stdout'][:1500]}\n{rec['stderr'][-1500:]}"
    return document(rec)


@pytest.fixture(scope="module")
def clean(tmp_path_factory) -> Path:
    return tmp_path_factory.mktemp("surface-clean")


@pytest.fixture(scope="module")
def marked(tmp_path_factory) -> Path:
    root = tmp_path_factory.mktemp("surface-marked")
    (root / "archive").mkdir()
    (root / "archive" / "SYNTHETIC").write_text("invented for the agent-surface tests\n")
    return root


@pytest.fixture(scope="module")
def every_result(clean) -> dict:
    """{op: (its document, the exact bytes printed)} for every market op, on an unmarked world."""
    out = {}
    for op, args in MARKET_CALLS.items():
        rec = cli(clean, *op.split("."), *args)
        out[op] = (ok(rec), rec["stdout"])
    return out


def probe(root: Path, code: str) -> dict:
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env(root), timeout=300,
                       stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stderr[-3000:]
    return json.loads(p.stdout.strip().splitlines()[-1])


# ---- 3. what must be read first, measured on the bytes printed ---------------------------------------------------------
def test_the_field_order_test_covers_every_market_op(clean):
    ops = probe(clean, r"""
import json
from chatlmp.agent.ops import registry
from chatlmp_markets.commands.common import MarketOp
# the generic market ops (the verifier and the release's fetch and build are ops of their own: tests/test_verify_*.py)
print(json.dumps(sorted(n for n, o in registry().items() if n.startswith("markets.") and isinstance(o, MarketOp))))
""")
    assert sorted(MARKET_CALLS) == ops


@pytest.mark.parametrize("op", [*MARKET_CALLS])
def test_notes_and_issues_lead_the_result(op, every_result):
    from chatlmp_markets.commands.common import READ_FIRST

    doc, text = every_result[op]
    keys = list(doc)
    lead = [k for k in READ_FIRST if k in doc]
    assert "notes" in lead or "market_notes" in lead or op in ("markets.nodes", "markets.params", "markets.list",
                                                                "markets.mitigation"), (op, keys)
    assert keys[:2] == ["command", "schema_version"] and keys[2:2 + len(lead)] == lead, (op, keys)


@pytest.mark.parametrize("op", [*MARKET_CALLS])
def test_nothing_bulky_comes_before_what_must_be_read(op, every_result):
    """Measured on the bytes printed: a `head -c` that keeps the start keeps every must-read field and no array of rows."""
    from chatlmp_markets.commands.common import READ_FIRST

    doc, text = every_result[op]
    arrays = [k for k, v in doc.items() if k != "market_notes" and isinstance(v, (list, dict)) and v and
              (isinstance(v, dict) or isinstance(v[0], dict)) and k != "provenance"]
    if not arrays:
        return
    first_array = min(text.index(f'"{k}": ') for k in arrays)
    for k in READ_FIRST:
        if k in doc:
            assert text.index(f'"{k}": ') < first_array, f"{op}: {k} comes after {[a for a in arrays if text.index(f'{chr(34)}{a}{chr(34)}: ') == first_array]}"


def test_a_job_reread_keeps_the_order(clean):
    args = ["--market", "fx_full", "--rung", "E0", "--days", "1"]
    job = ok(cli(clean, "markets", "backcast", *args, "--detach"))["job"]
    ok(cli(clean, "jobs", "wait", job))
    doc = ok(cli(clean, "jobs", "results", job))
    assert list(doc).index("notes") < list(doc).index("scores") and list(doc).index("issues") < list(doc).index("scores")


# ---- 2. invented data -----------------------------------------------------------------------------------------------
READ_DATA = {"markets.decompose", "markets.constraints", "markets.losses", "markets.sf", "markets.nodes",
             "markets.backcast", "markets.mitigation"}
# their contents are real, cited documents
TABLES_ONLY = {"markets.params", "markets.guide"}


@pytest.mark.parametrize("op", sorted(READ_DATA))
def test_a_marked_archive_says_so_at_the_top_of_every_read(op, marked):
    doc = ok(cli(marked, *op.split("."), *MARKET_CALLS[op]))
    keys = list(doc)
    assert keys[2] == "synthetic" and "invented for the agent-surface tests" in doc["synthetic"], (op, keys[:6])
    prov = doc["provenance"]
    assert prov["synthetic"] is True and "invented" in prov["synthetic_reason"] and prov["basis"] == "synthetic", (op, prov)


@pytest.mark.parametrize("op", sorted(TABLES_ONLY))
def test_a_marked_archive_leaves_real_tables_unmarked(op, marked):
    """MISO's agent test: a caveat attached to real parameters is wrong too."""
    doc = ok(cli(marked, *op.split("."), *MARKET_CALLS[op]))
    assert "synthetic" not in doc, op
    assert doc["provenance"]["synthetic"] is False and doc["provenance"]["basis"] != "synthetic", op


def test_the_marked_guide_and_listing_say_the_archive_is_invented(marked):
    assert "invented" in ok(cli(marked, "markets", "guide", "--market", "fx_full"))["market"]["synthetic"]
    listing = ok(cli(marked, "markets", "list"))
    row = next(m for m in listing["markets"] if m["id"] == "fx_full")
    assert "invented" in row["synthetic"] and listing["provenance"]["synthetic"] is True
    assert list(listing)[2] == "synthetic"


@pytest.mark.parametrize("op", sorted(READ_DATA | TABLES_ONLY | {"markets.list"}))
def test_an_unmarked_world_says_nothing_and_stays_published(op, every_result):
    doc, _ = every_result[op]
    assert "synthetic" not in doc and doc["provenance"]["synthetic"] is False, op
    assert doc["provenance"]["basis"] == ("inferred" if doc["provenance"]["inferred"] else "published")


def test_a_new_mark_is_a_new_run(clean, marked):
    args = ["markets", "decompose", "--market", "fx_full", "--day", "2026-01-05", "--limit", "5"]
    assert ok(cli(clean, *args))["provenance"]["run"] != ok(cli(marked, *args))["provenance"]["run"]


def test_the_default_mark_and_its_override(tmp_path):
    from chatlmp_markets.commands import common as K
    from chatlmp_markets.data import SYNTHETIC_FILE, MarketData, archive_mark

    assert archive_mark(None) is None and archive_mark(tmp_path) is None
    (tmp_path / SYNTHETIC_FILE).write_text("the reason\nmore\n")
    assert archive_mark(tmp_path, "prices") == "the reason" and archive_mark(tmp_path, "params") is None
    (tmp_path / SYNTHETIC_FILE).write_text("\n")
    assert SYNTHETIC_FILE in archive_mark(tmp_path)

    class Own(MarketData):
        def synthetic_mark(self, what="data"):
            return "invented in memory" if what == "prices" else None

    class Broken(MarketData):
        def synthetic_mark(self, what="data"):
            raise RuntimeError("boom")

    assert Own().synthetic_mark("prices") == "invented in memory"
    assert MarketData().synthetic_mark("prices") is None
    state = K.synthetic_fields((None, "its synthetic_mark() failed: RuntimeError: boom"))
    assert state["synthetic"] is None and "boom" in state["synthetic_reason"]
    assert K.basis_of([], None) == "published" and K.basis_of(["x"], True) == "synthetic"
    assert "UNKNOWN" in K.synthetic_warning(None, "because") and "SYNTHETIC" in K.synthetic_warning(True, "because")
    assert K.synthetic_state(Own(), "params") == (False, None) and K.synthetic_state(Own(), "prices") == (True, "invented in memory")
    broken = K.synthetic_state(Broken(), "prices")  # a broken check must not take a result down, and must not claim it is real
    assert broken[0] is None and "boom" in broken[1]


# ---- 1. the guides ------------------------------------------------------------------------------------------------------
def test_a_guide_with_a_market_leads_with_its_own_facts(clean):
    doc = ok(cli(clean, "markets", "guide", "--market", "fx_full"))
    keys = list(doc)
    assert keys.index("market") < keys.index("guide") < keys.index("text")
    assert doc["market"]["id"] == "fx_full" and doc["market"]["components"]
    for author in ("How a market plugs in", "How a package ships its guide", "Where each module is"):
        assert author not in doc["text"], author


def test_the_author_material_is_a_separate_call(clean):
    plain = ok(cli(clean, "markets", "guide"))
    authors = ok(cli(clean, "markets", "guide", "--authoring"))
    assert "How a market plugs in" not in plain["text"] and plain["loaded"]["markets"]
    for section in ("How a market plugs in", "How a package ships its guide", "Where each module is", "Hardening"):
        assert section in authors["text"], section
    assert '"docs/guide/pjm.md" = "chatlmp_pjm/docs/guide/pjm.md"' in authors["text"]


def test_every_guide_section_is_classified():
    from chatlmp_markets.commands.guide import AUTHOR_SECTIONS

    headings = re.findall(r"(?m)^## (.+)$", (ROOT / "docs/guide/markets.md").read_text())
    assert set(AUTHOR_SECTIONS) <= set(headings), AUTHOR_SECTIONS


def test_an_unknown_market_or_a_mixed_call_is_refused_with_the_fix(clean):
    err = check_error(cli(clean, "markets", "guide", "--market", "nothing_here"), "not_found")["error"]
    assert "fx_full" in err["message"] and "`uv sync --package chatlmp-<market>`" in err["fix"]
    assert "one of" in check_error(cli(clean, "markets", "guide", "--market", "fx_full", "--authoring"),
                                   "invalid_input")["error"]["message"]


def test_a_market_without_a_guide_of_its_own_says_so(clean):
    doc = ok(cli(clean, "markets", "guide", "--market", "fx_full"))
    assert doc["guide"] is None and "ships no guide" in doc["notes"][0]


PKG_PLUGIN = """
from dataclasses import replace
from chatlmp.plugins import Plugin
PLUGIN = Plugin(name="{name}", requires=("markets",))
def MARKET():
    from markets_world import full_market
    return replace(full_market(), id="{name}")
"""


def _package(tmp: Path, top: str, plugin: str, *, wheel: bool) -> Path:
    """A package in a wheel's layout (`docs/` beside the module), or a checkout's (`src/` beside `docs/`)."""
    base = tmp / top / ("wheel" if wheel else "src")
    (base / f"chatlmp_{top}").mkdir(parents=True)
    (base / f"chatlmp_{top}" / "__init__.py").write_text("")
    (base / f"chatlmp_{top}" / "plugin.py").write_text(plugin)
    return base


def _guide_at(base: Path, top: str, name: str, wheel: bool) -> Path:
    return (base / f"chatlmp_{top}" / "docs" / "guide" / name) if wheel else (base.parent / "docs" / "guide" / name)


def _shipped(tmp: Path, wheel: bool) -> tuple[Path, Path, dict]:
    """Two market packages: `fxpkg`, whose guide is named by its id, and `fx_dash`, whose id's `_` is written `-`."""
    m = _package(tmp, "fxpkg", PKG_PLUGIN.format(name="fxpkg"), wheel=wheel)
    d = _package(tmp, "fxdash", PKG_PLUGIN.format(name="fx_dash"), wheel=wheel)
    guides = {"fxpkg": _guide_at(m, "fxpkg", "fxpkg.md", wheel), "fx_dash": _guide_at(d, "fxdash", "fx-dash.md", wheel)}
    for g in guides.values():
        g.parent.mkdir(parents=True, exist_ok=True)
    guides["fxpkg"].write_text("# fxpkg's own guide\n\nThe real prose of this market.\n")
    guides["fx_dash"].write_text("# The dashed guide\n")
    return m, d, guides


@pytest.mark.parametrize("wheel", [True, False], ids=["wheel-layout", "checkout-layout"])
def test_a_package_ships_its_guide(tmp_path, wheel, clean):
    m, d, guides = _shipped(tmp_path, wheel)
    extra = {"PYTHONPATH": f"{C.FIXTURES}:{m}:{d}", "CHATLMP_PLUGINS": "chatlmp_markets.plugin,chatlmp_fxpkg.plugin,chatlmp_fxdash.plugin"}
    market = ok(cli(clean, "markets", "guide", "--market", "fxpkg", **extra))
    assert "The real prose of this market." in market["guide"] and list(market).index("market") < list(market).index("guide")
    assert market["provenance"]["read"]["package_guide"] == "fxpkg.md" and market["notes"] == []
    dashed = ok(cli(clean, "markets", "guide", "--market", "fx_dash", **extra))
    assert "The dashed guide" in dashed["guide"]
    assert dashed["provenance"]["read"]["package_guide"] == "fx-dash.md"
    guides["fxpkg"].write_text("# Edited\n")
    assert ok(cli(clean, "markets", "guide", "--market", "fxpkg", **extra))["guide"] == "# Edited\n"


def test_the_guide_doc_states_the_one_line_packaging_change():
    guide = (ROOT / "docs/guide/markets.md").read_text()
    assert "[tool.hatch.build.targets.wheel.force-include]" in guide and "one line" in guide.lower()


def test_a_market_statement_appears_once_in_the_brief(clean):
    doc = ok(cli(clean, "markets", "guide", "--market", "fx_full"))
    statements = doc["market"]["statements"]
    assert len(statements) == len(set(statements))


# ---- 4. per-interval constraints -----------------------------------------------------------------------------------
def test_constraints_interval_places_what_bound_in_one_interval(clean):
    day = ok(cli(clean, "markets", "constraints", "--market", "fx_full", "--day", "2026-01-05"))
    decomposed = ok(cli(clean, "markets", "decompose", "--market", "fx_full", "--day", "2026-01-05", "--interval", "7"))
    ends = decomposed["intervals"]
    doc = ok(cli(clean, "markets", "constraints", "--market", "fx_full", "--day", "2026-01-05", "--interval", "7"))
    assert doc["interval"] == ends[7] and doc["interval_index"] == 7 and doc["intervals_in_day"] == len(ends)
    assert doc["at_interval"] and all({"constraint", "mu", "shadow_price", "limit", "penalty_class", "m2m"} <= set(r) for r in doc["at_interval"])
    assert [r["mu"] for r in doc["at_interval"]] == sorted((r["mu"] for r in doc["at_interval"]), reverse=True)
    for k in ("binding_rows", "intervals", "total", "penalty_priced_rows"):
        assert doc[k] == day[k], k  # the day's own fields keep describing the day
    by_end = ok(cli(clean, "markets", "constraints", "--market", "fx_full", "--day", "2026-01-05", "--interval", ends[7]))
    assert by_end["at_interval"] == doc["at_interval"] and by_end["interval_index"] == 7


def test_constraints_interval_filters_and_refuses_like_decompose(clean):
    args = ["markets", "constraints", "--market", "fx_full", "--day", "2026-01-05"]
    one = ok(cli(clean, *args, "--interval", "7", "--constraint", "C1"))
    assert {r["constraint"] for r in one["at_interval"]} == {"C1"}
    assert "outside the day" in check_error(cli(clean, *args, "--interval", "99"), "invalid_input")["error"]["message"]
    check_error(cli(clean, *args, "--interval", "2031-01-01T00:00:00Z"), "not_found")


def test_a_day_without_interval_is_unchanged(clean):
    doc = ok(cli(clean, "markets", "constraints", "--market", "fx_full", "--day", "2026-01-05"))
    assert not {"interval", "at_interval", "interval_index", "intervals_in_day"} & set(doc)


def test_the_interval_help_says_what_the_index_counts_in_each_market(clean):
    for op in ("decompose", "constraints"):
        rec = cli(clean, "markets", op, "--help")
        assert rec["code"] == 0
        text = " ".join(rec["stdout"].split())
        assert "counts the day's intervals from 0" in text and "Operating-day clocks:" in text and "fx_full: America/New_York" in text, op


def test_interval_stamps_what_it_reads(clean):
    uncovered = probe(clean, r"""
import json
from chatlmp.agent.ops import get
from chatlmp_markets import testing as kit
print(json.dumps(kit.uncovered_reads(get("markets.constraints"), {"market": "fx_full", "day": "2026-01-05", "interval": "3"}, "fx_full")))
""")
    assert uncovered == []


# ---- 5. wording and help ---------------------------------------------------------------------------------------------
def _field(cls, name: str) -> str:
    return " ".join(cls.model_fields[name].description.split())


def test_constraints_counts_and_mu_are_defined():
    from chatlmp_markets.commands.markets import ConstraintsOut

    assert "one per constraint per interval" in _field(ConstraintsOut, "binding_rows")
    assert "per MWh in `currency`" in _field(ConstraintsOut, "constraints")


def test_days_and_start_are_hard_to_confuse(clean):
    text = " ".join(cli(clean, "markets", "backcast", "--help")["stdout"].split())
    assert "a COUNT of days" in text and "a DATE" in text
    assert "`--days` is a count (7) and `--start` a date" in text and text.index("is a count") < text.index("Time base:")
    err = check_error(cli(clean, "markets", "backcast", "--market", "fx_full", "--start", "7"), "invalid_input")["error"]
    assert "--days" in err["message"]


@pytest.mark.parametrize("op", ["markets.decompose", "markets.constraints", "markets.backcast", "markets.guide"])
def test_key_facts_come_before_the_shared_paragraph(op, clean):
    from chatlmp_markets.commands.common import NOTE

    args = op.split(".")
    text = " ".join(cli(clean, *args, "--help")["stdout"].split())
    shared = text.index(NOTE["signs"][:30])
    assert text.index("usage:") < shared and "options:" in text
    assert shared > 20, op


def test_a_loaded_markets_statements_come_before_the_shared_paragraph(tmp_path):
    from chatlmp_markets.commands.common import NOTE

    env_ = C.sandbox_env(CHATLMP_PLUGINS="chatlmp_markets.plugin,fx_mkt_full,fx_mkt_multi,fx_mkt_legacy_src", FX_MARKETS_ROOT=str(tmp_path))
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", "markets", "decompose", "--help"], capture_output=True, text=True,
                       env=env_, timeout=300, stdin=subprocess.DEVNULL)
    text = " ".join(p.stdout.split())
    assert re.search(r"For fx_\w+:", text), text[:400]
    assert text.index("For fx_") < text.index(NOTE["signs"][:30])


def test_a_summary_with_the_notes_keeps_them_once(clean):
    res = probe(clean, r"""
import json
from chatlmp.agent.ops import registry
from chatlmp_markets.commands import common as K
ops = [o for n, o in registry().items() if n.startswith("markets.") and isinstance(o, K.MarketOp)]
print(json.dumps({"counts": [o.summary.count(K.ALL_NOTES[:40]) for o in ops]}))
""")
    assert set(res["counts"]) == {1}
