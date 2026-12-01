"""Synthetic regressions for file-format facts the adapters first got wrong: each file here is written in the exact shape
SPP's file has, with invented names and values. `tests/test_real_files.py` runs the same checks on your own SPP files
when a folder of them is given.
"""
from __future__ import annotations

import datetime as dt

import pandas as pd
import pytest

from chatlmp_markets.backcast import check_e0, e0_spec, e1_spec
from chatlmp_spp import data as D
from chatlmp_spp.backcast import ladder as lad
from chatlmp_spp.backcast.data import SppData
from chatlmp_spp.commands.spp import _tie_row
from chatlmp_spp.data import names
from chatlmp_spp.market import on

DAY = dt.date(2026, 11, 7)
UTC = dt.timezone.utc


def test_a_bus_listed_under_the_other_baa_is_read_as_the_area_it_is_priced_in():
    """A bus file can list a West load pnode under BAA `SPP` at West's MEC, so East would have held two energy prices."""
    head = "Interval,GMTIntervalEnd,BAA,Pnode,LMP,MLC,MCC,MEC\r\n"
    rows = []
    for hour, east, west in ((7, 30.0, 10.0), (8, 31.0, 11.0)):
        stamp = (f"11/07/2026 {hour - 6:02d}:00:00", f"11/07/2026 {hour:02d}:00:00")
        rows += [f"{stamp[0]},{stamp[1]},SPP,SYN_E1,{east:.4f},0.0000,0.0000,{east:.4f}",
                 f"{stamp[0]},{stamp[1]},SPP,SYN_E2,{east + 1:.4f},1.0000,0.0000,{east:.4f}",
                 f"{stamp[0]},{stamp[1]},SWPW,SYN_W1,{west:.4f},0.0000,0.0000,{west:.4f}",
                 f"{stamp[0]},{stamp[1]},SWPW,SYN_W2,{west + 1:.4f},1.0000,0.0000,{west:.4f}",
                 f"{stamp[0]},{stamp[1]},SPP,SYN_ODD,{west:.4f},0.0000,0.0000,{west:.4f}"]
    p = D.parse(head + "\r\n".join(rows) + "\r\n", "spp.da-lmp-bus", name="DA-LMP-B-202611070100.csv")
    assert {r.area for r in p.records if r.location == "SYN_ODD"} == {"SWPW"}
    assert {r.area for r in p.records if r.location == "SYN_E1"} == {"SWPP"}
    odd = p.issues_of("area_mismatch")
    assert [i.key for i in odd] == ["SYN_ODD"] and "SWPW" in odd[0].detail


@pytest.mark.parametrize("kind,says", [
    ("area_mismatch", "check those rows before relying on them"),
    ("duplicate", "check those rows before relying on them"),
    ("gap", "it may be incomplete"),
    ("empty", "it may be incomplete"),
    ("half_point", "it may be incomplete"),
])
def test_a_finding_calls_a_file_incomplete_only_for_what_can_be_missing(kind, says):
    """One mislabelled bus in a whole day's file was reported as a file to treat as incomplete."""
    found = D.Parsed("spp.da-lmp-bus", (), (D.Issue(kind, "detail"),), name="f.csv").findings()
    assert len(found) == 1 and f"f.csv: 1 issue(s) in the file ({kind} 1)" in found[0] and found[0].endswith(says)


def test_a_bus_whose_baa_agrees_with_its_price_is_left_alone():
    head = "Interval,GMTIntervalEnd,BAA,Pnode,LMP,MLC,MCC,MEC\r\n"
    rows = [f"11/07/2026 01:00:00,11/07/2026 07:00:00,{b},SYN{n},{m:.4f},0.0000,0.0000,{m:.4f}"
            for n, (b, m) in enumerate([("SPP", 30.0), ("SPP", 30.0), ("SWPW", 10.0), ("SWPW", 10.0)])]
    p = D.parse(head + "\r\n".join(rows) + "\r\n", "spp.da-lmp-bus", name="DA-LMP-B-202611070100.csv")
    assert not p.issues_of("area_mismatch") and {r.area for r in p.records[:2]} == {"SWPP"}


