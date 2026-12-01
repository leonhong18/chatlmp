"""Filing files a person saved by hand (`chatlmp_miso.files`, `chatlmp_miso.data.inbox`, the op `miso.import`): a
well-formed file is checked by its parser and copied into the archive (`filed`), the same bytes again are `kept`, new
bytes under a filed name are `versioned`, and anything else is `skipped` with the reason and never copied. The
person's own files are never moved or changed, and the readers then find what was filed. Every file here is invented
(the package's synthetic fixtures, filed only into an archive marked invented)."""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys

import miso_synth as S
import pytest
from conftest import PLUGINS, SYNTHETIC, fixture_files, invented_archive, sandbox_env

from chatlmp_miso import files
from chatlmp_miso.backcast.data import MisoData
from chatlmp_miso.data.inbox import import_files, validate

GOOD = ["20260308_da_expost_lmp.csv", "20261101_rt_lmp_final.csv", "20260307_da_bc.xls",
        "20261102_5min_exante_mcp.xlsx", "20260309_5MIN_LMP.zip", "20261101T1000_nsi_5min.json"]


@pytest.mark.parametrize("name", [p.name for p in fixture_files()])
def test_validate_accepts_every_fixture(name):
    v = validate(SYNTHETIC / name)
    assert v.ok, v.reason
    assert v.product == files.product_of(name) and v.records > 0


def test_every_fixture_name_is_one_product_and_patterns_never_overlap():
    names = [p.name for p in fixture_files()]
    for n in names:
        hits = [k for k in files.PATTERNS if re.fullmatch(files.PATTERNS[k], n)]
        assert len(hits) == 1, (n, hits)
    assert files.product_of("prices.csv") is None


