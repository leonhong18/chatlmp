"""What the market packages asked of the generic ops, each on its own synthetic provider (`fixtures/hooks_world.py`):
several price sources with a default, source-aware constraints, days and stamps; the hooks for a market's own notes, next
steps and no-data reason; adapter findings; market-to-market rows; and a `--limit` that no longer sticks to a job's result."""
from __future__ import annotations

import json
import subprocess
import sys

import pytest

from conftest import SANDBOX, sandbox_env
from test_markets_ops import check_error, document

import hooks_world as W

PLUGINS = "chatlmp_markets.plugin,fx_mkt_full,fx_mkt_multi,fx_mkt_legacy_src"
FX_ROOT = SANDBOX / "fx-hooks"
M, LEGACY = "fx_multi", "fx_legacy_src"
D1, D2 = "2026-01-05", "2026-01-06"
SOURCE = W.case().source


def env() -> dict:
    return sandbox_env(CHATLMP_PLUGINS=PLUGINS, FX_MARKETS_ROOT=str(FX_ROOT))


def cli(*args: str, timeout: float = 300) -> dict:
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *args], capture_output=True, text=True, env=env(),
                       timeout=timeout, stdin=subprocess.DEVNULL)
    return {"argv": ["chatlmp", *args], "code": p.returncode, "stdout": p.stdout, "stderr": p.stderr}


def probe(code: str) -> dict:
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env(), timeout=300, stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stderr[-3000:]
    return json.loads(p.stdout.strip().splitlines()[-1])


# ---- several sources --------------------------------------------------------------------------------------------------
def test_an_unqualified_call_stays_valid_and_reads_the_default_source():
    doc = document(cli("markets", "decompose", "--market", M, "--day", D2))
    assert doc["source"] == SOURCE and doc["ok"]


def test_a_second_source_is_reachable_by_name():
    doc = document(cli("markets", "decompose", "--market", M, "--day", D2, "--source", W.RT))
    assert doc["source"] == W.RT and doc["provenance"]["read"]["source"] == W.RT


def test_a_source_the_market_does_not_list_is_refused_naming_them():
    err = check_error(cli("markets", "decompose", "--market", M, "--source", "nope"), "invalid_input")["error"]
    assert "nope" in err["message"] and W.RT in err["fix"] and SOURCE in err["fix"]


def test_an_unlisted_source_is_refused_even_by_a_provider_that_raises_on_it():
    got = probe(r"""
import json
from chatlmp.agent.errors import AgentError
from chatlmp.agent.ops import registry, validate
from chatlmp_markets import data
from chatlmp_markets.commands import common as K
from chatlmp_markets.commands.markets import E0_READ, _day_extra
class Raises(data.MarketData):
    def price_days(self, price_source=None):
        if price_source == "nope": raise KeyError(price_source)
        return ()
    def vintage(self, what, day=None, price_source=None):
        if price_source == "nope": raise KeyError(price_source)
K.data_for = lambda m: Raises()
op = registry()["markets.decompose"]
try:
    _day_extra(validate(op, {"market": "fx_multi", "source": "nope"}), *E0_READ)
    print(json.dumps({"code": None}))
except AgentError as e:
    print(json.dumps({"code": e.code, "message": e.message}))
""")
    assert got["code"] == "invalid_input" and "nope" in got["message"]


def test_a_provider_answering_none_for_a_sources_days_has_no_days():
    got = probe(r"""
import json
from chatlmp_markets import data
from chatlmp_markets.commands import common as K
class Nothing(data.MarketData):
    def price_days(self, price_source=None): return None
print(json.dumps(K.days_of(K._Guarded("market", "m", Nothing()), "x")))
""")
    assert got == []


def test_markets_list_names_every_source_and_the_default():
    row = next(x for x in document(cli("markets", "list", "--market", M))["markets"] if x["id"] == M)
    assert row["price_sources"] == [SOURCE, W.RT] and row["default_source"] == SOURCE


def test_a_days_list_is_per_source_and_a_refused_day_says_the_markets_own_reason():
    err = check_error(cli("markets", "decompose", "--market", M, "--day", D1, "--source", W.RT), "not_found")["error"]
    assert "build no day before" in err["message"] and err["details"]["reason"].startswith("this market's tables")


