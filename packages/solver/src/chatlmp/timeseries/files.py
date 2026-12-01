"""The inputs file: hourly zone load and wind and solar availability, from a CSV or Parquet table you supply
(docs/timeseries.md, "The inputs file").

    date,he,load:COAST,load:EAST,...,load:SYSTEM,wind:FWEST+WEST+NORTH,...,wind:SYSTEM,solar:SYSTEM
    installed,,,,...,,27000,...,40000,33000
    2026-10-10,1,11640.5,1413.3,...,46106.7,15022.7,...,21458.1,0.0

- `date` (YYYY-MM-DD) and `he` (hour ending, 1-24) name the hour; one row per hour.
- `load:<zone>` is MW. A zone is a case area, by name or number (any case, spaces read as underscores, any letter
  case); `load:SYSTEM` is the system total. When the zones cover every area of the case, each area follows its own
  column; otherwise the case follows `load:SYSTEM` (and without it the file does not fit the case).
- `wind:<region>` and `solar:<region>` are available MW. A region is `SYSTEM` or areas joined by `+`; a unit follows
  the region holding its area, else `SYSTEM`, else it keeps the case's Pmax.
- The row whose `date` is `installed` declares each wind and solar column's installed MW. Availability is a capacity
  factor, MW over installed MW, so each unit is available at that share of its own nameplate whatever the case's size.
- Lines starting with `#` are comments (CSV); Parquet has the same columns, `date` as text.

Load follows `load_basis`: `shape` (the default for a file) keeps the case's own size and follows each zone's hourly
shape, normalised to the zone's mean over the run; `absolute` sets each zone to the file's MW.
"""
from __future__ import annotations

import datetime as dt
import hashlib
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd

from ..model.case import BUS_AREA, PD, PMAX, Case
from .provider import Base, Hour, InputsError, Profile

KINDS = ("load", "wind", "solar")
INSTALLED = "installed"
SYSTEM = "SYSTEM"


def norm(s) -> str:
    return str(s).strip().upper().replace(" ", "_")


@dataclass
class FileHour(Hour):
    load: dict = field(default_factory=dict)  # MW per zone (SYSTEM: the total)
    wind: dict = field(default_factory=dict)  # available MW per region
    solar: dict = field(default_factory=dict)

    @property
    def system_load(self) -> float:
        if SYSTEM in self.load:
            return float(self.load[SYSTEM])
        return float(sum(self.load.values())) if self.load else float("nan")


@dataclass(frozen=True)
class Table:
    """A parsed inputs file."""

    name: str
    sha: str
    columns: dict  # kind -> [region, ...] in file order (region names normalised)
    installed: dict  # "wind:<region>" | "solar:<region>" -> MW
    hours: dict  # (date, he) -> {"load": {...}, "wind": {...}, "solar": {...}}

    @property
    def keys(self) -> list[tuple[dt.date, int]]:
        return sorted(self.hours)


def _fail(name: str, msg: str) -> InputsError:
    return InputsError(f"inputs file {name}: {msg}", "fix the file (its format: docs/timeseries.md, \"The inputs file\")")


def read(path: Path) -> Table:
    st = path.stat()
    return _read(str(path), st.st_mtime_ns, st.st_size)


@lru_cache(maxsize=8)
def _read(path: str, mtime_ns: int, size: int) -> Table:
    p = Path(path)
    raw = p.read_bytes()
    return parse(raw, p.name)


