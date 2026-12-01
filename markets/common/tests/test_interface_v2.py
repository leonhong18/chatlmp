"""Interface version 2 (docs/interface-gaps.md): every additive change, one test or more each, and the guarantee
that a version-1 caller still works (`test_v1_*`). Synthetic records only: no market's data."""
from __future__ import annotations

import dataclasses
from datetime import date, datetime, timezone

import pandas as pd
import pytest

import chatlmp_markets
from chatlmp_markets import registry
from chatlmp_markets.backcast import aggregates_from_params, check_e0, E0Spec
from chatlmp_markets.clearing import (AreaSpec, Curve, LinkRamp, Node, Offer, Problem, assemble, bands, lag_day,
                                      injection_rows_from_market, links_from_market, nisl_row, SolveOptions, weights)
from chatlmp_markets.clearing.constraints import ConstraintError
from chatlmp_markets.model import (Area, Citation, Component, Dual, Horizon, InjectionRow, Link, Location,
                                   LocationSet, Market, ModelError, Param, Pass, PenaltyClass, PriceOutput,
                                   ProcessClock, Product, Reference, Requirement, Resolver, Run, WeightSet,
                                   active_areas, clock_on, dated_keys, derive_columns, parse_lag, parse_ref,
                                   references, resolve, schema)
from chatlmp_markets.model.refs import unparsed_lags
from chatlmp_markets.nodes import Aggregate as RegAggregate, Membership, Node as RegNode, NodeRegistry
from chatlmp_markets.params import ParamTable
from samples import caiso_like, nyiso_like, spp_like

CITE = Citation("Toy tariff", "2026-11-08", "§1")
BUS = Reference("bus", bus="B1")
D0, D1 = date(2026, 1, 1), date(2026, 6, 1)
UTC = timezone.utc


def table(market: str, rows) -> ParamTable:
    """rows: (key, value, effective_from[, effective_to])."""
    out = []
    for r in rows:
        k, v, f = r[:3]
        out.append(Param(market, k, v, f, r[3] if len(r) > 3 else None, CITE, "high"))
    return ParamTable(market, out)


def one_area(**over) -> Market:
    """A minimal valid market: one area, one product in one requirement, a dispatch run, one DA and one RT pass."""
    kw = dict(
        id="toy", title="toy", display_tz="UTC",
        areas=(Area("A", "east", BUS, BUS, "SMP"),),
        locations=(Location("B1", "node", "A"),),
        products=(Product("spin", "up", 10, True, False),),
        requirements=(Requirement("r", {"spin"}, "A", "min", "req.spin", None),),
        runs=(Run("d", "dispatch", (), "pen", "free", None, frozenset()),),
        da_passes=(Pass("da1", "bids", "free", None, ("d",), None, True),),
        rt_chain=(Pass("rt1", "forecast_avg", "free", None, ("d",), None, True),),
    )
    kw.update(over)
    return Market(**kw)


# ---- the guarantee: v1 callers still work ------------------------------------------------------------------------
# The only v1 names a later version removed, all in interface version 5 (docs/interfaces.md "Changes"), a breaking
# change by rule 2; nothing in this repository calls them.
REMOVED = {"chatlmp_markets.plugin": {"TERMS_ENV", "terms_answers"}, "chatlmp_markets.registry": {"without_market"}}


def test_v1_records_keep_their_fields_in_order_and_v2_only_appends():
    """A v1 caller builds records positionally and by keyword: every v1 field keeps its name and place."""
    from test_frozen_surface import PINNED, surface

    now = surface()
    for rec, v1 in PINNED["v1"]["fields"].items():
        assert now["fields"][rec][: len(v1)] == v1, rec
        for f in dataclasses.fields(_record(rec))[len(v1):]:
            assert f.default is not dataclasses.MISSING or f.default_factory is not dataclasses.MISSING, \
                f"{rec}.{f.name} is new in v2 and has no default"
    for mod, names in PINNED["v1"]["exports"].items():
        gone = REMOVED.get(mod, set())
        assert set(names) - gone <= set(now["exports"][mod]), mod
        assert gone <= set(names) and not gone & set(now["exports"][mod]), mod  # removed, and recorded as removed


def _record(dotted: str):
    import importlib

    mod, _, name = dotted.rpartition(".")
    return getattr(importlib.import_module(mod), name)


