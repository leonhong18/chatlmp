"""Rung E2's inputs: a missing or unreadable input is never scored as if it were zero or present, and a stored hour is
re-cleared when what it depends on changes. On the invented fundamental world (`synthetic_fundamental`), through
`backcast.run` and the real `chatlmp markets backcast` (sandboxed: `kit.env`)."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from chatlmp_markets.backcast import MISSING_INPUT
from chatlmp_markets.backcast.stamps import source_hash

import kit
import synthetic_fundamental as Z
from chatlmp_ieso.backcast.run import run
from chatlmp_ieso.data.market_data import IesoData

D0 = Z.DAYS[0]
GEN = f"PUB_GenOutputCapability_{D0:%Y%m%d}_v24.xml"


@pytest.fixture
def world(tmp_path):
    Z.write(tmp_path / "files", tmp_path / "inputs")
    return tmp_path


def data(world: Path, tmp: Path) -> IesoData:
    return IesoData(world / "files", fundamental=world / "inputs", results=tmp / "results")


def cli(world: Path, tmp: Path, *args: str) -> dict:
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", "markets", "backcast", "--market", "ieso", "--rung", "E2",
                        *args], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=300,
                       env=kit.env(world / "files", CHATLMP_IESO_FUNDAMENTAL=str(world / "inputs"),
                                   CHATLMP_AGENT_DATA=str(tmp / "agent"), CHATLMP_DATA=str(tmp / "data")))
    assert p.returncode == 0, p.stdout[-2000:] + p.stderr[-2000:]
    return json.loads(p.stdout.strip().splitlines()[-1])


def unit_hour(raw: str, unit: str, he: int, series: str = "Output") -> tuple[int, int]:
    """(start, end) of one unit's `<series>` entry for hour `he` in a GenOutputCapability text."""
    i = raw.index(f"<GeneratorName>{unit}</GeneratorName>")
    j = raw.index(f"<{series}>\n<Hour>{he}</Hour>", i) if f"<{series}>\n<Hour>{he}</Hour>" in raw[i:] else \
        raw.index(f"<{series}><Hour>{he}</Hour>", i)
    return j, raw.index(f"</{series}>", j) + len(f"</{series}>")


# ---- a blank or missing output is never 0 MW ------------------------------------------------------------
@pytest.mark.parametrize("how", ["blank", "no value element", "no entry for the hour"])
def test_a_blank_unit_hour_is_not_modelled_and_says_so(world, tmp_path, how):
    """NUC-G1's HE3 output blank (8,000 MW read as 0 used to price HE3 at the C$2,000 cap against a published C$31,
    scored as normal with no reason), its EnergyMW element left out, or the hour's entry left out."""
    gen = world / "files" / GEN
    raw = gen.read_text(encoding="utf-8")
    a, b = unit_hour(raw, "NUC-G1", 3)
    repl = {"blank": "<Output><Hour>3</Hour><EnergyMW></EnergyMW></Output>",
            "no value element": "<Output><Hour>3</Hour></Output>", "no entry for the hour": ""}[how]
    gen.write_text(raw[:a] + repl + raw[b:], encoding="utf-8")
    if how == "no entry for the hour":  # the three series must list the same hours: drop the other two as well
        raw = gen.read_text(encoding="utf-8")
        for series in ("Capability", "AvailCapacity"):
            a, b = unit_hour(raw, "NUC-G1", 3, series)
            raw = raw[:a] + raw[b:]
        gen.write_text(raw, encoding="utf-8")
    d = data(world, tmp_path)
    assert d.hour_model().why(D0) is None
    r = run("E2", d, days=[D0])
    rows = r.reports[0].set_index("hour")
    assert rows.loc[3, "solve_status"] == MISSING_INPUT and "output:NUC-G1" in rows.loc[3, "missing"]
    assert (rows.drop(index=3)["solve_status"] == "Optimal").all()
    assert r.ok is False and any("missing input" in x and "output:NUC-G1" in x for x in r.reasons), r.reasons
    assert r.board.table[r.board.table.hour_class == "all"]["n"].max() == 23  # HE3 is out of the scores


def test_a_blank_small_unit_does_not_shift_a_price_unseen(world, tmp_path):
    """BIO-G1's 50 MW blank at HE12 used to move the modelled price to another plausible value with no sign."""
    gen = world / "files" / GEN
    raw = gen.read_text(encoding="utf-8")
    a, b = unit_hour(raw, "BIO-G1", 12)
    gen.write_text(raw[:a] + "<Output><Hour>12</Hour><EnergyMW></EnergyMW></Output>" + raw[b:], encoding="utf-8")
    rows = run("E2", data(world, tmp_path), days=[D0]).reports[0].set_index("hour")
    assert rows.loc[12, "solve_status"] == MISSING_INPUT and rows.loc[12, "missing"].startswith("output:BIO-G1")


def test_a_fuel_with_no_generator_listed_is_missing_every_hour(world, tmp_path):
    gen = world / "files" / GEN
    raw = gen.read_text(encoding="utf-8")
    i = raw.index("<Generator>\n<GeneratorName>HYD-G1") if "<Generator>\n<GeneratorName>HYD-G1" in raw else \
        raw.index("<Generator><GeneratorName>HYD-G1")
    j = raw.index("</Generator>", i) + len("</Generator>")
    gen.write_text(raw[:i] + raw[j:], encoding="utf-8")
    r = run("E2", data(world, tmp_path), days=[D0])
    rows = r.reports[0]
    assert (rows["solve_status"] == MISSING_INPUT).all() and rows["missing"].str.contains("output:HYDRO").all()
    assert r.ok is False


