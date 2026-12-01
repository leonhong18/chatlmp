"""What the first all-together product test and the first real-file runs found in this package, each held by a test on
synthetic data: the currency label, "no data" against "no feature", expected refusals on the browser's route, `check_e0` on
real days, and the view's presentation. The markets are `fx_cad`, `fx_empty` and `fx_gapped` (`tests/fixtures/`)."""
from __future__ import annotations

import dataclasses
import datetime as dt
import json
import re
import subprocess
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

import fx_mkt_empty
import fx_mkt_gapped
import schemas as S
from chatlmp_markets.backcast import E0Spec, check_e0, check_e1, e0_spec, e1_spec, score
from chatlmp_markets.model import Location, ModelError, currency_on, dated_keys, money, per_mwh, resolve, schema

from conftest import SANDBOX, sandbox_env
from test_markets_ops import check_error, document

PLUGINS = "chatlmp_markets.plugin,fx_mkt_full,fx_mkt_bare,fx_mkt_cad,fx_mkt_empty,fx_mkt_gapped"
FX_ROOT = SANDBOX / "fixture-real-days"
EXT = Path(__file__).resolve().parents[1] / "frontend-ext"
DAY = "2026-01-05"


def env(plugins: str = PLUGINS) -> dict:
    return sandbox_env(CHATLMP_PLUGINS=plugins, FX_MARKETS_ROOT=str(FX_ROOT))


def cli(*args: str) -> dict:
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *args], capture_output=True, text=True, env=env(),
                       timeout=300, stdin=subprocess.DEVNULL)
    return {"argv": ["chatlmp", *args], "code": p.returncode, "stdout": p.stdout, "stderr": p.stderr}


def probe(code: str, plugins: str = PLUGINS) -> dict:
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env(plugins), timeout=300,
                       stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stderr[-3000:]
    return json.loads(p.stdout.strip().splitlines()[-1])


def listed(market: str) -> dict:
    return next(m for m in document(cli("markets", "list"))["markets"] if m["id"] == market)


# ---- currency ---------------------------------------------------------------------------------------------------------
def test_money_is_written_from_its_currency_and_never_converted():
    assert money("USD", 12.5) == "$12.50" and money("CAD", 12.5) == "C$12.50" and money("CAD", -0.5, ".4f") == "-C$0.5000"
    assert money("EUR", 2) == "EUR 2.00" and per_mwh("USD") == "$/MWh" and per_mwh("CAD") == "C$/MWh" and per_mwh("EUR") == "EUR/MWh"


def test_a_market_defaults_to_us_dollars_and_refuses_a_code_that_is_not_one():
    m = S.case("pjm").market
    assert m.currency == "USD" and m.currency_key is None
    assert dataclasses.replace(m, currency="CAD").currency == "CAD"
    for bad in ("usd", "$", "CA", "CADD", "", 840):
        with pytest.raises(ModelError, match="currency"):
            dataclasses.replace(m, currency=bad)


def test_the_currency_can_be_dated_through_a_parameter_key():
    class Table:
        def value(self, key, day):
            assert key == "market.currency"
            return "USD" if day < dt.date(2026, 1, 6) else "CAD"

    m = dataclasses.replace(S.case("pjm").market, currency_key="market.currency")
    assert "market.currency" in dated_keys(m)
    assert currency_on(m, Table(), dt.date(2026, 1, 5)) == "USD"
    assert resolve(m, Table(), dt.date(2026, 1, 6)).currency == "CAD"
    assert currency_on(S.case("pjm").market, None, dt.date(2026, 1, 6)) == "USD"


def test_a_dated_value_that_is_not_a_code_is_refused():
    class Table:
        def value(self, key, day):
            return "dollars"

    m = dataclasses.replace(S.case("pjm").market, currency_key="market.currency")
    with pytest.raises(ModelError, match="ISO 4217"):
        currency_on(m, Table(), dt.date(2026, 1, 5))


def test_markets_list_gives_each_markets_own_currency():
    assert listed("fx_cad")["currency"] == "CAD" and listed("fx_full")["currency"] == "USD"


