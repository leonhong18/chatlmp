"""The data adapters on the synthetic fixtures (tests/fixtures/nyiso, written by make_fixtures.py with invented
values): every fixture parses, the E0 identity holds on the price files, the time adapters are right across both DST
changes for every stamp kind, and malformed files (truncated, reordered columns, repeated or missing hours, wrong
zone abbreviations, HTML pages) fail loudly or come back with issues, never silently."""
from __future__ import annotations

import io
import random
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import pytest

from chatlmp_markets import timeline as tl
from chatlmp_nyiso import data, market, tables
from chatlmp_nyiso.data import bids, constraints, lbmp, load, registry
from chatlmp_nyiso.data._base import AdapterError
from chatlmp_nyiso.rules import components

FIX = Path(__file__).parent / "fixtures" / "nyiso"
UTC = timezone.utc
NORMAL, FALL, SPRING = date(2026, 11, 5), date(2026, 11, 1), date(2026, 3, 8)

BY_DATASET = {
    "damlbmp_zone": "dam-lbmp-zone", "damlbmp_gen": "dam-lbmp-gen", "realtime_zone": "rt-lbmp-zone",
    "realtime_gen": "rt-lbmp-gen", "rtlbmp_zone": "rt-tw-lbmp-zone", "rtlbmp_gen": "rt-tw-lbmp-gen",
    "damlbmp_gen_refbus": "dam-refbus", "damasp": "dam-asp", "rtasp": "rt-asp",
    "DAMLimitingConstraints": "dam-constraints", "LimitingConstraints": "rt-constraints",
    "ExternalLimitsFlows": "interface-flows", "ParFlows": "par-flows", "ErieCirculationRT": "erie-rt",
    "ErieCirculationDA": "erie-da", "isolf": "isolf", "zonalBidLoad": "zonal-bid-load", "pal": "rt-load",
    "palIntegrated": "rt-load-hourly", "btmdaforecast": "btm-da-forecast", "BTMEstimatedActual": "btm-actual",
    "rtfuelmix": "fuel-mix", "OpInCommit": "op-commitments", "outSched": "outages-da", "generator": "generators",
    "load": "load-names", "activetransmissionnodes": "transmission-nodes", "tp": "subzones",
    "biddata_genbids": "bids-gen", "biddata_ucdata": "bids-uc", "biddata_loadbids": "bids-load",
    "biddata_tranbids": "bids-transaction",
}


def product_of(path: Path) -> str:
    fn = data.parse_name(path.name)
    key = BY_DATASET[fn.dataset]
    return f"{key}.month" if fn.form == "monthly" and not key.startswith("bids-") else key


FIXTURES = sorted(p for p in FIX.rglob("*") if p.is_file() and p.suffix in (".csv", ".zip"))


def parse(name: str, product: str | None = None, **kw) -> data.Table:
    p = FIX / name
    return data.parse(product or product_of(p), p, **kw)


def text(name: str) -> str:
    return (FIX / name).read_text(encoding="utf-8")


# ---- every fixture --------------------------------------------------------------------------------------------
@pytest.mark.parametrize("path", FIXTURES, ids=lambda p: str(p.relative_to(FIX)))
def test_every_fixture_parses_cleanly(path):
    t = data.parse(product_of(path), path)
    assert len(t) > 0
    assert t.ok, t.issues
    for r in t.records:
        for f in ("interval_end", "start", "end", "inserted", "posted", "out_start"):
            v = getattr(r, f, None)
            if isinstance(v, datetime):
                assert v.tzinfo is not None and v.utcoffset() == timedelta(0), (f, r)


def test_every_adapter_has_a_fixture():
    covered = {product_of(p).removesuffix(".month") for p in FIXTURES}
    assert set(data.ADAPTERS) <= covered, set(data.ADAPTERS) - covered


def test_fixtures_are_synthetic():
    """Only invented generator, equipment and constraint names (the public zone names and reference bus aside)."""
    gens = parse("generator.csv").records
    assert all(g.name.startswith("SYNTH") and g.ptid >= 1_000_000 for g in gens)  # seven digits: no NYISO list's
    for name in ("20261105LimitingConstraints.csv", "20261105DAMLimitingConstraints.csv"):
        assert all(r.facility.startswith("SYNTH") for r in parse(name).records)


