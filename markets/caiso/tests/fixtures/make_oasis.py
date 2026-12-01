"""Generate the synthetic OASIS fixtures in `tests/fixtures/oasis/`: CAISO's exact file layouts (names, headers,
column order, stamp formats, the fall-back HE25 and the spring-forward gap) filled with invented values. No value,
node, constraint, resource id or effective date comes from a real OASIS file: the ids are invented in the published
naming shapes (`TH_<name>_GEN-APND`, `DLAP_<name>-APND`, ...) and the dates are round, invented ones.

Each folder is one download: its name is the zip's stem, its files the zip's members. Tests zip a folder at run
time (`tests/oasis_fixtures.py`), since raw zips are git-ignored. `tests/test_fixtures.py` checks that this script
reproduces the committed files byte for byte.

    uv run python tests/fixtures/make_oasis.py          # rewrite the folder
"""
from __future__ import annotations

import csv
import io
import random
import shutil
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

OUT = Path(__file__).resolve().parent / "oasis"
PT = ZoneInfo("America/Los_Angeles")
UTC = timezone.utc

LMP_HEADER = ["INTERVALSTARTTIME_GMT", "INTERVALENDTIME_GMT", "OPR_DT", "OPR_HR", "OPR_INTERVAL", "NODE_ID_XML",
              "NODE_ID", "NODE", "MARKET_RUN_ID", "LMP_TYPE", "XML_DATA_ITEM", "PNODE_RESMRID", "GRP_TYPE", "POS",
              "MW", "GROUP"]
ITEMS = [("LMP", "LMP_PRC"), ("MCE", "LMP_ENE_PRC"), ("MCC", "LMP_CONG_PRC"), ("MCL", "LMP_LOSS_PRC"),
         ("MGHG", "LMP_GHG_PRC")]
HUB = "TH_SYN_GEN-APND"
NODES = ["ALDER_1_N001", "BIRCH_6_N014", HUB]


# ---- clock ---------------------------------------------------------------------------------------------------------
def gmt(t: datetime) -> str:
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S-00:00")


def hours(day: date) -> list[tuple[int, datetime]]:
    """(OPR_HR, UTC start) for each hour of a Pacific day, CAISO numbering: clock hours, the repeated 01:00 as 25."""
    start = datetime(day.year, day.month, day.day, tzinfo=PT).astimezone(UTC)
    end = datetime.combine(day + timedelta(days=1), datetime.min.time(), PT).astimezone(UTC)
    out, t = [], start
    while t < end:
        local = t.astimezone(PT)  # fold=1 on the second pass through a repeated wall time
        out.append((25 if local.fold else local.hour + 1, t))
        t += timedelta(hours=1)
    return out


def num(v: float) -> str:
    s = f"{v:.5f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def write(folder: str, member: str, header: list[str], rows: list[list]) -> None:
    d = OUT / folder
    d.mkdir(parents=True, exist_ok=True)
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(header)
    w.writerows(rows)
    (d / member).write_text(buf.getvalue(), encoding="utf-8", newline="")


# ---- prices --------------------------------------------------------------------------------------------------------
def components(rng: random.Random, nodes, keys):
    """Invented components per (node, key) whose rounded sum is the LMP."""
    out = {}
    for k in keys:
        mce = round(rng.uniform(18, 95), 5)
        for n in nodes:
            mcc = round(rng.uniform(-4, 6), 5) if rng.random() < 0.6 else 0.0
            mcl = round(mce * rng.uniform(-0.06, 0.07), 5)
            ghg = round(rng.uniform(0, 3), 5) if rng.random() < 0.3 else 0.0
            out[(n, k)] = {"MCE": mce, "MCC": mcc, "MCL": mcl, "MGHG": ghg, "LMP": round(mce + mcc + mcl + ghg, 5)}
    return out


def lmp_rows(day, run, nodes, intervals, comps, item, grp="ALL", group=1):
    """Rows of one data item. `intervals`: [(OPR_HR, OPR_INTERVAL, start, end)]."""
    rows = []
    short = dict((x, y) for y, x in ITEMS)[item]
    for n in nodes:
        for he, iv, a, b in intervals:
            v = comps[(n, (he, iv))][short]
            rows.append([gmt(a), gmt(b), day.isoformat(), he, iv, n, n, n, run, short, item, n, grp,
                         1 if not n.endswith("-APND") else 0, num(v), group])
    return rows


