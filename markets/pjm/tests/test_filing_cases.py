"""Filing and file-reader regressions, each reproduced as the user meets it: the generic ops read
PJM's files through `PjmData` (`markets decompose --market pjm`), the node build through `model_files.registry_rows`,
`pjm reserves` through the reserve adapter. Every file here is written by the test, with invented values in PJM's
layouts; nothing is real PJM data.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from chatlmp_pjm import data
from chatlmp_pjm.backcast.provider import ARCHIVE_ENV, PjmData
from chatlmp_pjm.data import model_files as M, prices, reserves
from chatlmp_pjm.data.common import AdapterError, Parsed

from conftest import PLUGINS, sandbox_env

DAY = dt.date(2026, 8, 4)
HEAD = ("datetime_beginning_utc,datetime_beginning_ept,pnode_id,pnode_name,voltage,equipment,type,zone,"
        "system_energy_price_da,total_lmp_da,congestion_price_da,marginal_loss_price_da,row_is_current,version_nbr\n")


def _row(hour_utc: int, lmp: float, cur: str, ver: int, pnode: int = 5000001) -> str:
    """One da_hrl_lmps row on 2026-08-04 (EPT = UTC - 4), energy = LMP, no congestion or loss."""
    def clock(h):
        return f"{h % 12 or 12}:00:00 {'PM' if h >= 12 else 'AM'}"
    return f"8/4/2026 {clock(hour_utc)},8/4/2026 {clock(hour_utc - 4)},{pnode},N,,,LOAD,AECO,{lmp},{lmp},0,0,{cur},{ver}\n"


def _aged(path: Path, seconds_ago: float) -> None:
    t = time.time() - seconds_ago
    os.utime(path, (t, t))


def _cli(env, *args):
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *args], capture_output=True, text=True, env=env,
                       stdin=subprocess.DEVNULL, timeout=300)
    doc = json.loads(p.stdout) if p.stdout.strip().startswith("{") else {}
    return p.returncode, doc.get("result", doc), p


# ---- a lone superseded row -----------------------------------------------------------------------------------------
def test_a_lone_row_that_is_not_current_is_reported_not_kept_silently():
    """The only row for a pnode-interval says row_is_current FALSE: it is still the best figure the file holds,
    so it is kept, but the reader says that it is not the current version."""
    p = prices.parse("da_hrl_lmps", HEAD + _row(9, 99.99, "FALSE", 1) + _row(10, 35.57, "TRUE", 2))
    assert [r.lmp for r in p.records] == [99.99, 35.57]
    said = [i for i in p.issues if "not current" in i]
    assert said and "5000001" in said[0] and "row_is_current" in said[0], p.issues


def test_a_lone_superseded_row_is_named_by_the_generic_op(tmp_path):
    """Where the agent meets it: `markets decompose --market pjm` carries the reader's finding in `issues`."""
    (tmp_path / "da_hrl_lmps.csv").write_text(HEAD + _row(9, 99.99, "FALSE", 1))
    env = sandbox_env(CHATLMP_PLUGINS=PLUGINS, **{ARCHIVE_ENV: str(tmp_path)})
    code, res, p = _cli(env, "markets", "decompose", "--market", "pjm", "--day", DAY.isoformat())
    assert any("not current" in i for i in res.get("issues", [])), (code, p.stdout[-1500:], p.stderr[-1500:])


# ---- versions across files ------------------------------------------------------------------------------------------
def test_an_older_version_filed_later_does_not_roll_the_price_back(tmp_path):
    """Version 2 (current) is in one export, version 1 (superseded) in an export saved later: the price is
    version 2's, ranked as the reader ranks rows inside one file (row_is_current, then version_nbr), and the superseded
    row from the other file is reported."""
    v2 = tmp_path / "da_hrl_lmps_20260804.csv"
    v1 = tmp_path / "da_hrl_lmps_20260805.csv"
    v2.write_text(HEAD + _row(10, 99.0, "TRUE", 2))
    v1.write_text(HEAD + _row(10, 11.0, "FALSE", 1))
    _aged(v2, 100)
    _aged(v1, 0)
    read = PjmData(tmp_path).prices(DAY)
    assert read.frame["total_lmp_da"].tolist() == [99.0]
    assert any("superseded" in i and "da_hrl_lmps_20260805.csv" in i for i in read.issues), read.issues


