"""Run in its own process (the op registry loads once per process, for the plug-ins in `CHATLMP_PLUGINS`): the core's
seeded generator (`test_agent_cli_fuzz`, loaded at the pinned revision) on this market's ops, in process. Prints one
JSON document: {"calls", "answered", "ran" (op: anchored calls it answered), "reached", "bad": [[argv, why], ...]}. Run by tests/test_hardening_fuzz.py."""
from __future__ import annotations

import contextlib
import io
import json
import os
import random
import sys
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import core_suites  # noqa: E402

MINE = ("spp.", "markets.")
# Run for real when the input is valid: quick reads of the tables and the fixture archive. `markets.backcast` is a job
# (E2 re-clears hours) and stays in the generator's refused-input class, as the core keeps its jobs.
CHEAP = {"spp.areas", "spp.dc-ties", "spp.curves", "spp.import", "markets.list", "markets.decompose",
         "markets.constraints", "markets.losses", "markets.sf", "markets.nodes", "markets.params"}
# The data-release ops (`markets.fetch`, `markets.build`, `markets.verify`) read no SPP data and write release folders:
# the shared layer's own suite fuzzes them.
LEFT_OUT = {"markets.fetch", "markets.build", "markets.verify"}
CHEAP -= LEFT_OUT
# `spp.import` anchored on a file whose name the package does not read: refused, so the fuzz never writes into the files
# folder (the test checks that nothing did).
NOT_AN_SPP_FILE = str(Path(__file__).resolve().parents[1] / "fixtures" / "spp" / "SYNTHETIC")
IDISH = {"market", "area", "tie", "source", "interval", "location", "constraint", "rung", "variant", "prefix", "product",
         "process"}


def generator():
    fz = core_suites.load("test_agent_cli_fuzz")
    fz.CHEAP = set(fz.CHEAP) | CHEAP
    fz.IDISH = set(fz.IDISH) | IDISH
    return fz


def ops():
    from chatlmp.agent.ops import registry

    return sorted((o for n, o in registry().items() if n.startswith(MINE) and n not in LEFT_OUT), key=lambda o: o.name)


# Each generated call, re-anchored: the required market and a day with data replace whatever the generator chose for them, so
# the rest of its flags reach the op itself rather than stopping at the market or day refusal.
ANCHOR = {"markets.backcast": ["--market", "spp", "--rung", "E0", "--days", "1"],
          "markets.params": ["--market", "spp", "--at", "2026-11-09"], "markets.nodes": ["--market", "spp"],
          "markets.list": ["--market", "spp"],
          "spp.areas": ["--day", "2026-11-09"], "spp.dc-ties": ["--day", "2026-11-07"], "spp.curves": ["--day", "2026-11-07"],
          "spp.import": ["--files", NOT_AN_SPP_FILE]}
DAY_OPS = ("markets.decompose", "markets.constraints", "markets.losses", "markets.sf")
# `--files` too: a generated path must never replace the anchored, refused one (the fuzz writes nothing)
FIXED = {"--market", "--day", "--at", "--rung", "--days", "--input", "--format", "--out", "--files"}


def anchored(fz, argv: list[str]) -> list[str]:
    name = fz._op_of(argv)
    words = name.split(".")
    pin = ANCHOR.get(name) or ["--market", "spp", "--day", "2026-11-09"]
    rest, i = [], len(words)
    while i < len(argv):
        if argv[i] in FIXED:
            i += 2
            continue
        if argv[i].startswith("--"):
            rest.append(argv[i])
        i += 1
    keep: list[str] = []
    for j, a in enumerate(argv[len(words):], len(words)):  # each remaining flag with its value
        if a in rest and j + 1 < len(argv) and not argv[j + 1].startswith("--"):
            keep += [a, argv[j + 1]]
    return [*words, *pin, *keep]


VALID = ["spp"] * 8 + ["2026-11-07", "2026-11-09", "SWPP", "SWPW", "MILES_CITY", "SPPNORTH_HUB"]


def main() -> int:
    from chatlmp.agent.cli import main as cli

    work, seed, n = Path(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])
    fz = generator()
    fz._files(work)
    os.chdir(work)
    r, mine, bad, reached = random.Random(seed), ops(), [], set()
    answered, ran = 0, {}
    for k in range(n):
        argv = fz._example(r, mine, VALID)
        if k % 2:
            argv = anchored(fz, argv)
        reached.add(fz._op_of(argv))
        out, err = io.StringIO(), io.StringIO()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = cli(list(argv))
        except BaseException:  # noqa: BLE001 - anything that escapes main breaks the contract
            bad.append((["chatlmp", *argv], "escaped main:\n" + traceback.format_exc()[-2000:]))
            continue
        answered += code == 0
        if code == 0 and k % 2:
            ran[fz._op_of(argv)] = ran.get(fz._op_of(argv), 0) + 1
        why = fz._check({"argv": ["chatlmp", *argv], "code": code, "stdout": out.getvalue(), "stderr": err.getvalue()})
        if why:
            bad.append((["chatlmp", *argv], why))
    (work / "unreadable.json").chmod(0o600)
    sys.__stdout__.write(json.dumps({"calls": n, "answered": answered, "ran": ran, "reached": sorted(x for x in reached if x), "bad": bad}) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
