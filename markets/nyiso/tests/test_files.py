"""Filing the NYISO files a user saved (`files.py`, op `nyiso.import`): filed, kept, versioned and skipped, the readers
then finding what was filed, the version rules (`original_name`, `in_force_files`) and the op through the CLI. Every file
here is invented in a temporary folder or copied from the invented fixtures (`tests/fixtures/nyiso/`); nothing contacts
a host.
"""
from __future__ import annotations

import datetime as dt
import os
import shutil
import zipfile
from pathlib import Path

import pytest
from world_helpers import op
from conftest import PLUGINS, sandbox_env

from chatlmp_nyiso import files as F
from chatlmp_nyiso.backcast.archive import Archive

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "nyiso"
NOW = dt.datetime(2026, 11, 20, 12, tzinfo=dt.timezone.utc)
DAY = dt.date(2026, 11, 5)


@pytest.fixture
def downloads(tmp_path) -> Path:
    """A folder of saved NYISO files (copies of the invented fixtures), as a browser leaves them."""
    d = tmp_path / "downloads"
    d.mkdir()
    for name in ("20261105damlbmp_gen.csv", "20261105damlbmp_zone.csv", "20261105realtime_gen.csv", "generator.csv",
                 "20260701biddata_genbids_csv.zip", "20261101damlbmp_zone_csv.zip"):
        shutil.copy2(FIXTURES / name, d / name)
    (d / "notes.txt").write_text("not a NYISO file\n")
    return d


def _by_name(rows):
    return {Path(r.file).name: r for r in rows}


def test_each_file_is_filed_under_its_product_and_day(downloads, tmp_path):
    root = tmp_path / "filed"
    rows = _by_name(F.import_files([downloads], root, now=NOW))
    assert {n: r.status for n, r in rows.items()} == {
        "20261105damlbmp_gen.csv": "filed", "20261105damlbmp_zone.csv": "filed", "20261105realtime_gen.csv": "filed",
        "generator.csv": "filed", "20260701biddata_genbids_csv.zip": "filed", "20261101damlbmp_zone_csv.zip": "filed",
        "notes.txt": "skipped"}
    gen = rows["20261105damlbmp_gen.csv"]
    assert (gen.product, gen.day) == ("dam-lbmp-gen", "2026-11-05")
    assert Path(gen.path) == root / "dam-lbmp-gen" / "2026-11-05" / "20261105damlbmp_gen.csv"
    assert (rows["20260701biddata_genbids_csv.zip"].product, rows["20260701biddata_genbids_csv.zip"].day) == \
        ("bids-gen", "2026-07-01")
    assert (rows["20261101damlbmp_zone_csv.zip"].product, rows["20261101damlbmp_zone_csv.zip"].day) == \
        ("dam-lbmp-zone.month", "2026-11-01")
    assert (rows["generator.csv"].product, rows["generator.csv"].day) == ("generators", "2026-11-20")  # the import day
    assert rows["notes.txt"].path is None and "not a NYISO file name" in rows["notes.txt"].reason
    for r in rows.values():
        if r.status == "filed":
            assert Path(r.path).read_bytes() == (downloads / Path(r.file).name).read_bytes()
    assert not list(root.rglob(".*.part")), "no partial file is left behind"


def test_the_readers_find_the_filed_files(downloads, tmp_path):
    root = tmp_path / "filed"
    F.import_files([downloads], root, now=NOW)
    a = Archive(root)
    assert DAY in a.days("dam-lbmp-gen") and DAY in a.days("rt-lbmp-gen")
    assert len(a.table("dam-lbmp-gen", DAY)) > 0
    assert a.snapshot("generators") is not None and len(a.snapshot("generators")) > 0
    assert a.month_table("bids-gen", dt.date(2026, 7, 15)) is not None
    assert set(a.days("dam-lbmp-zone")) >= {dt.date(2026, 11, 1), DAY}  # the month zip's days and the daily file


def test_the_same_bytes_again_are_kept(downloads, tmp_path):
    root = tmp_path / "filed"
    F.import_files([downloads], root, now=NOW)
    again = _by_name(F.import_files([downloads / "20261105damlbmp_gen.csv"], root, now=NOW))
    r = again["20261105damlbmp_gen.csv"]
    assert r.status == "kept" and Path(r.path).name == "20261105damlbmp_gen.csv", r
    assert len(list((root / "dam-lbmp-gen" / "2026-11-05").iterdir())) == 1


