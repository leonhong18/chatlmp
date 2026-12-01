"""The PJM `Market`: it builds, it passes the shared model's invariants, and every value and key it holds comes from
the parameter tables. Synthetic rows only."""
from __future__ import annotations

from dataclasses import replace
from datetime import date

import pytest

from chatlmp_markets import Market, ModelError, check_market, schema
from chatlmp_markets.model import Resolver, clock_on, dated_keys, resolve
from chatlmp_markets.model.refs import references, unparsed_lags
from chatlmp_markets.params import MissingParam, ParamTable
from chatlmp_markets.registry import NotDefinedOn

from chatlmp_pjm import market as pm
from chatlmp_pjm.market import AS_OF, MARKET, build
from chatlmp_pjm.rules import penalties, reserves, tps
from chatlmp_pjm.tables import Reads, table, text_list


def test_market_builds_and_passes_the_invariants():
    assert isinstance(MARKET, Market) and MARKET.id == "pjm"
    check_market(MARKET)  # invariants 2-4 and every cross-reference (also run on construction)
    assert MARKET.display_tz == "America/New_York"
    assert hash(MARKET) == hash(build())  # deterministic


def test_one_area_with_a_load_weighted_reference():
    (a,) = MARKET.areas
    assert (a.id, a.interconnection, a.energy_name) == ("PJM", "east", "System Energy Price")
    assert a.reference_da.kind == a.reference_rt.kind == "weights"
    ws = {w.id: w for w in MARKET.weight_sets}
    assert ws[a.reference_rt.weights].members == "loss.reference_weights_rt"
    assert ws[a.reference_da.weights].members == "loss.reference_weights_da"
    assert MARKET.links == ()


def test_the_definition_names_no_pjm_location():
    """Hubs, zones and interface points are PJM's own, read from the files a person saved (`locations.py`): the
    definition lists none, and builds with no list or count of them."""
    assert MARKET.locations == ()
    assert {w.id for w in MARKET.weight_sets} == {"reference.da", "reference.rt"}


@pytest.mark.parametrize("name,kind,want", [("ALPHA HUB", "HUB", "hub.ALPHA"), ("ALPHA-BRAVO HUB", "hub", "hub.ALPHA_BRAVO"),
                                            ("ZONE ALPHA", "ZONE", "zone.ZONE ALPHA"), ("NORTH", "INTERFACE", "interface.NORTH"),
                                            ("ALDERTON 138 KV T1", "LOAD", None), ("", "HUB", None)])
def test_a_location_is_read_from_a_files_own_name_and_type(name, kind, want):
    from chatlmp_pjm.locations import location_of

    assert location_of(name, kind) == want


def test_reserve_cascade_and_hierarchy():
    req = {r.id: r for r in MARKET.requirements}
    assert req["synchronized.rto"].products == {"synchronized"}
    assert req["primary.rto"].products == {"synchronized", "nonsynchronized"}
    assert req["30min.rto"].products == {"synchronized", "nonsynchronized", "secondary"}
    assert "30min.subzone" not in req  # reserve.subzone_30min_default = not_modelled
    (sub,) = MARKET.location_sets
    assert (sub.id, sub.within, sub.relation) == ("subzone", ("PJM",), "nest")
    assert {p.id: p.response_key for p in MARKET.products} == {"synchronized": "reserve.sync_response_time",
                                                                "nonsynchronized": "reserve.sync_response_time",
                                                                "secondary": "reserve.secondary_response_time"}
    day = resolve(MARKET, table(), AS_OF)
    assert {p.id: p.response_min for p in day.products} == {"synchronized": 10, "nonsynchronized": 10, "secondary": 30}
    for r in MARKET.requirements:  # every quantity and curve names a builder that exists
        assert r.quantity.removeprefix(reserves.PREFIX) in reserves.QUANTITY
        assert r.curve.removeprefix(reserves.PREFIX) in reserves.CURVES
    res = Resolver(table(), builders=reserves.BUILDERS)
    assert not res.unresolved(MARKET, ("builder",))
    assert res.value("builder:pjm.reserves.primary", AS_OF, mssc_mw=1000) == pytest.approx(1800)


