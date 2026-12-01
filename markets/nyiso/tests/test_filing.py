"""Filing and file readers: one filing per file, real-time advisory rows marked, and a day
that is not whole never reported as whole. Shared helpers: `world_helpers.py`."""
from __future__ import annotations

import datetime as dt
import os

import pytest
from world_helpers import D0, D1, copy, env_for, ept, op, repost, rewrite, the_file, world  # noqa: F401

from chatlmp_nyiso.backcast import archive as arc
from chatlmp_nyiso.files import import_files


# ---- one version per product-day --------------------------------------------------------------------------
def _bump_bus(lines, name="SYNTH GEN_03", by=1.0):
    """Every LBMP and loss of one bus up by `by` (the identity still holds)."""
    out = []
    for line in lines:
        cells = line.rstrip("\n").split(",")
        if cells[1].strip('"') == name:
            cells[3] = f"{float(cells[3]) + by:.2f}"
            cells[4] = f"{float(cells[4]) + by:.2f}"
        out.append(",".join(cells) + "\n")
    return out


def test_a_reposted_day_is_read_once_from_its_newest_filing(world, tmp_path):
    """A corrected re-post filed beside the original (`<stem>__<sha12>.csv`) was read together with it: every
    interval twice, old and new prices averaged, and a generator source refused for two reference rows."""
    root = copy(world, tmp_path)
    before = arc.Archive(root).table("dam-lbmp-gen", D0)
    repost(root, "dam-lbmp-gen", D0, _bump_bus)
    files = sorted(p.name for p in (root / "dam-lbmp-gen" / D0.isoformat()).iterdir())
    assert len(files) == 2 and any("__" in f for f in files), files
    got = arc.Archive(root).table("dam-lbmp-gen", D0)
    assert len(got.records) == len(before.records)
    old = {(r.name, r.interval_end): r.lbmp for r in before.records}
    for r in got.records:
        assert r.lbmp == pytest.approx(old[r.name, r.interval_end] + (1.0 if r.name == "SYNTH GEN_03" else 0.0))
    assert any(i.kind == "superseded" for i in got.issues), got.issues
    # where an agent meets it: E0 on the generator source answers on the corrected day (`--days 1`: since interface v4
    # `--start D --days N` is N calendar days, and the default seven would list the five days after the world's two)
    code, out = op(env_for(tmp_path, root), "markets", "backcast", "--market", "nyiso", "--rung", "E0",
                   "--start", D0.isoformat(), "--days", "1", "--source", "damlbmp_gen")
    assert code == 0 and out["ok"] is True, out
    assert any("superseded" in x for x in out.get("issues", [])), out.get("issues")


def test_the_proxy_op_reads_a_reposted_day_once(world, tmp_path):
    """The same through `nyiso.proxy`: 24 hours for one day, not 48."""
    root = copy(world, tmp_path)
    repost(root, "dam-lbmp-gen", D0, lambda lines: _bump_bus(lines, "PJM_GEN_KEYSTONE", 1.0))
    code, out = op(env_for(tmp_path, root), "nyiso", "proxy", "--start", D0.isoformat())
    assert code == 0, out
    pjm = next(r for r in out["proxies"] if r["key"] == "PJM_GEN_KEYSTONE")
    assert pjm["intervals"] == 24 and pjm["seconds"] == 86400, pjm
    assert any("superseded" in x for x in out["issues"]), out["issues"]


def test_hour_blocks_of_one_day_are_all_kept(world, tmp_path):
    """One file per original name, so a day's hour-block files (different names) are all read."""
    root = copy(world, tmp_path)
    whole = the_file(root, "dam-lbmp-gen", D0)
    lines = whole.read_text().splitlines(keepends=True)
    head, body = lines[:1], lines[1:]
    early = [x for x in body if int(x[11:13]) < 12]
    (whole.parent / f"{D0:%Y%m%d}damlbmp_gen_hb00_hb11.csv").write_text("".join(head + early))
    (whole.parent / f"{D0:%Y%m%d}damlbmp_gen_hb12_hb23.csv").write_text("".join(head + body[len(early):]))
    whole.unlink()
    t = arc.Archive(root).table("dam-lbmp-gen", D0)
    assert len(t.records) == len(body) and not any(i.kind == "superseded" for i in t.issues)


