"""The real-file tier: every SPP file in a folder of your own run through the package's own adapters and rungs.

Set `CHATLMP_SPP_REAL` to a folder of SPP files you downloaded yourself from SPP's public portal; with it unset, every
test here skips with that reason. The folder is read only and stays outside the repository (SPP files are never
committed). It may be any tree, and a file may carry a `<folder>__` prefix and a `.head` suffix: a `.head` file is the
first bytes of a whole file, so its last, cut line is dropped and it tests the header and the first rows only.

The checks assert the file-format facts the adapters rely on (the identity, signs, directions, roll-ups), on the
operating day `CHATLMP_SPP_REAL_DAY` (default 2026-11-07). No number measured on a real file is pinned here. A test that
needs a file the folder does not hold skips and says which.
"""
from __future__ import annotations

import datetime as dt
import os
import re
from pathlib import Path

import numpy as np
import pytest

from chatlmp_markets.backcast import check_e0, e0_spec
from chatlmp_spp import data as D
from chatlmp_spp.backcast import run
from chatlmp_spp.backcast.data import SppData
from chatlmp_spp.data import names
from chatlmp_spp.market import on

REAL_ENV = "CHATLMP_SPP_REAL"
SKIP = (f"no SPP files of your own: set {REAL_ENV} to a folder of SPP files you downloaded from SPP's public portal, "
        "kept outside the repository (prefix `<folder>__` and suffix `.head` are understood)")
DAY = dt.date.fromisoformat(os.environ.get("CHATLMP_SPP_REAL_DAY", "").strip() or "2026-11-07")
YMD = DAY.strftime("%Y%m%d")
# Portal products this package has no adapter for; never a parser failure.
NO_PRODUCT = re.compile(r"(Capacity-Gen-Outage-|DAMKT-REGCLEAR-|ESTIMATED_PRICES_|FUEL-ON-MARGIN-|Headroom-Floorroom-|MDFC-LMP-SL-|"
                        r"WEIS-|VER-Curtailments-|DA-VC-|RTBM-REGCLEAR-)")
ALLOWED_ISSUES = {"area_mismatch"}


def _root() -> Path:
    v = os.environ.get(REAL_ENV, "").strip()
    if not v:
        pytest.skip(SKIP)
    return Path(v)


def portal_name(p: Path) -> tuple[str, bool]:
    """(the file's portal name, whether it is a `.head` sample)."""
    n = p.name.split("__", 1)[-1]
    return (n[:-5], True) if n.endswith(".head") else (n, False)


@pytest.fixture(scope="module")
def samples() -> dict[str, tuple[Path, bool]]:
    """{portal name: (path, is a `.head`)}, the whole file preferred over its `.head`."""
    out: dict[str, tuple[Path, bool]] = {}
    for p in sorted(_root().rglob("*")):
        if not p.is_file() or not (p.name.endswith(".csv") or p.name.endswith(".csv.head")):
            continue
        name, head = portal_name(p)
        if name not in out or (out[name][1] and not head):
            out[name] = (p, head)
    if not out:
        pytest.skip(f"{REAL_ENV} holds no .csv or .csv.head file")
    return out


@pytest.fixture(scope="module")
def files_folder(samples, tmp_path_factory) -> Path:
    """A folder of the whole files under their portal names, for the package's own `SppData`."""
    root = tmp_path_factory.mktemp("spp-real")
    for name, (p, head) in samples.items():
        if not head:
            (root / name).symlink_to(p)
    return root


def _need(samples, *wanted: str) -> None:
    missing = [n for n in wanted if n not in samples or samples[n][1]]
    if missing:
        pytest.skip(f"{REAL_ENV} does not hold the whole file: {', '.join(missing)}")


def _first(samples, pattern: str, whole: bool = False) -> str:
    """The first portal name matching `pattern` (whole files only with `whole`), or a skip naming it."""
    found = sorted(n for n, (_, head) in samples.items() if re.fullmatch(pattern, n) and not (whole and head))
    if not found:
        pytest.skip(f"{REAL_ENV} holds no file named like {pattern}")
    return found[0]


def _source(path: Path, head: bool):
    if not head:
        return path
    b = path.read_bytes()
    return b[:b.rfind(b"\n") + 1]  # the cut last line


def _parse(samples, name: str):
    p, head = samples[name]
    fn = names.identify(name)
    return D.parse(_source(p, head), fn.product, day=None if head else fn.day, name=name, version=fn.version)


def test_every_real_file_is_a_known_product_or_a_known_gap(samples):
    unknown = []
    for name in samples:
        try:
            names.identify(name)
        except ValueError:
            if not NO_PRODUCT.match(name):
                unknown.append(name)
    assert not unknown, f"not a product and not listed as a gap: {unknown}"


