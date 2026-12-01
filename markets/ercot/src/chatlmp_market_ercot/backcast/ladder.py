"""The DAM back-cast on the shared exactness ladder: which rungs run on your public reports, their bars, the run plans
and the scoreboard (`chatlmp_markets.backcast.score`).

| Rung | What | Here |
|---|---|---|
| E0 | the published prices decompose exactly | report-only here: how far HB_BUSAVG sits from System λ in hub-agree hours, the stand-in E2 uses on days with no published λ (NP4-190-CD or NP4-180-ER, NP4-523-CD). The exact identity (HB_BUSAVG = λ with no binding constraint) has little to test: the DAM binds constraints in nearly every hour. The bus-level E0 (NP4-183-CD bus LMPs, the hub bus lists of NP4-160-SG) is not built here |
| E1 | the network at the point | not built here (it fits shift factors from DAM bus LMPs and shadow prices, all ERCOT public reports) |
| E2 | the copper-plate re-clear | λ and the five MCPCs re-cleared from the 60-Day DAM Disclosure, dispatch against the awards |
| E3 | the nodal re-clear | **not available**: it needs ERCOT's binding constraints mapped onto the branches of a network model, and the public `ercot-osm` case carries no ERCOT station or bus identity to map them by |

The scoreboard is written under `<data>/market-ercot/backcast/` on your machine, with the notice (`reports.NOTICE`)
and what is known of ERCOT's terms (`reports.TERMS_NOTE`, unverified). Its figures are computed only from ERCOT's
public reports; publishing one is a deliberate step of your own, after reading ERCOT's current terms. Nothing here
publishes it.
"""
from __future__ import annotations

import datetime as dt
import json

import numpy as np
import pandas as pd

from chatlmp_markets.model import Rung

from .. import reports
from . import disclosure as D
from . import model as M

CITATION = ("Computed only from ERCOT public reports you downloaded (NP3-966-ER, NP4-190-CD/NP4-180-ER, NP4-523-CD, "
            "NP4-191-CD). " + reports.TERMS_NOTE)
E3_WHY = ("the nodal re-clear needs each published binding constraint (ERCOT station codes and contingency names) "
          "mapped onto a network model's branches, and each offer's settlement point placed on a bus; the public "
          "ercot-osm case is built from OpenStreetMap and EIA data and carries no ERCOT station or bus identity, and "
          "nothing in this package places ERCOT's stations on it")

RUNGS = (
    Rung("E0", "HB_BUSAVG against System λ in hub-agree hours (report-only)", "none: a stand-in's gap, measured",
         needs=("NP4-190-CD or NP4-180-ER", "NP4-523-CD")),
    Rung("E1", "held-out congestion residual", "not built here", needs=("NP4-183-CD", "NP4-191-CD", "NP4-160-SG"),
         config={"available": False, "why": "not built in this package (its inputs are ERCOT public reports)"}),
    Rung("E2", "copper-plate re-clear: System λ, the five MCPCs and dispatch",
         "λ median $0.05 and MAE $0.15 in hub-agree hours (against published λ, and against HB_BUSAVG where no λ is "
         "published); MCPC MAE $0.50; dispatch 0.5%",
         needs=("NP3-966-ER", "NP4-190-CD or NP4-180-ER", "NP4-523-CD (optional)"),
         config={"bars": {
             "lambda:published": {"stat": "median", "le": 0.05, "min_n": 24, "classes": ["uncongested"]},
             "lambda_mae:published": {"stat": "mae", "le": 0.15, "min_n": 24, "classes": ["uncongested"]},
             "lambda:hb_busavg": {"stat": "median", "le": 0.05, "min_n": 100, "classes": ["uncongested"]},
             "lambda_mae:hb_busavg": {"stat": "mae", "le": 0.15, "min_n": 100, "classes": ["uncongested"]},
             **{f"mcpc:{p}": {"stat": "mae", "le": 0.50, "min_n": 24} for p in D.PRODUCTS},
             # the mean of each hour's Σ|model − award| / Σ|award| over Generation Resources and ESRs
             "dispatch": {"stat": "mae", "le": 0.005, "min_n": 24}}}),
    Rung("E3", "nodal re-clear", "not available in the public package", config={"available": False, "why": E3_WHY}),
)

# λ against the published λ in every hour class is scored too, without a bar: in a congested hour the DAM's λ is not
# a copper plate's price, so that gap is congestion the copper plate leaves out, not an error of the re-clear.
METRICS = {"lambda:hb_busavg": ("lam", "hb_busavg"), "lambda_mae:hb_busavg": ("lam", "hb_busavg"),
           "lambda:published": ("lam", "pub_lambda"), "lambda_mae:published": ("lam", "pub_lambda"),
           **{f"mcpc:{p}": (f"mcpc_{p}", f"pub_mcpc_{p}") for p in D.PRODUCTS},
           "dispatch": "dispatch_share", "copper_plate:spp": "copper_mae", "frozen_hour:spp": "frozen_h_mae",
           "frozen_day:spp": "frozen_d_mae"}


