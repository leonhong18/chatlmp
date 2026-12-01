"""The DAM back-cast as an hour model of the shared back-cast harness (`chatlmp_markets.backcast`).

`ErcotDamModel` implements the harness's `HourModel`: the harness plans, stamps, stores and resumes; this module says
which days and hours exist, what a day's stored rows depend on, and how one hour is re-cleared and scored. Each row
records the re-cleared λ and MCPCs, the disclosed MCPCs, dispatch against the disclosed awards (unit by unit and by
category), and the copper-plate control against every settlement-point price the disclosure carries for the hour. `finalize` adds the congestion-frozen control (each point keeps the adder, published price − re-cleared λ, it had
an hour earlier, or at the same hour a day earlier), which needs the neighbouring hour or day.

The published prices a row is scored against (HB_BUSAVG and the hub spread from your NP4-190-CD and NP4-180-ER files,
System λ from NP4-523-CD, the count of binding DAM constraints from NP4-191-CD) are not part of the stamp: they keep
arriving after a day is cleared, so `load` merges the current ones into the stored rows.
"""
from __future__ import annotations

import dataclasses
import datetime as dt
import hashlib
import os
import threading
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd

from .. import reports
from . import asdemand as A
from . import disclosure as D
from . import headroom
from .clear import HourInputs, Options, clear

MARKET = "ercot"
RESULTS = reports.WORK / "backcast" / "results"
VARIANTS = {
    "curve": Options(cap="curve"),
    "hsl": Options(cap="hsl"),
    "inferred": Options(cap="inferred"),
    "inferred-asdc": Options(cap="inferred", as_demand="asdc"),
}
DEFAULT_VARIANT = "inferred"
# ERCOT's own SCED was non-optimal in some intervals until solver tuning on 2026-01-08 (RTCBTF, 20 Jan 2026): scored
# separately and kept out of every bar.
FLAGGED = (dt.date(2025, 12, 5), dt.date(2026, 1, 8))
HUBS = ["HB_HOUSTON", "HB_NORTH", "HB_SOUTH", "HB_WEST", "HB_PAN"]
AGREE = 0.10  # hubs within $0.10: the hour's congestion is local, so HB_BUSAVG stands in for λ
PUBLISHED = ("hb_busavg", "hub_range", "pub_lambda", "binding")


def flagged(od: dt.date) -> bool:
    return FLAGGED[0] <= od <= FLAGGED[1]


# ---- published prices ----------------------------------------------------------------------------------------------
def _published_key() -> str:
    """A hash of the price files the published table is built from (names and sizes)."""
    h = hashlib.sha256()
    for fam in ("dam_spp_yearly", "dam_spp", "dam_lambda", "dam_shadow"):
        for p in reports.files(fam):
            try:
                h.update(f"{fam}|{p.name}|{p.stat().st_size}\n".encode())
            except OSError:
                continue
    return h.hexdigest()[:16]


def _binding_counts() -> pd.DataFrame:
    """Binding DAM constraints per hour (NP4-191-CD): date, he, binding. Only days a file covers have a row."""
    parts = []
    for p in reports.files("dam_shadow"):
        try:
            d = reports.read_table(p)
        except (ValueError, OSError):
            continue
        for c in ("DSTFlag",):
            if c in d:
                d = d[d[c].astype(str).str.strip().str.upper() != "Y"]
        sp = pd.to_numeric(d["ShadowPrice"], errors="coerce").fillna(0)
        parts.append(pd.DataFrame({"date": pd.to_datetime(d["DeliveryDate"].str.strip(), format="%m/%d/%Y"),
                                   "he": reports.hour_ending(d["HourEnding"]),
                                   "key": d["ConstraintName"].str.strip() + "|" + d["ContingencyName"].str.strip(),
                                   "bind": sp.abs() > 0, "posted": reports.posted(p.name) or ""}))
    if not parts:
        return pd.DataFrame(columns=["date", "he", "binding"])
    d = pd.concat(parts, ignore_index=True)
    newest = d.groupby("date").posted.transform("max")  # a day's newest file only, never two postings summed
    d = d[d.posted == newest]
    days = d[["date"]].drop_duplicates()
    hours = days.merge(pd.DataFrame({"he": range(1, 25)}), how="cross")
    n = d[d.bind].drop_duplicates(["date", "he", "key"]).groupby(["date", "he"]).size().rename("binding").reset_index()
    out = hours.merge(n, on=["date", "he"], how="left")
    out["binding"] = out["binding"].fillna(0).astype(int)
    return out


