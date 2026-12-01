"""The 60-Day DAM Disclosure (NP3-966-ER): find an Operating Day's package among your report files, parse it into tidy
tables and cache them as parquet per Operating Day.

The package for Operating Day D is posted about 60 days later. Packages are found by name wherever they sit under
your report folders (`reports.roots()`), and mapped to their Operating Day by the first Delivery Date inside them, so
the folder a package sits in never matters. Your files are only read; the cache lives under
`<data>/market-ercot/backcast/disclosure/`. A day is parsed into a temporary folder and renamed into place, so a reader never sees
half a day; `ensure` (called once in the parent before work fans out) re-parses a day whose package is now a
different file (a newer download).

Two eras: packages from Operating Day 2025-12-05 (RTC+B) carry ESR files and AS-only offers; earlier packages model
storage as Generation and Load Resources and have neither. Both load through the same tables; missing ones are empty
frames.
"""
from __future__ import annotations

import datetime as dt
import io
import json
import logging
import os
import re
import shutil
import threading
import time
import uuid
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd

from .. import reports

log = logging.getLogger(__name__)

CACHE = reports.WORK / "backcast" / "disclosure"
RTCB = dt.date(2025, 12, 5)  # first Operating Day of real-time co-optimization plus batteries
CACHE_VERSION = 1

FILES = {
    "gen": r"60d_DAM_Gen_Resource_Data",
    "esr": r"60d_DAM_ESR_Data",
    "gen_as": r"60d_DAM_Generation_Resource_ASOffers",
    "esr_as": r"60d_DAM_ESR_ASOffers",
    "load_as": r"60d_DAM_Load_Resource_ASOffers",
    "load": r"60d_DAM_Load_Resource_Data",
    "eoo": r"60d_DAM_EnergyOnlyOffers-",
    "eoo_aw": r"60d_DAM_EnergyOnlyOfferAwards",
    "eb": r"60d_DAM_EnergyBids-",
    "eb_aw": r"60d_DAM_EnergyBidAwards",
    "aso": r"60d_DAM_AS_Only_Offers",
    "aso_aw": r"60d_DAM_AS_Only_Awards",
    "sa": r"60d_DAM_QSE_Self_Arranged_AS",
}
# The PTP obligation tables net to zero on a copper plate and are the largest: never parsed here.
CLEARING_TABLES = frozenset(FILES)

# The five cleared products. RRS has three sub-types (PFR, FFR, UFR) under one MCPC, ECRS two (SD, MD), and
# Non-Spin is offered on-line and off-line under one MCPC.
PRODUCTS = ("REGUP", "REGDN", "RRS", "ECRS", "NSPIN")
UP = frozenset({"REGUP", "RRS", "ECRS", "NSPIN"})
# AS-offer column suffix -> cleared product
OFFER_PRODUCTS = {
    "REGUP": "REGUP", "REGDOWN": "REGDN", "RRSPFR": "RRS", "RRSFFR": "RRS", "RRSUFR": "RRS",
    "ECRS": "ECRS", "OFFEC": "ECRS", "ONLINE NONSPIN": "NSPIN", "OFFLINE NONSPIN": "NSPIN",
}
OFFLINE_OFFERS = frozenset({"OFFLINE NONSPIN", "OFFEC"})
ASO_PRODUCTS = {"REGUP": "REGUP", "REGDN": "REGDN", "RRSPF": "RRS", "RRSFF": "RRS", "RRSUF": "RRS",
                "ECRSS": "ECRS", "ECRSM": "ECRS", "ECRS": "ECRS", "NSPIN": "NSPIN", "NSPNM": "NSPIN"}
# Award columns (Generation, ESR and Load Resource data) per product
AWARD_COLS = {"REGUP": ["RegUp Awarded"], "REGDN": ["RegDown Awarded"],
              "RRS": ["RRSPFR Awarded", "RRSFFR Awarded", "RRSUFR Awarded"],
              "ECRS": ["ECRSSD Awarded", "ECRSMD Awarded"], "NSPIN": ["NonSpin Awarded"]}
MCPC_COLS = {"REGUP": "RegUp MCPC", "REGDN": "RegDown MCPC", "RRS": "RRS MCPC", "ECRS": "ECRS MCPC",
             "NSPIN": "NonSpin MCPC"}
