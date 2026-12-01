"""The E2 copper-plate rung on synthetic fixtures, for a located market and a masked one, through the back-cast harness
and scoreboard. The published prices come from a merit-order bisection on the hidden commitment, not
from `clearing.Problem` (tests/fixtures/masked_world.py)."""
from __future__ import annotations

import math
import multiprocessing
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import pytest

import json
import subprocess

from conftest import SANDBOX, sandbox_env

import masked_world as W
from chatlmp_markets.backcast import Bar, Harness, HourClassifier, ResultStore, check_model, from_rows, score
from chatlmp_markets.backcast.e2 import E2Hour, E2Model, E2Options, copper_plate
from chatlmp_markets.backcast.masked import POOL, MaskedDay, MaskedOffer, SupplyMap, place_fleet
from chatlmp_markets.clearing.curves import Curve
from chatlmp_markets.clearing.problem import AreaSpec
from chatlmp_markets.clearing.reserves import ReserveRequirement
from chatlmp_markets.model.records import Product


FX_ROOT = SANDBOX / "fx-masked"


def _path():
    """A spawned worker's import path: the fixtures the pickled source comes from."""
    sys.path.insert(0, str(Path(__file__).parent / "fixtures"))


def _run(model, tmp_path, variant=None):
    h = Harness(model, ResultStore(tmp_path / "results"))
    day = model.days()[0]
    return h.run({day: list(model.hours(day))}, variant)


def _board(model, rows, bars=()):
    return score(from_rows(rows, "E2", model.scored_metrics()), model.market, bars)


def test_the_model_is_an_hour_model():
    assert check_model(E2Model(W.MaskedSource(W.masked_case()))) == []


def test_a_located_market_recovers_its_price_and_reserve_price(tmp_path):
    src = W.LocatedSource(W.located_case())
    model = E2Model(src, default_variant="fixed", variants={"fixed": E2Options()}, mcp_keys=("spin@L",))
    rows = _run(model, tmp_path)
    assert set(rows.solve_status) == {"Optimal"} and set(rows.supply_mode) == {"located"}
    board = _board(model, rows, [Bar("E2", "lambda:L", "max", 0.01), Bar("E2", "mcp:spin@L", "max", 0.01)])
    assert board.ok, board.reasons


def test_a_masked_market_clears_on_its_inferred_commitment(tmp_path):
    model = E2Model(W.MaskedSource(W.masked_case()))
    rows = _run(model, tmp_path)
    assert set(rows.solve_status) == {"Optimal"} and set(rows.supply_mode) == {"attributed"}
    assert set(rows.commitment_status) == {"Optimal"}
    board = _board(model, rows, [Bar("E2", "lambda:*", "median", 2.0)])
    assert board.ok, board.reasons
    for metric in ("capacity_available:N", "generation:N", "reserves:spin:N"):
        assert board.stat("E2", metric, stat="median") is not None


def test_the_control_overstates_capacity_and_the_inference_does_not(tmp_path):
    """Published capacity is what separates them. It does not fix the price of unflagged cheap idle units: committing
    the cheapest keys up to the published capacity clears the same cheap MW as the control (docs/interfaces.md, Limits)."""
    case = W.masked_case(idle=6)
    model = E2Model(W.MaskedSource(case))
    inferred, control = _run(model, tmp_path, "inferred"), _run(model, tmp_path, "all_on")
    good = _board(model, inferred).stat("E2", "capacity_available:N", stat="median")
    crude = _board(model, control).stat("E2", "capacity_available:N", stat="median")
    assert crude > 1000.0 and good < 0.1 * crude


def test_the_control_holds_no_minimum():
    """Every offer eligible means no floors either: holding them all would be infeasible at low load."""
    case = W.masked_case()
    model = E2Model(W.MaskedSource(case))
    rows = model.run_hours("all_on", case.day, [3])
    assert rows[0]["solve_status"] == "Optimal"