def test_a_refusal_for_the_default_source_names_another_source_with_prices():
    """A market whose default source had no prices on file refused with "no published prices yet" and no word that
    another of its sources had them, so a user who filed one product only was told the market had no prices."""
    e = sandbox_env(CHATLMP_PLUGINS="chatlmp_markets.plugin,fx_mkt_rt_only", FX_MARKETS_ROOT=str(FX_ROOT))

    def run(*args: str) -> dict:
        p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *args], capture_output=True, text=True, env=e,
                           timeout=300, stdin=subprocess.DEVNULL)
        return {"argv": ["chatlmp", *args], "code": p.returncode, "stdout": p.stdout, "stderr": p.stderr}

    err = check_error(run("markets", "decompose", "--market", "fx_rt_only"), "unavailable")["error"]
    assert f"`--source {W.RT}`" in err["fix"] and err["details"]["sources_on_file"] == [W.RT], err
    err = check_error(run("markets", "decompose", "--market", "fx_rt_only", "--day", D2), "unavailable")["error"]
    assert f"`--source {W.RT}`" in err["fix"], err
    doc = document(run("markets", "decompose", "--market", "fx_rt_only", "--day", D2, "--source", W.RT))
    assert doc["source"] == W.RT and "error" not in doc, doc


def test_constraints_are_the_named_sources():
    default = document(cli("markets", "constraints", "--market", M, "--day", D2))
    named = document(cli("markets", "constraints", "--market", M, "--day", D2, "--source", W.RT))
    assert 0 < named["binding_rows"] < default["binding_rows"]


def test_backcast_uses_that_sources_bars_and_days():
    plain = document(cli("markets", "backcast", "--market", M, "--rung", "E0"))
    named = document(cli("markets", "backcast", "--market", M, "--rung", "E0", "--source", W.RT))
    assert plain["source"] == SOURCE and named["source"] == W.RT and named["days"] == [D2] and plain["days"] == [D1, D2]
    assert any(b["le"] == 777.0 for b in named["bars"]) and not any(b["le"] == 777.0 for b in plain["bars"])


def test_backcast_e1_uses_that_sources_overrides():
    doc = document(cli("markets", "backcast", "--market", M, "--rung", "E1", "--source", W.RT))
    assert doc["source"] == W.RT and any(b["le"] == 555.0 for b in doc["bars"])


def test_the_e0_spec_keeps_its_old_refusal_when_a_rung_leaves_the_default_open():
    from chatlmp_markets.backcast import E0Spec
    from chatlmp_markets.model import Rung

    a, b = {"source": "a", "price": "p"}, {"source": "b", "price": "p"}
    with pytest.raises(ValueError, match="several sources"):
        E0Spec.from_rung(Rung("E0", "m", "b", config={"sources": (a, b)}))
    assert E0Spec.from_rung(Rung("E0", "m", "b", config={"sources": (a, b), "default_source": "b"})).source == "b"
    assert E0Spec.from_rung(Rung("E0", "m", "b", config={"sources": (a,), "extra_sources": (b,)})).source == "a"
    assert E0Spec.from_rung(Rung("E0", "m", "b", config={"sources": (a,), "extra_sources": (b,)}), "b").source == "b"
    assert E0Spec.from_rung(Rung("E0", "m", "b", config={**a, "extra_sources": (b,)})).source == "a"


def test_e1_overrides_apply_only_to_their_source():
    from chatlmp_markets.backcast import E1Spec
    from chatlmp_markets.model import Rung

    r = Rung("E1", "m", "b", config={"congestion_p99": 0.05, "by_source": {"rt": {"congestion_p99": 0.5}}})
    assert E1Spec.from_rung(r).congestion_p99 == 0.05 and E1Spec.from_rung(r, "rt").congestion_p99 == 0.5


def test_a_provider_with_no_source_argument_still_loads_and_answers_for_the_default():
    doc = document(cli("markets", "sf", "--market", LEGACY, "--day", D2))
    assert doc["source"] == SOURCE


def test_a_packages_own_argument_named_source_is_never_given_a_price_source():
    got = probe(r"""
import datetime as dt, json
from chatlmp_markets.commands import common as K
from chatlmp_markets.commands.markets import _constraints
import hooks_world as W
d = K._Guarded("market", "fx_full", W.ProcessData())
m = K.market("fx_full")
source = W.case().source
c = _constraints(m, d, dt.date(2026, 1, 6), required=True, source=source)
print(json.dumps({"rows": len(c), "days": [x.isoformat() for x in K.days_of(d, source)]}))
""")
    assert got["rows"] > 0 and got["days"] == [D1, D2]