@pytest.mark.parametrize("args", [
    ("markets", "decompose", "--market", "fx_cad", "--day", DAY, "--limit", "2"),
    ("markets", "constraints", "--market", "fx_cad", "--day", DAY),
    ("markets", "losses", "--market", "fx_cad", "--day", DAY, "--limit", "2"),
    ("markets", "sf", "--market", "fx_cad", "--day", DAY, "--limit", "2"),
    ("markets", "backcast", "--market", "fx_cad", "--rung", "E0"),
    ("markets", "params", "--market", "fx_cad", "--at", DAY),
    ("markets", "mitigation", "--market", "fx_cad", "--case", "peak"),
], ids=lambda a: a[1])
def test_results_that_carry_money_name_the_currency(args):
    assert document(cli(*args))["currency"] == "CAD"


def test_the_guide_states_the_markets_currency():
    brief = document(cli("markets", "guide", "--market", "fx_cad"))["market"]
    assert brief["currency"]["code"] == "CAD" and "CAD" in brief["currency"]["note"]


def test_e0_reasons_label_money_in_the_markets_currency():
    c = S.case("pjm")
    frame = c.frame.copy()
    frame.loc[frame.index[0], c.market.ladder[0].config["price"]] += 5.0  # breaks the identity at one row
    usd = check_e0(c.market, e0_spec(c.market), frame)
    cad = check_e0(dataclasses.replace(c.market, currency="CAD"), e0_spec(c.market), frame)
    assert any("$0.0" in r for r in usd.reasons) and not any("C$" in r for r in usd.reasons)
    assert any("C$0.0" in r for r in cad.reasons) and not any(re.search(r"(?<!C)\$", r) for r in cad.reasons)


def test_e1_reasons_label_money_in_the_markets_currency():
    c = S.case("pjm")
    m = dataclasses.replace(c.market, currency="CAD")
    spec = dataclasses.replace(e1_spec(m), congestion_median=-1.0)  # no residual is at or below a negative bar
    r = check_e1(m, spec, S.run_e0(c), c.constraints)
    assert any("median C$" in x and "> -C$1" in x for x in r.reasons), r.reasons


def test_a_scoreboard_carries_its_currency():
    frame = pd.DataFrame({"rung": ["E0"], "metric": ["identity"], "hour_class": ["normal"], "error": [0.01]})
    board = score(frame, "x", currency="CAD")
    assert board.to_json()["currency"] == "CAD" and "≤ C$0.01" in board.to_markdown() and "C$/MWh" in board.to_markdown()
    assert score(frame, "x").to_json()["currency"] == "USD"


# ---- "no data" is not "no feature" ------------------------------------------------------------------------------------
def test_a_package_without_the_member_gets_the_developers_hint():
    e = check_error(cli("markets", "decompose", "--market", "fx_bare"), "unavailable")["error"]
    assert e["details"]["cause"] == "no_member" and "MarketData." in e["fix"]


def test_a_member_that_found_nothing_gives_the_markets_reason_and_no_developers_hint():
    e = check_error(cli("markets", "decompose", "--market", "fx_empty"), "unavailable")["error"]
    assert e["details"]["cause"] == "no_data" and e["details"]["reason"] == fx_mkt_empty.REASON
    assert fx_mkt_empty.REASON in e["message"] and "MarketData" not in e["fix"] and "def " not in e["fix"]


def test_the_listing_separates_what_a_package_gives_from_what_it_holds():
    bare, empty = listed("fx_bare"), listed("fx_empty")
    assert not bare["gives"]["prices"] and not bare["has"]["prices"]
    assert empty["gives"]["prices"] and not empty["has"]["prices"]


def test_a_definition_that_lacks_something_is_no_member():
    got = probe(r"""
import json
from chatlmp_markets.commands import common as K
print(json.dumps([K.package_gives(K.market("fx_empty"), m) for m in
                  ("the E0 rung of Market.ladder", "price_days() and prices(day, source)", "nodes_dir()")]))
""")
    assert got == [False, True, False]


def test_a_constraints_member_that_takes_no_source_is_no_member_for_that_source():
    got = probe(r"""
import json
from chatlmp_markets.commands import common as K
print(json.dumps([K.package_gives(K.market("fx_full"), "constraints(day, price_source)"),
                  K.package_gives(K.market("fx_full"), "constraints(day)")]))
""")
    assert got == [False, True]


