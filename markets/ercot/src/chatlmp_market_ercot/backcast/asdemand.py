"""AS demand curves for the DAM back-cast (NP 4.4.12), from your own report files.

`curves(od)` returns, per hour and product, the demand segments the clearing LP buys against:
1. ERCOT's DAM ASDCs (NP4-212-CD, posted the day before the Operating Day), when you have that day's file;
2. otherwise curves rebuilt from the AS Plan and the AORDC fit. The plan comes from your NP4-33-CD file for the day,
   or from the yearly AS quantities workbook (NP3-783-M): `python -m chatlmp_market_ercot.backcast asplan <workbook>`
   turns it into `<data>/market-ercot/backcast/as_plan.parquet`.
Self-arranged quantities fill each curve first (NP 4.5.1(4)(d)): the curve is shifted left by the positive
self-arranged MW, and negative self-arranged MW are bought at the curve's highest price (NP 4.4.7.1.1(1)).

The rebuild's formulas (the MCL split, the AORDC fit, `rebuild` and `segments`) are the core's `chatlmp.engine.asdc`,
whose `AORDC` holds the four parameters of ERCOT's posted AORDC workbook, reproduced unmodified (ERCOT's content, under
its website Terms of Use, https://www.ercot.com/help/terms); this module adds the report readers and the plan.
"""
from __future__ import annotations

import datetime as dt
import io
import re
import zipfile
from functools import lru_cache

import pandas as pd

from chatlmp.engine.asdc import rebuild, segments

from .. import reports
from .disclosure import PRODUCTS, RTCB

PLAN_PATH = reports.WORK / "backcast" / "as_plan.parquet"
_TYPES = {"REGUP": "REGUP", "REGDN": "REGDN", "RRS": "RRS", "ECRS": "ECRS", "NSPIN": "NSPIN", "NSRS": "NSPIN"}


def _day_rows(family: str, od: dt.date) -> pd.DataFrame | None:
    """The rows of your daily file(s) of `family` that deliver on `od`: a file posted the day before first (the DAM's
    own), then one posted on the day, then two days before, the earliest posting first within a day. A file can hold
    the next Operating Day too (NP4-212-CD at month ends): only `od`'s rows are kept."""
    rank = {1: 0, 0: 1, 2: 2}

    def order(p):
        pub = reports.posted(p.name)
        lag = (od - dt.date.fromisoformat(pub[:10])).days if pub else 3
        return rank.get(lag, 3), pub or "", p.name
    for p in sorted((p for p in reports.files(family) if reports.posted(p.name) is None or _covers(p, od)), key=order):
        try:
            d = reports.read_table(p)
        except (zipfile.BadZipFile, ValueError, OSError):
            continue
        if "DeliveryDate" not in d:
            continue
        mine = pd.to_datetime(d.DeliveryDate.str.strip(), format="mixed").dt.date == od
        if mine.any():
            return d[mine.to_numpy()].reset_index(drop=True)
    return None


@lru_cache(maxsize=64)
def archived(od: dt.date) -> dict | None:
    """{he: {product: (Q, P) arrays}} from your NP4-212-CD file for the day, or None."""
    d = _day_rows("asdc", od)
    if d is None:
        return None
    d = d[d.RepeatedHourFlag.astype(str).str.strip() == "N"].drop_duplicates(["HourEnding", "ASType", "DemandCurvePoint"])
    d = d.assign(he=reports.hour_ending(d.HourEnding), pt=pd.to_numeric(d.DemandCurvePoint),
                 q=pd.to_numeric(d.Quantity), p=pd.to_numeric(d.Price))
    out: dict = {}
    for (he, t), g in d.groupby(["he", "ASType"]):
        g = g.sort_values("pt")
        out.setdefault(int(he), {})[_TYPES.get(t.strip(), t.strip())] = (g.q.to_numpy(float), g.p.to_numpy(float))
    return out


