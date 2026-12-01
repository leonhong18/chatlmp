"""E2 never clears a missing input and its stamp follows what it read. Shared helpers: `world_helpers.py`."""
from __future__ import annotations

import os
import shutil
import zipfile
from pathlib import Path

import pandas as pd
from world_helpers import D0, copy, env_for, op, repost, results, rewrite, the_file, world  # noqa: F401

from chatlmp_nyiso import tables
from chatlmp_nyiso.backcast import archive as arc
from chatlmp_nyiso.backcast import e2 as E2
from chatlmp_nyiso.backcast import provider as prov
from chatlmp_nyiso.backcast import run as R


def _e2_rows(root, day=D0, variant=None):
    return R.run("E2", root=root, days=[day], variant=variant)["rows"].set_index("hour")


def _drop_hour(lines, hour_text: str, names=None):
    return [x for x in lines if not (hour_text in x and (names is None or any(n in x for n in names)))]


# ---- missing inputs ------------------------------------------------------
def test_an_hour_missing_from_the_bid_load_file_is_not_cleared(world, tmp_path, results):
    """An hour with no bid-load rows cleared on zero demand and was scored."""
    root = copy(world, tmp_path)
    rewrite(the_file(root, "zonal-bid-load", D0), lambda ls: _drop_hour(ls, "07/14/2026 04:00"))
    for variant in ("inferred", "all_on"):  # all_on fits no commitment, so nothing upstream notices the hour
        rows = _e2_rows(root, variant=variant)
        assert rows.loc[5, "solve_status"] == "missing_input" and "demand" in rows.loc[5, "missing"], (variant, rows.loc[5])
        assert pd.isna(rows.loc[5, "lam:NYCA"])
        assert (rows.drop(index=5).solve_status == "Optimal").all()


def test_a_zone_missing_one_hour_is_not_summed_as_less_demand(world, tmp_path, results):
    """A zone missing an hour lowered the sum silently."""
    root = copy(world, tmp_path)
    rewrite(the_file(root, "zonal-bid-load", D0), lambda ls: _drop_hour(ls, "07/14/2026 05:00", ["WEST"]))
    rows = _e2_rows(root)
    assert rows.loc[6, "solve_status"] == "missing_input" and "WEST" in rows.loc[6, "missing"], rows.loc[6]


def test_a_zone_missing_all_day_is_named_in_every_hour(world, tmp_path, results):
    """Every zone is required: the zones are the market's eleven, not whatever the file names, so a zone
    missing from the whole file leaves every hour without demand."""
    from world_helpers import scorer

    root = copy(world, tmp_path)
    rewrite(the_file(root, "zonal-bid-load", D0), lambda ls: [x for x in ls if '"WEST"' not in x])
    src = E2.NyisoE2Source(prov.NyisoData(root))
    assert all("WEST" in " ".join(src.missing(D0, h)) for h in src.hours(D0))
    code, out = scorer("E2", "--root", str(root), "--day", D0.isoformat())  # no hour to fit a commitment to
    assert code == 1 and out["ok"] is False, out
    assert any("WEST" in s["reason"] for s in out["skipped"]), out["skipped"]


def test_an_unreadable_e2_input_is_a_reason_never_a_traceback(world, tmp_path, results):
    """An empty input file, through the bid load: a bid-load file with a header and no rows made `backcast.run E2` die
    with a traceback and no JSON."""
    from world_helpers import scorer

    root = copy(world, tmp_path)
    rewrite(the_file(root, "zonal-bid-load", D0), lambda ls: [])
    code, out = scorer("E2", "--root", str(root), "--day", D0.isoformat())
    assert code == 1 and out["ok"] is False, out
    assert any("cannot read" in s["reason"] and "no data rows" in s["reason"] for s in out["skipped"]), out["skipped"]


def test_an_hour_with_no_interface_flow_is_not_cleared_on_zero_interchange(world, tmp_path, results):
    """In NYISO a missing external flow also defaulted to 0."""
    root = copy(world, tmp_path)
    rewrite(the_file(root, "interface-flows", D0), lambda ls: _drop_hour(ls, "07/14/2026 06:"))
    for variant in ("inferred", "all_on"):
        rows = _e2_rows(root, variant=variant)
        assert rows.loc[7, "solve_status"] == "missing_input" and "net interchange" in rows.loc[7, "missing"], rows.loc[7]


def test_e2_without_the_constraint_file_says_so_on_every_hour(world, tmp_path, results):
    """With no constraint report the hour was read as uncongested and unpriced."""
    root = copy(world, tmp_path)
    shutil.rmtree(root / "dam-constraints" / D0.isoformat())
    rows = _e2_rows(root)
    assert (rows.solve_status == "missing_input").all() and rows.missing.str.contains("constraints").all()


