"""SPP's `Market`: it builds from the tables, passes the shared model's invariants, reads only keys the tables hold,
and names only keys the tables hold or references the package declares (`references.py`)."""
from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta

import pytest

from chatlmp_markets import Market, check_market, clock_on, dated_keys, resolve, schema
from chatlmp_markets.model.refs import references as refs
from chatlmp_spp import market as M
from chatlmp_spp import references
from chatlmp_spp.files import FAMILIES
from chatlmp_spp.rules import areas, demand_curves, fast_start, mitigation, products
from chatlmp_spp.tables import KEYS_MD, MissingParam, Reader, table

DAY = date(2026, 11, 7)  # the day the tables were read; the earliest day that builds today


@pytest.fixture(scope="module")
def built():
    r = Reader(DAY)
    return M.build_with(r), r


def test_it_builds_and_passes_the_invariants(built):
    m, _ = built
    assert isinstance(m, Market) and m.id == "spp" and m.display_tz == "America/Chicago"
    check_market(m)  # invariants 2-4 and every cross-reference (construction already ran them)
    assert m == M.build(DAY) and hash(m) == hash(M.build(DAY))  # deterministic and frozen


def test_the_current_market_builds():
    assert M.current().id == "spp"


def test_areas_and_links(built):
    m, r = built
    assert [(a.id, a.interconnection, a.energy_name) for a in m.areas] == [("SWPP", "east", "MEC"),
                                                                         ("SWPW", "west", "MEC")]
    for a in m.areas:
        assert a.reference_da.kind == a.reference_rt.kind == "weights"
    ws = {w.id: w for w in m.weight_sets}
    assert ws["ref_da_swpp"].rule == "load_lagged" and ws["ref_da_swpp"].lag == "OD-7"
    assert [(link.id, link.kind, link.a, link.b, link.limit_ab) for link in m.links] == [
        ("miles_city", "dc", "SWPP", "SWPW", "dc_tie.miles_city.nominal_mw"),
        ("stegall", "dc", "SWPP", "SWPW", "dc_tie.stegall.nominal_mw")]
    assert all(link.loss is None and link.ramp is None for link in m.links)  # not public
    assert areas.transfer_capability(r) == r.number("dc_tie.east_west_transfer_limit_mw") == 310


def test_no_hub_or_zone_is_named_by_the_tables(built):
    """Hub and Reserve Zone ids are SPP's own identifiers: they come from the user's files, never from the package."""
    m, _ = built
    assert m.locations == () and m.location_sets == ()
    assert not [w for w in m.weight_sets if "hub" in w.id.lower()]


def test_components_and_the_e0_identity(built):
    m, r = built
    assert [(c.id, c.source_names["da_lmp_by_location"]) for c in m.components] == [
        ("energy", "MEC"), ("loss", "MLC"), ("congestion", "MCC")]
    assert all(set(c.sign.values()) == {1} for c in m.components)  # all added, as published
    assert set(M.PRICE_SOURCES) == {s for c in m.components for s in c.source_names}
    # two published steps: each location's price is rounded on its own (`ladder.MEC_SPREAD_STEPS`)
    assert m.ladder[0].config["sources"][0]["rounding"] == pytest.approx(2e-4)
    assert m.ladder[0].config["sources"][0]["tolerance"] == pytest.approx(2e-4, abs=1e-8)
    rounding = 1e-4  # the published step (`file.lmp.decimals`)
    sch = schema(m.components, "da_lmp_by_location", "LMP", rounding=rounding)
    rows = [{"LMP": 31.2345 + 0.4 - 1.2, "MEC": 31.2345, "MLC": 0.4, "MCC": -1.2},  # invented values, not market data
            {"LMP": 31.0, "MEC": 30.8765, "MLC": -0.3, "MCC": 0.4235}]
    assert sch.check(rows).ok
    assert not sch.check([{"LMP": 30.0, "MEC": 29.0, "MLC": 0.5, "MCC": 0.4}]).ok


def test_reserves(built):
    m, r = built
    assert [p.id for p in m.products] == list(r.items("reserve.products"))
    by = {p.id: p for p in m.products}
    assert by["supp"].offline and by["uncertainty"].offline and not by["spin"].offline
    assert by["regup"].mileage and by["regdn"].mileage and not by["spin"].mileage
    resolved = {p.id: p for p in M.on(DAY).products}
    assert resolved["uncertainty"].response_min == 60 and by["regdn"].direction == "down"
    assert by["uncertainty"].response_key == "reserve.response_min.uncertainty"
    assert by["regup"].response_key is None and resolved["regup"].response_min is None  # AGC: no response window
    assert m.location_sets == ()  # Reserve Zones come from the user's registry file, never from the tables
    assert {q.locations for q in m.requirements} == {"SWPP", "SWPW"}  # requirements per balancing area
    fams = {f.id: f for f in products.families(r)}
    assert len(fams) == r.number("reserve.constraint_families") == 7
    assert fams["or"].products == {"regup", "spin", "supp"} and fams["regup_spin"].products == {"regup", "spin"}
    assert len(m.requirements) == 7 * 2  # the seven families at both BAAs (no zone is named by the tables)
    assert {req.curve for req in m.requirements} - {None} <= set(demand_curves.BUILDERS)


