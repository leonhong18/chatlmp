"""The fundamental-stack gate: a fundamental-mode toy in which a known synthetic stack is recovered from its
public-style inputs, and whose provenance marks every inferred input as inferred.

The hidden stack is written below as a literal, by hand, not computed from the inputs:

    fixed      nuclear 5000 MW
    wind         800 MW at $0
    hydro       2000 MW at $4
    gas CC      3000 MW at 7.0 × $3 + $3   = $24
    imports     1000 MW from $32 + $2      = $34, rising $0.01 per MW to $44
    peaker      1500 MW at 10.5 × $3 + $5  = $36.5
    oil          500 MW at 9.8 × $14 + $4  = $141.2
    exports      800 MW bid from $32 − $2  = $30, falling $0.01 per MW to $22
"""
from __future__ import annotations

import pytest

from chatlmp_markets.backcast.fundamental import (FundamentalError, IntertieModel, PublishedOutput, Sourced,
                                                  ThermalTranche, build_stack, inferred, published)

HUB = "public gas hub"
FLEET = "public fleet list"
OUTPUT = "published generator output"
TIES = "published tie limits"
FUELS = {"gas": published(3.0, HUB), "oil": published(14.0, "public oil benchmark")}
THERMAL = [
    ThermalTranche("cc", "gas", published(3000, FLEET), inferred(7.0, "technology default"), inferred(3.0)),
    ThermalTranche("peaker", "gas", published(1500, FLEET), inferred(10.5), inferred(5.0)),
    ThermalTranche("oil", "oil", published(500, FLEET), inferred(9.8), inferred(4.0)),
]
OUTPUTS = [
    PublishedOutput("nuclear", "nuclear", published(5000, OUTPUT)),
    PublishedOutput("wind", "wind", published(800, OUTPUT), inferred(0.0, "zero marginal cost")),
    PublishedOutput("hydro", "hydro", published(2000, OUTPUT), inferred(4.0, "opportunity cost")),
]
TIE = IntertieModel("ny", published(32.0, "neighbour's day-ahead price"), inferred(2.0), published(1000, TIES),
                    published(800, TIES), inferred(0.01))

# the known stack: (piece, MW, start price, slope)
TRUTH = [("wind", 800, 0.0, 0.0), ("hydro", 2000, 4.0, 0.0), ("cc", 3000, 24.0, 0.0), ("ny:import", 1000, 34.0, 0.01),
         ("peaker", 1500, 36.5, 0.0), ("oil", 500, 141.2, 0.0)]


@pytest.fixture(scope="module")
def stack():
    return build_stack(THERMAL, OUTPUTS, [TIE], FUELS)


def balance(price: float) -> float:
    """Supply minus demand-side MW at `price`, by the literal stack (no solver)."""
    supply = 5000.0
    for _, mw, start, slope in TRUTH:
        if price >= start:
            supply += min(mw, (price - start) / slope) if slope > 0 else mw
    export = max(0.0, min(800.0, (30.0 - price) / 0.01))
    return supply - export


def oracle(demand: float) -> float:
    lo, hi = -500.0, 500.0
    for _ in range(200):
        mid = 0.5 * (lo + hi)
        if balance(mid) >= demand:
            hi = mid
        else:
            lo = mid
    return 0.5 * (lo + hi)


def test_the_stack_is_recovered_in_order(stack):
    got = [(p.id, p.mw, p.price, p.slope) for p in stack.pieces if p.side == "supply"]
    assert [g[0] for g in got] == [t[0] for t in TRUTH]
    for g, t in zip(got, TRUTH):
        assert g[1:] == pytest.approx(t[1:])


def test_the_published_output_without_a_price_is_a_fixed_block(stack):
    assert [(f.id, f.mw) for f in stack.fixed] == [("nuclear", 5000)]


def test_the_export_side_of_the_intertie_is_a_falling_bid(stack):
    bid = next(p for p in stack.pieces if p.side == "demand")
    assert (bid.id, bid.price, bid.price_at(800)) == ("ny:export", 30.0, pytest.approx(22.0))


def test_the_supply_curve_steps(stack):
    curve = stack.supply_curve()
    assert curve[0] == (5800.0, 0.0, "wind")
    assert curve[3] == (11800.0, pytest.approx(44.0), "ny:import")
    assert curve[-1][0] == 13800.0


@pytest.mark.parametrize("demand, want", [
    (6900.0, 4.0),    # 5000 + 800 and hydro 1900 of 2000: exports at $30 and below all clear, so demand is 7700
    (13000.0, 41.0),  # 10800 thermal and below, peaker 1500, imports 700: 34 + 0.01·700
    (9500.0, 24.0),   # CC marginal: exports clear only below $24, nothing at $22–$30 above it
])
def test_the_clearing_price_matches_hand_worked_prices(stack, demand, want):
    # within a cent: at 13,000 MW the sloped import curve sets the price, and the LP prices it at the midpoint of the
    # core's $0.01 cut (documented in the module), so $41.00 comes back as $40.995
    assert stack.clear(published(demand, "market demand")).price == pytest.approx(want, abs=0.01)


@pytest.mark.parametrize("demand", [6000.0, 7500.0, 8500.0, 10000.0, 11500.0, 12000.0, 13000.0, 13200.0, 13500.0])
def test_the_stack_clears_where_the_literal_stack_says(stack, demand):
    assert stack.clear(published(demand, "market demand")).price == pytest.approx(oracle(demand), abs=0.02)


def test_the_marginal_piece_is_named(stack):
    assert stack.clear(published(13000, "market demand")).marginal == "ny:import"
    assert stack.clear(published(9500, "market demand")).marginal == "cc"


