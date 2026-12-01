"""Writes the synthetic SPP fixtures in `tests/fixtures/spp/`: SPP's exact file names, header lines and column
order, with **invented** locations, codes and values (round or made-up numbers, `SYN*` names). The only real names are
public ones SPP's own reports use: the balancing areas, the West DC ties, the three trading hubs and the tie-flow and
interface column names. No row of a real market file is copied; regenerate with

    uv run python tests/fixtures/make_spp_fixtures.py

The values are chosen so the files pass every check (LMP = MEC + MLC + MCC to four decimals; local stamps are the
CPT time of the GMT stamps), and the DST days (2026-03-08, 23 hours; 2026-11-01, 25 hours) are complete.
"""
from __future__ import annotations

import csv
import io
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from chatlmp_markets.data import SYNTHETIC_FILE

OUT = Path(__file__).resolve().parent / "spp"
CPT = ZoneInfo("America/Chicago")
UTC = timezone.utc


def ends(day: date, seconds: int) -> list[datetime]:
    start = datetime(day.year, day.month, day.day, tzinfo=CPT).astimezone(UTC)
    nxt = day + timedelta(days=1)
    stop = datetime(nxt.year, nxt.month, nxt.day, tzinfo=CPT).astimezone(UTC)
    out, t = [], start + timedelta(seconds=seconds)
    while t <= stop:
        out.append(t)
        t += timedelta(seconds=seconds)
    return out


def us(t: datetime, local: bool = False) -> str:
    t = t.astimezone(CPT) if local else t
    return t.strftime("%m/%d/%Y %H:%M:%S")


