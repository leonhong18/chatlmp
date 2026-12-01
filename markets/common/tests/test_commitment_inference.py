"""The commitment-inference gate: a synthetic masked case with known commitment is recovered within a stated
tolerance and scored against its aggregates (docs/interfaces.md "Masked-supply back-cast").

**The stated tolerance**, on a hidden commitment from a priority list with $6 of noise per unit and aggregates with 1%
capacity noise (tests/fixtures/masked_world.py), over six seeds fixed in advance:
- limits, start-up and minimum run published, areas attributed: at least FULL_AGREEMENT of code-hours carry the true
  status, and the committed capacity is within FULL_CAPACITY of the fleet in every hour;
- only the curves published, areas attributed: CURVE_*;
- only the curves published, no attribution (SPP's file), as the market total: BLIND_*.

**What this does not show.** A price-sorted fill up to the published capacity agrees with this truth about as well on
code-hours: aggregates do not say which keys were on when commitment departs from merit order. The inference's
contribution is the rest of the problem, which the tests below hold rule by rule: floors, minimum run and down times,
reserve headroom, no-load and start-up costs, forced status, generation balance.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

import masked_world as W
from chatlmp_markets.backcast import HOUR_CLASSES, Bar, HourClassifier, score
from chatlmp_markets.backcast.commitment import (InferenceOptions, check_aggregates, classify_hours, infer_commitment,
                                                 recovery, score_aggregates)
from chatlmp_markets.backcast.masked import MaskedDay, MaskedError, MaskedOffer, SupplyMap, place_fleet
from chatlmp_markets.clearing.curves import Curve
from chatlmp_markets.model.records import Product

SEEDS = (3, 8, 21, 33, 44, 55)
FULL_AGREEMENT, FULL_CAPACITY = 0.75, 0.03
CURVE_AGREEMENT, CURVE_CAPACITY = 0.75, 0.035
BLIND_AGREEMENT, BLIND_CAPACITY = 0.75, 0.035


def _infer(case, placement=False, **kw):
    pl = place_fleet(case.fleet, places=case.areas) if placement else None
    return infer_commitment(case.stack, case.published, SupplyMap.of(case.areas, pl, case.stack), products=(W.SPIN,), **kw)


@pytest.mark.parametrize("seed", SEEDS)
def test_a_masked_case_with_known_commitment_is_recovered(seed):
    case = W.masked_case(seed=seed)
    got = _infer(case)
    assert got.ok, got.solver_status
    r = recovery(got, case.truth, case.stack)
    fleet = sum(u.cap for u in case.units)
    assert r.agreement >= FULL_AGREEMENT and r.capacity_agreement >= FULL_AGREEMENT, r
    assert r.capacity_max <= FULL_CAPACITY * fleet, r


@pytest.mark.parametrize("seed", SEEDS)
def test_only_curves_published_is_still_recovered_within_the_wider_tolerance(seed):
    case = W.masked_case(seed=seed, params="curve")
    got = _infer(case)
    r = recovery(got, case.truth, case.stack)
    assert r.agreement >= CURVE_AGREEMENT, r
    assert r.capacity_max <= CURVE_CAPACITY * sum(u.cap for u in case.units), r


def test_the_inferred_commitment_is_scored_against_its_aggregates():
    case = W.masked_case()
    got = _infer(case)
    clf = HourClassifier(flagged=())
    ivs = {h: W.interval_end(case.day, h) for h in case.hours}
    classes = classify_hours(ivs, clf, case.binding, case.lam, case.penalty)
    frame = score_aggregates(got, case.published, classes)
    # generation and reserves are fitted, so these two bars are in-sample: they say the fit held, not that it predicts
    board = score(frame, "fx_masked", [Bar("E2", "generation:*", "max", 1.0), Bar("E2", "capacity_available:*", "median", 150.0)])
    assert board.ok, board.reasons
    # net interchange is never fitted, so this is an out-of-sample read of the attributed generation
    ni = board.stat("E2", "net_interchange:N", stat="mae")
    assert ni is not None and ni < 100.0
    for area in case.areas:
        assert board.stat("E2", f"reserves:spin:{area}", stat="max") <= 0.1 * case.spin   # within the MIP's gap


def test_a_wrong_capacity_figure_fails_the_bar_named():
    case = W.masked_case()
    got = _infer(case)
    got.aggregates["capacity_available"] += 2000.0
    classes = {h: "normal" for h in case.hours}
    board = score(score_aggregates(got, case.published, classes), "fx_masked", [Bar("E2", "capacity_available:*", "median", 25.0)])
    assert not board.ok
    assert "capacity_available" in board.reasons[0]


def test_capacity_can_be_held_out_and_is_scored_out_of_sample():
    case = W.masked_case()
    got = _infer(case, options=InferenceOptions(fit_capacity=False))
    frame = score_aggregates(got, case.published, {h: "normal" for h in case.hours})
    held = frame[frame.metric.str.startswith("capacity_available")].error.abs().median()
    fitted = score_aggregates(_infer(case), case.published, {h: "normal" for h in case.hours})
    assert held >= fitted[fitted.metric.str.startswith("capacity_available")].error.abs().median()


@pytest.mark.parametrize("seed", SEEDS)
def test_no_attribution_fits_the_market_total_within_its_tolerance(seed):
    """Without attribution (SPP) the areas are one fit group: the total is fitted, each area is its fleet share."""
    case = W.masked_case(seed=seed, attribution="none", params="curve")
    got = _infer(case, placement=True)
    assert set(got.groups.values()) == {"N"}
    r = recovery(got, case.truth, case.stack)
    assert r.agreement >= BLIND_AGREEMENT, r
    assert r.capacity_max <= BLIND_CAPACITY * sum(u.cap for u in case.units), r
    frame = score_aggregates(got, case.published, {h: "normal" for h in case.hours})
    assert {"capacity_available:N", "capacity_available:S"} <= set(frame.metric)


def test_a_market_with_no_placement_fits_one_pool():
    case = W.masked_case(attribution="none", params="curve")
    got = _infer(case, placement=False)
    assert got.pooled and set(got.aggregates.area) == {"pool"}
    frame = score_aggregates(got, case.published, {h: "normal" for h in case.hours})
    assert set(frame.metric) >= {"generation:pool", "capacity_available:pool"}


def test_relabelling_the_codes_relabels_the_answer():
    """The identity boundary: the solver never sees a code, so a code's name cannot change its status."""
    case = W.masked_case()
    rename = {u.code: f"X{i:04d}" for i, u in enumerate(reversed(case.units))}
    stack = MaskedDay(case.day, case.hours, tuple(MaskedOffer(rename[o.code], o.hour, o.curve, area=o.area, eco_min=o.eco_min,
                                                             eco_max=o.eco_max, no_load=o.no_load, start_up=o.start_up,
                                                             min_up_h=o.min_up_h) for o in case.stack.offers))
    a = _infer(case)
    b = infer_commitment(stack, case.published, SupplyMap.of(case.areas, None, stack), products=(W.SPIN,))
    left = {(rename[c], h): v for c, h, v in zip(a.status.code, a.status.hour, a.status.on)}
    right = {(c, h): v for c, h, v in zip(b.status.code, b.status.hour, b.status.on)}
    assert left == right


