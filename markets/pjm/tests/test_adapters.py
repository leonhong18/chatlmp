"""Every synthetic fixture parses, and each family's records mean what the adapters say they mean."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from chatlmp_pjm import data
from chatlmp_pjm.data import constraints, contingencies, model_files, prices, reserves
from chatlmp_pjm.data.common import AdapterError

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "tests" / "fixtures" / "pjm"
UTC = timezone.utc

# Every committed fixture -> the adapter that reads it.
FIXTURES = {f"{feed}.csv": feed for feed in data.FEEDS}
FIXTURES.update({
    "da_hrl_lmps_20251102.csv": "da_hrl_lmps", "da_hrl_lmps_20260308.csv": "da_hrl_lmps",
    "rt_fivemin_hrl_lmps_20251102.csv": "rt_fivemin_hrl_lmps",
    "lmp-bus-model.xlsx": "lmp-bus-model.xlsx", "lmp-hub-definitions.xlsx": "lmp-hub-definitions.xlsx",
    "lmp-aggregate-definitions.xlsx": "lmp-aggregate-definitions.xlsx",
    "lmp-interface-definitions.xlsx": "lmp-interface-definitions.xlsx",
    "20260916-network-model-update.xlsx": "network-model-update.xlsx",
    "pjm-contingency-list.xml": "pjm-contingency-list.xml",
    "2026-2029-long-term-ftr-auction-contingencies-modeled.csv": "long-term-ftr-auction-contingencies-modeled.csv",
})


def test_every_fixture_is_mapped_and_every_adapter_has_a_fixture():
    on_disk = {p.name for p in FIX.iterdir() if p.is_file()}
    assert on_disk == {*FIXTURES, "SYNTHETIC"}, "a fixture with no adapter, a mapped fixture missing, or the folder unmarked"
    assert set(FIXTURES.values()) == set(data.ADAPTERS)


@pytest.mark.parametrize("name", sorted(FIXTURES))
def test_every_fixture_parses(name):
    p = data.parse(FIXTURES[name], FIX / name)
    assert len(p) > 0
    for r in p.records:
        end = getattr(r, "interval_end", None)
        if end is not None:
            assert end.tzinfo is not None and end.utcoffset() == timedelta(0), "interval ends are canonical UTC"
            assert int(end.timestamp()) % 300 == 0


def test_fixtures_are_regenerated_exactly(tmp_path):
    """The committed fixtures are the generator's output (so they are synthetic, and stay in sync)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("make_fixtures", ROOT / "tests" / "fixtures" / "make_fixtures.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.main(tmp_path)
    assert {f.name for f in tmp_path.iterdir()} == {f.name for f in FIX.iterdir()}
    for f in FIX.iterdir():
        assert (tmp_path / f.name).read_bytes() == f.read_bytes(), f"{f.name} differs from the generator's output"


# ---- prices --------------------------------------------------------------------------------------------------
def test_price_columns_match_the_market_definition():
    from chatlmp_pjm.market import PRICE_FILES, SIGN
    for feed, cols in PRICE_FILES.items():
        assert prices.COLUMNS[feed] == cols
    assert prices.SIGN == SIGN == 1
    assert "energy" not in prices.COLUMNS["rt_unverified_fivemin_lmps"]


def test_lmp_components_sum_under_the_market_signs():
    from chatlmp_markets.model.components import schema
    from chatlmp_pjm.market import MARKET
    for feed in ("da_hrl_lmps", "rt_hrl_lmps", "rt_fivemin_hrl_lmps"):
        p = data.parse(feed, FIX / f"{feed}.csv")
        s = schema(MARKET.components, feed, prices.COLUMNS[feed]["lmp"], rounding=0.01)
        rep = s.check(prices.e0_rows(p))
        assert rep.ok, rep
        for r in p.records:
            assert abs(r.energy + r.congestion + r.loss - r.lmp) < 0.011


def test_lmp_record_fields():
    p = data.parse("da_hrl_lmps", FIX / "da_hrl_lmps.csv")
    r = p.records[0]
    assert (r.pnode_id, r.zone, r.voltage_kv, r.type, r.seconds) == (1000001, "AECO", 138.0, "LOAD", 3600)
    # 2026-07-14 00:00 EDT begins at 04:00 UTC; the hour ends at 05:00 UTC.
    assert r.interval_end == datetime(2026, 7, 14, 5, tzinfo=UTC)
    assert r.status == "final" and r.current is True and r.version == 1
    u = data.parse("rt_unverified_fivemin_lmps", FIX / "rt_unverified_fivemin_lmps.csv").records[0]
    assert u.energy is None and u.status == "unverified" and u.seconds == 300


def test_verified_over_unverified():
    v = data.parse("rt_fivemin_hrl_lmps", FIX / "rt_fivemin_hrl_lmps.csv")
    u = data.parse("rt_unverified_fivemin_lmps", FIX / "rt_unverified_fivemin_lmps.csv")
    later = [r for r in u.records if r.interval_end == max(x.interval_end for x in u.records)]
    vv = [r for r in v.records if r.interval_end not in {x.interval_end for x in later}]
    merged = prices.merge_verified(vv, u)
    assert len(merged) == len(u.records)
    for r in merged:
        assert r.status == ("unverified" if r.interval_end == later[0].interval_end else "verified")