def test_runs_passes_and_price_setters():
    assert MARKET.price_setter("da").id == "da_market"
    assert MARKET.price_setter("rt").id == "rt_sced"
    assert MARKET.run("da_pricing").from_run == "da_spd" and MARKET.run("lpc").from_run == "rt_sced"
    assert {r.role for r in MARKET.runs} == {"dispatch", "pricing"}  # PJM has no adder run
    for r in MARKET.runs:
        if r.role == "dispatch":
            assert not r.publishes  # quantities only: prices come from the pricing runs
    assert {"energy", "congestion", "loss", "synchronized"} <= MARKET.run("da_pricing").publishes
    assert MARKET.da_passes[0].mitigation == "pjm.tps:DA_stage2"
    for p in (*MARKET.da_passes, *MARKET.rt_chain):
        assert p.mitigation is None or p.mitigation.startswith("pjm.tps:")


def test_penalty_tables_resolve():
    assert all(not c.bands and c.band_keys for c in MARKET.penalty_classes)  # the numbers come on a day
    classes = {c.id: c for c in resolve(MARKET, table(), AS_OF).penalty_classes}
    assert classes["da_dispatch"].bands == ((0, 30000),) and classes["da_pricing"].bands == ((0, 2000),)
    for r in MARKET.runs:
        assert r.penalties in penalties.TABLES
        for cid in (penalties.TABLES[r.penalties] or {}).values():
            assert cid in classes


def test_components_and_the_e0_identity_on_synthetic_rows():
    assert {c.id for c in MARKET.components} == {"energy", "congestion", "loss"}
    for source, cols in pm.PRICE_FILES.items():
        s = schema(MARKET.components, source, cols["lmp"])
        good = {cols["energy"]: 31.20, cols["congestion"]: -4.05, cols["loss"]: 0.61, cols["lmp"]: 27.76}
        bad = dict(good, **{cols["lmp"]: 29.00})
        rep = s.check([good, good])
        assert rep.ok and rep.rows == 2
        assert s.check([good, bad]).failures == 1


def test_ladder():
    assert [r.id for r in MARKET.ladder] == ["E0", "E1", "E2", "E3"]
    e0 = MARKET.ladder[0]
    # interval_minutes (interface v3): each source states its interval length, so a cut day fails E0's coverage
    assert [dict(s) for s in e0.config["sources"]] == [{"source": "da_hrl_lmps", "price": "total_lmp_da",
                                                        "rounding": 0.01, "aggregate_tolerance": 0.01,
                                                        "interval_minutes": 60}]
    assert [(s["source"], s["interval_minutes"]) for s in e0.config["extra_sources"]] == [
        ("rt_hrl_lmps", 60), ("rt_fivemin_hrl_lmps", 5)]
    t = table()
    for k in e0.config["switch_dates"]:
        assert k in t


def test_every_key_the_definition_reads_exists_and_none_is_pending():
    r = Reads()
    build(r)
    t = table()
    assert r.keys_read, "the definition read no keys"
    assert not [k for k in r.keys_read if k not in t]
    assert not [k for k in r.keys_read if ".pending_" in k or k.startswith("pending_")]
    # the keys the records store (not resolve) are among them
    stored = {w.members for w in MARKET.weight_sets} | {s.members for s in MARKET.location_sets if s.members}
    assert {k for k in stored if not k.startswith("registry:")} <= r.keys_read
    assert {k for k in stored if k.startswith("registry:")} == \
        {f"registry:{w.id}" for w in MARKET.weight_sets if not w.id.startswith("reference.")} - \
        {"registry:interface.IMO"} | {"registry:reserve.subzone"}


def _edited(**values) -> ParamTable:
    """The package's table with the in-force row of some keys given another value (a synthetic table)."""
    t = table()
    out = []
    for p in t:
        if p.key in values and p.covers(AS_OF):
            p = replace(p, value=values[p.key])
        out.append(p)
    return ParamTable("pjm", out)


def test_values_follow_the_tables_not_the_code():
    m = build(_edited(**{"tcpf.da_pricing_run": 2500, "reserve.secondary_response_time": 25,
                         "reserve.subzone_30min_default": "modelled"}))
    day = resolve(m, _edited(**{"tcpf.da_pricing_run": 2500, "reserve.secondary_response_time": 25}), AS_OF)
    assert {c.id: c.bands for c in day.penalty_classes}["da_pricing"] == ((0, 2500),)
    assert day.product("secondary").response_min == 25
    assert "30min.subzone" in {r.id for r in m.requirements}