# ---- minimum run, must-run and missing hours -------------------------------------------------------------------------
def _toy(offers, hours=(1, 2, 3, 4)):
    return MaskedDay(W.DAY, hours, tuple(offers))


def _pub(gen, cap=None, hours=(1, 2, 3, 4)):
    return pd.DataFrame([{"hour": h, "area": "A", "generation": g, "capacity_available": (cap[i] if cap else np.nan)}
                         for i, (h, g) in enumerate(zip(hours, gen))])


def _blocks(price):
    return Curve(((100.0, price),), "block")


def test_a_must_run_code_stays_on_and_an_unavailable_code_stays_off():
    offers = [MaskedOffer("MR", h, _blocks(50.0), eco_max=100.0, status="must_run") for h in (1, 2, 3, 4)]
    offers += [MaskedOffer("OUT", h, _blocks(1.0), eco_max=100.0, status="unavailable") for h in (1, 2, 3, 4)]
    offers += [MaskedOffer("C", h, _blocks(10.0), eco_max=100.0) for h in (1, 2, 3, 4)]
    got = infer_commitment(_toy(offers), _pub([100.0] * 4), SupplyMap(("A",)))
    s = got.status.groupby("code").on.all()
    assert s["MR"] and not got.status[got.status.code == "OUT"].on.any()


def _rows(got, code):
    return got.status[got.status.code == code].sort_values("hour").on.tolist()


def _unit(code, hour, price=10.0, **kw):
    kw.setdefault("eco_max", 100.0)
    return MaskedOffer(code, hour, _blocks(price), **kw)


def _day(offers, hours=(1, 2, 3, 4), initial=None):
    return MaskedDay(W.DAY, hours, tuple(offers), initial or {})


