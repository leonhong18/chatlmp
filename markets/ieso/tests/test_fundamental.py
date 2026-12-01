"""Rung E2, the fundamental reference-price mode: a literal supply stack whose answer is worked out without the engine.

The scored price and the marginal piece come from the stack written in `synthetic_fundamental` (`solve` bisects it on its
own), so E2 is held to a known answer through the shared harness, `backcast.run` and the real `chatlmp markets backcast`.
It is still a model and never a re-clear: offers are never public, so every model input is labelled inferred, and the
chosen C$5 to C$15 median target is reported, never enforced, until it is measured on real days.
"""
from __future__ import annotations

import json
import random
import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest
from chatlmp_markets import testing as shared

import synthetic_fundamental as Z
from chatlmp_ieso import market
from chatlmp_ieso.backcast import e2, inputs as I, ladder
from chatlmp_ieso.backcast.run import run
from chatlmp_ieso.data.market_data import IesoData
from conftest import sandbox_env

PLUGINS = "chatlmp_markets.plugin,chatlmp_ieso.plugin"
DAYS = list(Z.DAYS)
D0 = DAYS[0]

# Day 1 by hand (gas $4/MMBtu, neighbour $45, hurdle $3, $0.01/MW, 12,250 MW fixed): CC1 $31 (3,000 MW), CC2 $36
# (1,800 MW), PK $50 (1,200 MW), imports from $48 rising $0.01/MW to 1,000 MW. The need is Total Energy less the 150 MW of
# virtual supply (IESO's Total Energy already holds exports, so none are modelled on top).
WORKED = {1: (-100.0, None),          # need 11,350 MW against 12,250 MW fixed: 900 MW long, the floor
          5: (-100.0, None),          # need 10,750 MW: the floor
          6: (31.0, "CC1"),           # need 13,850: CC1 runs 1,600 of its 3,000 MW
          7: (36.0, "CC2"),           # need 15,350: CC1 full at 15,250, CC2 runs 100 MW
          11: (36.0, "CC2"),          # need 16,350: CC2 runs 1,100 MW
          13: (36.0, "CC2"),          # need 16,850: CC2 runs 1,600 MW
          18: (49.0, "NYSI:import"),  # need 17,150: CC2 full at 17,050, 100 MW from the tie at 48 + 0.01 x 100
          21: (2000.0, None)}         # need 19,350: 2,300 MW beyond the CCs, against PK 1,200 + tie 1,000: the cap


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    root = tmp_path_factory.mktemp("fundamental")
    Z.write(root / "files", root / "inputs")
    return root


@pytest.fixture
def data(world, tmp_path):
    return IesoData(world / "files", fundamental=world / "inputs", results=tmp_path / "results")


def test_the_model_recovers_the_known_stack_every_hour(data):
    r = run("E2", data)
    assert r.days == DAYS and not r.without
    rows = r.reports[0]
    assert (rows["solve_status"] == "Optimal").all() and len(rows) == 72
    for row in rows.to_dict("records"):
        day = next(d for d in DAYS if d.isoformat() == str(row["day"])[:10])
        assert row["price"] == pytest.approx(Z.solve(day, int(row["hour"])), abs=0.02), (day, row["hour"])
    assert r.report_only["lambda:ONT"] <= 0.02


@pytest.mark.parametrize("hour,price,marginal", [(h, *v) for h, v in sorted(WORKED.items())])
def test_a_hand_worked_hour(data, hour, price, marginal):
    row = run("E2", data, days=[D0]).reports[0].set_index("hour").loc[hour]
    assert row["price"] == pytest.approx(price, abs=0.02)
    # no marginal unit: None, or the missing value of pandas 3's string dtype (NaN)
    assert row["marginal"] == marginal or (marginal is None and (row["marginal"] is None or pd.isna(row["marginal"])))
    assert row["published_pref"] == pytest.approx(price, abs=0.02)