def test_the_energy_column_may_spread_by_two_published_steps():
    """SPP's DA and RT files can carry neighbouring MEC values within one area-interval, up to one step each way."""
    m = on(DAY)
    end = dt.datetime(2026, 11, 7, 7, tzinfo=UTC)
    rows = [(end, f"L{i}", "SWPP", mec, mec, 0.0, 0.0) for i, mec in enumerate((20.0001, 20.0002, 20.0003))]
    frame = pd.DataFrame(rows, columns=["interval_end", "location", "area", "LMP", "MEC", "MLC", "MCC"])
    rep = check_e0(m, e0_spec(m), frame)
    assert not [r for r in rep.reasons if r.startswith("energy")], rep.reasons
    wide = frame.assign(MEC=[20.0, 20.0002, 20.0004], LMP=[20.0, 20.0002, 20.0004])
    assert [r for r in check_e0(m, e0_spec(m), wide).reasons if r.startswith("energy")]  # three steps is not jitter


def test_the_identity_keeps_the_published_rounding():
    m = on(DAY)
    end = dt.datetime(2026, 11, 7, 7, tzinfo=UTC)
    bad = pd.DataFrame([(end, "L", "SWPP", 20.0, 19.0, 0.5, 0.4)], columns=["interval_end", "location", "area", "LMP", "MEC", "MLC", "MCC"])
    assert any(r.startswith("identity") for r in check_e0(m, e0_spec(m), bad).reasons)


DA_TIE = "DC TIE NAME,HOUR END,MW,SHADOW PRICE,DIRECTION\r\n"
TIE_ROWS = ["SYN_T,11/07/2026 07:00:00,0.000,0.0000,EW", "SYN_T,11/07/2026 07:00:00,-40.000,-1.5000,WE",
            "SYN_T,11/07/2026 08:00:00,50.000,-2.5000,EW", "SYN_T,11/07/2026 08:00:00,0.000,0.0000,WE"]


def test_a_dc_tie_has_a_row_per_direction_and_no_row_is_a_duplicate():
    p = D.parse(DA_TIE + "\r\n".join(TIE_ROWS) + "\r\n", "spp.dc-tie-da", name="DA-DC-TIEFLOW-20261107.csv")
    assert not p.issues_of("duplicate") and len(p.records) == 4


def test_dc_tie_mw_is_already_signed_east_to_west():
    p = D.parse(DA_TIE + "\r\n".join(TIE_ROWS) + "\r\n", "spp.dc-tie-da", name="DA-DC-TIEFLOW-20261107.csv")
    row = _tie_row(DAY, "da", "SYN_T", list(p.records), 100.0)
    assert row["intervals"] == 2 and row["net_ew_mw"]["min"] == pytest.approx(-40.0)
    assert row["net_ew_mw"]["max"] == pytest.approx(50.0)
    assert row["ew_intervals"] == 1 and row["we_intervals"] == 1 and row["at_limit_intervals"] == 0
    assert row["shadow_price"]["nonzero_intervals"] == 2


def test_the_ttc_file_has_two_tables():
    text = ("Active TTC Values\r\nPath,Status,Required Outages,Present Outage Ranges,Overlap Range,TTC,SWPW STFC,Other Party STFC\r\n"
            "SYN 1,Active - Base case,Base case,Base case,,500,450,50\r\n\r\nUpcoming TTC Updates\r\n"
            "Path,Status,Required Outages,Present Outage Ranges,Effective Window,TTC,SWPW STFC,Other Party STFC\r\n"
            '"SYN 1",Active - Future,SYN OOS,"SYN OOS [MRID 1 | OOS | 2030-01-02]",2030-01-02 - 2030-01-04,480,430,50\r\n')
    recs = D.parse(text, "spp.ttc", name="TTC_Updates.csv").records
    assert [(r.section, r.ttc) for r in recs] == [("active", 500.0), ("upcoming", 480.0)]
    assert recs[1].effective_window.startswith("2030-01-02") and recs[0].overlap_range == ""


def test_a_ttc_table_with_a_title_but_no_header_is_refused():
    text = ("Active TTC Values\r\nPath,Status,Required Outages,Present Outage Ranges,Overlap Range,TTC,SWPW STFC,Other Party STFC\r\n"
            "SYN 1,Active - Base case,Base case,Base case,,500,450,50\r\nUpcoming TTC Updates\r\nnot,a,header\r\n")
    with pytest.raises(D.FormatError):
        D.parse(text, "spp.ttc", name="TTC_Updates.csv")