def test_every_product_file_parses_with_no_issue(samples):
    bad = {}
    for name in samples:
        try:
            fn = names.identify(name)
        except ValueError:
            continue
        if fn.product not in D.ADAPTERS:
            continue
        p = _parse(samples, name)
        kinds = {i.kind for i in p.issues} - ALLOWED_ISSUES
        assert p.records, name
        if kinds:
            bad[name] = sorted(kinds)
    assert not bad, bad


def test_e0_holds_the_published_rules_on_a_real_day(samples, files_folder):
    """Identity and one MEC per area-interval are hard (published rules); the hubs are scored, report-only."""
    sl = f"DA-LMP-SL-{YMD}0100.csv"
    _need(samples, sl, f"DA-LMP-B-{YMD}0100.csv", "Hub_Definitions.csv", f"DA-BC-{YMD}0100.csv")
    assert not _parse(samples, sl).issues_of("identity")
    board = run.scoreboard("E0", days=[DAY], data=SppData(files_folder))
    assert board.ok is True, board.reasons


def test_e1_runs_and_reports(samples, files_folder):
    _need(samples, f"DA-LMP-SL-{YMD}0100.csv", f"DA-LMP-B-{YMD}0100.csv", "Hub_Definitions.csv", f"DA-BC-{YMD}0100.csv")
    board = run.scoreboard("E1", days=[DAY], data=SppData(files_folder))
    # E1 is report-only, so "not checked" (None) with no reason; `assert board.ok` could not fail on an empty board
    assert board.ok is None and board.reasons == [], board.reasons
    assert board.stat("E1", "congestion_heldout", stat="median") is not None
    assert board.stat("E1", "loss_heldout", stat="median") is not None


def test_one_real_time_interval_is_exact(samples):
    name = _first(samples, r"RTBM-LMP-SL-\d{12}\.csv", whole=True)
    p = _parse(samples, name)
    m = on(DAY)
    rep = check_e0(m, e0_spec(m, "rtbm_lmp_by_location"), D.lmp.frame(p.records))
    assert p.records and not rep.reasons, rep.reasons


def test_dc_tie_rows_carry_their_direction_and_are_signed(samples):
    for pattern in (r"DA-DC-TIEFLOW-\d{8}\.csv", r"RT-DC-TIEFLOW-\d{8}\.csv"):
        recs = _parse(samples, _first(samples, pattern)).records
        assert all(r.mw >= 0 for r in recs if r.direction == "EW") and all(r.mw <= 0 for r in recs if r.direction == "WE")
        assert {r.direction for r in recs} == {"EW", "WE"}


def test_binding_flowgates_are_posted_negative(samples):
    fg = [r for r in _parse(samples, _first(samples, r"DA-BC-\d{8}0100\.csv")).records if r.type == "FG" and r.shadow_price]
    assert fg and all(r.shadow_price < 0 for r in fg)


def test_nsi_is_net_export(samples):
    """NSI has the sign of cleared supply less cleared demand, not its opposite."""
    recs = _parse(samples, _first(samples, r"DA-MC-\d{8}0100\.csv")).records
    bal = np.array([sum(r.get(c) or 0 for c in ("generation", "cleared_dr", "cleared_virtual_offer"))
                    - sum(r.get(c) or 0 for c in ("cleared_demand_bid", "cleared_fixed_demand_bid", "cleared_virtual_bid")) for r in recs])
    nsi = np.array([r.get("nsi") for r in recs], dtype=float)
    assert np.mean(np.abs(nsi - bal)) < np.mean(np.abs(nsi + bal))


def test_reserve_files_have_area_rollups(samples):
    recs = _parse(samples, _first(samples, r"DA-MCP-\d{8}0100\.csv")).records
    assert {r.zone for r in recs if r.rollup} == {"SPP", "SWPW"} and {r.area for r in recs if r.zone == "SWPW"} == {"SWPW"}


def test_the_ttc_file_reads_both_tables(samples):
    if "TTC_Updates.csv" not in samples:
        pytest.skip(f"{REAL_ENV} does not hold TTC_Updates.csv")
    assert {r.section for r in _parse(samples, "TTC_Updates.csv").records} == {"active", "upcoming"}


def test_the_rtbm_offer_file_has_quantities_with_no_price(samples):
    recs = _parse(samples, _first(samples, r"RTBM-ENERGY-OFFERS-\d{12}\.csv", whole=True))
    assert not recs.issues_of("half_point") and sum(r.mw_only is not None for r in recs.records) > 0


def test_the_node_registry_builds_from_real_modeling_reports(samples, files_folder):
    _need(samples, "SL_to_Pnode_to_Zone_with_Area.csv", "Hub_Definitions.csv")
    reg = SppData(files_folder).registry(DAY)
    assert reg is not None