def test_a_newer_export_of_the_same_version_still_wins(tmp_path):
    """The other side: the same version re-exported later (a correction under one version) is still read from the
    newer file, as before."""
    a, b = tmp_path / "da_hrl_lmps_20260804.csv", tmp_path / "da_hrl_lmps_20260805.csv"
    a.write_text(HEAD + _row(10, 30.0, "TRUE", 1))
    b.write_text(HEAD + _row(10, 31.0, "TRUE", 1))
    _aged(a, 100)
    _aged(b, 0)
    assert PjmData(tmp_path).prices(DAY).frame["total_lmp_da"].tolist() == [31.0]


HEAD_NO_VERSION = ("datetime_beginning_utc,datetime_beginning_ept,pnode_id,pnode_name,voltage,equipment,type,zone,"
                   "system_energy_price_da,total_lmp_da,congestion_price_da,marginal_loss_price_da\n")


@pytest.mark.parametrize("newer", ["no version columns", "same version, flag blank"])
def test_a_newer_export_that_does_not_state_its_version_still_wins(tmp_path, newer):
    """Versions decide across files only where both rows state them. An older export says
    TRUE, version 1, $30; a newer one, saved without the version columns (or at version 1 with a blank flag), says $31.
    Nothing says the newer one is older, so it wins: the later file decides, as it does for rows with no version."""
    a, b = tmp_path / "da_hrl_lmps_20260804.csv", tmp_path / "da_hrl_lmps_20260805.csv"
    a.write_text(HEAD + _row(10, 30.0, "TRUE", 1))
    if newer == "no version columns":
        b.write_text(HEAD_NO_VERSION + _row(10, 31.0, "", 0).rsplit(",", 2)[0] + "\n")
    else:
        b.write_text(HEAD + _row(10, 31.0, "", 1))
    _aged(a, 100)
    _aged(b, 0)
    read = PjmData(tmp_path).prices(DAY)
    assert read.frame["total_lmp_da"].tolist() == [31.0]
    assert not any("superseded by a later version" in i for i in read.issues), read.issues


# ---- a browser's second download ------------------------------------------------------------------------------------
def test_a_browsers_second_download_in_a_plain_folder_is_read(tmp_path):
    """`da_hrl_lmps (1).csv` (a browser's name for a second download, which `pjm import` accepts) is a file of the
    feed: being newer, its rows win."""
    old, new = tmp_path / "da_hrl_lmps.csv", tmp_path / "da_hrl_lmps (1).csv"
    old.write_text(HEAD + _row(10, 35.57, "TRUE", 1))
    new.write_text(HEAD + _row(10, 36.57, "TRUE", 1))
    _aged(old, 100)
    _aged(new, 0)
    d = PjmData(tmp_path)
    assert [p.name for p in d.files().paths("da_hrl_lmps")] == ["da_hrl_lmps.csv", "da_hrl_lmps (1).csv"]
    assert d.prices(DAY).frame["total_lmp_da"].tolist() == [36.57]


def test_a_browsers_later_download_wins_a_tie_on_time(tmp_path):
    """A copy that reset the files' times leaves no time to order them; the browser's
    numbering does (`<feed>.csv`, then `<feed> (1).csv`)."""
    old, new = tmp_path / "da_hrl_lmps.csv", tmp_path / "da_hrl_lmps (1).csv"
    old.write_text(HEAD + _row(10, 35.57, "TRUE", 1))
    new.write_text(HEAD + _row(10, 36.57, "TRUE", 1))
    t = time.time() - 50
    for f in (old, new):
        os.utime(f, (t, t))
    assert PjmData(tmp_path).prices(DAY).frame["total_lmp_da"].tolist() == [36.57]


