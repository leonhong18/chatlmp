"""Write the synthetic PJM fixtures in `tests/fixtures/pjm/`: PJM's file layouts (file names, column names, date
formats, sheet names, section labels, XML structure), kept as format facts the readers need to read a user's own
downloads, with **invented** values, pnode ids, names, stations, interfaces and contingencies, invented timestamps and
invented title lines and footnote wording. Nothing here is copied from a PJM file's contents; the zone, area and
reserve-locale codes are the tariff's identifiers, and the dates in the model workbooks' titles (2026-09-16,
interfaces 2023-08-23) are the posting dates the tables cite (`params/aggregates.csv`). Deterministic:
`tests/test_adapters.py` checks the committed files equal a fresh run.

    uv run python tests/fixtures/make_fixtures.py          # rewrite them
"""
from __future__ import annotations

import csv
import io
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
OUT = HERE / "pjm"
sys.path.insert(0, str(HERE))

import xlsx_writer  # noqa: E402

from chatlmp_markets.data import SYNTHETIC_FILE  # noqa: E402

from chatlmp_pjm.data.dataminer import FEEDS  # noqa: E402

EPT = ZoneInfo("America/New_York")
UTC = timezone.utc
DAY = date(2026, 7, 14)  # an ordinary summer day (EDT)
FALL = date(2025, 11, 2)  # fall-back: 25 hours
SPRING = date(2026, 3, 8)  # spring-forward: 23 hours
# The model workbooks' title lines and footnote are invented wording; only the dates in them (the posting dates the
# tables cite) and the layout the readers need are PJM's.
TITLE_BUS = "Synthetic bus list, as of September 16, 2026"
DATED_MODEL, DATED_INTERFACES = "Dated September 16, 2026", "Dated August 23, 2023"
TITLE_CHANGES = "Synthetic model changes, September 16, 2026"
FOOTNOTE = "* MIXED: an invented interface made of other interfaces; this file lists no members for it."

PNODES = [(1000001, "ALDERTON 138 KV T1", "LOAD", "AECO", "138 KV", "T1"),
          (1000002, "BIRCHVALE 230 KV G1", "GEN", "PSEG", "230 KV", "G1"),
          (1000003, "CEDARHOLM 500 KV EHV", "EHV", "DOM", "500 KV", "EHV1")]
KEYS = {
    "monitored_facility": ["ALDERTON-BIRCHVALE 230 KV", "CEDARHOLM XFMR 1"],
    "contingency_facility": ["BASE CASE", "L500.DUNMORE-ELMWICK"],
    "locale": ["PJM_RTO", "MAD"], "service": ["SR", "PR"], "area": ["PJM_RTO", "MID_ATLANTIC"],
    "price_point": ["1", "2"], "zone": ["AECO", "PSEG"], "load_area": ["AE", "PS"], "forecast_area": ["RTO", "MIDATL"],
    "tie_flow_name": ["TIE ALPHA", "TIE BRAVO"], "transfer_limit_area": ["XFER ALPHA", "XFER BRAVO"],
    "interface_limit_name": ["IFACE ALPHA", "IFACE BRAVO"], "flowgate_id": ["9001", "9002"],
    "unit_code": ["M10001", "M10002"],
}


def us(t: datetime) -> str:
    """PJM Data Miner's CSV date-time: M/D/YYYY h:mm:ss AM."""
    h = t.hour % 12 or 12
    return f"{t.month}/{t.day}/{t.year} {h}:{t.minute:02d}:{t.second:02d} {'AM' if t.hour < 12 else 'PM'}"


