"""What each adapter returns from the synthetic fixtures: typed records, canonical UTC ends, CAISO's labels, the
component identity, and records the back-cast and the node registry can use."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from chatlmp_markets import timeline as tl
from chatlmp_markets.nodes.registry import NodeRegistry

from chatlmp_caiso.data import (adapter, bids, capacity, clock, constraints, forecasts, interchange, lmp, oasis,
                                outages, parse_product, registry, reserves)
from chatlmp_caiso.files import ADAPTER
from oasis_fixtures import build

UTC = timezone.utc


@pytest.fixture
def z(tmp_path):
    return lambda fragment: build(fragment, tmp_path)


# ---- names and versions -------------------------------------------------------------------------------------------
@pytest.mark.parametrize("name,report,quals,gen,version", [
    ("20261001_20261001_PRC_LMP_DAM_20261012_09_31_15_v1.zip", "PRC_LMP", ("DAM",), datetime(2026, 10, 12, 9, 31, 15), 1),
    ("20261103_20261103_DAM_LMP_GRP_N_N_v12_csv.zip", "DAM_LMP_GRP", ("N", "N"), None, 12),
    ("20261101_20261101_PRC_LMP_DAM_MGHG_v12.csv", "PRC_LMP", ("DAM", "MGHG"), None, 12),
    ("20261101_20261101_CAP_PRC_GRP_N_v1.csv", "CAP_PRC_GRP", ("N",), None, 1),
    ("20260721_20260721_PUB_BID_DAM_v3.csv", "PUB_BID", ("DAM",), None, 3),
    ("20190115_20190115_PRC_INTVL_LMP_RTM_20261012_10_22_40_v3.xml", "PRC_INTVL_LMP", ("RTM",),
     datetime(2026, 10, 12, 10, 22, 40), 3),
    ("20261101_20261101_ATL_APNODE_N_20261012_10_18_05_v1.csv", "ATL_APNODE", ("N",), datetime(2026, 10, 12, 10, 18, 5), 1),
])
def test_file_names(name, report, quals, gen, version):
    f = oasis.parse_name(name)
    assert (f.report, f.qualifiers, f.generated, f.version) == (report, quals, gen, version)


@pytest.mark.parametrize("name", ["DAM_LMP.zip", "20261301_20261301_PRC_LMP_DAM_v1.csv", "20261102_20261101_PRC_LMP_v1.csv",
                                  "20261101_20261101_PRC_LMP_DAM.csv"])
def test_bad_file_names(name):
    with pytest.raises(oasis.FormatError):
        oasis.parse_name(name)


def test_latest_version_wins_and_keeps_series_apart():
    names = ["20261001_20261001_PRC_LMP_DAM_20261002_09_00_00_v1.zip",
             "20261001_20261001_PRC_LMP_DAM_20261012_09_31_15_v1.zip",  # republished later: wins
             "20261001_20261001_PRC_LMP_DAM_20261005_09_00_00_v1.zip",
             "20261001_20261001_PRC_NOMOGRAM_DAM_20261002_09_00_00_v1.zip",
             "20261103_20261103_DAM_LMP_GRP_N_N_v12_csv.zip",
             "20261103_20261103_DAM_LMP_GRP_N_N_v12_csv.zip"]
    got = oasis.latest(names)
    assert len(got) == 3
    assert got[("PRC_LMP", ("DAM",), date(2026, 10, 1), date(2026, 10, 1))].generated == datetime(2026, 10, 12, 9, 31, 15)


def test_every_catalogue_product_has_an_adapter():
    for key in ADAPTER:
        assert callable(adapter(key))
    with pytest.raises(KeyError):
        adapter("dam-lmp-everything")


# ---- prices ---------------------------------------------------------------------------------------------------------
def test_dam_group_fall_back_day(z):
    res = lmp.parse(z("DAM_LMP_GRP")).strict()
    by = {}
    for r in res.records:
        by.setdefault(r.node, []).append(r)
    assert set(by) == {"ALDER_1_N001", "BIRCH_6_N014", "TH_SYN_GEN-APND"}
    for node, rs in by.items():
        assert len(rs) == 25
        ends = [r.interval_end for r in rs]
        assert ends == sorted(ends)
        assert ends[0] == datetime(2026, 11, 1, 8, tzinfo=UTC) and ends[-1] == datetime(2026, 11, 2, 8, tzinfo=UTC)
        assert [r.opr_hour for r in rs] == clock.hour_labels(date(2026, 11, 1))
        assert all(r.seconds == 3600 and r.market_run == "DAM" for r in rs)
        assert not tl.check_series([tl.Interval(e, 3600) for e in ends], "hourly")
    hub = by["TH_SYN_GEN-APND"][0]
    assert hub.aggregate and hub.location == "TH_SYN_GEN" and not by["ALDER_1_N001"][0].aggregate
    for r in res.records:
        assert None not in (r.lmp, r.energy, r.congestion, r.loss, r.ghg)
        assert abs(r.lmp - (r.energy + r.congestion + r.loss + r.ghg)) < 2e-5
    # one energy component per interval in the synthetic area (MEC is per area)
    for end in {r.interval_end for r in res.records}:
        assert len({r.energy for r in res.records if r.interval_end == end}) == 1


@pytest.mark.parametrize("fragment,source", [("DAM_LMP_GRP", "dam_lmp"), ("20260308_20260308_PRC_LMP_DAM", "dam_lmp"),
                                             ("PRC_RTPD_LMP", "fmm_lmp"), ("PRC_INTVL_LMP", "rtd_lmp")])
def test_e0_identity_with_the_market_components(fragment, source, z):
    rep = lmp.identity(lmp.parse(z(fragment)).strict().records)
    assert set(rep) == {source}
    assert rep[source].ok and rep[source].failures == 0


def test_identity_rows_are_keyed_by_the_table_data_items(z):
    r = lmp.parse(z("20261001_20261001_PRC_LMP_DAM")).records[0]
    assert set(r.identity_row()) == {"LMP_PRC", "LMP_ENE_PRC", "LMP_CONG_PRC", "LMP_LOSS_PRC", "LMP_GHG_PRC"}


def test_real_time_reports(z):
    fmm = lmp.parse(z("PRC_RTPD_LMP")).strict().records
    assert len(fmm) == 100 and {r.seconds for r in fmm} == {900}
    hr25 = [r for r in fmm if r.opr_hour == 25]
    assert [r.opr_interval for r in hr25] == [1, 2, 3, 4]
    assert hr25[-1].interval_end == datetime(2026, 11, 1, 10, tzinfo=UTC)
    rtd = lmp.parse(z("PRC_INTVL_LMP")).strict().records
    assert len(rtd) == 276 and 3 not in {r.opr_hour for r in rtd}
    assert rtd[0].interval_end == datetime(2026, 3, 8, 8, 5, tzinfo=UTC)


def test_capacity_prices(z):
    res = capacity.parse(z("DAM_CAP_PRC_GRP")).strict()
    assert {r.product for r in res.records} == {"IRU", "IRD", "RCU", "RCD"}
    assert all(r.loss is None and abs(r.residual) < 1e-9 for r in res.records)
    assert len({r.interval_end for r in res.records}) == 25


def test_shadow_prices_keep_ids_and_causes(z):
    res = constraints.parse(z("PRC_NOMOGRAM")).strict()
    ids = {(r.constraint, r.cause) for r in res.records}
    assert ("30001_ALDER_115_30002_BIRCH_115_BR_1 _1", "SYN1 CEDAR-DOGWOOD 230") in ids
    assert all(r.seconds == 3600 and r.price > 0 for r in res.records)


def test_reserve_prices_map_to_market_products(z):
    res = reserves.parse(z("PRC_AS_DAM")).strict()
    assert {r.product for r in res.records} == {"reg_up", "reg_down", "spin", "non_spin"}
    assert {r.region for r in res.records} == {"AS_CAISO_EXP"}
    from chatlmp_caiso.market import MARKET
    assert {r.product for r in res.records} <= {p.id for p in MARKET.products}


def test_load_forecast_spring_forward(z):
    res = forecasts.parse(z("SLD_FCST")).strict()
    for area in ("SYN-TAC", "AVA"):
        rs = [r for r in res.records if r.area == area]
        assert len(rs) == 23 and all(r.vintage == "DAM" for r in rs)
        assert rs[-1].interval_end - rs[0].interval_end == timedelta(hours=22)


def test_interchange_pairs(z):
    res = interchange.parse(z("ENE_EIM_TRANSFER")).strict()
    assert {r.pair for r in res.records} == {("CISO", "PACW")} and {r.seconds for r in res.records} == {300}


# ---- outages, bids, reference -----------------------------------------------------------------------------------------
def test_transmission_outages(z):
    res = outages.parse(z("TRNS_OUTAGE")).strict()
    o = res.records[0]
    assert o.interface == "ALDER-BIRCH_ITC" and o.record == "90000000001"
    assert o.start == datetime(2026, 9, 18, 22, tzinfo=UTC) and o.end > o.start
    assert any("," in r.notes for r in res.records)  # quoted commas survive
    assert o.updated.tzinfo is not None


def test_masked_bids_and_curves(z):
    res = bids.parse(z("PUB_DAM_GRP")).strict()
    assert all(r.masked for r in res.records)
    assert {r.kind for r in res.records} == {"self_schedule", "curve"}
    cs = bids.curves(res.records)
    assert len(cs) == 6
    for c in cs:
        assert [p[0] for p in c.points] == [40.0, 80.0, 120.0]
        assert c.interval_end.tzinfo is not None
    assert cs[0].interval_end == datetime(2026, 7, 20, 21, tzinfo=UTC)  # 13:00-14:00 PDT


def test_apnodes_feed_the_node_registry(z):
    res = registry.parse(z("ATL_APNODE")).strict()
    hub = next(n for n in res.records if n.type == "TH")
    assert hub.location == "TH_SYN_GEN" and hub.effective_from == date(2010, 1, 1)
    assert hub.effective_to == date(2030, 12, 31) and hub.cb_node
    aggs = registry.to_registry(res.records)
    kinds = {a.id: a.kind for a in aggs}
    assert kinds["TH_SYN_GEN"] == "trading_hub" and kinds["DLAP_SYN"] == "load_zone" and kinds["FRU_SYN"] == "aggregate"
    reg = NodeRegistry("caiso", aggregates=aggs)
    assert {a.id for a in reg.aggregates_on(date(2026, 11, 1))} == set(kinds)
    assert "ELAP_SYN" not in {a.id for a in reg.aggregates_on(date(2026, 5, 1))}


def test_parse_product_dispatches_by_catalogue_key(z):
    assert parse_product("dam-lmp-grp", z("DAM_LMP_GRP")).ok
    assert parse_product("atl-apnode", z("ATL_APNODE")).ok