def test_the_placed_path_spreads_every_code_by_the_fleet_shares(tmp_path):
    case = W.masked_case(attribution="none", params="curve")
    model = E2Model(W.MaskedSource(case))
    rows = _run(model, tmp_path)
    assert set(rows.supply_mode) == {"placed"}
    assert _board(model, rows).stat("E2", "lambda:N", stat="median") < 5.0
    # every code's MW are split by the public fleet's shares, and each area's capacity is that share of the total
    shares = dict(place_fleet(case.fleet, places=case.areas).shares)
    total = rows["capacity_available:N"] + rows["capacity_available:S"]
    assert (rows["capacity_available:N"] / total).to_numpy() == pytest.approx(shares["N"])


def test_with_no_placement_the_supply_is_one_aggregate_curve(tmp_path):
    case = W.masked_case(attribution="none", params="curve")
    model = E2Model(W.MaskedSource(case, placement=False))
    rows = _run(model, tmp_path)
    assert set(rows.supply_mode) == {"aggregate"}
    # one pool, so every area reports the pool's price and the aggregates are pool totals
    assert (rows["lam:N"] == rows["lam:S"]).all()
    assert rows["generation:pool"].notna().all() and rows["generation:N"].isna().all()
    board = _board(model, rows)
    assert board.stat("E2", "generation:pool", stat="median") is not None


def test_the_aggregate_and_per_code_clearings_agree_on_the_price():
    """One aggregate curve is the same LP as the codes offered one by one."""
    case = W.masked_case(areas=("A",), attribution="published", params="curve")
    src = W.MaskedSource(case)
    day = case.day
    hour = src.hour(day, 12)
    on = {u_key: True for u_key in case.stack.keys()}
    p1, m1 = copper_plate(hour, case.stack, SupplyMap.of(("A",), None, case.stack), on)
    assert m1["mode"] == "attributed"
    pooled_stack = W.MaskedDay(day, case.hours, tuple(W.MaskedOffer(o.code, o.hour, o.curve) for o in case.stack.offers))
    p2, m2 = copper_plate(hour, pooled_stack, SupplyMap.of(("A",), None, pooled_stack), on)
    assert m2["mode"] == "aggregate"
    assert p1.solve().lam["A"] == pytest.approx(p2.solve().lam["A"], abs=1e-6)


def test_virtual_offers_clear_but_are_not_committed_or_counted(tmp_path):
    case = W.masked_case(areas=("A",))
    stack = W.MaskedDay(case.day, case.hours, (*case.stack.offers, *[
        W.MaskedOffer("V1", h, W.Curve(((10.0, 1.0),), "block"), area="A", virtual=True) for h in case.hours]))
    src = W.MaskedSource(case)
    src.case.stack = stack
    model = E2Model(src)
    rows = _run(model, tmp_path)
    # the virtual MW take 10 MW of the demand each hour and are not generation
    demand = sum(case.demand[h]["A"] for h in case.hours)
    assert rows["generation:A"].sum() == pytest.approx(demand - 10.0 * len(case.hours), abs=1e-3)


def test_the_rung_is_scored_by_hour_class(tmp_path):
    case = W.masked_case()
    model = E2Model(W.MaskedSource(case))
    rows = _run(model, tmp_path)
    board = _board(model, rows, [Bar("E2", "lambda:N", "median", 2.0, classes=("uncongested",)),
                                 Bar("E2", "lambda:N", "median", 2.0, classes=("normal", "peak"))])
    assert board.ok, board.reasons
    t = board.table[(board.table.metric == "lambda:N")]
    assert {"uncongested", "normal", "peak", "scarcity", "all"} <= set(t.hour_class)
    assert t.set_index("hour_class").loc["scarcity", "n"] == 1
    assert (rows.loc[rows.hour == 19, "hour_class"] == "scarcity").all()


