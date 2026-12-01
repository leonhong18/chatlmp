"""Rule functions held to the tariff before any caller wires them in. Each
case is hand-solved, with its source: CAISO Tariff Sections 11 (as of 2026-07-22), 27, 30 and 39 (as of 2026-05-01).
"""
from __future__ import annotations

from datetime import date

import pytest

from chatlmp_caiso.market import MARKET
from chatlmp_caiso.rules import caps, mitigation, penalties, reader, reserves, settlement

DAY = date(2026, 10, 1)


# ---- the hourly real-time LAP price -------------------------------------------------------------------------------
def test_an_out_of_bounds_hourly_lap_price_is_recomputed_with_gross_deviation_weights():
    """Tariff 11.5.2.2 (Section 11 as of 2026-07-22): when the weighted price falls outside the hour's interval prices
    it "instead will be calculated based on a weighted average price with the weightings based on gross deviations
    (absolute value of each deviation)". FMM $50 ×4 with deviation 10 each, RTD $100 ×12 with deviation -2 each: the
    signed average is (4·10·50 + 12·(-2)·100) / (40 - 24) = -$25, below the $50 bound; with gross deviations it is
    (4·10·50 + 12·2·100) / (40 + 24) = 4,400 / 64 = $68.75. Clamping gave $50."""
    assert settlement.hourly_lap_price([50.0] * 4, [100.0] * 12, [10.0] * 4, [-2.0] * 12, DAY) == pytest.approx(68.75)


def test_an_in_bounds_hourly_lap_price_keeps_the_signed_weights():
    """FMM $50 ×4 at 10, RTD $100 ×12 at 5: (2,000 + 6,000) / 100 = $80, inside [$50, $100]."""
    assert settlement.hourly_lap_price([50.0] * 4, [100.0] * 12, [10.0] * 4, [5.0] * 12, DAY) == pytest.approx(80.0)


# ---- the real-time DCPA --------------------------------------------------------------------------------------------
def test_the_real_time_dcpa_counts_the_pivotal_suppliers_minimum_available_counter_flow():
    """Tariff 39.7.2.2(b) (Section 39 as of 2026-05-01): an RTM constraint is non-competitive "when the sum of the
    supply of counter-flow from all portfolios of potentially pivotal suppliers ... and the fringe supply ... is less
    than the demand for counter-flow", the pivotal supply being their minimum available capacity, (b)(ii). Portfolios
    A 300, B 200, C 100, D 50 MW; the three largest (`mitigation.dcpa.pivotal_portfolios`) are pivotal, D is the
    fringe; demand 100 MW. Day-ahead, 39.7.2.2(a): fringe 50 < 100, non-competitive. Real time with the pivotal
    suppliers' minimum available 40 + 20 + 0: 50 + 60 = 110 >= 100, competitive. The day-ahead test was applied to
    every process."""
    supply, demand = {"A": 300.0, "B": 200.0, "C": 100.0, "D": 50.0}, 100.0
    assert mitigation.dcpa_competitive(supply, demand, DAY, process="da") is False
    assert mitigation.dcpa_competitive(supply, demand, DAY, process="rtd",
                                       pivotal_minimum={"A": 40.0, "B": 20.0, "C": 0.0}) is True
    with pytest.raises(ValueError, match="minimum available"):
        mitigation.dcpa_competitive(supply, demand, DAY, process="fmm")


# ---- virtual bids are not under the soft cap -----------------------------------------------------------------------
def test_a_virtual_energy_bid_is_capped_at_the_hard_cap_not_the_soft_cap():
    """Tariff 39.6.1.1.1: "All Energy Bids, except for Virtual Bids or Bids for Non-Resource-Specific System Resources,
    are subject to the Soft Energy Bid Cap"; 30.7.12.5.2: Virtual Bids above the soft cap are accepted, above the Hard
    Energy Bid Cap rejected. A $1,500 virtual bid stays $1,500 (the energy type clipped it to $1,000); $2,500 is
    clipped to $2,000."""
    assert caps.clip(1500.0, "virtual", DAY) == 1500.0 and caps.clip(2500.0, "virtual", DAY) == 2000.0
    assert caps.clip(1500.0, "energy", DAY) == 1000.0


# ---- the energy shortage price under the hard cap, by market --------------------------------------------------------
def test_the_ifm_hard_cap_shortage_prices_at_the_hard_cap_and_only_the_rtm_uses_the_threshold_rule():
    """Tariff 27.4.3.3.3: in the IFM, cleared self-scheduled demand "is deemed to be willing to pay the Hard Energy Bid
    Cap price". 27.4.3.3.4 (RTM only): the highest-priced cleared economic bid, at least the soft cap, when the
    infeasibility is within the Constraint Relaxation Threshold (CAISO 233.7 MW), else the hard cap. A highest cleared
    bid of $1,200 and 100 MW short: IFM $2,000, RTM $1,200. The RTM rule was applied to every market."""
    assert penalties.energy_shortage_price(DAY, "hard", 1200.0, 100.0, "CISO", market="ifm") == 2000.0
    assert penalties.energy_shortage_price(DAY, "hard", 1200.0, 100.0, "CISO", market="rtm") == 1200.0
    assert penalties.energy_shortage_price(DAY, "hard", 1200.0, 300.0, "CISO", market="rtm") == 2000.0
    assert penalties.energy_shortage_price(DAY, "soft", market="ifm") == 1000.0


# ---- the ASMP ----------------------------------------------------------------------------------------------------------
def test_the_asmp_leaves_the_mileage_dual_out_of_the_capacity_price():
    """Tariff 27.1.2.3: the ASMP of a capacity product sums the shadow prices of the regional AS requirements it
    serves; mileage has its own clearing price (27.1.3, Regulation Mileage Clearing Price). Reg-up capacity dual $5 in
    the Expanded System Region and a mileage dual $3: the capacity ASMP is $5 (it was $8)."""
    duals = {"reg_up.min.as_expanded_system": 5.0, "reg_up.mileage": 3.0}
    assert reserves.asmp(MARKET, "reg_up", duals, region="as_expanded_system") == pytest.approx(5.0)


def test_the_asmp_of_a_region_sums_only_the_requirements_over_it_and_its_parents():
    """Spin duals: Expanded System $2, System $1, Sub-Region $4. A resource in the System Region (outside every
    Sub-Region) is paid 2 + 1 = $3; one in a Sub-Region 2 + 1 + 4 = $7; one only in the Expanded System Region (an
    intertie) $2. With no region the sum was $7 for everyone."""
    duals = {"spin.min.as_expanded_system": 2.0, "spin.min.as_system": 1.0, "spin.min.as_sub_region": 4.0}
    assert reserves.asmp(MARKET, "spin", duals, region="as_system") == pytest.approx(3.0)
    assert reserves.asmp(MARKET, "spin", duals, region="as_sub_region") == pytest.approx(7.0)
    assert reserves.asmp(MARKET, "spin", duals, region="as_expanded_system") == pytest.approx(2.0)
