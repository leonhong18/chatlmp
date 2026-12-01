"""A synthetic PJM world with a known answer, written in PJM's exact file formats, for the back-cast ladder.

Nothing here is copied from a PJM file's contents: stations, pnodes, constraints, shift factors, offers and demand are
invented (the model workbooks' title dates are the posting dates the tables cite). `write(root)` puts the
Data Miner CSVs and the model workbooks in `root` (one folder, the provider's plain-export layout) and returns the
truth:
- **E0, E1:** per pnode and hour, energy + congestion + loss, with congestion = -sum(SF * mu) and loss = -l * energy from
  known SF (`truth.sf`) and l (`truth.loss`); hubs, a zone and an interface are recomputed from their factors.
- **E2:** a masked stack whose commitment is a priority list (`truth.on`), and each hour's system energy price known by
  hand, from a plain merit-order clearing here, independent of the solver (`hour_prices`): the pricing run with the
  fast-start units at their composite offers ($145 and $150 in a unit's first committed hour, $85 and $100 after it),
  and the dispatch run at their incremental offers.

The composite offers follow M11 §2.7.1 and §5.2.7.2 (day ahead: start-up / economic max over one hour, carried only
during that one-hour minimum run time, + no-load / economic max): CT1 70 + 7200/120 + 1800/120 = 145, then 70 + 15 =
85; CT2 85 + 5000/100 + 1500/100 = 150, then 85 + 15 = 100. A unit on in a day's first hour counts as starting then.
"""
from __future__ import annotations

import csv
import io
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import xlsx_writer  # noqa: E402

from chatlmp_markets.data import SYNTHETIC_FILE  # noqa: E402
from chatlmp_pjm.data.dataminer import FEEDS  # noqa: E402

SYNTHETIC_REASON = "an invented PJM world for the back-cast tests (tests/fixtures/backcast_world.py); no value is PJM's"
EPT =ZoneInfo("America/New_York")
UTC = timezone.utc
# Before the document-dated rows of the tables, so the structural backfill is exercised, and weekdays.
DAYS = (date(2026, 8, 4), date(2026, 8, 5), date(2026, 8, 6))
CODES_PREFIX = "M2"

# pnodes: (id, name, type, zone, kv)
PNODES = [(5000001, "ALVORIX 138 KV T1", "LOAD", "AECO", "138 KV"), (5000002, "BRAMLEY 230 KV G1", "GEN", "PSEG", "230 KV"),
          (5000003, "CANTON 500 KV G2", "GEN", "AECO", "500 KV"), (5000004, "DORVEX 138 KV T2", "LOAD", "AECO", "138 KV"),
          (5000005, "ELGIN 230 KV T3", "LOAD", "PSEG", "230 KV"), (5000006, "FENDRIX 345 KV T4", "LOAD", "PSEG", "345 KV"),
          (5000007, "GRAVLIX 138 KV G3", "GEN", "AECO", "138 KV"), (5000008, "HOLBROOK 230 KV T5", "LOAD", "PSEG", "230 KV")]
# aggregates: id, Market location, published type, name, {member index: factor}
# Invented pricing-point ids; the names are the tables' hub, zone and interface names, which is how the package finds
# them (`chatlmp_pjm.locations`).
HUBS = {7000101: ("hub.ALPHA", "ALPHA HUB", {0: 0.5, 1: 0.3, 2: 0.2}),
        7000102: ("hub.BRAVO", "BRAVO HUB", {3: 0.6, 4: 0.4})}
ZONE_ID, ZONE = 7000001, ("zone.AECO", "AECO", {0: 0.25, 3: 0.75})
IFACE_ID, IFACE = 7000201, ("interface.MISO", "MISO", {5: 0.7, 6: 0.3})

N, K = len(PNODES), 3
SF = np.array([[0.20, -0.05, 0.10], [-0.10, 0.25, 0.02], [0.05, 0.15, -0.20], [0.12, 0.08, 0.04],
               [-0.15, -0.02, 0.18], [0.30, -0.12, -0.06], [-0.08, 0.20, 0.09], [0.04, 0.03, -0.15]])