@pytest.mark.parametrize("min_up,expect", [(None, [True, False, False, True]), (3.0, [True, True, True, True])])
def test_minimum_run_time_holds_a_started_key_on(min_up, expect):
    """No-load makes stopping pay, so only the minimum run keeps it on through hours with nothing to serve."""
    hours = (1, 2, 3, 4)
    offers = [_unit("A", h, no_load=200.0, start_up=0.0, min_up_h=min_up) for h in hours]
    got = infer_commitment(_day(offers, initial={("A", 0): False}), _pub([100.0, 0.0, 0.0, 100.0]), SupplyMap(("A",)))
    assert _rows(got, "A") == expect


@pytest.mark.parametrize("min_down,expect", [(None, [True, False, True, True]), (3.0, [True, True, True, True])])
def test_minimum_down_time_stops_a_quick_restart(min_down, expect):
    hours = (1, 2, 3, 4)
    offers = [_unit("A", h, no_load=200.0, start_up=0.0, min_down_h=min_down) for h in hours]
    got = infer_commitment(_day(offers, initial={("A", 0): True}), _pub([100.0, 0.0, 100.0, 100.0]), SupplyMap(("A",)))
    assert _rows(got, "A") == expect


def test_forced_status_wins_over_minimum_down_time():
    hours = (1, 2, 3, 4)
    offers = [_unit("A", h, status="must_run", min_down_h=3.0) for h in (1, 3, 4)]
    offers.append(_unit("A", 2, status="unavailable", min_down_h=3.0))
    got = infer_commitment(_day(offers), _pub([50.0] * 4), SupplyMap(("A",)))
    assert _rows(got, "A") == [True, False, True, True]


def test_an_outage_ends_a_minimum_run():
    hours = (1, 2, 3, 4)
    offers = [_unit("A", 1, status="must_run", min_up_h=3.0), _unit("A", 2, status="unavailable", min_up_h=3.0)]
    offers += [_unit("A", h, min_up_h=3.0, no_load=500.0) for h in (3, 4)]
    got = infer_commitment(_day(offers, initial={("A", 0): False}), _pub([50.0, 0.0, 0.0, 0.0]), SupplyMap(("A",)))
    assert _rows(got, "A") == [True, False, False, False]


def _spin_pub(gen, spin, hours=(1, 2)):
    return pd.DataFrame([{"hour": h, "area": "A", "generation": gen, "reserves:spin": spin} for h in hours])


def test_cleared_reserves_need_online_headroom():
    """Generation alone needs one key; 50 MW of spin needs the headroom of a second."""
    offers = [_unit("A", h, eco_max=100.0) for h in (1, 2)] + [_unit("B", h, price=50.0, eco_max=100.0, no_load=100.0) for h in (1, 2)]
    got = infer_commitment(_day(offers, hours=(1, 2)), _spin_pub(90.0, 50.0), SupplyMap(("A",)), products=(W.SPIN,))
    assert all(_rows(got, "B"))
    assert got.aggregates["reserves:spin"].tolist() == pytest.approx([50.0, 50.0])


def test_cleared_down_reserve_needs_room_above_the_minimum():
    down = Product("reg_dn", "down", 5, True, False)
    offers = [_unit("A", h, eco_min=0.0, eco_max=100.0) for h in (1, 2)]
    pub = pd.DataFrame([{"hour": h, "area": "A", "generation": 10.0, "reserves:reg_dn": 40.0} for h in (1, 2)])
    got = infer_commitment(_day(offers, hours=(1, 2)), pub, SupplyMap(("A",)), products=(down,))
    assert got.aggregates["reserves:reg_dn"].tolist() == pytest.approx([10.0, 10.0])  # only 10 MW can come down


def test_no_load_chooses_between_equal_keys():
    offers = [_unit("A", 1, no_load=500.0), _unit("B", 1, no_load=10.0)]
    got = infer_commitment(_day(offers, hours=(1,)), _pub([80.0], hours=(1,)), SupplyMap(("A",)))
    assert _rows(got, "B") == [True] and _rows(got, "A") == [False]


def test_start_up_cost_chooses_who_starts():
    """A is cheaper to run, so only its start-up cost can make B the one that starts."""
    offers = [_unit("A", 1, price=10.0, start_up=5000.0, no_load=0.0), _unit("B", 1, price=20.0, start_up=10.0, no_load=0.0)]
    got = infer_commitment(_day(offers, hours=(1,), initial={("A", 0): False, ("B", 0): False}), _pub([80.0], hours=(1,)), SupplyMap(("A",)))
    assert _rows(got, "B") == [True] and _rows(got, "A") == [False]