def test_the_op_says_which_hours_lacked_an_input(world, tmp_path):
    gen = world / "files" / GEN
    raw = gen.read_text(encoding="utf-8")
    a, b = unit_hour(raw, "NUC-G1", 3)
    gen.write_text(raw[:a] + "<Output><Hour>3</Hour><EnergyMW></EnergyMW></Output>" + raw[b:], encoding="utf-8")
    out = cli(world, tmp_path, "--start", D0.isoformat(), "--days", "1")
    assert out["ok"] is False
    assert any("missing input" in x and "output:NUC-G1" in x for x in out["reasons"]), out["reasons"]
    row = next(s for s in out["scores"] if s["metric"] == "lambda:ONT" and s["hour_class"] == "all")
    assert row["n"] == 23


# ---- Total Energy already holds exports ------------------------------------------------------------------
def test_the_model_clears_internal_supply_and_imports_against_total_energy_less_virtual_supply(world, tmp_path):
    """Hand-worked HE7 of day 1 (gas C$4/MMBtu): Total Energy 15,500 MW less 150 MW of virtual supply is 15,350 MW; the
    fixed 12,250 MW and CC1's 3,000 MW leave 100 MW for CC2 at 8.0 x 4 + 4 = C$36/MWh. Clearing against Total Energy
    with export bids on top (the old basis) needs 150 MW more plus the exports and prices elsewhere."""
    rows = run("E2", data(world, tmp_path), days=[D0]).reports[0].set_index("hour")
    assert rows.loc[7, "price"] == pytest.approx(36.0, abs=1e-6) and rows.loc[7, "marginal"] == "CC2"
    assert rows.loc[18, "price"] == pytest.approx(49.0, abs=0.02) and rows.loc[18, "marginal"] == "NYSI:import"
    assert not any(k.startswith("NYSI:export") for k in "|".join(rows["inferred_keys"]).split("|"))


def test_no_virtual_transactions_file_is_a_missing_input_never_zero(world, tmp_path):
    (world / "files" / f"PUB_DAVirtualTransactions_{D0:%Y%m%d}.xml").unlink()
    rows = run("E2", data(world, tmp_path), days=[D0]).reports[0]
    assert (rows["solve_status"] == MISSING_INPUT).all()
    assert rows["missing"].str.contains("virtual supply: no DAVirtualTransactions file").all()


# ---- a tie's zone must be a published one ---------------------------------------------------------------
def test_a_tie_zone_the_limits_file_never_names_refuses_the_day(world, tmp_path):
    ties = world / "inputs" / "ties.csv"
    ties.write_text(ties.read_text(encoding="utf-8").replace("NYSI,", "NY,"), encoding="utf-8")
    d = data(world, tmp_path)
    why = d.hour_model().why(D0)
    assert why is not None and "'NY'" in why and "DAIntertieSchedLimits2" in why
    r = run("E2", d, days=[D0])
    assert not r.days and r.ok is False


# ---- the realised basis is said where the inputs are listed -----------------------------------------------
def test_e2_says_its_output_is_realised_real_time(world, tmp_path):
    d = data(world, tmp_path)
    assert any("realised real-time" in x for x in d.hour_model().inferred_inputs)
    out = cli(world, tmp_path, "--start", D0.isoformat(), "--days", "1")
    assert any("realised real-time" in x for x in out["provenance"]["inferred"])
    assert any("realised real-time values" in x for x in out["market_notes"]), out["market_notes"]


# ---- the stamp follows the code and the tables -------------------------------------------------------------
def test_engine_sources_cover_the_modules_e2_reaches_and_the_parameter_tables(world, tmp_path):
    names = set(data(world, tmp_path).hour_model().engine_sources())
    for must in ("chatlmp_ieso/backcast/e2.py", "chatlmp_ieso/backcast/inputs.py", "chatlmp_ieso/data/system.py",
                 "chatlmp_ieso/data/market_data.py", "chatlmp_ieso/rules/caps.py", "chatlmp_ieso/params/caps.csv",
                 "chatlmp_ieso/params/timeline.csv", "chatlmp_markets/backcast/fundamental.py"):
        assert must in names, must


def test_a_parameter_correction_changes_the_stamp(world, tmp_path, monkeypatch):
    """The stamp hashes the content of the folder `IesoData.params_dir` names, beside the package's own tables (a
    checkout or a copy elsewhere, here a copied folder): editing a table there changes it. In the installed layout that
    folder is the package's `params/`, hashed through `package_data` (the name test above holds its files)."""
    from chatlmp_ieso import PARAMS

    params = tmp_path / "params"
    shutil.copytree(PARAMS, params)
    monkeypatch.setattr(IesoData, "params_dir", lambda self: params)
    model = data(world, tmp_path).hour_model()
    before = source_hash(model.engine_sources())
    caps = params / "caps.csv"
    caps.write_text(caps.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    assert source_hash(model.engine_sources()) != before


def test_a_reissued_totals_file_changes_the_day_inputs_key(world, tmp_path):
    d = data(world, tmp_path)
    before = d.hour_model().inputs_key("fundamental", D0)
    p = world / "files" / f"PUB_DATotals_{D0:%Y%m%d}.xml"
    p.write_text(p.read_text(encoding="utf-8").replace("<EnergyMW>15500</EnergyMW>", "<EnergyMW>15600</EnergyMW>", 1),
                 encoding="utf-8")
    import time
    time.sleep(1.1)  # past the folder's rescan interval
    assert data(world, tmp_path).hour_model().inputs_key("fundamental", D0) != before