def dam_group(rng):
    day = date(2026, 11, 1)  # the fall-back day: 25 hours, HE25 the repeated 01:00
    ivs = [(he, 0, a, a + timedelta(hours=1)) for he, a in hours(day)]
    order = ivs[:]
    rng.shuffle(order)  # OASIS does not sort rows by time
    comps = components(rng, NODES, [(he, 0) for he, *_ in ivs])
    folder = "20261101_20261101_DAM_LMP_GRP_N_N_v12_csv"
    for short, item in ITEMS:
        write(folder, f"20261101_20261101_PRC_LMP_DAM_{short}_v12.csv", LMP_HEADER,
              lmp_rows(day, "DAM", NODES, order, comps, item))


def dam_single(rng, day, stamp, folder_version=1):
    ivs = [(he, 0, a, a + timedelta(hours=1)) for he, a in hours(day)]
    comps = components(rng, [HUB], [(he, 0) for he, *_ in ivs])
    stem = f"{day:%Y%m%d}_{day:%Y%m%d}_PRC_LMP_DAM_{stamp}_v{folder_version}"
    rows = []
    for g, (short, item) in enumerate(ITEMS, start=1):
        for r in lmp_rows(day, "DAM", [HUB], ivs, comps, item, grp="ALL_APNODES"):
            r[-1] = g
            rows.append(r)
    write(stem, stem + ".csv", LMP_HEADER, rows)


def rt_single(rng, query, run, day, stamp, seconds, value_header, nodes):
    per = 3600 // seconds
    ivs = []
    for he, a in hours(day):
        for i in range(1, per + 1):
            s = a + timedelta(seconds=seconds * (i - 1))
            ivs.append((he, i, s, s + timedelta(seconds=seconds)))
    comps = components(rng, nodes, [(he, i) for he, i, *_ in ivs])
    stem = f"{day:%Y%m%d}_{day:%Y%m%d}_{query}_{run}_{stamp}_v3"
    header = [value_header if h == "MW" else h for h in LMP_HEADER]
    rows = []
    for g, (short, item) in enumerate(ITEMS, start=1):
        for r in lmp_rows(day, run, nodes, ivs, comps, item, grp="ALL_APNODES"):
            r[-1] = g
            rows.append(r)
    write(stem, stem + ".csv", header, rows)


def cap_prices(rng):
    day = date(2026, 11, 1)
    folder = "20261101_20261101_DAM_CAP_PRC_GRP_N_N_v1_csv"
    header = ["MKT_TYPE", "INTERVAL_START_GMT", "INTERVAL_END_GMT", "NODE", "PRODUCT", "MARGINAL_CLEARING_PRICE",
              "CAPACITY_PRICE", "CONGESTION_PRICE", "LOSS_PRICE", "GROUP"]
    rows = []
    for n in NODES[:2]:
        for prod in ("IRD", "IRU", "RCD", "RCU"):
            for he, a in hours(day):
                cap = round(rng.uniform(0, 4), 2) if rng.random() < 0.5 else 0.0
                cong = round(rng.uniform(-0.5, 0.5), 2) if prod.startswith("IR") and rng.random() < 0.2 else 0.0
                rows.append(["DAM", gmt(a), gmt(a + timedelta(hours=1)), n, prod, num(round(cap + cong, 2)),
                             num(cap), num(cong), "", 1])
    write(folder, "20261101_20261101_CAP_PRC_GRP_N_v1.csv", header, rows)


# ---- constraints, reserves, forecasts, interchange ---------------------------------------------------------------
def nomogram(rng):
    day = date(2026, 10, 1)
    stem = "20261001_20261001_PRC_NOMOGRAM_DAM_20260930_13_41_07_v1"
    header = ["INTERVALSTARTTIME_GMT", "INTERVALENDTIME_GMT", "OPR_DT", "OPR_HR", "OPR_INTERVAL", "OPR_TYPE",
              "MARKET_RUN_ID", "NOMOGRAM_ID_XML", "NOMOGRAM_ID", "CONSTRAINT_CAUSE", "PRC", "GROUP"]
    cons = [("30001_ALDER_115_30002_BIRCH_115_BR_1 _1", "Base Case"),
            ("30001_ALDER_115_30002_BIRCH_115_BR_1 _1", "SYN1 CEDAR-DOGWOOD 230"),
            ("ELM_NG", "Base Case")]
    rows, g = [], 0
    for cid, cause in cons:
        g += 1
        for he, a in hours(day):
            if rng.random() < 0.35:
                rows.append([gmt(a), gmt(a + timedelta(hours=1)), day.isoformat(), he, 0, "Hourly", "DAM", cid, cid,
                             cause, num(round(rng.uniform(0.1, 60), 5)), g])
    write(stem, stem + ".csv", header, rows)


