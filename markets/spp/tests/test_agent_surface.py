"""SPP's side of the engine's agent surface (`chatlmp-markets` tests/test_agent_surface.py), measured on what real CLI processes
print on the synthetic world: its own ops lead with what must be read first, its fixture worlds say they are invented through
the engine's mark and nowhere else, and its guide is within reach, in a checkout and in a wheel. Nothing contacts a host."""
from __future__ import annotations

import json
import shutil
import tomllib
from pathlib import Path

import pytest

from chatlmp_markets.commands.common import READ_FIRST
from chatlmp_markets.data import SYNTHETIC_FILE
from hardening import world
from test_spp_ops import cli, doc, env, probe

ROOT = Path(__file__).resolve().parents[1]
GUIDE = ROOT / "docs" / "guide" / "spp.md"
PRICE_DAY, EXTRA_DAY = "2026-11-09", "2026-11-07"  # the world's prices, and its curve and DC-tie files (hardening/world.py)
OWN_OPS = {
    "spp.areas": ["--day", PRICE_DAY],
    "spp.dc-ties": ["--day", EXTRA_DAY],
    "spp.curves": ["--day", EXTRA_DAY],
}
WRITE_OPS = {"spp.import"}  # copies your files in and reads no market data: tests/test_import.py holds it
READS_THE_ARCHIVE = {
    **OWN_OPS,
    "markets.decompose": ["--market", "spp", "--day", PRICE_DAY, "--limit", "5"],
    "markets.constraints": ["--market", "spp", "--day", PRICE_DAY],
}
TABLES_ONLY = {
    "spp.areas": ["--day", EXTRA_DAY],  # no price file that day: only the tables are read
    "spp.dc-ties": ["--catalogue"],
    "markets.params": ["--market", "spp", "--at", EXTRA_DAY],
}


@pytest.fixture(scope="module")
def marked(tmp_path_factory) -> Path:
    return world.build(tmp_path_factory.mktemp("surface-marked") / "archive")


@pytest.fixture(scope="module")
def unmarked(tmp_path_factory, marked) -> Path:
    root = tmp_path_factory.mktemp("surface-unmarked") / "archive"
    shutil.copytree(marked, root)
    (root / SYNTHETIC_FILE).unlink()
    return root


def run(archive: Path, op: str, args: list[str], data: Path) -> tuple[dict, str]:
    rec = cli({**env(archive), "CHATLMP_DATA": str(data)}, *op.split("."), *args)
    return doc(rec), rec["stdout"]


@pytest.fixture(scope="module")
def data_dir(tmp_path_factory) -> Path:
    return tmp_path_factory.mktemp("surface-data")


# ---- what must be read first, measured on the bytes printed ---------------------------------------------------------
def test_the_table_covers_every_op_of_this_package(marked):
    ops = probe(env(marked), r"""
import json
from chatlmp.agent.ops import registry
print(json.dumps(sorted(n for n in registry() if n.startswith("spp."))))
""")
    assert sorted([*OWN_OPS, *WRITE_OPS]) == ops


@pytest.mark.parametrize("op", sorted(OWN_OPS))
def test_notes_lead_the_result(op, unmarked, data_dir):
    result, _ = run(unmarked, op, OWN_OPS[op], data_dir)
    keys = list(result)
    lead = [k for k in READ_FIRST if k in result]
    assert "notes" in lead, (op, keys)
    assert keys[:2] == ["command", "schema_version"] and keys[2:2 + len(lead)] == lead, (op, keys)


@pytest.mark.parametrize("op", sorted(OWN_OPS))
def test_nothing_bulky_comes_before_what_must_be_read(op, unmarked, data_dir):
    """A `head -c` that keeps the start keeps every must-read field and no array of rows."""
    result, text = run(unmarked, op, OWN_OPS[op], data_dir)
    arrays = [k for k, v in result.items() if k not in ("market_notes", "provenance") and isinstance(v, (list, dict)) and v
              and (isinstance(v, dict) or isinstance(v[0], dict))]
    assert arrays, op
    first_array = min(text.index(f'"{k}": ') for k in arrays)
    for k in READ_FIRST:
        if k in result:
            assert text.index(f'"{k}": ') < first_array, (op, k)


# ---- invented data ---------------------------------------------------------------------------------------------------
def test_the_fixtures_carry_the_engines_mark(marked):
    assert (marked / SYNTHETIC_FILE).read_text().strip()
    assert (Path(__file__).parent / "fixtures" / "spp" / SYNTHETIC_FILE).read_text().strip()


@pytest.mark.parametrize("op", sorted(READS_THE_ARCHIVE))
def test_a_read_of_the_fixture_world_says_it_is_invented(op, marked, data_dir):
    result, _ = run(marked, op, READS_THE_ARCHIVE[op], data_dir)
    assert list(result)[2] == "synthetic" and "invented" in result["synthetic"], (op, list(result)[:6])
    prov = result["provenance"]
    assert prov["synthetic"] is True and "invented" in prov["synthetic_reason"] and prov["basis"] == "synthetic", (op, prov)


@pytest.mark.parametrize("op", sorted(TABLES_ONLY))
def test_real_tables_stay_unmarked_beside_a_marked_archive(op, marked, data_dir):
    result, _ = run(marked, op, TABLES_ONLY[op], data_dir)
    assert "synthetic" not in result and result["provenance"]["synthetic"] is False, op
    assert result["provenance"]["basis"] != "synthetic", op


@pytest.mark.parametrize("op", sorted(OWN_OPS))
def test_an_unmarked_archive_says_nothing_and_keeps_what_was_inferred(op, unmarked, data_dir):
    result, _ = run(unmarked, op, OWN_OPS[op], data_dir)
    prov = result["provenance"]
    assert "synthetic" not in result and prov["synthetic"] is False, op
    assert prov["basis"] == ("inferred" if prov["inferred"] else "published"), (op, prov)


@pytest.mark.parametrize("op", sorted(OWN_OPS))
def test_a_new_mark_is_a_new_run(op, marked, unmarked, tmp_path):
    a, _ = run(marked, op, OWN_OPS[op], tmp_path / "a")
    b, _ = run(unmarked, op, OWN_OPS[op], tmp_path / "b")
    assert a["provenance"]["run"] != b["provenance"]["run"], op


def test_no_package_statement_does_the_marks_job():
    from chatlmp_spp.commands import facts

    assert "fixtures" not in facts.FACT
    assert not any("SYN" in s for s in facts.statements())


# ---- the guide ---------------------------------------------------------------------------------------------------------
def test_a_wheel_ships_the_guide():
    conf = tomllib.loads((ROOT / "pyproject.toml").read_text())
    assert conf["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"] == {
        "docs/guide/spp.md": "chatlmp_spp/docs/guide/spp.md"}


def test_the_guide_prints_from_a_checkout(unmarked, data_dir):
    result, _ = run(unmarked, "markets.guide", ["--market", "spp"], data_dir)
    assert result["guide"] == GUIDE.read_text(encoding="utf-8")
    assert result["provenance"]["read"]["package_guide"] == "spp.md"
    assert json.dumps(result).count("ships no guide") == 0