def test_the_view_shows_the_markets_reason_and_keeps_the_hint_for_a_missing_member():
    src = (EXT / "panels" / "common.tsx").read_text()
    assert "cause === 'no_member'" in src and "reason ??" in src and "!(cause === 'no_data' && reason)" in src
    tabs = (EXT / "markets.tsx").read_text()
    assert "m.gives" in tabs and "no data on file for this market" in tabs


# ---- expected refusals on the browser's route ---------------------------------------------------------------------------
def test_the_view_status_is_200_only_for_expected_refusals_and_status_is_unchanged():
    got = probe(r"""
import json
from chatlmp_markets import api
print(json.dumps({"view": {c: api.view_status(c) for c in ("unavailable", "not_found", "invalid_input", "refused", "internal", "solve_failed")},
                  "status": {c: api.STATUS[c] for c in ("unavailable", "not_found")}}))
""")
    assert got["view"] == {"unavailable": 200, "not_found": 200, "invalid_input": 400, "refused": 403, "internal": 500,
                           "solve_failed": 422}
    assert got["status"] == {"unavailable": 409, "not_found": 404}, "other packages' routes read STATUS"


def test_the_route_answers_an_expected_refusal_with_200_and_the_error_document():
    got = probe(r"""
import json
from chatlmp_markets import api
print(json.dumps([api.run("markets.decompose", {"market": "fx_empty"}), api.run("markets.decompose", {"market": "fx_full", "day": "2031-01-01"}),
                  api.run("no_such_op", {})[0], api.run("markets.decompose", {"market": "fx_full", "bogus": 1})[0]]))
""")
    (a, doc), (b, day), unknown, bad = got
    assert a == 200 and doc["error"]["code"] == "unavailable"
    assert b == 200 and day["error"]["code"] == "not_found"
    assert unknown == 404 and bad == 400


def test_the_client_reads_a_refusal_from_the_document_not_the_status():
    assert "!res.ok || doc?.error" in (EXT / "api.ts").read_text()


# ---- check_e0 on real days -------------------------------------------------------------------------------------------
def _with_proxy(name: str = "pjm"):
    """A case with one location marked as a proxy bus and a congestion that only that location carries, in hours nothing
    binds. Returns (market, frame, spec, the proxy, the hours)."""
    c = S.case(name)
    hours = list(S._unconstrained(c.world))
    assert hours, "the fixture world needs an hour with nothing binding"
    proxy = "N03"
    area = c.market.areas[0].id
    m = dataclasses.replace(c.market, locations=(*c.market.locations, Location(proxy, "proxy", area)))
    spec = e0_spec(m)
    comp = m.component("congestion")
    frame = c.frame.copy()
    at = frame[spec.location].astype(str).eq(proxy) & frame[spec.interval].isin(hours)
    frame.loc[at, comp.column(spec.source)] += comp.sign_in(spec.source) * 5.0
    frame.loc[at, spec.price] += 5.0
    return m, frame, spec, proxy, hours


def test_by_default_a_proxy_bus_is_held_to_the_unconstrained_check():
    m, frame, spec, proxy, hours = _with_proxy()
    r = check_e0(m, spec, frame, unconstrained=hours)
    assert not r.unconstrained.ok and any("unconstrained" in x and proxy in x for x in r.reasons), r.reasons


def test_a_market_can_exempt_named_location_kinds():
    m, frame, spec, proxy, hours = _with_proxy()
    r = check_e0(m, dataclasses.replace(spec, unconstrained_exempt=("proxy",)), frame, unconstrained=hours)
    assert r.ok, r.reasons
    assert r.unconstrained.exempt == len(hours) and r.unconstrained.rows > 0
    assert any("exempt" in n and "proxy" in n and "$5.0" in n for n in r.notes), r.notes


