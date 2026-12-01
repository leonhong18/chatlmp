"""The IESO Market: it builds from the tables, passes the shared model's invariants, and names only keys the tables
hold (or the documented gaps of params/KEYS.md)."""
from __future__ import annotations

from dataclasses import replace
from datetime import date

import pytest

from chatlmp_markets import Market, ModelError, check_market
from chatlmp_markets.model.components import schema
from chatlmp_markets.params import MissingParam
from chatlmp_ieso import PARAMS, market
from chatlmp_ieso.rules import interchange

DAY = date(2026, 11, 8)
# Invented intertie pricing locations in IESO's `<REGION>.<STATION>_<ZONE>:LMP` form: the tables hold none, and a real
# Market reads them from your own DAHourlyIntertieLMP file. XBSI has two own proxies and a wheel-through (XA.DELTAPORT).
INTERTIES = ("XA.ALPHAPORT_XASI:LMP", "XB.BRAVOPORT_XBSI:LMP", "XB.CHARLIEPORT_XBSI:LMP", "XA.DELTAPORT_XBSI:LMP",
             "PQ.ECHOPORT_PQZZ:LMP")


@pytest.fixture(scope="module")
def built(table):
    return market.build_with_reads(DAY, table, interties=INTERTIES)


@pytest.fixture(scope="module")
def m(built):
    return built[0]


def test_builds_and_passes_the_shared_invariants(m):
    assert isinstance(m, Market) and m.id == "ieso"
    check_market(m)  # invariants 2-4 and every cross-reference (also run on construction)
    assert set(m.processes()) == {"da", "rt"}
    assert m.price_setter("da").id == "p3" and m.price_setter("rt").id == "rt"
    for r in m.runs:
        if r.role == "pricing":
            assert m.run(r.from_run).role == "dispatch" and r.integers == "fixed" and r.penalties == "pric"
        else:
            assert r.penalties == "sched" and not r.publishes
    assert not [r for r in m.runs if r.role == "adder"]  # IESO has no adder run


def test_every_key_read_exists_in_the_tables(built, table):
    _, keys = built
    assert keys and keys <= set(table.keys())


def test_every_key_the_market_names_exists_or_is_a_documented_gap(m, table):
    refs = market.referenced(m)
    assert refs["keys"] <= set(table.keys()), refs["keys"] - set(table.keys())
    gaps = (PARAMS / "KEYS.md").read_text(encoding="utf-8").split("## Gaps", 1)[1]
    assert refs["series"] and all(s.startswith("series:ORREG") for s in refs["series"]) and "ORREG" in gaps
    assert refs["registry"] and "registry:*" in gaps
    stems = {t.rsplit("limit.", 1)[1] for t in refs["builder"]}
    # each zone's limits carry its own name, never its region's (XASI and XBSI share the region XA's wheel-through)
    assert stems == {f"{z}.{d}" for z in ("xasi", "xbsi", "pqzz") for d in ("export", "import")}
    # no table holds a published limit: every link limit comes from your own files or a what-if's stated value
    assert all(not interchange.limit_keys(f"interchange.limit.{s}", table) for s in stems)
    for name in ("DAIntertieSchedLimits2", "TxLimitsAllInService0to34Days", "MissingLimit", "DAHourlyIntertieLMP"):
        assert name in gaps


def test_areas_links_and_reference(m, table):
    ont = m.area("ONT")
    assert ont.reference_da == ont.reference_rt and ont.reference_da.bus == table.value("losses.reference_bus", DAY)
    zones = {z.id for z in interchange.zones(INTERTIES)}
    assert zones == {"XASI", "XBSI", "PQZZ"}
    assert {a.id for a in m.areas} == {"ONT"} | zones
    assert {a.interconnection for a in m.areas if a.id.startswith("PQ")} == {"quebec"}
    assert {a.interconnection for a in m.areas if a.id.startswith("X")} == {"east"}
    assert m.area("XBSI").reference_da.bus == "XB.BRAVOPORT_XBSI"  # the first own proxy in name order
    assert all(link.kind == "radial_intertie" and link.a == "ONT" and link.nisl is None for link in m.links)
    assert {link.b for link in m.links} == zones
    assert {loc.id for loc in m.locations if loc.kind == "proxy"} == {interchange.location_name(x) for x in INTERTIES}
    assert m.location("XA.DELTAPORT_XBSI").area == "XBSI"  # a wheel-through sits in the zone of its suffix
    assert m.location("QUILLMERE-230.REFERENCE:LMP").area == "ONT"  # the invented placeholder (no files at hand)
    assert m.location("ONTARIO_ZONAL_PRICE").weights == "ozp"
    assert len([loc for loc in m.locations if loc.kind == "virtual_hub"]) == table.value(
        "aggregates.virtual_hub_count", DAY)


