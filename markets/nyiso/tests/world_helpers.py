"""What the regression tests share (`test_filing.py`, `test_verdicts.py`, `test_e2_inputs.py` and others): the synthetic
world with its proxy buses, a copy of it to damage, the CLI and the scorer's command.

Each of those tests reproduces a defect the way a user or agent meets it where that is feasible (`backcast.run`'s
command, the `nyiso.*` and `markets.*` ops through the CLI, `chatlmp nyiso import`). Nothing here reads market data or
opens a network connection.
"""
from __future__ import annotations

import datetime as dt
import io
import json
import shutil
import subprocess
import sys
from contextlib import redirect_stdout
from pathlib import Path

import pytest
from conftest import PLUGINS, sandbox_env

from chatlmp_nyiso.backcast import run as R
from fixtures import agent_world as A
from fixtures import backcast_world as W

D0, D1 = W.DAYS


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    return A.build(tmp_path_factory.mktemp("nyiso-world"))


@pytest.fixture
def results(tmp_path, monkeypatch):
    """E2's results store inside the test's own folder."""
    monkeypatch.setenv("CHATLMP_DATA", str(tmp_path / "data"))
    return tmp_path / "data"


def copy(world, tmp_path, name="root") -> Path:
    root = tmp_path / name
    shutil.copytree(world.root, root)
    return root


def the_file(root: Path, product: str, day: dt.date) -> Path:
    return next(p for p in sorted((root / product / day.isoformat()).iterdir()) if p.is_file())


def env_for(tmp_path, root) -> dict:
    return sandbox_env(CHATLMP_PLUGINS=PLUGINS, CHATLMP_NYISO_ARCHIVE=str(root), CHATLMP_DATA=str(tmp_path / "data"),
                       CHATLMP_AGENT_DATA=str(tmp_path / "agent"))


def op(env: dict, *args: str) -> tuple[int, dict]:
    """`chatlmp <args>` in a sandboxed process: its exit code and its one JSON document."""
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *args], capture_output=True, text=True, env=env,
                       timeout=600, stdin=subprocess.DEVNULL)
    lines = [x for x in p.stdout.splitlines() if x.strip()]
    assert len(lines) == 1, (args, p.stdout[-2000:], p.stderr[-2000:])
    assert "Traceback" not in p.stderr, p.stderr[-2000:]
    return p.returncode, json.loads(lines[0])


def scorer(*argv: str) -> tuple[int, dict]:
    """`python -m chatlmp_nyiso.backcast.run ...` in this process: its exit code and its JSON."""
    buf = io.StringIO()
    with redirect_stdout(buf):
        code = R.main(list(argv))
    return code, json.loads(buf.getvalue())


def rewrite(path: Path, edit) -> None:
    """Rewrite a CSV's data lines through `edit(lines) -> lines`, keeping its header line."""
    lines = path.read_text().splitlines(keepends=True)
    path.write_text("".join(lines[:1] + edit(lines[1:])))


def repost(root: Path, product: str, day: dt.date, edit) -> Path:
    """NYISO posts a corrected file under the same name (`edit` changes its data lines); `chatlmp nyiso import` keeps it
    beside the first one, as `<stem>__<sha12>.<ext>`. Returns the original."""
    from chatlmp_nyiso.files import import_files

    downloads = root.parent / f"downloads-{product}"
    downloads.mkdir()
    old = the_file(root, product, day)
    new = downloads / old.name
    shutil.copyfile(old, new)
    rewrite(new, edit)
    rows = import_files([downloads], root)
    assert [(r.file.rsplit("/", 1)[-1], r.status) for r in rows] == [(old.name, "versioned")], rows
    return old


def ept(day: dt.date, hour: int) -> dt.datetime:
    """`hour`:00 Eastern wall clock on `day`, in UTC."""
    from chatlmp_markets import timeline as tl

    return tl.to_utc(dt.datetime(day.year, day.month, day.day, hour), "EPT")