def test_v1_literal_values_are_all_still_allowed():
    from test_frozen_surface import PINNED, literals

    now = literals()
    for k, v1 in PINNED["v1"]["literals"].items():
        assert set(v1) <= set(now[k]), k


def test_v1_markets_build_and_resolve_unchanged():
    for m in (nyiso_like(), spp_like(), caiso_like(), one_area()):
        assert resolve(m, table(m.id, [("unused", 1, D0)]), D1) == m
        assert m.injection_rows == () and m.clock == () and m.time_base is None
        assert dated_keys(m) == frozenset()


def test_the_interface_version_is_5():
    """Version 3 is breaking by rule 2 of docs/interfaces.md: changed meanings
    (three-valued `ok`) and stricter checks, bumped once for all of its changes. Version 4 is a second set of
    such changes, bumped once for all of them: changed meanings, stricter checks, a
    required curation `actor`, a declared `masked_patterns`, `province_of`'s Ontario polygon and `collect_nyiso`'s
    `states=` (docs/interfaces.md, "Changes", "Interface version 4"). In version 5 the network builds read public
    inputs only, and the names `REMOVED` records went ("Changes", "Interface version 5"). The tests above still hold
    the rest of the v1 surface."""
    assert chatlmp_markets.INTERFACE_VERSION == 5


# ---- dated numbers: penalty bands and product numbers as keys ------------------------------------------------------
def test_band_keys_resolve_on_each_day():
    pc = PenaltyClass("vrl", (), "pct", band_keys=((0, "vrl.b0"), (5, "vrl.b5")))
    m = one_area(penalty_classes=(pc,))
    t = table("toy", [("vrl.b0", 1000, D0, date(2026, 5, 31)), ("vrl.b0", 1500, D1), ("vrl.b5", 2000, D0)])
    assert resolve(m, t, D0).penalty_classes[0].bands == ((0, 1000.0), (5, 2000.0))
    assert resolve(m, t, D1).penalty_classes[0].bands == ((0, 1500.0), (5, 2000.0))
    assert dated_keys(m) == {"vrl.b0", "vrl.b5"}
    with pytest.raises(ConstraintError, match="resolve the market"):
        bands(pc, 100.0)
    assert bands(resolve(m, t, D1).penalty_classes[0], 100.0)[0] == (5.0, 1500.0)


@pytest.mark.parametrize("kw, match", [
    (dict(bands=(), band_keys=()), "no bands and no external"),
    (dict(bands=(), band_keys=((0, ""),)), "parameter key"),
    (dict(bands=(), band_keys=((5, "a"), (0, "b"))), "must increase"),
    (dict(bands=((0, 10.0),), band_keys=((1, "a"),)), "different points"),
])
def test_band_keys_are_checked(kw, match):
    with pytest.raises(ModelError, match=match):
        PenaltyClass("x", basis="pct", **kw)


def test_product_keys_resolve_and_durations_per_process():
    reg = Product("reg_up", "up", None, True, False, mileage=True, response_key="p.reg.response",
                  duration_key="p.reg.duration", duration_keys={"rt": "p.reg.duration_rt"})
    rc = Product("rcu", "up", None, True, True)  # no response window (CAISO's reliability capacity)
    m = one_area(products=(reg, rc), requirements=(Requirement("r", {"reg_up", "rcu"}, "A", "min", "q", None),))
    t = table("toy", [("p.reg.response", 5, D0), ("p.reg.duration", 60, D0), ("p.reg.duration_rt", 30, D0)])
    got = resolve(m, t, D1).product("reg_up")
    assert (got.response_min, got.duration_h, got.duration_in("rt"), got.duration_in("da")) == (5.0, 1.0, 0.5, 1.0)
    assert resolve(m, t, D1).product("rcu").response_min is None
    assert dated_keys(m) == {"p.reg.response", "p.reg.duration", "p.reg.duration_rt"}
    with pytest.raises(ModelError, match="does not have"):
        one_area(products=(Product("s", "up", 1, True, False, durations={"hasp": 0.5}),),
                 requirements=(Requirement("r", {"s"}, "A", "min", "q", None),))
    with pytest.raises(ModelError, match="> 0 hours"):
        Product("s", "up", 1, True, False, durations={"rt": 0})