def test_a_rule_change_the_definition_does_not_know_is_refused():
    with pytest.raises(ModelError, match="loss.reference_kind"):
        build(_edited(**{"loss.reference_kind": "single_bus"}))
    with pytest.raises(ModelError, match="interface.weight_basis"):
        build(_edited(**{"interface.weight_basis": "equal"}))


def test_other_days():
    assert build(as_of=date(2027, 1, 4)) == MARKET  # nothing in the tables changes by then
    with pytest.raises(ModelError, match="dispatch/pricing split"):
        build(as_of=date(2021, 1, 4))  # before the split the structure is not defined


def test_a_day_before_the_document_dated_rows_keeps_its_structure():
    day = date(2026, 1, 9)
    m = build(as_of=day)
    assert m.id == "pjm" and {loc.id for loc in m.locations} == {loc.id for loc in MARKET.locations}
    assert not m.product("synchronized").response_key and m.product("synchronized").response_min == 10  # from row one
    assert {"reserve.sync_response_time"} <= pm.structure_backfill(as_of=day)
    assert pm.structure_backfill(as_of=AS_OF) == frozenset()
    resolved = pm.on_day(day)  # keyed numbers are in force that day
    assert {c.id: c.bands for c in resolved.penalty_classes}["da_pricing"] == ((0, 2000),)
    # the DA pricing penalty is in force from 2021-09-01 (IMM 2025 SOM s.3 p.202); this test once asserted a refusal on
    # 2023-01-09, when the table started the key at the tariff page stamp (2023-06-01)
    assert {c.id: c.bands for c in pm.on_day(date(2023, 1, 9)).penalty_classes}["da_pricing"] == ((0, 2000),)
    later = ParamTable("pjm", [p for p in table() if not (p.key == "tcpf.da_pricing_run"
                                                           and p.effective_from < date(2023, 6, 1))])
    with pytest.raises(MissingParam):
        resolve(build(as_of=date(2023, 1, 9)), later, date(2023, 1, 9))  # a priced key with no row: never backfilled


def test_market_on_day_is_what_the_plugin_serves():
    from chatlmp_pjm import plugin

    assert plugin.MARKET_ON(AS_OF) == MARKET
    # interface v3: a day before the definition is NotDefinedOn (a MarketRegistryError, not a ModelError), naming the
    # first day it describes; `registry.on` then answers "ask for a day from 2021-09-01", not an internal error
    with pytest.raises(NotDefinedOn) as e:
        plugin.MARKET_ON(date(2021, 1, 4))
    assert e.value.since == date(2021, 9, 1) and not isinstance(e.value, ModelError)
    with pytest.raises(ModelError):
        build(as_of=date(2021, 1, 4))  # the builder's own guard stays


def test_market_clock():
    assert MARKET.time_base == "EPT" and MARKET.display_tz == "America/New_York"
    clock = clock_on(MARKET, table(), AS_OF)
    assert (clock["da"]["interval_min"], clock["rt"]["interval_min"]) == (60, 5)
    assert clock["da"]["deadlines"]["bid_close"] == "11:00"
    assert text_list(clock["da"]["deadlines"]["intraday_commitment_runs"]) == ("09:00", "14:15", "18:00")
    assert clock["rt"]["cadence_min"] == 5


def test_v2_forms_are_used():
    assert {w.rule for w in MARKET.weight_sets if w.id.startswith("reference.")} == {"load_same_interval"}
    assert all(w.lag is None for w in MARKET.weight_sets)
    assert dated_keys(MARKET) >= {"tcpf.da_dispatch_run", "reserve.sync_response_time", "settlement.da_interval"}
    assert MARKET.run("it_sced").horizon.key == "clock.it_sced_horizon"
    assert next(p for p in MARKET.rt_chain if p.id == "it_sced").carry_da == ("da_market", "rac", "intraday_rac")
    assert next(p for p in MARKET.da_passes if p.id == "da_market").horizon.key == "clock.da_horizon_rsc"
    assert not unparsed_lags(MARKET)
    assert not {u for u in references(MARKET) if u.ref.scheme == "key" and u.text.startswith("pjm.")}


def test_mitigation_stages_match_the_tables():
    where = {p.mitigation.split(":", 1)[1] for p in (*MARKET.da_passes, *MARKET.rt_chain) if p.mitigation}
    assert where == {"DA_stage2", "IT_SCED", "ASO_regulation"}
    assert not tps.applies_to_replays(None, AS_OF)