_PUB_LOCK = threading.Lock()


def published_table() -> pd.DataFrame:
    """date, he, hb_busavg, hub_range, pub_lambda, binding over every day your price files cover, cached under
    `<data>/market-ercot/tables/` by the files' names and sizes (built once; a worker reads the parquet)."""
    key = _published_key()
    return _published_at(key)


@lru_cache(maxsize=2)
def _published_at(key: str) -> pd.DataFrame:
    path = reports.WORK / "tables" / f"published-{key}.parquet"
    if path.is_file():
        try:
            return pd.read_parquet(path)
        except (OSError, ValueError):
            pass
    from chatlmp_markets.backcast import locked

    path.parent.mkdir(parents=True, exist_ok=True)
    with _PUB_LOCK, locked(path.parent, 600):
        if path.is_file():
            return pd.read_parquet(path)
        spp = reports.dam_hub_prices(HUBS + ["HB_BUSAVG"])
        out = pd.DataFrame(columns=["date", "he"])
        if len(spp):
            w = spp.pivot_table(index=["date", "he"], columns="point", values="price")
            out = pd.DataFrame({"hb_busavg": w["HB_BUSAVG"] if "HB_BUSAVG" in w else np.nan,
                                "hub_range": w.reindex(columns=HUBS).max(axis=1) - w.reindex(columns=HUBS).min(axis=1)},
                               index=w.index).reset_index()
        lam = reports.dam_lambda()
        if len(lam):
            out = out.merge(lam[["date", "he", "price"]].rename(columns={"price": "pub_lambda"}), on=["date", "he"],
                            how="outer")
        else:
            out["pub_lambda"] = np.nan
        b = _binding_counts()
        out = out.merge(b, on=["date", "he"], how="left") if len(b) else out.assign(binding=np.nan)
        for c in PUBLISHED:
            if c not in out:
                out[c] = np.nan
        out = out[["date", "he", *PUBLISHED]].sort_values(["date", "he"]).reset_index(drop=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        out.to_parquet(tmp, index=False)
        os.replace(tmp, path)
        for old in path.parent.glob("published-*.parquet"):
            if old != path:
                old.unlink(missing_ok=True)
        return out


def published(od: dt.date) -> pd.DataFrame:
    """HB_BUSAVG, hub spread, published λ and binding count per hour of a day (NaN where your files have none)."""
    t = published_table()
    x = t[t.date == pd.Timestamp(od)].set_index("he")
    out = pd.DataFrame(index=pd.Index(range(1, 25), name="he"))
    for c in PUBLISHED:
        out[c] = x[c].reindex(out.index) if c in x else np.nan
    return out.astype(float)


def with_published(df: pd.DataFrame, od: dt.date) -> pd.DataFrame:
    """Stored rows with their published columns as your files give them now (the stored value where they have none)."""
    if not len(df) or "he" not in df:
        return df
    now = published(od)
    df = df.copy()
    for c in PUBLISHED:
        cur = df["he"].map(now[c])
        df[c] = cur.where(cur.notna(), df[c]) if c in df else cur
    return df


# ---- one hour ------------------------------------------------------------------------------------------------------
def inputs(od: dt.date, opt: Options, tables=None) -> tuple[dict, dict]:
    """(tables, per-hour extras) for one day: AS totals, ASDC segments, headroom flags."""
    T = tables or D.load(od, which=D.CLEARING_TABLES)
    req = D.as_totals(T)
    extra = {"as_req": {he: req.loc[he].to_dict() for he in req.index}, "asdc": None, "asdc_source": None,
             "flags": headroom.flags(od) if opt.cap == "inferred" else {}, "aso_awarded": D.aso_awarded(T)}
    extra["as_long"] = {tab: D.as_offers(T[tab], col) for tab, col in (("gen_as", "Generation Resource Name"),
                        ("esr_as", "Resource Name"), ("load_as", "Load Resource Name")) if tab in T and not T[tab].empty}
    if opt.as_demand == "asdc":
        pos, neg = D.self_arranged(T)
        curves, src = A.curves(od, pos, neg)
        extra["asdc"], extra["asdc_source"] = curves, src
    return T, extra


VIRTUAL = (("eoo", "eoo_aw", "Energy Only Offer Award in MW"), ("eb", "eb_aw", "Energy Only Bid Award in MW"))
ACTIVE_MW = 1e-6  # a resource with neither an award nor model MW above this is idle in both: no evidence either way


def _virtual_truth(H: dict) -> dict[str, pd.Series]:
    """Disclosed curve awards (|MW|) per settlement point for one hour, energy-only offers and bids apart (blocks
    excluded, as the model clears them separately)."""
    out = {}
    for tab, aw, col in VIRTUAL:
        t, a = H[tab], H[aw]
        if t.empty:
            out[tab] = pd.Series(dtype=float)
            continue
        idc = next(c for c in t.columns if c.endswith(" ID"))
        ida = next(c for c in a.columns if c.endswith(" ID"))
        m = t[[idc, "Settlement Point", "QSE Name", "Block/Curve indicator", "Multi-Hour Block Indicator"]].merge(
            a[[ida, "Settlement Point", "QSE Name", col]], left_on=[idc, "Settlement Point", "QSE Name"],
            right_on=[ida, "Settlement Point", "QSE Name"], how="left")
        curve_rows = (m["Block/Curve indicator"] == "C") & (m["Multi-Hour Block Indicator"] != "Y")
        out[tab] = m.loc[curve_rows].groupby("Settlement Point")[col].apply(lambda s: s.abs().sum())
    return out


def _category_truth(H: dict, vtruth: dict[str, pd.Series]) -> dict:
    out = {"gen": float(H["gen"]["Awarded Quantity"].fillna(0).sum()),
           "esr": float(H["esr"]["Awarded Quantity"].fillna(0).sum()) if not H["esr"].empty else 0.0}
    return out | {k: float(v.sum()) for k, v in vtruth.items()}


def unit_scores(energy: pd.DataFrame, award: pd.Series, virtual: pd.DataFrame, vtruth: dict[str, pd.Series],
                award_kind: pd.Series | None = None) -> dict:
    """One hour's dispatch scored unit by unit, so errors in opposite directions do not cancel: per resource (model MW
    against the disclosed award) and per settlement point (energy-only offers and bids, curve MW). `res_abs_<k>` /
    `res_award_<k>` and `vir_abs_<k>` / `vir_award_<k>` are Σ|model − disclosed| and Σ|disclosed|; `res_mae` and
    `res_1mw` are over the active resources only (an award or model MW)."""
    model = pd.DataFrame({"kind": energy.kind.to_numpy(), "mw": energy.mw.to_numpy(float)}, index=energy.resource.to_numpy())
    model = model[~model.index.duplicated()]
    names = model.index.union(award.index)
    kind = model.kind.reindex(names)
    if award_kind is not None:
        kind = kind.fillna(award_kind.reindex(names))
    d = pd.DataFrame({"kind": kind.fillna("gen").to_numpy(), "mw": model.mw.reindex(names).fillna(0.0).to_numpy(),
                      "award": award.reindex(names).fillna(0.0).to_numpy(float)}, index=names)
    err = (d.mw - d.award).abs()
    active = (d.mw.abs() > ACTIVE_MW) | (d.award.abs() > ACTIVE_MW)
    out = {"res_mae": float(err[active].mean()) if active.any() else np.nan,
           "res_1mw": float((err[active] <= 1.0).mean()) if active.any() else np.nan,
           "res_active": int(active.sum())}
    for k in ("gen", "esr"):
        s = (d.kind == k).to_numpy()
        out[f"res_abs_{k}"], out[f"res_award_{k}"] = float(err[s].sum()), float(d.award[s].abs().sum())
    for k, truth in vtruth.items():
        mv = virtual.loc[virtual.kind == k].groupby("sp").mw.sum().abs() if len(virtual) else pd.Series(dtype=float)
        sps = truth.index.union(mv.index)
        e = (mv.reindex(sps).fillna(0.0) - truth.reindex(sps).fillna(0.0)).abs()
        out[f"vir_abs_{k}"], out[f"vir_award_{k}"] = float(e.sum()), float(truth.sum())
    return out


def _spp_stats(err: np.ndarray, prefix: str) -> dict:
    e = np.abs(err[~np.isnan(err)])
    if not len(e):
        return {f"{prefix}_n": 0}
    return {f"{prefix}_n": int(len(e)), f"{prefix}_med": float(np.median(e)), f"{prefix}_mae": float(e.mean()),
            f"{prefix}_p90": float(np.percentile(e, 90)), f"{prefix}_10c": float(np.mean(e <= 0.10 + 1e-9))}


def run_hours(od: dt.date, variant: str, hours) -> list[dict]:
    """Re-clear and score some hours of one day."""
    opt = VARIANTS[variant]
    T, ex = inputs(od, opt)
    pub = published(od)
    mcpc = D.published_mcpc(T)
    spp = D.settlement_point_prices(T)
    rows = []
    for he in hours:
        H = D.hour(T, he)
        asdc_h = ex["asdc"].get(he) if ex["asdc"] else None
        o = opt if (opt.as_demand != "asdc" or asdc_h) else dataclasses.replace(opt, as_demand="fixed")
        al = {k: v[v.he == he] for k, v in ex["as_long"].items()}
        r = clear(HourInputs(he, H, as_req=ex["as_req"][he], asdc=asdc_h, flags=ex["flags"], as_long=al,
                             aso_awarded=ex["aso_awarded"]), o)
        vtruth = _virtual_truth(H)
        truth = _category_truth(H, vtruth)
        e = r.energy
        model = {"gen": float(e.loc[e.kind == "gen", "mw"].sum()), "esr": float(e.loc[e.kind == "esr", "mw"].sum()),
                 "eoo": float(r.virtual.loc[r.virtual.kind == "eoo", "mw"].sum()) if len(r.virtual) else 0.0,
                 "eb": float(r.virtual.loc[r.virtual.kind == "eb", "mw"].sum()) if len(r.virtual) else 0.0}
        if r.status != "Optimal":  # no dispatch to score
            model = dict.fromkeys(model, np.nan)
        aw = pd.concat([H["gen"][["Resource Name", "Awarded Quantity"]],
                        H["esr"][["Resource Name", "Awarded Quantity"]] if not H["esr"].empty else None]
                       ).drop_duplicates("Resource Name").set_index("Resource Name")["Awarded Quantity"].fillna(0)
        kinds = pd.concat([pd.Series("gen", index=H["gen"]["Resource Name"].to_numpy()),
                           pd.Series("esr", index=H["esr"]["Resource Name"].to_numpy()) if not H["esr"].empty else None])
        units = unit_scores(e, aw, r.virtual, vtruth, kinds[~kinds.index.duplicated()])
        if r.status != "Optimal":
            units = {k: (0 if k == "res_active" else np.nan) for k in units}
        sp_h = spp[spp.he == he]
        row = {"date": od.isoformat(), "he": he, "era": D.era(od), "flagged": flagged(od), "variant": variant,
               "status": r.status, "solve_status": r.status, "lam": r.lam, "as_demand": o.as_demand,
               "asdc_source": ex["asdc_source"] if asdc_h else None, "n_cols": r.n_cols, "ms_build": r.ms_build,
               "ms_solve": r.ms_solve, "as_slack_mw": r.as_slack_mw,
               "as_slack_products": ",".join(sorted(r.info.get("as_slack", {}))),
               **units,
               **{f"mcpc_{p}": r.mcpc[p] for p in D.PRODUCTS},
               **{f"pub_mcpc_{p}": float(mcpc.at[he, p]) for p in D.PRODUCTS},
               **{f"model_{k}": v for k, v in model.items()}, **{f"disc_{k}": v for k, v in truth.items()},
               **pub.loc[he].to_dict(),
               **_spp_stats(r.lam - sp_h.price.to_numpy(), "copper")}
        rows.append(row)
    return rows


def frozen_controls(od: dt.date, df: pd.DataFrame, prev: pd.DataFrame | None = None) -> pd.DataFrame:
    """Add the congestion-frozen control (hour to hour, and day to day when the previous day is stored)."""
    spp = D.settlement_point_prices(D.load(od, which={"gen", "esr", "eoo_aw", "eb_aw"}))
    S = spp.pivot_table(index="he", columns="sp", values="price")
    lam = df.set_index("he")["lam"]
    df = df.copy()
    for col in ("frozen_h_med", "frozen_h_mae", "frozen_h_10c", "frozen_d_med", "frozen_d_mae", "frozen_d_10c"):
        df[col] = np.nan
    for he in df.he:
        if he - 1 in lam.index and he - 1 in S.index and he in S.index:
            pred = lam[he] + (S.loc[he - 1] - lam[he - 1])
            st = _spp_stats((pred - S.loc[he]).to_numpy(), "f")
            df.loc[df.he == he, ["frozen_h_med", "frozen_h_mae", "frozen_h_10c"]] = (st.get("f_med"), st.get("f_mae"),
                                                                                     st.get("f_10c"))
    if prev is not None and len(prev):
        sp0 = D.settlement_point_prices(D.load(od - dt.timedelta(days=1), which={"gen", "esr", "eoo_aw", "eb_aw"}))
        S0 = sp0.pivot_table(index="he", columns="sp", values="price")
        lam0 = prev.set_index("he")["lam"]
        for he in df.he:
            if he in lam0.index and he in S0.index and he in S.index:
                pred = lam[he] + (S0.loc[he] - lam0[he])
                st = _spp_stats((pred.reindex(S.columns) - S.loc[he]).to_numpy(), "f")
                df.loc[df.he == he, ["frozen_d_med", "frozen_d_mae", "frozen_d_10c"]] = (st.get("f_med"), st.get("f_mae"),
                                                                                         st.get("f_10c"))
    return df


# ---- the hour model ------------------------------------------------------------------------------------------------
class ErcotDamModel:
    """ERCOT's DAM copper plate as a `chatlmp_markets.backcast.HourModel`."""

    market = MARKET
    variants = VARIANTS
    default_variant = DEFAULT_VARIANT

    def engine_sources(self) -> dict[str, Path]:
        """Every file a stored row depends on, derived from the import graph: this module and what it reaches in this
        package's back-cast and report readers, and the core's AS-curve formulas (`chatlmp.engine`)."""
        from chatlmp_markets.backcast import module_sources

        return module_sources(__name__, within=("chatlmp_market_ercot.backcast", "chatlmp_market_ercot.reports",
                                                "chatlmp.engine"))

    def days(self) -> list[dt.date]:
        return D.operating_days()

    def hours(self, day: dt.date) -> list[int]:
        return D.hours(day)

    def prepare(self, day: dt.date) -> None:
        D.ensure(day)  # parse a cold day once, here, before its tasks would race to parse it
        published_table()

    def inputs_key(self, variant: str, day: dt.date) -> dict | None:
        opt, pkg = VARIANTS[variant], D.package_id(day)
        if pkg is None:
            return None
        key: dict = {"package": pkg}
        if opt.cap == "inferred":
            from chatlmp_markets.backcast import content_hash

            key["flags"] = content_hash(headroom.PATH) if headroom.PATH.exists() else None
        if opt.as_demand == "asdc":
            key["as_demand"] = A.inputs_key(day)
        return key

    def run_hours(self, variant: str, day: dt.date, hours) -> list[dict]:
        return run_hours(day, variant, list(hours))

    def finalize(self, day: dt.date, rows: pd.DataFrame, prev: pd.DataFrame | None) -> pd.DataFrame:
        return frozen_controls(day, rows, prev)

    def hour_class(self, row) -> str:
        return hour_class(row)


SCARCITY = 1000.0  # $/MWh: an hour priced at or above this (or short of an AS product) is a scarcity hour


def hour_class(row) -> str:
    """The shared scoreboard's hour class of a stored row, with the shared precedence (flagged > scarcity >
    uncongested > peak > normal). Uncongested: the five hubs within $0.10 ("hub-agree": whatever binds is local, so
    HB_BUSAVG stands in for λ). Not "no binding constraint": ERCOT's DAM has dozens binding in nearly every hour
    (the `binding` column counts them from your NP4-191-CD files). Peak: hours ending 17 to 21."""
    def num(k):
        try:
            v = float(row.get(k))
        except (TypeError, ValueError):
            return float("nan")
        return v
    if flagged(dt.date.fromisoformat(str(row["date"])[:10])):
        return "flagged"
    if num("as_slack_mw") > 1e-6 or any(num(k) >= SCARCITY for k in ("pub_lambda", "hb_busavg", "lam")):
        return "scarcity"
    if num("hub_range") <= AGREE:
        return "uncongested"
    return "peak" if 17 <= int(row["he"]) <= 21 else "normal"


def harness(pool: bool = True):
    """The shared harness over this model and its result store
    (`<data>/market-ercot/backcast/results/<variant>/<day>.parquet`)."""
    from chatlmp_markets.backcast import Harness, ResultStore

    mapper = None
    if pool:
        from chatlmp.engine import parallel as par

        mapper = par.pool().map
    return Harness(ErcotDamModel(), ResultStore(RESULTS, day_col="date", key="he"), map=mapper)


def load(variant: str = DEFAULT_VARIANT, days=None, current: bool = True) -> pd.DataFrame:
    """Stored rows of a variant with their published columns as your files give them now."""
    h = harness(pool=False)
    df = h.load(variant, days, current)
    if not len(df):
        return df
    parts = [with_published(g, dt.date.fromisoformat(str(d)[:10])) for d, g in df.groupby("date")]
    return pd.concat(parts, ignore_index=True)
