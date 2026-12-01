"""The masked stack, its placement from public fleet data and the aggregate curve (a masked offer code is never
identified).

The identity boundary is tested here: no record relates a code to a unit or location, placement is code-blind, and
nothing fleet-side can name a code."""
from __future__ import annotations

import dataclasses
import datetime as dt
import random

import numpy as np
import pytest

from chatlmp_markets.backcast.masked import (POOL, AggregateSupply, FleetUnit, MaskedDay, MaskedError, MaskedOffer, Placement,
                                             SupplyMap, aggregate_curve, code_days, place_fleet, scaled)
from chatlmp_markets.clearing.curves import Curve
from chatlmp_markets.model._frozen import ModelError

DAY = dt.date(2026, 1, 5)
FORBIDDEN = {"unit", "unit_id", "plant", "plant_id", "resource", "resource_id", "node", "bus", "location", "ptid", "lat",
             "lon", "latitude", "longitude", "eia_id", "name"}


def offer(code="R1", hour=1, price=20.0, **kw):
    return MaskedOffer(code, hour, Curve(((100.0, price),), "block"), **kw)


# ---- the boundary ----------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("record", [MaskedOffer, MaskedDay, Placement, SupplyMap, AggregateSupply])
def test_no_masked_record_can_hold_a_unit_or_a_location(record):
    assert not FORBIDDEN & {f.name for f in dataclasses.fields(record)}


def test_the_fleet_cannot_name_a_code():
    assert not {"code", "masked_code", "rcode", "masked_id"} & {f.name for f in dataclasses.fields(FleetUnit)}


def test_placement_is_blind_to_the_code():
    """Every unattributed offer gets the same shares, and the map is only ever asked about the published area."""
    fleet = [FleetUnit("a", "eia860", 300.0, area="X"), FleetUnit("b", "market_list", 100.0, area="Y")]
    places = place_fleet(fleet, places=("X", "Y"))
    sm = SupplyMap(("X", "Y"), places)
    assert sm.shares_for(None) == pytest.approx({"X": 0.75, "Y": 0.25})
    assert sm.shares_for("Y") == {"Y": 1.0}
    with pytest.raises(TypeError):
        sm.shares_for("Y", code="R1")   # there is no such argument


def test_only_public_fleet_sources_are_accepted():
    with pytest.raises(ModelError, match="source"):
        FleetUnit("u", "scraped_from_somewhere", 100.0, area="X")


# ---- the stack ------------------------------------------------------------------------------------------------------
def test_a_stack_is_keyed_by_persistent_code_with_several_curves_per_code():
    d1 = MaskedDay(DAY, (1, 2), (offer("R1", 1), offer("R1", 2), offer("R1", 1, seq=1)))
    d2 = MaskedDay(DAY + dt.timedelta(days=1), (1,), (offer("R1", 1), offer("R2", 1)))
    assert d1.keys() == [("R1", 0), ("R1", 1)]
    assert code_days([d1, d2]) == {"R1": (DAY, DAY + dt.timedelta(days=1)), "R2": (DAY + dt.timedelta(days=1),)}


def test_an_absent_limit_stays_absent():
    o = offer()
    assert o.eco_min is None and o.eco_max is None and o.area is None
    assert (o.floor, o.cap) == (0.0, 100.0)


@pytest.mark.parametrize("make,msg", [
    (lambda: MaskedDay(DAY, (1,), (offer(), offer())), "two offers"),
    (lambda: MaskedDay(DAY, (1,), (offer(hour=2),)), "not one of the day's hours"),
    (lambda: MaskedDay(DAY, (1, 2), (offer(hour=1, area="N"), offer(hour=2, area="S"))), "two areas"),
    (lambda: offer(eco_min=50.0, eco_max=40.0), "below eco_min"),
    (lambda: MaskedOffer("R", 1, Curve(((50.0, 30.0), (100.0, 20.0)))), "must be non-decreasing"),
    (lambda: offer(reserve_mw={"spin": 5.0}), "no reserve price"),
])
def test_a_bad_stack_is_refused_with_the_reason(make, msg):
    with pytest.raises(MaskedError, match=msg):
        make()


def test_a_virtual_row_is_marked_only_where_published_and_has_no_commitment():
    day = MaskedDay(DAY, (1,), (offer("R1", 1), offer("V1", 1, virtual=True)))
    assert day.keys() == [("R1", 0)]
    assert day.keys(virtual=True) == [("R1", 0), ("V1", 0)]


# ---- placement ------------------------------------------------------------------------------------------------------
def test_placement_shares_operating_public_capacity():
    fleet = [FleetUnit("a", "eia860", 200.0, area="X"), FleetUnit("b", "market_list", 200.0, area="Y"),
             FleetUnit("c", "eia860", 100.0, area="X", status="retired"), FleetUnit("d", "eia860", 100.0),
             FleetUnit("e", "eia860", 50.0, area="Z")]
    p = place_fleet(fleet, places=("X", "Y"))
    assert dict(p.shares) == pytest.approx({"X": 0.5, "Y": 0.5})
    assert p.coverage == pytest.approx(400.0 / 550.0)     # the retired row counts nowhere, d and e are unplaced
    assert p.sources == ("eia860", "market_list")


def test_a_fleet_that_reaches_no_area_gives_no_placement():
    assert place_fleet([FleetUnit("a", "eia860", 100.0)]) is None
    assert place_fleet([FleetUnit("a", "eia860", 100.0, area="Z")], places=("X",)) is None