def test_markets_backcast_names_the_hour_with_a_missing_input(world, tmp_path):
    """A missing input where an agent meets it: `markets.backcast --rung E2` gives the missing-input reason, not ok."""
    root = copy(world, tmp_path)
    rewrite(the_file(root, "zonal-bid-load", D0), lambda ls: _drop_hour(ls, "07/14/2026 04:00"))
    code, out = op(env_for(tmp_path, root), "markets", "backcast", "--market", "nyiso", "--rung", "E2",
                   "--start", D0.isoformat(), "--variant", "all_on")
    assert out["ok"] is False and any("missing" in r for r in out["reasons"]), out["reasons"]


# ---- repeated unit-commitment rows ------------------------------------------------------------------------
def test_repeated_unit_commitment_rows_that_differ_are_reported(world, tmp_path, results):
    """A masked ID with several differing ucdata rows was accepted with no issue and E2 kept the last."""
    root = copy(world, tmp_path)
    f = the_file(root, "bids-uc", D0.replace(day=1))
    with zipfile.ZipFile(f) as z:
        (member,) = z.namelist()
        lines = z.read(member).decode().splitlines(keepends=True)
    row = lines[1].rstrip("\n").split(",")
    row[2] = f"{float(row[2]) + 2:.2f}"  # another Min Down Time for the same masked ID
    lines.append(",".join(row) + "\n")
    with zipfile.ZipFile(f, "w") as z:
        z.writestr(member, "".join(lines))
    t = arc.Archive(root).month_table("bids-uc", D0)
    assert any(i.kind == "repeated" for i in t.issues), t.issues
    rep = R.run("E2", root=root, days=[D0])
    assert any("bids-uc" in x and "repeated" in x for x in rep["issues"]), rep["issues"]
    clean = R.run("E2", root=world.root, days=[D0])
    assert not any("repeated" in x for x in clean["issues"]), clean["issues"]  # only when the file says so


# ---- what an E2 stamp covers ------------------------------------------------------------------
def test_e2_stamps_cover_the_parameter_tables_and_every_module_e2_reaches(world, results):
    """The stamp hashed four listed modules and the day's files; a corrected parameter table, adapter,
    `tables.py` or `market.py` kept stored rows current."""
    files = {Path(v).resolve() for v in prov.NyisoData(world.root).hour_model().engine_sources().values()}
    here = Path(E2.__file__).resolve().parents[1]
    for mod in ("tables.py", "market.py", "rules/tsc_graduated.py", "data/load.py", "data/flows.py", "data/bids.py",
                "backcast/archive.py"):
        assert here / mod in files, mod
    tables_here = {p.resolve() for p in tables.params_dir().glob("*.csv")}
    assert tables_here and tables_here <= files, sorted(p.name for p in tables_here - files)


def test_a_stored_e2_day_is_recleared_when_a_file_is_reposted(world, tmp_path, results):
    """One version per file, on E2's side: E2's inputs key named every file of the day folder by name, size and
    modification time; it names the in-force file by content, so a re-post re-clears and the same bytes filed again
    do not."""
    root = copy(world, tmp_path)
    key = lambda: E2.NyisoE2Source(prov.NyisoData(root)).inputs_key(D0)
    before = key()
    the = the_file(root, "zonal-bid-load", D0)
    os.utime(the, ns=(the.stat().st_atime_ns, the.stat().st_mtime_ns + 10**9))  # filed again, same bytes
    assert key() == before, "the same bytes filed again are the same input"

    def more_load(lines):  # the first zone-hour's energy bid load up by 1 MW
        cells = lines[0].rstrip("\n").split(",")
        cells[4] = str(int(cells[4]) + 1)
        return [",".join(cells) + "\n"] + lines[1:]

    repost(root, "zonal-bid-load", D0, more_load)
    assert key() != before


def test_a_corrected_parameter_table_re_clears_the_stored_days(world, tmp_path, monkeypatch, results, request):
    """The same, through this package's scorer: a changed parameter CSV makes `backcast.run E2` re-clear."""
    params = tmp_path / "params"
    shutil.copytree(tables.params_dir(), params)
    monkeypatch.setattr(tables, "params_dir", lambda: params)
    tables.table.cache_clear()
    request.addfinalizer(tables.table.cache_clear)
    first = R.run("E2", root=world.root, days=[D0])["rows"]
    again = R.run("E2", root=world.root, days=[D0])["rows"]
    assert list(first.stamp.unique()) == list(again.stamp.unique())
    p = next(params.glob("*.csv"))
    p.write_text(p.read_text() + "\n")
    third = R.run("E2", root=world.root, days=[D0])["rows"]
    assert set(third.stamp) != set(first.stamp)
