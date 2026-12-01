"""`chatlmp pjm import` and `files.py`: files you saved yourself, filed where the readers find them. Every file here is
invented, written into a temporary folder (the committed fixtures are copied, never moved). Nothing touches the network.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from chatlmp_pjm import files as F
from chatlmp_pjm.backcast.provider import PjmData
from chatlmp_pjm.data.dataminer import FEEDS
from conftest import FIXTURES, PLUGINS, sandbox_env

FIX = FIXTURES / "pjm"
ON = dt.date(2026, 11, 20)  # the import day the tests pass for undated files


def _saved(folder: Path, *names: str) -> Path:
    """A folder of files a person saved: copies of the invented fixtures under the names they had."""
    folder.mkdir(parents=True, exist_ok=True)
    for n in names:
        shutil.copy(FIX / n, folder / n)
    return folder


def test_the_feed_table_is_the_readers():
    assert set(F.FEEDS) == set(FEEDS)


@pytest.mark.parametrize("name,product,day", [
    ("da_hrl_lmps.csv", "dm-da-hrl-lmps", None),
    ("da_hrl_lmps_20260804.csv", "dm-da-hrl-lmps", dt.date(2026, 8, 4)),
    ("rt_fivemin_hrl_lmps_2026-08-04.csv", "dm-rt-fivemin-hrl-lmps", dt.date(2026, 8, 4)),
    ("da_reserve_market_results (1).csv", "dm-da-reserve-market-results", None),
    ("lmp-hub-definitions.xlsx", "static-hub-definitions", None),
    ("pjm-contingency-list.xml", "static-contingency-list", None),
    ("agg_definitions.csv", "dm-agg-definitions", None)])
def test_a_name_gives_the_product_and_day(name, product, day):
    assert F.recognise(name)[:2] == (product, day)


@pytest.mark.parametrize("name", ["notes.txt", "da_hrl_lmps.xlsx", "da_hrl_lmps_20261332.csv", "not_a_feed.csv",
                                  ".da_hrl_lmps.csv", "lmp-bus-model (1).xlsx"])
def test_any_other_name_is_not_recognised_and_says_why(name):
    product, day, why = F.recognise(name)
    assert product is None and day is None and why


def test_filed_kept_versioned_and_skipped(tmp_path):
    root = tmp_path / "files"
    src = _saved(tmp_path / "downloads", "da_hrl_lmps.csv", "lmp-hub-definitions.xlsx")
    (src / "notes.txt").write_text("not a PJM file\n")
    shutil.copy(FIX / "da_hrl_lmps_20251102.csv", src / "da_hrl_lmps_20251102.csv")
    before = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in src.iterdir()}

    rows = F.import_files([src], root, on=ON)
    by = {Path(r.file).name: r for r in rows}
    assert {n: r.status for n, r in by.items()} == {"da_hrl_lmps.csv": "filed", "lmp-hub-definitions.xlsx": "filed",
                                                    "notes.txt": "skipped", "da_hrl_lmps_20251102.csv": "filed"}
    assert by["da_hrl_lmps_20251102.csv"].path == str(root / "dm-da-hrl-lmps" / "2025-11-02" / "da_hrl_lmps_20251102.csv")
    assert by["da_hrl_lmps.csv"].day == ON.isoformat() and "import date" in by["da_hrl_lmps.csv"].reason
    assert by["lmp-hub-definitions.xlsx"].path == str(root / "static-hub-definitions" / ON.isoformat() / "lmp-hub-definitions.xlsx")
    assert by["notes.txt"].path is None and by["notes.txt"].product is None and "not a name" in by["notes.txt"].reason
    assert not list(root.rglob(".*.part")) and not (root / "notes.txt").exists()
    assert {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in src.iterdir()} == before, "the user's files untouched"

    again = F.import_files([src / "da_hrl_lmps.csv"], root, on=ON)
    assert [r.status for r in again] == ["kept"]

    (src / "da_hrl_lmps.csv").write_text((src / "da_hrl_lmps.csv").read_text() + "\n")  # a re-export: other bytes
    new = F.import_files([src / "da_hrl_lmps.csv"], root, on=ON)
    assert [r.status for r in new] == ["versioned"]
    filed = Path(new[0].path)
    assert filed.parent == root / "dm-da-hrl-lmps" / ON.isoformat() and filed.name.startswith("da_hrl_lmps__")
    assert F.original_name(filed.name) == "da_hrl_lmps.csv"
    assert F.in_force_files(filed.parent.iterdir()) == [filed]  # the newest filing of the name is the one in force

    assert [r.status for r in F.import_files([src / "da_hrl_lmps.csv"], root, on=ON)] == ["kept"]


def test_a_missing_path_and_the_files_folder_itself_are_skipped(tmp_path):
    root = tmp_path / "files"
    F.import_files([_saved(tmp_path / "d", "da_hrl_lmps.csv")], root, on=ON)
    rows = F.import_files([tmp_path / "nowhere", root], root, on=ON)
    assert [r.status for r in rows] == ["skipped", "skipped"]
    assert "no such file" in rows[0].reason and "already under the files folder" in rows[1].reason


def test_an_interrupted_copy_leaves_no_file_behind(tmp_path):
    root = tmp_path / "files"
    src = _saved(tmp_path / "d", "da_hrl_lmps.csv")

    def stop(dest):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        F.import_files([src], root, hook=stop, on=ON)
    assert not [p for p in root.rglob("*") if p.is_file()], "no half-written file, no .part"


def test_in_force_files_takes_the_newest_filing_the_suffixed_one_on_a_tie(tmp_path):
    a, b = tmp_path / "x.csv", tmp_path / "x__0123456789ab.csv"
    a.write_text("1")
    b.write_text("2")
    os.utime(a, ns=(10**18, 10**18))
    os.utime(b, ns=(10**18, 10**18))
    assert F.in_force_files([a, b]) == [b]
    os.utime(a, ns=(2 * 10**18, 2 * 10**18))
    assert F.in_force_files([a, b]) == [a]
    assert F.original_name("x__0123456789ab.csv") == "x.csv" and F.original_name("x.csv") == "x.csv"


def test_the_readers_find_the_filed_files(tmp_path):
    root = tmp_path / "files"
    src = _saved(tmp_path / "d", "da_hrl_lmps.csv", "da_reserve_market_results.csv", "pjm-contingency-list.xml",
                 "lmp-hub-definitions.xlsx")
    rows = F.import_files([src], root, on=ON)
    assert {r.status for r in rows} == {"filed"}
    d = PjmData(root)
    day = dt.date(2026, 7, 14)  # the fixtures' operating day
    assert day in d.price_days() and d.prices(day) is not None
    assert d.reserve_days("da") == [day]
    got = d.contingency_list()
    assert got is not None and got[1].parent.parent.name == "static-contingency-list"
    assert d.files().has("lmp-hub-definitions.xlsx")


def test_a_known_name_on_other_bytes_is_skipped_with_the_reason_and_never_copied(tmp_path):
    src = tmp_path / "d"
    src.mkdir()
    (src / "da_hrl_lmps_20260805.csv").write_bytes(bytes(range(256)) * 8)  # binary junk under a feed's name
    (src / "rt_hrl_lmps.csv").write_bytes(b"datetime_beginning_utc,pnode_name\r\n1,ELM\xe9\r\n")  # Latin-1, not UTF-8
    (src / "hrl_load_metered.csv").write_text("one line with no header\n")
    (src / "lmp-hub-definitions.xlsx").write_text("a,b\n1,2\n")
    (src / "pjm-contingency-list.xml").write_bytes(b"\x89PNG\r\n\x1a\n")
    root = tmp_path / "files"
    rows = {Path(r.file).name: r for r in F.import_files([src], root, on=ON)}
    assert {r.status for r in rows.values()} == {"skipped"}
    assert "binary bytes" in rows["da_hrl_lmps_20260805.csv"].reason
    assert "not UTF-8" in rows["rt_hrl_lmps.csv"].reason
    assert "no comma-separated header" in rows["hrl_load_metered.csv"].reason
    assert "not an Excel workbook" in rows["lmp-hub-definitions.xlsx"].reason
    assert "not XML" in rows["pjm-contingency-list.xml"].reason
    assert all("nothing copied" in r.reason for r in rows.values())
    assert not [p for p in root.rglob("*") if p.is_file()]
    assert F.content_problem(FIX / "da_hrl_lmps.csv") is None and F.content_problem(FIX / "pjm-contingency-list.xml") is None
    assert F.content_problem(FIX / "lmp-hub-definitions.xlsx") is None


def test_a_csv_that_is_not_its_feed_is_skipped_with_the_readers_reason(tmp_path):
    """A CSV under a feed's name whose columns are another file's, or whose rows the feed's reader refuses, is never
    filed: the reader reads it at import, so no later op stumbles on it."""
    src = tmp_path / "d"
    src.mkdir()
    (src / "da_hrl_lmps_20260808.csv").write_text("foo,bar,baz\n1,2,3\n")  # CSV-shaped, not that feed
    header = (FIX / "rt_hrl_lmps.csv").read_text().splitlines()[0]
    (src / "rt_hrl_lmps_20260808.csv").write_text(header + "\nalso,not,a,row\n")  # the feed's header, junk below
    root = tmp_path / "files"
    rows = {Path(r.file).name: r for r in F.import_files([src], root, on=ON)}
    assert {r.status for r in rows.values()} == {"skipped"}, rows
    assert "da_hrl_lmps reader cannot read it" in rows["da_hrl_lmps_20260808.csv"].reason
    assert all("nothing copied" in r.reason for r in rows.values())
    assert not [p for p in root.rglob("*") if p.is_file()]
    assert F.parse_problem(FIX / "da_hrl_lmps.csv") is None and F.parse_problem(FIX / "lmp-bus-model.xlsx") is None
    assert F.reader_key("readme.txt") is None


def test_a_broken_file_of_a_later_day_does_not_block_an_earlier_day(tmp_path):
    """A saved export that does not parse refuses only the days it could hold: one named for a later first day leaves
    the day asked alone; one named for that day or an earlier one, or an undated one, refuses it."""
    from chatlmp.agent.errors import AgentError

    day = dt.date(2026, 7, 14)  # the fixtures' operating day
    root = tmp_path / "files"
    good = tmp_path / "d" / "da_hrl_lmps_20260714.csv"
    good.parent.mkdir(parents=True)
    shutil.copy(FIX / "da_hrl_lmps.csv", good)
    assert {r.status for r in F.import_files([good], root, on=ON)} == {"filed"}
    later = root / F.dm_product("da_hrl_lmps") / "2026-08-05" / "da_hrl_lmps_20260805.csv"
    later.parent.mkdir(parents=True)
    later.write_bytes(bytes(range(256)) * 8)  # put there by hand, past the import's check
    d = PjmData(root)
    assert d.prices(day) is not None and day in d.price_days()
    assert dt.date(2026, 8, 5) in d.price_days()  # listed, so asking for it gives the refusal, never a quiet gap
    with pytest.raises(AgentError, match="does not parse"):
        d.prices(dt.date(2026, 8, 5))
    earlier = root / F.dm_product("da_hrl_lmps") / "2026-07-01" / "da_hrl_lmps_20260701.csv"
    earlier.parent.mkdir(parents=True)
    earlier.write_bytes(bytes(range(256)) * 8)  # could hold 2026-07-14: a renamed export names its first day
    with pytest.raises(AgentError, match="does not parse"):
        PjmData(root).prices(day)


def test_the_files_root_is_the_archive_variable_else_the_data_folder(monkeypatch, tmp_path):
    monkeypatch.setenv(F.ARCHIVE_ENV, str(tmp_path / "mine"))
    assert F.files_root() == tmp_path / "mine"
    monkeypatch.delenv(F.ARCHIVE_ENV)
    from chatlmp.config import DATA

    assert F.files_root() == Path(DATA) / "pjm" / "files"  # outside the release's asset folder <data>/markets/pjm


def test_the_files_module_is_light_and_offline():
    """PJM's files module and the shared filing it configures (`chatlmp_markets.files`) import no network client and no
    data library, and importing them loads none: filing is the standard library's work."""
    from chatlmp_markets import files as shared

    for module in (F, shared):
        text = Path(module.__file__).read_text()
        for bad in ("urllib", "http", "socket", "requests", "pandas", "numpy"):
            assert f"import {bad}" not in text and f"from {bad}" not in text, (module.__name__, bad)
    heavy = ("pandas", "numpy", "scipy", "socket", "urllib.request", "http.client")
    p = subprocess.run([sys.executable, "-c", f"import sys, chatlmp_pjm.files; print([m for m in {heavy!r} "
                        "if m in sys.modules])"], capture_output=True, text=True, env=sandbox_env(), timeout=120,
                       stdin=subprocess.DEVNULL)
    assert p.returncode == 0 and p.stdout.strip() == "[]", (p.stdout, p.stderr[-2000:])