def test_a_market_with_no_default_source_keeps_reading_its_one_constraints_member():
    got = probe(r"""
import datetime as dt, json
from dataclasses import replace
from chatlmp_markets.commands import common as K
from chatlmp_markets.commands.markets import _constraints, _default_source
from chatlmp_markets.model import Rung
import hooks_world as W
m = W.legacy_market()
e0 = dict(m.ladder[0].config)
a = {k: e0[k] for k in ("source", "price")}
open_rung = Rung("E0", "m", "b", config={"sources": (a, {**a, "source": W.RT})})
m = replace(m, ladder=(open_rung, *m.ladder[1:]))
c = _constraints(m, K._Guarded("market", "fx_full", W.LegacyData()), dt.date(2026, 1, 6), required=True, source=W.RT)
print(json.dumps({"default": _default_source(m), "rows": len(c)}))
""")
    assert got["default"] is None and got["rows"] > 0


def test_a_percent_in_a_note_does_not_break_help():
    got = probe(r"""
import contextlib, io, json
from chatlmp.agent.cli import main
from chatlmp_markets import data
from chatlmp_markets.commands import common as K
class Pct(data.MarketData):
    def notes(self, op): return ("within 1% of the hub",)
K.data_for = lambda m: Pct()
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    code = main(["markets", "--help"])
from chatlmp.agent.ops import registry
print(json.dumps({"code": code, "summary": registry()["markets.decompose"].summary, "result": K.market_notes("fx_full", "markets.decompose")}))
""")
    assert got["code"] == 0 and "1 percent of the hub" in got["summary"] and got["result"] == ["within 1% of the hub"]


def test_the_default_source_gets_its_own_e1_overrides_named_or_not():
    got = probe(rf"""
import json
from dataclasses import replace
from chatlmp_markets.backcast import e1_spec
from chatlmp_markets.commands.markets import _default_source
from chatlmp_markets.model import Rung
import hooks_world as W
m = W.full_market()
src = _default_source(m)
e1 = {{**dict(m.ladder[1].config), "by_source": {{src: {{"shadow_sign": -1}}}}}}
m = replace(m, ladder=(m.ladder[0], Rung("E1", "m", "b", config=e1), *m.ladder[2:]))
print(json.dumps({{"unnamed": e1_spec(m, None or _default_source(m)).shadow_sign, "named": e1_spec(m, src).shadow_sign}}))
""")
    assert got == {"unnamed": -1, "named": -1}, "the op resolves the default before it looks up the overrides"


def test_m2m_text_flags_read_as_the_table_means():
    from chatlmp_markets.commands.markets import _is_true

    assert [_is_true(v) for v in ("N", "no", "", None, float("nan"), False, 0)] == [False] * 7
    assert [_is_true(v) for v in ("Y", "yes", "true", 1, True)] == [True] * 5


def test_a_provider_with_no_source_argument_is_never_scored_against_another_process():
    p = cli("markets", "decompose", "--market", LEGACY, "--day", D2, "--source", W.RT)
    assert any("constraints not read" in n for n in document(p)["notes"]), "prices still answer, and say what was not read"
    err = check_error(cli("markets", "sf", "--market", LEGACY, "--day", D2, "--source", W.RT), "unavailable")["error"]
    assert "constraints(day, price_source)" in err["fix"] and err["details"]["needs"] == "constraints(day, price_source)"
    con = check_error(cli("markets", "constraints", "--market", LEGACY, "--day", D2, "--source", W.RT), "unavailable")["error"]
    assert W.RT in con["message"]


def test_a_changed_file_of_the_named_source_changes_the_run():
    got = probe(rf"""
import json
from chatlmp.agent.ops import registry, validate
from chatlmp_markets.commands.markets import _day_extra, E0_READ
op = registry()["markets.decompose"]
print(json.dumps(_day_extra(validate(op, {{"market": "{M}", "source": "{W.RT}", "day": "{D2}"}}), *E0_READ)))
""")
    assert got["prices"]["source"] == W.RT