def as_prices(rng):
    day = date(2026, 10, 1)
    stem = "20261001_20261001_PRC_AS_DAM_20260930_13_45_22_v1"
    header = ["INTERVALSTARTTIME_GMT", "INTERVALENDTIME_GMT", "OPR_DT", "OPR_HR", "OPR_INTERVAL", "OPR_TYPE",
              "ANC_TYPE", "ANC_REGION", "MARKET_RUN_ID", "XML_DATA_ITEM", "MW", "GROUP"]
    rows, g = [], 0
    for code, item in (("NR", "NS_CLR_PRC"), ("RD", "RD_CLR_PRC"), ("RU", "RU_CLR_PRC"), ("SR", "SP_CLR_PRC")):
        g += 1
        for he, a in hours(day):
            rows.append([gmt(a), gmt(a + timedelta(hours=1)), day.isoformat(), he, 0, "Hourly", code,
                         "AS_CAISO_EXP", "DAM", item, num(round(rng.uniform(0, 12), 2)), g])
    write(stem, stem + ".csv", header, rows)


def load_forecast(rng):
    day = date(2026, 3, 8)  # spring-forward: 23 hours, no HE3
    stem = "20260308_20260308_SLD_FCST_DAM_20260307_09_12_40_v1"
    header = ["INTERVALSTARTTIME_GMT", "INTERVALENDTIME_GMT", "LOAD_TYPE", "OPR_DT", "OPR_HR", "OPR_INTERVAL",
              "MARKET_RUN_ID", "TAC_AREA_NAME", "LABEL", "XML_DATA_ITEM", "POS", "MW", "EXECUTION_TYPE", "GROUP"]
    rows, g = [], 0
    for area, base in (("SYN-TAC", 21000.0), ("AVA", 900.0)):
        g += 1
        for he, a in hours(day):
            rows.append([gmt(a), gmt(a + timedelta(hours=1)), 1, day.isoformat(), he, 0, "DAM", area,
                         "Demand Forecast Day Ahead", "SYS_FCST_DA_MW", 3.8, num(round(base * rng.uniform(.8, 1.2), 2)),
                         "DAM", g])
    write(stem, stem + ".csv", header, rows)


def eim_transfer(rng):
    """Layout assumed from the OASIS long convention: ENE_EIM_TRANSFER was not sampled."""
    day = date(2026, 10, 1)
    stem = "20261001_20261001_ENE_EIM_TRANSFER_RTD_20261002_00_30_00_v1"
    header = ["INTERVALSTARTTIME_GMT", "INTERVALENDTIME_GMT", "OPR_DT", "OPR_HR", "OPR_INTERVAL", "FROM_BAA",
              "TO_BAA", "MARKET_RUN_ID", "XML_DATA_ITEM", "MW", "GROUP"]
    rows = []
    for he, a in hours(day)[:2]:
        for i in range(1, 13):
            s = a + timedelta(minutes=5 * (i - 1))
            rows.append([gmt(s), gmt(s + timedelta(minutes=5)), day.isoformat(), he, i, "CISO", "PACW", "RTD",
                         "ENE_EIM_TRANSFER_MW", num(round(rng.uniform(-300, 600), 2)), 1])
    write(stem, stem + ".csv", header, rows)


