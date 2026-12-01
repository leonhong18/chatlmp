"""This package's invented files never pass for MISO's published data.

The committed fixtures (`tests/fixtures/synthetic/`, written by `miso_synth.py`) and the synthetic world
(`miso_world.py`) use MISO's file names and the layouts the readers read. Results are marked invented only when a
`SYNTHETIC` file sits at the archive's root, so a fixture filed into an archive without one would come back as `basis:
published`, `synthetic` false, with MISO's terms code. So every invented file carries one machine-readable mark
(`data._read.INVENTED`, in a title line or cell, or a JSON key), the parser carries it into
`FileInfo.invented`, the import skips such a file for an archive not marked invented (and files it into one that is),
and the archive reader refuses one found in an archive not marked invented however it got there.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import miso_world as W
from conftest import PLUGINS, SYNTHETIC, fixture_files, sandbox_env

from chatlmp_markets.data import SYNTHETIC_FILE
from chatlmp_miso import files as F
from chatlmp_miso.data import parse
from chatlmp_miso.data._read import INVENTED
from chatlmp_miso.data.inbox import import_files

FIXTURE = "20260308_da_exante_lmp.csv"
DAY = "2026-03-08"


@pytest.mark.parametrize("name", [p.name for p in fixture_files()])
def test_every_committed_fixture_carries_the_mark(name):
    info = parse(SYNTHETIC / name).info
    assert info.invented and INVENTED in info.invented, (name, info.invented)


def test_the_worlds_files_carry_the_mark(tmp_path):
    W.write(W.build(), tmp_path / "archive", tmp_path / "masked", packages=False, registry=False)
    files = [p for p in (tmp_path / "archive").rglob("*") if p.is_file() and F.product_of(p.name) is not None]
    assert files
    for p in files:
        assert INVENTED in (parse(p).info.invented or ""), p.name


def test_a_real_layout_without_the_mark_reads_as_unmarked():
    """The mark is the only thing that sets `invented`: the same file without it parses as before, unmarked."""
    data = (SYNTHETIC / FIXTURE).read_bytes()
    lines = [x for x in data.split(b"\n") if INVENTED.encode() not in x]
    stripped = b"\n".join(lines)
    parsed = parse(stripped, FIXTURE)
    assert parsed.info.invented is None and len(parsed.records) == len(parse(SYNTHETIC / FIXTURE).records)


def _import(archive: Path, saved: Path, data: Path) -> dict:
    """`chatlmp miso import --files <saved>` into `archive`, a real CLI process."""
    env = sandbox_env(CHATLMP_PLUGINS=PLUGINS, CHATLMP_MISO_ARCHIVE=str(archive), CHATLMP_DATA=str(data))
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", "miso", "import", "--files", str(saved)], env=env,
                       capture_output=True, text=True, timeout=300, stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stdout + p.stderr
    return json.loads(p.stdout.strip().splitlines()[-1])


def _decompose(archive: Path, data: Path) -> tuple[int, dict]:
    env = sandbox_env(CHATLMP_PLUGINS=PLUGINS, CHATLMP_MISO_ARCHIVE=str(archive), CHATLMP_DATA=str(data))
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", "markets", "decompose", "--market", "miso", "--day",
                        DAY, "--limit", "3"], env=env, capture_output=True, text=True, timeout=300,
                       stdin=subprocess.DEVNULL)
    return p.returncode, json.loads(p.stdout.strip().splitlines()[-1])


def test_the_import_skips_a_fixture_for_an_archive_not_marked_invented(tmp_path):
    """A fixture given to the import, then `markets decompose`, must never answer it as MISO's published prices: the
    import skips it, names the mark, leaves it where the person put it and files nothing, so the op has nothing to
    present."""
    saved, archive = tmp_path / "downloads", tmp_path / "archive"
    saved.mkdir()
    shutil.copy(SYNTHETIC / FIXTURE, saved / FIXTURE)
    rep = _import(archive, saved, tmp_path / "data")
    assert rep["counts"]["filed"] == 0, rep
    [why] = [r["reason"] for r in rep["rows"] if r["file"].endswith(FIXTURE) and r["status"] == "skipped"]
    assert INVENTED in why and "not marked invented" in why, why
    assert (saved / FIXTURE).is_file() and not (archive / "da_exante_lmp").exists()
    code, doc = _decompose(archive, tmp_path / "data")
    assert code != 0 and "error" in doc, doc


def test_an_archive_marked_invented_takes_the_fixture_and_says_so(tmp_path):
    """The test and benchmark world is an archive marked invented: the import files an invented file into it, and
    every result that reads it says the data is invented."""
    saved, archive = tmp_path / "downloads", tmp_path / "archive"
    saved.mkdir()
    archive.mkdir()
    (archive / SYNTHETIC_FILE).write_text("invented test archive\n")
    shutil.copy(SYNTHETIC / FIXTURE, saved / FIXTURE)
    rep = _import(archive, saved, tmp_path / "data")
    assert [r["file"].split("/")[-1] for r in rep["rows"] if r["status"] == "filed"] == [FIXTURE], rep
    code, doc = _decompose(archive, tmp_path / "data")
    assert code == 0, doc
    assert doc["provenance"]["synthetic"] is True and doc["provenance"]["basis"] == "synthetic"
    assert doc["synthetic"] and "invented" in doc["synthetic"]


def test_a_fixture_copied_into_an_archive_by_hand_is_not_read_as_misos(tmp_path):
    """However an invented file got into an archive not marked invented (copied by hand, or filed by another tool), the
    reader refuses it as unavailable, naming the file and the mark, never as MISO's published prices."""
    archive = tmp_path / "archive"
    folder = archive / "da_exante_lmp" / DAY
    folder.mkdir(parents=True)
    shutil.copy(SYNTHETIC / FIXTURE, folder / FIXTURE)
    code, doc = _decompose(archive, tmp_path / "data")
    assert code == 4 and doc["error"]["code"] == "unavailable", doc
    assert FIXTURE in doc["error"]["message"] and INVENTED in doc["error"]["message"], doc