def test_new_bytes_under_a_filed_name_are_versioned_and_read(downloads, tmp_path):
    root = tmp_path / "filed"
    F.import_files([downloads], root, now=NOW)
    fixed = tmp_path / "fixed" / "20261105damlbmp_gen.csv"
    fixed.parent.mkdir()
    lines = (downloads / fixed.name).read_text().splitlines(keepends=True)
    fixed.write_text("".join(lines[:-1]))  # NYISO's correction: one row fewer
    later = (downloads / fixed.name).stat().st_mtime + 60
    os.utime(fixed, (later, later))
    [r] = F.import_files([fixed], root, now=NOW)
    sha = F._sha256(fixed)
    assert r.status == "versioned" and Path(r.path).name == f"20261105damlbmp_gen__{sha[:12]}.csv", r
    folder = root / "dam-lbmp-gen" / "2026-11-05"
    assert F.in_force_files(folder.iterdir()) == [Path(r.path)]
    t = Archive(root).table("dam-lbmp-gen", DAY)
    assert len(t) == len(lines) - 2  # the corrected file's rows, read once
    assert any(i.kind == "superseded" for i in t.issues)
    [again] = F.import_files([downloads / fixed.name], root, now=NOW)  # the first version, imported again
    assert again.status == "kept" and "is in force" in again.reason, again


@pytest.mark.parametrize("name,content,why", [
    ("20261105damlbmp_gen.csv", b"", "empty"),
    ("20261105damlbmp_gen.csv", b"<!DOCTYPE html><html><body>Not found</body></html>", "web page"),
    ("20261105damlbmp_gen.csv", b'"When","Who"\n"x","y"\n', "header"),
    ("20261105damlbmp_gen.csv", bytes(range(256)) * 4, "binary bytes"),
    ("20261105damlbmp_gen.csv", b"\xff\xfe\x81\x82,\x83\x84\n", "not text"),
    ("20261101damlbmp_zone_csv.zip", b"PK\x03\x04 cut short", "zip"),
    ("20261105damlbmp_gen__0123456789ab.csv", b"x", "kept version"),
    ("damlbmp_gen.csv", b"x", "not a NYISO file name"),
])
def test_a_file_that_is_not_whole_or_not_nyisos_is_skipped(tmp_path, name, content, why):
    f = tmp_path / "downloads" / name
    f.parent.mkdir()
    f.write_bytes(content)
    [r] = F.import_files([f], tmp_path / "filed", now=NOW)
    assert r.status == "skipped" and r.path is None and why in r.reason, r
    assert r.reason.isprintable() and "�" not in r.reason, "a refusal never echoes raw bytes"
    assert not (tmp_path / "filed").exists() or not any(p.is_file() for p in (tmp_path / "filed").rglob("*"))
    assert f.read_bytes() == content, "the user's file is never changed"


def test_a_symbolic_link_and_a_missing_path_are_skipped(downloads, tmp_path):
    link = tmp_path / "20261105damlbmp_zone.csv"
    link.symlink_to(downloads / "20261105damlbmp_zone.csv")
    rows = F.import_files([link, tmp_path / "nowhere.csv"], tmp_path / "filed", now=NOW)
    assert [(r.status, r.reason) for r in rows] == [("skipped", "a symbolic link: give the file itself"),
                                                    ("skipped", "no such file")]


def test_the_users_files_are_never_changed(downloads, tmp_path):
    before = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in downloads.iterdir()}
    F.import_files([downloads], tmp_path / "filed", now=NOW)
    F.import_files([downloads], tmp_path / "filed", now=NOW)
    assert {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in downloads.iterdir()} == before


def test_names_are_recognised_under_both_hosts_names():
    assert F.recognise("20261105damlbmp_gen.csv")[0].product == "dam-lbmp-gen"
    rule, day = F.recognise("damlbmp_gen-20261105.csv")
    assert (rule.product, day) == ("dam-lbmp-gen", DAY)
    assert F.recognise("20261105damlbmp_gen_refbus.csv")[0].product == "dam-refbus"
    assert F.recognise("20261105ParFlows.csv")[0].product == "par-flows"
    assert F.recognise("ParFlows-20261105.csv") is None  # that product is posted on one host only
    assert F.recognise("20261301damlbmp_gen.csv") is None  # no month 13
    from chatlmp_nyiso import data

    for r in F.RULES:  # every product filed is one a reader reads
        data.adapter_for(r.product)


