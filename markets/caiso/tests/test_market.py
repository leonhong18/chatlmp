"""CAISO's Market: it builds, it passes the shared model's invariants, every key it reads exists, and its numbers come
from the tables (a changed row changes the Market)."""
from __future__ import annotations

import dataclasses
import math
from datetime import date

import pytest

from chatlmp_markets import Market, ModelError, check_market
from chatlmp_markets.params import ParamTable

from chatlmp_markets import active_areas, clock_on, dated_keys, resolve
from chatlmp_markets.model.refs import references

from chatlmp_caiso import market as mk
from chatlmp_caiso.rules import components, references as refs, reserves
from chatlmp_caiso.tables import table

M = mk.MARKET
DAY = date(2026, 11, 2)


def test_the_market_builds_and_passes_the_invariants():
    assert isinstance(M, Market) and M.id == "caiso"
    check_market(M)  # invariants 2-4 and every cross-reference (Market.__post_init__ runs it too)
    assert M.display_tz == "America/Los_Angeles"
    assert mk.build() == M  # deterministic: the same tables give the same definition


def test_invariant_3_every_product_sits_in_a_requirement_over_the_hierarchy():
    roots = {a.id for a in M.areas} | {s.id for s in M.location_sets}
    covered = set().union(*(q.products for q in M.requirements))
    assert covered == {p.id for p in M.products}
    assert all(q.locations in roots for q in M.requirements)
    ex, sy, sub = (mk.REGION_SETS[k] for k in ("expanded_system_region", "system_region", "sub_region"))
    within = {s.id: s.within for s in M.location_sets}
    assert within[ex] == (mk.CISO,) and within[sy] == (ex,) and within[sub] == (sy,)


def test_invariant_4_one_price_setter_per_process():
    procs = M.processes()
    assert {k: [p.id for p in v] for k, v in procs.items()} == {
        "da": ["edam_rse", "ifm_mpm", "ifm"], "ruc": ["ruc_mpm", "ruc"], "hasp": ["hasp"], "fmm": ["stuc", "rtuc"], "rtd": ["rtd"]}
    assert {k: M.price_setter(k).id for k in procs} == {"da": "ifm", "ruc": "ruc", "hasp": "hasp", "fmm": "rtuc",
                                                        "rtd": "rtd"}
    for r in M.runs:
        if r.role == "pricing":
            assert M.run(r.from_run).role == "dispatch" and r.integers == "fixed"
    assert not [r for r in M.runs if r.role == "adder"]  # CAISO has no adder run


def test_a_broken_definition_is_refused():
    with pytest.raises(ModelError, match=r"\['rcu'\] sit in no requirement set"):
        dataclasses.replace(M, requirements=tuple(q for q in M.requirements if "rcu" not in q.products))
    with pytest.raises(ModelError, match="exactly one must set prices"):
        dataclasses.replace(M, rt_chain=tuple(dataclasses.replace(p, sets_prices=False) if p.id == "rtd" else p
                                              for p in M.rt_chain))


def test_areas_are_every_baa_the_tables_name():
    t = table()
    weim = {k.split(".")[-1] for k in t.keys() if k.startswith("weim.member.")}
    edam = {k.split(".")[-1] for k in t.keys() if k.startswith("edam.member.")}
    ids = [a.id for a in M.areas]
    assert ids[0] == mk.CISO and set(ids) == weim | edam | {mk.CISO}
    assert len(ids) == 25  # CAISO plus the 24 WEIM entities of the Western Energy Markets pages (footprint.csv)
    assert {a.interconnection for a in M.areas} == {"west"} and {a.energy_name for a in M.areas} == {"MEC"}


def test_the_definition_lists_no_registry_ids_but_keeps_the_aggregate_weight_rules():
    """Hub, DLAP and ELAP ids are CAISO's registry (ATL_APNODE): they come from the user's own file, never from the
    package, so the date-free definition lists no aggregate location. The weight sets are rules and stay."""
    assert M.locations == ()
    assert {"hub.zone_generation", "hub.baa_generation", "lap.load"} <= {w.id for w in M.weight_sets}
    keys = mk.build_with_keys()[1]
    assert not any(k.startswith(("aggregate.dlap.", "aggregate.elap.", "aggregate.zone_hub.", "aggregate.ir_point."))
                   for k in keys)
    ir = [q for q in M.requirements if q.id.startswith(("iru.", "ird.")) and q.kind != "scenario"]
    assert ir and all(q.quantity == f"series:ir_req.{q.id}" for q in ir)


def test_components_are_the_four_with_their_published_names_and_signs():
    assert [c.id for c in M.components] == ["energy", "congestion", "loss", "ghg"]
    for c in M.components:
        assert set(c.source_names) == {"dam_lmp", "hasp_lmp", "fmm_lmp", "rtd_lmp"}
        assert set(c.sign.values()) == {1}
    assert M.component("ghg").column("dam_lmp") == "LMP_GHG_PRC"


