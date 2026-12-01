"""Adapter fuzz through the ops (`test_adapter_fuzz.py` holds the adapters on their own): a truncated, empty,
garbage or re-laid-out archived file, an OASIS error file, or a seeded corruption of a real zip must never fail an op
with a traceback or exit 1. It reads as no data on that day, or as a refusal with its reason."""
from __future__ import annotations

import json
import random
import shutil
import subprocess
import sys
import zipfile

import pytest

import caiso_world as CW
import hardening_support as H

pytestmark = pytest.mark.hardening

CALLS = [["markets", "decompose", "--market", "caiso", "--day", "2026-10-01"],
         ["markets", "constraints", "--market", "caiso", "--day", "2026-10-01"],
         ["markets", "backcast", "--market", "caiso", "--rung", "E1", "--start", "2026-10-01", "--days", "2"],
         ["markets", "backcast", "--market", "caiso", "--rung", "E2", "--start", "2026-10-01", "--days", "1"],
         ["caiso", "ghg", "--start", "2026-10-01", "--days", "1"],
         ["caiso", "ir", "--start", "2026-11-01", "--days", "1"],
         ["caiso", "footprint", "--on", "2026-11-01"]]
TARGETS = [("pub-bid-dam", "2026-10-01"), ("load-forecast-dam", "2026-10-01"), ("dam-lmp-grp", "2026-10-01"), ("dam-nomogram", "2026-10-01"), ("dam-cap-prc-grp", "2026-11-01"), ("atl-apnode", "2026-11-01"), ("ghg-allowance", "2026-10-01"), ("dam-cap-req-awrd", "2026-11-01")]


def _replace_zip(path, mutate):
    with zipfile.ZipFile(path) as z:
        members = {n: z.read(n).decode("utf-8", "replace") for n in z.namelist()}
    first = next(iter(members))
    members[first] = mutate(members[first])
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for n, t in members.items():
            z.writestr(n, t)


def _reorder(text):
    lines = text.splitlines()
    head = lines[0].split(",")
    return "\n".join(",".join(reversed(x.split(","))) for x in lines[:50])


def _truncate_row(text):
    return text[: len(text) // 2]


def _no_required(text):
    lines = text.splitlines()
    return "\n".join([lines[0].replace("INTERVALENDTIME_GMT", "X_END").replace("INTERVAL_END_GMT", "X_END"), *lines[1:]])


def _oasis_error(text):
    return "<m:OASISReport><ERR_CODE>1000</ERR_CODE><ERR_DESC>No data</ERR_DESC></m:OASISReport>"


CORRUPTIONS = {
    "empty": lambda p: p.write_bytes(b""),
    "garbage": lambda p: p.write_bytes(b"not a zip at all" * 30),
    "truncated-zip": lambda p: p.write_bytes(p.read_bytes()[: p.stat().st_size // 2]),
    "truncated-row": lambda p: _replace_zip(p, _truncate_row),
    "reordered-columns": lambda p: _replace_zip(p, _reorder),
    "missing-column": lambda p: _replace_zip(p, _no_required),
    "oasis-error": lambda p: _replace_zip(p, _oasis_error),
}


@pytest.fixture(scope="module")
def clean():
    return CW.build_archive(H.fresh("adapter-clean") / "archive", e2=True)


def _files(archive):
    out = []
    for product, day in TARGETS:
        out += list((archive / product / day).glob("*.zip"))
    return out


def run(archive, *args):
    H.core_tests()
    from agent_procs import check_cli

    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *args], capture_output=True, text=True, timeout=180,
                       env=H.environment(archive, archive.parent / "results"), stdin=subprocess.DEVNULL, cwd=H.ROOT)
    rec = {"argv": ["chatlmp", *args], "code": p.returncode, "stdout": p.stdout, "stderr": p.stderr}
    return check_cli(rec), rec  # the core's contract: documented exit (never 1), one JSON, an error block, no traceback


@pytest.mark.parametrize("name", list(CORRUPTIONS))
def test_a_corrupted_file_keeps_every_op_on_the_contract(name, clean):
    root = H.fresh(f"adapter-{name}")
    archive = CW.clone(clean, root / "archive")
    for f in _files(archive):
        CORRUPTIONS[name](f)
    for call in CALLS:
        run(archive, *call)


def test_seeded_byte_fuzz_keeps_the_contract(clean):
    r = random.Random(20261108)
    root = H.fresh("adapter-bytes")
    for i in range(10):
        archive = CW.clone(clean, root / f"a{i}")
        for f in _files(archive):
            b = bytearray(f.read_bytes())
            for _ in range(r.randint(1, 40)):
                b[r.randrange(len(b))] = r.randrange(256)
            f.write_bytes(bytes(b))
        for call in r.sample(CALLS, 3):
            run(archive, *call)
        shutil.rmtree(archive)