# ---- the hooks -------------------------------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def help_seen() -> dict:
    return probe(r"""
import contextlib, io, json
from chatlmp.agent.cli import main
from chatlmp.agent.mcp import tool_def
from chatlmp.agent.ops import registry
def help_of(*words):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = main([*words, "--help"])
    return code, buf.getvalue()
op = registry()["markets.decompose"]
out = {"code": help_of("markets", "decompose")[0], "help": help_of("markets", "decompose")[1], "next": op.next, "summary": op.summary,
       "tool": tool_def(op)["description"], "losses": registry()["markets.losses"].summary,
       "schema_next": registry()["schema"].fn(registry()["schema"].input.model_validate({"command": "markets.decompose"}), None)["next"]}
# what a package does today still works, next to the hook
op.next = [*op.next, "for x: appended by a package"]
out["after_append"] = op.next
print(json.dumps(out))
""")


def test_a_markets_notes_reach_its_help_and_mcp_description(help_seen):
    for text in (help_seen["help"], help_seen["summary"]):
        one_line = " ".join(text.split())
        assert f"For {M}: {W.MARKET_NOTE}" in one_line and W.SECOND_NOTE in one_line, text[:200]
    # the core's MCP tool description is the op's brief, which points at the whole summary (where the notes are)
    assert "The whole summary: `schema` with command 'markets decompose'" in help_seen["tool"], help_seen["tool"][:600]


def test_a_markets_next_lines_reach_help_and_schema(help_seen):
    want = f"for {M}: {W.NEXT_LINE}"
    assert want in help_seen["next"] and want in help_seen["schema_next"] and want in help_seen["help"]


def test_a_long_note_keeps_whole_statements_and_points_at_the_guide(help_seen):
    assert W.LONG_NOTE in help_seen["losses"] and "A second statement" not in help_seen["losses"]
    assert f"markets guide --market {LEGACY}" in help_seen["losses"]


def test_an_appended_next_line_still_stands_beside_the_hook(help_seen):
    assert "for x: appended by a package" in help_seen["after_append"]
    assert sum(x == f"for {M}: {W.NEXT_LINE}" for x in help_seen["after_append"]) == 1


def test_the_result_carries_that_markets_notes_and_no_others():
    doc = document(cli("markets", "decompose", "--market", M, "--day", D2))
    assert doc["market_notes"] == [W.MARKET_NOTE, W.SECOND_NOTE]
    assert document(cli("markets", "decompose", "--market", "fx_full", "--day", D2))["market_notes"] == []


@pytest.mark.parametrize("args", [("decompose", "--day", D2), ("params", "--at", D2)])
def test_a_result_carries_its_markets_credit_at_the_top_and_in_table_output(args):
    """`MarketData.credit` on every generic result on that market, top level and among what is read first; table output
    prints it whole (a statement in `market_notes` is cut there). A market that gives none adds no field."""
    from chatlmp_markets.commands.common import READ_FIRST

    doc = document(cli("markets", args[0], "--market", M, *args[1:]))
    assert doc["credit"] == W.CREDIT
    lead = [k for k in READ_FIRST if k in doc]
    assert "credit" in lead and list(doc)[2:2 + len(lead)] == lead
    assert "credit" not in document(cli("markets", args[0], "--market", "fx_full", *args[1:]))
    p = cli("markets", args[0], "--market", M, *args[1:], "--format", "table")
    assert p["code"] == 0, p["stderr"][-2000:]
    assert any(line.startswith("credit") and line.endswith(W.CREDIT) for line in p["stdout"].splitlines()), p["stdout"][:2000]


def test_a_credit_hook_that_fails_costs_the_line_not_the_result():
    got = probe(r"""
import json
from chatlmp.agent.ops import Ctx, registry, validate
from chatlmp_markets import data
from chatlmp_markets.commands import common as K
class Broken(data.MarketData):
    def credit(self):
        raise RuntimeError("invented failure")
inner = K.data_for
K.data_for = lambda m: Broken() if m == "fx_multi" else inner(m)
out = K._noted("markets.guide", lambda inp, ctx: {})(validate(registry()["markets.guide"], {"market": "fx_multi"}), Ctx())
print(json.dumps(out))
""")
    assert "credit" not in got and any("its credit() failed" in x for x in got["market_notes"])


def test_the_guide_brief_gives_a_markets_notes_in_full():
    doc = document(cli("markets", "guide", "--market", LEGACY))
    assert doc["market"]["notes"]["markets.losses"] == [W.LONG_NOTE, "A second statement."]