# ---- file names -----------------------------------------------------------------------------------------------
@pytest.mark.parametrize("name,dataset,day,form,block,version", [
    ("20261105damlbmp_zone.csv", "damlbmp_zone", date(2026, 11, 5), "daily", None, None),
    ("20261105realtime_gen_hb08_hb15.csv", "realtime_gen", date(2026, 11, 5), "daily", (8, 15), None),
    ("20261101damlbmp_zone_csv.zip", "damlbmp_zone", date(2026, 11, 1), "monthly", None, None),
    ("19991201damlbmp_zone_csv_prev.zip", "damlbmp_zone", date(1999, 12, 1), "monthly", None, "prev"),
    ("20071201realtime_gen_hb16_hb23_csv.zip", "realtime_gen", date(2007, 12, 1), "monthly", (16, 23), None),
    ("damlbmp_gen-20261105.csv", "damlbmp_gen", date(2026, 11, 5), "oasis", None, None),
    ("20260701biddata_genbids_csv.zip", "biddata_genbids", date(2026, 7, 1), "monthly", None, None),
    ("20261105parSchedule.txt", "parSchedule", date(2026, 11, 5), "daily", None, None),
    ("currentLimitingConstraints.csv", "LimitingConstraints", None, "current", None, None),
    ("current.csv", "current", None, "current", None, None),
    ("generatorname.csv", "generatorname", None, "snapshot", None, None),
    ("outage-schedule.csv", "outage-schedule", None, "snapshot", None, None),
])
def test_file_names(name, dataset, day, form, block, version):
    fn = data.parse_name(name)
    assert (fn.dataset, fn.day, fn.form, fn.block, fn.version) == (dataset, day, form, block, version)


@pytest.mark.parametrize("name", ["20261306damlbmp_zone.csv", "damlbmp.xlsx", "20261105damlbmp_zone_hb20_hb09.csv"])
def test_bad_file_names(name):
    with pytest.raises(AdapterError):
        data.parse_name(name)


def test_oasis_and_mis_names_read_the_same():
    a, b = parse("20261105damlbmp_gen.csv"), parse("damlbmp_gen-20261105.csv")
    assert a.records == b.records
    assert (a.file.form, b.file.form) == ("daily", "oasis")


def test_monthly_zip_reads_every_day():
    t = parse("20261101damlbmp_zone_csv.zip")
    days = sorted({tl.operating_day(r.interval_end, "EPT") for r in t.records})
    assert days == [date(2026, 11, 1), date(2026, 11, 2), date(2026, 11, 3)]
    assert len(t) == (25 + 24 + 24) * 4


# ---- E0 on the price files ------------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def mkt():
    return market.build(), tables.table()


@pytest.mark.parametrize("product,day", [("dam-lbmp-gen", NORMAL), ("dam-lbmp-zone", NORMAL), ("rt-lbmp-gen", NORMAL),
                                         ("rt-lbmp-zone", NORMAL), ("dam-lbmp-zone", FALL),
                                         ("rt-lbmp-zone", SPRING)])
def test_e0_identity_holds(mkt, product, day):
    m, t = mkt
    ds = {"dam-lbmp-gen": "damlbmp_gen", "dam-lbmp-zone": "damlbmp_zone", "rt-lbmp-gen": "realtime_gen",
          "rt-lbmp-zone": "realtime_zone"}[product]
    table = parse(f"{day:%Y%m%d}{ds}.csv")
    gen = parse(f"{day:%Y%m%d}{ds.replace('zone', 'gen')}.csv")
    if product.endswith("gen"):
        frame = lbmp.e0_rows(table)
        from chatlmp_markets.model.components import derive_columns

        frame = derive_columns(m.components, ds, components.PRICE_COLUMN, pd.DataFrame(frame))
    else:
        frame = lbmp.e0_frame(table, gen)
    assert len(frame["interval_end"]) == len(table)
    rep = components.price_schema(m, t, lbmp.source_key(product), NORMAL).check_columns(frame)
    assert rep.ok, rep