def test_without_intertie_files_the_market_has_no_intertie_zone(table):
    """The tables hold no intertie location: with none read from your files, Ontario stands alone, and the NISL row (a
    row over the links) is left out rather than built over nothing."""
    alone = market.build(DAY, table)
    check_market(alone)
    assert [a.id for a in alone.areas] == ["ONT"] and not alone.links and not alone.injection_rows
    assert not [loc for loc in alone.locations if loc.kind == "proxy"]


def test_a_malformed_intertie_location_is_named(table):
    with pytest.raises(ValueError, match="NOTALOCATION"):
        market.build(DAY, table, interties=["NOTALOCATION"])


def test_reserves_cascade(m):
    assert [p.id for p in m.products] == ["10S", "10N", "30R"]
    assert m.product("10S").online and not m.product("10S").offline
    assert m.product("10N").offline and not m.product("10N").online
    by = {r.id: r for r in m.requirements}
    assert by["tot10s"].products == {"10S"} and by["tot10r"].products == {"10S", "10N"}
    assert by["tot30r"].products == {"10S", "10N", "30R"}
    assert {r.locations for r in m.requirements} == {"ONT", "ORREG"}
    assert {(r.sense, r.curve) for r in m.requirements if r.locations == "ORREG"} == {("min", "area_or_min"),
                                                                                      ("max", "area_or_max")}


def test_dam_passes_follow_the_tables(m, table):
    demands = [table.value(f"timeline.dam.pass{i}.demand", DAY) for i in (1, 2, 3)]
    assert [p.demand for p in m.da_passes] == demands == ["forecast_avg", "forecast_peak", "forecast_avg"]
    p1, p2, p3 = m.da_passes
    assert p1.mitigation and p1.commitment == "free" and len(p1.runs) == 6
    assert (p2.carry_from, p3.carry_from) == ("p1", "p2")
    assert [p.sets_prices for p in m.da_passes] == [False, False, True]


def test_penalty_classes_carry_the_tables_values(m, table):
    pc = {p.id: p for p in m.penalty_classes}
    assert pc["pric.tx_security"].bands == ((0.0, 2300.0), (2.0, 8000.0))
    assert pc["sched.tx_security"].bands == ((0.0, 60000.0),)
    assert pc["pric.nisl"].bands[0][1] == table.value("penalties.pric.nisl", DAY)
    assert "pric.cascade_hydro" not in pc  # scheduling run only


def test_components_and_the_e0_identity_on_a_synthetic_row(m):
    cols = market.price_columns(None, DAY)
    assert all(c.sign[s] == 1 for c in m.components for s in c.sign)
    da = schema(m.components, "da_lmp", cols["da_lmp"])
    # synthetic numbers in the published file's columns (no market data): PRef 31.20, MLF 0.05, congestion -2.10
    row = {"LMP": 30.66, market.REFERENCE_COLUMN: 31.20, "Energy Loss Price": 1.56, "Energy Congestion Price": -2.10}
    assert da.check([row]).ok
    assert not da.check([{**row, "LMP": 30.70}]).ok
    inter = schema(m.components, "da_intertie_lmp", cols["da_intertie_lmp"])
    assert {c.id for c in inter.components} == {"energy", "loss", "congestion", "ext_congestion", "nisl"}
    irow = {"Intertie LMP": 41.0, market.REFERENCE_COLUMN: 31.2, "Energy Loss Price": 0.8,
            "Energy Congestion Price": 1.0, "External Congestion Price": 7.5,
            "Net Interchange Scheduling Limit (NISL) Price": 0.5}
    assert inter.check([irow]).ok


def test_ladder(m):
    assert [r.id for r in m.ladder] == ["E0", "E1", "E2"]
    assert "never a re-clear" in repr(m.ladder[2])
    assert m.ladder[2].config["mode"] == "fundamental reference price (F13)" and "refused" not in m.ladder[2].config


def test_display_time_is_est_all_year(m):
    assert m.display_tz == "Etc/GMT+5"


def test_the_legacy_market_is_refused(table):
    """A refusal naming the renewed market's start (chatlmp-markets `registry.NotDefinedOn`), never a ValueError or a
    MissingParam, which the registry would report as a fault of this package."""
    from chatlmp_markets.registry import NotDefinedOn

    with pytest.raises(NotDefinedOn) as e:
        market.build(date(2025, 4, 1), table)
    assert e.value.since == date(2025, 5, 1) and "2025-05-01" in str(e.value)


def test_a_broken_definition_fails_at_build(m):
    with pytest.raises(ModelError):
        replace(m, requirements=m.requirements[:1])  # 10N and 30R in no requirement (invariant 3)