# ---- real-time advisory rows ------------------------------------------------------------------------------
def test_a_real_time_file_filed_during_its_day_marks_the_rows_after_its_filing_advisory(world, tmp_path):
    """The archive read every real-time file without its fetch time, so a current-day file's RTC advisory rows
    were averaged as RTD prices by `nyiso.proxy` and the `markets.*` zonal frames."""
    root = copy(world, tmp_path)
    f = the_file(root, "rt-lbmp-gen", D0)
    noon = ept(D0, 12)
    os.utime(f, (noon.timestamp(), noon.timestamp()))
    t = arc.Archive(root).table("rt-lbmp-gen", D0)
    adv = [r for r in t.records if r.advisory]
    assert adv and all(r.interval_end > noon for r in adv)
    assert all(not r.advisory for r in t.records if r.interval_end <= noon)
    code, out = op(env_for(tmp_path, root), "nyiso", "proxy", "--process", "rt", "--start", D0.isoformat())
    assert code == 0, out
    assert out["days"] == [] and "advisory" in out["days_without_data"][0]["reason"], out["days_without_data"]


RT_ZONE = ('"Time Stamp","Name","PTID","LBMP ($/MWHr)","Marginal Cost Losses ($/MWHr)",'
           '"Marginal Cost Congestion ($/MWHr)"\n"11/09/2026 00:05:00","SYNTH ZONE A",1090001,30.00,1.00,0.00\n')


def test_the_import_skips_a_real_time_file_saved_before_its_day_ended(tmp_path):
    """A current-day real-time file holds part of its day: filed as final it would read as the whole day."""
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    day = dt.date(2026, 11, 9)
    fresh = downloads / f"{day:%Y%m%d}realtime_zone.csv"
    fresh.write_text(RT_ZONE)
    saved = ept(day, 14)
    os.utime(fresh, (saved.timestamp(), saved.timestamp()))
    final = downloads / "20261108realtime_zone.csv"
    final.write_text(RT_ZONE.replace("11/09/2026", "11/08/2026"))
    rows = {r.file.rsplit("/", 1)[-1]: r for r in import_files([downloads], tmp_path / "archive")}
    assert rows["20261108realtime_zone.csv"].status == "filed"
    assert rows[fresh.name].status == "skipped" and f"before its operating day {day} ended" in rows[fresh.name].reason
    assert not (tmp_path / "archive" / "rt-lbmp-zone" / day.isoformat()).exists()
    assert fresh.exists(), "a skipped file stays where it is"


def test_the_import_skips_a_day_in_progress_until_it_has_ended(tmp_path):
    """A real-time file named for a day not yet over is skipped; once the day has ended the same file is filed."""
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    day = dt.date(2026, 11, 9)
    f = downloads / f"{day:%Y%m%d}realtime_zone.csv"
    f.write_text(RT_ZONE)
    later = ept(day + dt.timedelta(days=1), 3)
    os.utime(f, (later.timestamp(), later.timestamp()))
    [row] = import_files([f], tmp_path / "archive", now=ept(day, 14))
    assert row.status == "skipped" and "has not ended" in row.reason, row
    [row] = import_files([f], tmp_path / "archive", now=later + dt.timedelta(hours=1))
    assert row.status == "filed" and row.product == "rt-lbmp-zone" and row.day == day.isoformat(), row


# ---- a short real-time file -------------------------------------------------------------------------------
@pytest.mark.parametrize("cut", ["end", "middle"])
def test_a_cut_real_time_file_is_not_reported_as_the_whole_day(world, tmp_path, cut):
    """`nyiso.proxy` and `nyiso.cts` read Table.issues nowhere, listed a cut day under `days` and averaged it
    as whole."""
    root = copy(world, tmp_path)
    f = the_file(root, "rt-lbmp-gen", D0)
    rewrite(f, (lambda ls: ls[: len(ls) // 2]) if cut == "end" else (lambda ls: ls[:200] + ls[400:]))
    env = env_for(tmp_path, root)
    code, out = op(env, "nyiso", "proxy", "--process", "rt", "--start", D0.isoformat(), "--days", "2")
    assert code == 0, out
    assert out["days"] == [D1.isoformat()], out["days"]
    miss = out["days_without_data"][0]
    assert miss["day"] == D0.isoformat() and "missing" in miss["reason"], miss
    assert all(r["seconds"] == 86400 for r in out["proxies"])
    assert any(D0.isoformat() in x and "missing" in x for x in out["issues"]), out["issues"]
    code, out = op(env, "nyiso", "cts", "--bid", "5", "--external-price", "30", "--start", D0.isoformat(), "--days", "2")
    assert code == 0, out
    assert out["days"] == [D1.isoformat()] and out["days_without_data"][0]["day"] == D0.isoformat(), out