def test_e0_fails_when_the_sign_is_wrong(mkt):
    m, t = mkt
    table = parse("20261105damlbmp_zone.csv")
    frame = lbmp.e0_frame(table, parse("20261105damlbmp_gen.csv"))
    frame[components.CONGESTION_COLUMN] = [-x for x in frame[components.CONGESTION_COLUMN]]
    assert not components.price_schema(m, t, "damlbmp_zone", NORMAL).check_columns(frame).ok


def test_refbus_file_matches_the_generator_files_reference_rows():
    assert lbmp.reference(parse("20261105damlbmp_gen_refbus.csv")) == lbmp.reference(parse("20261105damlbmp_gen.csv"))


def test_zonal_table_has_no_reference_row():
    with pytest.raises(AdapterError, match="reference"):
        lbmp.reference(parse("20261105damlbmp_zone.csv"))


# ---- intervals ------------------------------------------------------------------------------------------------
def by_loc(t):
    out = {}
    for r in t.records:
        out.setdefault(r.name, []).append(r)
    return out


@pytest.mark.parametrize("day,hours", [(NORMAL, 24), (FALL, 25), (SPRING, 23)])
def test_rt_interval_seconds_cover_the_day(day, hours):
    for name, rs in by_loc(parse(f"{day:%Y%m%d}realtime_zone.csv")).items():
        assert sum(r.seconds for r in rs) == hours * 3600, name
        ends = [r.interval_end for r in rs]
        assert ends == sorted(ends) and len(set(ends)) == len(ends)
        assert ends[0] == tl.day_start(day, "EPT") + timedelta(minutes=5)
        assert ends[-1] == tl.day_start(day + timedelta(days=1), "EPT")


def test_rtd_cam_intervals_are_weighted_by_seconds():
    rs = by_loc(parse("20261105realtime_zone.csv"))["CAPITL"]
    cam = [r for r in rs if tl.from_utc(r.interval_end, "EPT")[0].second]
    assert [r.seconds for r in cam] == [141, 97]  # 15:15:00 -> 15:17:21, 18:40:00 -> 18:41:37 (invented stamps)
    after = rs[rs.index(cam[0]) + 1]
    assert after.seconds == 159  # 15:17:21 -> 15:20:00
    pts = [(tl.Interval(r.interval_end, r.seconds), r.lbmp) for r in rs]
    hourly = tl.time_weighted(pts, 3600)
    assert len(hourly) == 24 and all(h.complete and h.covered == 3600 for h in hourly)


def test_rt_advisory_rows_after_the_fetch_time():
    as_of = datetime(2026, 11, 5, 20, 0, tzinfo=UTC)  # 15:00 EST
    t = parse("20261105realtime_zone.csv", as_of=as_of)
    adv = [r for r in t.records if r.advisory]
    assert adv and all(r.interval_end > as_of for r in adv)
    assert all(not r.advisory for r in t.records if r.interval_end <= as_of)
    assert len(lbmp.e0_frame(t, parse("20261105realtime_gen.csv"))["location"]) == len(t) - len(adv)


# ---- DST: every stamp kind ------------------------------------------------------------------------------------
def z(s: str) -> datetime:
    return datetime.fromisoformat(s).replace(tzinfo=UTC)


def test_fall_dam_hour_beginning_without_zone_column():
    rs = by_loc(parse("20261101damlbmp_zone.csv"))["CAPITL"]
    assert len(rs) == 25
    assert [r.interval_end for r in rs[:4]] == [z("2026-11-01T05:00"), z("2026-11-01T06:00"), z("2026-11-01T07:00"),
                                                z("2026-11-01T08:00")]
    labels = [tl.utc_to_hour_ending(r.interval_end, "EPT") for r in rs[1:3]]
    assert labels == [(FALL, 2, False), (FALL, 2, True)]  # HE02 twice: daylight, then standard


def test_fall_rt_end_stamps_by_order():
    rs = by_loc(parse("20261101realtime_zone.csv"))["N.Y.C."]
    ones = [r.interval_end for r in rs if tl.from_utc(r.interval_end, "EPT")[0].strftime("%H:%M") == "01:00"]
    assert ones == [z("2026-11-01T05:00"), z("2026-11-01T06:00")]