def test_a_symmetric_product():
    p = Product("regulation", "symmetric", 5, True, False, mileage=True)
    one_area(products=(p,), requirements=(Requirement("r", {"regulation"}, "A", "min", "q", None),))
    with pytest.raises(ModelError, match="direction"):
        Product("x", "both", 5, True, False)


def test_a_mileage_requirement():
    r = Requirement("reg_mileage", {"spin"}, "A", "min", "series:mileage", None, kind="mileage")
    one_area(requirements=(Requirement("r", {"spin"}, "A", "min", "q", None), r))


# ---- dated structure ---------------------------------------------------------------------------------------------
def test_areas_active_by_day_and_by_process():
    areas = (Area("CISO", "west", BUS, BUS, "MEC"), Area("EIM1", "west", BUS, BUS, "MEC", active="member.EIM1"),
             Area("EDAM1", "west", BUS, BUS, "MEC", active="member.EDAM1"))
    m = one_area(areas=areas, locations=(Location("B1", "node", "CISO"),),
                 requirements=(Requirement("r", {"spin"}, "CISO", "min", "q", None),))
    t = table("toy", [("member.EIM1", ["rt"], D1), ("member.EDAM1", True, D0, date(2026, 3, 1)),
                      ("member.EDAM1", False, date(2026, 3, 2))])
    assert active_areas(m, t, D0) == ("CISO", "EDAM1")
    assert active_areas(m, t, D1) == ("CISO", "EIM1")
    assert active_areas(m, t, D1, process="da") == ("CISO",)
    bad = one_area(areas=(Area("A", "east", BUS, BUS, "SMP", active="member.typo"),))
    with pytest.raises(ModelError, match="does not hold"):
        active_areas(bad, t, D1)


def test_an_area_without_a_balance_row_takes_only_proxy_links():
    ext = Area("PJM", "east", BUS, BUS, "proxy LBMP", balance=False)
    base = dict(areas=(Area("A", "east", BUS, BUS, "SMP"), ext))
    one_area(links=(Link("p1", "proxy", "A", "PJM", "series:p1.export", "series:p1.import"),), **base)
    with pytest.raises(ModelError, match="no balance row"):
        one_area(links=(Link("d1", "dc", "A", "PJM", "lim", "lim"),), **base)


def test_registry_serves_a_market_by_day(plugin_set):
    import fx_dated

    fx_dated.CALLS.clear()
    plugin_set("chatlmp_markets.plugin", "fx_dated", "fx_alpha")
    assert registry.dated("dated_like") and not registry.dated("nyiso_like")
    early, late = registry.on("dated_like", date(2026, 3, 31)), registry.on("dated_like", date(2026, 4, 1))
    assert [a.id for a in early.areas] == ["EAST"] and [a.id for a in late.areas] == ["EAST", "WEST"]
    registry.on("dated_like", date(2026, 4, 1))
    assert fx_dated.CALLS == [date(2026, 3, 31), date(2026, 4, 1)]  # once per day
    assert registry.on("nyiso_like", date(2020, 1, 1)) is registry.get("nyiso_like")
    with pytest.raises(registry.MarketRegistryError, match="failed"):
        registry.on("dated_like", date(1999, 1, 1))
    with pytest.raises(KeyError):
        registry.on("nope", D0)


# ---- passes across chains, horizons -------------------------------------------------------------------------------
def test_a_real_time_pass_carries_day_ahead_commitments():
    rt = (Pass("lac", "forecast_avg", "free", None, ("d",), None, False, carry_da=("da1", "rac")),
          Pass("rt1", "forecast_avg", "carry", "lac", ("d",), None, True))
    da = (Pass("da1", "bids", "free", None, ("d",), None, True),
          Pass("rac", "forecast_avg", "carry", "da1", ("d",), None, False))
    m = one_area(da_passes=da, rt_chain=rt)
    assert m.rt_chain[0].carry_da == ("da1", "rac")
    with pytest.raises(ModelError, match="not a pass of da_passes"):
        one_area(rt_chain=(Pass("rt1", "forecast_avg", "free", None, ("d",), None, True, carry_da=("nope",)),))
    with pytest.raises(ModelError, match="day-ahead pass"):
        one_area(da_passes=(Pass("da1", "bids", "free", None, ("d",), None, True, carry_da=("da1",)),))
    with pytest.raises(ModelError, match="not a string"):
        Pass("x", "bids", "free", None, ("d",), None, True, carry_da="da1")