def test_an_exemption_leaves_the_other_locations_held():
    m, frame, spec, proxy, hours = _with_proxy()
    comp = m.component("congestion")
    at = frame[spec.location].astype(str).eq("N04") & frame[spec.interval].isin(hours)
    frame.loc[at, comp.column(spec.source)] += comp.sign_in(spec.source) * 5.0
    frame.loc[at, spec.price] += 5.0
    r = check_e0(m, dataclasses.replace(spec, unconstrained_exempt=("proxy",)), frame, unconstrained=hours)
    assert not r.ok and any("N04" in x for x in r.reasons) and not any(proxy in x for x in r.reasons)


def test_an_exemption_naming_no_location_kind_is_refused():
    with pytest.raises(ValueError, match="location kinds"):
        E0Spec("s", "p", unconstrained_exempt=("proxy_bus",))
    with pytest.raises(ValueError, match="not one string"):
        E0Spec("s", "p", unconstrained_exempt="proxy")


def test_a_market_wide_setting_holds_for_every_source():
    from chatlmp_markets.model import Rung

    r = Rung("E0", "m", "b", config={"unconstrained_exempt": ["proxy"], "constraints_complete": False, "default_source": "a",
                                     "sources": [{"source": "a", "price": "p"}, {"source": "b", "price": "q", "constraints_complete": True}]})
    a, b = E0Spec.from_rung(r, "a"), E0Spec.from_rung(r, "b")
    assert a.unconstrained_exempt == ("proxy",) == b.unconstrained_exempt
    assert a.constraints_complete is False and b.constraints_complete is True


def test_a_residual_of_exactly_the_tolerance_passes():
    c = S.case("pjm")
    s = schema(c.market.components, e0_spec(c.market).source, e0_spec(c.market).price, 0.01, 0.01)
    cols = {name: np.zeros(1) for name in s.columns}
    cols[s.price] = np.array([27.12])
    energy = next(x for x in s.components if x.id == "energy").column(s.source)
    cols[energy] = np.array([27.11])
    assert abs(27.12 - 27.11) > 0.01, "the float this test exists for"
    assert s.check_columns(cols).ok
    cols[energy] = np.array([27.10])
    assert not s.check_columns(cols).ok


def test_an_unconstrained_residual_of_exactly_the_tolerance_passes():
    m, frame, spec, proxy, hours = _with_proxy()
    comp = m.component("congestion")
    tol = spec.schema(m.components).tol
    at = frame[spec.location].astype(str).eq(proxy) & frame[spec.interval].isin(hours)
    for bump, want in ((tol + 1e-13, True), (tol + 0.002, False)):
        f = frame.copy()
        f.loc[at, comp.column(spec.source)] = comp.sign_in(spec.source) * bump
        f.loc[at, spec.price] = f.loc[at, [x.column(spec.source) for x in spec.schema(m.components).components]].sum(axis=1)
        assert check_e0(m, spec, f, unconstrained=hours).unconstrained.ok is want


def test_an_incomplete_constraint_list_does_not_fail_a_good_day():
    doc = document(cli("markets", "decompose", "--market", "fx_gapped", "--day", DAY, "--limit", "2"))
    assert doc["ok"], doc["reasons"]
    assert any("not complete" in n for n in doc["notes"])
    board = document(cli("markets", "backcast", "--market", "fx_gapped", "--rung", "E0"))
    assert board["ok"], board["reasons"]
    assert sum("not complete" in n for n in board["notes"]) == 1, "said once, not once a day"


def test_a_complete_list_still_fails_the_same_hour():
    c = S.case("pjm")
    spec = e0_spec(c.market)
    hour = sorted(c.constraints["interval_end"].unique())[3]
    bound = set(c.constraints["interval_end"]) - {hour}
    r = check_e0(c.market, spec, c.frame, unconstrained=[t for t in pd.unique(c.frame[spec.interval]) if t not in bound])
    assert not r.ok and any("unconstrained" in x for x in r.reasons), "the setting is what lets this day pass"


def test_an_incomplete_list_leaves_the_hour_classes_to_the_prices():
    from chatlmp_markets.backcast.e0 import _score_rows

    c = S.case("pjm")
    r = check_e0(c.market, e0_spec(c.market), c.frame)
    hour = sorted(c.constraints["interval_end"].unique())[3]
    classes = _score_rows("E0", r.errors, r.canonical, None, None, r.energy_series)
    assert set(classes[classes["interval_end"] == hour]["hour_class"]) != {"uncongested"}, "congestion marks the hour as bound"


