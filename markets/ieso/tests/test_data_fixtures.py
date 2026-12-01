"""Every synthetic fixture parses, in IESO's exact formats, into the records the back-cast (E0, E1) and the node
registry read. The fixtures are invented (tests/synthetic.py); no real file is used."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pandas as pd
import pytest
import synthetic as S
from chatlmp_markets.data import SYNTHETIC_FILE
from chatlmp_markets.model.components import derive_columns, schema

from chatlmp_ieso import data, market
from chatlmp_ieso.data import constraints as C
from chatlmp_ieso.data import prices as P
from chatlmp_ieso.data import system as Y
from chatlmp_ieso.data.market_data import IesoData

FX = S.OUT
UTC = timezone.utc
DAY = date(2026, 11, 7)  # the Market's parameters are in force from 2026-11-06


def fx(name):
    return FX / name


def test_fixtures_are_the_generators_output():
    want = S.fixtures()
    have = {p.name for p in FX.iterdir() if p.is_file()}
    assert have == {*want, SYNTHETIC_FILE}, "regenerate with: uv run python tests/synthetic.py"
    for name, content in want.items():
        assert fx(name).read_bytes() == content.encode("utf-8"), name


def test_the_committed_fixtures_are_marked_invented():
    assert IesoData(FX).synthetic_mark("prices") == S.MARK_REASON


@pytest.mark.parametrize("name", sorted(S.fixtures()))
def test_every_fixture_parses_strictly(name):
    p = data.parse(fx(name))
    assert p.records and not p.issues
    assert p.file is not None and p.file.name == name
    if p.header.day and p.file.day:
        assert p.header.day == p.file.day
    for r in p.records:
        end = getattr(r, "interval_end", None)
        if end is not None:
            assert end.tzinfo is not None and end.utcoffset() == timedelta(0)


def test_adapter_constants_match_the_tables_and_the_fixtures(table):
    """The report format is code (`data.prices`); the invented fixtures are written in it, and the product names
    the tables do hold (the reserve classes) agree with it."""
    assert P.RESERVE_PRODUCTS == tuple(table.value("reserves.classes", DAY).split("|"))
    assert P.REFERENCE_COLUMN == market.REFERENCE_COLUMN
    assert P.REFERENCE_PLACEHOLDER.endswith(P.REFERENCE_MARK) and not hasattr(P, "REFERENCE_LOCATION")
    assert S.REFERENCE == P.REFERENCE_PLACEHOLDER and S.OZP == P.OZP_LOCATION
    for key in ("components.da_lmp.columns", "components.rt_lmp.columns", "interchange.icp_published_components",
                "losses.reference_location", "aggregates.ozp.location"):
        assert key not in table, key  # format, not a parameter


def test_da_energy_records_and_reference():
    p = P.energy_lmp(fx("PUB_DAHourlyEnergyLMP_20261106_v1.csv"))
    assert p.version == "v1" and p.report == "DAHourlyEnergyLMP"
    assert p.header.created == datetime(2026, 11, 5, 13, 30, 1)
    assert P.locations(p.records) == list(S.NODES)
    assert len(p.records) == 24 * len(S.NODES)
    first = p.records[0]
    assert first.interval_end == datetime(2026, 11, 6, 6, tzinfo=UTC) and first.seconds == 3600
    ref = {r.interval_end: r.lmp for r in p.records if r.location == S.REFERENCE}
    assert all(r.reference == ref[r.interval_end] for r in p.records)
    assert p.meta["reference_location"] == S.REFERENCE


@pytest.mark.parametrize("source,name", [("da_lmp", "PUB_DAHourlyEnergyLMP_20261106_v1.csv"),
                                         ("da_lmp", "PUB_DAHourlyEnergyLMP_20261101.csv"),
                                         ("rt_lmp", "PUB_RealtimeEnergyLMP_2026110612_v12.csv"),
                                         ("rt_lmp", "PUB_RealtimeEnergyLMP_2026030803.csv")])
def test_e0_identity_holds_on_energy_rows(source, name):
    m = market.build(DAY)
    frame = derive_columns(m.components, source, "LMP", pd.DataFrame(P.rows(P.energy_lmp(fx(name)).records)))
    rows = frame.to_dict("records")
    rep = schema(m.components, source, market.price_columns(as_of=DAY)[source]).check(rows)
    assert rep.ok and rep.rows == len(rows)


def test_e0_identity_holds_on_intertie_rows_with_the_days_reference():
    m = market.build(DAY)
    ref = P.reference_series(P.energy_lmp(fx("PUB_DAHourlyEnergyLMP_20261106_v1.csv")).records)
    inter = P.intertie_lmp(fx("PUB_DAHourlyIntertieLMP_20261106.xml"))
    assert all(r.reference is None for r in inter.records)
    rows = P.rows(P.attach_reference(inter.records, ref))
    rep = schema(m.components, "da_intertie_lmp", market.price_columns(as_of=DAY)["da_intertie_lmp"]).check(rows)
    assert rep.ok and rep.rows == 24 * len(S.INTERTIES)
    assert {f for r in inter.records for f in r.flags} == {"DSO-RD"}


def test_e0_breaks_when_a_component_is_wrong():
    m = market.build(DAY)
    frame = pd.DataFrame(P.rows(P.energy_lmp(fx("PUB_DAHourlyEnergyLMP_20261106_v1.csv")).records))
    rows = derive_columns(m.components, "da_lmp", "LMP", frame).to_dict("records")
    rows[5]["Energy Loss Price"] += 0.05
    rep = schema(m.components, "da_lmp", market.price_columns(as_of=DAY)["da_lmp"]).check(rows)
    assert not rep.ok and rep.failures == 1


def test_rt_versions_partial_and_final():
    final = P.energy_lmp(fx("PUB_RealtimeEnergyLMP_2026110612_v12.csv"))
    part = P.energy_lmp(fx("PUB_RealtimeEnergyLMP_2026110612_v3.csv"))
    assert not final.partial and part.partial and part.version == "v3"
    assert {r.interval_end for r in part.records} < {r.interval_end for r in final.records}
    ends = sorted({r.interval_end for r in final.records})
    assert ends[0] == datetime(2026, 11, 6, 16, 5, tzinfo=UTC) and ends[-1] == datetime(2026, 11, 6, 17, tzinfo=UTC)
    assert all(r.seconds == 300 for r in final.records)


def test_reserve_records():
    da = P.reserve_lmp(fx("PUB_DAHourlyORLMP_20261106.csv"))
    rt = P.reserve_lmp(fx("PUB_RealtimeORLMP_2026110612.csv"))
    assert {r.product for r in da.records} == {"10S", "10N", "30R"}
    assert len(da.records) == 3 * 24 * len(S.NODES) and len(rt.records) == 3 * 12 * len(S.NODES)
    z = [r for r in da.records if r.location == "ZULU-LT.AG_T1" and r.product == "10S" and r.congestion]
    assert len(z) == 1 and z[0].interval_end == datetime(2026, 11, 6, 23, tzinfo=UTC)


def test_zonal_price_matches_the_ozp_row():
    ozp = P.zonal_price(fx("PUB_DAHourlyOntarioZonalPrice_20261106.xml"))
    energy = P.energy_lmp(fx("PUB_DAHourlyEnergyLMP_20261106_v1.csv"))
    row = {r.interval_end: r for r in energy.records if r.location == S.OZP}
    for z in ozp.records:
        assert (z.price, z.loss, z.congestion) == (row[z.interval_end].lmp, row[z.interval_end].loss,
                                                   row[z.interval_end].congestion)


def test_constraints_and_shadow_prices_join_on_the_key():
    sec = C.security_constraints(fx("PUB_DASecurityConstraints2_20261106.xml"))
    da = C.shadow_prices(fx("PUB_DAConstrShadowPrices_20261101_v1.xml"))
    keys = {r.constraint.key for r in sec.records}
    assert keys == {r.constraint.key for r in da.records} == {" ".join(c.split()) for c in S.CONSTRAINTS}
    c = next(r.constraint for r in da.records if r.constraint.element == "FX.BRAVO-CHARLIE.L1")
    assert (c.contingency, c.code) == ("FIXTURE_CONT_A", "3")
    assert da.meta["hours"] == list(range(1, 25)) and {r.run for r in da.records} == {1}
    bind = C.binding_rows(da.records)
    assert bind and all(r["shadow_price"] != 0 for r in bind)
    assert {"interval_end", "constraint", "shadow_price"} == set(bind[0])


def test_rt_shadow_prices_one_hour_per_version_merge_to_the_day():
    v1 = C.shadow_prices(fx("PUB_RealtimeConstrShadowPrices_20261101_v1.xml"))
    v2 = C.shadow_prices(fx("PUB_RealtimeConstrShadowPrices_20261101_v2.xml"))
    assert v1.meta["hours"] == [1] and v2.meta["hours"] == [2]
    day = C.merge_versions([v2, v1])
    assert len(day) == 2 * 12 * len(S.CONSTRAINTS)
    ends = sorted({r.interval_end for r in day})
    assert ends[0] == datetime(2026, 11, 1, 5, 5, tzinfo=UTC) and ends[-1] == datetime(2026, 11, 1, 7, tzinfo=UTC)
    assert len(ends) == 24 and all(b - a == timedelta(minutes=5) for a, b in zip(ends, ends[1:]))


def test_system_reports():
    tot = Y.totals(fx("PUB_DATotals_20261106.xml"))
    assert {r.quantity for r in tot.records} == {"Total Energy", "Total Load", "Total Loss", "Total Dispatch Load"}
    vt = Y.virtual_transactions(fx("PUB_DAVirtualTransactions_20261106.xml"))
    assert vt.meta["zones"] == sorted(S.HUBS) and {r.zone for r in vt.records} == {*S.HUBS, None}
    for t in (r for r in vt.records if r.zone is None):
        kind = S.NET if t.kind == S.TOTAL_NET else t.kind  # the totals' net line has its own name
        parts = [r.mw for r in vt.records if r.zone and r.kind == kind and r.interval_end == t.interval_end]
        assert sum(parts) == pytest.approx(t.mw)
    gen = Y.generator_output(fx("PUB_GenOutputCapability_20261106_v24.xml"))
    missing = [r for r in gen.records if r.output_mw is None]
    assert len(missing) == 1 and missing[0].generator == "BRAVOWF-W1" and missing[0].capability_mw is not None
    early = Y.generator_output(fx("PUB_GenOutputCapability_20261106_v5.xml"))
    assert early.partial and early.meta["hours"] == [1, 2, 3, 4, 5]
    lim = Y.intertie_limits(fx("PUB_DAIntertieSchedLimits2_20261106.xml"))
    assert {r.zone: r.bounded for r in lim.records} == {"XASIN": True, "XASIX": True, "XASI+XBSIN": False}
    tx = Y.interface_limits(fx("PUB_TxLimitsAllInService0to34Days_20261106.xml"))
    assert {r.facility for r in tx.records} == {"Internal", "Intertie"} and tx.meta["range_end"] == "2026-12-10"
    ga = Y.global_adjustment(fx("PUB_GlobalAdjustment_202611.xml"))
    assert [(r.month, r.name, r.value) for r in ga.records] == [(date(2026, 11, 1), "FirstEstimateRate", 61.25)]


def test_virtual_transactions_header_carries_the_delivery_day():
    """The delivery date of this report sits inside `DayAheadVT`, not directly under the document body."""
    p = data.parse(fx("PUB_DAVirtualTransactions_20261106.xml"))
    assert p.header.day == date(2026, 11, 6) == p.file.day
    kinds = {(r.kind, r.zone is None) for r in p.records if "Net" in r.kind}
    assert kinds == {("Net Scheduled", False), ("Total Net Scheduled", True)}


def test_parse_dispatch_and_unparsed_reports():
    assert data.adapter_for("PUB_DAHourlyEnergyLMP_20261106.csv") is P.energy_lmp
    assert data.adapter_for("PUB_RealtimeConstrShadowPrices_20261101_v7.xml") is C.shadow_prices
    with pytest.raises(data.ParseError, match="no adapter"):
        data.adapter_for("PUB_Adequacy3_20261106.xml")
    assert "adequacy" in data.unparsed() and "da-energy-lmp" not in data.unparsed()
