"""PJM on the engine's agent surface, measured on what a process prints: its own ops lead with what must be read first, its
synthetic worlds say they are invented on every op, a real archive says nothing of the kind, and the guide ships in the wheel.
Nothing contacts a host."""
from __future__ import annotations

import json
import shutil
import tomllib
from pathlib import Path

import pytest
from chatlmp_markets.commands.common import READ_FIRST

from conftest import FIXTURES, ROOT
from test_agent_ops import ARCHIVE, DAY, GENERIC, check_cli, probe, run

OWN = {"pjm.contingency-graph": ["--limit", "5"], "pjm.reserves": ["--day", DAY]}
WRITERS = {"pjm.import"}  # files what you name; it reads no market data, so there is nothing to mark (tests/test_import.py)
TABLES_ONLY = {"markets.params"}  # read the tables, which an invented archive does not make invented
ENVELOPE = ("command", "schema_version")


def printed(env: dict, op: str, *args: str) -> tuple[dict, str]:
    rec = run(env, *op.split("."), *args)
    return check_cli(rec, {0}), rec["stdout"]


@pytest.fixture(scope="module")
def unmarked(env, tmp_path_factory) -> dict:
    """The same world without its mark: what a real archive looks like to the ops."""
    root = tmp_path_factory.mktemp("unmarked") / "w"
    shutil.copytree(env[ARCHIVE], root)
    (root / "SYNTHETIC").unlink()
    return {**env, ARCHIVE: str(root)}


def test_every_own_op_is_covered(env):
    ops = probe(env, "import json\nfrom chatlmp_markets import testing as kit\nprint(json.dumps(sorted(o.name for o in kit.ops_under('pjm.'))))")
    assert ops == sorted({*OWN, *WRITERS})


@pytest.mark.parametrize("op", OWN)
def test_notes_and_issues_lead_the_printed_result(op, env):
    doc, stdout = printed(env, op, *OWN[op])
    keys = [k for k in doc if k not in ENVELOPE]
    leading = [k for k in READ_FIRST if k in doc]
    assert keys[: len(leading)] == leading, keys
    assert "notes" in leading and keys[0] == "synthetic"
    last = max(stdout.index(f'"{k}"') for k in leading)
    bulky = "requirement_sets" if op == "pjm.reserves" else "edges"
    assert last < stdout.index(f'"{bulky}"'), "read before the bulky array, on the bytes"


@pytest.mark.parametrize("op", OWN)
def test_own_ops_say_the_world_is_invented(op, env):
    doc, _ = printed(env, op, *OWN[op])
    prov = doc["provenance"]
    assert prov["synthetic"] is True and prov["basis"] == "synthetic" and "backcast_world" in prov["synthetic_reason"]
    assert doc["synthetic"].startswith("SYNTHETIC:") and "Never present these numbers as real" in doc["synthetic"]
    assert prov["inferred"], "what was inferred is still named"


@pytest.mark.parametrize("op", OWN)
def test_a_real_archive_is_not_marked(op, unmarked):
    doc, _ = printed(unmarked, op, *OWN[op])
    prov = doc["provenance"]
    assert prov["synthetic"] is False and prov["basis"] == "inferred" and "synthetic_reason" not in prov
    assert "synthetic" not in doc


@pytest.mark.parametrize("op", OWN)
def test_a_new_mark_is_a_new_run(op, env, tmp_path):
    root = tmp_path / "w"
    shutil.copytree(env[ARCHIVE], root)
    (root / "SYNTHETIC").unlink()
    e = {**env, ARCHIVE: str(root)}
    before, _ = printed(e, op, *OWN[op])
    (root / "SYNTHETIC").write_text("marked later\n")
    after, _ = printed(e, op, *OWN[op])
    assert before["provenance"]["run"] != after["provenance"]["run"]
    assert after["provenance"]["synthetic_reason"] == "marked later" and after["synthetic"]


@pytest.mark.parametrize("op", sorted(GENERIC))
def test_every_generic_op_says_so_too(op, env):
    prov = check_cli(run(env, *op.split("."), *GENERIC[op]), {0})["provenance"]
    if op in TABLES_ONLY:
        assert prov["synthetic"] is False
    else:
        assert prov["synthetic"] is True and prov["basis"] == "synthetic", prov


def test_the_mark_is_read_at_the_files_folders_root(env):
    """Why `PjmData.synthetic_mark` reads the root: the shared default reads `archive()`, which this package leaves None."""
    from chatlmp_pjm.backcast.provider import PjmData

    d = PjmData(env[ARCHIVE])
    assert (Path(env[ARCHIVE]) / "SYNTHETIC").is_file() and d.archive() is None and d.synthetic_mark()


def test_the_committed_fixtures_are_marked():
    assert (FIXTURES / "pjm" / "SYNTHETIC").read_text(encoding="utf-8").startswith("invented")


def test_the_wheel_carries_the_guide():
    build = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["hatch"]["build"]["targets"]["wheel"]
    assert build["force-include"] == {"docs/guide/pjm.md": "chatlmp_pjm/docs/guide/pjm.md"}
    assert (ROOT / "docs" / "guide" / "pjm.md").is_file()


def test_the_guide_prints_from_the_cli(env):
    doc = check_cli(run(env, "markets", "guide", "--market", "pjm"), {0})
    assert doc["guide"] == (ROOT / "docs" / "guide" / "pjm.md").read_text(encoding="utf-8")
    assert doc["provenance"]["read"]["package_guide"] == "pjm.md" and doc["notes"] == []
    assert doc["market"]["synthetic"] and json.dumps(doc).index('"market"') < json.dumps(doc).index('"guide"')
