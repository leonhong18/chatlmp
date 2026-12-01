"""The MISO `Market`: it builds, it passes the shared model's invariants, and every reference it holds resolves
(a parameter key in the tables, a catalogued `series:` or a catalogued `registry:`)."""
from __future__ import annotations

from datetime import date, timedelta

import pandas as pd
import pytest

from chatlmp_markets import Market, ModelError, check_market, derive_columns, schema
from chatlmp_markets.params import load, validate
from chatlmp_miso import market as M
from chatlmp_miso import rules, tables
from chatlmp_miso.rules import decompose, schedules

MKT = M.MARKET
TABLE = tables.table()


def test_tables_load_under_the_shared_reader():
    errors = [i for i in validate(tables.PARAMS, market="miso") if i.level == "error"]
    assert errors == []
    assert len(load(tables.PARAMS, market="miso")) == len(TABLE)


def test_hub_weights_are_equal_only_from_the_date_the_wording_is_seen():
    """BPM-010 r21 (2025-03-31) is the earliest saved text that says 'equal'; before it the tables say only 'fixed'."""
    first = tables.starts("hub.trading.weight_rule")[-1]
    assert first == date(2025, 3, 31)
    rule = lambda d: {w.id: w.rule for w in M.build(d).weight_sets}["hub_trading"]
    assert rule(first - timedelta(days=1)) == "fixed" and rule(first) == "equal"


def test_market_builds_and_is_the_plugins_market():
    from chatlmp_miso import plugin

    assert isinstance(MKT, Market) and MKT.id == plugin.NAME == "miso"
    assert plugin.MARKET() is MKT
    check_market(MKT)  # construction already ran it; run it again explicitly
    assert hash(MKT) == hash(M.build(M.AS_OF))  # frozen and deterministic


@pytest.mark.parametrize("day", [date(2024, 9, 30), date(2025, 9, 29), date(2025, 9, 30), date(2026, 2, 19)])
def test_market_builds_on_dated_boundaries(day):
    m = M.build(day)
    assert {p.id for p in m.products} == {p.id for p in MKT.products}


def test_no_build_before_the_tables_start():
    first = min(p.effective_from for p in TABLE if p.key == "time.base")
    with pytest.raises(tables.Unresolved):
        M.build(first - timedelta(days=1))


# ---- invariants 2-4 of the data model, checked here on MISO's own definition --------------------------------------
def test_invariant_3_every_product_sits_in_a_requirement_over_the_hierarchy():
    roots = {a.id for a in MKT.areas} | {s.id for s in MKT.location_sets}
    covered = set().union(*(r.products for r in MKT.requirements))
    assert covered == {p.id for p in MKT.products}
    assert all(r.locations in roots for r in MKT.requirements)


def test_invariant_4_runs_and_passes():
    runs = {r.id: r for r in MKT.runs}
    for r in MKT.runs:
        if r.role == "pricing":
            assert runs[r.from_run].role == "dispatch"
    assert set(MKT.processes()) == {"da", "rt"}
    assert MKT.price_setter("da").id == "da_market" and MKT.price_setter("rt").id == "rt"
    # the settling prices come from the pricing run, last in each price-setting pass
    for proc in ("da", "rt"):
        assert runs[MKT.price_setter(proc).runs[-1]].role == "pricing"
    assert not [r for r in MKT.runs if r.role == "adder"]  # MISO has no adder run


def test_invariant_2_components_sum_to_lmp_on_a_synthetic_row():
    # MEC is derived by the adapter (rules/decompose), so the identity is checked on a row that carries it.
    for source, (price, mec, mlc, mcc) in M.PRICE_SOURCES.items():
        s = schema(MKT.components, source, price, rounding=decompose.ROUNDING)
        frame = derive_columns(MKT.components, source, price,
                               pd.DataFrame({"location": ["a"], "interval_end": [0], mlc: [-1.25], mcc: [3.10], price: [41.85]}))
        assert frame[mec].iloc[0] == pytest.approx(41.85 + 1.25 - 3.10)
        row = frame.iloc[0].to_dict()
        assert s.check([row]).ok, source
        assert {c.sign_in(source) for c in s.components} == {1}


def test_one_reference_price_per_area():
    assert [a.id for a in MKT.areas] == ["MISO"] and MKT.links == ()
    a = MKT.area("MISO")
    assert a.energy_name == "MEC" and a.reference_da.kind == a.reference_rt.kind == "weights"


def test_a_broken_definition_fails_at_construction():
    from dataclasses import replace

    with pytest.raises(ModelError, match="sit in no requirement"):
        replace(MKT, requirements=tuple(r for r in MKT.requirements if "str" not in r.products))


# ---- every reference resolves ----------------------------------------------------------------------------------
def test_every_reference_resolves_through_the_resolver():
    assert M.resolver().unresolved(MKT) == []


def test_an_unsupplied_series_says_what_would_supply_it():
    with pytest.raises(tables.Unresolved, match="source file not yet identified"):
        M.resolver().value("series:reg_requirement", M.AS_OF)
    with pytest.raises(tables.Unresolved, match="node registry a person supplies"):
        M.resolver().members("registry:hub_members", M.AS_OF)
    assert M.resolver({"reg_requirement": lambda day, **kw: 900.0}).value("series:reg_requirement", M.AS_OF) == 900.0


def test_catalogued_series_document_real_keys():
    for name, (_what, _who, keys) in M.SERIES.items():
        assert keys, name
        for k in keys:
            assert k in TABLE, f"series {name} cites {k!r}, which is not in the tables"