def test_the_op_files_and_answers_one_row_per_file(tmp_path):
    root = tmp_path / "files"
    src = _saved(tmp_path / "d", "da_hrl_lmps.csv")
    (src / "readme.txt").write_text("x\n")
    env = sandbox_env(CHATLMP_PLUGINS=PLUGINS, CHATLMP_PJM_ARCHIVE=str(root))
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", "pjm", "import", "--files", str(src)],
                       capture_output=True, text=True, env=env, timeout=300, stdin=subprocess.DEVNULL)
    assert p.returncode == 0, (p.stdout[-2000:], p.stderr[-2000:])
    doc = json.loads(p.stdout)
    assert doc["command"] == "pjm.import" and doc["root"] == str(root)
    assert doc["counts"] == {"filed": 1, "kept": 0, "versioned": 0, "skipped": 1}
    assert {r["status"] for r in doc["rows"]} == {"filed", "skipped"}
    assert all(set(r) == {"file", "product", "day", "status", "path", "reason"} for r in doc["rows"])
    filed = next(r for r in doc["rows"] if r["status"] == "filed")
    assert Path(filed["path"]).is_file() and filed["product"] == "dm-da-hrl-lmps"
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", "pjm", "import", "--files", str(src / "da_hrl_lmps.csv")],
                       capture_output=True, text=True, env=env, timeout=300, stdin=subprocess.DEVNULL)
    assert json.loads(p.stdout)["counts"]["kept"] == 1, "a second call is its own run, never a cached answer"


def test_the_op_refuses_an_unknown_flag(tmp_path):
    env = sandbox_env(CHATLMP_PLUGINS=PLUGINS, CHATLMP_PJM_ARCHIVE=str(tmp_path / "files"))
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", "pjm", "import", "--input",
                        json.dumps({"files": ["x"], "fetch": True})], capture_output=True, text=True, env=env, timeout=300,
                       stdin=subprocess.DEVNULL)
    assert p.returncode != 0 and not (tmp_path / "files").exists()
