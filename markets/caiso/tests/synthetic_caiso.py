"""A synthetic world in CAISO's exact file formats with a known answer, written into a temporary files folder.

Nothing here is a real market file: every value is invented, written through the same layouts as
`tests/fixtures/make_oasis.py`, and zipped at test time into `<root>/<product>/<YYYY-MM-DD>/<name>.zip`. Each writer also
marks `<root>` as invented through the shared mark (`mark`), so every op that reads it says so.

The truth is chosen first; the files are written from it:
- **E0/E1**: four BAAs on one day, MEC per BAA and hour, a known shift factor per node and constraint, per-node loss
  factors, and a GHG adder some hours. `MCC = -Σ SF·μ`, `MCL = -ℓ·MEC`, `LMP` the sum, every item rounded to five
  decimals, one hub and its member weights, one WEIM-only node at $0.
- **E2**: a masked stack, a load shape per BAA, and the MEC a merit-order clearing of the stack gives, including a
  scarcity hour priced at the pricing parameter. The stack's truth is blocks; PUB_BID gets them in the published
  shape (`published`: each point starts a segment, the last pair closes the curve), so the reading is tested too.
"""
from __future__ import annotations

import importlib.util
import io
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from chatlmp_markets.data import SYNTHETIC_FILE

ROOT = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("make_oasis", ROOT / "fixtures" / "make_oasis.py")
MO = importlib.util.module_from_spec(spec)
spec.loader.exec_module(MO)

UTC = timezone.utc
DAY = date(2026, 10, 1)
CISO_NODES = ("ALDER_1_N001", "BIRCH_6_N014")
PACW_NODES = ("PACW_SYN_1", "PACW_SYN_2")
PACE_NODES = ("PACE_SYN_1",)
WEIM_ONLY = ("AZPS_SYN_1",)
HUB = "TH_SYN_GEN-APND"  # an invented hub id in the published naming shape
HUB_WEIGHTS = {"ALDER_1_N001": 0.6, "BIRCH_6_N014": 0.4}
NODES = CISO_NODES + PACW_NODES + PACE_NODES
K1, K2, K3 = "30001_ALDER_115_30002_BIRCH_115_BR_1 _1|Base Case", "ELM_NG|Base Case", "PACE_HIDDEN|Base Case"
SF = {"ALDER_1_N001": (0.40, -0.10), "BIRCH_6_N014": (-0.30, 0.25), "PACW_SYN_1": (0.05, 0.15),
      "PACW_SYN_2": (0.02, -0.08), "PACE_SYN_1": (0.0, 0.0)}
LOSS = {"ALDER_1_N001": 0.02, "BIRCH_6_N014": -0.015, "PACW_SYN_1": 0.03, "PACW_SYN_2": 0.01, "PACE_SYN_1": 0.04}


def _rng(seed):
    import random
    return random.Random(seed)