@lru_cache(maxsize=64)
def plan(od: dt.date) -> pd.DataFrame | None:
    """AS Plan, rows he 1..24 x columns PRODUCTS: your NP4-33-CD file for the day, else the yearly workbook table."""
    d = _day_rows("as_plan", od)
    if d is not None:
        d = d.assign(he=reports.hour_ending(d.HourEnding), product=d.AncillaryType.str.strip().map(_TYPES),
                     q=pd.to_numeric(d.Quantity))
        return d.pivot_table(index="he", columns="product", values="q", aggfunc="first").reindex(columns=list(PRODUCTS))
    if PLAN_PATH.exists():
        t = pd.read_parquet(PLAN_PATH)
        t = t[(t.year == od.year) & (t.month == od.month)]
        if len(t):
            return t.pivot_table(index="he", columns="product", values="mw", aggfunc="first").reindex(
                columns=list(PRODUCTS))
    return None


def build_plan(workbook: str, log=print) -> pd.DataFrame:
    """Turn ERCOT's yearly AS quantities workbook (NP3-783-M, 'ERCOT AS Quantities <year>*.xlsx', or the zip that holds
    it) into a tidy table: year, month, he, product, mw, written to `PLAN_PATH`."""
    src = workbook
    if str(workbook).endswith(".zip"):
        zf = zipfile.ZipFile(workbook)
        n = next(x for x in zf.namelist() if re.search(r"AS Quantities.*\.xlsx$", x))
        src = io.BytesIO(zf.read(n))
    sheets = pd.read_excel(src, sheet_name=None, header=None, engine="calamine")
    names = {"Regulation Up": "REGUP", "Regulation Down": "REGDN", "RRS": "RRS", "NSRS": "NSPIN", "ECRS": "ECRS"}
    rows = []
    for sname, df in sheets.items():
        m = re.match(r"(\d{4}) (Regulation Up|Regulation Down|RRS|NSRS|ECRS)$", sname.strip())
        if not m:
            continue
        year, prod = int(m.group(1)), names[m.group(2)]
        hdr = next(i for i in range(len(df)) if str(df.iat[i, 0]).strip() == "HE")
        months = [str(x)[:3] for x in df.iloc[hdr, 1:13]]
        for i in range(hdr + 1, hdr + 25):
            he = int(df.iat[i, 0])
            for k, mon in enumerate(months):
                rows.append((year, dt.datetime.strptime(mon, "%b").month, he, prod, float(df.iat[i, k + 1])))
    out = pd.DataFrame(rows, columns=["year", "month", "he", "product", "mw"])
    PLAN_PATH.parent.mkdir(parents=True, exist_ok=True)
    out.to_parquet(PLAN_PATH)
    log(f"AS plan: {len(out)} cells for {sorted(out.year.unique())}")
    return out


def curves(od: dt.date, sa_pos: pd.DataFrame | None = None, sa_neg: pd.DataFrame | None = None):
    """({he: {product: segments}}, source) or (None, reason)."""
    if od < RTCB:
        return None, "before RTC+B the DAM bought the AS Plan as fixed quantities (no ASDCs)"
    pts = archived(od)
    src = "NP4-212-CD"
    if pts is None:
        pl = plan(od)
        if pl is None:
            return None, "no NP4-212-CD file and no AS Plan for this day"
        pts = {he: rebuild(pl.loc[he].to_dict()) for he in pl.index}
        src = "rebuilt (AS Plan + AORDC)"
    out = {}
    for he, d in pts.items():
        out[he] = {p: segments(*d[p], float(sa_pos.at[he, p]) if sa_pos is not None else 0.0,
                               float(sa_neg.at[he, p]) if sa_neg is not None else 0.0)
                   for p in PRODUCTS if p in d}
    return out, src


def inputs_key(od: dt.date) -> dict:
    """What the AS demand of a day reads, for a stored row's stamp: the day's NP4-212-CD and NP4-33-CD files (by
    name) and the yearly plan table's content."""
    from chatlmp_markets.backcast import content_hash

    def names(family):
        return sorted(p.name for p in reports.files(family) if _covers(p, od))
    return {"asdc_files": names("asdc"), "plan_files": names("as_plan"),
            "plan_table": content_hash(PLAN_PATH) if PLAN_PATH.exists() else None}


def _covers(p, od: dt.date) -> bool:
    """A daily AS file could deliver on `od`: posted that day or up to two days before (by its name)."""
    pub = reports.posted(p.name)
    if pub is None:
        return False
    d = dt.date.fromisoformat(pub[:10])
    return od - dt.timedelta(days=2) <= d <= od


__all__ = ["curves", "plan", "archived", "build_plan", "PLAN_PATH", "inputs_key"]