LOSS = np.array([0.012, -0.018, 0.004, 0.021, -0.009, 0.015, -0.006, 0.002])
CONSTRAINTS = [("ALVORIX-DORVEX 138 KV", "BASE CASE"), ("CANTON XFMR 1", "L500.ELGIN-HOLBROOK"),
               ("BRAMLEY-FENDRIX 230 KV", "L345.GRAVLIX")]
HE_DEMAND = [980.5, 940.2, 915.8, 905.3, 925.7, 985.1, 1105.4, 1225.9, 1312.6, 1358.3, 1398.7, 1425.2, 1441.8, 1460.4,
             1472.9, 1488.3, 1503.6, 1590.2, 1745.5, 1610.8, 1482.7, 1367.1, 1205.6, 1060.9]
RESERVE_REQ = 150.0  # the synchronized requirement; its curve's second step clears 190 MW more ($300), always met here


# ---- the masked stack ---------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Unit:
    code: str
    blocks: tuple[tuple[float, float], ...]  # cumulative (MW, $/MWh)
    eco_min: float
    no_load: float
    start: float
    min_run: float
    fast: bool = False

    @property
    def eco_max(self) -> float:
        return self.blocks[-1][0]

    @property
    def commit_cap(self) -> float:
        """What it adds to the capacity the priority list counts: its MW below the headroom block."""
        return max(mw for mw, price in self.blocks if price < HEADROOM_PRICE)


# Each base unit's last block, at $990, never clears: it gives committed units headroom, so the reserve row (with the
# curve's $300 second step on 190 MW above the requirement) is always met and leaves the energy price alone.
HEADROOM_PRICE = 990.0
UNITS = (
    Unit("M20001", ((200, 22.0), (400, 28.0), (700, HEADROOM_PRICE)), 200, 500, 6000, 8),
    Unit("M20002", ((175, 24.0), (350, 30.0), (650, HEADROOM_PRICE)), 175, 450, 5500, 8),
    Unit("M20003", ((150, 31.0), (300, 36.0), (600, HEADROOM_PRICE)), 100, 400, 4000, 6),
    Unit("M20004", ((125, 38.0), (250, 44.0), (550, HEADROOM_PRICE)), 80, 350, 3500, 6),
    Unit("M20005", ((200, 52.0), (500, HEADROOM_PRICE)), 50, 200, 2500, 4),
    Unit("M20006", ((120, 70.0),), 0, 1800, 7200, 1, True),  # CT1: composite $145 day ahead
    Unit("M20007", ((100, 85.0),), 0, 1500, 5000, 1, True),  # CT2: composite $150
    Unit("M20008", ((60, 900.0),), 0, 0, 0, 4),  # the scarcity offer
)


def code(u: Unit, prefix: str) -> str:
    """A unit's code under another masking (the identity tests relabel them)."""
    return u.code.replace(CODES_PREFIX, prefix, 1)


def composite(u: Unit, starting: bool = True) -> float:
    """The day-ahead composite offer: the start-up only in the unit's first committed hour (M11 §5.2.7.2)."""
    return u.blocks[0][1] + (u.start / u.eco_max if starting else 0.0) + u.no_load / u.eco_max


def commitment(demand: float) -> frozenset[str]:
    """The priority-list commitment: units in merit order until their MW below the headroom block cover the demand."""
    on: list[str] = []
    cap = 0.0
    for u in UNITS:
        if cap >= demand:
            break
        on.append(u.code)
        cap += u.commit_cap
    return frozenset(on)


