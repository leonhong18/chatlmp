"""The real-file tier: every adapter and rung E0 and E1 on real NYISO files, for anyone who has them.

Set `CHATLMP_NYISO_SAMPLES` to a folder of files under NYISO's own names (`<YYYYMMDD>damlbmp_gen.csv`, `generator.csv`,
...; a bid zip can sit in a `biddata/` subfolder, under any name, since its member carries NYISO's). Every test skips with
that reason when the variable is unset. Files stay where they are, are read only and are copied under pytest's temporary
folder in the filed layout (`files.py`); nothing from a real file may be committed (AGENTS.md "Never do").

Every check runs on whatever days the folder holds and is either a structural bar that any valid file meets (every file
parsed, a repeated stamp reported, a score over no more rows than the file has) or a rung's hard bar from
`backcast/ladder.py`. No count, spread or stamp measured on a particular real day is pinned here.
"""
from __future__ import annotations

import datetime as dt
import os
import shutil
import zipfile
from collections import defaultdict
from pathlib import Path

import pytest
from conftest import ENV  # noqa: F401  (the sandbox is set before the core imports)
from test_data import BY_DATASET

from chatlmp_nyiso import data
from chatlmp_nyiso.backcast import provider as prov
from chatlmp_nyiso.backcast import run as R
from chatlmp_nyiso.data import constraints, flows
from chatlmp_nyiso.data._base import AdapterError, parse_name

ENV_VAR = "CHATLMP_NYISO_SAMPLES"
SAMPLES = os.environ.get(ENV_VAR) or ""
# A file known not to hold data, and why (a description of a format).
NOT_DATA = {"bid_desc.txt": "a description of the bid files",
            "NYISO_3_Month_Bid_Data_Release_Description_V1.pdf": "a description of the bid files"}
WEB_PAGE = "a saved web page (an error page saved under a file name?), not data"
NOT_A_NAME = "not a NYISO file name this package reads"


def folder() -> Path:
    if not SAMPLES or not Path(SAMPLES).is_dir():
        pytest.skip(f"no real NYISO files: set {ENV_VAR} to a folder of files under NYISO's own names to run this tier")
    return Path(SAMPLES)


def product_of(path: Path) -> str | None:
    """The product a saved file holds, from its name or (a renamed zip) its one member's; None if neither is NYISO's."""
    names = [path.name]
    if path.suffix == ".zip":
        with zipfile.ZipFile(path) as z:
            members = z.namelist()
        if len(members) == 1:
            names.insert(0, members[0])
    for name in names:
        try:
            fn = parse_name(name)
        except AdapterError:
            continue
        key = BY_DATASET.get(fn.dataset)
        if key:
            return f"{key}.month" if fn.form == "monthly" and not key.startswith("bids-") else key
    return None


def is_web_page(path: Path) -> bool:
    with path.open("rb") as fh:
        head = fh.read(64)
    return head.lstrip()[:15].lower().startswith((b"<!doctype", b"<html"))


def inventory() -> tuple[dict[Path, str], dict[Path, str]]:
    """(file -> product) and (file -> why it is not read)."""
    root, mapped, other = folder(), {}, {}
    for p in sorted(x for x in root.rglob("*") if x.is_file() and not x.name.startswith(".")):
        if p.name in NOT_DATA:
            other[p] = NOT_DATA[p.name]
            continue
        key = product_of(p)
        if key:
            mapped[p] = key
        else:
            other[p] = WEB_PAGE if is_web_page(p) else NOT_A_NAME
    return mapped, other


@pytest.fixture(scope="module")
def archive(tmp_path_factory) -> Path:
    """The day files of the folder, copied into the filed layout (read-only input, a temporary output)."""
    mapped, _ = inventory()
    root = tmp_path_factory.mktemp("real-archive")
    daily = {p: (key, parse_name(p.name)) for p, key in mapped.items()
             if not (key.endswith(".month") or key.startswith("bids-"))}
    dated = [fn.day for _, fn in daily.values() if fn.day]
    snapshot_day = max(dated) if dated else dt.date.today()  # a snapshot has no day of its own: filed under the latest
    for p, (key, fn) in daily.items():
        d = root / key / (fn.day or snapshot_day).isoformat()
        d.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(p, d / p.name)
    return root


def days_with(archive: Path, *products: str) -> list[dt.date]:
    """The days the archive holds a file of every one of `products`."""
    sets = []
    for product in products:
        folder_ = archive / product
        sets.append({dt.date.fromisoformat(d.name) for d in folder_.iterdir() if d.is_dir()} if folder_.is_dir() else set())
    return sorted(set.intersection(*sets)) if sets else []


# ---- every saved file -----------------------------------------------------------------------------------------------
def test_every_saved_file_is_parsed_or_said_why_not():
    mapped, other = inventory()
    assert mapped or other, f"nothing in {SAMPLES}"
    failures = []
    for p, key in mapped.items():
        try:
            t = data.parse(key, p)
        except AdapterError as e:
            failures.append(f"{p.name} as {key}: {e}")
            continue
        if not len(t):
            failures.append(f"{p.name} as {key}: no rows")
    assert not failures, failures
    unknown = {p.name: why for p, why in other.items() if why == NOT_A_NAME}
    assert not unknown, f"not accounted for: {unknown}"


