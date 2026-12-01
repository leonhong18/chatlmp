"""Line ratings by owner and voltage class from FERC Form 1 transmission-line statistics (schedule 422), as published
by Catalyst Cooperative's PUDL (CC-BY-4.0).

Each Form 1 line row gives its voltage, length, circuits and conductor (`conductor_size_and_material`, e.g.
`2-959 ACSS`). Its rating is the conductor's ampacity times its subconductors times √3·kV, the ampacity from a power law
fitted to the core's ACSR conductors (`chatlmp.model.typical`: Drake, Cardinal, Bittern; A ≈ 907·(kcmil/795)^0.6).
High-temperature conductors (ACSS) are rated like ACSR of the same size, which understates them, and a bundle the
filing does not write out (`795 ACSR` for a twin bundle) reads as one conductor. A class's rating is the median over
its circuit-miles.

`utility_ratings` gives each owner its own class ratings (the utility's latest report year, recent years only);
`rate_lines` rates each line by its owner where the owner files Form 1 and by the typical table elsewhere, with the
circuit-km share each source covers. Both are market-neutral: a market supplies its owners' Form 1 names and its own
evidence of who owns each line (ERCOT's: `ownership.py`). The per-line Form 1 rows are not matched to OpenStreetMap
ways, so every line of an owner and class takes that owner's class rating. This is this package's own method.
"""
from __future__ import annotations

import math
import re
from pathlib import Path

import numpy as np
import pandas as pd

TABLE = "out_ferc1__yearly_transmission_lines_sched422.parquet"
ATTRIBUTION = ("FERC Form 1 transmission-line statistics (schedule 422) via Catalyst Cooperative's Public Utility Data "
               "Liberation project (PUDL), licensed CC-BY-4.0 (https://creativecommons.org/licenses/by/4.0/)")
AWG = {"4/0": 211.6, "3/0": 167.8, "2/0": 133.1, "1/0": 105.6}
_BUNDLE = re.compile(r"^\s*(?:T)?(\d)\s*[-x×]\s*", re.I)
_SIZE = re.compile(r"(\d+/0|\d+(?:\.\d+)?)")


def ampacity(kcmil: float) -> float:
    """A, an ACSR conductor of `kcmil`: the power law through the core's three ACSR conductors."""
    return 907.0 * (kcmil / 795.0) ** 0.596


def parse(conductor: str) -> tuple[int, float] | None:
    """(subconductors, kcmil) from a Form 1 conductor text, or None."""
    if conductor is None or pd.isna(conductor):
        return None
    s = str(conductor).replace("\xa0", " ").strip()
    if not s:
        return None
    n = 1
    m = _BUNDLE.match(s)
    if m:
        n, s = int(m.group(1)), s[m.end():]
    m = _SIZE.search(s)
    if not m:
        return None
    tok = m.group(1)
    kcmil = AWG.get(tok) if "/" in tok else float(tok)
    if kcmil is None or not 100.0 <= kcmil <= 3000.0:
        return None
    return n, kcmil


COLUMNS = ["report_year", "utility_name_ferc1", "operating_voltage_kv", "transmission_line_length_miles",
           "num_transmission_circuits", "conductor_size_and_material"]


def _latest(d: pd.DataFrame, min_year: int | None = None) -> pd.DataFrame:
    """Each FERC utility's rows of its latest report year (only years ≥ `min_year`)."""
    if min_year is not None:
        d = d[d.report_year.astype(int) >= min_year]
    return d[d.report_year == d.groupby("utility_name_ferc1").report_year.transform("max")]


def utility_ratings(path: Path, owners: dict, min_year: int = 2020, classes=(345.0, 138.0, 69.0)) -> tuple[dict, dict]:
    """Per owner, its own class ratings: {owner key: {kV: MVA}} and a report. `owners` maps a key to a pattern of the
    FERC utility names that are that owner (`utility_name_ferc1`, case-insensitive); each utility counts with its latest
    report year, and only years from `min_year` on, so an owner whose last Form 1 is older has no ratings (its lines take
    typical values, `rate_lines`), and a filer that stopped filing years ago is never pooled with its successor's
    current rows. The class rating is the circuit-mile median."""
    d = pd.read_parquet(path, columns=COLUMNS)
    out, rep = {}, {"source": ATTRIBUTION, "min_year": min_year, "owners": {}}
    for key, pattern in owners.items():
        mine = _latest(d[d.utility_name_ferc1.astype(str).str.contains(pattern, case=False, regex=True)], min_year)
        r, cls = _medians(mine, classes, unwritten_bundles=True)
        if r:
            out[key] = r
        rep["owners"][key] = {"utilities": mine.groupby("utility_name_ferc1").report_year.max().astype(int).to_dict(),
                              "classes": cls}
    return out, rep