# ---- outages, bids, reference --------------------------------------------------------------------------------------
def outages(rng):
    stem = "20261001_20261001_TRNS_OUTAGE_N_20261001_06_02_44_v1"
    header = ["TI_ID", "TI_DIRECTION", "EQUIPMENT_OUTAGE", "OUTAGE_NOTES", "AUDIT_TYPE", "START_DATE", "END_DATE",
              "START_HOUR", "END_HOUR", "CURTAILED_OTC_MW", "UPD_DATE", "UPD_DATE_GMT", "UPD_BY", "OASIS_REC_STAT",
              "INTERVALSTARTTIME_GMT", "INTERVALENDTIME_GMT"]
    rows = []
    specs = [("ALDER-BIRCH_ITC", "E", "90000000001|Inserted--", "OMS 9000001: Synthetic Path Limits-PATH LIMITS-0.00",
              (2026, 9, 18, 15), (2026, 10, 13, 8), 661),
             ("ALDER-BIRCH_ITC", "I", "90000000002|Inserted--", "OMS 9000001: Synthetic Path Limits, both directions",
              (2026, 9, 18, 15), (2026, 10, 13, 8), 450),
             ("CEDAR_MSL", "E", "90000000003|Updated--", "OMS 9000002: line maintenance", (2026, 10, 1, 6),
              (2026, 10, 2, 18), 125.5)]
    for ti, d, eq, note, a, b, mw in specs:
        sa = datetime(*a, tzinfo=PT)
        sb = datetime(*b, tzinfo=PT)
        upd = datetime(2026, 9, 30, 17, 30, 16, tzinfo=PT)
        rows.append([ti, d, eq, note, "I", sa.date().isoformat(), sb.date().isoformat(), sa.hour + 1, sb.hour,
                     num(mw), upd.strftime("%Y-%m-%dT%H:%M:%S"), gmt(upd), "OASIS", "V", gmt(sa), gmt(sb)])
    write(stem, stem + ".csv", header, rows)


def pub_bids(rng):
    day = date(2026, 7, 20)
    folder = "20260720_20260720_PUB_DAM_GRP_N_N_v3_csv"
    header = ["STARTTIME", "STOPTIME", "STARTTIME_GMT", "STOPTIME_GMT", "STARTDATE", "MARKET_RUN_ID", "RESOURCE_TYPE",
              "SCHEDULINGCOORDINATOR_SEQ", "RESOURCEBID_SEQ", "TIMEINTERVALSTART", "TIMEINTERVALEND",
              "TIMEINTERVALSTART_GMT", "TIMEINTERVALEND_GMT", "PRODUCTBID_DESC", "PRODUCTBID_MRID",
              "MARKETPRODUCT_DESC", "MARKETPRODUCTTYPE", "SELFSCHEDMW", "SCH_BID_TIMEINTERVALSTART",
              "SCH_BID_TIMEINTERVALSTOP", "SCH_BID_TIMEINTERVALSTART_GMT", "SCH_BID_TIMEINTERVALSTOP_GMT",
              "SCH_BID_XAXISDATA", "SCH_BID_Y1AXISDATA", "SCH_BID_Y2AXISDATA", "SCH_BID_CURVETYPE",
              "MINEOHSTATEOFCHARGE", "MAXEOHSTATEOFCHARGE"]
    d0 = datetime(day.year, day.month, day.day, tzinfo=PT)
    loc = lambda t: t.astimezone(PT).strftime("%Y-%m-%dT%H:%M:%S")  # noqa: E731
    rows = []
    sd = f"{day.isoformat()} 00:00:00.0"
    for sc, res, rtype in (("900001", "800001", "GENERATOR"), ("900002", "800002", "INTERTIE")):
        for h in (13, 14, 15):
            a = d0 + timedelta(hours=h)
            b = a + timedelta(hours=1)
            # a self-schedule row
            rows.append([loc(d0), loc(d0 + timedelta(days=1)), gmt(d0), gmt(d0 + timedelta(days=1)), sd, "DAM", rtype,
                         sc, res, loc(a), loc(b), gmt(a), gmt(b), "", "", "", "EN",
                         num(round(rng.uniform(0, 5), 2)), "", "", "", "", "", "", "", "", "", ""])
            # a three-point energy curve, listed out of MW order
            for x in (120.0, 40.0, 80.0):
                rows.append([loc(a), loc(b), gmt(a), gmt(b), sd, "DAM", rtype, sc, res, "", "", "", "", "", "", "",
                             "EN", "", loc(a), loc(b), gmt(a), gmt(b), num(x), num(round(x / 4 + rng.uniform(0, 3), 2)),
                             "", "BIDPRICE", "", ""])
    write(folder, "20260720_20260720_PUB_BID_DAM_v3.csv", header, rows)