def test_an_unpublished_no_load_prefers_the_cheaper_key():
    offers = [MaskedOffer("D", 1, _blocks(60.0)), MaskedOffer("C", 1, _blocks(10.0))]
    got = infer_commitment(_day(offers, hours=(1,)), _pub([80.0], cap=[100.0], hours=(1,)), SupplyMap(("A",)))
    assert _rows(got, "C") == [True] and _rows(got, "D") == [False]


def test_identical_keys_follow_the_file_order_not_the_name():
    def solve(first, second):
        offers = [MaskedOffer(first, 1, _blocks(10.0)), MaskedOffer(second, 1, _blocks(10.0))]
        got = infer_commitment(_day(offers, hours=(1,)), _pub([80.0], cap=[100.0], hours=(1,)), SupplyMap(("A",)))
        return _rows(got, first)[0], _rows(got, second)[0]

    assert solve("X", "Y") == solve("Y", "X")


def test_the_published_price_is_not_an_input():
    """E2's λ is out of sample: the aggregates table has no price column, and a price column is refused."""
    case = W.masked_case()
    with pytest.raises(MaskedError, match="unknown columns"):
        check_aggregates(case.published.assign(energy_price=20.0), case.areas, case.hours, ["spin"])


@pytest.mark.parametrize("change,msg", [
    (lambda f: f.drop(columns="area"), "no column 'area'"),
    (lambda f: pd.concat([f, f.iloc[[0]]]), "appears twice"),
    (lambda f: f.iloc[:1].assign(area="Z"), "not in the market's areas"),
    (lambda f: f.iloc[:1].assign(hour=99), "not in the market's hours"),
    (lambda f: f.assign(**{"reserves:bogus": 1.0}), "unknown columns"),
])
def test_a_bad_aggregates_table_is_refused_with_the_reason(change, msg):
    case = W.masked_case()
    with pytest.raises(MaskedError, match=msg):
        check_aggregates(change(case.published), case.areas, case.hours, ["spin"])


def test_nothing_to_fit_is_refused():
    offers = [MaskedOffer("A1", h, _blocks(10.0)) for h in (1, 2, 3, 4)]
    pub = pd.DataFrame([{"hour": 1, "area": "A", "capacity_available": 100.0}])
    with pytest.raises(MaskedError, match="nothing to fit"):
        infer_commitment(_toy(offers), pub, SupplyMap(("A",)))


# ---- scoring by hour class ------------------------------------------------------------------------------------------
def test_every_hour_class_is_assigned_and_flagged_hours_stay_out_of_the_headline():
    case = W.masked_case()
    clf = HourClassifier(flagged=((W.FLAGGED_DAY, W.FLAGGED_DAY),), peak_hours=tuple(range(8, 24)))
    ivs = {h: W.interval_end(case.day, h) for h in case.hours}
    classes = classify_hours(ivs, clf, case.binding, case.lam, case.penalty)
    assert classes[2] == "uncongested"       # no binding constraint
    assert classes[6] == "normal"            # binding, off-peak
    assert classes[10] == "peak"             # binding, a weekday peak hour
    assert classes[19] == "scarcity"         # priced by a penalty, peak or not
    flagged_iv = {h: W.interval_end(W.FLAGGED_DAY, h) for h in case.hours}
    assert set(classify_hours(flagged_iv, clf, case.binding, case.lam, case.penalty).values()) == {"flagged"}

    got = _infer(case)
    frame = score_aggregates(got, case.published, classes)
    frame = pd.concat([frame, frame.assign(hour_class="flagged", error=5000.0)], ignore_index=True)
    board = score(frame, "fx_masked")
    t = board.table
    gen = t[(t.rung == "E2") & (t.metric == "generation:N")].set_index("hour_class")
    assert set(HOUR_CLASSES) <= set(gen.index) | {"flagged"}
    assert {"uncongested", "normal", "peak", "scarcity", "flagged", "all"} <= set(gen.index)
    assert gen.loc["flagged", "max"] == pytest.approx(5000.0)  # a flagged hour is shown...
    assert gen.loc["all", "max"] < 5000.0                       # ...and never in the headline
    bar = score(frame, "fx_masked", [Bar("E2", "generation:N", "max", 1.0)])
    assert bar.ok                                                # nor in a bar