def test_a_process_pool_clears_the_same_rows(tmp_path):
    """The harness pickles the model into its workers; a pooled day gets the same answer as an in-process one."""
    case = W.masked_case(n=12)
    model = E2Model(W.MaskedSource(case))
    plain = _run(model, tmp_path / "plain")
    with ProcessPoolExecutor(max_workers=2, mp_context=multiprocessing.get_context("spawn"),
                             initializer=_path) as pool:
        h = Harness(E2Model(W.MaskedSource(case)), ResultStore(tmp_path / "pool"), chunks=3, map=pool.map)
        pooled = h.run({case.day: list(case.hours)})
    assert plain.sort_values("hour")["lam:N"].to_numpy() == pytest.approx(pooled.sort_values("hour")["lam:N"].to_numpy())


def test_rows_are_stamped_and_read_back_without_reclearing(tmp_path):
    model = E2Model(W.MaskedSource(W.masked_case()))
    h = Harness(model, ResultStore(tmp_path / "results"))
    day = model.days()[0]
    first = h.run({day: list(model.hours(day))})
    assert h.todo({day: list(model.hours(day))}, model.default_variant) == {}
    assert len(first) == len(model.hours(day))


def test_a_day_split_over_tasks_uses_one_commitment(tmp_path):
    case = W.masked_case()
    split = Harness(E2Model(W.MaskedSource(case)), ResultStore(tmp_path / "split"), chunks=6).run({case.day: list(case.hours)})
    whole = Harness(E2Model(W.MaskedSource(case)), ResultStore(tmp_path / "whole"), chunks=1).run({case.day: list(case.hours)})
    assert split.sort_values("hour")["capacity_available:N"].to_numpy() == pytest.approx(
        whole.sort_values("hour")["capacity_available:N"].to_numpy())


def test_aggregate_and_per_code_clearings_agree_with_floors_held():
    """With floors the two differ only by the sloped pieces' cuts."""
    case = W.masked_case(areas=("A",), params="full")
    day, hour = case.day, W.MaskedSource(case).hour(case.day, 12)
    on = {k: bool(case.truth[(k, 12)]) for k in case.stack.keys()}
    p1, _ = copper_plate(hour, case.stack, SupplyMap.of(("A",), None, case.stack), on)
    blind = W.MaskedDay(day, case.hours, tuple(W.MaskedOffer(o.code, o.hour, o.curve, eco_min=o.eco_min, eco_max=o.eco_max)
                                               for o in case.stack.offers))
    p2, m2 = copper_plate(hour, blind, SupplyMap.of(("A",), None, blind), on)
    assert m2["mode"] == "aggregate"
    assert p1.solve().lam["A"] == pytest.approx(p2.solve().lam["A"], abs=0.02)


def _hour(requirements, products, areas=("N", "S")):
    return E2Hour(1, W.interval_end(W.DAY, 1), tuple(AreaSpec(a, price_cap=W.PRICE_CAP) for a in areas), {a: 75.0 for a in areas},
                  products=products, requirements=requirements)


def _offers():
    return MaskedDay(W.DAY, (1,), tuple(MaskedOffer(c, 1, Curve(((200.0, 20.0),), "block")) for c in ("A", "B")))


def test_pooled_areas_requirements_add_up():
    reqs = tuple(ReserveRequirement(f"spin_{a}", frozenset({"spin"}), "min", 40.0, nodes=frozenset({a})) for a in ("N", "S"))
    stack = _offers()
    p, _ = copper_plate(_hour(reqs, (W.SPIN,)), stack, SupplyMap.of(("N", "S"), None, stack), {k: True for k in stack.keys()})
    assert p.solve().procured["spin_N+spin_S"] == pytest.approx(80.0)


def test_a_nested_pooled_requirement_stays_a_row_of_its_own():
    reqs = (ReserveRequirement("spin_N", frozenset({"spin"}), "min", 30.0, nodes=frozenset({"N"})),
            ReserveRequirement("spin_all", frozenset({"spin"}), "min", 50.0, nodes=frozenset({"N", "S"})))
    stack = _offers()
    p, _ = copper_plate(_hour(reqs, (W.SPIN,)), stack, SupplyMap.of(("N", "S"), None, stack), {k: True for k in stack.keys()})
    procured = p.solve().procured
    assert procured["spin_N"] == pytest.approx(50.0) and procured["spin_all"] == pytest.approx(50.0)