def test_an_unsigned_row_stays_in_the_constraints_view_and_leaves_e1():
    shown = document(cli("markets", "constraints", "--market", "fx_gapped", "--day", DAY, "--limit", "1000"))
    assert fx_mkt_gapped.UNSIGNED in {x["constraint"] for x in shown["constraints"]}
    assert any("no canonical sign" in n for n in shown["notes"])
    sf = document(cli("markets", "sf", "--market", "fx_gapped", "--day", DAY, "--limit", "100"))
    assert not any("negative canonical shadow prices" in r for r in sf["reasons"]), sf["reasons"]
    assert fx_mkt_gapped.UNSIGNED not in {x["constraint"] for x in sf["constraints"]}
    assert any(fx_mkt_gapped.UNSIGNED in n and "no canonical sign" in n for n in sf["notes"])


def test_without_the_flag_the_same_row_is_called_out():
    c = S.case("pjm")
    odd = c.constraints.iloc[[0]].assign(constraint="ODD", shadow_price=-99.0 * e1_spec(c.market).shadow_sign)
    r = check_e1(c.market, e1_spec(c.market), S.run_e0(c), pd.concat([c.constraints, odd], ignore_index=True))
    assert any("ODD" in x and "negative canonical" in x for x in r.reasons), r.reasons


def test_a_table_of_only_unsigned_rows_scores_nothing_and_does_not_crash():
    c = S.case("pjm")
    r = check_e1(c.market, e1_spec(c.market), S.run_e0(c), c.constraints.assign(sign_bearing=False))
    assert r.constraints == 0 and any("no canonical sign" in n for n in r.notes)


@pytest.mark.parametrize("cell,leaves", [(False, True), (0, True), ("N", True), ("no", True), (True, False), (1, False), ("Y", False),
                                         (None, False), ("", False)])
def test_only_a_cell_that_says_no_leaves_e1(cell, leaves):
    from chatlmp_markets.backcast.e1 import _says_no

    assert _says_no(cell) is leaves


# ---- presentation ------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("tz,label", [("Etc/GMT+5", "EST (UTC−5, no daylight saving)"), ("Etc/GMT+6", "CST (UTC−6, no daylight saving)"),
                                      ("Etc/GMT+3", "UTC−3, no daylight saving"), ("Etc/GMT-2", "UTC+2, no daylight saving"), ("Etc/GMT+0", "UTC"),
                                      ("America/New_York", "America/New_York"), ("UTC", "UTC")])
def test_a_fixed_zone_reads_as_people_read_it(tz, label):
    got = probe(rf"""
import json
from chatlmp_markets.commands import common as K
print(json.dumps(K.tz_label("{tz}")))
""", "chatlmp_markets.plugin")
    assert got == label


def test_the_listing_gives_the_label_beside_the_zone():
    m = listed("fx_full")
    assert m["display_tz_label"] and m["display_tz"]


def test_no_panel_writes_dollars_by_hand():
    for f in [*(EXT / "panels").glob("*.tsx"), EXT / "markets.tsx"]:
        text = f.read_text()
        assert not re.search(r"F\.(usd|usd0|signedUsd)\(", text.replace("F.usd(v, digits)", "")), f.name
        assert "$/MWh" not in text.replace("`$/MWh`, `C$/MWh`", ""), f.name


def test_the_price_chart_thins_its_hour_labels():
    src = (EXT / "panels" / "prices.tsx").read_text()
    assert "tickEvery={Math.max(1, Math.ceil(labels.length / 8))}" in src


def test_the_header_shortens_a_long_area_list_and_names_the_currency():
    src = (EXT / "markets.tsx").read_text()
    assert "areaText(" in src and "m.display_tz_label" in src and "prices in {m.currency}" in src


def test_the_reserves_panel_reads_both_spellings_of_the_prefix():
    src = (EXT / "panels" / "reserves.tsx").read_text()
    assert "prefix: 'reserve'," in src and "reserves?" in src