def rate_lines(kind, kv, km, owner, ratings: dict, typical: dict, why=None) -> tuple[np.ndarray, dict]:
    """Each overhead line's rating: its owner's Form 1 rating for its class where the owner has one, else `typical`
    for the class; other rows (transformers, cables, an unknown class) NaN, left to the caller. `owner` is per row an
    owner key or None, `why` (optional) per row the reason a line takes typical values. The report gives the share of
    line circuit-km rated from Form 1, overall, by class and by owner, and the typical share by reason. This is the
    function a market with Form 1 owners calls with its own ownership evidence."""
    kind, kv, km = (np.asarray(a) for a in (kind, kv, km))
    km = km.astype(float)
    owner = np.asarray(owner, dtype=object)
    why = np.asarray(why if why is not None else ["owner unknown"] * len(kind), dtype=object)
    rate = np.full(len(kind), np.nan)
    src = np.array([""] * len(kind), dtype=object)
    for i in np.flatnonzero(kind == "line"):
        k = float(kv[i])
        own = ratings.get(owner[i]) if owner[i] is not None else None
        if own and k in own:
            rate[i], src[i] = own[k], f"form1:{owner[i]}"
        elif k in typical:
            rate[i] = typical[k]
            src[i] = f"typical: {why[i] if owner[i] is None or not own else 'owner has no Form 1 lines of this class'}"
    line = kind == "line"
    total = float(km[line].sum())
    f1 = np.array([str(s).startswith("form1:") for s in src])

    def share(m) -> float:
        return round(float(km[m].sum() / total), 4) if total else 0.0

    by_class = {f"{k:g}": {"form1_km_share": round(float(km[line & f1 & (kv == k)].sum() / km[line & (kv == k)].sum()), 4)
                           if km[line & (kv == k)].sum() else 0.0} for k in sorted(set(kv[line].astype(float)), reverse=True)}
    rep = {"form1_km_share": share(f1), "by_class": by_class,
           "by_source_km_share": {s: share(src == s) for s in sorted(set(src[line]))}}
    return rate, rep


def _typical_bundle(kv: float) -> int:
    """The class's typical subconductors (the core's table, as the shared layer reads it)."""
    from chatlmp_markets.network.ratings import typical_bundles

    return int(typical_bundles().get(float(kv), 1))


def _medians(d: pd.DataFrame, classes, unwritten_bundles: bool = False) -> tuple[dict, dict]:
    """{kV class: MVA} circuit-mile medians of the Form 1 rows `d`, and each class's figures. With
    `unwritten_bundles` (one filer's rows), a class of 300 kV and up whose rows never state a bundle is read with the
    class's typical bundle: such filers write `795 ACSR` for a twin bundle, and single conductors that size are not
    strung at those voltages."""
    out, rep = {}, {}
    for kv in classes:
        s = d[d.operating_voltage_kv.astype(float) == kv]
        miles = pd.to_numeric(s.transmission_line_length_miles, errors="coerce").fillna(0.0).to_numpy(float)
        ckts = pd.to_numeric(s.num_transmission_circuits, errors="coerce").fillna(1).to_numpy(float)
        rows = [(parse(c), mi * max(n, 1.0)) for c, mi, n in zip(s.conductor_size_and_material, miles, ckts)]
        ok = [(p, w) for p, w in rows if p is not None and w > 0]
        assumed = None
        if unwritten_bundles and kv >= 300.0 and ok and all(p[0] == 1 for p, _ in ok) and _typical_bundle(kv) > 1:
            assumed = _typical_bundle(kv)
            ok = [((assumed, p[1]), w) for p, w in ok]
        if not ok:
            rep[f"{kv:g}"] = {"rows": int(len(s)), "parsed": 0}
            continue
        mva = np.array([p[0] * ampacity(p[1]) * math.sqrt(3) * kv / 1000.0 for p, _ in ok])
        w = np.array([w for _, w in ok])
        order = np.argsort(mva)
        cum = np.cumsum(w[order]) / w.sum()
        med = float(mva[order][np.searchsorted(cum, 0.5)])
        out[kv] = round(med, 0)
        rep[f"{kv:g}"] = {"rows": int(len(s)), "parsed": len(ok), "circuit_miles": round(float(w.sum()), 0),
                          "median_mva": round(med, 0),
                          "p25_p75_mva": [round(float(mva[order][np.searchsorted(cum, q)]), 0) for q in (0.25, 0.75)]}
        if assumed:
            rep[f"{kv:g}"]["bundle_assumed"] = (f"no row states a bundle: read with the class's typical {assumed} "
                                                "subconductors")
    return out, rep


__all__ = ["utility_ratings", "rate_lines", "parse", "ampacity", "ATTRIBUTION", "TABLE"]
