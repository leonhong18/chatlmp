"""The real-file tier: every adapter and rungs E0 and E1 on OASIS files you downloaded yourself. It reads the folder named
by `CHATLMP_CAISO_REAL_FILES` (searched recursively; each zip recognised by the OASIS names of its members, so any folder
layout works), and skips with that reason when the variable is unset. Real files are never committed and never copied
anywhere but the git-ignored `sandbox/` folder, which is removed afterwards. No figure from them is asserted or kept: the
tests check that the files read, not what they hold.

    CHATLMP_CAISO_REAL_FILES=/path/to/your/oasis/downloads uv run --package chatlmp-caiso pytest markets/caiso/tests/test_real_files.py -v -s
"""
from __future__ import annotations

import collections
import datetime as dt
import math
import os
import shutil
import zipfile
from pathlib import Path

import pytest

import hardening_support as H
from chatlmp_caiso import files as F
from chatlmp_caiso import importer
from chatlmp_caiso.backcast.provider import CaisoData
from chatlmp_caiso.backcast.run import scoreboard
from chatlmp_caiso.data import oasis as O
from chatlmp_markets.data import unread

ENV = "CHATLMP_CAISO_REAL_FILES"
FOLDER = os.environ.get(ENV, "").strip()
REASON = (f"${ENV} is not set: it names a folder of your own OASIS downloads (zips as OASIS serves them, in any layout); "
          "the real files stay outside git")
pytestmark = [pytest.mark.real_files, pytest.mark.skipif(not FOLDER, reason=REASON)]

# A report a member names -> (adapter module, the issues a real file of it is allowed to have). `missing` is allowed for
# reports downloaded for part of a day (a shorter request than the day the file name covers).
ADAPTERS = {"PRC_LMP": ("lmp", {"missing"}), "PRC_RTPD_LMP": ("lmp", set()), "PRC_INTVL_LMP": ("lmp", set()),
            "PRC_HASP_LMP": ("lmp", set()), "CAP_PRC_GRP": ("capacity", set()), "PRC_NOMOGRAM": ("constraints", set()),
            "PRC_AS": ("reserves", set()), "SLD_FCST": ("forecasts", {"missing"}), "TRNS_OUTAGE": ("outages", set()),
            # a blank SELFSCHEDMW is reported
            "PUB_BID": ("bids", {"missing"}), "ATL_APNODE": ("registry", set())}
# The product of a report, for the name and header rules of `caiso.import`.
PRODUCT_OF = {"PRC_NOMOGRAM": "dam-nomogram", "PRC_AS": "dam-as-prices", "SLD_FCST": "load-forecast-dam",
              "TRNS_OUTAGE": "trns-outage", "ATL_APNODE": "atl-apnode"}


class Download:
    """One saved zip: its members' names, and what it holds."""

    def __init__(self, path: Path):
        self.path = path
        with zipfile.ZipFile(path) as z:
            self.members = [m for m in z.namelist() if not m.endswith("/")]
        self.error = next((m for m in self.members if m.lower().endswith(".xml")), None)
        self.csvs = [m for m in self.members if m.lower().endswith(".csv")]

    @property
    def report(self) -> str | None:
        if self.error or not self.csvs:
            return None
        try:
            return O.parse_name(self.csvs[0]).report
        except O.FormatError:
            return None

    @property
    def stem(self) -> str:
        """The name OASIS gives this download (the saved name may be anything): a member's stem for a SingleZip; for the
        group `DAM_LMP_GRP`, its name."""
        first = O.parse_name(self.csvs[0])
        days = f"{first.start:%Y%m%d}_{first.end:%Y%m%d}"
        if self.report == "PRC_LMP" and len(self.csvs) > 1:
            return f"{days}_DAM_LMP_GRP_N_N_v{first.version}_csv"
        return Path(self.csvs[0]).stem

    @property
    def day(self) -> dt.date:
        return O.parse_name(self.csvs[0]).start


