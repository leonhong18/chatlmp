"""The NYISO `Market`: it builds, passes the shared model's invariants, holds what NYISO has, and reads every value
from the parameter tables (every key it reads or names exists)."""
from __future__ import annotations

from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

from chatlmp_markets import ModelError, check_market
from chatlmp_markets.params import load

from chatlmp_nyiso import market as mk
from chatlmp_nyiso import tables
from chatlmp_nyiso.rules import builders, components, expand

ROOT = Path(__file__).resolve().parents[1]
PARAMS = ROOT / "src" / "chatlmp_nyiso" / "params"
M = mk.MARKET
T = tables.table()


# ---- builds and the invariants ---------------------------------------------------------------------------------
def test_market_builds_and_passes_the_invariants():
    check_market(M)  # invariants 2-4 and every cross-reference (construction runs it too)
    assert M.id == "nyiso" and M.display_tz == "America/New_York"
    assert mk.build() == M and hash(mk.build()) == hash(M)  # deterministic and frozen


def test_invariant_3_every_product_sits_in_a_requirement_and_the_hierarchy_nests():
    covered = set().union(*(r.products for r in M.requirements))
    assert covered == {p.id for p in M.products}
    within = {s.id: s.within for s in M.location_sets}
    assert within == {"EAST": ("NYCA",), "SENY": ("EAST",), "NYC": ("SENY",), "LI": ("SENY",)}
    assert {s.relation for s in M.location_sets} == {"nest"}


def test_invariant_4_runs_and_one_price_setter_per_process():
    assert set(M.processes()) == {"da", "rt", "rtd_cam"}
    assert M.price_setter("da").id == "dam_pass5"
    assert M.price_setter("rt").id == "rtd"
    assert M.price_setter("rtd_cam").id == "rtd_cam"
    for r in M.runs:
        if r.role == "pricing":
            assert M.run(r.from_run).role == "dispatch"


def test_breaking_an_invariant_is_refused():
    with pytest.raises(ModelError, match="price-setting"):
        replace(M, da_passes=tuple(replace(p, sets_prices=True) for p in M.da_passes))
    with pytest.raises(ModelError, match="invariant 3"):
        replace(M, requirements=tuple(r for r in M.requirements if "res30" not in r.products))


# ---- what NYISO has ---------------------------------------------------------------------------------------------
def test_areas_reference_and_links():
    nyca = M.area("NYCA")
    assert nyca.reference_da == nyca.reference_rt and nyca.reference_da.bus == "NYISO_LBMP_REFERENCE"
    assert {a.id for a in M.areas} == {"NYCA", "PJM", "ISONE", "IESO", "HQ"}
    assert M.area("HQ").interconnection == "quebec"
    assert M.area("PJM").reference_da.bus == "PJM_GEN_KEYSTONE"  # the bus the PJM external zone copies (17.1.5)
    assert M.area("HQ").reference_da.bus == "HQ_GEN_WHEEL"
    # 12 proxy buses: HQ_GEN_CEDARS is an internal bus (kind internal_bus), not one of MST 4.4.4's proxies
    assert len(M.links) == 12 and {l.kind for l in M.links} == {"proxy"} and {l.a for l in M.links} == {"NYCA"}
    assert {l.b for l in M.links} == {"PJM", "ISONE", "IESO", "HQ"}


def test_locations():
    zones = [l for l in M.locations if l.kind == "zone"]
    assert len(zones) == 15  # 11 internal, 4 external
    assert {"WEST", "CAPITL", "N.Y.C.", "LONGIL", "PJM", "H Q"} <= {z.id for z in zones}
    assert all(l.area == "NYCA" for l in M.locations)  # every price is Marcy-referenced
    assert len([l for l in M.locations if l.kind == "proxy"]) == 12  # HQ_GEN_CEDARS is internal


def test_products_and_requirements():
    p = {x.id: x for x in M.products}
    assert (p["spin10"].response_min, p["spin10"].online, p["spin10"].offline) == (10, True, False)
    assert (p["nsr10"].response_min, p["nsr10"].online, p["nsr10"].offline) == (10, False, True)
    assert (p["res30"].response_min, p["res30"].online, p["res30"].offline) == (30, True, True)
    assert len(M.requirements) == 16  # 3 kinds x 5 regions plus regulation
    t30 = next(r for r in M.requirements if r.id == "t30.nyca")
    assert t30.products == {"spin10", "nsr10", "res30"} and t30.locations == "NYCA"
    assert next(r for r in M.requirements if r.id == "spin10.nyc").products == {"spin10"}