def test_curves_penalties_and_transforms_resolve():
    assert {r.curve for r in MKT.requirements if r.curve} <= set(schedules.CURVES)
    assert {r.penalties for r in MKT.runs} == {schedules.PENALTY_TABLE}
    for r in MKT.runs:
        for t in r.transforms:
            assert t in M.TRANSFORMS, f"run {r.id}: transform {t!r} has no entry in market.TRANSFORMS"
    for t, keys in M.TRANSFORMS.items():
        for k in keys:
            assert k in TABLE, f"transform {t}: {k!r} is not in the tables"
    for k in M.MITIGATION_KEYS:
        assert k in TABLE


def test_every_key_the_definition_reads_exists():
    tables.READ.clear()
    M.build(M.AS_OF)
    assert tables.READ, "the build read no parameter"
    assert tables.READ <= set(TABLE.keys())


def test_rule_modules_declare_real_keys_and_read_only_those():
    for mod in rules.MODULES:
        assert mod.__doc__ and "must provide" in mod.__doc__, f"{mod.__name__}: docstring must say what the engine provides"
        missing = [k for k in mod.KEYS if k not in TABLE]
        assert not missing, f"{mod.__name__}.KEYS not in the tables: {missing}"


def test_the_package_names_no_hub_node_or_interface():
    """Hub, node and interface names are MISO's data: they come with the files and registry a person supplies, never
    with this package (the hub weight set's members are `registry:hub_members`)."""
    assert MKT.locations == ()
    assert {w.id: w.members for w in MKT.weight_sets}["hub_trading"] == "registry:hub_members"


def test_products_resolve_their_response_times_on_a_day():
    from chatlmp_markets.model.dated import resolve

    day = M.AS_OF
    assert all(p.response_min is None and p.response_key for p in MKT.products)  # keys, filled on the day
    p = {x.id: x for x in resolve(MKT, TABLE, day).products}
    assert p["reg"].response_min == tables.value("reserve.regulating.response_minutes", day) and p["reg"].mileage
    assert p["reg"].direction == "symmetric"
    assert p["spin"].response_min == p["supp"].response_min == tables.value("reserve.contingency.deploy_minutes", day)
    assert p["str"].response_min == tables.value("str.deploy_minutes", day)
    assert p["supp"].offline and p["str"].offline and not p["spin"].offline and not p["reg"].offline


def test_penalty_classes_name_dated_keys():
    from chatlmp_markets.model.dated import dated_keys, resolve

    assert all(c.bands == () for c in MKT.penalty_classes)
    assert dated_keys(MKT) <= set(TABLE.keys())
    for day in (date(2024, 9, 30), date(2026, 2, 19)):
        by = {c.id: c for c in resolve(M.market_on(day), TABLE, day).penalty_classes}
        assert by["rdt"].bands[0][1] == tables.value("tcdc.rdt.step1_price", day)
        assert by["rdt"].bands[1][1] == tables.value("tcdc.rdt.step2_price", day)
        assert by["tcdc_group1_irol"].bands
        assert by["m2m"].external == "series:m2m_monitoring_rto_shadow_price"


def test_load_zone_lag_is_od_minus_the_table_lag():
    lag = tables.value("load_zone.weight_lag_days", M.AS_OF)
    assert {w.id: w.lag for w in MKT.weight_sets}["load_zone"] == f"OD-{lag}"


def test_timeline_is_est_hour_ending():
    from chatlmp_markets.model.dated import clock_on

    assert MKT.time_base == "EST" and MKT.display_tz == "Etc/GMT+5"
    clock = clock_on(MKT, TABLE, M.AS_OF)
    assert clock["da"]["interval_min"] == tables.value("settlement.da.interval_minutes", M.AS_OF)
    assert clock["rt"]["interval_min"] == tables.value("rt.dispatch_interval_minutes", M.AS_OF)
    assert clock["da"]["deadlines"]["bid_close"] == tables.value("da.close", M.AS_OF)


def test_ladder_rungs_and_their_config():
    from chatlmp_markets.backcast import e0_spec, e1_spec

    rungs = {r.id: r for r in MKT.ladder}
    assert set(rungs) == {"E0", "E1", "E2", "E3", "E4"}
    assert e0_spec(MKT).rounding == decompose.ROUNDING
    assert e1_spec(MKT).shadow_sign == -1  # MISO posts shadow prices as -mu
    assert rungs["E2"].config["split_on"] == tables.starts("voll.pricing")[-1]
    assert rungs["E2"].config["settles"] == "ex_post"


def test_market_on_serves_each_day_and_clamps_before_the_tables():
    assert M.market_on(M.AS_OF) == M.build(M.AS_OF)
    first = M.RULE_START
    assert M.market_on(date(2023, 6, 1)) == M.build(first)  # the prices of an early day still get a definition
    with pytest.raises(tables.Unresolved):
        M.build(first - timedelta(days=1))


def test_lac_carries_day_ahead_commitments_and_declares_its_horizon():
    lac = next(p for p in MKT.rt_chain if p.id == "lac")
    assert lac.carry_da == ("da_market", "da_rac") and lac.commitment == "free"
    assert MKT.run("lac_scuc").horizon.key == "lac.horizon"


def test_rdt_is_in_the_market_and_regulation_is_symmetric():
    assert [r.id for r in MKT.injection_rows] == ["rdt"]
    assert MKT.product("reg").direction == "symmetric"
    assert MKT.component("energy").derived == {s: "remainder" for s in M.PRICE_SOURCES}