# ---- plans ---------------------------------------------------------------------------------------------------------
def plan(kind: str = "sample", since: dt.date | None = None, until: dt.date | None = None) -> dict[dt.date, list[int]]:
    """Planned hours: `sample` (the shared documented sample, two consecutive days a month, every hour), `lambda` (every
    day with a package and a published System λ, every hour), `agree` (every hour whose five hubs agree within $0.10),
    `all`. `since`/`until` bound the Operating Days."""
    from chatlmp_markets.backcast import sample_days

    days = [d for d in D.operating_days() if (since is None or d >= since) and (until is None or d <= until)]
    if kind == "all":
        return {d: list(range(1, 25)) for d in days}
    if kind == "sample":
        return {d: list(range(1, 25)) for d in sample_days(days)}
    t = M.published_table()
    have = {pd.Timestamp(d) for d in days}
    if kind == "lambda":
        lam = t.dropna(subset=["pub_lambda"])
        return {ts.date(): list(range(1, 25)) for ts in sorted(set(lam.date) & have)}
    if kind == "agree":
        a = t[t.hub_range <= M.AGREE]
        out: dict[dt.date, list[int]] = {}
        for ts, he in zip(a.date, a.he):
            if ts in have:
                out.setdefault(ts.date(), []).append(int(he))
        return out
    raise ValueError(f"unknown plan {kind!r}: sample, lambda, agree or all")


# ---- scoring -------------------------------------------------------------------------------------------------------
def _with_shares(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    num = df.get("res_abs_gen", 0) + df.get("res_abs_esr", 0)
    den = df.get("res_award_gen", 0) + df.get("res_award_esr", 0)
    df["dispatch_share"] = np.where(den > 0, num / den, np.nan)
    return df


def e0_frame() -> pd.DataFrame:
    """E0's error rows (report-only) over every hour your files cover: HB_BUSAVG − published λ, by hour class."""
    t = M.published_table().dropna(subset=["hb_busavg", "pub_lambda"])
    if not len(t):
        return pd.DataFrame(columns=["rung", "metric", "hour_class", "error"])
    rows = t.assign(date=t.date.dt.date.astype(str), lam=np.nan, as_slack_mw=0.0)
    cls = [M.hour_class(r) for r in rows.to_dict("records")]
    return pd.DataFrame({"rung": "E0", "metric": "stand_in:HB_BUSAVG", "hour_class": cls,
                         "error": (t.hb_busavg - t.pub_lambda).to_numpy()})


def frame(variant: str = M.DEFAULT_VARIANT, days=None) -> tuple[pd.DataFrame, pd.DataFrame]:
    """(stored E2 rows of `variant` with their published columns now, the scoreboard's long error frame E0 + E2)."""
    from chatlmp_markets.backcast import from_rows

    rows = M.load(variant, days)
    parts = [e0_frame()]
    if len(rows):
        rows = _with_shares(rows)
        parts.append(from_rows(rows, "E2", METRICS, M.hour_class))
    return rows, pd.concat([p for p in parts if len(p)], ignore_index=True) if any(len(p) for p in parts) else \
        pd.DataFrame(columns=["rung", "metric", "hour_class", "error"])


def bars():
    from chatlmp_markets.backcast import bars_from_ladder

    return bars_from_ladder(RUNGS)


def scoreboard(variant: str = M.DEFAULT_VARIANT, days=None, write: bool = True):
    """The scoreboard of a variant's stored rows: shared `Scoreboard` (bars from `RUNGS`), plus a summary dict with
    the counts and what was not run, each carrying the notice. Written to
    `<data>/market-ercot/backcast/scoreboard-<variant>.{md,json}` when `write`."""
    from chatlmp_markets.backcast import score

    rows, fr = frame(variant, days)
    notes = [reports.NOTICE, CITATION] + [f"{r.id} not run: {r.config['why']}" for r in RUNGS
                                          if r.config.get("available") is False]
    sb = score(fr, M.MARKET, bars(), notes=notes)
    summary = {"notice": reports.NOTICE, "variant": variant, "days": int(rows.date.nunique()) if len(rows) else 0,
               "hours": int(len(rows)), "ok": sb.ok, "publishable": False, "citation": CITATION,
               "not_run": {r.id: r.config["why"] for r in RUNGS if r.config.get("available") is False}}
    if len(rows):
        opt = rows[rows.solve_status == "Optimal"] if "solve_status" in rows else rows
        summary["optimal_hours"] = int(len(opt))
        num = opt.get("res_abs_gen", 0) + opt.get("res_abs_esr", 0)
        den = opt.get("res_award_gen", 0) + opt.get("res_award_esr", 0)
        summary["dispatch_share_total"] = float(np.nansum(num) / np.nansum(den)) if np.nansum(den) > 0 else None
    if write:
        out = reports.WORK / "backcast"
        out.mkdir(parents=True, exist_ok=True)
        sb.write(out / f"scoreboard-{variant}.md", out / f"scoreboard-{variant}.json")
        (out / f"summary-{variant}.json").write_text(json.dumps(summary, indent=1, default=str))
    return sb, summary