def test_horizons_on_runs_and_passes():
    run = Run("rtd", "dispatch", (), "pen", "free", None, frozenset(), horizon=Horizon("rt.lookahead_intervals"))
    p = Pass("rt1", "forecast_avg", "free", None, ("rtd",), None, True, horizon=Horizon("rtc.horizon_min", "min"))
    m = one_area(runs=(run,), da_passes=(Pass("da1", "bids", "free", None, ("rtd",), None, True),), rt_chain=(p,))
    assert {(u.record, u.field, u.text) for u in references(m)} >= {("Run", "horizon", "rt.lookahead_intervals"),
                                                                    ("Pass", "horizon", "rtc.horizon_min")}
    with pytest.raises(ModelError, match="unit"):
        Horizon("k", "days")
    with pytest.raises(ModelError, match="Horizon"):
        Run("r", "dispatch", (), "pen", "free", None, frozenset(), horizon="k")


# ---- weight sets and the lag grammar ------------------------------------------------------------------------------
def test_the_lag_grammar():
    assert parse_lag("OD-7").days == 7 and parse_lag("od - 2").kind == "operating_day"
    assert parse_lag("same_interval").kind == "same_interval" and parse_lag("latest").day(D1) == D1
    assert parse_lag("SE-latest") is None and parse_lag("none (same interval)") is None
    assert lag_day(D1, "same_interval") == D1 and lag_day(D1, "OD-1") == date(2026, 5, 31)
    m = one_area(weight_sets=(WeightSet("a", "load_lagged", "k", lag="OD-7"),
                              WeightSet("b", "load_lagged", "k", lag="SE-latest")))
    assert unparsed_lags(m) == [("b", "SE-latest")]  # still accepted on construction (enforcing it would break v1)


def test_same_interval_and_input_weights():
    t = table("toy", [("zone.members", ["n1", "n2"], D0)])
    ws = WeightSet("zone", "load_same_interval", "zone.members")
    assert weights(ws, t, D1, loads={D1: {"n1": 30.0, "n2": 10.0}}) == {"n1": 0.75, "n2": 0.25}
    fitted = WeightSet("ozp", "input", "zone.members")
    assert weights(fitted, t, D1, values={"n1": 1.0, "n2": 3.0}) == {"n1": 0.25, "n2": 0.75}
    m = one_area(locations=(Location("B1", "node", "A"), Location("Z", "zone", "A", weights="z")),
                 weight_sets=(WeightSet("z", "load_lagged", "zone.members", lag="same_interval"),))
    assert aggregates_from_params(m, t, D1)[0].members == {"n1": 1.0, "n2": 1.0}


# ---- derived components ---------------------------------------------------------------------------------------------
def miso_like_components():
    src = "da_lmp"
    return (Component("energy", {src: "MEC"}, {src: 1}, derived={src: "remainder"}),
            Component("loss", {src: "MLC"}, {src: 1}), Component("congestion", {src: "MCC"}, {src: 1}))


def test_a_remainder_column_is_derived_and_e0_scores_its_uniformity():
    comps = miso_like_components()
    t = datetime(2026, 1, 1, 6, tzinfo=UTC)
    frame = pd.DataFrame({"interval_end": [t, t], "location": ["B1", "B2"], "LMP": [31.0, 27.5],
                          "MLC": [0.5, -1.0], "MCC": [0.5, -1.5]})
    out = derive_columns(comps, "da_lmp", "LMP", frame)
    assert list(out["MEC"]) == [30.0, 30.0] and "MEC" not in frame
    m = one_area(locations=(Location("B1", "node", "A"), Location("B2", "node", "A")), components=comps)
    rep = check_e0(m, E0Spec("da_lmp", "LMP"), out)
    assert rep.ok, rep.reasons
    bad = out.assign(MEC=[30.0, 29.0])
    assert not check_e0(m, E0Spec("da_lmp", "LMP"), bad).ok