@pytest.fixture(scope="module")
def downloads() -> list[Download]:
    root = Path(FOLDER).expanduser()
    assert root.is_dir(), f"${ENV} is {FOLDER}, not a folder"
    return [Download(p) for p in sorted(root.rglob("*.zip"))]


def _usable(downloads: list[Download], *reports: str) -> list[Download]:
    return [d for d in downloads if d.report in reports]


@pytest.fixture(scope="module")
def archive(downloads) -> Path:
    """The saved price and constraint files, under their OASIS names in a files folder under `sandbox/` (removed
    afterwards)."""
    root = H.fresh("real-files")
    placed = 0
    for d in downloads:
        product = {"PRC_LMP": "dam-lmp-grp", "PRC_NOMOGRAM": "dam-nomogram"}.get(d.report or "")
        if product is None or not d.csvs:
            continue
        out = root / product / d.day.isoformat()
        out.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(d.path, out / f"{d.stem}.zip")
        placed += 1
    if not placed:
        pytest.skip(f"no price or constraint file in ${ENV}")
    yield root
    shutil.rmtree(root)


@pytest.fixture(scope="module")
def data(archive) -> CaisoData:
    return CaisoData(archive, results=archive.parent / "real-files-results")


# ---- every saved file -----------------------------------------------------------------------------------------------
def test_every_saved_download_is_accounted_for(downloads):
    """Each zip is an adapter's file or an OASIS error; nothing unknown is passed over in silence."""
    assert downloads, f"no zips under ${ENV}"
    rows = collections.Counter()
    unknown = []
    for d in downloads:
        if d.error:
            rows["error file"] += 1
        elif d.report in ADAPTERS:
            rows[d.report] += 1
        else:
            unknown.append((d.path.name, d.members[:3]))
    print("\nsaved OASIS downloads:", dict(rows))
    assert not unknown, f"not a known report or error file: {unknown}"


def test_every_adapter_reads_its_real_files(downloads):
    failures, seen = [], collections.Counter()
    from importlib import import_module

    for d in downloads:
        if d.report not in ADAPTERS:
            continue
        module, allowed = ADAPTERS[d.report]
        adapter = import_module(f"chatlmp_caiso.data.{module}")
        res = adapter.parse(d.path)
        kinds = {i.kind for i in res.issues}
        seen[d.report] += len(res.records)
        print(f"{d.report:14s} {d.csvs[0]:56s} {len(res.records):7d} records  issues {sorted(kinds) or 'none'}")
        if not res.records:
            failures.append(f"{d.path}: no records")
        extra = kinds - allowed
        if extra:
            failures.append(f"{d.path}: issues {sorted(extra)} ({[str(i) for i in res.issues[:3]]})")
    assert not failures, "\n".join(failures)
    assert seen, f"no parseable report under ${ENV}"


def test_error_files_raise_what_oasis_said(downloads):
    errors = [d for d in downloads if d.error]
    if not errors:
        pytest.skip(f"no OASIS error file under ${ENV}")
    codes = collections.Counter()
    for d in errors:
        with pytest.raises(O.OasisError) as e:
            O.members(d.path)
        assert e.value.code in (1000, 1001, 1004) and e.value.desc
        codes[e.value.code] += 1
    print("\nOASIS error files by code:", dict(codes))


def test_bid_rows_have_an_hour_each(downloads):
    from chatlmp_caiso.data import bids

    files = _usable(downloads, "PUB_BID")
    if not files:
        pytest.skip(f"no PUB_BID file under ${ENV}")
    for d in files:
        res = bids.parse(d.path)
        assert all(r.seconds == 3600 for r in res.records)
        assert not [r for r in res.records if r.interval_end.minute or r.interval_end.second]