def parse(raw: bytes, name: str) -> Table:
    """Parse and check an inputs file's bytes (CSV, or Parquet by its magic number)."""
    import io

    try:
        if raw[:4] == b"PAR1":
            df = pd.read_parquet(io.BytesIO(raw))
            if "date" in df:
                df["date"] = df["date"].astype(str)
        else:
            df = pd.read_csv(io.BytesIO(raw), comment="#", dtype={"date": str}, skipinitialspace=True)
    except Exception as e:  # noqa: BLE001 - any unreadable file
        raise _fail(name, f"cannot be read as CSV or Parquet ({type(e).__name__}: {e})") from None
    df.columns = [str(c).strip() for c in df.columns]
    if "date" not in df or "he" not in df:
        raise _fail(name, "needs a `date` and an `he` (hour ending) column")
    cols: dict = {k: [] for k in KINDS}
    names: dict = {}
    for c in df.columns:
        if c in ("date", "he"):
            continue
        kind, sep, region = c.partition(":")
        kind = kind.strip().lower()
        if not sep or kind not in KINDS or not region.strip():
            raise _fail(name, f"unknown column {c!r}: columns are date, he, load:<zone>, wind:<region>, solar:<region>")
        r = "+".join(norm(t) for t in region.split("+") if t.strip())
        if r in cols[kind]:
            raise _fail(name, f"column {c!r} repeats {kind}:{r}")
        cols[kind].append(r)
        names[c] = (kind, r)
    if not cols["load"]:
        raise _fail(name, "has no load:<zone> column")
    for kind in ("wind", "solar"):
        for r in cols[kind]:
            if SYSTEM in r.split("+") and r != SYSTEM:
                raise _fail(name, f"{kind}:{r}: SYSTEM is a region of its own")
    date = df["date"].astype(str).str.strip()
    inst_rows = df[date.str.lower() == INSTALLED]
    if len(inst_rows) > 1:
        raise _fail(name, "has more than one `installed` row")
    installed = {}
    for c, (kind, r) in names.items():
        if kind == "load":
            continue
        v = pd.to_numeric(inst_rows[c], errors="coerce").iloc[0] if len(inst_rows) else np.nan
        if not np.isfinite(v) or v <= 0:
            raise _fail(name, f"{kind}:{r} needs its installed MW (> 0) in the `installed` row")
        installed[f"{kind}:{r}"] = float(v)
    body = df[date.str.lower() != INSTALLED]
    hours: dict = {}
    for i, row in body.iterrows():
        line = f"row {int(i) + 2}" if isinstance(i, (int, np.integer)) else f"row {i}"
        try:
            d = dt.date.fromisoformat(str(row["date"]).strip()[:10])
        except ValueError:
            raise _fail(name, f"{line}: date {row['date']!r} is not YYYY-MM-DD (or `installed`)") from None
        he = pd.to_numeric(row["he"], errors="coerce")
        if not np.isfinite(he) or he != int(he) or not 1 <= int(he) <= 24:
            raise _fail(name, f"{line}: hour ending {row['he']!r} is not 1-24")
        key = (d, int(he))
        if key in hours:
            raise _fail(name, f"{line}: {d.isoformat()} hour ending {int(he)} appears twice")
        h = {k: {} for k in KINDS}
        for c, (kind, r) in names.items():
            v = pd.to_numeric(row[c], errors="coerce")
            if kind == "load":
                if not np.isfinite(v) or v < 0:
                    raise _fail(name, f"{line}: {c} must be MW (≥ 0), not {row[c]!r}")
                h[kind][r] = float(v)
            elif np.isfinite(v):
                if v < 0:
                    raise _fail(name, f"{line}: {c} is negative")
                h[kind][r] = float(v)
        hours[key] = h
    if not hours:
        raise _fail(name, "has no hours")
    return Table(name, hashlib.sha256(raw).hexdigest()[:16], cols, installed, hours)


def _areas(case: Case) -> tuple[np.ndarray, dict]:
    """Per bus: its area id; and each area id's names a file may use (its name and its number)."""
    area = case.bus[:, BUS_AREA].astype(int)
    tokens = {a: {norm(case.area_names.get(a, a)), str(a)} for a in np.unique(area).tolist()}
    return area, tokens


def _regions(case: Case, area_of: np.ndarray, tokens: dict, regions: list[str], kind: str, name: str) -> np.ndarray:
    """Per element (by its area): the region that holds its area, else SYSTEM when the file has it, else ""."""
    hold: dict = {}
    for r in regions:
        if r == SYSTEM:
            continue
        for t in r.split("+"):
            for a, names in tokens.items():
                if t in names:
                    if a in hold and hold[a] != r:
                        raise _fail(name, f"area {case.area_names.get(a, a)} is in two {kind} regions ({hold[a]}, {r})")
                    hold[a] = r
    fallback = SYSTEM if SYSTEM in regions else ""
    return np.array([hold.get(int(a), fallback) for a in area_of], dtype=object)