def test_penalties(built):
    m, _ = built
    assert all(c.bands == () for c in m.penalty_classes)  # the definition names keys; `on(day)` fills them
    pc = {p.id: p for p in M.on(DAY).penalty_classes}
    assert pc["operating"].bands == ((0, 1500), (1, 1500), (2, 1500), (3, 1500), (4, 1500))
    assert pc["operating_m2m"].external == "series:m2m.miso_shadow_price"
    assert pc["power_balance"].bands == ((0, 50000),)
    bands_only = replace(m, products=tuple(replace(p, response_key=None) for p in m.products))  # product response times are only dated from 2026-11-03 (open: onset)
    old = {p.id: p for p in resolve(bands_only, table(), date(2022, 6, 1)).penalty_classes}  # the graduated schedule
    assert old["operating"].bands == ((0, 750), (1, 750), (2, 1000), (3, 1250), (4, 1500))
    assert old["regup_spin"].bands == ((0, 200),)


def test_runs_and_passes(built):
    m, _ = built
    assert set(m.processes()) == {"da", "rt"}
    assert m.price_setter("da").id == "da_market" and m.price_setter("rt").id == "rtbm"
    assert m.run("da_pricing").from_run == "da_sced" and m.run("rt_pricing").from_run == "rt_sced"
    assert {r.role for r in m.runs} == {"dispatch", "pricing"}  # SPP has no adder run
    # The load-shed offset is a real-time rule (AE §6.2.5, IMP §4.4.2.3.5), so only rt_pricing carries it
    assert m.run("da_pricing").transforms == (fast_start.FAST_START, M._vrl.RAISE_TO_FLOW)
    assert m.run("rt_pricing").transforms == (fast_start.FAST_START, fast_start.LOAD_SHED_OFFSET, M._vrl.RAISE_TO_FLOW)
    assert {"energy", "loss", "congestion", "regup"} <= m.run("rt_pricing").publishes
    assert m.price_setter("da").mitigation == m.price_setter("rt").mitigation == mitigation.STEP
    assert m.price_setter("da").demand == "bids"
    known = {fast_start.FAST_START, fast_start.LOAD_SHED_OFFSET, M._vrl.RAISE_TO_FLOW,
             "spp.ruc.commitment_cost_objective", "spp.rt.advisory_lookahead"}
    assert {t for r in m.runs for t in r.transforms} <= known


def test_timeline_and_ladder(built):
    m, r = built
    t = clock_on(m, table(), DAY)
    assert t["da"]["deadlines"]["offer_close"] == "09:30" and t["rt"]["interval_min"] == 5 and m.time_base == "UTC"
    assert [g.id for g in m.ladder] == ["E0", "E1", "E2", "E3"]
    assert m.ladder[0].config["sources"][0]["price"] == "LMP" and m.ladder[0].config["hubs"] == ()
    assert set(m.sources) == {f"spp-portal.{f.fs}" for f in FAMILIES} and len(m.sources) == len(set(m.sources))
    assert "spp-portal.da-lmp-by-settlement-location" in m.sources and m.docs == ("params/KEYS.md", "docs/guide/spp.md")


# ---- keys -------------------------------------------------------------------------------------------------------
def test_every_key_read_is_in_the_tables(built):
    _, r = built
    assert r.read, "the reader recorded nothing"
    missing = sorted(k for k in r.read if k not in table())
    assert missing == []


def test_every_reference_is_declared(built):
    m, _ = built
    assert references.undeclared(m) == []
    assert all(u.ref.scheme != "key" or u.text in table() for u in refs(m))


def test_every_key_a_dated_field_names_holds_on_the_build_day(built):
    m, _ = built
    keys = dated_keys(m)
    assert {"penalty.vrl.global_power_balance", "reserve.response_min.spin"} <= keys
    assert [k for k in keys if k not in table()] == []
    for k in keys:
        table().at(k, DAY)


# ---- history ----------------------------------------------------------------------------------------------------
def test_days_before_the_onsets_are_refused():
    """Rules read only in the current documents are dated there (open: onset), so earlier days do not build; when
    the onsets are backfilled this test moves (params/KEYS.md, "Gaps")."""
    M.build(M.FIRST_BUILT)
    with pytest.raises(MissingParam):
        M.build(M.FIRST_BUILT - timedelta(days=1))
    with pytest.raises(MissingParam):
        M.build(date(2026, 4, 1))
    with pytest.raises(MissingParam, match="timeline.integrated_marketplace_live"):
        M.build(date(2014, 2, 1))  # before the Integrated Marketplace


def test_the_registry_collects_spp(plugin_set):
    from chatlmp_markets import registry

    plugin_set("chatlmp_markets.plugin", "chatlmp_spp.plugin")
    assert registry.ids() == ["spp"] and registry.owners() == {"spp": "spp"}
    assert registry.get("spp") == M.current()