def test_versions_keep_the_current_row():
    head, *rows = (FIX / "da_hrl_lmps.csv").read_text().splitlines()
    old = rows[0].replace(",TRUE,1", ",FALSE,1").replace("25.07", "99.07").replace("24.10", "98.10")
    new = rows[0].replace(",TRUE,1", ",TRUE,2")
    p = data.parse("da_hrl_lmps", "\n".join([head, old, new] + rows[1:]) + "\n")
    assert any("superseded" in i for i in p.issues)
    first = [r for r in p.records if r.pnode_id == 1000001][0]
    assert first.version == 2 and first.lmp == 25.07


# ---- constraints, reserves, offers, series ---------------------------------------------------------------------
def test_shadow_prices_read_their_interval_from_the_ending_columns():
    da = data.parse("da_marginal_value", FIX / "da_marginal_value.csv")
    rt = data.parse("rt_marginal_value", FIX / "rt_marginal_value.csv")
    assert {r.seconds for r in da.records} == {3600}
    assert {r.seconds for r in rt.records} == {300}
    assert ("ALDERTON-BIRCHVALE 230 KV", "BASE CASE") in constraints.by_constraint(da)


def test_penalty_overrides_by_day():
    p = data.parse("rt_default_mv_override", FIX / "rt_default_mv_override.csv")
    on = constraints.overrides_on(p, date(2026, 7, 3))
    assert on and all(v in (1000.0, 1500.0) for v in on.values())
    assert constraints.overrides_on(p, date(2026, 7, 1)) == {}


def test_reserves_map_services_and_check_the_cascade():
    p = data.parse("da_reserve_market_results", FIX / "da_reserve_market_results.csv")
    assert {r.product for r in p.records} == {"synchronized", "nonsynchronized"}
    head = "datetime_beginning_utc,datetime_beginning_ept,locale,service,mcp,mcp_capped\n"
    t = "7/14/2026 4:00:00 AM,7/14/2026 12:00:00 AM,PJM_RTO,{svc},{mcp},{mcp}\n"
    ok = head + t.format(svc="SR", mcp="12.00") + t.format(svc="PR", mcp="3.00")
    bad = head + t.format(svc="SR", mcp="2.00") + t.format(svc="PR", mcp="3.00")
    assert reserves.cascade_violations(data.parse("da_reserve_market_results", ok)) == []
    assert len(reserves.cascade_violations(data.parse("da_reserve_market_results", bad))) == 1
    odd = data.parse("da_reserve_market_results", head + t.format(svc="XYZ", mcp="1.00"))
    assert odd.records[0].product is None and any("XYZ" in i for i in odd.issues)


def test_offers_stay_masked():
    p = data.parse("energy_market_offers", FIX / "energy_market_offers.csv")
    assert p.meta["masked"] is True
    for o in p.records:
        assert o.masked and o.unit_code.startswith("M")
        assert [m for m, _ in o.points] == sorted(m for m, _ in o.points) and len(o.points) == 4
        assert not hasattr(o, "pnode_id") and not hasattr(o, "location")


def test_offer_points_out_of_order_are_refused():
    t = (FIX / "energy_market_offers.csv").read_text().replace("50.0,100.0", "100.0,50.0", 1)
    with pytest.raises(AdapterError, match="MW order"):
        data.parse("energy_market_offers", t)


def test_series_keys_values_and_vintages():
    p = data.parse("load_frcstd_7_day", FIX / "load_frcstd_7_day.csv")
    r = p.records[0]
    assert r.key == ("RTO",) and r.value("forecast_load_mw") is not None
    assert r.vintage == datetime(2026, 7, 13, 10, tzinfo=UTC)
    d = data.parse("day_inc_dec_utc", FIX / "day_inc_dec_utc.csv")
    assert [x.day for x in d.records] == [date(2026, 7, 14), date(2026, 7, 15), date(2026, 7, 16)]


# ---- model files -----------------------------------------------------------------------------------------------
def test_bus_model_and_definitions():
    bus = data.parse("lmp-bus-model.xlsx", FIX / "lmp-bus-model.xlsx")
    assert bus.meta["as_of"] == date(2026, 9, 16) and len(bus) == 8
    assert bus.records[4].voltage_kv == 34.5
    hubs = data.parse("lmp-hub-definitions.xlsx", FIX / "lmp-hub-definitions.xlsx")
    assert hubs.records[0].station == "ALDERTON" and hubs.records[0].factor == 0.25  # padding stripped
    agg = data.parse("lmp-aggregate-definitions.xlsx", FIX / "lmp-aggregate-definitions.xlsx")
    assert {r.kind for r in agg.records} == {"ZONE", "AGGREGATE", "INTERFACE"} and all(r.factor is None
                                                                                       for r in agg.records)
    iface = data.parse("lmp-interface-definitions.xlsx", FIX / "lmp-interface-definitions.xlsx")
    assert iface.meta["as_of"] == date(2023, 8, 23)
    assert any("MIXED*" in i for i in iface.issues)
    assert any("an invented interface made of other interfaces" in n for n in iface.meta["notes"])