def hour_prices(demand: float, on: frozenset[str], before: frozenset[str] = frozenset()) -> tuple[float, float]:
    """(pricing-run price, dispatch-run price): the marginal block of a merit-order fill above the committed floors,
    fast-start units at their composite offer in the pricing run (relaxed, so no floor; with the start-up only when the
    unit was not on in the hour `before`) and at their increment in the dispatch run. Independent of the clearing
    core."""
    def clear(pricing: bool) -> float:
        floor = 0.0
        blocks: list[tuple[float, float]] = []
        for u in UNITS:
            if u.code not in on:
                continue
            if u.fast and pricing:
                blocks.append((u.eco_max, composite(u, starting=u.code not in before)))
                continue
            floor += u.eco_min
            prev = u.eco_min
            for mw, price in u.blocks:
                if mw > prev:
                    blocks.append((mw - prev, price))
                    prev = mw
        rest = demand - floor
        for width, price in sorted(blocks, key=lambda b: b[1]):
            if rest <= width + 1e-9:
                return price
            rest -= width
        raise AssertionError(f"demand {demand} exceeds the committed supply")

    return clear(True), clear(False)


# ---- the truth ------------------------------------------------------------------------------------------------------
@dataclass
class Truth:
    days: tuple[date, ...]
    sf: np.ndarray
    loss: np.ndarray
    smp: dict[tuple[date, int], float] = field(default_factory=dict)
    dispatch_smp: dict[tuple[date, int], float] = field(default_factory=dict)
    on: dict[date, dict[int, dict[tuple[str, int], bool]]] = field(default_factory=dict)
    mu: dict[tuple[date, int], np.ndarray] = field(default_factory=dict)


def mu_at(day_index: int, he: int) -> np.ndarray:
    """Shadow prices by hour: nothing binds before HE7 (uncongested hours), and each constraint binds in a pattern that
    identifies it."""
    if he < 7:
        return np.zeros(K)
    x = he + 3.0 * day_index
    return np.array([8.0 + 3.0 * (x % 5), 12.0 + 2.0 * (x % 7) if he % 2 else 0.0, 15.0 + 4.0 * (x % 3) if he % 3 else 0.0])


def us(t: datetime) -> str:
    h = t.hour % 12 or 12
    return f"{t.month}/{t.day}/{t.year} {h}:{t.minute:02d}:{t.second:02d} {'AM' if t.hour < 12 else 'PM'}"


def stamp(stem: str, t: datetime, out: dict) -> None:
    out[f"{stem}_utc"] = us(t.replace(tzinfo=None))
    out[f"{stem}_ept"] = us(t.astimezone(EPT).replace(tzinfo=None))


def begins(day: date, seconds: int = 3600) -> list[datetime]:
    start = datetime(day.year, day.month, day.day, tzinfo=EPT).astimezone(UTC)
    end = datetime.combine(day + timedelta(days=1), datetime.min.time(), EPT).astimezone(UTC)
    out, t = [], start
    while t < end:
        out.append(t)
        t += timedelta(seconds=seconds)
    return out


def table_text(feed: str, rows: list[dict]) -> str:
    header = list(FEEDS[feed].fields)
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(header)
    for r in rows:
        w.writerow([r.get(h, "") for h in header])
    return buf.getvalue()


def rounded(x) -> float:
    return round(float(x), 2)