def test_regulation_is_a_symmetric_product_with_a_requirement():
    reg = M.product("regulation")
    assert reg.direction == "symmetric" and reg.response_min is None and reg.online and not reg.offline
    req = next(r for r in M.requirements if r.id == "regulation.nyca")
    assert req.products == {"regulation"} and req.quantity == "series:regulation.target_mw"
    assert req.curve == "builder:nyiso.curve.regulation"


def test_passes_follow_the_tariff():
    assert [p.id for p in M.da_passes] == ["dam_pass1", "dam_pass2", "dam_pass4", "dam_pass5", "dam_pass6"]
    by = {p.id: p for p in M.da_passes}
    assert by["dam_pass1"].mitigation == "nyiso.amp.dam" and by["dam_pass1"].demand == "bids"
    assert by["dam_pass2"].demand == "forecast_avg" and by["dam_pass2"].carry_from == "dam_pass1"
    assert by["dam_pass5"].carry_from == "dam_pass2"
    assert M.run("dam_p5").publishes >= {"energy", "loss", "congestion", "spin10", "nsr10", "res30"}
    assert not M.run("dam_p4").publishes  # Pass 4 sets neither schedules nor prices
    assert M.run("rtd_pricing").from_run == "rtd_physical"
    assert {r.from_run for r in M.runs if r.role == "dispatch"} == {None}  # carry-over is the passes'


def test_real_time_passes_carry_day_ahead_commitments_and_have_horizons():
    rt = {p.id: p for p in M.rt_chain}
    assert rt["rtc"].carry_da == (M.price_setter("da").id,)
    assert M.run("rtc").horizon.key == "timeline.rtc.horizon_min" and M.run("rtc").horizon.unit == "min"
    assert M.run("rtd_pricing").horizon.key == "timeline.rtd.horizon_min"


def test_clock_and_time_base():
    from chatlmp_markets.model.dated import clock_on

    assert M.time_base == "EPT"
    c = clock_on(M, T, date(2026, 11, 7))
    assert c["da"]["interval_min"] == 60 and c["rt"]["interval_min"] == 5 and c["da"]["deadlines"]["bid_close"] == "05:00"


def test_external_areas_have_no_balance_row():
    assert not M.area("PJM").balance and not M.area("HQ").balance and M.area("NYCA").balance
    assert "no balance row" not in M.area("PJM").energy_name


def test_zone_weights_are_same_interval_load():
    z = next(w for w in M.weight_sets if w.id == "zone.A")
    assert z.rule == "load_same_interval" and z.lag is None and z.members == "series:zone_load_buses.A"


def test_energy_is_derived_from_the_reference_row_in_generator_files():
    e = M.component("energy")
    assert e.derivation("damlbmp_gen") == "row:NYISO_LBMP_REFERENCE"
    assert e.derivation("realtime_gen") == "row:NYISO_LBMP_REFERENCE"
    assert e.derivation("damlbmp_zone") is None  # R1: the zonal files join it from the generator file


def test_penalty_classes_are_dated_keys_and_follow_the_regime():
    from chatlmp_markets.model.dated import resolve

    assert all(c.band_keys and not c.bands for c in M.penalty_classes)  # the definition holds keys, not prices
    now = {c.id for c in M.penalty_classes}
    assert now == {"tsc", "tsc_identified", "tsc_zero_margin"}
    day = date(2026, 7, 15)
    r = resolve(mk.on(day), T, day)
    six = next(c for c in r.penalty_classes if c.id == "tsc")
    assert six.bands == ((0, 200), (4, 350), (8, 600), (12, 1500), (16, 2500), (20, 4000))
    old_day = date(2020, 6, 1)
    old = resolve(mk.on(old_day), T, old_day)
    assert {c.id for c in old.penalty_classes} == {"tsc_legacy", "tsc_zero_margin"}
    leg = next(c for c in old.penalty_classes if c.id == "tsc_legacy")
    assert leg.bands == ((0, 350), (5, 1175), (20, 4000))


def test_market_on_keeps_the_structure_and_serves_days_before_the_structural_rows():
    day = date(2026, 7, 1)  # before the structural rows' first day
    m = mk.on(day)
    assert m.id == "nyiso" and {a.id for a in m.areas} == {a.id for a in M.areas}
    # a product response key is named only where it has a row that day (its first row is 2026-09-16)
    assert all(p.response_key is None for p in m.products)
    assert mk.on(date(2026, 11, 7)).product("spin10").response_key == "reserves.product.spin10.response_min"
    assert m.product("spin10").response_min == 10


