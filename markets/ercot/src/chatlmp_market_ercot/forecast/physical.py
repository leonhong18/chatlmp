"""The day-ahead physical simulation on the public `ercot-osm` case: each hour of an Operating Day dispatched by the
case's DC-OPF with that hour's forecasts, priced at its buses and read at ERCOT's hubs, beside the published DAM.

As of the 09:00 issue on the day before, like the price forecast:
- **load**: ERCOT's day-ahead load forecast for the hour (EIA-930 `Demand Forecast`, from the forecast tables), spread
  over the case's load buses in the proportions of its build hour;
- **wind and solar**: ERCOT's STWPF and STPPF, system-wide (NP4-732-CD or NP4-742-CD, NP4-737-CD or NP4-745-CD), from
  the newest posting at or before the issue; each fleet at that share of its nameplate, capped at 1, as the case's
  build sets its own hour;
- **everything else as the case was built**: EIA-860 units at the studio's fuel-based costs (no offers, no unit
  commitment, no ancillary services), the DC ties at the build hour's schedules, typical ratings by voltage class, no
  contingencies.

Hubs are `prices.HUB_REGIONS`, this package's approximation of ERCOT's hub definitions (the mean DC-OPF price of the
case's 345 kV buses in each hub's region), and HB_BUSAVG the mean over the four regional hubs' buses. The figures are
the case's own: they say how far a public network with typical parameters and a fuel-cost stack is from ERCOT's DAM,
not how ERCOT's network behaves. An hour whose DC-OPF relaxed branch limits at their penalty says how many in its
status, and the score counts those hours. Every score carries the case's notice and this package's.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd

from .. import reports
from ..prices import HUB_REGIONS, region_mask
from . import tables as TB

ISSUE_HOUR = 9  # 09:00 Central on the day before
REGIONAL = ("HB_HOUSTON", "HB_NORTH", "HB_SOUTH", "HB_WEST")
HUBS = REGIONAL + ("HB_PAN",)


def _root() -> Path:
    return reports.WORK / "forecast" / "physical"


def case_key(directory: Path) -> str:
    """The case build (its files' names, sizes and times) and this module's code, as one key for stored days."""
    h = hashlib.sha256(Path(__file__).read_bytes())
    for f in ("case.npz", "case.json"):
        st = (directory / f).stat()
        h.update(f"{f}|{st.st_size}|{st.st_mtime_ns}".encode())
    return h.hexdigest()[:12]


@lru_cache(maxsize=2)
def _case(directory: str):
    from chatlmp.engine.network import topology
    from chatlmp.model.case import BASE_KV, PD, PMAX

    from ..case import ErcotPublicProvider

    c = ErcotPublicProvider(Path(directory)).load()
    topo = topology(c)
    fuel = np.asarray(c.gen_fuel, dtype=object)
    lon, lat = np.asarray(c.bus_lon, float), np.asarray(c.bus_lat, float)
    hv = c.bus[:, BASE_KV] >= 300.0
    masks = {h: hv & region_mask(h, lon, lat) for h in HUBS}
    masks["HB_BUSAVG"] = np.zeros(len(lon), bool)
    for h in REGIONAL:
        masks["HB_BUSAVG"] |= masks[h]
    return {"case": c, "topo": topo, "pd0": c.bus[:, PD].copy(), "pmax0": c.gen[:, PMAX].copy(), "fuel": fuel,
            "nameplate": np.asarray(c.meta["pmax_nameplate"], float), "masks": masks}


def inputs(day: dt.date) -> dict:
    """The day's 24 hourly inputs as of the issue: load (MW), wind and solar forecasts (MW), and their postings."""
    issue = f"{(day - dt.timedelta(days=1)).isoformat()}T{ISSUE_HOUR:02d}:00:00"
    lf = pd.read_parquet(TB.TABLES / "load_forecast.parquet")
    x = lf[lf.date == pd.Timestamp(day)]
    load = np.full(24, np.nan)
    load[x.he.to_numpy(int) - 1] = x.mw.to_numpy(float)
    wind, wpub = reports.asof_column("wind", "STWPF_SYSTEM_WIDE", day, issue)
    solar, spub = reports.asof_column("solar", "STPPF_SYSTEM_WIDE", day, issue)
    return {"load": load, "wind": wind, "solar": solar, "wind_posted": wpub, "solar_posted": spub, "issue": issue}


def status_text(status: str, relaxed: int) -> str:
    """A solve's status as a user reads it: one that relaxed branch limits at their penalty says how many, never a
    plain "Optimal"."""
    return f"{status} only with {relaxed} branch limits relaxed at their penalty" if relaxed else status


def simulate(day: dt.date, directory: Path) -> pd.DataFrame:
    """Every hour of the day on the case: inputs, solve status, the case's λ (its reference bus price) and hub prices."""
    from chatlmp.engine.opf import OPFError, solve_dc_opf

    k = _case(str(directory))
    c, fuel = k["case"], k["fuel"]
    x = inputs(day)
    rows = []
    for h in range(24):
        row = {"date": day.isoformat(), "he": h + 1, "load_mw": x["load"][h], "wind_mw": x["wind"][h],
               "solar_mw": x["solar"][h], "wind_posted": x["wind_posted"], "solar_posted": x["solar_posted"]}
        if not np.isfinite([x["load"][h], x["wind"][h], x["solar"][h]]).all():
            rows.append(row | {"status": "no input"})
            continue
        pd_h = k["pd0"] * (x["load"][h] / k["pd0"].sum())
        pmax = k["pmax0"].copy()
        for f in ("wind", "solar"):
            m = fuel == f
            share = min(1.0, x[f][h] / max(k["nameplate"][m].sum(), 1.0))
            pmax[m] = k["nameplate"][m] * share
            row[f"{f}_share"] = share
        try:
            r = solve_dc_opf(c, k["topo"], pd=pd_h, pmax=pmax)
        except OPFError as e:
            rows.append(row | {"status": f"infeasible: {e}"[:200]})
            continue
        lmp = np.asarray(r.lmp, float)
        relaxed = int((np.asarray(r.violation) > 1e-6).sum())
        row |= {"status": status_text(r.status, relaxed), "solved": r.status == "Optimal", "lam": float(r.lam),
                "binding": int((np.asarray(r.mu) > 1e-6).sum()), "violated": relaxed}
        for hub, m in k["masks"].items():
            mm = m & np.isfinite(lmp)
            row[f"model_{hub}"] = float(lmp[mm].mean()) if mm.any() else np.nan
        rows.append(row)
    return pd.DataFrame(rows)


def _task(arg: tuple) -> tuple[str, pd.DataFrame]:
    day_iso, directory = arg
    return day_iso, simulate(dt.date.fromisoformat(day_iso), Path(directory))


def run(days, directory: Path | None = None, pool: bool = True, log=print) -> pd.DataFrame:
    """Simulate the days that have no stored result for this case and code
    (`<data>/market-ercot/forecast/physical/<key>/`), then
    return every asked day's rows."""
    from ..case import default_dir

    directory = Path(directory or default_dir())
    out = _root() / case_key(directory)
    out.mkdir(parents=True, exist_ok=True)
    todo = [d for d in days if not (out / f"{d.isoformat()}.parquet").is_file()]
    tasks = [(d.isoformat(), str(directory)) for d in todo]
    if pool and len(tasks) > 1:
        from chatlmp.engine import parallel as par

        results = par.pool().map(_task, tasks)
    else:
        results = map(_task, tasks)
    for n, (day_iso, df) in enumerate(results, 1):
        p = out / f"{day_iso}.parquet"
        tmp = p.with_name(f".{p.name}.{os.getpid()}.tmp")
        df.to_parquet(tmp, index=False)
        os.replace(tmp, p)
        if n % 5 == 0:
            log(f"  {n}/{len(tasks)} days")
    parts = [pd.read_parquet(out / f"{d.isoformat()}.parquet") for d in days if (out / f"{d.isoformat()}.parquet").is_file()]
    return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()


def score(rows: pd.DataFrame, gas: bool = True) -> dict:
    """The simulated hours against the published DAM hub prices, and every forecast method of the price board on the
    same hours: MAE per hub, the correlation of model and published hub prices hour by hour, and whether each hub's
    spread to HB_NORTH has the published sign."""
    from . import board

    m = TB.load_market(gas)
    bt = board.backtests(m, gas)
    from ..case import NOTICE as CASE_NOTICE

    if "solved" in rows:
        solved = rows["solved"].fillna(False).astype(bool)
    elif "status" in rows:
        solved = rows["status"] == "Optimal"
    else:  # no row at all (no day simulated): nothing solved
        solved = pd.Series(False, index=rows.index, dtype=bool)
    ok = rows[solved].copy()
    out: dict = {"notice": f"{CASE_NOTICE} {reports.NOTICE}", "hours": int(len(ok)),
                 "days": int(ok.date.nunique()) if len(ok) else 0, "unsolved_hours": int((~solved).sum()),
                 "hours_with_limits_relaxed": int((ok.violated > 0).sum()) if len(ok) else 0, "hubs": {},
                 "publishable": False, "citation": board.CITATION}
    if not len(ok):
        return out
    i = np.array([m.index(d) for d in ok.date])
    he = ok.he.to_numpy(int) - 1
    for hub in ("HB_BUSAVG",) + HUBS:
        pub = m.series[hub][i, he]
        obs = m.observed[hub][i, he]
        mod = ok[f"model_{hub}"].to_numpy(float)
        sel = obs & np.isfinite(mod)
        r = {"n": int(sel.sum()), "physical_mae": float(np.abs(mod - pub)[sel].mean()) if sel.any() else None,
             "physical_bias": float((mod - pub)[sel].mean()) if sel.any() else None,
             "correlation": float(np.corrcoef(mod[sel], pub[sel])[0, 1]) if sel.sum() > 2 else None}
        for meth, fc in bt["fc"][hub].items():
            f = fc[i, he]
            s2 = sel & np.isfinite(f)
            r[f"{meth}_mae"] = float(np.abs(f - pub)[s2].mean()) if s2.any() else None
        out["hubs"][hub] = r
    north_m, north_p = ok["model_HB_NORTH"].to_numpy(float), m.series["HB_NORTH"][i, he]
    signs = {}
    for hub in ("HB_HOUSTON", "HB_SOUTH", "HB_WEST", "HB_PAN"):
        sm = np.sign(ok[f"model_{hub}"].to_numpy(float) - north_m)
        sp = np.sign(m.series[hub][i, he] - north_p)
        sel = np.isfinite(sm) & np.isfinite(sp) & (sp != 0)
        signs[hub] = float((sm[sel] == sp[sel]).mean()) if sel.any() else None
    out["spread_sign_share"] = signs
    lam = m.series[TB.LAMBDA][i, he]
    sel = m.observed[TB.LAMBDA][i, he] & np.isfinite(ok.lam.to_numpy(float))
    out["lambda_vs_published"] = {"n": int(sel.sum()),
                                  "mae": float(np.abs(ok.lam.to_numpy(float) - lam)[sel].mean()) if sel.any() else None,
                                  "note": "the case's λ is its reference bus's price"}
    out["inputs"] = {"wind_share_mean": float(ok.wind_share.mean()), "solar_share_mean": float(ok.solar_share.mean()),
                     "binding_median": float(ok.binding.median()), "violated_median": float(ok.violated.median())}
    return out


def write_score(rows: pd.DataFrame, gas: bool = True) -> dict:
    s = score(rows, gas)
    p = reports.WORK / "forecast" / "physical-score.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(s, indent=1, default=str))
    return s