def test_model_update_sections():
    p = data.parse("network-model-update.xlsx", FIX / "20260916-network-model-update.xlsx")
    by = {}
    for c in p.records:
        by.setdefault(c.section, []).append(c)
    assert {k: len(v) for k, v in by.items()} == {"buses_added": 2, "buses_deleted": 1, "buses_changed": 1,
                                                 "aggregates_added": 1}
    ch = by["buses_changed"][0]
    assert ch.equipment == "SOLAR" and ch.to.equipment == "SOLAR1"


def test_registry_rows_load_into_the_node_registry(tmp_path):
    from chatlmp_markets.nodes.registry import load
    bus = data.parse("lmp-bus-model.xlsx", FIX / "lmp-bus-model.xlsx")
    defs = [data.parse(n, FIX / n) for n in ("lmp-hub-definitions.xlsx", "lmp-aggregate-definitions.xlsx",
                                             "lmp-interface-definitions.xlsx")]
    rows = model_files.registry_rows(bus, *defs)
    model_files.write_registry(rows, tmp_path)
    reg = load(tmp_path, market="pjm")
    day = date(2026, 10, 1)
    assert len(reg.nodes_on(day, kind="pnode")) == 8
    w = reg.weights("3000001", day)
    assert w == {"1000001": 0.25, "1000004": 0.25, "1000007": 0.5}
    assert set(reg.weights("4000001", day)) == {"1000001", "1000004", "1000007"}  # a zone: membership only
    with pytest.raises(Exception):
        reg.node("1000001", date(2026, 9, 15))  # dated from the file's own as-of day


def test_registry_rows_use_data_miner_factors():
    bus = data.parse("lmp-bus-model.xlsx", FIX / "lmp-bus-model.xlsx")
    agg = data.parse("lmp-aggregate-definitions.xlsx", FIX / "lmp-aggregate-definitions.xlsx")
    fac = model_files.parse_agg_definitions(
        "effective_date_ept,terminate_date_ept,agg_pnode_id,agg_pnode_name,bus_pnode_id,bus_pnode_name,"
        "bus_pnode_factor\n6/1/2026 12:00:00 AM,,4000002,PSEG,1000002,X,0.75\n"
        "6/1/2026 12:00:00 AM,,4000002,PSEG,1000005,Y,0.25\n")
    rows = model_files.registry_rows(bus, agg, factors=fac)
    pseg = [a for a in rows["aggregates"] if a["id"] == "4000002"][0]
    assert pseg["rule"] == "fixed"
    assert {m["node"]: m["weight"] for m in rows["memberships"] if m["aggregate"] == "4000002"} == \
        {"1000002": "0.75", "1000005": "0.25"}


def test_contingency_list_and_station_edges():
    from chatlmp_markets.nodes.graph import StationGraph
    p = data.parse("pjm-contingency-list.xml", FIX / "pjm-contingency-list.xml")
    assert p.meta["count"] == 4 and p.meta["active"] == 3
    edges = contingencies.station_edges(p)
    assert [(a, b, kv) for a, b, kv, _km, _s in edges] == [("ALDERTON", "BIRCHVAL", 230.0),
                                                           ("CEDARHOL", "DUNMORE", 500.0)]
    g = StationGraph(edges)
    assert {n[0] for n in g.neighbours("ALDERTON")} == {"BIRCHVAL"}


def test_contingency_list_refuses_a_doctype():
    x = (FIX / "pjm-contingency-list.xml").read_text().replace("<Contingencies ", "<!DOCTYPE x [<!ENTITY a 'b'>]>"
                                                                                 "<Contingencies ", 1)
    with pytest.raises(AdapterError, match="DOCTYPE"):
        data.parse("pjm-contingency-list.xml", x.encode())


def test_ftr_contingencies():
    p = data.parse("long-term-ftr-auction-contingencies-modeled.csv",
                   FIX / "2026-2029-long-term-ftr-auction-contingencies-modeled.csv")
    assert p.meta["posted"] == date(2026, 1, 1) and len(p) == 3


def test_unknown_names_are_refused():
    with pytest.raises(AdapterError):
        data.parse("not_a_feed", "x")
    with pytest.raises(AdapterError, match="LMP"):
        prices.parse("da_marginal_value", FIX / "da_marginal_value.csv")


def test_no_private_paths_or_internal_names_in_the_data_layer():
    """Home-folder paths always; any other word from the list kept outside the repository (`private_words.py`)."""
    from private_words import leaks

    paths = sorted((ROOT / "src" / "chatlmp_pjm" / "data").rglob("*.py")) + \
        [ROOT / "src" / "chatlmp_pjm" / "files.py"] + sorted((ROOT / "tests").glob("*.py")) + \
        sorted((ROOT / "tests" / "fixtures").glob("*.py")) + sorted(p for p in FIX.iterdir() if p.suffix in
                                                                       (".csv", ".xml"))
    for path in paths:
        found = leaks(path.read_text(encoding="utf-8"))
        assert not found, f"{path.name} contains {found}"