def test_a_component_from_another_rows_price():
    src = "damlbmp_gen"
    comps = (Component("energy", {src: "REF"}, {src: 1}, derived={src: "row:REFBUS"}),
             Component("loss", {src: "L"}, {src: 1}), Component("congestion", {src: "C"}, {src: -1}))
    t1, t2 = (datetime(2026, 1, 1, h, tzinfo=UTC) for h in (6, 7))
    frame = pd.DataFrame({"interval_end": [t1, t1, t2, t2], "location": ["REFBUS", "G1", "REFBUS", "G1"],
                          "LBMP": [20.0, 22.0, 25.0, 24.0], "L": [0.0, 1.0, 0.0, -0.5], "C": [0.0, -1.0, 0.0, 0.5]})
    out = derive_columns(comps, src, "LBMP", frame)
    assert list(out["REF"]) == [20.0, 20.0, 25.0, 25.0]
    assert schema(comps, src, "LBMP").check(out.to_dict("records")).ok
    one_area(locations=(Location("REFBUS", "node", "A"),), components=comps)
    with pytest.raises(ModelError, match="does not define"):
        one_area(components=comps)  # no REFBUS location


@pytest.mark.parametrize("derived, match", [({"other": "remainder"}, "has no column"),
                                            ({"s": "average"}, "must be one of"), ({"s": "row:"}, "must be one of")])
def test_derivations_are_checked(derived, match):
    with pytest.raises(ModelError, match=match):
        Component("energy", {"s": "E"}, {"s": 1}, derived=derived)


def test_one_remainder_per_source():
    comps = (Component("energy", {"s": "E"}, {"s": 1}, derived={"s": "remainder"}),
             Component("loss", {"s": "L"}, {"s": 1}, derived={"s": "remainder"}))
    with pytest.raises(ModelError, match="at most one"):
        one_area(components=comps)


# ---- aggregate-injection rows ---------------------------------------------------------------------------------------
def rdt_market() -> Market:
    sets = (LocationSet("north", within=("MISO",)), LocationSet("south", within=("MISO",)))
    row = InjectionRow("rdt_ns", "transfer", limit="rdt.limit.ns", reverse_limit="rdt.limit.sn",
                       sets={"north": 1.0}, penalty="rdt", published=("RDT_MW_SO", "RDT_SO_MW"))
    return one_area(areas=(Area("MISO", "east", BUS, BUS, "MEC"),), locations=(Location("B1", "node", "MISO"),),
                    requirements=(Requirement("r", {"spin"}, "MISO", "min", "q", None),), location_sets=sets,
                    penalty_classes=(PenaltyClass("rdt", ((0, 500.0),), "margin_mw"),), injection_rows=(row,))


def test_an_injection_row_binds_and_prices_into_congestion():
    m = rdt_market()
    t = table("toy", [("rdt.limit.ns", 200, D0), ("rdt.limit.sn", 150, D0)])
    when = datetime(2026, 6, 1, 18, tzinfo=UTC)
    rows = injection_rows_from_market(m, t, when, "UTC", members={"north": ["n_north"]})
    assert (rows[0].upper, rows[0].lower, rows[0].kind, rows[0].penalty) == (200.0, -150.0, "aggregate", "rdt")
    p = Problem()
    p.add_area(AreaSpec("MISO"))
    p.add_node(Node("n_north", "MISO"))
    p.add_node(Node("n_south", "MISO", load=300.0))
    p.add_offer(Offer("cheap", "n_north", Curve.blocks([(500, 10.0)])))
    p.add_offer(Offer("dear", "n_south", Curve.blocks([(500, 50.0)])))
    p.add_rows(rows)
    s = p.solve(SolveOptions(classes=m.penalty_classes))
    assert s.eta["rdt_ns"] == pytest.approx(40.0) and not s.penalty_priced[("aggregate", "rdt_ns")]
    pr = assemble(s)
    assert pr["n_north"]["lmp"] == pytest.approx(10.0) and pr["n_north"]["congestion"] == pytest.approx(-40.0)
    assert pr["n_south"]["lmp"] == pytest.approx(50.0)


