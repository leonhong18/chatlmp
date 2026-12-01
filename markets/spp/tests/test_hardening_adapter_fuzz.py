"""Adapter fuzz at the op boundary (tests/test_data_fuzz.py holds the parsers' own contract):
seeded mutations of six archive files the ops read (curves, DC-tie flows, DA prices, DA constraints). The op never answers
`internal` or prints a traceback, and a `spp.*` op does not return a file with repeated or dropped rows as clean: it refuses the
file by name or lists its issues in `notes`. Runs in one child process, as the op registry and the
file listings are per process."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import PLUGINS, SANDBOX, sandbox_env

sys.path.insert(0, str(Path(__file__).parent / "hardening"))
import world  # noqa: E402

pytestmark = pytest.mark.hardening
SEED, ROUNDS = 20261109, 18

DRIVER = r"""
import contextlib, csv, io, json, os, random, shutil, sys
from pathlib import Path
from chatlmp.agent.cli import main as cli
from chatlmp.agent.errors import EXIT

root, seed, rounds = Path(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
TARGETS = [("extra/SCARCITY-DEMAND-OR-20261107.csv", ["spp", "curves", "--day", "2026-11-07", "--product", "or"]),
           ("extra/SCARCITY-DEMAND-REGUP-20261107.csv", ["spp", "curves", "--day", "2026-11-07", "--product", "regup"]),
           ("extra/DA-DC-TIEFLOW-20261107.csv", ["spp", "dc-ties", "--day", "2026-11-07"]),
           ("extra/RT-DC-TIEFLOW-20261106.csv", ["spp", "dc-ties", "--day", "2026-11-06", "--process", "rt"])]
LMP = next(p for p in root.rglob("DA-LMP-SL-20261109*.csv"))
BC = next(p for p in root.rglob("DA-BC-20261109*.csv"))
TARGETS += [(str(LMP.relative_to(root)), ["markets", "decompose", "--market", "spp", "--day", "2026-11-09", "--limit", "2"]),
            (str(LMP.relative_to(root)), ["spp", "areas", "--day", "2026-11-09"]),
            (str(BC.relative_to(root)), ["markets", "constraints", "--market", "spp", "--day", "2026-11-09"])]
GOOD = {t: (root / t).read_bytes() for t, _ in TARGETS}
OK = set(EXIT.values()) - {EXIT["internal"]} | {0}
r = random.Random(seed)

def mutate(raw: bytes):
    kind = r.choice(["truncate", "binary", "nul", "drop_header", "swap_cols", "bad_number", "bad_time", "empty", "dup_row", "garbage_cell"])
    return kind, damage(raw, kind)


def damage(raw: bytes, kind: str) -> bytes:
    text = raw.decode("utf-8", "replace").splitlines(True)
    if kind == "empty":
        return b""
    if kind == "binary":
        return bytes(r.randrange(256) for _ in range(800))
    if kind == "nul":
        cut = r.randrange(1, max(2, len(raw)))
        return raw[:cut] + b"\x00" * 20 + raw[cut:]
    if kind == "truncate":
        return raw[: r.randrange(1, max(2, len(raw)))]
    if kind == "drop_header":
        return "".join(text[1:]).encode()
    if kind == "swap_cols":
        rows = list(csv.reader(text))
        a, b = 0, min(len(rows[0]) - 1, r.randrange(1, 5))
        for row in rows:
            if len(row) > max(a, b):
                row[a], row[b] = row[b], row[a]
        buf = io.StringIO(); csv.writer(buf, lineterminator="\r\n").writerows(rows)
        return buf.getvalue().encode()
    if kind == "dup_row":
        return "".join(text + [r.choice(text[1:] or text)]).encode()
    if kind == "bad_time":
        i = r.randrange(1, max(2, len(text)))
        return "".join(text[:i] + ["13/45/2026 99:99:99," + text[i][20:]] + text[i + 1:]).encode()
    i = r.randrange(1, max(2, len(text)))
    cells = text[i].split(",")
    cells[r.randrange(len(cells))] = r.choice(["nan", "inf", "-1e999", "NaN", "", "$$$"]) if kind == "bad_number" else "Ω"
    return "".join(text[:i] + [",".join(cells)] + text[i + 1:]).encode()

bad, caught = [], 0
for rel, argv in TARGETS:
    for round_ in range(rounds):
        path = root / rel
        kind, broken = mutate(GOOD[rel])
        path.write_bytes(broken)
        out, err = io.StringIO(), io.StringIO()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = cli(list(argv))
        except BaseException as e:
            bad.append([rel, argv, round_, f"escaped: {type(e).__name__}: {e}"])
            continue
        finally:
            path.write_bytes(GOOD[rel])
        lines = [x for x in out.getvalue().splitlines() if x.strip()]
        if code not in OK or len(lines) != 1 or "Traceback" in err.getvalue():
            bad.append([rel, argv, round_, code, out.getvalue()[:300], err.getvalue()[-300:]])
        elif code == 0 and kind == "dup_row" and argv[0] == "spp":
            noted = json.loads(lines[0]).get("notes", [])
            caught += 1
            if not any("issue" in n for n in noted):
                bad.append([rel, argv, round_, "a repeated row was returned as clean", noted])
sys.__stdout__.write(json.dumps({"bad": bad, "calls": len(TARGETS) * rounds, "caught": caught}) + "\n")
"""


def test_a_damaged_archive_file_never_becomes_an_internal_error():
    arch = world.build(SANDBOX / "adapter-fuzz-world")
    data = arch.parent / "adapter-fuzz-data"
    env = sandbox_env(CHATLMP_PLUGINS=PLUGINS, CHATLMP_SPP_FILES=str(arch), CHATLMP_DATA=str(data))
    p = subprocess.run([sys.executable, "-c", DRIVER, str(arch), str(SEED), str(ROUNDS)], capture_output=True, text=True,
                       env=env, timeout=600, stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stderr[-3000:]
    doc = json.loads(p.stdout.strip().splitlines()[-1])
    assert doc["calls"] == ROUNDS * 7 and not doc["bad"], doc["bad"][:8]
    assert doc["caught"] >= 1, "no repeated-row mutation reached the notes check"
