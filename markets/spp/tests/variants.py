"""Copies of the synthetic world (`tests/fixtures/spp_world.py`, marked SYNTHETIC) with one thing changed, for the
regression tests (`test_verdicts.py`, `test_e2_inputs.py`, `test_filing.py`): each changes one
file the way a damaged download, a blank cell or a corrected file would, and runs this package's own surface on it."""
from __future__ import annotations

import csv
import io
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent / "fixtures"))
import spp_world as W  # noqa: E402

from conftest import PLUGINS, SANDBOX, sandbox_env  # noqa: E402

CLI = Path(sys.executable).with_name("chatlmp")
DAY = W.DAYS[0]
FX = Path(__file__).parent / "fixtures" / "spp"
HE12 = W.ends(DAY, 3600)[11]  # the end of hour ending 12 CPT, as the files write it (GMT)


@pytest.fixture(scope="module")
def world() -> W.World:
    return W.build(SANDBOX / "variants-world")


def variant(world: W.World, tmp_path: Path, edit=None) -> Path:
    """A copy of the world under `tmp_path`, changed by `edit(root)`."""
    root = tmp_path / "w"
    shutil.copytree(world.root, root)
    if edit:
        edit(root)
    return root


def rewrite(path: Path, change) -> int:
    """Rewrite a world CSV: `change(header, row)` returns the row (edited), or None to drop it. The rows changed."""
    with path.open(newline="") as f:
        rows = list(csv.reader(f))
    out, n = [rows[0]], 0
    for row in rows[1:]:
        new = change(rows[0], list(row))
        n += new != row
        if new is not None:
            out.append(new)
    buf = io.StringIO()
    csv.writer(buf, lineterminator="\r\n").writerows(out)
    path.write_text(buf.getvalue())
    return n


def day_file(root: Path, pattern: str) -> Path:
    """The world's file of `DAY` whose name is `pattern` with `{d}` the day as YYYYMMDD."""
    return next(root.rglob(pattern.format(d=DAY.strftime("%Y%m%d"))))


def blank_at_he12(column: str, baa: str = "SPP"):
    """An edit that blanks one cell of the day's market-clearing file: `column` in hour 12 of balancing area `baa`."""
    def edit(root: Path):
        def change(h, r):
            if r[h.index("GMTIntervalEnd")] == W.us(HE12) and r[h.index("BAA")] == baa:
                r[h.index(column)] = ""
            return r
        assert rewrite(day_file(root, "DA-MC-{d}0100.csv"), change) == 1
    return edit


def cli_env(root: Path, tmp_path: Path) -> dict:
    return sandbox_env(CHATLMP_PLUGINS=PLUGINS, CHATLMP_SPP_FILES=str(root), CHATLMP_DATA=str(tmp_path / "data"))


def op(env, *args, code: int = 0, timeout: float = 300) -> dict:
    """One `chatlmp` command as an agent runs it: its result (a job's result when it ran as one)."""
    p = subprocess.run([str(CLI), *args], env=env, capture_output=True, text=True, timeout=timeout,
                       stdin=subprocess.DEVNULL)
    assert p.returncode == code, p.stdout[:2000] + p.stderr[-2000:]
    d = json.loads(p.stdout)
    return d.get("result", d)