def test_fall_zone_column_decides_the_pass():
    rs = [r for r in parse("20261101damasp.csv").records if r.name == "CAPITL"]
    assert len(rs) == 25
    assert [r.interval_end for r in rs[1:3]] == [z("2026-11-01T06:00"), z("2026-11-01T07:00")]
    rt = [r for r in parse("20261101rtasp.csv").records if r.name == "WEST"]
    assert len(rt) == 300 and len({r.interval_end for r in rt}) == 300


def test_spring_day_skips_the_two_am_hour():
    rs = by_loc(parse("20260308damlbmp_zone.csv"))["WEST"]
    assert len(rs) == 23
    assert rs[2].interval_end - rs[1].interval_end == timedelta(hours=1)
    assert rs[1].interval_end == z("2026-03-08T07:00") and rs[2].interval_end == z("2026-03-08T08:00")


def test_spring_rt_label_two_am_is_the_gap_end():
    a = parse("20260308realtime_zone.csv").records
    b = data.parse("rt-lbmp-zone", FIX / "variants" / "20260308realtime_zone.csv").records
    assert [r.interval_end for r in a] == [r.interval_end for r in b]


def test_spring_skipped_time_in_an_hour_beginning_file_is_refused():
    bad = text("20260308damlbmp_zone.csv").replace("03/08/2026 03:00", "03/08/2026 02:00")
    with pytest.raises(AdapterError, match="does not occur"):
        data.parse("dam-lbmp-zone", bad.encode(), name="20260308damlbmp_zone.csv")


def test_zone_abbreviation_that_does_not_fit_is_refused():
    bad = text("20261105damasp.csv").replace(",EST,", ",EDT,", 1)
    with pytest.raises(AdapterError):
        data.parse("dam-asp", bad.encode(), name="20261105damasp.csv")


def _dam_file(day: date) -> str:
    from fixtures import make_fixtures as M
    return M.dam_zone(day)


def _rt_file(day: date) -> str:
    from fixtures import make_fixtures as M
    return M.rt(day, M.ZONES, cam=False)


def test_time_adapter_sweep_over_a_year_dam():
    """Property sweep: on every day of 2026, the DAM file's hours are the day's clock hours in order, each ending
    one hour after it begins, and HE labels round-trip."""
    d = date(2026, 1, 1)
    while d.year == 2026:
        rs = by_loc(data.parse("dam-lbmp-zone", _dam_file(d).encode(), name=f"{d:%Y%m%d}damlbmp_zone.csv"))["WEST"]
        n = tl.hours_in_day(d, "EPT")
        assert len(rs) == n, d
        assert [r.interval_end for r in rs] == [tl.day_start(d, "EPT") + timedelta(hours=k) for k in range(1, n + 1)]
        for r in rs:
            day, he, rep = tl.utc_to_hour_ending(r.interval_end, "EPT")
            assert day == d and tl.hour_ending_to_utc(day, he, "EPT", repeated=rep) == r.interval_end
        d += timedelta(days=1)


@pytest.mark.parametrize("day", [date(2026, 3, 7), SPRING, date(2026, 3, 9), date(2026, 10, 31), FALL,
                                 date(2026, 11, 2), date(2025, 11, 2), date(2027, 3, 14)])
def test_time_adapter_rt_around_dst(day):
    rs = by_loc(data.parse("rt-lbmp-zone", _rt_file(day).encode(), name=f"{day:%Y%m%d}realtime_zone.csv"))["CAPITL"]
    assert len(rs) == tl.hours_in_day(day, "EPT") * 12
    assert all(r.seconds == 300 for r in rs)
    assert all(tl.operating_day(r.interval_end, "EPT") == day for r in rs)


# ---- fuzz ---------------------------------------------------------------------------------------------------
def _rows(name):
    t = text(name)
    lines = t.splitlines(keepends=True)
    return lines[0], lines[1:]


@pytest.mark.parametrize("name", ["20261105damlbmp_zone.csv", "20261105realtime_zone.csv", "20261105damasp.csv",
                                  "20261105ExternalLimitsFlows.csv", "20261105zonalBidLoad.csv"])