def test_a_day_between_two_saved_days_with_no_file_is_not_nothing_bound(tmp_path):
    """In the filed layout `da_marginal_value` is filed for 08-03 and 08-05 but no file was saved for 08-04. 08-04 is inside the feed's span, and was read as "nothing bound"; no file covers it, so
    its constraints are unknown (None), while a covered day with no row is "nothing bound"."""
    mv = ("datetime_beginning_utc,datetime_beginning_ept,datetime_ending_utc,datetime_ending_ept,monitored_facility,"
          "contingency_facility,shadow_price\n")
    for d, rows in ((dt.date(2026, 8, 3), True), (dt.date(2026, 8, 5), True), (dt.date(2026, 8, 6), False)):
        folder = tmp_path / "dm-da-marginal-value" / d.isoformat()
        folder.mkdir(parents=True)
        body = (f"{d.month}/{d.day}/2026 4:00:00 PM,{d.month}/{d.day}/2026 12:00:00 PM,{d.month}/{d.day}/2026 5:00:00 PM,"
                f"{d.month}/{d.day}/2026 1:00:00 PM,LINE A,BASE,12.5\n") if rows else ""
        (folder / "da_marginal_value.csv").write_text(mv + body)
    d = PjmData(tmp_path)
    assert d.constraints(DAY) is None
    assert len(d.constraints(dt.date(2026, 8, 5)).frame) == 1
    quiet = d.constraints(dt.date(2026, 8, 6))  # filed for its day, nothing bound
    assert quiet is not None and len(quiet.frame) == 0


def test_a_look_alike_of_another_feed_is_not_read(tmp_path):
    """The widened name match stays the feed's own: `da_hrl_lmps_backup (2).txt` and another feed are not read."""
    (tmp_path / "da_hrl_lmps.csv").write_text(HEAD + _row(10, 35.57, "TRUE", 1))
    (tmp_path / "da_hrl_lmps (2).txt").write_text("not a feed")
    (tmp_path / "da_hrl_lmps.csv.bak").write_text("not a feed")
    assert [p.name for p in PjmData(tmp_path).files().paths("da_hrl_lmps")] == ["da_hrl_lmps.csv"]


# ---- the filed layout: a second filing of one name ---------------------------------------------------------------------
def test_a_refiled_version_in_the_filed_layout_replaces_the_first(tmp_path):
    """`pjm import` files a second version as `<stem>__<sha12>.<ext>`: of one day folder's files with
    one original name only the newest filing is read, so the two are never concatenated."""
    folder = tmp_path / "dm-da-hrl-lmps" / DAY.isoformat()
    folder.mkdir(parents=True)
    first, second = folder / "da_hrl_lmps.csv", folder / "da_hrl_lmps__0123456789ab.csv"
    first.write_text(HEAD + _row(10, 35.57, "TRUE", 1) + _row(11, 40.0, "TRUE", 1))
    second.write_text(HEAD + _row(10, 36.57, "TRUE", 1))
    _aged(first, 100)
    _aged(second, 0)
    d = PjmData(tmp_path)
    assert [p.name for p in d.files().paths("da_hrl_lmps")] == ["da_hrl_lmps__0123456789ab.csv"]
    assert d.prices(DAY).frame["total_lmp_da"].tolist() == [36.57]


# ---- a cut file -----------------------------------------------------------------------------------------------------
def test_a_csv_cut_inside_its_last_cell_leaves_that_row_out_and_says_so():
    """With no final line break the last row may be cut inside its last cell
    (35.57 saved as 35.5, every cell present): that row is left out, never priced, and the reader says which."""
    body = HEAD + _row(9, 30.0, "TRUE", 1) + _row(10, 35.57, "TRUE", 1).rstrip("\n")[:-1]
    p = prices.parse("da_hrl_lmps", body)
    assert [r.lmp for r in p.records] == [30.0]
    assert any("line break" in i and "left out" in i for i in p.issues), p.issues


def test_a_trailing_blank_line_with_no_line_break_keeps_every_whole_row():
    """A spreadsheet save ends with an empty-cells line and no final line break. That line is the cut
    one, and holds nothing: every real row is whole, so none is left out."""
    body = HEAD + _row(9, 30.0, "TRUE", 1) + _row(10, 35.57, "TRUE", 1) + "," * 13
    p = prices.parse("da_hrl_lmps", body)
    assert [r.lmp for r in p.records] == [30.0, 35.57]
    assert not any("left out" in i for i in p.issues), p.issues


# ---- the secondary reserve's service code -----------------------------------------------------------------------------
RES_HEAD = "datetime_beginning_utc,datetime_beginning_ept,locale,service,mcp,mcp_capped,as_req_mw,total_mw\n"