# ---- the files -------------------------------------------------------------------------------------------------------
def lmp_rows(feed: str, day: date, day_index: int, sfx: str, smp: dict) -> list[dict]:
    spec = FEEDS[feed]
    rows = []
    seconds = spec.seconds or 3600
    for i_t, t in enumerate(begins(day, seconds)):
        h = i_t // (3600 // seconds) + 1  # a five-minute interval has its hour's prices and shadow prices
        energy = smp[(day, h)]
        mu = mu_at(day_index, h)
        congestion = -SF @ mu
        loss = -LOSS * energy
        comp = {i: (rounded(energy), rounded(congestion[i]), rounded(loss[i])) for i in range(N)}

        def row(pid: int, name: str, typ: str, zone: str, kv: str, c: tuple[float, float, float]) -> dict:
            r = {"pnode_id": str(pid), "pnode_name": name, "type": typ, "zone": zone, "voltage": kv, "equipment": "T1",
                 f"system_energy_price_{sfx}": f"{c[0]:.2f}", f"congestion_price_{sfx}": f"{c[1]:.2f}",
                 f"marginal_loss_price_{sfx}": f"{c[2]:.2f}", f"total_lmp_{sfx}": f"{sum(c):.2f}",
                 "row_is_current": "TRUE", "version_nbr": "1"}
            stamp("datetime_beginning", t, r)
            return r

        for i, (pid, name, typ, zone, kv) in enumerate(PNODES):
            rows.append(row(pid, name, typ, zone, kv, comp[i]))
        for pid, (_, hname, ms) in HUBS.items():
            rows.append(row(pid, hname, "HUB", "", "", _weighted(comp, ms)))
        rows.append(row(ZONE_ID, ZONE[1], "ZONE", "", "", _weighted(comp, ZONE[2])))
        rows.append(row(IFACE_ID, IFACE[1], "INTERFACE", "", "", _weighted(comp, IFACE[2])))
    return rows


def _weighted(comp, ms):
    return tuple(rounded(sum(f * comp[i][c] for i, f in ms.items())) for c in range(3))