def test_a_requirement_offline_mw_could_meet_is_not_held_on_committed_mw():
    nonspin = Product("nonspin", "up", 10, True, True)
    req = (ReserveRequirement("ns", frozenset({"nonspin"}), "min", 100.0),)
    stack = MaskedDay(W.DAY, (1,), (MaskedOffer("A", 1, Curve(((200.0, 50.0),), "block")),))
    p, meta = copper_plate(_hour(req, (nonspin,), areas=("N",)), stack, SupplyMap.of(("N",), None, stack), {("A", 0): True})
    assert meta["unmodelled"] == {"nonspin"} and not meta["withheld"]
    assert p.solve().lam["N"] == pytest.approx(50.0)


def test_hour_classes_reach_the_rows_from_published_facts():
    case = W.masked_case(hours=(2, 6, 10, 19))
    model = E2Model(W.MaskedSource(case), classifier=HourClassifier())
    rows = model.run_hours("all_on", case.day, [2, 6, 10, 19])
    assert [r["hour_class"] for r in rows] == ["uncongested", "normal", "peak", "scarcity"]


def test_a_failing_bar_is_named():
    case = W.masked_case()
    model = E2Model(W.MaskedSource(case))
    rows = _make_frame(model.run_hours("all_on", case.day, [12, 13, 14]))
    board = _board(model, rows, [Bar("E2", "lambda:*", "median", 0.001)])
    assert not board.ok
    assert "lambda" in board.reasons[0]


def _make_frame(rows):
    import pandas as pd

    return pd.DataFrame(rows)


def test_inferring_without_aggregates_is_refused():
    case = W.masked_case()
    src = W.MaskedSource(case)
    src.aggregates = lambda day: None
    with pytest.raises(Exception, match="no published aggregates"):
        E2Model(src).run_hours("inferred", case.day, [1])


def test_the_row_columns_are_the_same_for_every_mode():
    """The scoreboard's metrics must not change with the data: a market scores every day alike."""
    case = W.masked_case(attribution="none", params="curve")
    placed = E2Model(W.MaskedSource(case)).run_hours("all_on", case.day, [12])[0]
    pooled = E2Model(W.MaskedSource(case, placement=False)).run_hours("all_on", case.day, [12])[0]
    assert set(placed) == set(pooled)
    assert math.isnan(placed[f"generation:{POOL}"]) and math.isnan(pooled["generation:N"])


# ---- through the op -------------------------------------------------------------------------------------------------
def _op(*args: str):
    env = sandbox_env(CHATLMP_PLUGINS="chatlmp_markets.plugin,fx_mkt_masked,fx_mkt_located", FX_MARKETS_ROOT=str(FX_ROOT))
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *args], capture_output=True, text=True, env=env,
                       timeout=300, stdin=subprocess.DEVNULL)
    assert p.returncode == 0, f"{args}: exit {p.returncode}\n{p.stdout[:2000]}\n{p.stderr[-2000:]}"
    return json.loads(p.stdout.strip().splitlines()[-1])


@pytest.mark.parametrize("market,scored", [("fx_masked", "lambda:N"), ("fx_located", "lambda:L")])
def test_the_rung_runs_through_the_markets_backcast_op(market, scored):
    """The product surface: `chatlmp markets backcast --rung E2` re-clears through the hour model and scores it."""
    doc = _op("markets", "backcast", "--market", market, "--rung", "E2")
    assert doc["ok"] is True, doc["bars"]
    assert doc["days"] and {s["hour_class"] for s in doc["scores"] if s["metric"] == scored} >= {"all"}
    again = _op("markets", "backcast", "--market", market, "--rung", "E2", "--stored")
    assert again["scores"] == doc["scores"]