def test_the_reserve_files_carry_rows_per_balancing_area():
    text = ("Interval,GMTIntervalEnd,Reserve Zone,RegUP,RegDN,Spin,Supp,RampUP,RampDN,UncUP\r\n"
            + "".join(f"11/07/2026 01:00:00,11/07/2026 07:00:00,{z},8.0000,0.5000,5.0000,0.7500,0.0000,0.0000,0.0000\r\n"
                      for z in ("1", "21", "SPP", "SWPW")))
    recs = D.parse(text, "spp.da-mcp", name="DA-MCP-202611070100.csv").records
    assert {(r.zone, r.area, r.rollup) for r in recs} == {("1", None, False), ("21", None, False), ("SPP", "SWPP", True),
                                                         ("SWPW", "SWPW", True)}


def test_an_rtbm_row_with_one_mw_and_no_price_is_kept_as_such():
    head = "CPTINTVEND,GMTINTVEND,RCode," + ",".join(f"MW{i},Price{i}" for i in range(1, 11)) + "\r\n"
    tail = "," * 18
    rows = [f"08/09/2026 00:05:00,08/09/2026 05:05:00,0_SYN1,3.000,{tail}",
            f"08/09/2026 00:05:00,08/09/2026 05:05:00,1_SYN2,5.000,12.50{tail}",
            f"08/09/2026 00:05:00,08/09/2026 05:05:00,1_SYN3,5.000,12.50,8.000,{tail[:-2]}"]
    p = D.parse(head + "\r\n".join(rows) + "\r\n", "spp.rtbm-energy-offers", name="RTBM-ENERGY-OFFERS-202608090005.csv")
    assert (p.records[0].mw_only, p.records[0].points) == (3.0, ())
    assert p.records[1].mw_only is None and p.records[1].points == ((5.0, 12.5),)
    assert [i.line for i in p.issues_of("half_point")] == [4]  # a real half point (the second MW of a priced curve) still is one
    assert len(p.issues) == 1


def test_real_file_names_the_mapper_did_not_know():
    assert (names.identify("HOURLY_LOAD-202610.csv").product, names.identify("HOURLY_LOAD-202610.csv").kind) == ("spp.hourly-load", "monthly")
    assert (names.identify("GenMix_2011.csv").product, names.identify("GenMix_2011.csv").kind) == ("spp.genmix-annual", "annual")
    assert names.identify("GenMix2Hour_SWPW.csv").product == "spp.genmix-365-swpw"
    assert names.identify("GenMix2Hour.csv").product == "spp.genmix-365"


def test_hourly_load_has_a_row_per_control_zone_and_area_type():
    text = ("Market Hour,Balancing Area Name,Control Zone Name,Forecast Area Type,Load MW\r\n"
            "10/01/2026 06:00:00,SPP,SYN,CF,1700.000\r\n10/01/2026 06:00:00,SPP,SYN,NC,90.000\r\n")
    assert not D.parse(text, "spp.hourly-load", name="HOURLY_LOAD-202610.csv").issues


BC = ("Interval,GMTIntervalEnd,Constraint Name,Constraint Type,NERCID,TLR Level,State,Shadow Price,Monitored Facility,"
      "Contingent Facility,Source Limit,Real Time Effective Limit,Initial Effective Limit,Interconnect\r\n")


def test_shadow_prices_are_posted_negative_so_e1_reads_them_negated():
    assert lad.SHADOW_SIGN == -1 and e1_spec(on(DAY)).shadow_sign == -1


def test_an_rtbm_constraint_typed_m2m_is_market_to_market_with_no_list_on_file(tmp_path):
    (tmp_path / "RTBM-DAILY-BC-20261107.csv").write_text(
        BC + "11/07/2026 22:10:00,11/08/2026 04:10:00,SYN_TP1,M2M,31000,,BREACHED,-1400.0000,LN SYN - SYN,,200,180.00,190.00,E\r\n"
             "11/07/2026 22:10:00,11/08/2026 04:10:00,SYN_FG,FG,32000,,BINDING,-45.0000,LN SYN - SYN2,,220,200.00,210.00,E\r\n")
    cons = SppData(tmp_path).constraints(DAY, "rtbm_lmp_by_location").frame
    by = dict(zip(cons["constraint"].str.split("|").str[0], cons["m2m"].astype(bool)))
    assert by == {"SYN_TP1": True, "SYN_FG": False}