def _zip(path: Path, members: dict[str, str]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in members.items():
            z.writestr(name, text)
    return path


def _csv(header: list[str], rows: list[list]) -> str:
    buf = io.StringIO()
    import csv

    w = csv.writer(buf, lineterminator="\n")
    w.writerow(header)
    w.writerows(rows)
    return buf.getvalue()


def _stamp(day: date) -> tuple[str, str]:
    ymd = f"{day:%Y%m%d}"
    return ymd, f"{ymd}_{ymd}"


def energy_world(seed: int = 7, day: date = DAY, hidden_at_pace: float = 0.0):
    """The truth of E0/E1: {(node, he): components} (as MCE, MCC, MCL, MGHG, LMP), the constraints' shadow prices
    {(key, he): μ}, the hub's components, and the MEC per (area, he). `hidden_at_pace` adds a congestion at PACE that no
    published constraint explains (the visibility gap)."""
    rng = _rng(seed)
    comps, mu, mec = {}, {}, {}
    for he, _ in MO.hours(day):
        base = round(rng.uniform(20, 90), 2)
        pace_diff = 4.39 if he % 6 == 0 else 0.0  # PACE's transfer limit binds every sixth hour
        energy = {"CISO": base, "PACW": base, "PACE": round(base + pace_diff, 2)}
        mec.update({("CISO", he): base, ("PACW", he): base, ("PACE", he): energy["PACE"]})
        k1 = round(rng.uniform(1, 25), 3) if rng.random() < 0.7 else 0.0
        k2 = round(rng.uniform(1, 40), 3) if rng.random() < 0.6 else 0.0
        mu[(K1, he)], mu[(K2, he)] = k1, k2
        ghg = round(rng.uniform(0.5, 3), 2) if he % 5 == 0 else 0.0
        for n in NODES:
            area = "PACE" if n in PACE_NODES else ("PACW" if n in PACW_NODES else "CISO")
            e = energy[area]
            mcc = -(SF[n][0] * k1 + SF[n][1] * k2)
            if area == "PACE" and hidden_at_pace:
                mcc += hidden_at_pace if he % 2 else -hidden_at_pace
            mcl = -LOSS[n] * e
            g = ghg if area == "CISO" else 0.0
            cell = {"MCE": e, "MCC": round(mcc, 5), "MCL": round(mcl, 5), "MGHG": g}
            cell["LMP"] = round(sum(cell.values()), 5)
            comps[(n, he)] = cell
        hub = {x: round(sum(w * comps[(n, he)][x] for n, w in HUB_WEIGHTS.items()), 5)
               for x in ("MCE", "MCC", "MCL", "MGHG")}
        hub["LMP"] = round(sum(hub.values()), 5)
        comps[(HUB, he)] = hub
        for n in WEIM_ONLY:
            comps[(n, he)] = {"MCE": 0.0, "MCC": 0.0, "MCL": 0.0, "MGHG": 0.0, "LMP": 0.0}
    return {"comps": comps, "mu": mu, "mec": mec, "day": day}


SYNTHETIC_REASON = "a generated CAISO test world: its prices, constraints, bids and requirements are not real CAISO numbers"


def mark(root: Path) -> None:
    """Say that the archive at `root` is invented, in the shared way (`MarketData.synthetic_mark` reads this file's first line)."""
    root.mkdir(parents=True, exist_ok=True)
    (root / SYNTHETIC_FILE).write_text(SYNTHETIC_REASON + "\n")


def write_prices(root: Path, world: dict) -> None:
    mark(root)
    day = world["day"]
    ymd, span = _stamp(day)
    comps = world["comps"]
    ivs = [(he, 0, a, a + timedelta(hours=1)) for he, a in MO.hours(day)]
    keys = sorted({k for k, _ in comps})
    folder = {}
    for short, item in MO.ITEMS:
        rows = MO.lmp_rows(day, "DAM", keys, ivs, {(k, (he, 0)): v for (k, he), v in comps.items()}, item,
                           grp="ALL_APNODES")
        folder[f"{span}_PRC_LMP_DAM_{short}_v12.csv"] = _csv(MO.LMP_HEADER, rows)
    _zip(root / "dam-lmp-grp" / day.isoformat() / f"{span}_DAM_LMP_GRP_N_N_v12_csv.zip", folder)


def write_constraints(root: Path, world: dict) -> None:
    mark(root)
    day = world["day"]
    _, span = _stamp(day)
    stem = f"{span}_PRC_NOMOGRAM_DAM_20260930_13_41_07_v1"
    header = ["INTERVALSTARTTIME_GMT", "INTERVALENDTIME_GMT", "OPR_DT", "OPR_HR", "OPR_INTERVAL", "OPR_TYPE",
              "MARKET_RUN_ID", "NOMOGRAM_ID_XML", "NOMOGRAM_ID", "CONSTRAINT_CAUSE", "PRC", "GROUP"]
    rows = []
    hours = dict(MO.hours(day))
    for (key, he), v in sorted(world["mu"].items(), key=lambda kv: (kv[0][1], kv[0][0])):
        if not v:
            continue
        cid, cause = key.split("|")
        a = hours[he]
        rows.append([MO.gmt(a), MO.gmt(a + timedelta(hours=1)), day.isoformat(), he, 0, "Hourly", "DAM", cid, cid, cause,
                     MO.num(v), 1])
    _zip(root / "dam-nomogram" / day.isoformat() / f"{stem}.zip", {f"{stem}.csv": _csv(header, rows)})


# ---- E2: masked offers with a known merit order -------------------------------------------------------------------
RES = (("900001", "800001", "GENERATOR", ((200, 20.0), (400, 26.0))),
       ("900001", "800002", "GENERATOR", ((300, 32.0),)),
       ("900002", "800003", "GENERATOR", ((250, 45.0),)),
       ("900002", "800004", "GENERATOR", ((200, 60.0),)),
       ("900003", "800005", "GENERATOR", ((150, 80.0),)),
       ("900004", "800006", "INTERTIE", ((100, 50.0),)))
BAAS = ("CISO", "PACE", "PACW", "PGE")
SHAPE = (0.8, 0.8, 0.7, 0.7, 0.7, 0.8, 0.95, 1.0, 1.05, 1.0, 1.0, 1.0, 1.0, 1.05, 1.1, 1.2, 1.3, 1.4, 1.5, 1.4, 1.2, 1.0,
         0.9, 0.85)
LOAD_SHARE = {"CISO": 0.6, "PACE": 0.2, "PACW": 0.15, "PGE": 0.05}
TOTAL = 800.0  # MW at shape 1
SCARCE_HE = 19  # demand above every offer: the balance relaxes and the pricing run prices it


def merit(demand: float) -> float:
    """The MEC a merit-order clearing of the stack gives (the offers' prices); the soft cap when short."""
    steps = sorted([(p, b - a) for _, _, _, pts in RES for a, (b, p) in zip([0] + [x[0] for x in pts], pts)],
                   key=lambda s: s[0])
    left = demand
    for p, w in steps:
        if left <= w + 1e-9:
            return p
        left -= w
    return 1000.0


PUB_START = {"800003": 50.0}  # a curve published from its minimum, not from 0 MW (most real curves start above 0)


def published(blocks, start: float = 0.0) -> tuple[tuple[float, float], ...]:
    """The points PUB_BID publishes for a step curve given as blocks `((end MW, price), ...)` from 0 MW: each point
    starts a segment and the last pair closes the curve at its maximum, priced like the last segment (Tariff App. A,
    "Energy Bid Curve": up to 10 segments defined by 11 pairs of MW and $/MWh, so the last pair repeats the last
    price). `start` is the first point's MW (the minimum it is offered from); the MW below it
    is priced at the first segment, as E2 reads it."""
    ends = [b for b, _ in blocks]
    prices = [p for _, p in blocks]
    return ((start, prices[0]), *zip(ends[:-1], prices[1:]), (ends[-1], prices[-1]))


def _curve_rows(day: date, sc: str, res: str, rtype: str, product: str, points, hours=None) -> list[list]:
    loc = lambda t: t.astimezone(MO.PT).strftime("%Y-%m-%dT%H:%M:%S")  # noqa: E731
    sd = f"{day.isoformat()} 00:00:00.0"
    rows = []
    for he, a in MO.hours(day):
        if hours is not None and he not in hours:
            continue
        b = a + timedelta(hours=1)
        for x, price in points:
            rows.append([loc(a), loc(b), MO.gmt(a), MO.gmt(b), sd, "DAM", rtype, sc, res, "", "", "", "", "", "", "",
                         product, "", loc(a), loc(b), MO.gmt(a), MO.gmt(b), MO.num(x), MO.num(price), "", "BIDPRICE",
                         "", ""])
    return rows


def bid_rows(day: date, extra=()) -> list[list]:
    """PUB_BID rows of the known stack `RES`, in the published shape (`published`), then `extra`: `(sc, resource,
    resource type, product, points as published, hours or None for all)` written as given."""
    header = MO_BID_HEADER
    rows = []
    for sc, res, rtype, pts in RES:
        rows += _curve_rows(day, sc, res, rtype, "EN", published(pts, PUB_START.get(res, 0.0)))
    for sc, res, rtype, product, points, hours in extra:
        rows += _curve_rows(day, sc, res, rtype, product, points, hours)
    return header, rows


MO_BID_HEADER = ["STARTTIME", "STOPTIME", "STARTTIME_GMT", "STOPTIME_GMT", "STARTDATE", "MARKET_RUN_ID", "RESOURCE_TYPE",
                 "SCHEDULINGCOORDINATOR_SEQ", "RESOURCEBID_SEQ", "TIMEINTERVALSTART", "TIMEINTERVALEND",
                 "TIMEINTERVALSTART_GMT", "TIMEINTERVALEND_GMT", "PRODUCTBID_DESC", "PRODUCTBID_MRID",
                 "MARKETPRODUCT_DESC", "MARKETPRODUCTTYPE", "SELFSCHEDMW", "SCH_BID_TIMEINTERVALSTART",
                 "SCH_BID_TIMEINTERVALSTOP", "SCH_BID_TIMEINTERVALSTART_GMT", "SCH_BID_TIMEINTERVALSTOP_GMT",
                 "SCH_BID_XAXISDATA", "SCH_BID_Y1AXISDATA", "SCH_BID_Y2AXISDATA", "SCH_BID_CURVETYPE",
                 "MINEOHSTATEOFCHARGE", "MAXEOHSTATEOFCHARGE"]


def load_mw(he: int) -> dict[str, float]:
    return {b: TOTAL * LOAD_SHARE[b] * SHAPE[(he - 1) % 24] for b in BAAS}


def market_world(day: date = DAY, scarcity: bool = True):
    """The truth of E2: per (area, he): demand, generation (= demand; no exports), MEC from the merit order, and the
    scarcity hour priced at the soft cap."""
    truth = {}
    for he, _ in MO.hours(day):
        d = load_mw(he)
        total = sum(d.values())
        if scarcity and he == SCARCE_HE:
            total = 1700.0  # beyond the stack's 1,400 MW
            d = {b: total * LOAD_SHARE[b] for b in BAAS}
        lam = merit(total) if not (scarcity and he == SCARCE_HE) else 1000.0
        truth[he] = {"demand": d, "total": total, "lam": lam, "generation": {b: d[b] for b in BAAS}}
    return {"day": day, "hours": truth}


AS_REQ_HEADER = ["INTERVALSTARTTIME_GMT", "INTERVALENDTIME_GMT", "OPR_DT", "OPR_HR", "OPR_INTERVAL", "ANC_TYPE",
                 "ANC_REGION", "MARKET_RUN_ID", "XML_DATA_ITEM", "MW", "GROUP"]
AS_REQ_ITEMS = {"RU": "RU_REQ_MIN_MW", "RD": "RD_REQ_MIN_MW", "SR": "SP_REQ_MIN_MW", "NR": "NS_REQ_MIN_MW"}


def write_as_req(root: Path, day: date, mw: dict[str, float] | None = None, region: str = "AS_CAISO_EXP") -> None:
    """`AS_REQ` DAM: one minimum per product code and hour in `region`, `mw` by code (0 MW where not given: a
    published zero requirement, so E2 knows the hour needs no reserve rather than not knowing)."""
    _, span = _stamp(day)
    rows = []
    for he, a in MO.hours(day):
        b = a + timedelta(hours=1)
        for code, item in AS_REQ_ITEMS.items():
            rows.append([MO.gmt(a), MO.gmt(b), day.isoformat(), he, 0, code, region, "DAM", item,
                         MO.num((mw or {}).get(code, 0.0)), 1])
    stem = f"{span}_AS_REQ_DAM_20260930_13_00_00_v1"
    _zip(root / "dam-as-req" / day.isoformat() / f"{stem}.zip", {f"{stem}.csv": _csv(AS_REQ_HEADER, rows)})


def write_market(root: Path, w: dict, *, slrs: bool = True, as_req: bool = True, extra=()) -> None:
    """The E2 world's files; `extra` adds published curves to PUB_BID (`bid_rows`). `as_req` writes a published
    zero reserve requirement (`write_as_req`); `write_reserves` replaces it with real ones."""
    mark(root)
    day = w["day"]
    _, span = _stamp(day)
    if as_req:
        write_as_req(root, day)
    header, rows = bid_rows(day, extra)
    _zip(root / "pub-bid-dam" / day.isoformat() / f"{span}_PUB_DAM_GRP_N_N_v3_csv.zip",
         {f"{span}_PUB_BID_DAM_v3.csv": _csv(header, rows)})
    # the demand forecast (SLD_FCST DAM), one row per BAA and hour; CISO under its published TAC name
    stem = f"{span}_SLD_FCST_DAM_20260930_09_12_40_v1"
    hdr = ["INTERVALSTARTTIME_GMT", "INTERVALENDTIME_GMT", "LOAD_TYPE", "OPR_DT", "OPR_HR", "OPR_INTERVAL",
           "MARKET_RUN_ID", "TAC_AREA_NAME", "LABEL", "XML_DATA_ITEM", "POS", "MW", "EXECUTION_TYPE", "GROUP"]
    fr, sl = [], []
    for he, a in MO.hours(day):
        b = a + timedelta(hours=1)
        for area, mw in w["hours"][he]["demand"].items():
            tac = "CA ISO-TAC" if area == "CISO" else area
            fr.append([MO.gmt(a), MO.gmt(b), 1, day.isoformat(), he, 0, "DAM", tac, "Demand Forecast Day Ahead",
                       "SYS_FCST_DA_MW", 3.8, MO.num(mw), "DAM", 1])
            gen = mw if he != SCARCE_HE else w["hours"][he]["generation"][area]
            for item, val in (("ISO_TOT_GEN_MW", gen), ("ISO_TOT_IMP_MW", 0.0), ("ISO_TOT_EXP_MW", 0.0)):
                sl.append([MO.gmt(a), MO.gmt(b), day.isoformat(), he, 0, tac, "DAM", item, MO.num(val), 1])
    _zip(root / "load-forecast-dam" / day.isoformat() / f"{stem}.zip", {f"{stem}.csv": _csv(hdr, fr)})
    if slrs:
        stem = f"{span}_ENE_SLRS_DAM_20260930_13_00_00_v1"
        hdr = ["INTERVALSTARTTIME_GMT", "INTERVALENDTIME_GMT", "OPR_DT", "OPR_HR", "OPR_INTERVAL", "TAC_AREA_NAME",
               "MARKET_RUN_ID", "XML_DATA_ITEM", "MW", "GROUP"]
        _zip(root / "dam-slrs" / day.isoformat() / f"{stem}.zip", {f"{stem}.csv": _csv(hdr, sl)})
    # the published MEC, per BAA, one node per BAA, in the DAM price file
    comps = {}
    nodes = {"CISO": "ALDER_1_N001", "PACE": "PACE_SYN_1", "PACW": "PACW_SYN_1", "PGE": "PGE_SYN_1"}
    for he, _ in MO.hours(day):
        for area, node in nodes.items():
            e = w["hours"][he]["lam"]
            comps[(node, he)] = {"MCE": e, "MCC": 0.0, "MCL": 0.0, "MGHG": 0.0, "LMP": e}
    write_prices(root, {"day": day, "comps": comps})


RES_PRICE = {"RU": 3.0, "SR": 2.0}  # the only reserve bids, so these are the clearing prices (nothing scarce)


def write_reserves(root: Path, w: dict) -> None:
    """AS requirements, the published AS prices, and masked reg-up and spin bids (they clear nothing else)."""
    mark(root)
    day = w["day"]
    _, span = _stamp(day)
    prc_hdr = ["INTERVALSTARTTIME_GMT", "INTERVALENDTIME_GMT", "OPR_DT", "OPR_HR", "OPR_INTERVAL", "OPR_TYPE", "ANC_TYPE",
               "ANC_REGION", "MARKET_RUN_ID", "XML_DATA_ITEM", "MW", "GROUP"]
    write_as_req(root, day, {"RU": 30.0, "SR": 40.0})  # reg-down and non-spin published at 0 MW
    prc = []
    for he, a in MO.hours(day):
        b = a + timedelta(hours=1)
        for code, item in (("RU", "RU_CLR_PRC"), ("SR", "SP_CLR_PRC")):
            prc.append([MO.gmt(a), MO.gmt(b), day.isoformat(), he, 0, "Hourly", code, "AS_CAISO_EXP", "DAM", item,
                        MO.num(RES_PRICE[code]), 1])
    stem = f"{span}_PRC_AS_DAM_20260930_13_45_22_v1"
    _zip(root / "dam-as-prices" / day.isoformat() / f"{stem}.zip", {f"{stem}.csv": _csv(prc_hdr, prc)})
    # the bids: appended to PUB_BID as RU and SR curves of the same masked resources, 100 MW each in the published
    # shape; on the $80 resource, which never runs for energy here: no opportunity cost in the reserve price
    header, rows = bid_rows(day, tuple(("900003", "800005", "GENERATOR", product, published(((100.0, RES_PRICE[product]),)),
                                        None) for product in ("RU", "SR")))
    _zip(root / "pub-bid-dam" / day.isoformat() / f"{span}_PUB_DAM_GRP_N_N_v3_csv.zip",
         {f"{span}_PUB_BID_DAM_v3.csv": _csv(header, rows)})


def fleet_rows():
    from chatlmp_markets.backcast import FleetUnit

    return tuple(FleetUnit(f"u{i}", "eia860", 100.0, b) for i, b in enumerate(("CISO", "CISO", "CISO", "PACE", "PACW", "PGE")))