SA_COLS = {"REGUP": ["Total Self-Arranged AS RegUp"], "REGDN": ["Total Self-Arranged AS RegDown"],
           "RRS": ["Total Self-Arranged AS RRSPFR", "Total Self-Arranged AS RRSFFR", "Total Self-Arranged AS RRSUFR"],
           "ECRS": ["Total Self-Arranged AS ECRSSD", "Total Self-Arranged AS ECRSMD"],
           "NSPIN": ["Total Self-Arranged AS NonSpin", "Total Self-Arranged AS NSPNM"]}


def era(od: dt.date) -> str:
    return "rtcb" if od >= RTCB else "pre"


_INDEX: dict = {"files": (), "map": {}}
_INDEX_LOCK = threading.Lock()


def _first_day(z: Path) -> str | None:
    """The package's Operating Day (its first Delivery Date), or None when the file is not a readable package."""
    try:
        with zipfile.ZipFile(z) as zf:
            n = next(x for x in zf.namelist() if "Gen_Resource_Data" in x)
            with zf.open(n) as fh:
                fh.readline()
                first = fh.readline().decode().split(",")[0].strip().strip('"')
        return dt.datetime.strptime(first, "%m/%d/%Y").date().isoformat()
    except (zipfile.BadZipFile, StopIteration, ValueError, OSError):
        return None


def _index() -> dict[dt.date, Path]:
    """Operating Day -> package file (the newest posting where two cover a day). The day each file holds is kept in
    `<cache>/index.json` by file name and size, so a package is opened once."""
    files = tuple(reports.files("disclosure"))
    with _INDEX_LOCK:
        if files == _INDEX["files"]:
            return _INDEX["map"]
        idx_path = CACHE / "index.json"
        try:
            known = json.loads(idx_path.read_text()) if idx_path.exists() else {}
        except (json.JSONDecodeError, UnicodeDecodeError, OSError):
            known = {}  # a torn or unreadable index is rebuilt from the packages
        out: dict[dt.date, Path] = {}
        changed = False
        for z in files:  # sorted oldest posting first: a newer download of a day replaces an older one
            try:
                k = f"{z.name}|{z.stat().st_size}"
            except OSError:
                continue
            od = known.get(k)
            if od is None:
                od = _first_day(z)
                if od is None:
                    continue
                known[k] = od
                changed = True
            out[dt.date.fromisoformat(od)] = z
        if changed:
            CACHE.mkdir(parents=True, exist_ok=True)
            tmp = idx_path.with_name(f".index.json.{os.getpid()}.{uuid.uuid4().hex}.tmp")
            tmp.write_text(json.dumps(known))
            os.replace(tmp, idx_path)
        _INDEX.update(files=files, map=out)
        return out


def package_id(od: dt.date) -> str | None:
    """The day's package as file name and size: what a stored back-cast row was computed from."""
    z = _index().get(od)
    if z is None:
        return None
    try:
        return f"{z.name}:{z.stat().st_size}"
    except OSError:
        return None


def operating_days() -> list[dt.date]:
    return sorted(_index())


def available() -> tuple[bool, str]:
    if not reports.files("disclosure"):
        return False, ("no 60-Day DAM Disclosure package (NP3-966-ER, '*60_Day_DAM_Disclosure*.zip') under "
                       + ", ".join(str(r) for r in reports.roots()))
    return (True, "") if _index() else (False, "no readable 60-Day DAM Disclosure package among your report files")


def _read(zf: zipfile.ZipFile, pat: str) -> pd.DataFrame:
    n = [x for x in zf.namelist() if re.search(pat, x)]
    if not n:
        return pd.DataFrame()
    d = pd.read_csv(io.BytesIO(zf.read(n[0])), low_memory=False, dtype=str)
    d.columns = [c.strip() for c in d.columns]
    if "Hour Ending" in d:
        d.insert(0, "he", d["Hour Ending"].str.split(":").str[0].astype(int))
    for c in d.columns:
        if c in ("he",):
            continue
        if re.search(r"MW|Price|PRICE|QUANTITY|Award|MCPC|HSL|LSL|Start Up|Min Gen|Consumption|Total|Quantity|^MW$", c) \
                and not re.search(r"ID$|Indicator|INDICATOR|Flag|Name|Type", c):
            d[c] = pd.to_numeric(d[c], errors="coerce")
    return d.drop(columns=[c for c in ("Delivery Date", "Hour Ending") if c in d])


def _cache_dir(od: dt.date) -> Path:
    return CACHE / f"v{CACHE_VERSION}" / od.isoformat()


