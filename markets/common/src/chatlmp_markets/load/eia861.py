"""EIA-861 annual retail sales and service territories: which utility sells how much energy, in which BA and county.

Reads `Sales_Ult_Cust_<year>.xlsx` and `Service_Territory_<year>.xlsx` from EIA's annual zip (or a folder holding
them, or the workbook itself). The sales sheets have multi-row headers (a group row such as TOTAL, a measure row
such as Sales, a units row); the header is found by the row naming "Utility Number", and each column is labelled
by the groups above it with merged cells forward-filled, so no year's layout is assumed.
"""
from __future__ import annotations

import io
import re
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd

_SALES = "Sales_Ult_Cust_<year>.xlsx"
_TERRITORY = "Service_Territory_<year>.xlsx"
# Energy-only rows (Part B, "Energy") repeat energy that delivery-only rows (Part C, "Delivery") already count for
# the same customers; the delivery utility is the one with a county territory, so its rows are the ones kept.
_KEEP_SERVICE = {"bundled", "delivery"}


def read_sales(path) -> pd.DataFrame:
    """Retail sales per utility, state and BA: utility_id, utility_name, state, ba ("" when blank), service_type,
    sales_mwh (the TOTAL Sales column, MWh) and year. Bundled and Delivery rows only."""
    name, sheets = _workbook(path, _SALES)
    frames = []
    for raw in sheets.values():
        layout = _layout(raw)
        if layout is None:
            continue
        top, fields, groups, own = layout
        need = {k: _field(fields, k) for k in ("utilitynumber", "utilityname", "state", "servicetype")}
        sales = next((j for j in range(len(fields))
                      if re.search(r"\btotal\b", groups[j]) and re.search(r"\bsales\b", own[j])), None)
        if None in need.values() or sales is None:
            continue  # not a sales table (e.g. the "Decoupled" sheet)
        body = raw.iloc[top + 1:]
        ba, year = _field(fields, "bacode"), _field(fields, "datayear")
        frames.append(pd.DataFrame({
            "utility_id": pd.to_numeric(body.iloc[:, need["utilitynumber"]], errors="coerce"),
            "utility_name": _text(body.iloc[:, need["utilityname"]]),
            "state": _text(body.iloc[:, need["state"]]).str.upper(),
            "ba": _text(body.iloc[:, ba]) if ba is not None else "",
            "service_type": _text(body.iloc[:, need["servicetype"]]),
            "sales_mwh": pd.to_numeric(body.iloc[:, sales], errors="coerce").fillna(0.0).astype(float),
            "year": pd.to_numeric(body.iloc[:, year], errors="coerce") if year is not None else np.nan,
        }))
    if not frames:
        raise ValueError(f"{name}: no sheet with Utility Number, State, Service Type and TOTAL Sales columns")
    out = pd.concat(frames, ignore_index=True)
    out = out[out["utility_id"].notna()]  # drops the footnote rows under the table
    out = out[out["service_type"].str.lower().isin(_KEEP_SERVICE)].copy()
    out["utility_id"] = out["utility_id"].astype(int)
    out["year"] = out["year"].fillna(_year(name)).astype(int)
    return out.reset_index(drop=True)


def read_territories(path) -> pd.DataFrame:
    """The counties each utility serves: utility_id, state, county (as written), one row per utility-state-county.
    Reads every counties sheet (the states one and the US territories one)."""
    name, sheets = _workbook(path, _TERRITORY)
    frames = []
    for raw in sheets.values():
        layout = _layout(raw)
        if layout is None:
            continue
        top, fields, _, _ = layout
        cols = [_field(fields, k) for k in ("utilitynumber", "state", "county")]
        if None in cols:
            continue
        body = raw.iloc[top + 1:]
        frames.append(pd.DataFrame({
            "utility_id": pd.to_numeric(body.iloc[:, cols[0]], errors="coerce"),
            "state": _text(body.iloc[:, cols[1]]).str.upper(),
            "county": _text(body.iloc[:, cols[2]]),
        }))
    if not frames:
        raise ValueError(f"{name}: no sheet with Utility Number, State and County columns")
    out = pd.concat(frames, ignore_index=True)
    out = out[out["utility_id"].notna() & (out["county"] != "")].copy()
    out["utility_id"] = out["utility_id"].astype(int)
    return out.drop_duplicates().reset_index(drop=True)


# ---- workbooks -------------------------------------------------------------------------------------------------
def _workbook(path, label: str) -> tuple[str, dict[str, pd.DataFrame]]:
    """The newest workbook named like `label` ("<year>" for the year) in a zip or folder, or the workbook itself;
    every sheet raw (no header)."""
    prefix = label.split("<year>")[0]
    pattern = re.compile(rf"(?:^|/){re.escape(prefix)}(\d{{4}})\.xlsx$", re.IGNORECASE)
    p = Path(path)
    if p.is_dir():
        name, data = _newest([q.as_posix() for q in p.rglob("*.xlsx")], pattern), None
    elif zipfile.is_zipfile(p):
        with zipfile.ZipFile(p) as z:
            name = _newest(z.namelist(), pattern)
            data = z.read(name) if name else None
    else:
        name, data = p.as_posix(), None
    if not name:
        raise ValueError(f"no {label} in {p.name}")
    sheets = pd.read_excel(io.BytesIO(data) if data is not None else name, sheet_name=None, header=None, dtype=object)
    return Path(name).name, sheets


def _newest(names: list[str], pattern: re.Pattern) -> str | None:
    hits = [n for n in names if pattern.search(n)]
    return max(hits, key=lambda n: (int(pattern.search(n).group(1)), n)) if hits else None


def _year(name: str) -> int:
    m = re.search(r"(\d{4})", name)
    return int(m.group(1)) if m else 0


def _layout(raw: pd.DataFrame) -> tuple[int, list[str], list[str], list[str]] | None:
    """(header row, each column's field key, its groups, its own header text), or None when no row names "Utility
    Number". Groups are the rows above with merged cells forward-filled ("total"); own text is what the column's
    cells say themselves ("sales megawatthours"), so a title row above the table never reads as a measure."""
    for i in range(min(len(raw), 15)):
        fields = [_key(v) for v in raw.iloc[i]]
        if "utilitynumber" not in fields:
            continue
        top = raw.iloc[: i + 1].map(lambda v: np.nan if _blank(v) else str(v).lower())
        filled = top.iloc[:i].ffill(axis=1)
        groups = [" ".join(filled.iloc[:, j].dropna()) for j in range(raw.shape[1])]
        own = [" ".join(top.iloc[:, j].dropna()) for j in range(raw.shape[1])]
        return i, fields, groups, own
    return None


def _field(fields: list[str], key: str) -> int | None:
    return fields.index(key) if key in fields else None


def _key(v) -> str:
    """A field name as matched: lower-case letters and digits only ("BA Code" and "BA-Code" are one)."""
    return "" if _blank(v) else re.sub(r"[^a-z0-9]", "", str(v).lower())


def _blank(v) -> bool:
    return v is None or (isinstance(v, float) and np.isnan(v)) or (isinstance(v, str) and not v.strip())


def _text(s: pd.Series) -> pd.Series:
    return s.map(lambda v: "" if _blank(v) else str(v).strip())
