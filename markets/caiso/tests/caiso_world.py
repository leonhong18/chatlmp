"""A small synthetic CAISO files folder for the op and hardening tests, laid out as `caiso import` files it
(`<product>/<YYYY-MM-DD>/<OASIS name>`): three EDAM days of prices and constraints (`synthetic_caiso`), the capacity prices
and pricing-node list from the OASIS fixtures, published requirements, and GHG allowance prices. Everything is invented
(values, ids, dates), except the ELAP id `ELAP_PACE`, the example the OASIS Interface Specification itself gives
(`ELAP_PACE-APND`), which the footprint op's reading of the list needs; `ELAP_SYNB` beside it is invented and names no
footprint area. Nothing is fetched."""
from __future__ import annotations

import datetime as dt
import shutil
from pathlib import Path

import synthetic_caiso as W
from oasis_fixtures import build, find

D1, D2, D3 = dt.date(2026, 10, 1), dt.date(2026, 10, 2), dt.date(2026, 10, 3)
IR_DAY = dt.date(2026, 11, 1)
PRE_EDAM = dt.date(2026, 4, 15)
DAYS = (D1, D2, D3)
HOURS = [f"{h:02d}" for h in range(24)]


def _zip(root: Path, product: str, day: dt.date, fragment: str, *, transform=None) -> None:
    """A fixture zipped under `day`'s OASIS name (the readers know a file's day by its name): a fixture of another day
    keeps its rows and is named for `day`."""
    out = root / product / day.isoformat()
    out.mkdir(parents=True, exist_ok=True)
    stem = find(fragment).name
    build(fragment, out, name=f"{day:%Y%m%d}_{day:%Y%m%d}{stem[17:]}.zip", transform=transform)


def atl_row(apnode: str, kind: str, start_gmt: str = "2020-01-01T08:00:00-00:00",
            start: str = "2020-01-01T00:00:00") -> str:
    """One invented row of an ATL_APNODE list (the start days are round, invented dates)."""
    return (f"{apnode}-APND,{kind},,{apnode},,N,,,,,,{start_gmt},2031-01-01T07:59:59-00:00,"
            f"{start},2030-12-31T23:59:59\n")


def add_atl(root: Path, day: dt.date = IR_DAY, rows: str | None = None) -> None:
    """An invented pricing-node list: the fixture's rows plus `rows` (default: the ELAP for PACE and one for `SYNB`, an
    invented code no footprint area has, with invented start days)."""
    extra = rows if rows is not None else (atl_row("ELAP_PACE", "DEPZ") +
                                           atl_row("ELAP_SYNB", "DEPZ", "2021-06-01T07:00:00-00:00", "2021-06-01T00:00:00"))
    _zip(root, "atl-apnode", day, "ATL_APNODE", transform=lambda name, text: text.rstrip("\n") + "\n" + extra)


def add_capacity(root: Path, day: dt.date = IR_DAY) -> None:
    _zip(root, "dam-cap-prc-grp", day, "DAM_CAP_PRC_GRP")
    ymd = f"{day:%Y%m%d}"
    span = f"{ymd}_{ymd}"
    stem = f"{span}_DAM_CAP_REQ_AWRD_GRP_N_N_v1_csv"
    member = f"{span}_CAP_REQ_AWRD_GRP_N_v1.csv"
    head = "INTERVALSTARTTIME_GMT,INTERVALENDTIME_GMT,OPR_DT,OPR_HR,OPR_INTERVAL,BAA_ID,PRODUCT,MARKET_RUN_ID,XML_DATA_ITEM,MW,GROUP\n"
    rows = []
    start = dt.datetime(day.year, day.month, day.day, 7)
    for he in range(1, 3):
        a, b = start + dt.timedelta(hours=he - 1), start + dt.timedelta(hours=he)
        for baa, mw in (("CISO", 900.0), ("PACE", 120.0)):
            rows.append(f"{a:%Y-%m-%dT%H:%M:%S}-00:00,{b:%Y-%m-%dT%H:%M:%S}-00:00,{day},{he},0,{baa},IRU,DAM,"
                        f"REQUIREMENT_MW,{mw},1\n")
    out = root / "dam-cap-req-awrd" / day.isoformat()
    out.mkdir(parents=True, exist_ok=True)
    W._zip(out / f"{stem}.zip", {member: head + "".join(rows)})


def add_allowance(root: Path, day: dt.date) -> None:
    ymd = f"{day:%Y%m%d}"
    stem = f"{ymd}_{ymd}_PRC_GHG_ALLOWANCE_N_20261002_00_30_00_v1"
    head = "INTERVALSTARTTIME_GMT,INTERVALENDTIME_GMT,OPR_DT,OPR_HR,OPR_INTERVAL,GHG_REGION,MARKET_RUN_ID,XML_DATA_ITEM,MW,GROUP\n"
    a = dt.datetime(day.year, day.month, day.day, 7)
    b = a + dt.timedelta(days=1)
    row = f"{a:%Y-%m-%dT%H:%M:%S}-00:00,{b:%Y-%m-%dT%H:%M:%S}-00:00,{day},1,0,CA,GHG,ALLOWANCE_PRC,31.5,1\n"
    out = root / "ghg-allowance" / day.isoformat()
    out.mkdir(parents=True, exist_ok=True)
    W._zip(out / f"{stem}.zip", {f"{stem}.csv": head + row})


def add_day(root: Path, day: dt.date, seed: int = 7) -> None:
    w = W.energy_world(seed=seed, day=day)
    W.write_prices(root, w)
    W.write_constraints(root, w)


def build_archive(root: Path, *, e2: bool = False, pre_edam: bool = False, mark_synthetic: bool = True) -> Path:
    """The archive, marked as invented (`synthetic_caiso.mark`); `mark_synthetic=False` only for a test of what a real archive,
    which carries no mark, says."""
    W.mark(root)
    for i, day in enumerate(DAYS):
        add_day(root, day, seed=7 + i)
        add_allowance(root, day)
    if e2:
        W.write_market(root, W.market_world(day=D1))
    if pre_edam:
        add_day(root, PRE_EDAM, seed=11)
    add_capacity(root)
    add_capacity(root, IR_DAY + dt.timedelta(days=1))  # a second day, for windows (the same synthetic rows)
    add_atl(root)
    if not mark_synthetic:
        (root / W.SYNTHETIC_FILE).unlink()
    return root


def clone(src: Path, dst: Path) -> Path:
    shutil.copytree(src, dst)
    return dst