def test_components_carry_nyiso_signs():
    cong = M.component("congestion")
    assert set(cong.sign.values()) == {-1} and set(M.component("loss").sign.values()) == {1}
    assert set(cong.source_names) == set(components.SOURCES)


def test_e0_identity_on_synthetic_rows():
    """Synthetic rows in the posted layout (no NYISO data): LBMP = reference LBMP + losses - posted congestion."""
    rows = [{components.PRICE_COLUMN: 31.37, components.ENERGY_COLUMN: 30.08, components.LOSS_COLUMN: 1.29,
             components.CONGESTION_COLUMN: 0.00},
            {components.PRICE_COLUMN: 42.50, components.ENERGY_COLUMN: 30.00, components.LOSS_COLUMN: 0.50,
             components.CONGESTION_COLUMN: -12.00}]
    s = components.price_schema(M, T, "damlbmp_gen", date(2026, 11, 7))
    assert s.tolerance == 0.01
    assert s.check(rows).ok
    flipped = [dict(r, **{components.CONGESTION_COLUMN: -r[components.CONGESTION_COLUMN]}) for r in rows]
    assert s.check(flipped).failures == 1  # the sign matters on the congested row


def test_ladder():
    assert [r.id for r in M.ladder] == ["E0", "E1", "E2", "E3"]


# ---- every value from the tables -------------------------------------------------------------------------------
def test_every_reference_resolves():
    from chatlmp_markets.model.refs import parse_ref, references

    resolver = mk.resolver()
    assert not resolver.unresolved(M), [u.text for u in resolver.unresolved(M)]
    schemes = {u.ref.scheme for u in references(M)}
    assert {"key", "series", "builder"} <= schemes
    # the v1 forms are gone
    assert not [u.text for u in references(M) if u.text.startswith(("series.", "nyiso."))]
    # names the chains resolve (penalty tables and mitigation hooks) are ids of the builders, not references
    built = builders()
    for r in M.runs:
        assert r.penalties in built, r.penalties
    for p in (*M.da_passes, *M.rt_chain):
        assert p.mitigation is None or p.mitigation in built


def test_every_dated_key_of_the_definition_exists():
    from chatlmp_markets.model.dated import dated_keys

    keys = dated_keys(M)
    assert keys and not [k for k in keys if k not in T]


def test_markets_on_their_day_resolve_cleanly():
    from chatlmp_markets.model.dated import resolve

    for day in (date(2020, 6, 1), date(2023, 11, 13), date(2023, 11, 14), date(2026, 7, 15), date(2026, 11, 7)):
        r = resolve(mk.on(day), T, day)
        assert r.penalty_classes and all(c.bands for c in r.penalty_classes)


def test_every_key_the_definition_reads_exists():
    _, reads = mk.build_with_reads()
    assert reads and not [k for k in reads if k not in T]
    keys = set(T.keys())
    for b in builders().values():
        wanted = expand(b.reads, keys)
        assert wanted, b.id
        missing = sorted(k for k in wanted if k not in keys)
        assert not missing, f"builder {b.id} reads missing keys {missing}"
        for r in b.reads:
            if r.endswith("*"):
                assert any(k.startswith(r[:-1]) for k in keys), f"builder {b.id}: no key matches {r}"


def test_every_key_read_is_documented():
    text = (PARAMS / "KEYS.md").read_text()
    _, reads = mk.build_with_reads()
    keys = set(T.keys())
    for b in builders().values():
        reads |= expand(b.reads, keys)
    assert not [k for k in reads if f"`{k}`" not in text]
    for s in mk.series():
        prefix = s.rsplit(".", 2)[0] if s.startswith("interface.") else s.rsplit(".", 1)[0]
        assert f"`series:{prefix}." in text, f"series {s} is not documented in KEYS.md"


def test_market_is_built_from_the_tables(tmp_path):
    """Change a value in a copy of the tables: the market follows."""
    for f in PARAMS.glob("*.csv"):
        text = f.read_text()
        if f.name == "reserves.csv":
            text = text.replace("reserves.product.res30.response_min,30,", "reserves.product.res30.response_min,35,")
        (tmp_path / f.name).write_text(text)
    m = mk.build(load(tmp_path, market="nyiso"))
    assert m.product("res30").response_min == 35 and M.product("res30").response_min == 30


def test_reading_before_the_tables_cover_is_refused():
    from chatlmp_markets.params import MissingParam

    with pytest.raises(MissingParam):
        mk.build(as_of=date(2015, 1, 1))