def test_a_system_nisl_row_matches_the_v1_link_rows():
    links = tuple(Link(f"ONT-Z{i}", "radial_intertie", "ONT", f"Z{i}", "lim", "lim") for i in (1, 2))
    areas = (Area("ONT", "east", BUS, BUS, "SPL"), *(Area(f"Z{i}", "east", BUS, BUS, "ICP") for i in (1, 2)))
    nisl = InjectionRow("nisl", "nisl", limit="nisl.mw", reverse_limit="nisl.mw",
                        links={l.id: 1.0 for l in links}, delta=True, component="nisl")
    m = one_area(areas=areas, links=links, locations=(Location("B1", "node", "ONT"),),
                 requirements=(Requirement("r", {"spin"}, "ONT", "min", "q", None),), injection_rows=(nisl,))
    t = table("toy", [("nisl.mw", 700, D0), ("lim", 1000, D0)])
    when = datetime(2026, 6, 1, 18, tzinfo=UTC)
    got = injection_rows_from_market(m, t, when, "UTC", prior={"ONT-Z1": 100.0, "ONT-Z2": -40.0})[0]
    want = nisl_row("nisl", {"ONT-Z1": 1.0, "ONT-Z2": 1.0}, 60.0, 700.0)
    assert (got.upper, got.lower, dict(got.links), got.component) == (want.upper, want.lower, dict(want.links),
                                                                      want.component)


@pytest.mark.parametrize("kw, match", [
    (dict(sets={"north": 1.0}), "neither a limit"),
    (dict(limit="k"), "names no coefficients"),
    (dict(limit="k", sets={"north": float("nan")}), "finite number"),
    (dict(limit="k", sets={"north": 1.0}, delta=True), "needs links"),
])
def test_injection_rows_are_checked(kw, match):
    with pytest.raises(ModelError, match=match):
        InjectionRow("g", "transfer", **kw)


@pytest.mark.parametrize("row, match", [
    (InjectionRow("g", "transfer", limit="k", sets={"nowhere": 1.0}), "neither a location set"),
    (InjectionRow("g", "nisl", limit="k", links={"nope": 1.0}), "link 'nope'"),
    (InjectionRow("g", "transfer", limit="k", sets={"A": 1.0}, penalty="none"), "penalty class"),
])
def test_injection_rows_cross_references(row, match):
    with pytest.raises(ModelError, match=match):
        one_area(injection_rows=(row,))


# ---- references ----------------------------------------------------------------------------------------------------
def test_the_reference_grammar():
    assert (parse_ref("series:or_requirement").scheme, parse_ref("series:or_requirement").name) == \
        ("series", "or_requirement")
    assert parse_ref("registry:hub_members").scheme == "registry"
    assert parse_ref("builder:pjm.reserves.synchronized").scheme == "builder"
    assert parse_ref("key:a.b").scheme == "key" and str(parse_ref("key:a.b")) == "a.b"
    for v1 in ("reserves.east.t10.mw", "pjm.reserves:synchronized", "series.zone_load_buses.A"):
        assert parse_ref(v1).scheme == "key" and parse_ref(v1).name == v1  # every v1 text keeps its meaning
    with pytest.raises(ModelError):
        parse_ref("series:")


def test_a_resolver_reads_keys_series_registry_and_builders():
    reg = NodeRegistry("toy", nodes=[RegNode("n1", "bus", D0), RegNode("n2", "bus", D0)],
                       aggregates=[RegAggregate("hub_x", "hub", "equal", D0)],
                       memberships=[Membership("hub_x", "n1", D0), Membership("hub_x", "n2", D0)])
    t = table("toy", [("req.spin", 120, D0), ("mult", 1.2, D0)])
    r = Resolver(t, series={"mssc": lambda day, **kw: 1000.0, "orreg": lambda day, region: {"R1": 10}[region]},
                 registry=reg, builders={"sync": lambda tbl, day, **kw: tbl.value("mult", day) * 1000.0})
    assert r.value("req.spin", D1) == 120 and r.value("series:mssc", D1) == 1000.0
    assert r.value("builder:sync", D1) == 1200.0 and r.value("series:orreg", D1, region="R1") == 10
    assert r.members("registry:hub_x", D1) == {"n1": 0.5, "n2": 0.5}
    m = one_area(weight_sets=(WeightSet("hx", "equal", "registry:hub_x"), WeightSet("hy", "equal", "registry:nope")),
                 requirements=(Requirement("r", {"spin"}, "A", "min", "builder:sync", "builder:curve"),),
                 penalty_classes=(PenaltyClass("m2m", (), "pct", external="series:other_shadow"),))
    missing = {(u.record, u.id, u.field) for u in r.unresolved(m)}
    assert missing == {("WeightSet", "hy", "members"), ("Requirement", "r", "curve"),
                       ("PenaltyClass", "m2m", "external")}
    assert r.unresolved(m, schemes=("key",)) == []
    with pytest.raises(KeyError, match="no series"):
        r.value("series:nope", D1)