def test_the_30min_code_is_the_secondary_reserve_so_the_cascade_check_fires():
    """SR $5, PR $3 and 30MIN $9 in one hour: the secondary (30-minute) price above the primary breaks the
    cascade (M11 §4.4.5.3: the prices are non-increasing down SR ⊂ PR ⊂ 30-minute), and the check says so. The code
    is not in the API Guide's list, so the reader says the mapping is unverified."""
    body = RES_HEAD + "".join(f"8/4/2026 4:00:00 AM,8/4/2026 12:00:00 AM,PJM_RTO,{s},{m},{m},1500,1600\n"
                              for s, m in (("SR", 5), ("PR", 3), ("30MIN", 9)))
    p = reserves.parse("da_reserve_market_results", body)
    assert {r.service: r.product for r in p.records}["30MIN"] == "secondary"
    v = reserves.cascade_violations(p)
    assert len(v) == 1 and "nonsynchronized 3.0 < secondary 9.0" in v[0], v
    assert any("30MIN" in i and "unverified" in i for i in p.issues), p.issues


def test_pjm_reserves_flags_a_secondary_price_above_the_primary(tmp_path):
    """Where the agent meets it: `pjm reserves` lists the secondary product and counts the cascade violation."""
    (tmp_path / "da_reserve_market_results.csv").write_text(
        RES_HEAD + "".join(f"8/4/2026 4:00:00 AM,8/4/2026 12:00:00 AM,PJM_RTO,{s},{m},{m},1500,1600\n"
                           for s, m in (("SR", 5), ("PR", 3), ("30MIN", 9))))
    env = sandbox_env(CHATLMP_PLUGINS=PLUGINS, **{ARCHIVE_ENV: str(tmp_path)})
    code, res, p = _cli(env, "pjm", "reserves", "--day", DAY.isoformat())
    assert code == 0, (p.stdout[-1500:], p.stderr[-1500:])
    products = {x["product"] for s in res["requirement_sets"] for x in s["products"]}
    assert "secondary" in products and not res["other_services"]
    assert res["cascade"]["violations"] == 1, res["cascade"]


# ---- a future-dated aggregate factor --------------------------------------------------------------------------------
def _registry(rows):
    bus = Parsed("lmp_bus_model", (M.BusRow(1, "ZN", "STA", 138.0, "T1", "LOAD"),), {"as_of": DAY}, ())
    agg = Parsed("aggregate_definitions",
                 (M.MemberRow("aggregate_definitions", 9, "ZN_ZONE", "ZONE", 1, "STA", 138.0, "T1", "LOAD", None,
                              zone="ZN"),), {"as_of": DAY}, ())
    fac = Parsed("agg_definitions", tuple(M.MemberRow("agg_definitions", 9, "ZN_ZONE", "", 1, "", None, "", "", f,
                                                      effective_from=a, effective_to=b) for f, a, b in rows), {}, ())
    out = M.registry_rows(bus, agg, factors=fac)
    return [m["weight"] for m in out["memberships"] if m["aggregate"] == "9"]


@pytest.mark.parametrize("order", ["current then future", "future then current"])
def test_a_factor_that_starts_after_the_bus_model_day_is_not_used(order):
    """Bus model as of 2026-08-04; factors 0.40 from 2025-01-01 and 0.90 from 2026-12-01: the weight in force is
    0.40 (hand), whatever the rows' order."""
    rows = [(0.40, dt.date(2025, 1, 1), None), (0.90, dt.date(2026, 12, 1), None)]
    if order == "future then current":
        rows.reverse()
    assert [float(w) for w in _registry(rows)] == [0.40]


def test_two_factors_in_force_for_one_bus_are_refused():
    """Two rows in force on the day for one (aggregate, bus) with different factors cannot both be right."""
    with pytest.raises(AdapterError, match="in force"):
        _registry([(0.40, dt.date(2025, 1, 1), None), (0.45, dt.date(2026, 1, 1), None)])


def test_the_generic_parse_still_reads_the_fixture_factors():
    p = data.parse("agg_definitions", (Path(__file__).parent / "fixtures" / "pjm" / "agg_definitions.csv").read_bytes())
    assert len(p.records) > 0