def malformed(tmp_path):
    out = {}
    lmp = (SYNTHETIC / "20260308_da_expost_lmp.csv").read_bytes()
    out["20260309_da_expost_lmp.csv"] = (lmp, "file name says 2026-03-09")  # renamed to the wrong day
    out["20260308_da_exante_lmp.csv"] = (lmp[: len(lmp) // 2], "line break")  # cut short
    out["20261103_rt_bc.xls"] = (b"<html>Sign in</html>" * 40, "not a readable .xls")  # a web page saved as .xls
    out["20261102_sr_gfm.xlsx"] = (lmp, "not a readable .xlsx")  # wrong content
    out["prices.csv"] = (lmp, "not a MISO report name")  # a name a person made up
    for name, (b, _) in out.items():
        (tmp_path / name).write_bytes(b)
    return out


def test_validate_rejects_malformed(tmp_path):
    for name, (_, why) in malformed(tmp_path).items():
        if name == "prices.csv":
            continue  # no product: the import skips it by name, before any parser
        v = validate(tmp_path / name)
        assert not v.ok, name
        assert why in v.reason, (name, v.reason)


def _snapshot(folder):
    return {p.relative_to(folder): (p.read_bytes(), p.stat().st_mtime_ns) for p in folder.rglob("*") if p.is_file()}


def test_import_files_good_skips_bad_and_never_touches_the_persons_files(tmp_path):
    saved, root = tmp_path / "downloads", invented_archive(tmp_path / "archive")
    saved.mkdir()
    for n in GOOD:
        shutil.copy(SYNTHETIC / n, saved / n)
    bad = malformed(saved)
    before = _snapshot(saved)
    rows = import_files([saved], root)
    by = {os.path.basename(r.file): r for r in rows}
    assert sorted(by) == sorted(GOOD + list(bad))
    for n in GOOD:
        assert by[n].status == "filed", (n, by[n].reason)
        assert (root / by[n].path).read_bytes() == (SYNTHETIC / n).read_bytes()
    for n, (_, why) in bad.items():
        assert by[n].status == "skipped" and by[n].path is None, (n, by[n])
        assert why in by[n].reason, (n, by[n].reason)
    assert by["20261101_rt_lmp_final.csv"].path == "rt_lmp/2026-11-01/20261101_rt_lmp_final.csv"
    assert by["20260307_da_bc.xls"].day == "2026-03-07"  # the name's day: the publish day for da_bc
    assert _snapshot(saved) == before, "the person's files were changed or moved"
    assert not [p for p in root.rglob("*") if p.name.endswith(".part")], "a part file was left"
    # nothing skipped was copied
    assert sorted(p.name for p in root.rglob("*") if p.is_file() and not p.name.startswith(".")) == \
        sorted(GOOD + ["SYNTHETIC"])


def test_the_same_bytes_again_are_kept_and_new_bytes_are_versioned(tmp_path):
    saved, root = tmp_path / "downloads", invented_archive(tmp_path / "archive")
    saved.mkdir()
    name, b = S.hourly_lmp("rt_lmp_prelim", S.FALL)
    (saved / name).write_bytes(b)
    first = import_files([saved / name], root)
    assert [r.status for r in first] == ["filed"]
    again = import_files([saved / name], root)
    assert [r.status for r in again] == ["kept"] and again[0].path == first[0].path
    revised = b.replace(b",-0.74,", b",-0.75,", 1)
    assert revised != b
    (saved / name).write_bytes(revised)
    third = import_files([saved / name], root)
    assert [r.status for r in third] == ["versioned"], third
    assert third[0].path.split("/")[-1].startswith(name.split(".")[0] + "__")
    assert files.original_name(third[0].path.split("/")[-1]) == name
    folder = root / "rt_lmp" / S.FALL.isoformat()
    assert len(list(folder.iterdir())) == 2
    # the newer filing is in force, and the older copy dropped again changes nothing
    (saved / name).write_bytes(b)
    assert [r.status for r in import_files([saved / name], root)] == ["kept"]
    assert files.in_force_files(folder.iterdir()) == [root / third[0].path]


def test_prelim_and_final_are_both_filed(tmp_path):
    saved, root = tmp_path / "downloads", invented_archive(tmp_path / "archive")
    saved.mkdir()
    for v in ("prelim", "final"):
        name, b = S.hourly_lmp(f"rt_lmp_{v}", S.FALL)
        (saved / name).write_bytes(b)
    rows = import_files([saved], root)
    assert sorted(r.status for r in rows) == ["filed", "filed"]
    d = MisoData(root=root)
    assert d.price_days("rt_lmp_prelim") == [S.FALL] and d.price_days("rt_lmp_final") == [S.FALL]


def test_the_readers_find_the_filed_files(tmp_path):
    saved, root = tmp_path / "downloads", invented_archive(tmp_path / "archive")
    saved.mkdir()
    for n in ("20260308_da_exante_lmp.csv", "20260307_da_bc.xls", "20260307_da_pbc.csv"):
        shutil.copy(SYNTHETIC / n, saved / n)
    assert all(r.status == "filed" for r in import_files([saved], root))
    d = MisoData(root=root)
    day = dt.date(2026, 3, 8)
    assert d.price_days() == [day]
    read = d.prices(day)
    assert read is not None and len(read.frame) and "SYN.ALPHA" in set(read.frame["location"])
    assert d.missing_constraint_reports(day) == ()  # da_bc and da_pbc of the day before: both found


def test_an_undated_file_goes_under_the_import_day(tmp_path):
    root = invented_archive(tmp_path / "archive")
    rows = import_files([SYNTHETIC / "2026_da_bc_HIST.csv"], root)
    assert [r.status for r in rows] == ["filed"] and rows[0].day == files.today().isoformat()
    assert "import day" in rows[0].reason


def test_an_invented_file_is_never_filed_into_a_real_archive(tmp_path):
    root = tmp_path / "archive"  # not marked invented
    rows = import_files([SYNTHETIC / "20260308_da_exante_lmp.csv"], root)
    assert [r.status for r in rows] == ["skipped"] and "invented" in rows[0].reason
    assert not (root / "da_exante_lmp").exists()


def test_nothing_to_file_creates_no_archive(tmp_path):
    (tmp_path / "empty").mkdir()
    (tmp_path / "empty" / "notes.txt").write_text("not a MISO report")
    rows = import_files([tmp_path / "empty", tmp_path / "missing.csv"], tmp_path / "archive")
    assert [r.status for r in rows] == ["skipped", "skipped"]
    assert not (tmp_path / "archive").exists()


def test_files_root_from_the_environment(monkeypatch, tmp_path):
    monkeypatch.setenv(files.ARCHIVE_ENV, str(tmp_path / "a"))
    assert files.files_root() == tmp_path / "a"
    assert MisoData().root() == tmp_path / "a"
    monkeypatch.delenv(files.ARCHIVE_ENV)
    from chatlmp import config

    assert files.files_root() == config.DATA / "miso" / "archive"
    # never inside the network release's asset folder, which a fetch replaces whole
    assert config.DATA / "markets" / "miso" not in files.files_root().parents


def test_the_op_files_and_reports_one_row_per_file(tmp_path):
    """`chatlmp miso import --files <folder>`: a real CLI process, one JSON document, a row per file."""
    saved, root = tmp_path / "downloads", invented_archive(tmp_path / "archive")
    saved.mkdir()
    shutil.copy(SYNTHETIC / "20260308_da_exante_lmp.csv", saved)
    (saved / "readme.txt").write_text("a note the person kept beside the downloads")
    env = sandbox_env(CHATLMP_PLUGINS=PLUGINS, CHATLMP_MISO_ARCHIVE=str(root))
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", "miso", "import", "--files", str(saved)], env=env,
                       capture_output=True, text=True, timeout=300, stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stdout[-2000:] + p.stderr[-2000:]
    doc = json.loads(p.stdout.strip().splitlines()[-1])
    assert doc["archive"] == str(root)
    assert doc["counts"] == {"filed": 1, "kept": 0, "versioned": 0, "skipped": 1}, doc
    assert any("by hand" in n for n in doc["notes"])
    assert (root / "da_exante_lmp" / "2026-03-08" / "20260308_da_exante_lmp.csv").is_file()


def test_the_op_says_it_only_files_what_was_downloaded_by_hand():
    from chatlmp.agent.ops import get, registry

    from chatlmp_miso.commands import files as op_module  # noqa: F401 - registers the op

    op = get("miso.import") if "miso.import" in registry() else None
    assert op is not None and op.side_effects
    assert "downloaded by hand" in op.summary and "forbid automated access" in op.summary