def test_a_saved_web_page_is_refused():
    _, other = inventory()
    hits = [p for p, why in other.items() if why == WEB_PAGE]
    if not hits:
        pytest.skip("no saved web page in this folder")
    with pytest.raises(AdapterError, match="HTML page"):
        data.parse("dam-lbmp-zone", hits[0])


def test_every_name_in_the_folder_still_reads_on_a_repeat():
    # a smoke of the parse caches: a second read of a real file is the same records
    mapped, _ = inventory()
    small = [(p, k) for p, k in mapped.items() if p.stat().st_size < 2_000_000][:3]
    if not small:
        pytest.skip("no small file to read twice")
    for p, key in small:
        assert data.parse(key, p).records == data.parse(key, p).records


# ---- repeated real-time stamps -----------------------------------------------------------------------------------------
def test_a_repeated_real_time_stamp_is_kept_and_reported(archive):
    files = prov.NyisoData(archive).files
    seen = 0
    for product, latest in (("rt-constraints", constraints.latest), ("interface-flows", flows.latest)):
        for day in days_with(archive, product):
            t = files.table(product, day)
            repeats = len(t) - len(latest(t.records))
            assert repeats >= 0
            assert (repeats > 0) == ("repeated" in {i.kind for i in t.issues}), (product, day)
            seen += 1
    if not seen:
        pytest.skip("no real-time constraint or interface file in the folder")


# ---- E0 ---------------------------------------------------------------------------------------------------------------
def test_e0_meets_the_hard_bars(archive):
    days = prov.NyisoData(archive).price_days()
    if not days:
        pytest.skip("no day-ahead generator file in the folder")
    rep = R.run("E0", root=archive, days=days)
    assert rep["ok"] is True, rep["reasons"]


def test_e0_scores_the_identity_within_one_posted_cent_over_the_file_rows(archive):
    days = days_with(archive, "dam-lbmp-gen")
    if not days:
        pytest.skip("no day-ahead generator file in the folder")
    files = prov.NyisoData(archive).files
    for day in days:
        rep = R.run("E0", root=archive, days=[day])
        assert rep["ok"] is True, rep["reasons"]
        scores = {s["metric"]: s for s in rep["scoreboard"].to_json()["bars"]}
        da = scores["identity:damlbmp_gen"]
        assert 0 < da["n"] <= len(files.table("dam-lbmp-gen", day)) and da["value"] <= 0.01 + 1e-9, day
        if "identity:realtime_gen" in scores:
            assert scores["identity:realtime_gen"]["n"] > 0 and scores["identity:realtime_gen"]["value"] <= 0.02 + 1e-9


def _spread(table) -> dict:
    by = defaultdict(list)
    for r in table.records:
        by[r.interval_end].append(r.lbmp - r.losses + r.congestion)
    return {t: max(v) - min(v) for t, v in by.items()}


def test_the_implied_reference_price_spread_is_within_two_cents(archive):
    files = prov.NyisoData(archive).files
    seen = 0
    for product in ("dam-lbmp-gen", "rt-lbmp-gen"):
        for day in days_with(archive, product):
            spread = _spread(files.table(product, day))
            assert max(spread.values()) <= 0.02 + 1e-9, (product, day)
            seen += 1
    if not seen:
        pytest.skip("no generator price file in the folder")


def test_seconds_weighting_reproduces_the_posted_hourly_real_time_price(archive):
    days = days_with(archive, "rt-lbmp-gen", "rt-tw-lbmp-gen")
    if not days:
        pytest.skip("no day with both an RTD generator file and a time-weighted generator file")
    for day in days:
        rep = R.run("E0", root=archive, days=[day])
        tw = next(s for s in rep["scoreboard"].to_json()["scores"]
                  if s["metric"] == "time_weighted:generators" and s["hour_class"] == "all")
        assert tw["max"] <= 0.01 + 1e-9, day


# ---- E1 ---------------------------------------------------------------------------------------------------------------
def test_e1_meets_the_day_ahead_read_off_bar(archive):
    days = prov.NyisoData(archive).price_days()
    if not days or not any((archive / "dam-constraints" / d.isoformat()).is_dir() for d in days):
        pytest.skip("no day with both a day-ahead generator file and a day-ahead constraint file")
    rep = R.run("E1", root=archive, days=days)
    assert rep["ok"] is True, rep["reasons"]


def test_e1_scores_the_real_time_read_off_without_a_bar_on_it(archive):
    days = days_with(archive, "rt-lbmp-gen", "rt-constraints")
    if not days:
        pytest.skip("no day with both a real-time generator file and a real-time constraint file")
    rep = R.run("E1", root=archive, days=days)
    board = rep["scoreboard"].to_json()
    assert not [b for b in board["bars"] if b["metric"] == "readoff_spread_rt"]
    assert any(s["metric"] == "readoff_spread_rt" for s in board["scores"])
