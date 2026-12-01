"""Layout assumptions published OASIS files contradict: one synthetic test per assumption, each in the file's exact
layout. Every value and name here is invented, except `ELAP_PACE`: the example the OASIS Interface Specification itself
gives (`ELAP_PACE-APND`), which the reader's BAA mapping needs to be tested. No value, row, count or date is taken from a real file; `tests/test_real_files.py` is the tier that
reads real files."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pandas as pd
import pytest
import zipfile

import caiso_world as CW
import synthetic_caiso as W
from chatlmp_caiso.backcast.provider import CaisoData, energy_areas
from chatlmp_caiso.backcast.ladder import E0_SOURCE, RT_SOURCES
from chatlmp_caiso.backcast.run import scoreboard
from chatlmp_caiso.market import MARKET
from chatlmp_markets.backcast import e0_spec
from chatlmp_caiso.data import bids, outages
from chatlmp_markets.data import unread

UTC = timezone.utc
DAY = date(2026, 10, 1)


# ---- PUB_BID: a row can span hours ---------------------------------------------------------------------------------
BID_HEADER = ("STARTTIME,STOPTIME,STARTTIME_GMT,STOPTIME_GMT,STARTDATE,MARKET_RUN_ID,RESOURCE_TYPE,"
              "SCHEDULINGCOORDINATOR_SEQ,RESOURCEBID_SEQ,TIMEINTERVALSTART,TIMEINTERVALEND,TIMEINTERVALSTART_GMT,"
              "TIMEINTERVALEND_GMT,PRODUCTBID_DESC,PRODUCTBID_MRID,MARKETPRODUCT_DESC,MARKETPRODUCTTYPE,SELFSCHEDMW,"
              "SCH_BID_TIMEINTERVALSTART,SCH_BID_TIMEINTERVALSTOP,SCH_BID_TIMEINTERVALSTART_GMT,"
              "SCH_BID_TIMEINTERVALSTOP_GMT,SCH_BID_XAXISDATA,SCH_BID_Y1AXISDATA,SCH_BID_Y2AXISDATA,SCH_BID_CURVETYPE,"
              "MINEOHSTATEOFCHARGE,MAXEOHSTATEOFCHARGE\n")


def _bid_row(start_h: int, end_h: int, *, curve: bool, mw: str = "40", price: str = "22.5", product: str = "EN",
             end_min: int = 0) -> str:
    """One row in PUB_BID's layout: `start_h`, `end_h` are hours of GMT on 2026-10-02 (08:00 is the operating day's HE2)."""
    a = f"2026-10-02T{start_h:02d}:00:00-00:00"
    b = f"2026-10-02T{end_h:02d}:{end_min:02d}:00-00:00"
    head = f"2026-10-01T00:00:00,2026-10-02T00:00:00,2026-10-01T07:00:00-00:00,2026-10-02T07:00:00-00:00,2026-10-01 00:00:00.0,DAM,GENERATOR,410001,860001,"
    if curve:
        return head + f",,,,,,,{product},,,,{a},{b},{mw},{price},,BIDPRICE,,\n"
    return head + f",,{a},{b},,,,{product},{mw},,,,,,,,,,\n"


def _bid_zip(tmp_path, rows: list[str]):
    p = tmp_path / "20261001_20261001_PUB_DAM_GRP_N_N_v3_csv.zip"
    with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("20261001_20261001_PUB_BID_DAM_v3.csv", BID_HEADER + "".join(rows))
    return p


def test_a_bid_row_spanning_hours_becomes_one_record_per_hour(tmp_path):
    res = bids.parse(_bid_zip(tmp_path, [_bid_row(8, 11, curve=True), _bid_row(8, 9, curve=True, mw="60", price="30"),
                                         _bid_row(9, 11, curve=False)]))
    assert res.ok, res.issues
    assert all(r.seconds == 3600 for r in res.records)
    curve = sorted(r.interval_end for r in res.records if r.kind == "curve" and r.mw == 40)
    assert curve == [datetime(2026, 10, 2, h, tzinfo=UTC) for h in (9, 10, 11)]
    # the hour's curve is the union of the rows covering it (points of one curve have different spans)
    one_hour = [c for c in bids.curves(res.records) if c.interval_end == datetime(2026, 10, 2, 9, tzinfo=UTC)]
    assert [c.points for c in one_hour] == [((40.0, 22.5), (60.0, 30.0))]
    selfs = [r for r in res.records if r.kind == "self_schedule"]
    assert [r.interval_end.hour for r in selfs] == [10, 11] and {r.self_schedule_mw for r in selfs} == {40.0}


def test_a_bid_span_that_is_not_whole_hours_is_named_and_kept(tmp_path):
    res = bids.parse(_bid_zip(tmp_path, [_bid_row(8, 9, curve=True, end_min=30)]))
    assert res.kinds() == {"interval_length"} and len(res.records) == 1 and res.records[0].seconds == 5400


# ---- TRNS_OUTAGE: the id in EQUIPMENT_OUTAGE is not unique -----------------------------------------------------------
OUT_HEADER = ("TI_ID,TI_DIRECTION,EQUIPMENT_OUTAGE,OUTAGE_NOTES,AUDIT_TYPE,START_DATE,END_DATE,START_HOUR,END_HOUR,"
              "CURTAILED_OTC_MW,UPD_DATE,UPD_DATE_GMT,UPD_BY,OASIS_REC_STAT,INTERVALSTARTTIME_GMT,INTERVALENDTIME_GMT\n")


def _out_row(notes: str, start: str, end: str = "2026-11-28T09:00:00-00:00") -> str:
    return (f"INVENTED-TI,E,17000000001|Inserted--,{notes},I,2026-09-18,2026-10-13,16,8,500,2026-10-13T00:30:16,"
            f"2026-10-13T07:30:16-00:00,OASIS,V,{start},{end}\n")


def _out_zip(tmp_path, rows):
    p = tmp_path / "20261001_20261001_TRNS_OUTAGE_N_20261012_10_09_50_v1.zip"
    with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("20261001_20261001_TRNS_OUTAGE_N_20261012_10_09_50_v1.csv", OUT_HEADER + "".join(rows))
    return p


def test_the_same_equipment_id_with_different_notes_is_two_outages(tmp_path):
    res = outages.parse(_out_zip(tmp_path, [_out_row("OMS A: LINE", "2026-08-01T06:00:00-00:00"),
                                             _out_row("OMS B: BREAKER", "2026-11-06T16:00:00-00:00")]))
    assert not res.issues and len(res.records) == 2 and {r.notes for r in res.records} == {"OMS A: LINE", "OMS B: BREAKER"}


def test_a_truly_repeated_outage_row_is_still_a_duplicate(tmp_path):
    row = _out_row("OMS A: LINE", "2026-08-01T06:00:00-00:00")
    res = outages.parse(_out_zip(tmp_path, [row, row]))
    assert res.kinds() == {"duplicate"} and len(res.records) == 1


# ---- prices: BAA from the energy price, $0 nodes, shadow-price signs -----------------------------------------------
def _world(tmp_path, *, pace_diff=4.0, extra=None, mu=None, day=DAY):
    """Nodes in OASIS's names with no BAA in the name: a located hub and ELAP per BAA, plus the nodes in `extra`. Hour 3's
    prices tie PACE to CISO; other hours PACE is `pace_diff` above. `mu` is {(key, he): posted shadow price}."""
    hours = [h for h, _ in W.MO.hours(day)]
    comps = {}
    energy = {}
    for he in hours:
        base = 40.0 + he
        energy[he] = {"CISO": base, "PACE": base + (0.0 if he == 3 else pace_diff)}
        for node, area in (("DLAP_SYN-APND", "CISO"), ("ELAP_PACE-APND", "PACE")):
            cell = {"MCE": energy[he][area], "MCC": 0.0, "MCL": 0.0, "MGHG": 0.0}
            comps[(node, he)] = {**cell, "LMP": cell["MCE"]}
    for node, area in (extra or {}).items():
        for he in hours:
            if area == "ZERO":
                comps[(node, he)] = dict.fromkeys(("MCE", "MCC", "MCL", "MGHG", "LMP"), 0.0)
            elif area == "NONE":
                e = 9.0 + he / 7
                comps[(node, he)] = {"MCE": e, "MCC": 0.0, "MCL": 0.0, "MGHG": 0.0, "LMP": e}
            else:
                comps[(node, he)] = {"MCE": energy[he][area], "MCC": 0.0, "MCL": 0.0, "MGHG": 0.0, "LMP": energy[he][area]}
    w = {"comps": comps, "mu": mu or {}, "mec": {}, "day": day}
    W.write_prices(tmp_path, w)
    if mu:
        W.write_constraints(tmp_path, w)
    # the located nodes come from the user's own pricing-node list (no node list ships with the package): an invented one
    CW.add_atl(tmp_path, day, rows=CW.atl_row("ELAP_PACE", "DEPZ") + CW.atl_row("DLAP_SYN", "DPZ"))
    return CaisoData(tmp_path, results=tmp_path / "results")


def test_a_node_without_a_baa_in_its_name_is_placed_by_its_energy_price(tmp_path):
    d = _world(tmp_path, extra={"ZZPEAK_GNODE1": "PACE", "POD_INVENTED": "CISO"})
    frame, found = unread(d.prices(DAY))
    area = frame.drop_duplicates("location").set_index("location")["area"]
    assert area["ZZPEAK_GNODE1"] == "PACE" and area["POD_INVENTED"] == "CISO" and area["ELAP_PACE"] == "PACE"
    assert not found  # everything matched and nothing was dropped
    assert frame.groupby(["area", "interval_end"])["LMP_ENE_PRC"].nunique().max() == 1


def test_a_node_at_zero_all_day_is_dropped_whatever_its_name_says(tmp_path):
    d = _world(tmp_path, extra={"PACW_BPAT.INVENTED": "ZERO", "CISO_INVENTED230": "ZERO", "AZPS_INVENTED": "ZERO"})
    frame, found = unread(d.prices(DAY))
    assert not frame["location"].isin(["PACW_BPAT.INVENTED", "CISO_INVENTED230", "AZPS_INVENTED"]).any()
    assert any("3 nodes (" in m and "not priced there" in m for m in found), found


def test_a_node_matching_no_baa_is_named_and_keeps_its_name(tmp_path):
    d = _world(tmp_path, extra={"PACE_ODDNODE": "NONE", "ODDNODE": "NONE"})
    frame, found = unread(d.prices(DAY))
    area = frame.drop_duplicates("location").set_index("location")["area"]
    assert area["PACE_ODDNODE"] == "PACE" and area["ODDNODE"] == "CISO"
    assert any("match no BAA" in m and "ODDNODE" in m for m in found), found


def test_a_tie_between_baas_all_day_goes_to_the_name_then_ciso():
    day = pd.to_datetime(["2026-10-01T08:00Z", "2026-10-01T09:00Z"])
    rows = []
    for t in day:
        for loc in ("DLAP_SYN", "ELAP_SYN", "PLAINNODE", "PACE_PLAIN"):
            rows.append({"interval_end": t, "location": loc, "LMP_ENE_PRC": 25.0})
    out, unmatched = energy_areas(pd.DataFrame(rows), "LMP_ENE_PRC", ("CISO", "PACE"),
                                  {"DLAP_SYN": "CISO", "ELAP_SYN": "PACE"})
    assert out["PLAINNODE"] == "CISO" and out["PACE_PLAIN"] == "PACE" and not unmatched


def test_a_named_node_of_a_baa_with_no_located_node_keeps_its_name():
    t = pd.Timestamp("2026-10-01T08:00Z")
    rows = [{"interval_end": t, "location": "DLAP_SYN", "LMP_ENE_PRC": 25.0},
            {"interval_end": t, "location": "PACW_SYN", "LMP_ENE_PRC": 25.0}]
    assert energy_areas(pd.DataFrame(rows), "LMP_ENE_PRC", ("CISO", "PACW"), {"DLAP_SYN": "CISO"})[0]["PACW_SYN"] == "PACW"


def test_nomograms_posted_negative_give_canonical_shadow_prices(tmp_path):
    w = W.energy_world()
    mu = {(k, he): (-v if k == W.K2 else v) for (k, he), v in w["mu"].items()}  # nomogram: posted negative, branch positive
    W.write_prices(tmp_path, w)
    W.write_constraints(tmp_path, {**w, "mu": mu})
    d = CaisoData(tmp_path, results=tmp_path / "results")
    c, found = unread(d.constraints(W.DAY))
    assert not found and (c["shadow_price"] >= 0).all() and (c.loc[c["constraint"] == W.K2, "posted_shadow_price"] < 0).all()
    rep = scoreboard(d, "E1", days=1)
    assert rep.e1 and not [r for r in rep.reasons if "shadow prices" in r], rep.reasons
    assert rep.e1[0].congestion["n"] > 0


def test_a_constraint_posted_with_both_signs_in_a_day_is_named_and_left_as_posted(tmp_path):
    w = W.energy_world()
    hours = sorted(he for (k, he), v in w["mu"].items() if k == W.K1 and v)
    mu = dict(w["mu"])
    mu[(W.K1, hours[0])] = -mu[(W.K1, hours[0])]
    W.write_prices(tmp_path, w)
    W.write_constraints(tmp_path, {**w, "mu": mu})
    d = CaisoData(tmp_path, results=tmp_path / "results")
    c, found = unread(d.constraints(W.DAY))
    assert any("both signs" in m and W.K1 in m for m in found), found
    assert (c.loc[c["constraint"] == W.K1, "shadow_price"] == c.loc[c["constraint"] == W.K1, "posted_shadow_price"]).all()


def test_an_hour_with_congestion_and_no_published_constraint_does_not_fail_e0(tmp_path):
    """A day-ahead file can show congestion (a nonzero MCC) in an hour with no PRC_NOMOGRAM row."""
    w = W.energy_world()
    hour = next(he for (k, he), v in w["mu"].items() if k == W.K1 and v)
    W.write_prices(tmp_path, w)
    W.write_constraints(tmp_path, {**w, "mu": {(k, he): v for (k, he), v in w["mu"].items() if he != hour}})
    d = CaisoData(tmp_path, results=tmp_path / "results")
    rep = scoreboard(d, "E0", days=1)
    assert rep.ok and not [r for r in rep.reasons if "unconstrained" in r], rep.reasons


def test_the_e0_rung_says_every_sources_constraint_list_is_incomplete():
    for source in (E0_SOURCE, *RT_SOURCES):
        assert e0_spec(MARKET, source).constraints_complete is False, source


def _classes(rep):
    t = rep.report_only.table
    return t[t.metric == "energy"].set_index("hour_class")["n"].to_dict()


def test_a_missing_published_row_does_not_change_an_hours_class(tmp_path):
    """The hour classes read the prices: an hour with congestion and no row stays out of "uncongested"."""
    w = W.energy_world()
    hour = next(he for (k, he), v in w["mu"].items() if k == W.K1 and v)
    whole, cut = tmp_path / "whole", tmp_path / "cut"
    for root, mu in ((whole, w["mu"]), (cut, {(k, he): v for (k, he), v in w["mu"].items() if he != hour})):
        W.write_prices(root, w)
        W.write_constraints(root, {**w, "mu": mu})
    full = scoreboard(CaisoData(whole, results=whole / "results"), "E0", days=1)
    gap = scoreboard(CaisoData(cut, results=cut / "results"), "E0", days=1)
    assert _classes(full) and _classes(gap) == _classes(full)


@pytest.mark.parametrize("off,ok", [(0.00002, True), (0.00004, False)])
def test_the_identity_holds_at_the_published_rounding_exactly(tmp_path, off, ok):
    """Five-decimal items whose sum sits exactly $0.00002 from the LMP: floating-point noise does not fail them."""
    day = DAY
    hours = [h for h, _ in W.MO.hours(day)]
    comps = {}
    for he in hours:
        for node, area in (("DLAP_SYN-APND", "CISO"), ("ELAP_SYN-APND", "PACE")):
            parts = {"MCE": 40.0 + he + 0.33333, "MCC": 0.11111, "MCL": -0.22222, "MGHG": 0.0}
            comps[(node, he)] = {**parts, "LMP": round(sum(parts.values()) + off, 5)}
    W.write_prices(tmp_path, {"comps": comps, "mu": {}, "mec": {}, "day": day})
    rep = scoreboard(CaisoData(tmp_path, results=tmp_path / "results"), "E0", days=1)
    bad = [r for r in rep.reasons if "identity" in r]
    assert not bad if ok else bad, rep.reasons