def test_a_wrong_heat_rate_misses_by_exactly_what_it_changes(world, tmp_path):
    """The scoreboard measures the model: CC2 assumed 1 MMBtu/MWh higher misses by the day's gas price where it is marginal."""
    (tmp_path / "inputs").mkdir()
    for p in (world / "inputs").iterdir():
        (tmp_path / "inputs" / p.name).write_bytes(p.read_bytes())
    wrong = (tmp_path / "inputs" / "stack.csv")
    wrong.write_text(wrong.read_text(encoding="utf-8").replace("CC2,GAS,0.3,8.0,", "CC2,GAS,0.3,9.0,"), encoding="utf-8")
    d = IesoData(world / "files", fundamental=tmp_path / "inputs", results=tmp_path / "results")
    r = run("E2", d, days=[D0])
    by_hour = r.reports[0].set_index("hour")
    assert by_hour.loc[7, "price"] - by_hour.loc[7, "published_pref"] == pytest.approx(Z.GAS[D0], abs=0.02)
    assert by_hour.loc[7, "marginal"] == "CC2"
    want = sorted(abs(round(Z.solve(D0, h, {"CC2": 9.0}), 2) - round(Z.solve(D0, h), 2)) for h in Z.ENERGY if h != 21)
    assert r.report_only["lambda:ONT"] == pytest.approx(want[len(want) // 2], abs=0.05)


def test_every_model_input_is_labelled_inferred(data):
    row = run("E2", data, days=[D0]).reports[0].set_index("hour").loc[6]
    keys = set(row["inferred_keys"].split("|"))
    for tid in ("CC1", "CC2", "PK"):
        assert {f"{tid}.heat_rate", f"{tid}.vom", f"{tid}.availability"} <= keys
        assert f"{tid}.capacity" not in keys and f"{tid}.fuel_price" not in keys  # both published in this world
    assert {"NYSI:import.hurdle", "NYSI:import.slope", "NYSI:import.neighbour_price"} <= keys
    assert not any(k.startswith("NYSI:export") for k in keys)  # exports are inside Total Energy: not modelled again
    assert not {"nuclear.output", "hydro.output", "wind.output", "demand.mw", "NYSI:import.limit"} & keys  # all published


def test_a_published_limit_is_published_and_an_unbounded_one_is_assumed(data):
    rows = run("E2", data, days=[D0]).reports[0].set_index("hour")
    assert "NYSI:import.limit" in rows.loc[Z.UNBOUNDED_HOUR, "inferred_keys"]
    assert "NYSI:import.limit" not in rows.loc[6, "inferred_keys"]


def test_a_fuel_price_with_no_published_source_is_inferred(world, tmp_path):
    (tmp_path / "inputs").mkdir()
    for p in (world / "inputs").iterdir():
        (tmp_path / "inputs" / p.name).write_bytes(p.read_bytes())
    (tmp_path / "inputs" / "fuel_prices.csv").write_text(Z.fuel_csv("inferred"), encoding="utf-8")
    d = IesoData(world / "files", fundamental=tmp_path / "inputs", results=tmp_path / "results")
    rows = run("E2", d, days=[D0]).reports[0].set_index("hour")
    assert "CC1.fuel_price" in rows.loc[6, "inferred_keys"]


def test_the_model_declares_what_it_infers(data):
    named = data.hour_model().inferred_inputs
    assert any("never a re-clear" in x for x in named) and any("intertie supply" in x for x in named)
    assert all(f"{t}.heat_rate" in " ".join(named) for t in ("CC1", "CC2", "PK")) and "NYSI.hurdle" in named


def test_a_day_missing_an_input_says_so_and_never_scores(world, tmp_path):
    """A missing input is a day without data, named, not a day of missing hours."""
    (tmp_path / "inputs").mkdir()
    for p in (world / "inputs").iterdir():
        (tmp_path / "inputs" / p.name).write_bytes(p.read_bytes())
    fuel = (tmp_path / "inputs" / "fuel_prices.csv")
    fuel.write_text("".join(ln for ln in fuel.read_text(encoding="utf-8").splitlines(True) if not ln.startswith(str(D0))), encoding="utf-8")
    d = IesoData(world / "files", fundamental=tmp_path / "inputs", results=tmp_path / "results")
    r = run("E2", d)
    assert r.days == DAYS[1:] and list(r.without) == [D0] and "fuel_prices.csv" in r.without[D0] and "GAS" in r.without[D0]


def test_a_day_with_a_generator_fuel_the_stack_does_not_place_is_not_scored(world, tmp_path):
    root = tmp_path / "files"
    root.mkdir()
    for p in (world / "files").iterdir():
        root.joinpath(p.name).write_bytes(p.read_bytes())
    gen = root / f"PUB_GenOutputCapability_{D0:%Y%m%d}_v24.xml"
    gen.write_text(gen.read_text(encoding="utf-8").replace("<FuelType>BIOFUEL</FuelType>", "<FuelType>OIL</FuelType>"), encoding="utf-8")
    d = IesoData(root, fundamental=world / "inputs", results=tmp_path / "results")
    assert "OIL" in d.hour_model().why(D0)


@pytest.mark.parametrize("name", I.REQUIRED)
def test_a_missing_input_file_refuses_with_the_reason(world, tmp_path, name):
    from chatlmp_ieso.backcast.e2 import RungRefused

    (tmp_path / "inputs").mkdir()
    for p in (world / "inputs").iterdir():
        if p.name != name:
            (tmp_path / "inputs" / p.name).write_bytes(p.read_bytes())
    d = IesoData(world / "files", fundamental=tmp_path / "inputs", results=tmp_path / "results")
    with pytest.raises(RungRefused, match="never publishes") as e:
        run("E2", d)
    assert name in str(e.value)


def test_no_folder_refuses_and_says_offers_are_never_public(world, tmp_path):
    from chatlmp_ieso.backcast.e2 import RungRefused

    with pytest.raises(RungRefused) as e:
        run("E2", IesoData(world / "files", results=tmp_path / "results"))
    assert "never publishes offers" in str(e.value) and I.ENV in str(e.value) and "never a re-clear" in str(e.value)


@pytest.mark.parametrize("rung", ["E3", "E4"])
def test_a_re_clear_is_refused(data, rung):
    from chatlmp_ieso.backcast.e2 import RungRefused

    with pytest.raises(RungRefused, match="never publishes"):
        run(rung, data)


def test_output_prices_make_a_published_output_an_offer(world, tmp_path):
    (tmp_path / "inputs").mkdir()
    for p in (world / "inputs").iterdir():
        (tmp_path / "inputs" / p.name).write_bytes(p.read_bytes())
    (tmp_path / "inputs" / "output_prices.csv").write_text("kind,price,source\nHYDRO,20.0,assumed opportunity value\n", encoding="utf-8")
    d = IesoData(world / "files", fundamental=tmp_path / "inputs", results=tmp_path / "results")
    keys = run("E2", d, days=[D0]).reports[0].set_index("hour").loc[6, "inferred_keys"]
    assert "hydro.price" in keys and "HYDRO.price" in d.hour_model().inferred_inputs


# ---- what the inputs will not take -----------------------------------------------------------------------------------
@pytest.mark.parametrize("parse,name,text", [
    (I.parse_stack, "stack.csv", Z.STACK_CSV), (I.parse_ties, "ties.csv", Z.TIES_CSV),
    (I.parse_fuel_prices, "fuel_prices.csv", Z.fuel_csv()), (I.parse_neighbour_prices, "neighbour_prices.csv", Z.neighbour_csv()),
])
def test_a_malformed_input_file_refuses_and_never_crashes(parse, name, text):
    bad = shared.fuzz_parser(parse, [text], allowed=(I.InputError,), seed=20261108, n=250)
    assert not bad, (name, bad[:5])


@pytest.mark.parametrize("edit,says", [
    (lambda t: t.replace("CC1,GAS,0.5", "CC1,GAS,1.5"), "out of range"),
    (lambda t: t.replace("CC1,GAS,0.5", "CC2,GAS,0.5"), "repeated"),
    (lambda t: t.replace("CC2,GAS,0.3,", "CC2,GAS,0.9,"), "add to more than 1"),
    (lambda t: t.replace("CC1,GAS,0.5,7.0", "CC1,GAS,0.5,nan"), "finite"),
])
def test_stack_rows_that_are_refused(edit, says):
    with pytest.raises(I.InputError, match=says):
        I.parse_stack(edit(Z.STACK_CSV))


@pytest.mark.parametrize("heat_rate", ["7000", "3.0", "120"])
def test_a_heat_rate_outside_mmbtu_per_mwh_is_refused_naming_the_unit(heat_rate):
    """A heat rate in Btu/kWh (7000) read as MMBtu/MWh priced a C$3/MMBtu tranche at C$21,000/MWh instead of
    C$21 and left it out of the merit order unseen. 3.412 MMBtu is one MWh of heat (100% efficient), so less is
    impossible; 50 MMBtu/MWh is 7% efficient, beyond any thermal plant."""
    with pytest.raises(I.InputError, match=r"MMBtu/MWh") as e:
        I.parse_stack(Z.STACK_CSV.replace("CC1,GAS,0.5,7.0,", f"CC1,GAS,0.5,{heat_rate},"))
    assert "heat_rate" in str(e.value) and (heat_rate != "7000" or "Btu/kWh" in str(e.value))


def test_a_published_price_must_name_its_source():
    with pytest.raises(I.InputError, match="name its source"):
        I.parse_fuel_prices("day,fuel,price,basis,source\n2026-11-06,GAS,4.0,published,\n")


def test_an_unlabelled_price_is_inferred():
    got = I.parse_fuel_prices("day,fuel,price,basis,source\n2026-11-06,GAS,4.0,,\n")
    assert list(got.values())[0].inferred


def test_a_bad_basis_is_refused():
    with pytest.raises(I.InputError, match="basis"):
        I.parse_fuel_prices("day,fuel,price,basis,source\n2026-11-06,GAS,4.0,guessed,x\n")


# ---- through the real op ----------------------------------------------------------------------------------------------
def _cli(world, *args, env_extra=None):
    env = sandbox_env(CHATLMP_PLUGINS=PLUGINS, CHATLMP_IESO_FILES=str(world / "files"), **(env_extra or {}))
    env.setdefault("CHATLMP_IESO_FUNDAMENTAL", str(world / "inputs"))
    cli = Path(sys.executable).with_name("chatlmp")
    return subprocess.run([str(cli), "markets", "backcast", "--market", "ieso", *args],
                          capture_output=True, text=True, env=env, timeout=300, stdin=subprocess.DEVNULL)


def test_the_real_op_runs_rung_e2(world, tmp_path):
    env = {"CHATLMP_AGENT_DATA": str(tmp_path / "agent"), "CHATLMP_DATA": str(tmp_path / "data")}
    p = _cli(world, "--rung", "E2", "--start", DAYS[0].isoformat(), "--days", "3", env_extra=env)
    assert p.returncode == 0, p.stdout + p.stderr
    out = json.loads(p.stdout)
    # E2 carries no bar, so the verdict is "not checked" (None), never a pass, and the result leads with that
    assert out["ok"] is None and out["days"] == [d.isoformat() for d in DAYS] and not out["days_without_data"]
    assert out["notes"][0].startswith("not checked") and not out["reasons"]
    assert out["variant"] == "fundamental" and not out["bars"]  # report-only: no bar to pass
    row = next(s for s in out["scores"] if s["metric"] == "lambda:ONT" and s["hour_class"] == "all")
    assert row["median"] <= 0.02 and row["n"] >= 69  # flagged-free: the scarcity hours are their own class
    prov = out["provenance"]
    assert prov["basis"] == "synthetic" and any("never a re-clear" in x for x in prov["inferred"])  # an invented world's mark beats "inferred"
    assert any("CC1.heat_rate" in x for x in prov["inferred"]) and any("NYSI.hurdle" in x for x in prov["inferred"])
    assert (tmp_path / "data" / "ieso" / "backcast" / "fundamental").is_dir()
    again = _cli(world, "--rung", "E2", "--start", DAYS[0].isoformat(), "--days", "3", env_extra=env)
    assert json.loads(again.stdout)["provenance"]["run"] == prov["run"]


def test_the_real_op_says_why_without_inputs(world, tmp_path):
    env = {"CHATLMP_AGENT_DATA": str(tmp_path / "agent"), "CHATLMP_DATA": str(tmp_path / "data"), "CHATLMP_IESO_FUNDAMENTAL": ""}
    p = _cli(world, "--rung", "E2", env_extra=env)
    assert p.returncode == 4, p.stdout
    err = json.loads(p.stdout)["error"]
    assert err["code"] == "unavailable" and "never publishes offers" in err["message"] and I.ENV in err["fix"]


def test_the_real_op_refuses_e3_with_the_reason(world, tmp_path):
    """The shared op refuses E3 for every market, before it asks the market, with its own reason (no E3 model;
    chatlmp-markets interface version 4); IESO's reason, that offers are never public, reaches an agent on the same op
    through its help and its guide, which say E3 stays impossible."""
    env = {"CHATLMP_AGENT_DATA": str(tmp_path / "agent"), "CHATLMP_DATA": str(tmp_path / "data")}
    p = _cli(world, "--rung", "E3", env_extra=env)
    assert p.returncode == 4, p.stdout
    err = json.loads(p.stdout)["error"]
    assert err["code"] == "unavailable" and "rung E3" in err["message"] and "is not built" in err["message"], err
    # the guide's refusal row: the fix points at E2 and IESO's guide, never calling E2 a re-clear
    assert "markets guide --market ieso" in err["fix"] and "re-clear" not in err["fix"], err
    for args in (["markets", "backcast", "--help", "--market", "ieso"], ["markets", "guide", "--market", "ieso"]):
        told = subprocess.run([str(Path(sys.executable).parent / "chatlmp"), *args], capture_output=True, text=True,
                              env=sandbox_env(CHATLMP_PLUGINS=PLUGINS, **env), timeout=120, stdin=subprocess.DEVNULL)
        assert told.returncode == 0, told.stderr[-2000:]
        assert "Offers are never public" in told.stdout and "E3 and E4 stay impossible" in told.stdout, args


def test_e2_answers_one_run_id_in_every_process(world, tmp_path):
    runs = set()
    for seed in (1, 2, 3):
        env = {"CHATLMP_AGENT_DATA": str(tmp_path / f"agent{seed}"), "CHATLMP_DATA": str(tmp_path / f"data{seed}"),
               "PYTHONHASHSEED": str(seed)}
        p = _cli(world, "--rung", "E2", "--start", DAYS[0].isoformat(), "--days", "1", env_extra=env)
        assert p.returncode == 0, p.stdout + p.stderr
        runs.add(json.loads(p.stdout)["provenance"]["run"])
    assert len(runs) == 1, runs


READS = r"""
import json
from chatlmp.agent.ops import get
from chatlmp_markets import testing as shared
print(json.dumps(shared.uncovered_reads(get("markets.backcast"), {"market": "ieso", "rung": "E2", "days": 2}, "ieso")))
"""


def test_hash_extra_stamps_everything_e2_reads(world, tmp_path):
    env = sandbox_env(CHATLMP_PLUGINS=PLUGINS, CHATLMP_IESO_FILES=str(world / "files"), CHATLMP_IESO_FUNDAMENTAL=str(world / "inputs"),
                      CHATLMP_AGENT_DATA=str(tmp_path / "agent"), CHATLMP_DATA=str(tmp_path / "data"))
    p = subprocess.run([sys.executable, "-c", READS], capture_output=True, text=True, env=env, timeout=300, stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stderr[-2000:]
    assert json.loads(p.stdout.strip().splitlines()[-1]) == []


def test_a_changed_input_re_clears_and_a_rewritten_one_does_not(world, tmp_path):
    (tmp_path / "inputs").mkdir()
    for p in (world / "inputs").iterdir():
        (tmp_path / "inputs" / p.name).write_bytes(p.read_bytes())
    d = IesoData(world / "files", fundamental=tmp_path / "inputs", results=tmp_path / "results")
    before = d.hour_model().inputs_key("fundamental", D0)
    stack = tmp_path / "inputs" / "stack.csv"
    stack.write_bytes(stack.read_bytes())  # the same bytes: the same stamp
    assert d.hour_model().inputs_key("fundamental", D0) == before
    stack.write_text(stack.read_text(encoding="utf-8").replace("0.5,7.0", "0.5,7.5"), encoding="utf-8")
    assert d.hour_model().inputs_key("fundamental", D0) != before


# ---- the ladder and the target -------------------------------------------------------------------------------------
def test_the_median_target_stays_report_only(table):
    m = market.build(D0, table)
    e2_rung = {r.id: r for r in m.ladder}["E2"]
    assert "bars" not in e2_rung.config and "E2" not in ladder.HARD
    assert ladder.REPORT_ONLY["E2"]["lambda:ONT"] == {"stat": "median", "le": 15.0, "classes": ("uncongested", "normal", "peak"),
                                                      "evidence": "inferred"}
    assert "refused" not in e2_rung.config


def test_a_damaged_world_is_a_reason_never_a_crash(world, tmp_path):
    """Damage to any file costs that day a reason (`why`); it never escapes as anything else."""
    from test_hardening_adapters import damage

    rng = random.Random(20261108)
    for round_no in range(30):
        root = tmp_path / str(round_no)
        root.mkdir()
        files = sorted((world / "files").iterdir())
        hit = rng.choice(files)
        for p in files:
            raw = p.read_bytes()
            root.joinpath(p.name).write_bytes(damage(raw, rng)[1] if p == hit else raw)
        d = IesoData(root, fundamental=world / "inputs", results=tmp_path / "results")
        model = d.hour_model()
        for day in DAYS:
            why = model.why(day)
            assert why is None or isinstance(why, str)
            assert (why is None) == (model.inputs_key("fundamental", day) is not None)


def test_the_model_never_reads_an_offer():
    source = Path(e2.__file__).read_text(encoding="utf-8")
    assert "MaskedOffer" not in source and "infer_commitment" not in source and "E2Model" not in source


def test_published_aggregates_are_still_read(world, tmp_path):
    table = e2.published_aggregates(IesoData(world / "files", results=tmp_path / "r"), D0)
    assert table["generation"].tolist() == [Z.ENERGY[h] for h in range(1, 25)]
    assert set(table["hour_class"]) <= {"uncongested", "normal", "peak", "scarcity", "flagged"}


def test_the_stack_is_a_real_merit_order():
    """The fixture itself: rising block prices and a stack that can both run long and run short."""
    prices = Z.tranche_prices(Z.GAS[D0])
    assert prices["CC1"] < prices["CC2"] < prices["PK"]
    assert Z.solve(D0, 5) == Z.FLOOR and Z.solve(D0, 21) == Z.CAP