def _parse(od: dt.date, path: Path) -> None:
    """Parse one package into a temporary folder, then rename it into place (replacing a stale or partial one)."""
    cdir = _cache_dir(od)
    cdir.parent.mkdir(parents=True, exist_ok=True)
    tmp = cdir.parent / f".{od.isoformat()}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
    tmp.mkdir()
    done_text = f"{path.name}:{path.stat().st_size}"
    try:
        with zipfile.ZipFile(path) as zf:
            for k, pat in FILES.items():
                _read(zf, pat).to_parquet(tmp / f"{k}.parquet")
        (tmp / "done").write_text(done_text)
        try:
            os.rename(tmp, cdir)
        except OSError:  # a folder is there: another parser won, or it is stale/partial and is moved aside first
            if (cdir / "done").exists() and (cdir / "done").read_text() == done_text:
                return
            old = cdir.parent / f".{od.isoformat()}.{uuid.uuid4().hex}.old"
            os.rename(cdir, old)
            os.rename(tmp, cdir)
            shutil.rmtree(old, ignore_errors=True)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def ensure(od: dt.date | str) -> None:
    """Parse the day into the cache unless it is there from the package the index maps it to now."""
    od = pd.Timestamp(od).date()
    done = _cache_dir(od) / "done"
    pid = package_id(od)
    if done.exists() and (pid is None or done.read_text() == pid):
        return
    if pid is None:
        raise FileNotFoundError(f"no 60-Day DAM Disclosure package for Operating Day {od} among your report files")
    _parse(od, _index()[od])


def load(od: dt.date | str, which: set[str] | frozenset[str] | None = None) -> dict[str, pd.DataFrame]:
    """The tables of one Operating Day (parsed into the cache on first read)."""
    od = pd.Timestamp(od).date()
    cdir = _cache_dir(od)
    if not (cdir / "done").exists():
        ensure(od)
    keys = which or set(FILES)
    return {k: _unique_rows(pd.read_parquet(cdir / f"{k}.parquet"), od, k) for k in keys}


def _unique_rows(d: pd.DataFrame, od: dt.date, table: str) -> pd.DataFrame:
    """A table without exact repeats of a row. Every disclosure row is one resource's (or offer's) hour, so a row
    printed twice is the same award twice: kept, it doubles that award in the AS requirement (`as_totals`)."""
    dup = d.duplicated()
    if dup.any():
        log.warning("60-Day DAM Disclosure %s, %s: %d exact repeated rows dropped", od, table, int(dup.sum()))
        d = d[~dup].reset_index(drop=True)
    return d


def hours(od: dt.date | str) -> list[int]:
    """Hours ending 1..24 the day's package carries: 23 on a spring DST day (no hour 3). The fall-back day's repeated
    hour is not re-cleared (hours 1..24 stay clock hours, so published prices align)."""
    od = pd.Timestamp(od).date()
    ensure(od)
    he = pd.read_parquet(_cache_dir(od) / "gen.parquet", columns=["he"]).he
    return sorted(int(h) for h in he.unique() if 1 <= h <= 24)


def hour(tables: dict[str, pd.DataFrame], he: int) -> dict[str, pd.DataFrame]:
    """Rows of one hour from every table."""
    return {k: (v[v.he == he].reset_index(drop=True) if "he" in v else v) for k, v in tables.items()}


def curve(df: pd.DataFrame, mw: str = "QSE submitted Curve-MW", pr: str = "QSE submitted Curve-Price", n: int = 10):
    """(Q, P) arrays of shape (rows, n), NaN-padded, in submitted order."""
    cols = lambda pre: np.column_stack([df[f"{pre}{i}"].to_numpy(float) if f"{pre}{i}" in df
                                        else np.full(len(df), np.nan) for i in range(1, n + 1)])
    return cols(mw), cols(pr)


def as_offers(df: pd.DataFrame, name_col: str, n: int = 5) -> pd.DataFrame:
    """Resource-specific AS offers in long form: one row per (offer row, block, offered product). A block priced for
    several products is inclusive of them: their awards share the block's MW."""
    if df.empty:
        return pd.DataFrame(columns=["name", "he", "row", "block", "offer", "product", "mw", "price"])
    rows = []
    for k in range(1, n + 1):
        q = df.get(f"QUANTITY MW{k}")
        if q is None:
            continue
        for col, prod in OFFER_PRODUCTS.items():
            p = df.get(f"PRICE{k} {col}")
            if p is None:
                continue
            m = p.notna() & q.notna() & (q > 0)
            if m.any():
                rows.append(pd.DataFrame({"name": df.loc[m, name_col].values, "he": df.loc[m, "he"].values,
                                          "row": df.index[m].values, "block": k, "offer": col, "product": prod,
                                          "mw": q[m].values, "price": p[m].values}))
    return pd.concat(rows, ignore_index=True) if rows else as_offers(pd.DataFrame(), name_col)


