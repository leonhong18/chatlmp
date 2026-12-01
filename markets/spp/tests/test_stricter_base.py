"""What `chatlmp_markets`' stricter checks ask of this package (its `docs/interfaces.md`, "Changes"): a constraint table
with one row per constraint-interval, hubs that fail E0 when they cannot be recomputed instead of passing unchecked, the
offer-disclosure lag and E2's inferred inputs stated to the generic ops, and one reading of `--source`."""
from __future__ import annotations

import json
import subprocess
import sys
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from conftest import PLUGINS, SANDBOX, sandbox_env

sys.path.insert(0, str(Path(__file__).parent / "hardening"))
import world  # noqa: E402

DAY = date(2026, 11, 9)


@pytest.fixture(scope="module")
def arch() -> Path:
    return world.build(SANDBOX / "stricter-world")


def probe(code: str, archive: Path) -> dict:
    env = sandbox_env(CHATLMP_PLUGINS=PLUGINS, CHATLMP_SPP_FILES=str(archive))
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=180,
                       stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stderr[-3000:]
    return json.loads(p.stdout.strip().splitlines()[-1])


def cli(archive: Path, tmp: Path, *args: str) -> tuple[int, dict]:
    env = sandbox_env(CHATLMP_PLUGINS=PLUGINS, CHATLMP_SPP_FILES=str(archive), CHATLMP_DATA=str(tmp / "data"))
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *args], capture_output=True, text=True, env=env,
                       timeout=180, stdin=subprocess.DEVNULL)
    assert "Traceback" not in p.stderr, p.stderr[-2000:]
    return p.returncode, json.loads(p.stdout.strip().splitlines()[-1])


# ---- one row per constraint-interval --------------------------------------------------------------------------------
def _row(**over):
    from chatlmp_spp.data.constraints import ConstraintRecord

    base = dict(interval_end=datetime(2026, 11, 9, 7, tzinfo=timezone.utc), market="da", name="FG1", type="MA", nerc_id="1",
                state="BINDING", shadow_price=10.0, monitored="M1", contingent="C1", contingency="CTG1")
    return ConstraintRecord(**{**base, **over})


@pytest.mark.parametrize("field,other", [("monitored", "M2"), ("contingent", "C2"), ("contingency", "CTG2")])
def test_rows_the_adapter_calls_distinct_get_distinct_keys(field, other):
    """The base refuses a day whose table repeats a constraint-interval, so the key must separate every row the adapter does
    not call a duplicate (`data.constraints`)."""
    from chatlmp_spp.backcast.data import constraint_key

    assert constraint_key(_row()) != constraint_key(_row(**{field: other}))


def test_the_key_still_starts_with_the_constraint_name():
    from chatlmp_spp.backcast.data import constraint_key

    assert constraint_key(_row()).split("|")[0] == "FG1"
    assert constraint_key(_row(monitored="", contingent="", contingency="")) == "FG1"


# ---- hubs that cannot be recomputed ---------------------------------------------------------------------------------
HUBS = r"""
import json
from datetime import date
from chatlmp_markets.backcast import check_e0, e0_spec
from chatlmp_spp.backcast.data import SppData
from chatlmp_spp.market import on
day, d = date(2026, 11, 9), SppData()
m, aggs = on(day), d.aggregates(day)
rep = check_e0(m, e0_spec(m), d.prices(day).frame, aggregates=aggs)
print(json.dumps({"ok": bool(rep.ok), "reasons": list(rep.reasons), "ids": [a.id for a in aggs],
                  "sizes": {a.id: len(a.members) for a in aggs}}))
"""


def test_the_hubs_recompute_on_a_whole_archive(arch):
    got = probe(HUBS, arch)
    assert got["ok"] and got["ids"] == ["SPPNORTH_HUB", "SPPSOUTH_HUB", "SWPW_HUB"] and all(got["sizes"].values())


def test_no_hub_file_means_no_hub_is_recomputed(arch, tmp_path):
    """The package names no hub: the hubs are those of your `Hub_Definitions.csv`. Without it nothing is recomputed and
    nothing claims it was. Hubs are reported, not bars (`backcast/ladder.py`), so E0 does not fail on them."""
    import shutil

    copy = shutil.copytree(arch, tmp_path / "arch", copy_function=shutil.copy2)
    for p in copy.rglob("Hub_Definitions*.csv"):
        p.unlink()
    got = probe(HUBS, copy)
    assert got["ids"] == [] and got["sizes"] == {}


# ---- what the generic ops are told ----------------------------------------------------------------------------------
def test_the_guide_states_the_offer_lag(arch, tmp_path):
    code, doc = cli(arch, tmp_path, "markets", "guide", "--market", "spp")
    assert code == 0, doc
    want = next(v for k, v in _walk(doc) if k == "offer_disclosure")
    assert "90" in want["lag"] and want["masked"] is True


def _walk(doc):
    if isinstance(doc, dict):
        for k, v in doc.items():
            yield k, v
            yield from _walk(v)
    elif isinstance(doc, list):
        for v in doc:
            yield from _walk(v)


def test_e2_says_what_it_inferred(arch, tmp_path):
    code, doc = cli(arch, tmp_path, "markets", "backcast", "--market", "spp", "--rung", "E2", "--days", "1", "--wait-s", "300")
    assert code == 0, str(doc)[:800]
    inferred = " ".join(doc["provenance"]["inferred"]).lower()
    assert "does not say" not in inferred
    for needle in ("commitment", "limits", "fleet"):
        assert needle in inferred, inferred
    assert doc["provenance"]["basis"] != "published"


# ---- --source ---------------------------------------------------------------------------------------------------------
def test_the_generic_source_flag_reads_a_listed_source_and_refuses_another(arch, tmp_path):
    """Each source is read with its own process's constraints (`SppData.constraints(day, price_source)`)."""
    code, doc = cli(arch, tmp_path, "markets", "decompose", "--market", "spp", "--day", DAY.isoformat(), "--source",
                    "da_lmp_by_location", "--limit", "1")
    assert code == 0 and doc["source"] == "da_lmp_by_location", str(doc)[:500]
    code, doc = cli(arch, tmp_path, "markets", "decompose", "--market", "spp", "--day", DAY.isoformat(), "--source",
                    "rtbm_lmp_by_bus")
    assert code == 0 and doc["source"] == "rtbm_lmp_by_bus", str(doc)[:500]
    code, doc = cli(arch, tmp_path, "markets", "decompose", "--market", "spp", "--day", DAY.isoformat(), "--source", "nope")
    assert code == 2 and "rtbm_lmp_by_bus" in json.dumps(doc), str(doc)[:500]


def test_the_default_needs_no_source_flag(arch, tmp_path):
    code, doc = cli(arch, tmp_path, "markets", "decompose", "--market", "spp", "--day", DAY.isoformat(), "--limit", "1")
    assert code == 0 and doc["source"] == "da_lmp_by_location", str(doc)[:500]