def iso(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def write(name: str, header: list[str] | str, rows: list[list], quote: bool = False, trailing: bool = False,
          title: str | None = None) -> None:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n", quoting=csv.QUOTE_ALL if quote else csv.QUOTE_MINIMAL)
    if title:
        buf.write(title + "\r\n")
    if isinstance(header, str):
        buf.write(header + "\r\n")
    else:
        w.writerow(header + ([""] if trailing else []))
    for r in rows:
        w.writerow([("" if v is None else v) for v in r] + ([""] if trailing else []))
    (OUT / name).write_text(buf.getvalue(), encoding="utf-8")


def f4(x: float) -> str:
    return f"{x:.4f}"


def lmp_cells(i: int, j: int, west: bool) -> tuple[str, str, str, str]:
    """Invented prices on the 0.0001 grid: (LMP, MLC, MCC, MEC) with LMP = MEC + MLC + MCC exactly."""
    mec = 2000 + 37 * (j % 24) + (900 if west else 0)
    mlc = (i * 13 - 20) * (1 if j % 2 else -1)
    mcc = (i * 7) % 11 - 5
    lmp = mec + mlc + mcc
    return tuple(f4(v / 100) for v in (lmp, mlc, mcc, mec))


SLS = [("SYN_EAST_A", "SYNPN_A", "SPP"), ("SYN_EAST_B", "SYNPN_B", "SPP"), ("SYN_WEST_C", "SYNPN_C", "SWPW")]
BUSES = [("SYNBUS_1", "SPP"), ("SYNBUS_2", "SWPW")]


def da_lmp_sl(day: date) -> None:
    rows = []
    for j, t in enumerate(ends(day, 3600)):
        for i, (sl, pn, baa) in enumerate(SLS):
            lmp, mlc, mcc, mec = lmp_cells(i, j, baa == "SWPW")
            rows.append([us(t, True), us(t), baa, sl, pn, lmp, mlc, mcc, mec])
    write(f"DA-LMP-SL-{day:%Y%m%d}0100.csv",
          ["Interval", "GMTIntervalEnd", "BAA", "Settlement Location", "Pnode", "LMP", "MLC", "MCC", "MEC"], rows)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for old in OUT.iterdir():
        old.unlink()
    (OUT / SYNTHETIC_FILE).write_text("SPP-format fixtures from tests/fixtures/make_spp_fixtures.py: every value is invented "
                                      "(names are invented, or public ones from SPP's own reports)\n", encoding="utf-8")
    d = date(2026, 11, 7)
    for day in (d, date(2026, 11, 1), date(2026, 3, 8)):
        da_lmp_sl(day)

    rows = []
    for j, t in enumerate(ends(d, 3600)):
        for i, (b, baa) in enumerate(BUSES):
            lmp, mlc, mcc, mec = lmp_cells(i, j, baa == "SWPW")
            rows.append([us(t, True), us(t), baa, b, lmp, mlc, mcc, mec])
    write("DA-LMP-B-202611070100.csv", ["Interval", "GMTIntervalEnd", "BAA", "Pnode", "LMP", "MLC", "MCC", "MEC"],
          rows)

    for day in (d, date(2026, 11, 1)):
        rows = []
        for j, t in enumerate(ends(day, 300)):
            for i, (sl, pn, baa) in enumerate(SLS[1:], 1):
                lmp, mlc, mcc, mec = lmp_cells(i, j, baa == "SWPW")
                rows.append([us(t, True), us(t), sl, pn, lmp, mlc, mcc, mec, baa])
        write(f"RTBM-LMP-DAILY-SL-{day:%Y%m%d}.csv",
              ["Interval", "GMTIntervalEnd", "Settlement Location", "Pnode", "LMP", "MLC", "MCC", "MEC", "BAA"], rows)
    # one interval file (a preliminary version) for 2026-11-07 22:10 CPT, with a price the daily file later revises
    t = datetime(2026, 11, 8, 4, 10, tzinfo=UTC)
    rows = [[us(t, True), us(t), "SYN_EAST_B", "SYNPN_B", "99.0000", "1.0000", "0.0000", "98.0000", "SPP"]]
    write("RTBM-LMP-SL-202611072210.csv",
          ["Interval", "GMTIntervalEnd", "Settlement Location", "Pnode", "LMP", "MLC", "MCC", "MEC", "BAA"], rows)

    rows = []
    for j, t in enumerate(ends(d, 300)):
        lmp, mlc, mcc, mec = lmp_cells(0, j, False)
        rows.append([us(t, True), us(t), "SYNBUS_1", lmp, mlc, mcc, mec, "SPP"])
    write("RTBM-LMP-DAILY-BUS-20261107.csv", ["Interval", "GMTIntervalEnd", "Pnode", "LMP", "MLC", "MCC", "MEC", "BAA"],
          rows)

    # reserves
    rows = []
    for j, t in enumerate(ends(d, 3600)):
        for z in ("1", "21", "SPP", "SWPW"):  # a row per Reserve Zone, then a row per balancing area
            rows.append([us(t, True), us(t), z, f4(4 + j / 10), f4(0.5), f4(2 + j / 20), f4(0.25), "0.0000", "0.0000",
                         f4(0.1 if z in ("1", "SPP") else 0)])
    write("DA-MCP-202611070100.csv", ["Interval", "GMTIntervalEnd", "Reserve Zone", "RegUP", "RegDN", "Spin", "Supp",
                                      "RampUP", "RampDN", "UncUP"], rows)
    rows = []
    for j, t in enumerate(ends(d, 300)):
        for z, baa in (("1", "SPP"), ("21", "SWPW"), ("SPP", "SPP"), ("SWPW", "SWPW")):
            rows.append([us(t, True), us(t), z, f4(3 + (j % 12) / 4), f4(0.4), "0.0000", "0.0000", "0.0000",
                         "0.0000", f4(1.5), "0.0000", "0.0000", baa])
    write("RTBM-MCP-DAILY-20261107.csv", ["Interval", "GMTIntervalEnd", "Reserve Zone", "RegUPService",
                                          "RegDNService", "RegUpMile", " RegDNMile", "RampUP", "RampDN", "Spin", "Supp",
                                          "UncUP", "BAA"], rows)
    rows = []
    for j, t in enumerate(ends(d, 300)):
        for z in ("1", "SPP"):  # the area's row sums its zones; this fixture has one zone in the area
            rows.append([us(t, True), us(t), z, f4(50 + j % 7), f4(20), f4(10), f4(5), "0.0000", "0.0000", f4(80),
                         f4(120), "SPP"])
    write("RTBM-OR-DAILY-20261107.csv", ["Interval", "GMTIntervalEnd", "Reserve Zone", "RegUP_Clr", "RegDN_Clr",
                                         "RampUP_Clr", "RampDN_Clr", "UncUP_Clr", "STSUncUP_Clr", "Spin_Clr",
                                         "Supp_Clr", "BAA"], rows)

    # constraints
    hrs = ends(d, 3600)
    rows = [[us(hrs[k], True), us(hrs[k]), "SYNLINE_A_B@SYNSTN<1001>", "MA", "", "BINDING", f4(3.5 + k),
             "LN SYNSTN_A - SYNSTN_B", "SYN:CONTA CONTB:115:1:1", "1001", "E"] for k in (0, 1, 7)]
    rows.append([us(hrs[7], True), us(hrs[7]), "SYNFLOWGATE1", "FG", "9001", "BINDING", "-1500.0000",
                 "LN SYNSTN_C - SYNSTN_D", "SYN:CONTC CONTD:345:1:1", "2002", "E"])
    write("DA-BC-202611070100.csv", ["Interval", "GMTIntervalEnd", "Constraint Name", "Constraint Type", "NERCID",
                                     "State", "Shadow Price", "Monitored Facility", "Contingent Facility",
                                     " Contingency Name", "Interconnect"], rows)
    fives = ends(d, 300)
    rows = [[us(fives[k], True), us(fives[k]), "SYNFLOWGATE1", "FG", "9001", "CME", "BINDING", f4(-12.25),
             "LN SYNSTN_C - SYNSTN_D", "SYN:CONTC CONTD:345:1:1", "400", "380.5", "390.25", "E"] for k in (10, 11, 12)]
    rows.append([us(fives[11], True), us(fives[11]), "SYNMCE2", "MCE", "", "", "ACTIVATED", "0.0000",
                 "PS SYNSTN_E", "", "100", "95", "98", "W"])
    write("RTBM-DAILY-BC-20261107.csv", ["Interval", "GMTIntervalEnd", "Constraint Name", "Constraint Type", "NERCID",
                                         "TLR Level", "State", "Shadow Price", "Monitored Facility",
                                         "Contingent Facility", "Source Limit", "Real Time Effective Limit",
                                         "Initial Effective Limit", "Interconnect"], rows)
    d0 = date(2026, 3, 30)
    f0 = ends(d0, 300)
    rows = [[us(f0[k], True), us(f0[k]), "SYNFLOWGATE1", "FG", "9001", "CME", "ACTIVATED", "0.0000",
             "LN SYNSTN_C - SYNSTN_D", "SYN:CONTC CONTD:345:1:", "200.000", "190.000", "195.00"] for k in (0, 1)]
    write("RTBM-EFFLIMIT-20260330.csv", ["Interval", "GMTIntervalEnd", "Constraint Name", "Constraint Type", "NERCID",
                                         "TLR Level", "State", "Shadow Price", "Monitored Facility",
                                         "Contingent Facility", " Source Limit", " Realtime Effective Limit",
                                         " Initial Effective Limit"], rows)

    # masked offers (codes invented)
    od = date(2026, 8, 9)
    oh = ends(od, 3600)
    head = ["CPTHourEnd", "GMTHourEnd", "RCode"] + [c for i in range(1, 11) for c in (f"MW{i}", f"Price{i}")]
    rows = []
    for k in (0, 1):
        rows.append([us(oh[k], True), us(oh[k]), "1_SYN0A1", "1.700", "12.46", "2.000", "12.47"] + [""] * 16 + ["0"])
        rows.append([us(oh[k], True), us(oh[k]), "0_SYN0B2", "5.000", "-22.00"] + [""] * 18 + ["1"])
        rows.append([us(oh[k], True), us(oh[k]), "0_SYN0B2", "3.000", "40.00"] + [""] * 18 + ["1"])
    write("DA-ENERGY-OFFERS-202608090100.csv", head + ["Use_Bid_Slope"], rows)
    o5 = ends(od, 300)
    rows = [[us(o5[k], True), us(o5[k]), "1_SYN0A1", "0.100", "-9.54", "161.000", "-9.54"] + [""] * 16
            for k in (0, 1)]
    write("RTBM-ENERGY-OFFERS-202608090005.csv", ["CPTINTVEND", "GMTINTVEND"] + head[2:], rows)
    for name in ("DA-OR-OFFERS-202608090100.csv", "RTBM-OR-OFFERS-202608090100.csv"):
        rows = [[us(oh[0], True), us(oh[0]), "SYN0C3", "", ""], [us(oh[0], True), us(oh[0]), "SYN0D4", "SPIN", "3.25"],
                [us(oh[1], True), us(oh[1]), "SYN0D4", "SUPP", "1.10"]]
        write(name, ["CPTHourEnd", "GMTHourEnd", "RCode", "ASProduct", "Price"], rows)

    # market clearing
    mc = ["Interval", "GMTIntervalEnd", "BAA", "Generation", "Cleared DR", "Cleared Demand Bid",
          "Cleared Fixed Demand Bid", "Cleared Virtual Bid", "Cleared Virtual Offer", "Total Demand", "NSI", "SMP",
          "Min LMP", "Max LMP", "RegUP", "RegDN", "RampUP", "RampDN", "UncUP", "Spin", "Supp", "Capacity Available",
          "Fixed Obligation", "Net Capacity", "Curtailed Fixed Demand Bid"]

    def mc_rows(times):
        out = []
        for j, t in enumerate(times):
            for baa, base in (("SPP", 20000.0), ("SWPW", 2000.0)):
                out.append([us(t, True), us(t), baa, f"{base + j:.3f}", "10.000", "5.000", f"{base - 100:.3f}",
                            "300.000", "280.000", f"{base + 50:.1f}", "120.5", f4(20 + j / 100), f4(15), f4(40),
                            "200", "150", "0", "0", "0", "300", "400", f"{base * 1.2:.3f}", "0", "0", "0"])
        return out
    write("DA-MC-202611070100.csv", mc, mc_rows(ends(d, 3600)))
    write("RTBM-MC-DAILY-20261107.csv", mc, mc_rows(ends(d, 300)))

    # scarcity demand curves
    rows = []
    for t in ends(d, 3600):
        for baa, s in (("SPP", 1.0), ("SWPW", 0.1)):
            # invented breakpoints; the prices are the Protocols' rule (0.25, 0.5 and 1.0 times the $1,100 base)
            rows.append([us(t, True), us(t), baa, f"{80 * s:.6f}", "275.00", f"{160 * s:.6f}", "550.00",
                         f"{1200 * s:.6f}", "1100.00"])
    write("SCARCITY-DEMAND-OR-20261107.csv", "LocalOperatingHourEnd, GMTOperatingHourEnd,BAA,BreakPointMW1,Price1,"
          "BreakPointMW2,Price2,BreakPointMW3,Price3", rows)
    reg = ("LocalOperatingHourEnd, GMTOperatingHourEnd,BAA,RequirementMW,Factor1,BreakPointMW1,Price1,Factor2, "
           "BreakPointMW2,Price2,Factor3,BreakPointMW3,Price3,Factor4,BreakPointMW4,Price4,Factor5,BreakPointMW5,Price5,"
           " Factor6,BreakPointMW6,Price6")
    for prod in ("REGUP", "REGDN"):
        rows = []
        for t in ends(d, 3600):
            for baa, rq in (("SPP", 300.0), ("SWPW", 30.0)):
                pts = []
                for k, (fac, pr) in enumerate(((0.3, 160), (0.5, 320), (0.7, 480), (0.8, 600), (0.9, 700),
                                              (1.0, 800))):
                    pts += [f"{fac:.2f}", f"{rq * fac:.6f}", f"{pr:.2f}"]
                rows.append([us(t, True), us(t), baa, f"{rq:.6f}"] + pts)
        write(f"SCARCITY-DEMAND-{prod}-20261107.csv", reg, rows)
    unc = ("LocalOperatingHourEnd, GMTOperatingHourEnd,BAA,RequirementMW,Factor1,BreakPointMW1,Price1,Factor2, "
           "BreakPointMW2,Price2,Factor3,BreakPointMW3,Price3,Factor4,BreakPointMW4,Price4,Factor5,BreakPointMW5,Price5")
    rows = []
    for t in ends(d, 3600):
        for baa, rq in (("SPP", 500), ("SWPW", 90)):
            rows.append([us(t, True), us(t), baa, str(rq)] + [x for k in range(5) for x in
                                                              ("0" if k < 4 else "1", f"{rq * (k + 1) / 20:.2f}",
                                                               str(10 + 30 * k))])
    write("SCARCITY-DEMAND-UNCUP-20261107.csv", unc, rows)
    s0, s1 = us(ends(d, 3600)[0] - timedelta(hours=1)), us(ends(d, 3600)[-1])
    rows = [[s0, s1, prod, "1", f"{mw:.4f}", f"{pr:.2f}", baa] for prod in ("RAMPDN", "RAMPUP")
            for baa in ("SPP", "SWPW") for mw, pr in ((20.5, 7.0), (41.0, 14.0))]
    write("SCARCITY-DEMAND-RAMPUP-RAMPDN-20261107.csv", ["Effective Time", "Termination Time", "Product",
                                                          "Period Number", "Breakpoint MW", "Price", "BAA"], rows)

    # forecasts
    t0 = datetime(2026, 11, 8, 4, 0, tzinfo=UTC)
    rows = [[us(t0 + timedelta(hours=k), True), us(t0 + timedelta(hours=k)), str(30000 + k), "" if k else "29950", baa]
            for k in range(3) for baa in ("SPP",)]
    rows += [[us(t0 + timedelta(hours=k), True), us(t0 + timedelta(hours=k)), str(2600 + k), "", "SWPW"]
             for k in range(3)]
    rows.append([us(t0 + timedelta(hours=3), True), us(t0 + timedelta(hours=3)), "", "", ""])  # a placeholder
    write("OP-MTLF-202611072200.csv", ["Interval", "GMTIntervalEnd", "MTLF", "Averaged Actual", "BAA"], rows)
    rows = [[us(t0 + timedelta(hours=k), True), us(t0 + timedelta(hours=k)), f"{21000.5 + k:.3f}", "0.000", "SPP"]
            for k in range(3)]
    rows.insert(0, [us(t0 + timedelta(hours=5), True), us(t0 + timedelta(hours=5)), "", "", ""])
    write("OP-MTRF-202611072200.csv", ["Interval", "GMTIntervalEnd", "Wind Forecast MW", "Solar Forecast MW", "BAA"],
          rows)
    rows = [[us(t0 + timedelta(hours=k), True), us(t0 + timedelta(hours=k)), "SPP" if z != "21" else "SWPW", z,
             f"{1000 + k:.3f}", "", "0.000", ""] for k in range(2) for z in ("1", "21")]
    rows.append([us(t0 + timedelta(hours=9), True), us(t0 + timedelta(hours=9)), "", "1", "", "", "", ""])
    write("RF_RESERVE_ZONE-202611072200.csv", "IntervalEnd, GMTIntervalEnd, BAA, ReserveZone, WindForecastMW, "
          "WindActualMW, SolarForecastMW, SolarActualMW", rows)
    t5 = datetime(2026, 11, 8, 3, 35, tzinfo=UTC)
    rows = [[us(t5 + timedelta(minutes=5 * k), True), us(t5 + timedelta(minutes=5 * k)), str(2900 + k),
             str(2800 + k) if k < 2 else "", baa] for k in range(3) for baa in ("SWPW", "SPP")]
    write("OP-STLF-202611072150.csv", ["Interval", "GMTInterval", "STLF", "Actual", "BAA"], rows)
    rows = [[us(t5 + timedelta(minutes=5 * k), True), us(t5 + timedelta(minutes=5 * k)), f"{11100.5:.3f}", "",
             "0.000", "", "SPP"] for k in range(3)]
    write("OP-STRF-202611072150.csv", ["Interval", "GMTInterval", "Wind Forecast MW", "Actual Wind MW",
                                       "Solar Forecast MW", "Actual Solar MW", "BAA"], rows)
    rows = [[us(t), "SPP", z, "CF", f"{600 + j * 3 + (50 if z == 'SYNZ2' else 0):.3f}"]
            for j, t in enumerate(ends(d, 3600)) for z in ("SYNZ1", "SYNZ2")]
    write("DAILY_HOURLY_LOAD-20261107.csv", ["Market Hour", "Balancing Area Name", "Control Zone Name",
                                             "Forecast Area Type", "Load MW"], rows)

    # generation mix
    g0 = datetime(2026, 11, 7, 6, 5, tzinfo=UTC)
    rows = [[iso(g0 + timedelta(minutes=5 * k)), "10000.000", "50.000", "10.000", "3000.000", "2000.000", "", "",
             f"{1500.000 + k:.3f}"] for k in range(4)]  # round, invented megawatts
    write("GenMix365.csv", ["GMTTime", "Coal", "Diesel Fuel Oil", "Hydro", "Natural Gas", "Nuclear", "Solar",
                            "Waste Disposal Services", "Wind"], rows)
    fuels = ["Coal", "Diesel Fuel Oil", "Hydro", "Natural Gas", "Nuclear", "Solar", "Waste Disposal Services", "Wind",
             "Waste Heat", "Energy Storage", "Other"]
    rows = [[iso(g0 + timedelta(minutes=5 * k)), "SWPW"] + [x for i, _ in enumerate(fuels) for x in
                                                             (f"{100 + i:.1f}", f"{i:.1f}")] + [f"{2500 + k:.1f}"]
            for k in range(3)]
    write("GenMix365_SWPW.csv", ["GMT MKT Interval", "BAA"] + [f"{f} {s}" for f in fuels for s in ("Market", "Self")]
          + ["Load"], rows)

    # interchange
    ifaces = ["SPP_NSI", "SPP_NAI", "AECI", "SYN_TIE_X", "SYN_TIE_Y"]
    tf = datetime(2025, 8, 31, 5, 0, tzinfo=UTC)
    rows = [[iso(tf + timedelta(minutes=k))] + [f"{(n + 1) * 10.5 - k:.2f}" for n in range(len(ifaces))]
            for k in range(5)]
    write("TieFlows_Sep2025.csv", ["GMTTIME"] + ifaces, rows)
    # two rows per tie and interval, one per direction: an EW row's MW is >= 0, a WE row's <= 0
    rows = [[tie, us(t), f"{mw + j:.3f}", f"{sp:.4f}", "EW"] if d_ == "EW" else
            [tie, us(t), f"{-3.5 if (tie, j) == ('MILES_CITY', 0) else 0:.3f}", f"{-1.0 if (tie, j) == ('MILES_CITY', 0) else 0:.4f}", "WE"]
            for j, t in enumerate(ends(d, 3600)) for tie, mw, sp in (("MILES_CITY", 0.0, 0.0), ("STEGALL", 100.0, -2.0))
            for d_ in ("EW", "WE")]
    write("DA-DC-TIEFLOW-20261107.csv", ["DC TIE NAME", "HOUR END", "MW", "SHADOW PRICE", "DIRECTION"], rows)
    rd = date(2026, 11, 6)
    rows = [[tie, us(t), f"{ew:.3f}" if dr == "EW" else f"{-we:.3f}", f"{sp if (ew if dr == 'EW' else we) else 0:.4f}", dr]
            for t in ends(rd, 300) for tie, ew, we, sp in (("MILES_CITY", 18.0, 0.0, 3.0), ("STEGALL", 0.0, 107.0, -0.8))
            for dr in ("EW", "WE")]
    write("RT-DC-TIEFLOW-20261106.csv", ["DC TIE NAME", "INTERVAL END", "MW", "SHADOW PRICE", "DIRECTION"], rows)

    # commitments (quoted, trailing comma)
    rows = [["SYNZ1", "20.000", "10/19/2026 05:00", "Constraint Management"],
            ["SYNZ1", "20.000", "10/19/2026 05:30", "System-Wide Capacity"],
            ["SYNZ2", "150.000", "11/01/2026 01:30", "Constraint Management"],
            ["SYNZ2", "150.000", "11/01/2026 01:30", "Constraint Management"]]
    write("OPERATOR-INITIATED-COMMITMENTS-20261102.csv", ["Location", "Size", "Start Time", "Commitment Reason"], rows,
          quote=True, trailing=True)

    # flowgates and transfer capability
    fg = ["IDC", "Flowgate", "Owner", "Type", "Number of Elements", "M2M Monitoring RTO", "ElementType", "From Area",
          "From_Name", "To Area", "To_Name", "Voltage", "IROLLimit", "Spring Normal", "Spring Emergency",
          "Summer Normal", "Summer Emergency", "Fall Normal", "Fall Emergency", "Winter Normal", "Winter Emergency",
          "FGType", "Element", "TRM", "IDC_From_Name", "IDC_From_Number", "IDC_ToName1", "IDC_To_Number1",
          "IDC_To_Name2", "IDC_To_Number2", "IDC_CKT_ID", "EMS NETMOM Key", "Interconnect"]
    rows = [["9001", "SYNFLOWGATE1", "SYNOWN", "PTDF", "2", "SWPP", "LN", "SYNA", "SYNSTN_C", "SYNA", "SYNSTN_D",
             "345", "", "400", "450", "380", "430", "400", "450", "420", "470", "OTDF", "Monitored", "10",
             "SYNC", "500001", "SYND", "500002", "", "", "1", "SYN.KEY.1", "E"],
            ["9001", "SYNFLOWGATE1", "SYNOWN", "PTDF", "2", "SWPP", "LN", "SYNA", "SYNSTN_E", "SYNA", "SYNSTN_F",
             "345", "", "400", "450", "380", "430", "400", "450", "420", "470", "OTDF", "Contingent", "10",
             "SYNE", "500003", "SYNF", "500004", "", "", "1", "SYN.KEY.2", "E"]]
    write("Flowgates.csv", fg, rows, quote=True, trailing=True)
    write("Temp_Flowgate.csv", fg, rows[:1], quote=True, trailing=True)
    write("M2M-Current-Flowgate-List-20261107.csv", "NERCID, Constraint Name, Monitoring RTO, NON Monitoring RTO",
          [["9001", "SYNFLOWGATE1", "SWPP", "MISO"], ["9002", "SYNFLOWGATE2", "MISO", "SWPP"]])
    write("TTC_Updates.csv", ["Path", "Status", "Required Outages", "Present Outage Ranges", "Overlap Range", "TTC",
                              "SWPW STFC", "Other Party STFC"],
          [["SYN PATH 1", "Active - Base case", "Base case", "Base case", "", "500", "450", "50"],
           [], ["Upcoming TTC Updates"],
           ["Path", "Status", "Required Outages", "Present Outage Ranges", "Effective Window", "TTC", "SWPW STFC",
            "Other Party STFC"],
           ["SYN PATH 1", "Active - Future", "SYN line OOS", "SYN line OOS [MRID X | OOS | 2030-01-02]",
            "2030-01-02 - 2030-01-04", "480", "430", "50"]],
          title="Active TTC Values")

    # modeling reports
    rows = [["01/01/2017 06:00:00", "12/31/2999 06:00:00", "SYNHUB", "HUB", "Not an Asset", "SYNHUB_H", "SYNPN_A",
             "SYNEN_A", "SYNA", "1"],
            ["01/01/2017 06:00:00", "06/01/2026 05:00:00", "SYN_EAST_B", "GEN", "Generator", "SYNPN_B", "SYNPN_B",
             "SYNEN_B", "SYNA", "2"],
            ["06/01/2026 05:00:00", "12/31/2999 06:00:00", "SYN_EAST_B", "GEN", "Generator", "SYNPN_B", "SYNPN_B",
             "SYNEN_B", "SYNA", "3"],
            ["04/01/2026 05:00:00", "12/31/2999 06:00:00", "SYN_WEST_C", "LOAD", "Load", "SYNPN_C", "SYNPN_C",
             "SYNEN_C", "SYNW", "21"]]
    write("SL_to_Pnode_to_Zone_with_Area.csv", ["EFFECTIVEDATE", "TERMINATIONDATE", "SETLOCNAME", "SETLOCTYPE",
                                                "ASSET_TYPE", "PARENTPNODE", "CHILDPNODE", "ENODE", "NODE_AREA",
                                                "RESZONE"], rows)
    wh = ["Settlement Location Name", "Parent PNode", "Child PNode", "Weighting Factor", "Settlement Location Type",
          "BAA"]
    write("Hub_Definitions.csv", wh, [["SYNHUB", "SYNHUB_H", "SYNPN_A", "1", "HUB", "SPP"],
                                      ["SYNHUB", "SYNHUB_H", "SYNPN_B", "1", "HUB", "SPP"]])
    write("Interface_Definitions.csv", wh, [["SYNIFACE", "SYNIF", "SYNPN_A", "0.25", "INT", "SPP"],
                                            ["SYNIFACE", "SYNIF", "SYNPN_B", "0.75", "INT", "SPP"]])

    # outage margin (CPT hour ending, no GMT column)
    for area, scale in (("SPP", 10), ("SWPW", 1)):
        rows = [["11/07/2026", f"11/07/2026 {h:02d}:00:00", str(200 * scale + h)] for h in (22, 23)]
        write(f"AvailableOutageMaintenanceMargin_{area}.csv", "MKTDAY, MKTHOUR, Additional MWs of Available Maintenance",
              rows)


if __name__ == "__main__":
    main()