def as_totals(tables: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """Disclosed DAM AS awards per hour and product (Generation + ESR + Load Resources + AS-only offers)."""
    out = pd.DataFrame(0.0, index=pd.Index(range(1, 25), name="he"), columns=list(PRODUCTS))
    for t in ("gen", "esr", "load"):
        x = tables.get(t)
        if x is None or x.empty:
            continue
        for p, cs in AWARD_COLS.items():
            for c in cs:
                if c in x:
                    out[p] = out[p].add(x.groupby("he")[c].sum(min_count=1).fillna(0), fill_value=0)
    a = tables.get("aso_aw")
    if a is not None and not a.empty:
        a = a.assign(product=a["AS Type"].str.strip().map(ASO_PRODUCTS))
        g = a.dropna(subset=["product"]).groupby(["he", "product"])["Total Award"].sum().unstack(fill_value=0)
        out = out.add(g.reindex(columns=list(PRODUCTS), fill_value=0), fill_value=0)
    return out


def aso_awarded(tables: dict[str, pd.DataFrame]) -> frozenset | None:
    """Products the AS-only awards file reports any award for (None without that table). In older packages the file
    carries no RRS or ECRS row at all (NPRR1322 completed the disclosure), so those AS-only awards are in no
    requirement `as_totals` can build."""
    a = tables.get("aso_aw")
    if a is None:
        return None
    if a.empty:
        return frozenset()
    g = a.assign(product=a["AS Type"].astype(str).str.strip().map(ASO_PRODUCTS)).groupby("product")["Total Award"].sum()
    return frozenset(p for p, v in g.items() if v > 0)


def self_arranged(tables: dict[str, pd.DataFrame]) -> tuple[pd.DataFrame, pd.DataFrame]:
    """(positive, negative) self-arranged MW per hour and product, summed over QSEs."""
    sa = tables.get("sa")
    pos = pd.DataFrame(0.0, index=pd.Index(range(1, 25), name="he"), columns=list(PRODUCTS))
    neg = pos.copy()
    if sa is None or sa.empty:
        return pos, neg
    for p, cs in SA_COLS.items():
        v = sum((sa[c].fillna(0) if c in sa else 0.0) for c in cs)
        v = pd.Series(v, index=sa.index) if np.isscalar(v) else v
        pos[p] = v.clip(lower=0).groupby(sa.he).sum().reindex(pos.index, fill_value=0)
        neg[p] = (-v.clip(upper=0)).groupby(sa.he).sum().reindex(pos.index, fill_value=0)
    return pos, neg


def published_mcpc(tables: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """Disclosed DA MCPC per hour and product (the value carried on every awarded resource row)."""
    out = pd.DataFrame(np.nan, index=pd.Index(range(1, 25), name="he"), columns=list(PRODUCTS))
    for t in ("gen", "esr", "load"):
        x = tables.get(t)
        if x is None or x.empty:
            continue
        for p, c in MCPC_COLS.items():
            if c in x:
                out[p] = out[p].fillna(x.groupby("he")[c].median())
    return out


def settlement_point_prices(tables: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """Disclosed DA settlement point prices: (he, sp) -> price, from every award file that carries one (resource nodes
    in the Generation and ESR files, any point in the energy-only offer and bid awards)."""
    parts = []
    for t, sp, pr in (("gen", "Settlement Point Name", "Energy Settlement Point Price"),
                      ("esr", "Settlement Point Name", "Energy Settlement Point Price"),
                      ("eoo_aw", "Settlement Point", "Settlement Point Price"),
                      ("eb_aw", "Settlement Point", "Settlement Point Price")):
        x = tables.get(t)
        if x is not None and not x.empty and sp in x:
            parts.append(x[["he", sp, pr]].set_axis(["he", "sp", "price"], axis=1))
    if not parts:
        return pd.DataFrame(columns=["he", "sp", "price"])
    x = pd.concat(parts).dropna()
    return x.groupby(["he", "sp"]).price.median().rename("price").reset_index()


def cache_days(days=None, log_=print) -> int:
    """Parse every day (or `days`) into the cache, one after another. Returns the number parsed now."""
    n, t0 = 0, time.time()
    for od in days or operating_days():
        done = _cache_dir(od) / "done"
        if done.exists() and done.read_text() == package_id(od):
            continue
        ensure(od)
        n += 1
        if n % 25 == 0:
            log_(f"  parsed {n} packages, {time.time() - t0:.0f} s")
    return n