# ---- provenance -------------------------------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def result(stack):
    return stack.clear(published(13000, "market demand"))


def test_every_inferred_input_is_marked_inferred(result):
    want = {"cc.heat_rate", "cc.vom", "peaker.heat_rate", "peaker.vom", "oil.heat_rate", "oil.vom",
            "cc.availability", "peaker.availability", "oil.availability", "wind.price", "hydro.price",
            "ny:import.hurdle", "ny:import.slope", "ny:export.hurdle", "ny:export.slope"}
    assert set(result.inferred) == want
    for k in want:
        assert result.provenance[k].basis == "inferred"


def test_a_published_input_is_not_marked_inferred(result):
    assert result.provenance["cc.fuel_price"].basis == "published"
    assert result.provenance["cc.fuel_price"].source == HUB
    assert result.provenance["nuclear.output"].basis == "published"
    assert result.provenance["ny:import.neighbour_price"].basis == "published"
    assert result.provenance["demand.mw"].basis == "published"
    assert not (set(result.inferred) & {"cc.fuel_price", "nuclear.output", "cc.capacity", "demand.mw"})


def test_the_price_of_a_fundamental_model_is_always_inferred(result):
    assert result.basis == "inferred"
    all_published = build_stack([ThermalTranche("t", "gas", published(100, FLEET), published(7.0, "a test sheet"),
                                                published(1.0, "a test sheet"), published(1.0, "a test sheet"))],
                                [], [], {"gas": published(3.0, HUB)})
    r = all_published.clear(published(50, "market demand"))
    assert r.inferred == () and r.basis == "inferred"


def test_a_piece_is_inferred_when_any_input_is(stack):
    by = {p.id: p for p in stack.pieces}
    assert by["cc"].basis == "inferred"       # published fuel and capacity, inferred heat rate


def test_a_piece_with_only_published_inputs_is_published():
    p = build_stack([], [PublishedOutput("w", "wind", published(10, OUTPUT), published(0.0, "a test sheet"))], [], {})
    assert p.pieces[0].basis == "published"


def test_the_intertie_is_inferred_even_from_published_inputs():
    tie = IntertieModel("t", published(30.0, "neighbour"), published(1.0, "a tariff"), published(10, TIES),
                        published(10, TIES), published(0.0, "a tariff"))
    pieces = build_stack([], [], [tie], {}).pieces
    assert {p.basis for p in pieces} == {"inferred"}


def test_an_unlabelled_number_is_inferred():
    s = Sourced(5.0)
    assert s.basis == "inferred" and s.inferred and s.source is None


def test_a_published_number_must_name_its_source():
    with pytest.raises(FundamentalError, match="source"):
        Sourced(5.0, "published")


def test_a_default_vom_and_availability_count_as_inferred():
    r = build_stack([ThermalTranche("t", "gas", published(100, FLEET), published(7.0, "a test sheet"))], [], [],
                    {"gas": published(3.0, HUB)}).clear(published(50, "market demand"))
    assert set(r.inferred) == {"t.vom", "t.availability"}


def test_an_inferred_demand_is_marked_inferred(stack):
    r = stack.clear(inferred(13000, "a load forecast"))
    assert r.provenance["demand.mw"].basis == "inferred" and "demand.mw" in r.inferred


def test_the_flat_row_says_what_it_is(result):
    row = result.row()
    assert row["basis"] == "inferred" and row["n_inferred"] == len(result.inferred)
    assert row["price"] == pytest.approx(41.0, abs=0.01)


# ---- refusals and edges -----------------------------------------------------------------------------------------------
def test_a_tranche_with_no_fuel_price_is_refused():
    with pytest.raises(FundamentalError, match="no price for fuel 'gas'"):
        build_stack(THERMAL[:1], [], [], {"coal": published(2.0, "x")})


def test_availability_scales_the_capacity():
    t = ThermalTranche("t", "gas", published(100, FLEET), inferred(7.0), availability=published(0.6, "published outages"))
    assert build_stack([t], [], [], {"gas": published(3.0, HUB)}).pieces[0].mw == pytest.approx(60.0)


@pytest.mark.parametrize("bad", [dict(availability=inferred(1.5)), dict(capacity=inferred(-1.0))])
def test_bad_values_are_refused(bad):
    args = dict(id="t", fuel="gas", capacity=published(10, FLEET), heat_rate=inferred(7.0)) | bad
    with pytest.raises(FundamentalError):
        ThermalTranche(**args)


def test_surplus_with_a_price_floor_clears_at_the_floor():
    s = build_stack([], [PublishedOutput("n", "nuclear", published(100, OUTPUT))], [], {})
    assert s.clear(published(50, "market demand"), price_floor=-100.0).price == pytest.approx(-100.0)
    assert not s.clear(published(50, "market demand")).ok


def test_shortage_with_a_price_cap_clears_at_the_cap():
    s = build_stack([ThermalTranche("t", "gas", published(10, FLEET), inferred(7.0))], [], [], {"gas": published(3.0, HUB)})
    assert s.clear(published(50, "market demand"), price_cap=2000.0).price == pytest.approx(2000.0)


def test_no_market_number_lives_in_the_module():
    """Heat rates, hurdles and price limits come in as arguments."""
    from pathlib import Path

    import chatlmp_markets.backcast.fundamental as f

    text = Path(f.__file__).read_text()
    code = text[text.index('Basis = Literal'):]
    for needle in ("10.5", "2000", "IESO", "NYISO"):
        assert needle not in code, needle