def mv_rows(day: date, day_index: int, seconds: int) -> list[dict]:
    rows = []
    for h, t in enumerate(begins(day, seconds), start=1):
        mu = mu_at(day_index, (h - 1) // (3600 // seconds) + 1)
        for k, value in enumerate(mu):
            if value:
                r = {"monitored_facility": CONSTRAINTS[k][0], "contingency_facility": CONSTRAINTS[k][1],
                     "shadow_price": f"{value:.2f}"}
                stamp("datetime_beginning", t, r)
                stamp("datetime_ending", t + timedelta(seconds=seconds), r)
                rows.append(r)
    return rows


def write(root: Path, days: tuple[date, ...] = DAYS, prefix: str = CODES_PREFIX) -> Truth:
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    (root / SYNTHETIC_FILE).write_text(SYNTHETIC_REASON + "\n", encoding="utf-8")
    tr = Truth(days, SF, LOSS)
    lmp_da, mv_da, offers, dmd, res = [], [], [], [], []
    for d, day in enumerate(days):
        ons: dict[int, dict] = {}
        before: frozenset[str] = frozenset()  # the day before is not read: a unit on in the first hour starts then
        for h, t in enumerate(begins(day), start=1):
            demand = HE_DEMAND[(h - 1) % len(HE_DEMAND)]
            on = commitment(demand)
            tr.smp[(day, h)], tr.dispatch_smp[(day, h)] = hour_prices(demand, on, before)
            before = on
            tr.mu[(day, h)] = mu_at(d, h)
            ons[h] = {(code(u, prefix), 0): u.code in on for u in UNITS}
            for u in UNITS:
                r = {"unit_code": code(u, prefix), "bid_slope_flag": "N", "no_load_cost": f"{u.no_load:.2f}",
                     "cold_start_cost": f"{u.start * 1.5:.2f}", "inter_start_cost": f"{u.start * 1.2:.2f}",
                     "hot_start_cost": f"{u.start:.2f}", "max_daily_starts": "2", "min_runtime": f"{u.min_run:g}",
                     "max_ecomax": f"{u.eco_max:g}", "min_ecomax": f"{u.eco_max:g}", "avg_ecomax": f"{u.eco_max:g}",
                     "max_ecomin": f"{u.eco_min:g}", "min_ecomin": f"{u.eco_min:g}", "avg_ecomin": f"{u.eco_min:g}"}
                for j, (mw, price) in enumerate(u.blocks, start=1):
                    r[f"mw{j}"] = f"{mw:g}"
                    r[f"bid{j}"] = f"{price:.2f}"
                stamp("bid_datetime_beginning", t, r)
                offers.append(r)
            r = {"area": "PJM_RTO", "hrly_da_demand_bid": f"{demand:.1f}"}
            stamp("datetime_beginning", t, r)
            dmd.append(r)
            for service, mcp, req in (("SR", 4.0 + h / 10.0, RESERVE_REQ), ("PR", 1.0, 225.0)):
                r = {"locale": "PJM_RTO", "service": service, "mcp": f"{mcp:.2f}", "mcp_capped": f"{mcp:.2f}",
                     "as_req_mw": f"{req:.1f}", "total_mw": f"{req + 190.0:.1f}", "as_mw": f"{req + 190.0:.1f}"}
                stamp("datetime_beginning", t, r)
                res.append(r)
        tr.on[day] = ons
        lmp_da += lmp_rows("da_hrl_lmps", day, d, "da", tr.smp)
        mv_da += mv_rows(day, d, 3600)
    rows = {"da_hrl_lmps": lmp_da, "da_marginal_value": mv_da, "energy_market_offers": offers, "hrl_dmd_bids": dmd,
            "da_reserve_market_results": res,
            "rt_hrl_lmps": lmp_rows("rt_hrl_lmps", days[0], 0, "rt", tr.smp),
            "rt_fivemin_hrl_lmps": lmp_rows("rt_fivemin_hrl_lmps", days[0], 0, "rt", tr.smp),
            "rt_marginal_value": mv_rows(days[0], 0, 300)}  # five-minute, as PJM publishes it
    for feed, rs in rows.items():
        (root / f"{feed}.csv").write_text(table_text(feed, rs), encoding="utf-8", newline="")
    agg = [{"effective_date_ept": us(datetime(2026, 6, 1)), "terminate_date_ept": "", "agg_pnode_id": str(ZONE_ID),
            "agg_pnode_name": ZONE[1], "bus_pnode_id": str(PNODES[i][0]), "bus_pnode_name": PNODES[i][1],
            "bus_pnode_factor": f"{f:g}"} for i, f in ZONE[2].items()]
    (root / "agg_definitions.csv").write_text(table_text("agg_definitions", agg), encoding="utf-8", newline="")
    _model_files(root)
    return tr


def _model_files(root: Path) -> None:
    def pad(s: str) -> str:
        return s.ljust(8)

    bus = [[str(p[0]), p[3], pad(p[1].split()[0][:8]), p[4], "T1", p[2]] for p in PNODES]
    xlsx_writer.write(root / "lmp-bus-model.xlsx", "Sheet1",
                      [["Synthetic bus list, as of September 16, 2026"], [None],
                       ["Pnode ID", "Transmission Zone", "Substation", "Voltage", "Equipment", "Type"], *bus])
    rows = [["Synthetic hub list"], ["Dated September 16, 2026"], [None],
            ["Hub\nPnode ID", "Hub", "Hub Type", "Bus Pnode ID", "Station", "Voltage", "Equipment", "Factor", "Bus Type"]]
    for hid, (_, name, ms) in HUBS.items():
        for i, f in ms.items():
            p = PNODES[i]
            rows.append([hid, name, "HUB", p[0], pad(p[1].split()[0][:8]), pad(p[4]), "T1", f, p[2]])
    xlsx_writer.write(root / "lmp-hub-definitions.xlsx", "Hub_Definitions_09162026", rows)
    rows = [["Synthetic interface list", "", "", "", "", "", "", "", ""],
            ["Dated August 23, 2023", "", "", "", "", "", "", "", ""], [None],
            ["Aggregate\nPnode ID", "Aggregate", "Aggregate Type", "Bus\nPnode ID", "Station", "Voltage", "Bus Type", "Weight"]]
    for i, f in IFACE[2].items():
        p = PNODES[i]
        rows.append([IFACE_ID, IFACE[1], "INTERFACE", p[0], pad(p[1].split()[0][:8]), pad(p[4]), "EXT", f])
    xlsx_writer.write(root / "lmp-interface-definitions.xlsx", "Interface_Definitions_08232023", rows)


__all__ = ["DAYS", "Truth", "composite", "write"]