def test_placement_by_node_is_available_for_a_nodal_rung():
    fleet = [FleetUnit("a", "eia860", 100.0, node="n1"), FleetUnit("b", "eia860", 300.0, node="n2")]
    assert dict(place_fleet(fleet, level="node").shares) == pytest.approx({"n1": 0.25, "n2": 0.75})


def test_a_repeated_fleet_id_is_refused():
    fleet = [FleetUnit("a", "eia860", 100.0, area="X"), FleetUnit("a", "market_list", 100.0, area="X")]
    with pytest.raises(MaskedError, match="repeat"):
        place_fleet(fleet)


# ---- where the supply goes ------------------------------------------------------------------------------------------
def test_published_attribution_goes_to_its_area_and_a_foreign_one_is_refused():
    sm = SupplyMap(("N", "S"), areas_of={"North": "N"})
    assert sm.shares_for("North") == {"N": 1.0}
    with pytest.raises(MaskedError, match="not one of the areas"):
        sm.shares_for("Mars")


def test_no_placement_and_several_areas_pools_the_supply():
    day = MaskedDay(DAY, (1,), (offer(),))
    sm = SupplyMap.of(("N", "S"), None, day)
    assert sm.pooled and sm.nodes == (POOL,) and sm.shares_for(None) == {POOL: 1.0} and sm.mode(day) == "aggregate"


def test_a_virtual_or_unavailable_row_does_not_pool_an_attributed_market():
    day = MaskedDay(DAY, (1,), (offer("A", area="N"), offer("V", virtual=True), offer("O", status="unavailable")))
    sm = SupplyMap.of(("N", "S"), None, day)
    assert not sm.pooled and sm.mode(day) == "attributed"
    assert sm.shares_for(None) == {}      # such a row has nowhere to go


def test_attribution_needs_no_placement():
    day = MaskedDay(DAY, (1,), (offer(area="N"),))
    sm = SupplyMap.of(("N", "S"), None, day)
    assert not sm.pooled and sm.mode(day) == "attributed" and sm.shares_for("N") == {"N": 1.0}


def test_one_area_without_placement_takes_the_supply():
    day = MaskedDay(DAY, (1,), (offer(),))
    sm = SupplyMap.of(("N",), None, day)
    assert not sm.pooled and sm.shares_for(None) == {"N": 1.0} and sm.mode(day) == "aggregate"


# ---- the aggregate curve --------------------------------------------------------------------------------------------
def test_the_aggregate_curve_is_the_horizontal_sum():
    a = MaskedOffer("A", 1, Curve(((100.0, 10.0),), "block"))
    b = MaskedOffer("B", 1, Curve(((50.0, 5.0), (150.0, 15.0)), "slope"))
    agg = aggregate_curve([a, b])
    assert agg.floor == 0.0
    # B flat at 5 up to 50 MW, then rising; A's 100 MW enters as a step at 10
    assert agg.curve.price(25.0) == pytest.approx(5.0)
    assert agg.curve.price(100.0) == pytest.approx(10.0)
    assert agg.top == pytest.approx(250.0)


def test_the_aggregate_cost_equals_the_sum_of_the_costs_at_every_mw():
    """Exactness on random stacks: the merged curve costs what the offers cost when filled in merit order."""
    rng = random.Random(4)
    for _ in range(25):
        offers = []
        for i in range(8):
            mw = sorted(rng.uniform(5, 200) for _ in range(3))
            pr = sorted(rng.uniform(0, 90) for _ in range(3))
            kind = rng.choice(["block", "slope"])
            offers.append(MaskedOffer(f"C{i}", 1, Curve(tuple(zip(mw, pr)), kind)))
        agg = aggregate_curve(offers)
        for q in np.linspace(1.0, agg.top - 1.0, 9):
            assert agg.curve.cost(0.0, float(q)) == pytest.approx(_merit_cost(offers, float(q)), abs=1e-5)


def _merit_cost(offers, q):
    """The least cost of `q` MW over the offers, by bisection on the price (independent of `aggregate_curve`)."""
    segs = [s for o in offers for s in o.curve.segments(o.floor, o.cap)]

    def at(p):
        out = 0.0
        for s in segs:
            out += min(max((p - s.price) / s.slope, 0.0), s.width) if s.slope > 1e-12 else (s.width if p >= s.price else 0.0)
        return out

    lo, hi = -1.0, 1000.0
    for _ in range(100):
        mid = (lo + hi) / 2
        lo, hi = (lo, mid) if at(mid) >= q else (mid, hi)
    total, left = 0.0, q
    for s in sorted(segs, key=lambda x: x.price):
        take = min(left, min(max((hi - s.price) / s.slope, 0.0), s.width) if s.slope > 1e-12 else (s.width if hi >= s.price else 0.0))
        if take > 0:
            total += s.area(take)
            left -= take
    return total + left * hi


def test_only_committed_offers_enter_and_floors_are_held():
    a = MaskedOffer("A", 1, Curve(((100.0, 10.0),), "block"), eco_min=40.0, eco_max=100.0)
    b = MaskedOffer("B", 1, Curve(((100.0, 50.0),), "block"))
    agg = aggregate_curve([a, b], on={("A", 0): True, ("B", 0): False})
    assert agg.floor == pytest.approx(40.0)
    assert agg.floor_cost == pytest.approx(400.0)
    assert agg.top == pytest.approx(100.0)
    assert agg.shifted().points[0][0] >= 40.0


def test_a_scaled_curve_keeps_its_prices():
    c = Curve(((100.0, 10.0), (200.0, 20.0)), "slope")
    assert scaled(c, 0.25).points == ((25.0, 10.0), (50.0, 20.0))