def apnodes(rng):
    stem = "20261101_20261101_ATL_APNODE_N_20261101_06_18_56_v1"
    header = ["APNODE_ID", "APNODE_TYPE", "CRR_SOURCE_SINK", "DESCRIPTION", "COMMENTS", "CB_NODE_FLAG", "MAX_CB_MW",
              "MAX_CB_MW_EFF_START_DT", "MAX_CB_MW_EFF_END_DT", "MAX_CB_MW_EFF_START_DT_GMT",
              "MAX_CB_MW_EFF_END_DT_GMT", "EFF_START_DT_GMT", "EFF_END_DT_GMT", "EFF_START_DT", "EFF_END_DT"]
    entries = [(HUB, "TH", (2010, 1, 1)), ("DLAP_SYN-APND", "DPZ", (2010, 1, 1)),
               ("ELAP_SYN-APND", "DEPZ", (2026, 6, 1)), ("SLAP_SYN1-APND", "SPZ", (2016, 1, 1)),
               ("ALDER_2_AG1X2-APND", "AG", (2015, 1, 1)), ("FRU_SYN-APND", "FRPZ", (2023, 1, 1)),
               ("DGAP_SYN-APND", "DASP", (2021, 1, 1))]
    end = datetime(2030, 12, 31, 23, 59, 59, tzinfo=PT)
    rows = []
    for nid, typ, a in entries:
        sa = datetime(*a, tzinfo=PT)
        cb = "Y" if typ in ("TH", "DPZ") else "N"
        rows.append([nid, typ, "", nid[:-5], "", cb, "", "", "", "", "", gmt(sa), gmt(end),
                     sa.strftime("%Y-%m-%dT%H:%M:%S"), end.strftime("%Y-%m-%dT%H:%M:%S")])
    write(stem, stem + ".csv", header, rows)


# ---- error files ---------------------------------------------------------------------------------------------------
ERROR_XML = """<?xml version="1.0" encoding="UTF-8"?>
<m:OASISReport xmlns:m="http://www.caiso.com/soa/OASISReport_v1.xsd">
<m:MessageHeader>
\t<m:TimeDate>{when}</m:TimeDate>
\t<m:Source>OASIS</m:Source>
\t<m:Version>v20131201</m:Version>
</m:MessageHeader>
<m:MessagePayload>
<m:RTO>
<m:name>CAISO</m:name>
<m:ERROR>
<m:ERR_CODE>{code}</m:ERR_CODE>
<m:ERR_DESC>{desc}</m:ERR_DESC>
</m:ERROR>

</m:RTO>
</m:MessagePayload>
</m:OASISReport>
"""


def errors():
    stem = "20140115_20140115_PRC_LMP_DAM_20261101_10_00_00_v1"
    (OUT / stem).mkdir(parents=True, exist_ok=True)
    (OUT / stem / f"{stem}.xml").write_text(ERROR_XML.format(when="2026-11-01T18:00:00.000Z", code=1000,
                                                             desc="No data returned for the specified selection"))
    stem = "20261001_20261001_PUB_BID_DAM_20261101_10_00_05_v1"
    (OUT / stem).mkdir(parents=True, exist_ok=True)
    (OUT / stem / "INVALID_REQUEST.xml").write_text(ERROR_XML.format(
        when="2026-11-01T18:00:05.000Z", code=1001, desc="Invalid Parameters of the given report name"))


def main(out: Path = OUT) -> None:
    global OUT
    OUT = out
    if OUT.exists():
        shutil.rmtree(OUT)
    rng = random.Random(20261108)
    dam_group(rng)
    dam_single(rng, date(2026, 3, 8), "20260307_13_31_02")
    dam_single(rng, date(2026, 10, 1), "20260930_13_34_10")
    rt_single(rng, "PRC_RTPD_LMP", "RTPD", date(2026, 11, 1), "20261102_01_10_00", 900, "PRC", [HUB])
    rt_single(rng, "PRC_INTVL_LMP", "RTM", date(2026, 3, 8), "20260309_01_05_00", 300, "VALUE", [HUB])
    cap_prices(rng)
    nomogram(rng)
    as_prices(rng)
    load_forecast(rng)
    eim_transfer(rng)
    outages(rng)
    pub_bids(rng)
    apnodes(rng)
    errors()
    (OUT / "SYNTHETIC").write_text(SYNTHETIC)


SYNTHETIC = ("Invented OASIS files written by tests/fixtures/make_oasis.py: CAISO's file layouts filled with invented values. "
             "None of them is a real OASIS download.\n")


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else OUT)
