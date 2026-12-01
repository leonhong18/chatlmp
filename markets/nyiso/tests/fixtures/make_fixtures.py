"""Write the synthetic NYISO fixtures in `tests/fixtures/nyiso/`: NYISO's file layouts (names, header lines, quoting,
time formats, the repeated and skipped hours), kept as format facts the readers need to read a user's own downloads,
with invented values, stamps, PTIDs (seven digits, a range NYISO's lists do not use) and invented generator, bidder,
equipment and constraint names. No value comes from a NYISO file, and the days are not those of any NYISO file this
package was checked against. Only the zone names and the reference row's name are NYISO's (they are the identifiers
the market definition matches on, `src/chatlmp_nyiso/params/`).

    uv run python tests/fixtures/make_fixtures.py      # rewrites every file; the tests compare against them

The zipped fixtures are not committed: `write_zips` builds them from invented text, and `tests/conftest.py` calls it
at test time.

The values are consistent where the adapters check them: LBMP = reference + losses - posted congestion, rounded to
the cent, at every row; the zonal file's reference price is the generator file's reference row.
"""
from __future__ import annotations

import io
import math
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

OUT = Path(__file__).resolve().parent / "nyiso"
NY = ZoneInfo("America/New_York")
UTC = timezone.utc
ZONES = [("CAPITL", 1990606), ("N.Y.C.", 1990610), ("WEST", 1990601), ("PJM", 1990624)]  # invented PTIDs
REF = ("NYISO_LBMP_REFERENCE", 1990600)  # NYISO's posted name for the reference row; an invented PTID
GENS = [("SYNTH STATION_GT_1", 1900101), ("SYNTH RIVER_HY_2", 1900102), ("SYNTH HARBOR_ST_3", 1900103)]
NORMAL, FALL, SPRING = date(2026, 11, 5), date(2026, 11, 1), date(2026, 3, 8)
CAM = [(15, 17, 21), (18, 41, 37)]  # invented extra RTD-CAM interval ends on the normal day (local)


def day_start(d: date) -> datetime:
    return datetime(d.year, d.month, d.day, tzinfo=NY).astimezone(UTC)


def hours(d: date) -> list[datetime]:
    """UTC starts of the day's hours (23, 24 or 25)."""
    a, b = day_start(d), day_start(d + timedelta(days=1))
    out, t = [], a
    while t < b:
        out.append(t)
        t += timedelta(hours=1)
    return out


def rt_ends(d: date, cam: bool = False) -> list[datetime]:
    a, b = day_start(d), day_start(d + timedelta(days=1))
    out, t = [], a + timedelta(minutes=5)
    while t <= b:
        out.append(t)
        t += timedelta(minutes=5)
    if cam:
        for h, m, s in CAM:
            out.append(datetime(d.year, d.month, d.day, h, m, s, tzinfo=NY).astimezone(UTC))
        out.sort()
    return out


def local(t: datetime) -> datetime:
    return t.astimezone(NY)


def stamp(t: datetime, secs: bool) -> str:
    return local(t).strftime("%m/%d/%Y %H:%M:%S" if secs else "%m/%d/%Y %H:%M")


def tzname(t: datetime) -> str:
    return local(t).tzname()


def lam(t: datetime) -> float:
    h = local(t).hour + local(t).minute / 60
    return round(25 + 9 * math.sin((h - 6) / 24 * 2 * math.pi) + (t.timestamp() % 997) / 997, 2)