def test_e0_identity_on_synthetic_rows():
    s = components.price_schema(M, "dam_lmp")
    assert s.price == "LMP_PRC" and s.tol == pytest.approx(2e-05)
    good = {"LMP_PRC": 52.29, "LMP_ENE_PRC": 50.59, "LMP_CONG_PRC": 0.73, "LMP_LOSS_PRC": 0.97, "LMP_GHG_PRC": 0.0}
    bad = dict(good, LMP_PRC=52.30)
    rep = s.check([good, bad])
    assert (rep.rows, rep.failures) == (2, 1) and rep.worst[0][0] == 1
    assert components.loss_factor(0.97, 50.59) == pytest.approx(0.97 / 50.59)


def test_every_key_the_definition_reads_exists():
    t = table()
    m, keys = mk.build_with_keys()
    assert keys and not keys - set(t.keys())
    referenced = [w.members for w in m.weight_sets]
    referenced += [q.quantity for q in m.requirements if ":" not in q.quantity]
    for rung in m.ladder:
        referenced += [v for k, v in rung.config.items() if k.endswith("_key")]
    assert referenced and all(k in t for k in referenced), [k for k in referenced if k not in t]
    assert not dated_keys(m) - set(t.keys())
    assert refs.resolver().unresolved(m) == []  # every series: and builder: reference is declared
    assert {u.ref.scheme for u in references(m)} <= {"key", "series", "builder"}
    for q in m.requirements:
        if q.quantity.startswith("series:"):
            assert q.quantity.split(":", 1)[1].split(".")[0] in mk.SERIES
        if q.curve is not None:
            assert reserves.curve_keys(q.curve)


def test_penalty_classes_are_the_penalty_keys_and_every_run_table_resolves():
    t = table()
    pk = {k[len("penalty."):] for k in t.keys() if k.startswith("penalty.")}
    assert {c.id for c in M.penalty_classes} == pk
    for c in M.penalty_classes:
        assert c.bands == () and c.band_keys == ((0.0, "penalty." + c.id),)  # the dated key, not one row's number
    day = resolve(M, t, DAY)
    c = next(c for c in day.penalty_classes if c.id == "ifm.energy_balance.pricing.cap1000")
    assert c.bands == ((0.0, 1000.0),)
    unresolved = set()
    for r in M.runs:
        market, run = r.penalties.split(".") if "." in r.penalties else (r.penalties, "")
        if not any(i.startswith(f"{market}.") and i.split(".")[2] == run for i in pk):
            unresolved.add(r.penalties)
    assert unresolved == {"edam_rse"}  # the RSE's penalties are not in the tables (a gap in params/KEYS.md)


def test_products_take_their_numbers_from_the_tables():
    assert {p.id for p in M.products} == {"reg_up", "reg_down", "spin", "non_spin", "iru", "ird", "rcu", "rcd",
                                          "fru", "frd"}
    assert M.product("spin").response_min is None and M.product("spin").response_key == "product.spin.response_min"
    day = resolve(M, table(), DAY)
    assert day.product("spin").response_min == 10 and day.product("spin").duration_h == 0.5
    assert day.product("fru").response_min == 5 and day.product("iru").duration_h is None
    assert day.product("reg_up").mileage and not day.product("spin").mileage
    assert day.product("reg_up").duration_h == 1.0  # the day-ahead 60 minutes
    assert day.product("reg_up").duration_in("rtd") == 0.5 and day.product("reg_up").duration_in("fmm") == 0.5
    assert day.product("rcu").response_min is None and day.product("rcu").response_key is None  # no response window


def test_v2_form_of_membership_passes_clock_and_references():
    t = table()
    assert active_areas(M, t, DAY, "da") == ("CISO", "PACE", "PACW", "PGE")
    assert "AZPS" in active_areas(M, t, DAY, "rtd") and "AZPS" not in active_areas(M, t, DAY, "da")
    hasp = next(p for p in M.rt_chain if p.id == "hasp")
    assert hasp.carry_da == ("ifm", "ruc")
    assert M.run("rtd.scheduling").horizon.key == "rtm.rtd.horizon_max_min"
    assert M.run("stuc").horizon.unit == "min"
    assert M.time_base == "PT"
    clock = clock_on(M, t, DAY)
    assert clock["rtd"]["interval_min"] == 5 and clock["da"]["deadlines"]["bid_close"] == "10:00"
    assert next(s for s in M.location_sets if s.id == mk.REGION_SETS["sub_region"]).family
    mileage = [q for q in M.requirements if q.kind == "mileage"]
    assert sorted(q.id for q in mileage) == ["reg_down.mileage", "reg_up.mileage"]
    assert all(q.quantity.startswith("builder:") for q in mileage)
    assert all(p.response_min is None for p in M.products)  # numbers live under keys now


