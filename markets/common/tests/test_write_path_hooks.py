"""Every agent write path has a named test-hook point (docs/guide/markets.md, "Hardening"), and a process killed there
leaves the old file or the new one, never a torn one. The inventory is read from the source, so a new write path that
bypasses the hooked primitives fails here until it gets a point."""
from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

import conftest as C

pytestmark = pytest.mark.hardening
ROOT = Path(__file__).resolve().parents[1]
# (file, why its direct write is allowed): each writes through a point named in the guide
ALLOWED = {"src/chatlmp_markets/_atomic.py": "write_atomic: markets.replace.<name>",
           "src/chatlmp_markets/nodes/curation.py": "markets.curation.replace.<name>",
           "src/chatlmp_markets/testing.py": "a test kit, never reached at run time",
           "src/chatlmp_markets/commands/markets.py": "copies a live manifest into a temporary folder to read it",
           "src/chatlmp_markets/files.py": "place: the hook's part stage, each market's own point (pjm.import.replace, "
                                           "miso.import.part, nyiso.import.part)"}
# Known gaps, held apart so the check above stays strict and these stay visible (test_the_known_gaps_are_closed fails
# until each gets a hooked primitive or a named point, then the entry goes)
KNOWN_GAPS = {"src/chatlmp_markets/network/checks.py": "os.replace with no named test-hook point (the N1-N4 report)",
              "src/chatlmp_markets/release/packer.py": "os.replace with no named test-hook point (an asset, pins.json)"}
WRITE = re.compile(r"\bos\.replace\(|\.write_text\(|\.write_bytes\(|\.to_parquet\(|\.replace\(p\)|\bshutil\.(copy|move)")
POINTS = ["markets.replace.", "markets.backcast.chunk", "markets.backcast.day-saved", "markets.store.day-written",
          "markets.curation.journal-appended", "markets.curation.replace."]


def sources():
    yield from sorted((ROOT / "src/chatlmp_markets").rglob("*.py"))


def _bypasses(skip) -> list[str]:
    bad = []
    for f in sources():
        rel = str(f.relative_to(ROOT))
        if rel in skip:
            continue
        for n, line in enumerate(f.read_text().splitlines(), 1):
            if WRITE.search(line) and not line.lstrip().startswith("#"):
                if "write_atomic(" in line or "lambda t: t.write_text" in line or "df.to_parquet" in line:
                    continue
                bad.append(f"{rel}:{n}: {line.strip()}")
    return bad


def test_no_write_path_bypasses_the_hooked_primitives():
    bad = _bypasses({**ALLOWED, **KNOWN_GAPS})
    assert not bad, "a write that is not through a hooked primitive:\n" + "\n".join(bad)


@pytest.mark.xfail(strict=True, reason="known gaps: " + "; ".join(f"{k}: {v}" for k, v in KNOWN_GAPS.items()))
def test_the_known_gaps_are_closed():
    assert not _bypasses(ALLOWED)


def test_every_point_exists_in_code_and_is_in_the_guide():
    code = "\n".join(f.read_text() for f in sources())
    guide = (ROOT / "docs/guide/markets.md").read_text()
    for point in POINTS:
        assert point in code, point
        assert point.rstrip(".") in guide, f"{point} is not documented"


DRIVER = {
    "atomic": """
from chatlmp_markets._atomic import write_atomic
write_atomic(root / "f.json", lambda t: t.write_text('{"v": 2}'))
""",
    "library": """
from chatlmp_markets._atomic import write_json
write_json(root / "f.json", {"v": 2})
""",
    "store": """
import datetime as dt, pandas as pd
from chatlmp_markets.backcast import ResultStore
ResultStore(root).save("base", dt.date(2026,1,5), pd.DataFrame({"hour":[1], "stamp":["s2"], "v":[2.0]}))
""",
    "curation": """
from chatlmp_markets.nodes.curation import CurationStore
CurationStore(root).decide([{"target": "N2", "action": "place", "site": "S", "lon": -90.0, "lat": 35.0}], actor="owner")
""",
}