def test_a_family_of_regions():
    fam = LocationSet("ORREG", within=("A",), members="series:orreg_members", family=True)
    one_area(location_sets=(fam,), requirements=(Requirement("r", {"spin"}, "ORREG", "min", "series:orreg", None),))
    with pytest.raises(ModelError, match="needs `members`"):
        LocationSet("F", family=True)


# ---- links: references and the turn-around factor ---------------------------------------------------------------
def test_link_limits_from_a_resolver_and_the_turnaround_key():
    areas = (Area("E", "east", BUS, BUS, "MEC"), Area("W", "west", BUS, BUS, "MEC"))
    tie = Link("tie", "dc", "E", "W", "series:tie.ab", "tie.ba", ramp=("tie.ramp",), turnaround="tie.turn")
    m = one_area(areas=areas, links=(tie,), locations=(Location("B1", "node", "E"),),
                 requirements=(Requirement("r", {"spin"}, "E", "min", "q", None),))
    t = table("toy", [("tie.ba", 100, D0), ("tie.ramp", 10.0, D0), ("tie.turn", 0.5, D0)])
    when = datetime(2026, 6, 1, 18, tzinfo=UTC)
    r = Resolver(t, series={"tie.ab": lambda day: 120.0})
    links, _ = links_from_market(m, t, when, "UTC", minutes=5.0, resolve=lambda k, at: r.value(k, at.date()))
    assert (links[0].limit_ab, links[0].limit_ba) == (120.0, 100.0)
    assert links[0].ramp == LinkRamp(0.0, 5.0, 10.0, 0.5)


# ---- the clock, duals outside the LMP ---------------------------------------------------------------------------------
def test_the_market_clock():
    clock = (ProcessClock("da", "settlement.da_interval", deadlines={"bid_close": "clock.da_bid_close"}),
             ProcessClock("rt", "settlement.rt_interval", cadence="clock.rt_cadence"))
    m = one_area(clock=clock, time_base="EPT")
    t = table("toy", [("settlement.da_interval", 60, D0), ("settlement.rt_interval", 5, D0),
                      ("clock.rt_cadence", 5, D0), ("clock.da_bid_close", "10:30", D0)])
    got = clock_on(m, t, D1)
    assert got["da"] == {"interval_min": 60.0, "cadence_min": None, "deadlines": {"bid_close": "10:30"}}
    assert got["rt"]["interval_min"] == 5.0
    assert "clock.da_bid_close" in dated_keys(m)
    with pytest.raises(ModelError, match="not a timeline base"):
        one_area(time_base="Mars")
    with pytest.raises(ModelError, match="does not have"):
        one_area(clock=(ProcessClock("hasp", "k"),))


def test_a_dual_outside_the_lmp():
    d = (Dual("stab_cap_1", "unit_cap", 85.0, False, in_lmp=False), Dual("A", "balance", 30.0, False))
    out = PriceOutput("toy", "lpc", datetime(2026, 6, 1, 18, tzinfo=UTC), "abc", D1, {"B1": {"lmp": 30.0}}, d)
    assert out.outside_lmp == (("unit_cap", "stab_cap_1"),)
    assert Dual("x", "constraint", 1.0, False).in_lmp is True
    with pytest.raises(ModelError, match="in_lmp"):
        Dual("x", "unit_cap", 1.0, False, in_lmp="no")


def test_references_cover_every_v2_field():
    m = one_area(areas=(Area("A", "east", BUS, BUS, "SMP", active="member.A"),),
                 penalty_classes=(PenaltyClass("p", (), "pct", band_keys=((0, "p.b0"),)),),
                 products=(Product("spin", "up", None, True, False, response_key="p.resp"),),
                 clock=(ProcessClock("rt", "rt.interval"),))
    fields = {(u.record, u.field) for u in references(m)}
    assert {("Area", "active"), ("PenaltyClass", "band_keys[0]"), ("Product", "response_key"),
            ("ProcessClock", "interval"), ("Requirement", "quantity")} <= fields