@pytest.mark.parametrize("report", sorted(PRODUCT_OF))
def test_import_takes_a_real_file_under_its_oasis_name(downloads, report):
    """`caiso.import`'s name and content rules on a real file under its OASIS name (copied into `sandbox/` only)."""
    files = _usable(downloads, report)
    if not files:
        pytest.skip(f"no {report} file under ${ENV}")
    box = H.fresh(f"real-import-{report.lower()}")
    try:
        for d in files:
            named = box / "given" / f"{d.stem}.zip"
            named.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(d.path, named)
            hit = F.identify(named.name)
            assert hit is not None and hit.product == PRODUCT_OF[report], named.name
            assert importer.check_content(named, F.BY_KEY[hit.product]) is None
    finally:
        shutil.rmtree(box)


# ---- the ladder ------------------------------------------------------------------------------------------------------
def _days(data: CaisoData) -> list[dt.date]:
    days = data.price_days()
    if not days:
        pytest.skip(f"no day-ahead price file under ${ENV}")
    return days


def test_e0_holds_on_every_saved_day(data):
    """The identity bar on every saved day, and one energy price per BAA and hour. A saved file that holds only part of its
    day is not a scored day: E0's coverage check fails it, as `markets backcast` does, while its identity still holds."""
    for day in _days(data):
        rep = scoreboard(data, "E0", start=day, days=1)
        hours = unread(data.prices(day))[0]["interval_end"].nunique()
        print(f"{day}: E0 ok={rep.ok}; {hours} hours; identity max {rep.hard.stat('E0', 'identity', stat='max'):.8f}; "
              f"issues {rep.issues[:2]}")
        if hours >= 23:
            assert rep.ok, (day, rep.reasons)
        else:
            assert rep.ok is False and any("coverage" in r for r in rep.reasons), (day, rep.reasons)
        assert rep.hard.stat("E0", "identity", stat="max") <= 2e-5 + 1e-9


def test_each_area_has_one_energy_price_per_interval(data):
    """The per-BAA MEC: every priced node of a saved day falls in one BAA's series."""
    for day in _days(data):
        frame, found = unread(data.prices(day))
        if frame is None:
            continue
        per = frame.groupby(["area", "interval_end"])["LMP_ENE_PRC"].nunique()
        print(f"\n{day}: areas {sorted(frame['area'].unique())}; nodes matching no BAA: "
              f"{[m for m in found if 'match no BAA' in m][:1]}")
        assert per.max() == 1, per[per > 1].head()


def test_e1_runs_and_its_numbers_are_stated(data):
    """E1 on the newest saved day with binding constraints. Its bars are report-only: this test holds what real files
    impose (no wrong-sign shadow prices) and prints the result on your machine; it does not gate on the residual."""
    with_constraints = [d for d in _days(data) if data.files("dam-nomogram", d)]
    if not with_constraints:
        pytest.skip(f"no PRC_NOMOGRAM file beside a price file under ${ENV}")
    day = max(with_constraints)
    rep = scoreboard(data, "E1", start=day, days=1)
    if not rep.e1:
        pytest.skip(f"E1 cannot run on {day}: {rep.without_data or rep.reasons}")
    e = rep.e1[0]
    print(f"\n{day}: E1 over {e.intervals} intervals, {e.locations} locations, {e.constraints} constraints")
    print(f"  congestion held-out median ${e.congestion['median']:.4f} p99 ${e.congestion['p99']:.4f} over "
          f"{e.congestion['n']} location-intervals")
    print(f"  loss held-out median ${e.loss['median']:.4f} p99 ${e.loss['p99']:.4f} over {e.loss['n']} location-intervals")
    print(f"  visibility: {[(g.area, g.n, round(g.median, 4), round(g.p99, 4), g.flagged) for g in rep.visibility]}")
    assert not [r for r in rep.reasons if "negative canonical shadow prices" in r], rep.reasons
    assert math.isfinite(e.congestion["median"]) and math.isfinite(e.loss["median"])
    # the residual bars are report-only: scored, and never a reason
    assert not [r for r in rep.reasons if "held-out residual" in r], rep.reasons
    print(f"  ok {rep.ok}; reasons {list(rep.reasons)[:3]}")