def run_to(kind: str, point: str, root: Path, tmp: Path) -> None:
    d = tmp / "hooks"
    d.mkdir()
    (tmp / "h.json").write_text(json.dumps({"dir": str(d), "pause": {point: 1}}))
    code = f"from pathlib import Path\nroot = Path({str(root)!r})\n" + DRIVER[kind]
    env = C.sandbox_env(CHATLMP_TEST_HOOKS=str(tmp / "h.json"))
    p = subprocess.Popen([sys.executable, "-c", code], env=env, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL)
    f, end = d / point, time.monotonic() + 60
    try:
        while not f.exists():
            assert p.poll() is None, p.communicate()
            assert time.monotonic() < end
            time.sleep(0.01)
        os.kill(int(f.read_text()), signal.SIGKILL)
        p.wait(30)
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()


@pytest.mark.parametrize("kind", ["atomic", "library"])
def test_a_kill_before_the_rename_leaves_the_old_file(tmp_path, kind):
    root = tmp_path / "r"
    root.mkdir()
    (root / "f.json").write_text('{"v": 1}')
    run_to(kind, "markets.replace.f.json", root, tmp_path)
    assert json.loads((root / "f.json").read_text()) == {"v": 1}


def test_a_kill_inside_a_store_save_leaves_the_day_readable(tmp_path):
    import datetime as dt

    import pandas as pd

    from chatlmp_markets.backcast import ResultStore

    root = tmp_path / "r"
    s = ResultStore(root)
    s.save("base", dt.date(2026, 1, 5), pd.DataFrame({"hour": [1], "stamp": ["s1"], "v": [1.0]}))
    run_to("store", "markets.replace.2026-01-05.parquet", root, tmp_path)
    assert s.read("base", dt.date(2026, 1, 5)).v.tolist() == [1.0]
    assert s.sweep("base")  # the dead writer's temporary file is found and removed
    s.save("base", dt.date(2026, 1, 5), pd.DataFrame({"hour": [1], "stamp": ["s3"], "v": [3.0]}))  # its lock died with it
    assert s.read("base", dt.date(2026, 1, 5)).v.tolist() == [3.0]


@pytest.mark.parametrize("point", ["markets.curation.journal-appended", "markets.curation.replace.decisions.csv"])
def test_a_kill_inside_a_decision_leaves_the_tables_readable_and_a_retry_works(tmp_path, point):
    from chatlmp_markets.nodes.curation import CurationStore

    root = tmp_path / "r"
    c = CurationStore(root)
    c.decide([{"target": "N1", "action": "place", "site": "S", "lon": -91.0, "lat": 34.0}], actor="owner")
    run_to("curation", point, root, tmp_path)
    assert set(c.decisions()) == {"N1"}  # the table is the old one: the killed step never reached it
    c.decide([{"target": "N2", "action": "place", "site": "S", "lon": -90.0, "lat": 35.0}], actor="owner")
    assert set(c.decisions()) == {"N1", "N2"}


SAVE = """
import datetime as dt, sys, time
from pathlib import Path
import pandas as pd
from chatlmp_markets.backcast import ResultStore
root, go, hour = Path(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3])
Path(f"{go}.{hour}").touch()
while not go.exists():
    time.sleep(0.002)
ResultStore(root).save("base", dt.date(2026, 1, 5), pd.DataFrame({"hour": [hour], "stamp": ["s"], "v": [float(hour)]}))
"""


def test_saves_of_different_hours_of_one_day_lose_nothing(tmp_path):
    """Processes released together, each saving one hour of the same day file, a read-modify-write widened by a delay
    between its temporary file and its rename: without the store's lock, hours are lost."""
    import datetime as dt

    from chatlmp_markets.backcast import ResultStore

    (tmp_path / "h.json").write_text(json.dumps({"dir": str(tmp_path), "delay": {"markets.replace.2026-01-05.parquet": 0.1}}))
    root, go = tmp_path / "r", tmp_path / "go"
    hours = list(range(1, 9))
    env = C.sandbox_env(CHATLMP_TEST_HOOKS=str(tmp_path / "h.json"))
    procs = [subprocess.Popen([sys.executable, "-c", SAVE, str(root), str(go), str(h)], env=env, stdin=subprocess.DEVNULL,
                              stderr=subprocess.PIPE) for h in hours]
    end = time.monotonic() + 120
    while sum(1 for _ in tmp_path.glob("go.*")) < len(procs):
        assert time.monotonic() < end and all(p.poll() is None for p in procs)
        time.sleep(0.01)
    go.touch()
    for p in procs:
        _, err = p.communicate(timeout=120)
        assert p.returncode == 0, err[-2000:]
    assert sorted(ResultStore(root).read("base", dt.date(2026, 1, 5))["hour"]) == hours