def csv_text(header: list[str], rows: list[list]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(header)
    w.writerows(rows)
    return buf.getvalue()


def begins(day: date, seconds: int, count: int | None = None) -> list[datetime]:
    """UTC begins of the intervals of an EPT operating day (count: only the first n)."""
    start = datetime(day.year, day.month, day.day, tzinfo=EPT).astimezone(UTC)
    end = datetime.combine(day + timedelta(days=1), datetime.min.time(), EPT).astimezone(UTC)
    out, t = [], start
    while t < end:
        out.append(t)
        t += timedelta(seconds=seconds)
    return out[:count] if count else out


def stamps(stem: str, t: datetime, header: list[str]) -> dict[str, str]:
    d = {}
    if f"{stem}_utc" in header:
        d[f"{stem}_utc"] = us(t.astimezone(UTC).replace(tzinfo=None))
    if f"{stem}_ept" in header:
        d[f"{stem}_ept"] = us(t.astimezone(EPT).replace(tzinfo=None))
    return d


def lmp_rows(feed: str, day: date, count: int | None, pnodes=PNODES) -> str:
    spec = FEEDS[feed]
    header = list(spec.fields)
    sfx = "da" if feed.startswith("da_") else "rt"
    rows = []
    for k, t in enumerate(begins(day, spec.seconds, count)):
        for i, (pid, name, typ, zone, volt, eq) in enumerate(pnodes):
            energy = round(24.10 + 0.37 * k, 2)
            cong = round((-1) ** i * (0.85 + 0.05 * k), 2)
            loss = round(0.12 * (i + 1) - 0.01 * k, 2)
            total = round(energy + cong + loss, 2)
            v = {"pnode_id": pid, "pnode_name": name, "voltage": volt, "equipment": eq, "type": typ, "zone": zone,
                 f"system_energy_price_{sfx}": f"{energy:.2f}", f"total_lmp_{sfx}": f"{total:.2f}",
                 f"congestion_price_{sfx}": f"{cong:.2f}", f"marginal_loss_price_{sfx}": f"{loss:.2f}",
                 "row_is_current": "TRUE", "version_nbr": 1}
            v.update(stamps("datetime_beginning", t, header))
            rows.append([v.get(h, "") for h in header])
    return csv_text(header, rows)


def generic_rows(feed: str, day: date = DAY, count: int = 3) -> str:
    spec = FEEDS[feed]
    header = list(spec.fields)
    seconds = spec.seconds or 300
    rows = []
    keyvals = [KEYS.get(k, [f"{k.upper()}_A", f"{k.upper()}_B"]) for k in spec.keys]
    variants = list(zip(*keyvals)) if keyvals and feed not in ("agg_definitions", "pnode") else [()]
    times = begins(day, seconds, count) if spec.time else [None] * count
    for n, t in enumerate(times):
        for j, kv in enumerate(variants):
            v = dict(zip(spec.keys, kv))
            base = 10 + 2.5 * j + 0.75 * n
            for f in header:
                if f in v or f.endswith("_utc") or f.endswith("_ept"):
                    continue
                v[f] = f"{base + 0.1 * header.index(f):.2f}"
            if spec.time:
                v.update(stamps(spec.time, t, header))
                if spec.ending:
                    v.update(stamps(spec.ending, t + timedelta(seconds=seconds), header))
            if spec.vintage:
                v.update(stamps(spec.vintage, datetime(2026, 7, 13, 10, tzinfo=UTC), header))
            special(feed, v, n, j, day)
            rows.append([v.get(h, "") for h in header])
    return csv_text(header, rows)


def special(feed: str, v: dict, n: int, j: int, day: date) -> None:
    """The text, flag, date and curve columns of the generic feeds."""
    for f in ("is_verified", "is_approved"):
        if f in v:
            v[f] = "TRUE"
    for f in ("nerc_region", "mkt_region"):
        if f in v:
            v[f] = "RFC" if f == "nerc_region" else "MIDATL"
    if "modified_datetime_utc" in v:
        v["modified_datetime_utc"] = us(datetime(2026, 7, 15, 9, 30))
    if "flowgate_name" in v:
        v["flowgate_name"] = f"FG {9001 + j} ALDERTON-BIRCHVALE"
    if "mon_rto" in v:
        v["mon_rto"], v["nmo_rto"] = ("PJM", "MISO") if j == 0 else ("MISO", "PJM")
    if "day_ahead_congestion_event" in v:
        v["day_ahead_congestion_event"] = "Binding"
    if "duration" in v:
        v["duration"] = "5"
    if feed == "energy_market_offers":
        v["bid_slope_flag"] = "N"
        for i in range(1, 11):
            v[f"mw{i}"] = f"{50 * i + 10 * j:.1f}" if i <= 4 else ""
            v[f"bid{i}"] = f"{18 + 4.5 * i + n:.2f}" if i <= 4 else ""
    if feed == "hrl_da_demand_bids":
        v["price_point"] = str(j + 1)
    if feed == "rt_default_mv_override":
        v["posted_day"] = us(datetime(2026, 7, 1))
        v["effective_day"] = us(datetime(2026, 7, 2 + n))
        v["terminate_day"] = us(datetime(2026, 8, 1)) if n < 2 else ""
        v["default_transmission_constraint_penalty_factor"] = f"{1000 + 500 * j:.0f}"
        v["constraint_name"] = f"ALDERTON-BIRCHVALE 230 KV #{n + 1}"
    if feed == "day_inc_dec_utc":
        v["day_ahead_market_date"] = us(datetime(day.year, day.month, day.day) + timedelta(days=n))
    if feed == "agg_definitions":
        v["effective_date_ept"] = us(datetime(2026, 6, 1))
        v["terminate_date_ept"] = ""
        v["agg_pnode_id"] = "2000001"
        v["agg_pnode_name"] = "ZONE ALPHA"
        v["bus_pnode_id"] = str(PNODES[n % 3][0])
        v["bus_pnode_name"] = PNODES[n % 3][1]
        v["bus_pnode_factor"] = ["0.5", "0.3", "0.2"][n % 3]
    if feed == "pnode":
        pid, name, typ, zone, volt, _eq = PNODES[n % 3]
        v.update({"pnode_id": str(pid), "pnode_name": name, "pnode_type": "BUS", "pnode_subtype": typ, "zone": zone,
                  "voltage_level": volt, "effective_date": us(datetime(2026, 6, 1)), "termination_date": ""})


# ---- static files ----------------------------------------------------------------------------------------------
BUSES = [(1000001, "AECO", "ALDERTON", "138 KV", "T1", "LOAD"), (1000002, "PSEG", "BIRCHVALE", "230 KV", "G1", "GEN"),
         (1000003, "DOM", "CEDARHOLM", "500 KV", "EHV1", "EHV"), (1000004, "AECO", "ALDERTON", "13 KV", "T2", "LOAD"),
         (1000005, "PSEG", "DUNMORE", "34.5 KV", "SOLAR1", "GEN"), (1000006, "DOM", "ELMWICK", "230 KV", "LD1", "LOAD"),
         (1000007, "AECO", "FENWAY", "69 KV", "T3", "LOAD"), (1000008, "PSEG", "GLENROCK", "345 KV", "EXT1", "LOAD")]


def bus_model(path: Path) -> None:
    rows = [[TITLE_BUS], [None],
            ["Pnode ID", "Transmission Zone", "Substation", "Voltage", "Equipment", "Type"]]
    rows += [[str(b[0]), b[1], b[2], b[3], b[4], b[5]] for b in BUSES]
    xlsx_writer.write(path, "Sheet1", rows)


def pad(s: str, n: int = 8) -> str:
    return s.ljust(n)


def hubs(path: Path) -> None:
    rows = [["Synthetic hub list"], [DATED_MODEL], [None],
            ["Hub\nPnode ID", "Hub", "Hub Type", "Bus Pnode ID", "Station", "Voltage", "Equipment", "Factor",
             "Bus Type"]]
    members = [(3000001, "ALPHA HUB", BUSES[0], 0.25), (3000001, "ALPHA HUB", BUSES[3], 0.25),
               (3000001, "ALPHA HUB", BUSES[6], 0.5), (3000002, "BRAVO GEN HUB", BUSES[1], 0.6),
               (3000002, "BRAVO GEN HUB", BUSES[4], 0.4)]
    for hid, name, b, f in members:
        rows.append([hid, name, "HUB", b[0], pad(b[2]), pad(b[3]), b[4], f, b[5]])
    xlsx_writer.write(path, "Hub_Definitions_09162026", rows)


def aggregates(path: Path) -> None:
    rows = [["Synthetic aggregate list"], [DATED_MODEL], [None],
            ["Aggregate\nPnode ID", "Aggregate", "Aggregate Type", "Zone", "Bus\nPnode ID", "Station", "Voltage",
             "Equipment", "Bus Type"]]
    members = [(4000001, "AECO", "ZONE", BUSES[0]), (4000001, "AECO", "ZONE", BUSES[3]),
               (4000001, "AECO", "ZONE", BUSES[6]), (4000002, "PSEG", "ZONE", BUSES[1]),
               (4000002, "PSEG", "ZONE", BUSES[4]), (4000003, "ALDER - FEN", "AGGREGATE", BUSES[0]),
               (4000003, "ALDER - FEN", "AGGREGATE", BUSES[6]), (4000004, "NORTH", "INTERFACE", BUSES[7])]
    for aid, name, kind, b in members:
        rows.append([aid, name, kind, b[1], b[0], pad(b[2]), pad(b[3]), b[4], b[5]])
    xlsx_writer.write(path, "Aggregate_Definitions_09162026", rows)


def interfaces(path: Path) -> None:
    rows = [["Synthetic interface list", "", "", "", "", "", "", "", ""],
            [DATED_INTERFACES, "", "", "", "", "", "", "", ""], [None],
            ["Aggregate\nPnode ID", "Aggregate", "Aggregate Type", "Bus\nPnode ID", "Station", "Voltage", "Bus Type",
             "Weight"],
            [4000009, "MIXED*", "INTERFACE"]]
    for b, w in ((BUSES[7], 0.7), (BUSES[5], 0.30000000000000004)):
        rows.append([4000004, "NORTH", "INTERFACE", b[0], pad(b[2]), pad(b[3]), "EXT", w])
    rows += [[None], [None, FOOTNOTE]]
    xlsx_writer.write(path, "Interface_Definitions_08232023", rows)


def model_update(path: Path) -> None:
    rows = [[None], [TITLE_CHANGES], [None], [None], ["Buses Added"],
            ["Pnode ID", "Tx Zone", "Substation", "Voltage", "Equipment"],
            [1000007, "AECO", "FENWAY", "69 KV", "T3"], [1000008, "PSEG", "GLENROCK", "345 KV", "EXT1"], [None],
            ["Buses Deleted"], ["Pnode ID", "Tx Zone", "Substation", "Voltage", "Equipment"],
            [1000099, "DOM", "HOLMBREX", "34.5 KV", "WIND1"], [None],
            ["Changed From:", None, None, None, None, "Changed To:"],
            ["Pnode ID", "Tx Zone", "Substation", "Voltage", "Equipment", "Pnode ID", "Tx Zone", "Substation",
             "Voltage", "Equipment"],
            [1000005, "PSEG", "DUNMORE", "34.5 KV", "SOLAR", 1000005, "PSEG", "DUNMORE", "34.5 KV", "SOLAR1"], [None],
            ["Aggregates Added"], ["Pnode ID", "Name"], [4000003, "ALDER - FEN"], [None],
            ["Aggregates Deleted"], ["Pnode ID", "Name"]]
    xlsx_writer.write(path, "Sheet1", rows)


CONTINGENCY_XML = """<?xml version="1.0" encoding="UTF-8" ?>
<!-- PJM Contingency list as of 2026-01-01 00:00:00.000000 -->

<Contingencies Timestamp="2026-01-01T00:00:00">
  <Contingency>
    <SeqNum>10</SeqNum>
    <Name>L230.Alderton-Birchvale.0001</Name>
    <LastEdit Timestamp="2025-04-01T00:00:00" />
    <ActiveFlag>Y</ActiveFlag>
    <DefaultFlag>Y</DefaultFlag>
    <Equipment>
      <ContingencyEquipment Action="OP" Type="CB" b1="ALDERTON" b2="230 KV" b3="CB 21" />
      <ContingencyEquipment Action="L" Type="LN" b1="ALDERTON" b2="230 KV" b3="ALD-BIR" />
      <ContingencyEquipment Action="OP" Type="CB" b1="BIRCHVAL" b2="230 KV" b3="CB 7" />
    </Equipment>
  </Contingency>
  <Contingency>
    <SeqNum>20</SeqNum>
    <Name>L500.Cedarholm-Dunmore.0002</Name>
    <LastEdit Timestamp="2025-03-01T00:00:00" />
    <ActiveFlag>Y</ActiveFlag>
    <DefaultFlag>Y</DefaultFlag>
    <Equipment>
      <ContingencyEquipment Action="L" Type="LN" b1="CEDARHOL" b2="500 KV" b3="CED-DUN" />
      <ContingencyEquipment Action="OP" Type="CB" b1="CEDARHOL" b2="500 KV" b3="GCB A" />
      <ContingencyEquipment Action="OP" Type="CB" b1="DUNMORE" b2="500 KV" b3="GCB B" />
    </Equipment>
  </Contingency>
  <Contingency>
    <SeqNum>30</SeqNum>
    <Name>XF.Cedarholm.500-230.0003</Name>
    <LastEdit Timestamp="2025-02-01T00:00:00" />
    <ActiveFlag>Y</ActiveFlag>
    <DefaultFlag>N</DefaultFlag>
    <Equipment>
      <ContingencyEquipment Action="X" Type="XF" b1="CEDARHOL" b2="500 KV" b3="XFMR 1" />
      <ContingencyEquipment Action="OP" Type="CB" b1="CEDARHOL" b2="230 KV" b3="CB 3" />
    </Equipment>
  </Contingency>
  <Contingency>
    <SeqNum>40</SeqNum>
    <Name>L138.Elmwick-Fenway.0004 (retired)</Name>
    <LastEdit Timestamp="2024-01-01T00:00:00" />
    <ActiveFlag>N</ActiveFlag>
    <DefaultFlag>N</DefaultFlag>
    <Equipment>
      <ContingencyEquipment Action="L" Type="LN" b1="ELMWICK" b2="138 KV" b3="ELM-FEN" />
      <ContingencyEquipment Action="OP" Type="CB" b1="FENWAY" b2="138 KV" b3="B1" />
    </Equipment>
  </Contingency>
</Contingencies>
"""

FTR_CSV = ("Date Posted - 20260101,\r\nContingency Description,Contingency ID\r\n"
           "ALDERTON 230kV-BIRCHVAL 230kV,90000001\r\nCEDARHOL 500kV-DUNMORE 500kV,90000002\r\n"
           "CEDARHOL XFMR 1 500/230kV,90000003")  # PJM posts it with no final line break


def main(out: Path = OUT) -> None:
    out.mkdir(exist_ok=True)
    files: dict[str, str] = {}
    for feed, spec in FEEDS.items():
        if spec.family == "lmp":
            files[f"{feed}.csv"] = lmp_rows(feed, DAY, 3 if spec.seconds == 3600 else 4)
        else:
            files[f"{feed}.csv"] = generic_rows(feed)
    # The DST days: every interval of the operating day, two pnodes.
    files["da_hrl_lmps_20251102.csv"] = lmp_rows("da_hrl_lmps", FALL, None, PNODES[:2])
    files["da_hrl_lmps_20260308.csv"] = lmp_rows("da_hrl_lmps", SPRING, None, PNODES[:2])
    files["rt_fivemin_hrl_lmps_20251102.csv"] = lmp_rows("rt_fivemin_hrl_lmps", FALL, None, PNODES[:1])
    files["pjm-contingency-list.xml"] = CONTINGENCY_XML
    files["2026-2029-long-term-ftr-auction-contingencies-modeled.csv"] = FTR_CSV
    files[SYNTHETIC_FILE] = (
        "invented PJM-format fixtures (tests/fixtures/make_fixtures.py); no value is PJM's\n"
        "Values, pnode ids, names, stations, interfaces, contingencies, timestamps, title lines and footnotes are "
        "invented; only the zone, area and reserve-locale codes (the tariff's) and the model files' posting dates are "
        "PJM's.\n"
        "The file layouts (file names, column names, date formats, sheet names, section labels, XML structure) follow "
        "PJM's posted files. They are kept as format facts, needed only to read the files a user downloads from PJM; no "
        "row of a PJM file is reproduced.\n")
    for name, body in files.items():
        (out / name).write_bytes(body.encode("utf-8"))
    bus_model(out / "lmp-bus-model.xlsx")
    hubs(out / "lmp-hub-definitions.xlsx")
    aggregates(out / "lmp-aggregate-definitions.xlsx")
    interfaces(out / "lmp-interface-definitions.xlsx")
    model_update(out / "20260916-network-model-update.xlsx")


if __name__ == "__main__":
    main()