def test_build_on_a_day_drops_only_keys_with_no_row_that_day():
    t = table()
    early = mk.build_on(date(2026, 4, 1))
    assert len(early.penalty_classes) < len(M.penalty_classes)  # most penalty rows start 2026-05-01 (H1)
    assert resolve(early, t, date(2026, 4, 1)).id == "caiso"  # nothing left to fail on that day
    assert len(mk.build_on(DAY).penalty_classes) == len(M.penalty_classes)
    assert mk.build_on(date(2026, 4, 1)).area("PACE").active == "area.active.PACE"


def _replaced(key: str, value) -> ParamTable:
    t = table()
    rows = [dataclasses.replace(p, value=value) if p.key == key and p is t.history(key)[-1] else p for p in t]
    return ParamTable("caiso", rows)


def test_a_changed_table_row_changes_the_market():
    m = mk.build(_replaced("penalty.ifm.transmission_branch_corridor_nomogram.scheduling.cap1000", 4321))
    c = next(c for c in m.penalty_classes if c.id == "ifm.transmission_branch_corridor_nomogram.scheduling.cap1000")
    assert c.band_keys[0][1].startswith("penalty.")
    t2 = _replaced("penalty.ifm.transmission_branch_corridor_nomogram.scheduling.cap1000", 4321)
    assert next(x for x in resolve(m, t2, DAY).penalty_classes if x.id == c.id).bands == ((0.0, 4321.0),)
    t3 = _replaced("product.spin.response_min", 7)
    assert resolve(mk.build(t3), t3, DAY).product("spin").response_min == 7
    m2 = mk.build(_replaced("reserves.as.cascade.order", "reg_up>non_spin>spin"))
    assert next(q for q in m2.requirements if q.id == "spin.min.as_system").products == {"reg_up", "non_spin", "spin"}


def test_a_missing_key_fails_loudly():
    from chatlmp_markets.params import MissingParam

    t = table()
    rows = [p for p in t if p.key != "product.spin.response_min"]
    with pytest.raises(MissingParam, match="product.spin.response_min"):
        mk.build(ParamTable("caiso", rows))


def test_ladder_has_every_rung_and_e0_uses_the_published_rounding():
    from chatlmp_caiso.data.oasis import IDENTITY_TOLERANCE

    assert [r.id for r in M.ladder] == ["E0", "E1", "E2", "E3", "E4"]
    e0 = M.ladder[0]
    assert IDENTITY_TOLERANCE == pytest.approx(2e-5)  # four parts, each rounded to five decimals
    assert e0.config["sources"][0]["tolerance"] == pytest.approx(IDENTITY_TOLERANCE, abs=1e-8)
    assert [s["source"] for s in e0.config["sources"]] == ["dam_lmp"]
    assert e0.config["sources"][0]["price"] == "LMP_PRC" and e0.config["sources"][0]["area"] == "area"
    assert list(e0.config["bars"]) == ["identity"]  # hard: the rounding identity of the published file
    # the default stays the measured source; the real-time ones are named, and no bar gates them until one is measured
    assert e0.config["default_source"] == "dam_lmp"
    assert [(s["source"], s["bars"]) for s in e0.config["extra_sources"]] == [
        ("hasp_lmp", {}), ("fmm_lmp", {}), ("rtd_lmp", {})]
    assert e0.config["bars"]["identity"]["status"] == "verified" and e0.config["bars"]["identity"]["le"] == 2e-05
    assert "report-only" in M.ladder[1].bar and "H14" in M.ladder[1].bar and not M.ladder[1].config["bars"]
    assert not M.ladder[2].config["bars"]
    assert M.ladder[2].config["offer_lag_key"] == "data.pub_bid.lag_days"


def test_market_is_hashable_and_frozen():
    hash(M)
    with pytest.raises(dataclasses.FrozenInstanceError):
        M.id = "x"  # type: ignore[misc]
    assert all(math.isfinite(b[1]) for c in M.penalty_classes for b in c.bands)


def test_the_market_digest_does_not_depend_on_the_process():
    """`market_stamp` digests the canonical form of the record (`definition_digest`), which holds frozensets: the digest
    must agree across hash seeds, or a job could never be resumed or found again."""
    import subprocess
    import sys

    from conftest import sandbox_env

    code = ("from chatlmp_caiso.market import MARKET, build_on\nimport datetime as dt\n"
            "from chatlmp_markets.commands.common import definition_digest as d\nprint(d(MARKET), d(build_on(dt.date(2026, 10, 1))))")
    out = {subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL,
                          env=sandbox_env(PYTHONHASHSEED=seed), check=True).stdout.strip() for seed in ("1", "2", "3")}
    assert len(out) == 1, out