def test_a_markets_own_reason_replaces_the_shared_wording_and_the_developers_hint_goes():
    err = probe(rf"""
import datetime as dt, json
from chatlmp.agent.ops import registry
from chatlmp_markets.commands import common as K
m = K.market("{M}")
e = K.refuse(m, "published prices on 2026-01-05", "prices(day, source)", day=dt.date(2026, 1, 5))
print(json.dumps({{"message": e.message, "fix": e.fix, "details": e.details}}))
""")
    assert err["message"].endswith("this market's tables build no day before 2026-01-06") and " yet" not in err["message"]
    assert "MarketData.prices" not in err["fix"] and err["details"]["reason"] and err["details"]["cause"] == "no_data"


def test_a_broken_hook_never_replaces_a_refusal_or_breaks_help():
    got = probe(r"""
import datetime as dt, json
from chatlmp.agent.ops import registry
from chatlmp_markets import data
from chatlmp_markets.commands import common as K
class Bad(data.MarketData):
    def notes(self, op): raise RuntimeError("boom")
    def next_steps(self, op): raise RuntimeError("boom")
    def no_data_reason(self, what, day=None, source=None): raise RuntimeError("boom")
real = K.data_for
K.data_for = lambda m: Bad()
m = K.market("fx_full")
op = registry()["markets.decompose"]
e = K.refuse(m, "published prices", "prices(day, source)")
print(json.dumps({"message": e.message, "summary": op.summary, "next": op.next, "notes": K.market_notes("fx_full", "markets.decompose")}))
""")
    assert "yet" in got["message"] and "boom" not in got["summary"] and all("boom" not in n for n in got["next"])
    assert got["notes"] and "notes() failed: RuntimeError: boom" in got["notes"][0]


# ---- findings and market-to-market rows --------------------------------------------------------------------------------
def test_an_adapters_findings_reach_the_result():
    assert any(f"a finding about {SOURCE}" in i for i in document(cli("markets", "decompose", "--market", M, "--day", D2))["issues"])
    assert any("constraints: a finding" in i for i in document(cli("markets", "constraints", "--market", M, "--day", D2))["issues"])
    assert any(i.startswith(D2) for i in document(cli("markets", "backcast", "--market", M, "--rung", "E0"))["issues"])


def test_market_to_market_rows_are_counted_and_absent_means_unknown():
    doc = document(cli("markets", "constraints", "--market", M, "--day", D2, "--limit", "500"))
    assert doc["m2m_rows"] == sum(c["m2m"] for c in doc["constraints"]) and doc["m2m_rows"] > 0
    plain = document(cli("markets", "constraints", "--market", "fx_full", "--day", D2))
    assert plain["m2m_rows"] is None and all(c["m2m"] is None for c in plain["constraints"])


# ---- the back-cast's --limit -------------------------------------------------------------------------------------------
def test_a_job_stores_every_row_and_each_call_applies_its_own_limit():
    args = ("markets", "backcast", "--market", "fx_full", "--rung", "E0", "--days", "2")
    first = document(cli(*args, "--limit", "1"))
    assert len(first["scores"]) == 1 and first["scores_total"] > 1
    again = document(cli(*args, "--limit", "100000"))
    assert again["provenance"]["cached"] is True and len(again["scores"]) == first["scores_total"]


def test_a_direct_call_is_cut_too():
    got = probe("""
import json
from chatlmp.agent.ops import run_op
print(json.dumps(run_op("markets.backcast", {"market": "fx_full", "rung": "E0", "limit": 1})))
""")
    assert len(got["scores"]) == 1 and got["scores_total"] > 1


def test_jobs_results_with_no_limit_shows_what_the_job_was_asked_for():
    args = ("markets", "backcast", "--market", "fx_full", "--rung", "E0", "--start", D2, "--days", "1")
    first = document(cli(*args, "--detach"))
    job = first["job"] if isinstance(first.get("job"), str) else first["job"]["id"]
    assert document(cli("jobs", "wait", job, "--timeout-s", "60"))["state"] == "done"
    default = document(cli("jobs", "results", job))
    assert len(default["scores"]) == default["scores_total"] > 10
    assert len(document(cli("jobs", "results", job, "--limit", "3"))["scores"]) == 3


def test_a_stored_results_notes_are_read_again():
    got = probe(rf"""
import json
from chatlmp.agent.ops import registry, validate
from chatlmp_markets.commands.markets import _backcast_shown
op = registry()["markets.backcast"]
inp = validate(op, {{"market": "{M}", "rung": "E0", "limit": 1}})
print(json.dumps(_backcast_shown({{"scores": [1, 2, 3], "market_notes": ["old"]}}, inp, None)))
""")
    assert got["scores"] == [1] and got["market_notes"] == []