def test_the_weekly_zip_copied_by_hand_is_not_read_as_misos_and_fails_run_rung(tmp_path):
    """The five-minute zip has its own read path (`five_minute_frame`, not `parse`): copied into an archive not
    marked invented, a read refuses it naming the mark, and `run_rung` counts the day as a reason, as the op lists it
    without data, instead of stopping on the refusal."""
    import datetime as dt

    from chatlmp.agent.errors import AgentError
    from chatlmp_miso.backcast.data import MisoData
    from chatlmp_miso.backcast.run import run_rung

    name = "20260309_5MIN_LMP.zip"
    folder = tmp_path / "archive" / "rt_5min_expost_lmp" / "2026-03-09"
    folder.mkdir(parents=True)
    shutil.copy(SYNTHETIC / name, folder / name)
    d = MisoData(tmp_path / "archive", tmp_path / "masked", tmp_path / "results")
    with pytest.raises(AgentError) as e:
        d.prices(dt.date(2026, 3, 4), "rt_5min_expost_lmp")
    assert e.value.code == "unavailable" and name in e.value.message and INVENTED in e.value.message
    res = run_rung("E0", [dt.date(2026, 3, 4)], d, sources=("rt_5min_expost_lmp",))
    assert res.ok is False and any(name in r and INVENTED in r for r in res.reasons), res.reasons


def test_a_zip_member_that_cannot_be_read_does_not_stop_the_mark_check():
    """A zip may hold a member no reader opens (an unsupported compression method): the mark check passes over it and
    still finds the mark in the member it can read, and the product's parser, which reads only its own member, still
    reads the file (the check once raised NotImplementedError there)."""
    import io
    import zipfile

    from chatlmp_miso.data._read import invented

    src = SYNTHETIC / "20260309_5MIN_LMP.zip"
    out = io.BytesIO()
    with zipfile.ZipFile(src) as old, zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as new:
        new.writestr("readme.txt", b"another member")  # first, so the check must pass over it to reach the mark
        for i in old.infolist():
            new.writestr(i, old.read(i))
    raw = bytearray(out.getvalue())
    # the first member, read as compressed with a method zipfile cannot read (Deflate64, 9), in both of its headers
    for sig, off in ((b"PK\x03\x04", 8), (b"PK\x01\x02", 10)):
        at = raw.find(sig)
        raw[at + off:at + off + 2] = (9).to_bytes(2, "little")
    with zipfile.ZipFile(io.BytesIO(bytes(raw))) as z, pytest.raises(NotImplementedError):
        z.read("readme.txt")  # the member really cannot be read
    assert INVENTED in (invented(bytes(raw), src.name) or "")
    parsed = parse(bytes(raw), src.name)
    assert len(parsed.records) == len(parse(src).records) and INVENTED in (parsed.info.invented or "")


def test_import_files_names_the_mark_in_process(tmp_path):
    """The same refusal through `import_files` (the op's and the filing tests' entry)."""
    rows = import_files([SYNTHETIC / FIXTURE], tmp_path / "archive")
    assert [r.status for r in rows] == ["skipped"] and INVENTED in rows[0].reason