def test_original_name_and_in_force_files(tmp_path):
    assert F.original_name("20261105damlbmp_gen__0123456789ab.csv") == "20261105damlbmp_gen.csv"
    assert F.original_name("20261105damlbmp_gen.csv") == "20261105damlbmp_gen.csv"
    assert F.versioned_name("a.b.csv", "0123456789abcdef") == "a__0123456789ab.b.csv"
    old, new = tmp_path / "x.csv", tmp_path / "x__0123456789ab.csv"
    old.write_text("1")
    new.write_text("2")
    os.utime(old, (100, 100))
    os.utime(new, (100, 100))
    assert F.in_force_files([old, new]) == [new]  # a tie: the suffixed name
    os.utime(old, (200, 200))
    assert F.in_force_files([old, new]) == [old]  # the newest


def test_files_root_is_the_archive_variable_else_the_data_folder(monkeypatch, tmp_path):
    from chatlmp import config

    monkeypatch.delenv(F.ARCHIVE_ENV, raising=False)
    assert F.data_home() == Path(config.DATA) / "nyiso"
    assert F.files_root() == Path(config.DATA) / "nyiso" / "files"
    monkeypatch.setenv(F.ARCHIVE_ENV, str(tmp_path / "mine"))
    assert F.files_root() == tmp_path / "mine"


def test_a_fetch_or_build_of_the_network_asset_cannot_touch_the_packages_own_data(monkeypatch, tmp_path):
    """`chatlmp markets fetch nyiso` (or a local `markets build nyiso`) swaps `release.asset_dir("nyiso")` in whole.
    Nothing this package keeps is inside it: the filed files, the back-cast store and the node registry live under
    `files.data_home()`. Replacing the asset folder the way an unpack does leaves them all in place."""
    from chatlmp import config
    from chatlmp_markets import release

    from chatlmp_nyiso.backcast.provider import NyisoData

    data = tmp_path / "data"
    monkeypatch.setattr(config, "DATA", data)
    monkeypatch.setenv("CHATLMP_DATA", str(data))
    monkeypatch.delenv(F.ARCHIVE_ENV, raising=False)
    asset = release.asset_dir("nyiso").resolve()
    d = NyisoData()
    ours = {"files": F.files_root(), "backcast": d.results_root(), "nodes": F.data_home() / "nodes"}
    for name, path in ours.items():
        path.mkdir(parents=True)
        (path / "kept.txt").write_text(name)
        assert not path.resolve().is_relative_to(asset), (name, path, asset)
        assert not asset.is_relative_to(path.resolve()), (name, path, asset)
    (asset / "cases").mkdir(parents=True)  # an asset in place, then swapped for a new one as an unpack does
    fresh = asset.with_name(".nyiso-new")
    (fresh / "cases").mkdir(parents=True)
    old = asset.with_name(".nyiso-old")
    asset.rename(old)
    fresh.rename(asset)
    import shutil

    shutil.rmtree(old)
    assert all((p / "kept.txt").read_text() == name for name, p in ours.items())
    (ours["nodes"] / "nodes.csv").write_text("x")
    assert d.nodes_dir() == ours["nodes"]


def test_the_import_op_through_the_cli(downloads, tmp_path):
    env = sandbox_env(CHATLMP_PLUGINS=PLUGINS, CHATLMP_DATA=str(tmp_path / "data"),
                      CHATLMP_AGENT_DATA=str(tmp_path / "agent"))
    code, doc = op(env, "nyiso", "import", "--files", str(downloads / "20261105damlbmp_gen.csv"), "--files",
                   str(downloads / "notes.txt"))
    assert code == 0 and doc["command"] == "nyiso.import", doc
    assert doc["root"] == str(tmp_path / "data" / "nyiso" / "files")
    assert doc["counts"] == {"filed": 1, "kept": 0, "versioned": 0, "skipped": 1}, doc["counts"]
    code, doc = op(env, "nyiso", "import")
    assert code == 2 and doc["error"]["code"] == "invalid_input", doc
    code, doc = op(env, "nyiso", "import", "--files", str(tmp_path / "nowhere"))
    assert code == 3 and doc["error"]["code"] == "not_found", doc


def test_the_fixture_zips_are_whole():
    for z in FIXTURES.glob("*.zip"):
        with zipfile.ZipFile(z) as f:
            assert f.testzip() is None, z
