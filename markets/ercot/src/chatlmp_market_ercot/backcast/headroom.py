"""The inclusive/exclusive energy-AS link, inferred per resource from the disclosure history.

ERCOT does not publish whether a Resource's AS offers are inclusive or exclusive of its energy offer
(NP 4.4.9.3.1(1)(f)). It decides the headroom row: an inclusive offer shares the energy curve's MW, so energy + up-AS
<= min(HSL, top MW of the energy curve); an exclusive one may use capacity up to HSL. The disclosed awards tell them
apart only when they exceed the curve top: an On-Line hour with energy + up-AS > min(HSL, curve top) + 0.1 MW proves
the resource can use HSL ("hsl"). Everything else stays at the curve top ("curve"), which the awards obey in every
other On-Line row.

`build()` scans every Operating Day you have a package for and stores per-resource-day counts in
`<data>/market-ercot/backcast/headroom.parquet`. `flags(day)` leaves that day's own rows out, so a back-cast of a day never uses
that day's awards to set its own flags. The flags therefore depend on how many packages you have: fewer days, fewer
resources proven "hsl".
"""
from __future__ import annotations

import datetime as dt

import numpy as np
import pandas as pd

from .. import reports
from . import disclosure as D

PATH = reports.WORK / "backcast" / "headroom.parquet"
UP_COLS = [c for p in ("REGUP", "RRS", "ECRS", "NSPIN") for c in D.AWARD_COLS[p]]


def day_counts(od: dt.date) -> pd.DataFrame:
    """Per resource on one Operating Day: On-Line hours with up-AS, and hours above the curve top."""
    T = D.load(od, which={"gen", "esr"})
    out = []
    for tab in ("gen", "esr"):
        g = T[tab]
        if g.empty:
            continue
        Q, _ = D.curve(g)
        has = ~np.isnan(Q[:, 0])
        qmax = np.where(has, np.nanmax(np.where(np.isnan(Q), -np.inf, Q), axis=1), np.nan)
        up = sum(g[c].fillna(0).to_numpy(float) for c in UP_COLS if c in g)
        p = g["Awarded Quantity"].fillna(0).to_numpy(float)
        hsl = g["HSL"].to_numpy(float)
        if tab == "gen":
            on = has & ((p > 1e-6) | g["Start Up Hot"].isna().to_numpy())
        else:
            on = has & (g["Resource Status"].to_numpy() != "OUT")
        cap = np.minimum(hsl, qmax)
        m = on & (up > 0)
        exceed = m & (p + up > cap + 0.1)
        bind = m & (np.abs(p + up - cap) <= 0.1) & (qmax < hsl - 1.0)
        df = pd.DataFrame({"resource": g["Resource Name"].to_numpy()[m], "exceed": exceed[m], "bind": bind[m]})
        out.append(df.groupby("resource").agg(hours=("exceed", "size"), exceed=("exceed", "sum"),
                                              bind=("bind", "sum")).reset_index())
    d = pd.concat(out, ignore_index=True) if out else pd.DataFrame(columns=["resource", "hours", "exceed", "bind"])
    d.insert(0, "date", pd.Timestamp(od))
    return d


def _task(od_iso: str) -> pd.DataFrame:
    """Worker: parse the day if it is not cached yet, then count it."""
    return day_counts(dt.date.fromisoformat(od_iso))


def build(days=None, log=print, pool: bool = True) -> pd.DataFrame:
    """Count every day (or `days`) and write `PATH`. On the core's worker pool unless `pool` is False."""
    known = D.operating_days()  # the package index is built here, once, before workers read it
    days = list(days or known)
    tasks = [d.isoformat() for d in days]
    if pool:
        from chatlmp.engine import parallel as par

        parts = list(par.pool().map(_task, tasks, chunksize=4))
    else:
        parts = [_task(t) for t in tasks]
    out = pd.concat(parts, ignore_index=True)
    PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = PATH.with_name(f".{PATH.name}.tmp")
    out.to_parquet(tmp)
    tmp.replace(PATH)
    tot = out.groupby("resource")[["exceed", "bind"]].sum()
    log(f"headroom flags: {len(tot)} resources with up-AS, {int((tot.exceed > 0).sum())} proven 'hsl' over "
        f"{len(days)} days")
    return out


_COUNTS: tuple = (None, None)  # (file vintage, counts): re-read when `build()` rewrites the file


def flags(od: dt.date | None = None) -> dict[str, str]:
    """resource -> "hsl" | "curve", leaving out Operating Day `od`'s own rows. Empty without `PATH` (then the
    `inferred` variant equals `curve`; run `python -m chatlmp_market_ercot.backcast flags`)."""
    global _COUNTS
    try:
        st = PATH.stat()
    except OSError:
        return {}
    if _COUNTS[0] != (st.st_size, st.st_mtime_ns):
        _COUNTS = ((st.st_size, st.st_mtime_ns), pd.read_parquet(PATH))
    counts = _COUNTS[1]
    c = counts if od is None else counts[counts.date != pd.Timestamp(od)]
    ex = c.groupby("resource").exceed.sum()
    return {r: ("hsl" if v > 0 else "curve") for r, v in ex.items()}