def test_truncated_files_never_parse_silently(name):
    full = text(name)
    n = len(parse(name))
    rnd = random.Random(7)
    cuts = sorted({rnd.randrange(len(full) // 4, len(full) - 1) for _ in range(60)})
    for c in cuts:
        cut = full[:c]
        try:
            t = data.parse(product_of(FIX / name), cut.encode(), name=name)
        except AdapterError:
            continue
        assert t.issues or len(t) == n, (c, cut[-40:])


def test_truncated_mid_row_is_an_error_naming_the_line():
    t = text("20261105damlbmp_zone.csv")
    cut = t[:t.rindex(",", 0, len(t) // 2)]
    with pytest.raises(AdapterError, match=r"line \d+"):
        data.parse("dam-lbmp-zone", cut.encode(), name="20261105damlbmp_zone.csv")


def test_truncated_at_a_row_boundary_reports_missing_hours():
    hdr, rows = _rows("20261105damlbmp_zone.csv")
    t = data.parse("dam-lbmp-zone", (hdr + "".join(rows[:40])).encode(), name="20261105damlbmp_zone.csv")
    assert {i.kind for i in t.issues} == {"missing"}


@pytest.mark.parametrize("name", ["20261105damlbmp_gen.csv", "20261105realtime_zone.csv", "20261105rtasp.csv",
                                  "20261105DAMLimitingConstraints.csv", "20261105ParFlows.csv",
                                  "20261105zonalBidLoad.csv", "generator.csv", "20261105OpInCommit.csv"])
def test_reordered_columns_read_the_same(name):
    import csv
    rows = list(csv.reader(io.StringIO(text(name)), skipinitialspace=True))
    order = list(range(len(rows[0])))[::-1]
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\r\n")
    for r in rows:
        w.writerow([r[i] for i in order])
    a = parse(name)
    b = data.parse(product_of(FIX / name), out.getvalue().encode(), name=name)
    assert a.records == b.records


def test_repeated_hour_on_an_ordinary_day_is_an_error():
    hdr, rows = _rows("20261105damlbmp_zone.csv")
    dup = hdr + "".join(rows[:8] + rows[4:8] + rows[8:])
    with pytest.raises(AdapterError, match="twice"):
        data.parse("dam-lbmp-zone", dup.encode(), name="20261105damlbmp_zone.csv")


def test_third_pass_of_the_repeated_hour_is_an_error():
    hdr, rows = _rows("20261101damlbmp_zone.csv")
    one_am = [r for r in rows if "11/01/2026 01:00" in r][:4]
    bad = hdr + "".join(rows[:12] + one_am + rows[12:])
    with pytest.raises(AdapterError, match="appears 3 times"):
        data.parse("dam-lbmp-zone", bad.encode(), name="20261101damlbmp_zone.csv")


def test_missing_hour_is_an_issue():
    hdr, rows = _rows("20261105damlbmp_zone.csv")
    t = data.parse("dam-lbmp-zone", (hdr + "".join(rows[:20] + rows[24:])).encode(), name="20261105damlbmp_zone.csv")
    assert [i.kind for i in t.issues] == ["missing"] * 4
    assert t.issues[0].detail.startswith("1 interval(s) missing")


def test_missing_hour_on_the_fall_day_is_an_issue():
    hdr, rows = _rows("20261101damlbmp_zone.csv")
    second = [i for i, r in enumerate(rows) if "11/01/2026 01:00" in r][4:]  # the standard-time pass
    t = data.parse("dam-lbmp-zone", (hdr + "".join(r for i, r in enumerate(rows) if i not in second)).encode(),
                   name="20261101damlbmp_zone.csv")
    assert len(t) == 96 and {i.kind for i in t.issues} == {"missing"}


def test_missing_rt_interval_is_a_gap_not_a_long_interval():
    hdr, rows = _rows("20261105realtime_zone.csv")
    drop = [i for i, r in enumerate(rows) if "11/05/2026 10:05:00" in r]
    t = data.parse("rt-lbmp-zone", (hdr + "".join(r for i, r in enumerate(rows) if i not in drop)).encode(),
                   name="20261105realtime_zone.csv")
    assert {i.kind for i in t.issues} == {"gap", "missing"}
    assert max(r.seconds for r in t.records) <= 300


def test_missing_column_is_named():
    bad = text("20261105damlbmp_zone.csv").replace("Marginal Cost Losses ($/MWHr)", "Losses")
    with pytest.raises(AdapterError, match="Marginal Cost Losses"):
        data.parse("dam-lbmp-zone", bad.encode(), name="20261105damlbmp_zone.csv")


def test_bad_number_names_line_and_field():
    hdr, rows = _rows("20261105damlbmp_zone.csv")
    cells = rows[3].split(",")
    cells[3] = "abc"
    rows[3] = ",".join(cells)
    with pytest.raises(AdapterError, match=r"line 5 LBMP"):
        data.parse("dam-lbmp-zone", (hdr + "".join(rows)).encode(), name="20261105damlbmp_zone.csv")


def test_html_page_saved_as_a_file_is_refused():
    page = b'<!DOCTYPE HTML PUBLIC "-//IETF//DTD HTML 2.0//EN">\n<html><head><title>404 Not Found</title></head></html>'
    with pytest.raises(AdapterError, match="HTML"):
        data.parse("dam-lbmp-zone", page, name="20261105damlbmp_zone.csv")


def test_corrupt_zip_is_refused():
    b = (FIX / "20261101damlbmp_zone_csv.zip").read_bytes()
    with pytest.raises(AdapterError):
        data.parse("dam-lbmp-zone.month", b[: len(b) // 2], name="20261101damlbmp_zone_csv.zip")


def test_crlf_bom_and_padding_are_read():
    raw = "﻿" + text("20261105damlbmp_zone.csv").replace(",", " , ")
    t = data.parse("dam-lbmp-zone", raw.encode("utf-8"), name="20261105damlbmp_zone.csv")
    assert t.records == parse("20261105damlbmp_zone.csv").records


def test_unknown_product_and_pending_products():
    with pytest.raises(AdapterError, match="not a NYISO product"):
        data.parse("nope", b"x")
    with pytest.raises(AdapterError, match="no adapter yet"):
        data.parse("imer-rt", b"x")


# ---- other families -------------------------------------------------------------------------------------------
def test_constraints_signs_and_stamps():
    t = tables.table()
    rt = parse("20261105LimitingConstraints.csv")
    assert rt.records[0].interval_end == z("2026-11-05T09:00")  # stamp 04:00 EST is the interval end
    mus = constraints.shadow_prices(rt, t, NORMAL)
    assert all(mu > 0 for _, _, mu in mus)
    da = parse("20261105DAMLimitingConstraints.csv")
    assert da.records[0].contingency == "BASE CASE" and da.records[0].interval_end == z("2026-11-05T14:00")


def test_interface_limits():
    rs = parse("20261105ExternalLimitsFlows.csv").records
    east = next(r for r in rs if r.interface == "SYNTH EAST")
    south = next(r for r in rs if r.interface == "SYNTH SOUTH")
    assert east.limited(1) and not south.limited(1) and not east.limited(-1)
    assert rs[0].interval_end == z("2026-11-05T05:05")


def test_load_forecast_keeps_the_issue_day():
    t = parse("20261105isolf.csv")
    assert {r.issued for r in t.records} == {NORMAL}
    assert {r.zone for r in t.records} == set(load.ISOLF_ZONES.values())
    days = {tl.operating_day(r.interval_end, "EPT") for r in t.records}
    assert min(days) == NORMAL and max(days) == NORMAL + timedelta(days=6)


def test_commitments_end_after_the_last_minute():
    r = parse("20261105OpInCommit.csv").records[0]
    assert r.end - r.start == timedelta(hours=1) and r.commitment_type == "SRE" and not r.ambiguous


def test_bids_are_utc_and_masked():
    g = parse("20260701biddata_genbids_csv.zip").records
    assert g[0].interval_end == z("2026-07-01T05:00") and g[0].market == "DAM"
    assert g[0].curve == ((12.0, 18.5), (40.0, 24.0), (75.0, 31.25))
    assert any(p[0] < 0 for r in g for p in r.curve)  # storage-like negative MW kept
    assert all(isinstance(r.masked_gen, str) and not hasattr(r, "ptid") for r in g)
    assert tl.operating_day(max(r.interval_end for r in g), "EPT") == date(2026, 7, 31)
    uc = parse("20260701biddata_ucdata_csv.zip").records[0]
    assert uc.startup == ((8.0, 1500.0), (24.0, 2400.0)) and uc.max_stops_per_day == 2
    lb = parse("20260701biddata_loadbids_csv.zip").records[0]
    assert lb.price_caps == ((100.0, 75.0), (50.0, 120.0))
    tb = parse("20260701biddata_tranbids_csv.zip").records[0]
    assert (tb.sending_area, tb.receiving_area, tb.curve) == ("NYIS", "PJM", ((25.0, 42.1),))


def test_bids_outside_their_month_are_an_issue():
    raw = zipfile.ZipFile(FIX / "20260701biddata_loadbids_csv.zip").read("20260701biddata_loadbids.csv").decode()
    raw = raw.replace("01JUL2026:05:00:00", "01AUG2026:05:00:00")
    t = bids.parse("bids-load", raw.encode(), name="20260701biddata_loadbids.csv")
    assert [i.kind for i in t.issues] == ["outside_month"]


def test_curve_point_with_mw_but_no_price_is_an_error():
    raw = zipfile.ZipFile(FIX / "20260701biddata_genbids_csv.zip").read("20260701biddata_genbids.csv").decode()
    raw = raw.replace("    31.25,", "     ,", 1)
    with pytest.raises(AdapterError, match="curve point 3"):
        bids.parse("bids-gen", raw.encode(), name="20260701biddata_genbids.csv")


def test_node_rows_load_into_the_registry(tmp_path):
    import csv

    from chatlmp_markets.nodes import registry as reg
    rows = registry.node_rows([*parse("generator.csv").records, *parse("activetransmissionnodes.csv").records],
                              NORMAL, "generator.csv; activetransmissionnodes.csv (snapshot 2026-11-05)")
    with open(tmp_path / "nodes.csv", "w", newline="") as f:
        w = csv.DictWriter(f, reg.NODE_COLUMNS)
        w.writeheader()
        w.writerows(rows)
    r = reg.load(tmp_path, "nyiso")
    on = r.nodes_on(NORMAL)
    assert {n.kind for n in on} == {"gen", "bus"} and len(on) == 5
    assert r.node("1900101", NORMAL).lat == pytest.approx(41.1)


def test_duplicate_ptid_in_a_name_list_is_an_error():
    t = text("load.csv")
    with pytest.raises(AdapterError, match="listed twice"):
        data.parse("load-names", (t + t.splitlines(keepends=True)[1]).encode(), name="load.csv")


def test_fixtures_regenerate(tmp_path, monkeypatch):
    """Every committed fixture is exactly what make_fixtures.py writes (zips compared member by member), and
    nothing else is in the folder: the fixtures are synthetic."""
    from fixtures import make_fixtures as M
    monkeypatch.setattr(M, "OUT", tmp_path)
    M.main()
    want = sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*") if p.is_file())
    have = sorted(p.relative_to(FIX) for p in FIX.rglob("*") if p.is_file() and p.name not in M.KEPT)
    assert have == want
    for rel in want:
        a, b = tmp_path / rel, FIX / rel
        if rel.suffix == ".zip":
            za, zb = zipfile.ZipFile(a), zipfile.ZipFile(b)
            assert za.namelist() == zb.namelist()
            assert all(za.read(n) == zb.read(n) for n in za.namelist()), rel
        else:
            assert a.read_bytes() == b.read_bytes(), rel


def test_hour_block_file_starts_at_its_block():
    hdr, rows = _rows("20261105realtime_gen.csv")
    keep = [r for r in rows if r[12:14] in {f"{h:02d}" for h in range(8, 16)} and not r.startswith('"11/05/2026 08:00')]
    t = data.parse("rt-lbmp-gen", (hdr + "".join(keep)).encode(), name="20261105realtime_gen_hb08_hb15.csv")
    assert t.ok, t.issues
    assert t.file.block == (8, 15)
    rs = by_loc(t)["NYISO_LBMP_REFERENCE"]
    assert rs[0].seconds == 300 and sum(r.seconds for r in rs) == 8 * 3600 - 300