def comp(t: datetime, i: int) -> tuple[float, float]:
    """(losses, posted congestion) of location i at t: invented."""
    loss = round(((i * 37 + int(t.timestamp() // 300)) % 23 - 9) / 10, 2)
    cong = round(-((i * 13 + int(t.timestamp() // 3600)) % 5) * 0.55, 2) if i % 2 else 0.0
    return loss, cong


def lbmp_rows(times, locs, offset=0):
    for t in times:
        ref = lam(t)
        for i, (n, p) in enumerate(locs):
            if n == REF[0]:
                yield t, n, p, ref, 0.0, 0.0
                continue
            loss, cong = comp(t, i + offset)
            yield t, n, p, round(ref + loss - cong, 2), loss, cong


def write(name: str, text: str) -> None:
    (OUT / name).write_text(text, encoding="utf-8", newline="")


def bwrite(name: str, data: bytes) -> None:
    (OUT / name).write_bytes(data)


def lines(rows) -> str:
    return "".join(r + "\r\n" for r in rows)


HDR = "Time Stamp,Name,PTID,LBMP ($/MWHr),Marginal Cost Losses ($/MWHr),Marginal Cost Congestion ($/MWHr)"
QHDR = ",".join(f'"{c}"' for c in HDR.split(","))


def dam_zone(d: date) -> str:
    rows = [HDR] + [f"{stamp(t, False)},{n},{p},{x:.2f},{lo:.2f},{c:.2f}"
                    for t, n, p, x, lo, c in lbmp_rows(hours(d), ZONES, 10)]
    return lines(rows)


def dam_gen(d: date) -> str:
    rows = [HDR] + [f"{stamp(t, False)},{n},{p},{x:.2f},{lo:.2f},{c:.2f}"
                    for t, n, p, x, lo, c in lbmp_rows(hours(d), [*GENS[:1], REF, *GENS[1:]])]
    return lines(rows)


def rt(d: date, locs, cam: bool, spring_label_02: bool = False) -> str:
    rows = [QHDR]
    for t, n, p, x, lo, c in lbmp_rows(rt_ends(d, cam), locs, 10 if locs is ZONES else 0):
        s = stamp(t, True)
        if spring_label_02 and local(t).strftime("%H:%M:%S") == "03:00:00" and d == SPRING:
            s = local(t).strftime("%m/%d/%Y") + " 02:00:00"
        rows.append(f'"{s}","{n}",{p},{x:.2f},{lo:.2f},{c:.2f}')
    return lines(rows)


def rt_tw(d: date, locs) -> str:
    return lines([QHDR] + [f'"{stamp(t, False)}","{n}",{p},{x:.2f},{lo:.2f},{c:.2f}'
                           for t, n, p, x, lo, c in lbmp_rows(hours(d), locs)])


def refbus(d: date) -> str:
    return lines([f'"{stamp(t, False)}","{REF[0]}",{REF[1]},{lam(t):.2f},0.00,0.00' for t in hours(d)])


def asp(d: date, rt_: bool) -> str:
    cols = ("Time Stamp,Time Zone,Name,PTID,10 Min Spinning Reserve ($/MWHr),10 Min Non-Synchronous Reserve ($/MWHr),"
            "30 Min Operating Reserve ($/MWHr),NYCA Regulation Capacity ($/MWHr)")
    if rt_:
        cols += ",NYCA Regulation Movement ($/MW)"
    rows = [cols]
    times = rt_ends(d, cam=d == NORMAL) if rt_ else hours(d)
    for t in times:
        for i, (n, p) in enumerate(ZONES[:3]):
            base = round(2 + (i + local(t).hour) % 4 * 1.25, 2)
            r = [stamp(t, rt_), tzname(t), n, str(p), f"{base + 1:.2f}", f"{base + 1:.2f}", f"{base:.2f}", "9.50"]
            if rt_:
                r.append("0.21")
            rows.append(",".join(r))
    return lines(rows)


def constraints(d: date, rt_: bool) -> str:
    rows = ["Time Stamp,Time Zone,Limiting Facility,Facility PTID,Contingency,Constraint Cost($)"]
    if rt_:
        times = [day_start(d) + timedelta(hours=4, minutes=5 * k) for k in range(6)]
        for k, t in enumerate(times):
            rows.append(f"{stamp(t, True)},{tzname(t)},SYNTHA   230 SYNTHB   230 1,1990001,SYN-CTG-1_230,"
                        f"{-(3.5 + k):.2f}")
    else:
        for t in hours(d)[8:12]:
            rows.append(f"{stamp(t, False)},{tzname(t)},SYNTHC   138 SYNTHD   138 1,1990002, BASE CASE,-0.25")
    return lines(rows)


def interface_flows(d: date) -> str:
    rows = ["Timestamp,Interface Name,Point ID,Flow (MWH),Positive Limit (MWH),Negative Limit (MWH)"]
    t = day_start(d)
    while t < day_start(d + timedelta(days=1)):
        for n, p, lim in (("SYNTH EAST", 1990101, "2800"), ("SYNTH SOUTH", 1990102, "9999")):
            rows.append(f"{stamp(t, False)},{n},{p},{1000 + t.minute * 3.17:.2f},{lim},-9999")
        t += timedelta(minutes=5)
    return lines(rows)


def par_flows(d: date) -> str:
    rows = ['"Timestamp","Point ID","Flow (MWH)"']
    t = day_start(d)
    while t < day_start(d + timedelta(days=1)):
        for k, p in enumerate((1990201, 1990202)):
            rows.append(f'"{stamp(t, True)}",{p},{(k + 2) * 12.5 - 30:.1f}')
        t += timedelta(minutes=5)
    return lines(rows)


ISOLF_COLS = ["Capitl", "Centrl", "Dunwod", "Genese", "Hud Vl", "Longil", "Mhk Vl", "Millwd", "N.Y.C.", "North",
              "West", "NYISO"]


def isolf(d: date) -> str:
    rows = ['"Time Stamp",' + ",".join(f'"{c}"' for c in ISOLF_COLS)]
    for k in range(7):
        for t in hours(d + timedelta(days=k)):
            v = [500 + 37 * i + local(t).hour * 11 for i in range(11)]
            rows.append(f'"{stamp(t, False)}",' + ",".join(str(x) for x in v) + f",{sum(v)}")
    return lines(rows)


def zonal_bid_load(d: date) -> str:
    rows = ['"Time Stamp","Time Zone","Name","PTID","Energy Bid Load","Bilateral Load","Price Cap Load",'
            '"Virtual Load","Virtual Supply"']
    for t in hours(d):
        for i, (n, p) in enumerate(ZONES[:3]):
            rows.append(f'"{stamp(t, True)}","{tzname(t)}","{n}",{p},{700 + i * 40},{200 + i},{i * 5},{40 + i},'
                        f'{-(30 + i)}')
    return lines(rows)


def op_commitments(d: date) -> str:
    rows = ["Insert Time, Event Start Time, Event End Time, PTID, Resource Name, Requestor (NYISO or TO), "
            "Commitment Type, Load Zone of Resource, Commitment Reason, ARR, UOL (of committed resource)/USL(MWh)/"
            "POI INJ (MW), MW Committed/LSL(MWh)/POI WDL (MW)"]
    nxt = d + timedelta(days=1)
    for h0, h1 in ((7, 7), (14, 16)):  # invented times, type, zone and reason, in the file's format
        rows.append(f'"{d:%d-%b-%Y} 09:37","{nxt:%d-%b-%Y} {h0:02d}:00","{nxt:%d-%b-%Y} {h1:02d}:59",1900103,'
                    f'SYNTH HARBOR_ST_3,NYISO, SRE,CENTRL,SYNTH reason,-,310.5,220.0')
    return lines(rows)


def out_sched(d: date) -> str:
    rows = ["Timestamp,PTID,Equipment Name,Scheduled Out Date/Time,Scheduled In Date/Time"]
    rows.append(f"{d:%m/%d/%Y} 00:00:00,1990301,SYNTHA___345KV_7,{d - timedelta(days=1):%m/%d/%Y} 01:17:00,"
                f"{d:%m/%d/%Y} 23:59:00")
    rows.append(f"{d:%m/%d/%Y} 00:00:00,1990302,SYNTHB___115KV_9T_2,02/01/2015 00:00:00,02/01/2030 00:00:00")
    return lines(rows)


def generators() -> str:
    rows = ['"Generator Name","Generator PTID","Aggregation PTID","Subzone","Zone","Latitude","Longitude","Active"']
    for i, (n, p) in enumerate(GENS):
        agg = "" if i else "1990900"
        rows.append(f'"{n}",{p},{agg},"SYNTH SUBZONE {i}","{ZONES[i][0]}",{41.1 + i / 10:.6f},{-74.2 - i / 10:.6f},'
                    f'{"Y" if i < 2 else "N"}')
    return lines(rows)


def load_names() -> str:
    rows = ['"Load Name","PTID","Subzone","Zone"', '" SYNTHLOAD_VL_ONE",1990401,"SYNTH SUBZONE 0","CAPITL"',
            '"SYNTHLOAD_VL_TWO",1990402,"SYNTH SUBZONE 1","N.Y.C."']
    return lines(rows)


def nodes() -> str:
    return lines(['"Node Name","PTID","Subzone","Zone"', '"SYNTHNODE_115KV_A","1990501","SYNTH SUBZONE 0","CAPITL"',
                  '"SYNTHNODE_345KV_B","1990502","SYNTH SUBZONE 2","WEST"'])


def subzones() -> str:
    return lines(['"Transmission Owner","Subzone","Zone"', '"Synthetic Owner One","SYNTH SUBZONE 0","CAPITL"',
                  '"Synthetic Owner Two","SYNTH SUBZONE 1","N.Y.C."'])


def pad(v, w=9) -> str:
    return "" if v is None else f"{v:>{w}}"


GEN_HDR = ("Masked Gen ID,Date Time,Duration,Market,Expiration,Upper Oper Limit,Emer Oper Limit,Spare,Spare,"
           "Zero Start-Up Cost,On Dispatch,Bid SCHD Type Id,Fixed Min Gen MW,Fixed Min Gen Cost,Bid Curve Format,"
           + ",".join(f"Dispatch MW{i}" for i in range(1, 13)) + ","
           + ",".join(f"Dispatch $/MW{i}" for i in range(1, 13)) + ","
           + ",".join(f"Self Commit Timestamp{i}" for i in range(1, 5)) + ","
           + ",".join(f"Self Commit MW{i}" for i in range(1, 5))
           + ",10 Min Non-Synch MW,10 Min Non-Synch Cost,10 Min Spin MW,10 Min Spin Cost,30 Min Non-Synch MW,"
             "30 Min Non-Synch Cost,30 Min Spin MW,30 Min Spin Cost,Regulation MW,Regulation Cost,Masked Bidder ID,"
             "Regulation Movement Cost")


def gen_bids() -> str:
    rows = [GEN_HDR]
    starts = [datetime(2026, 7, 1, 4), datetime(2026, 7, 1, 5), datetime(2026, 7, 15, 12), datetime(2026, 8, 1, 3)]
    for gid, bidder, curve in (("11111180", "22222250", [(12.0, 18.5), (40.0, 24.0), (75.0, 31.25)]),
                               ("33333380", "22222250", [(-20.0, 5.0), (20.0, 45.0)])):
        for k, st in enumerate(starts):
            market = "DAM" if k % 2 == 0 else "HAM"
            mw = [pad(m) for m, _ in curve] + [""] * (12 - len(curve))
            px = [pad(f"{p:.2f}") for _, p in curve] + [""] * (12 - len(curve))
            cells = [pad(gid, 32), f" {st.strftime('%d%b%Y:%H:%M:%S').upper()}", " 1", f" {market}", " ",
                     pad(f"{curve[-1][0]:.1f}"), pad(f"{curve[-1][0]:.1f}"), " ", " ", "N", " Y", pad("6.0"),
                     pad(f"{curve[0][0]:.1f}") if curve[0][0] > 0 else " ", pad(".00", 15) if curve[0][0] > 0 else " ",
                     " CURVE", *mw, *px, " ", " ", " ", " ", " ", " ", " ", " ",
                     pad("10.0"), pad(".00"), pad("10.0"), pad("1.50"), " ", " ", " ", " ", " ", " ",
                     pad(bidder, 32), " "]
            rows.append(",".join(cells))
    return lines(rows)


UC_HDR = ("Masked Gen ID,Min Run Time,Min Down Time,Max Stops per Day,Start Up Notification,"
          + ",".join(f"Start Up bid Time {i}" for i in range(1, 7)) + ","
          + ",".join(f"Start Up bid Cost {i}" for i in range(1, 7)) + ","
          + ",".join(f"Notification Hours To Start {i}" for i in range(1, 7)) + ","
          + ",".join(f"Notification Hours Off line {i}" for i in range(1, 7)) + ",Masked Bidder ID")


def uc_data() -> str:
    rows = [UC_HDR]
    for gid, run, down in (("11111180", "    4.00", "    2.00"), ("33333380", "     .00", "     .00")):
        rows.append(",".join([gid, run, down, "    2", "     .00", "    8.00", "   24.00", " ", " ", " ", " ",
                              "    1500.00", "    2400.00", " ", " ", " ", " ", "     .00", " ", " ", " ", " ", " ",
                              "     .00", " ", " ", " ", " ", " ", " 22222250"]))
    return lines(rows)


LOAD_HDR = ("Masked Sink ID,Date Time,Forecast MW,Fixed MW,Price cap 1 MW,Price cap 1 dollar,Price cap 2 MW,"
            "Price cap 2 dollar,Price cap 3 MW,Price cap 3 dollar,Interruptible Type,Interruptible Fixed MW,"
            "Interruptible Fixed Cost,Interruptible Capped MW,Interruptible Capped Cost,Masked Bidder ID")


def load_bids() -> str:
    rows = [LOAD_HDR]
    for k, st in enumerate([datetime(2026, 7, 1, 4), datetime(2026, 7, 1, 5)]):
        rows.append(",".join([pad("44444480", 32), f" {st.strftime('%d%b%Y:%H:%M:%S').upper()}", pad("812.0"),
                              pad("600.0"), pad("100.0"), pad("75.00"), pad("50.0"), pad("120.00"), " ", " ", " ",
                              " ", " ", " ", " ", pad("55555550", 32)]))
    return lines(rows)


TRAN_HDR = ("Date Time,Masked Source ID,Masked Sink ID,Market,Sending Control Area,Masked PSE,Masked PSE Number,Spare,"
            "Receiving Control Area,Nerc Priority,User Ref,Spare,Bid Energy MW,Spare,Spare,Masked Bidder ID,"
            "Bid Schd Type ID,Curve Start Time,Curve End Time,"
            + ",".join(f"Dispatch MW{i},Dispatch $/MW{i}" for i in range(1, 13)) + ",Default Bid Curve")


def tran_bids() -> str:
    rows = [TRAN_HDR]
    st = datetime(2026, 7, 1, 4)
    s = st.strftime("%d%b%Y:%H:%M:%S").upper()
    e = (st + timedelta(minutes=59, seconds=59)).strftime("%d%b%Y:%H:%M:%S").upper()
    rows.append(",".join([s, pad("66666680", 32), pad("77777780", 32), " DAM", ' "NYIS"', ' "SYNTHPSE"',
                          ' "88888870"', " ", " PJM", ' "7"', ' ""', " ", pad("25.00", 12), " ", " ",
                          pad("99999950", 32), "  3", f" {s}", f" {e}", pad("25.00", 12), pad("42.10", 12),
                          *([" ", " "] * 11), "  1"]))
    return lines(rows)


def zipped(member: str, text: str) -> bytes:
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED) as z:
        info = zipfile.ZipInfo(member, date_time=(2026, 10, 22, 8, 52, 0))
        z.writestr(info, text)
    return b.getvalue()


def month_zip(members: dict[str, str]) -> bytes:
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED) as z:
        for m, text in members.items():
            z.writestr(zipfile.ZipInfo(m, date_time=(2026, 11, 2, 0, 0, 0)), text)
    return b.getvalue()


# ---- reference-client formats (column names from a public client's code; not yet seen in a file) ----------
def pal(d: date) -> str:
    rows = ['"Time Stamp","Time Zone","Name","PTID","Load"']
    t = day_start(d)
    while t < day_start(d + timedelta(days=1)):
        for n, p in ZONES[:2]:
            rows.append(f'"{stamp(t, True)}","{tzname(t)}","{n}",{p},{900 + t.minute * 2.5:.1f}')
        t += timedelta(minutes=5)
    return lines(rows)


def pal_integrated(d: date) -> str:
    rows = ['"Time Stamp","Time Zone","Name","PTID","Integrated Load"']
    for t in hours(d):
        for n, p in ZONES[:2]:
            rows.append(f'"{stamp(t, False)}","{tzname(t)}","{n}",{p},{950 + local(t).hour * 4.25:.2f}')
    return lines(rows)


def fuel_mix(d: date) -> str:
    rows = ['"Time Stamp","Time Zone","Fuel Category","Gen MW"']
    t = day_start(d)
    while t < day_start(d + timedelta(days=1)):
        for f, mw in (("Hydro", 3100), ("Nuclear", 3300), ("Natural Gas", 6500)):
            rows.append(f'"{stamp(t, True)}","{tzname(t)}","{f}",{mw + t.minute}')
        t += timedelta(minutes=5)
    return lines(rows)


def btm(d: date) -> str:
    rows = ['"Time Stamp","Zone Name","MW Value"']
    for t in hours(d):
        for z in ("SYSTEM", "CAPITL"):
            rows.append(f'"{stamp(t, False)}","{z}",{max(0, 600 - abs(local(t).hour - 12) * 90)}')
    return lines(rows)


def erie(d: date, rt_: bool) -> str:
    rows = ['"Timestamp","Lake Erie Circulation (MWH)"']
    if rt_:
        t = day_start(d)
        while t < day_start(d + timedelta(days=1)):
            rows.append(f'"{stamp(t, True)}",{-120 + t.minute}')
            t += timedelta(minutes=5)
    else:
        rows += [f'"{stamp(t, False)}",{-100 + local(t).hour}' for t in hours(d)]
    return lines(rows)


KEPT = ("README.md", "SYNTHETIC")  # the folder's own notes, not written by this script
ZIPS = ("20260701biddata_genbids_csv.zip", "20260701biddata_ucdata_csv.zip", "20260701biddata_loadbids_csv.zip",
        "20260701biddata_tranbids_csv.zip", "20261101damlbmp_zone_csv.zip")


def write_zips(out: Path | None = None) -> None:
    """The zipped fixtures (the masked bid months and a monthly price zip), built from invented CSV text. They are
    never committed: `tests/conftest.py` writes them at test time (the repository ignores `*.zip`)."""
    global OUT
    keep, OUT = OUT, Path(out) if out is not None else OUT
    try:
        OUT.mkdir(parents=True, exist_ok=True)
        for kind, text in (("genbids", gen_bids()), ("ucdata", uc_data()), ("loadbids", load_bids()),
                           ("tranbids", tran_bids())):
            bwrite(f"20260701biddata_{kind}_csv.zip", zipped(f"20260701biddata_{kind}.csv", text))
        days = [date(2026, 11, k) for k in (1, 2, 3)]
        bwrite("20261101damlbmp_zone_csv.zip", month_zip({f"{d:%Y%m%d}damlbmp_zone.csv": dam_zone(d) for d in days}))
    finally:
        OUT = keep


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for old in [*OUT.iterdir(), *(OUT / "variants").glob("*")] if (OUT / "variants").is_dir() else OUT.iterdir():
        if old.is_file() and old.name not in KEPT:
            old.unlink()
    n = NORMAL.strftime("%Y%m%d")
    for d in (NORMAL, FALL, SPRING):
        s = d.strftime("%Y%m%d")
        write(f"{s}damlbmp_zone.csv", dam_zone(d))
        write(f"{s}damlbmp_gen.csv", dam_gen(d))
        write(f"{s}realtime_zone.csv", rt(d, ZONES, cam=d == NORMAL))
        write(f"{s}realtime_gen.csv", rt(d, [REF, *GENS], cam=d == NORMAL))
        write(f"{s}damasp.csv", asp(d, False))
        write(f"{s}rtasp.csv", asp(d, True))
        write(f"{s}zonalBidLoad.csv", zonal_bid_load(d))
    (OUT / "variants").mkdir(exist_ok=True)  # the same day under another labelling NYISO may use
    write(f"variants/{SPRING:%Y%m%d}realtime_zone.csv", rt(SPRING, ZONES, cam=False, spring_label_02=True))
    write(f"damlbmp_gen-{n}.csv", dam_gen(NORMAL))  # the oasis-postings name of the same daily file
    write(f"{n}rtlbmp_zone.csv", rt_tw(NORMAL, ZONES))
    write(f"{n}rtlbmp_gen.csv", rt_tw(NORMAL, [REF, *GENS]))
    write(f"{n}damlbmp_gen_refbus.csv", refbus(NORMAL))
    write(f"{n}DAMLimitingConstraints.csv", constraints(NORMAL, False))
    write(f"{n}LimitingConstraints.csv", constraints(NORMAL, True))
    write(f"{n}ExternalLimitsFlows.csv", interface_flows(NORMAL))
    write(f"{n}ParFlows.csv", par_flows(NORMAL))
    write(f"{n}isolf.csv", isolf(NORMAL))
    write(f"{n}OpInCommit.csv", op_commitments(NORMAL))
    write(f"{n}outSched.csv", out_sched(NORMAL))
    write(f"{n}pal.csv", pal(NORMAL))
    write(f"{n}palIntegrated.csv", pal_integrated(NORMAL))
    write(f"{n}rtfuelmix.csv", fuel_mix(NORMAL))
    write(f"{n}btmdaforecast.csv", btm(NORMAL))
    write(f"{n}BTMEstimatedActual.csv", btm(NORMAL))
    write(f"{n}ErieCirculationRT.csv", erie(NORMAL, True))
    write(f"{n}ErieCirculationDA.csv", erie(NORMAL, False))
    write("generator.csv", generators())
    write("load.csv", load_names())
    write("activetransmissionnodes.csv", nodes())
    write("tp.csv", subzones())
    write_zips()


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1:  # write somewhere else (the regeneration test)
        OUT = Path(sys.argv[1])
    main()