class FileInputs(Base):
    """A run's hours from one inputs file."""

    id = "file"

    def __init__(self, path: Path):
        self.path = Path(path)
        self.title = f"the inputs file {self.path.name}"

    @property
    def table(self) -> Table:
        return read(self.path)

    # ---- the protocol --------------------------------------------------------------------------------------
    def profile(self, case: Case, basis: str = "auto") -> Profile:
        t = self.table
        area, tokens = _areas(case)
        zones = [z for z in t.columns["load"] if z != SYSTEM]
        zone_of = {}
        for a, names in tokens.items():
            hit = [z for z in zones if z in names]
            if hit:
                zone_of[a] = hit[0]
        if zones and len(zone_of) == len(tokens):
            kind, region = "area", np.array([zone_of[int(a)] for a in area], dtype=object)
        elif SYSTEM in t.columns["load"]:
            kind, region = "system", np.array([""] * case.nb, dtype=object)
        else:
            missing = [str(case.area_names.get(a, a)) for a in tokens if a not in zone_of]
            raise _fail(t.name, f"has no load for the case's area{'s' if len(missing) > 1 else ''} "
                                f"{', '.join(missing[:8])}{' …' if len(missing) > 8 else ''}, and no load:SYSTEM column")
        gen_area = area[case.gen_bus]
        wind = _regions(case, gen_area, tokens, t.columns["wind"], "wind", t.name)
        solar = _regions(case, gen_area, tokens, t.columns["solar"], "solar", t.name)
        return Profile(kind, region, wind, "shape" if basis == "auto" else basis, solar)

    def hour_inputs(self, day: dt.date, he: int, source: str = "auto", as_of: str | None = None) -> FileHour:
        if source != "auto" or as_of is not None:
            raise InputsError("an inputs file has one set of values per hour: it takes no `source` or `as_of`",
                              "drop --source and --as-of (they choose a provider's data vintages)")
        h = FileHour(day, he)
        v = self.table.hours.get((day, he))
        if v is None:
            h.src = {"load": "missing", "wind": "missing", "solar": "missing"}
            return h
        h.load, h.wind, h.solar = dict(v["load"]), dict(v["wind"]), dict(v["solar"])
        h.src = {"load": "file", "wind": "file" if h.wind else "missing", "solar": "file" if h.solar else "missing"}
        return h

    def zone_mw(self, h: Hour, kind: str) -> dict:
        load = getattr(h, "load", {})
        if not load:
            return {}
        if kind == "system":
            return {"": h.system_load}
        return {z: mw for z, mw in load.items() if z != SYSTEM}

    def coverage(self) -> dict:
        t = self.table
        k = t.keys
        days = sorted({d for d, _ in k})
        return {"file": t.name, "sha": t.sha, "first": f"{k[0][0].isoformat()}T{k[0][1]:02d}",
                "last": f"{k[-1][0].isoformat()}T{k[-1][1]:02d}", "days": [d.isoformat() for d in days],
                "hours": len(k), "load": t.columns["load"], "wind": t.columns["wind"], "solar": t.columns["solar"],
                "installed": dict(t.installed)}

    def installed(self) -> dict:
        return dict(self.table.installed)

    def bus_load(self, case: Case, prof: Profile, h: Hour, mean: dict | None = None) -> tuple[np.ndarray, dict]:
        zmw = self.zone_mw(h, prof.kind)
        if not zmw:
            raise ValueError(f"no load for {h.ts} in {self.path.name}")
        base = case.bus[:, PD].astype(float)
        pd_ = base.copy()
        for z in np.unique(prof.region):
            m = prof.region == z
            if z not in zmw:
                continue
            cur = float(pd_[m & (pd_ > 0)].sum())
            target = zmw[z] if prof.basis == "absolute" else \
                float(base[m & (base > 0)].sum()) * zmw[z] / max(mean[z], 1e-9)
            if cur > 0:
                pd_[m & (pd_ > 0)] *= target / cur
        return pd_, {}

    def availability(self, case: Case, prof: Profile, h: Hour, installed: dict) -> tuple[np.ndarray, dict]:
        """Per generator: the hour's available MW for wind and solar units (NaN for every other unit, and for a unit
        whose region has no value this hour), and the capacity factors (`SYSTEM`: wind over the system; `SOLAR`:
        solar over the system; `SOLAR:<region>`)."""
        nameplate = np.asarray(case.meta.get("pmax_nameplate", case.gen[:, PMAX]), float)
        fuel = np.asarray(case.gen_fuel)
        out = np.full(case.ng, np.nan)
        wind, solar = getattr(h, "wind", {}), getattr(h, "solar", {})

        def factors(values: dict, kind: str) -> dict:
            return {r: float(np.clip(mw / installed[f"{kind}:{r}"], 0.0, 1.0)) for r, mw in values.items()}

        def system(values: dict, kind: str) -> float:
            if SYSTEM in values:
                return float(np.clip(values[SYSTEM] / installed[f"{kind}:{SYSTEM}"], 0.0, 1.0))
            inst = sum(installed[f"{kind}:{r}"] for r in values)
            return float(np.clip(sum(values.values()) / inst, 0.0, 1.0)) if values else float("nan")

        wcf, scf = factors(wind, "wind"), factors(solar, "solar")
        cf = dict(wcf)
        if wind:
            cf[SYSTEM] = system(wind, "wind")
        cf["SOLAR"] = system(solar, "solar")
        cf |= {f"SOLAR:{r}": v for r, v in scf.items() if r != SYSTEM}
        sreg = prof.solar_region if prof.solar_region is not None else np.array([SYSTEM] * case.ng, dtype=object)
        for fu, reg, f in (("wind", prof.wind_region, wcf), ("solar", sreg, scf)):
            for g in np.flatnonzero(fuel == fu):
                v = f.get(reg[g])
                if v is not None:
                    out[g] = nameplate[g] * v
        return out, cf

    # ---- what a run records ---------------------------------------------------------------------------------
    def default_start(self) -> dt.date | None:
        return self.table.keys[0][0]

    def missing(self, source: str, missing: list[str], total: int) -> InputsError:
        c = self.coverage()
        return InputsError(f"the inputs file {c['file']} has no hour {missing[0]} ({len(missing)} of {total} hours "
                           f"missing); it covers {c['first']}..{c['last']}",
                           f"pick hours the file covers (--start {c['days'][0]}), or add them to the file",
                           "not_found")

    def notes(self, installed: dict) -> dict:
        return {"inputs": "file", "inputs_file": self.path.name,
                "availability": "capacity factor = the file's MW / its installed MW per region"}

    def hash_key(self, opts, inp) -> dict:
        return {"file": self.table.sha}


__all__ = ["FileInputs", "FileHour", "parse", "read"]
