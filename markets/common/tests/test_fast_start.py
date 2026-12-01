"""Fast-start pricing transforms (clearing/fast_start.py): the SPP and PJM composite-offer worked examples, the
eligibility rules, composite offers and integer relaxation in a pricing run, MISO's ELMP (a fast-start unit sets the
price at its amortized cost), the offline price-setting flag, and proxy offers. Synthetic toys only."""
from __future__ import annotations

import pytest

from chatlmp_markets.clearing import AreaSpec, Curve, Node, Offer, Problem, Row, Segment, ThreePart
from chatlmp_markets.clearing.fast_start import (Amortization, Eligibility, FastStartError, FastStartPricing,
                                                 FastStartUnit, ProxyOffers, composite, composite_offer)
from chatlmp_markets.clearing.runs import Chain, RunContext
from chatlmp_markets.model import PenaltyClass, Run

# ---- the amortization rules of three markets ------------------------------------------------------------------
SPP_DA = Amortization("interval", interval_min=60, no_load="per_mw_run", no_load_after_run=False)
SPP_RT = Amortization("interval", interval_min=5, no_load="per_mw_run", no_load_after_run=False)
PJM_RT = Amortization("twelfth_hour", floor_min=5)
PJM_DA = Amortization("hour", fixed_min=60)
MISO = Amortization("hour")
PJM_ELIG = Eligibility(60, 60)
SPP_ELIG = Eligibility(10, 60, with_notification=False, market_committed_only=True)
MISO_ELIG = Eligibility(60, 60, offline_max_start_min=10)

# The IMP §3.1.1 example unit: Start-Up Offer $100, No-Load Offer $50, Maximum Economic Capacity Operating Limit
# 10 MW, a flat Energy Offer Curve of $15, Minimum Run Time 26 minutes.
EXAMPLE = FastStartUnit("fsr", start_min=10, min_run_min=26, startup=100.0, no_load=50.0, eco_max=10.0)
EXAMPLE_OFFER = Offer("fsr", "n", Curve.blocks([(10, 15.0)]),
                      three_part=ThreePart(startup=100.0, no_load=50.0, min_mw=0.0))


def test_spp_imp_3_1_1_worked_example_day_ahead_30():
    """IMP §3.1.1, DA: one 1-hour interval meets the 26-minute run time; $100/(10 MW × 1 h) = $10, $50/(10 MW × 1/1)
    = $5; composite $15 + $10 + $5 = $30/MWh."""
    assert SPP_DA.run_minutes(26) == 60
    assert SPP_DA.adders(100, 50, 10, 26) == pytest.approx((10.0, 5.0))
    c = composite(EXAMPLE, EXAMPLE_OFFER, SPP_DA)
    assert 15 + c.adder == pytest.approx(30.0)


def test_spp_imp_3_1_1_worked_example_real_time_45():
    """IMP §3.1.1, RTBM: six 5-minute intervals meet the run time (6/12 h); $100/(10 MW × 6/12 h) = $20,
    $50/(10 MW × 6/12) = $10; composite $15 + $20 + $10 = $45/MWh."""
    assert SPP_RT.run_minutes(26) == 30
    assert SPP_RT.adders(100, 50, 10, 26) == pytest.approx((20.0, 10.0))
    off = composite_offer(EXAMPLE_OFFER, composite(EXAMPLE, EXAMPLE_OFFER, SPP_RT).adder, relax="min_to_zero")
    assert [s.price for s in off.pieces()] == pytest.approx([45.0])
    assert off.lo == 0.0 and off.three_part.startup == 0.0 and off.three_part.no_load == 0.0
    # "the application of the composite begins with the commitment interval and extends through the Minimum Run
    # Time": the sixth interval (25 minutes in) still has it, the seventh (30 minutes in) has neither adder
    assert SPP_RT.adders(100, 50, 10, 26, elapsed_min=25) == pytest.approx((20.0, 10.0))
    assert SPP_RT.adders(100, 50, 10, 26, elapsed_min=30) == (0.0, 0.0)


def test_pjm_m11_2_7_1_composite_energy_offer():
    """PJM M11 §2.7.1 and OA Sch.1 §2.4 (rule text; the manual gives no numeric example, so this is the rule on the
    SPP example's unit): start-up over economic max × minimum run time rounded up to a twelfth of an hour, only during
    that time; no-load over economic max, in every interval."""
    # 26 minutes round up to 30 (6/12 h): $100/(10 × 0.5) = $20; $50/10 = $5; composite $15 + $20 + $5 = $40
    assert PJM_RT.run_minutes(26) == 30
    assert PJM_RT.adders(100, 50, 10, 26) == pytest.approx((20.0, 5.0))
    assert 15 + composite(EXAMPLE, EXAMPLE_OFFER, PJM_RT).adder == pytest.approx(40.0)
    # after the minimum run time the start-up leaves the composite; the no-load stays ("pool-scheduled")
    assert PJM_RT.adders(100, 50, 10, 26, elapsed_min=30) == pytest.approx((0.0, 5.0))
    # a run time under 5 minutes counts as 5, and the start-up is added to the first interval only
    assert PJM_RT.adders(100, 50, 10, 3) == pytest.approx((100 / (10 * 5 / 60), 5.0))
    assert PJM_RT.adders(100, 50, 10, 3, elapsed_min=5) == pytest.approx((0.0, 5.0))
    # day ahead (M11 §5.2.7.2) the minimum run time is set to one hour: $10 + $5 → $30
    assert PJM_DA.adders(100, 50, 10, 26) == pytest.approx((10.0, 5.0))
    # the emergency maximum replaces the economic maximum when PJM declares emergency procedures
    u = FastStartUnit("fsr", 10, 26, startup=100.0, no_load=50.0, eco_max=10.0, emergency_max=12.0)
    c = composite(u, EXAMPLE_OFFER, PJM_RT, emergency=True)
    assert (c.startup, c.no_load) == pytest.approx((100 / 6, 50 / 12))


def test_pjm_composite_cap_adjusts_start_up_then_no_load_down_by_the_excess():
    """M11 §2.7.4-2.7.5: a composite above $2,000 has its amortized start-up, then its no-load, adjusted down by the
    excess, so it lands at the cap: the rule cuts only the excess, not the whole start-up ($2,015 → $1,995)."""
    def at(price):
        o = Offer("fsr", "n", Curve.blocks([(10, price)]), three_part=ThreePart(100.0, 50.0, 0.0))
        return composite(EXAMPLE, o, PJM_RT, cap=2000.0)

    assert at(1970).dropped == () and at(1970).adder == 25.0 and at(1970).cut == 0.0   # 1970 + 25 = 1995
    c = at(1990)                                                                       # 2015: $15 off the start-up
    assert c.dropped == () and (c.startup, c.no_load, c.cut) == pytest.approx((5.0, 5.0, 15.0))
    c = at(1999)                                                                       # 2024: $20, then $4 of no-load
    assert c.dropped == ("startup",) and (c.startup, c.no_load, c.cut) == pytest.approx((0.0, 1.0, 24.0))
    assert 1999 + c.adder == pytest.approx(2000.0)
    # with the components kept (the package's screen passed), the composite is clipped to the cap
    o = Offer("fsr", "n", Curve.blocks([(10, 1990.0)]), three_part=ThreePart(100.0, 50.0, 0.0))
    c = composite(EXAMPLE, o, PJM_RT, cap=2000.0, cap_drop=())
    assert c.adder == 25.0
    assert [s.price for s in composite_offer(o, c.adder, relax="integer", cap=2000.0).pieces()] == [2000.0]


def test_eligibility_rules():
    ok = FastStartUnit("u", start_min=40, min_run_min=60, notification_min=20)
    assert PJM_ELIG.online(ok)                                                  # 20 + 40 = 60 min
    assert not PJM_ELIG.online(FastStartUnit("u", 45, 60, notification_min=20))  # 65 min
    assert not PJM_ELIG.online(FastStartUnit("u", 10, 61))
    assert not PJM_ELIG.online(FastStartUnit("u", 10, 30, self_scheduled=True))
    assert not PJM_ELIG.online(FastStartUnit("u", 10, 30, excluded=True))       # pseudo-tie, dynamic schedule, ...
    assert not PJM_ELIG.offline(ok)                                              # PJM: offline units never enter
    # SPP: start-up ≤ 10 min, minimum run ≤ 60 min, committed by SPP
    assert SPP_ELIG.online(FastStartUnit("u", 10, 60, notification_min=30))
    assert not SPP_ELIG.online(FastStartUnit("u", 11, 60))
    assert not SPP_ELIG.online(FastStartUnit("u", 5, 30, market_committed=False))
    # MISO: offline units starting within 10 minutes and not fuel-limited
    assert MISO_ELIG.offline(FastStartUnit("u", 10, 60))
    assert not MISO_ELIG.offline(FastStartUnit("u", 12, 60))
    assert not MISO_ELIG.offline(FastStartUnit("u", 8, 60, fuel_limited=True))
    assert MISO.run_hours(61) == 2.0 and MISO.run_hours(60) == 1.0
    # a zero run time is met by the commitment interval itself
    assert MISO.run_hours(0) == 1.0 and SPP_RT.run_minutes(0) == 5 and PJM_RT.run_minutes(0) == 5
    with pytest.raises(FastStartError):
        Amortization().adders(100, 0, 10, 0)


def flat(pieces) -> list[float]:
    return [x for s in pieces for x in (s.width, s.price, s.slope)]


# ---- in a pricing run -------------------------------------------------------------------------------------------
def ct_problem(load: float, hours: float = 1.0, ct_status: str = "free") -> Problem:
    """A base unit (100 MW at $10) and the example fast-start unit with a 5 MW minimum (10 MW at $15)."""
    p = Problem(hours=hours)
    p.add_area("A")
    p.add_node(Node("n", "A", load=load))
    p.add_offer(Offer("base", "n", Curve.blocks([(100, 10.0)])))
    p.add_offer(Offer("fsr", "n", Curve.blocks([(10, 15.0)]),
                      three_part=ThreePart(startup=100.0, no_load=50.0, min_mw=5.0, status=ct_status)))
    return p


def two_runs(transform, *, integers="relaxed"):
    runs = [Run("dispatch", "dispatch", (), "none", "free", None, set()),
            Run("pricing", "pricing", ("fs",), "none", integers, "dispatch", {"lmp"})]
    return Chain(runs, transforms={"fs": transform}, tables={"none": None})


def test_pjm_pricing_run_prices_at_the_composite_offer():
    """PJM: the pricing run relaxes the eligible unit's commitment to [0, 1] at its composite offer ($40 in real
    time); the dispatch run's MW stand, and its own price is the incremental $15."""
    fs = FastStartPricing((EXAMPLE,), PJM_ELIG, "composite", PJM_RT)
    res = two_runs(fs).solve(ct_problem(107.0, hours=5 / 60))
    assert res.ok
    assert res.quantities.dispatch == pytest.approx({"base": 100.0, "fsr": 7.0})
    assert res["dispatch"].lam["A"] == pytest.approx(15.0)
    assert res["pricing"].lam["A"] == pytest.approx(40.0)
    assert res.prices()["n"]["lmp"] == pytest.approx(40.0)
    assert res.notes["pricing"]["fast_start"]["fsr"]["adder"] == pytest.approx(25.0)
    assert res["pricing"].info["priced_on_source"]
    # day ahead the run time is an hour: $15 + $10 + $5
    res = two_runs(FastStartPricing((EXAMPLE,), PJM_ELIG, "composite", PJM_DA)).solve(ct_problem(107.0))
    assert res.prices()["n"]["lmp"] == pytest.approx(30.0)


def test_composite_on_a_sloped_curve_in_the_pricing_run():
    """A sloped curve is cut afresh in the pricing run once its prices change: at 7 MW the composite is
    $15 + $1/MW × 7 + $25 = $47 (within the cutter's $0.01)."""
    p = ct_problem(107.0, hours=5 / 60)
    p.offers["fsr"] = Offer("fsr", "n", Curve(((0, 15.0), (10, 25.0))),
                            three_part=ThreePart(startup=100.0, no_load=50.0, min_mw=5.0))
    res = two_runs(FastStartPricing((EXAMPLE,), PJM_ELIG, "composite", PJM_RT)).solve(p)
    assert res["dispatch"].lam["A"] == pytest.approx(22.0, abs=0.01)
    assert res.prices()["n"]["lmp"] == pytest.approx(47.0, abs=0.01)
    assert "pricing: fine" in res["pricing"].info["passes"]


def test_pjm_unit_not_committed_in_dispatch_stays_off():
    """M11 §2.1: "Resources cannot be committed in the pricing run if they were not committed in the dispatch run"."""
    fs = FastStartPricing((EXAMPLE,), PJM_ELIG, "composite", PJM_RT)
    res = two_runs(fs).solve(ct_problem(95.0, hours=5 / 60))
    assert res.quantities.commitment["fsr"] == 0
    assert res["pricing"].dispatch["fsr"] == 0.0
    assert res.prices()["n"]["lmp"] == pytest.approx(10.0)


def test_spp_pricing_run_composite_and_minimum_to_zero():
    """SPP: the SPP-committed FSR keeps its commitment, its minimum goes to 0 MW and it prices at $45 in RTBM; a
    self-committed FSR is excluded and the price stays at its incremental offer."""
    fs = FastStartPricing((EXAMPLE,), SPP_ELIG, "composite", SPP_RT, relax="min_to_zero")
    res = two_runs(fs, integers="fixed").solve(ct_problem(107.0, hours=5 / 60))
    assert res.prices()["n"]["lmp"] == pytest.approx(45.0)
    assert res["pricing"].commitment == {"fsr": 1}
    self_committed = FastStartUnit("fsr", 10, 26, startup=100.0, no_load=50.0, eco_max=10.0, market_committed=False)
    fs = FastStartPricing((self_committed,), SPP_ELIG, "composite", SPP_RT, relax="min_to_zero")
    res = two_runs(fs, integers="fixed").solve(ct_problem(107.0, hours=5 / 60))
    assert res.prices()["n"]["lmp"] == pytest.approx(15.0)
    assert res.notes["pricing"]["fast_start"]["fsr"] == {"eligible": False}


def test_composite_on_a_sloped_curve_keeps_the_slope():
    o = Offer("u", "n", Curve(((0, 20.0), (10, 30.0))), three_part=ThreePart(0.0, 0.0, 4.0))
    new = composite_offer(o, 5.0, relax="integer")
    assert new.three_part.status == "relaxed" and new.lo == 4.0
    assert flat(new.pieces()) == pytest.approx([6.0, 29.0, 1.0])
    assert new.three_part.min_energy == pytest.approx(o.curve.cost(0, 4) + 5.0 * 4)
    capped = composite_offer(o, 5.0, relax="min_to_zero", cap=32.0)
    # split where 25 + s reaches the cap
    assert flat(capped.pieces()) == pytest.approx([7.0, 25.0, 1.0, 3.0, 32.0, 0.0])


# ---- MISO: ELMP ---------------------------------------------------------------------------------------------------
def elmp_problem(load: float, ct2_status="free", price_cap=None) -> Problem:
    p = Problem()
    p.add_area(AreaSpec("A", price_cap=price_cap))
    p.add_node(Node("n", "A", load=load))
    p.add_offer(Offer("base", "n", Curve.blocks([(100, 30.0)])))
    # a fast-start CT: 20–100 MW at $40, no-load $500/h, start-up $1,000, minimum run 2 h (N = 2)
    p.add_offer(Offer("ct", "n", Curve.blocks([(100, 40.0)]),
                      three_part=ThreePart(startup=1000.0, no_load=500.0, min_mw=20.0)))
    return p


CT = FastStartUnit("ct", start_min=10, min_run_min=120)
ELMP = FastStartPricing((CT,), Eligibility(60, 180), "commitment", MISO)


def test_miso_elmp_fast_start_sets_price_at_its_amortized_cost():
    """MISO's ELMP (BPM-002 Att. B §7.1.2, §7.2.1): the CT is needed for 30 MW. The dispatch (SCED) prices at its
    $40 incremental offer; ELMP relaxes its commitment to a continuous 0–1 variable costing start-up/N + no-load per
    hour, so it runs at u = 0.3 and sets the price at its amortized cost: $40 + ($1,000/2 + $500)/100 MW = $50."""
    res = two_runs(ELMP).solve(elmp_problem(130.0))
    assert res["dispatch"].commitment == {"ct": 1}
    assert res["dispatch"].lam["A"] == pytest.approx(40.0)
    assert res.prices()["n"]["lmp"] == pytest.approx(50.0)
    assert res["pricing"].commitment_level["ct"] == pytest.approx(0.3)   # "Fast Start Resource Partial Commitment"
    assert res.quantities.dispatch == pytest.approx({"base": 100.0, "ct": 30.0})
    assert res.notes["pricing"]["fast_start"]["ct"]["hourly"] == pytest.approx(1000.0)


def test_miso_elmp_offline_flag():
    """An open question, so a stated flag: an offline fast-start unit enters ELMP under a shortage only when the flag
    says so. The CT's start-up is too dear for the dispatch MIP to cover a 5 MW shortage priced at $1,000; in ELMP its
    amortized cost is $20,000/1 h/50 MW + $40 = $440/MWh, below the shortage price."""
    def problem():
        p = Problem()
        p.add_area(AreaSpec("A", price_cap=1000.0))
        p.add_node(Node("n", "A", load=105.0))
        p.add_offer(Offer("base", "n", Curve.blocks([(100, 30.0)])))
        p.add_offer(Offer("ct", "n", Curve.blocks([(50, 40.0)]), three_part=ThreePart(startup=20000.0)))
        return p

    unit = FastStartUnit("ct", start_min=8, min_run_min=60)
    with pytest.raises(FastStartError, match="state offline=True or False"):
        FastStartPricing((unit,), MISO_ELIG, "commitment", MISO)
    res = two_runs(FastStartPricing((unit,), MISO_ELIG, "commitment", MISO, offline=False)).solve(problem())
    assert res["dispatch"].commitment == {"ct": 0} and res["dispatch"].shortage["A"] == pytest.approx(5.0)
    assert res.prices()["n"]["lmp"] == pytest.approx(1000.0)
    res = two_runs(FastStartPricing((unit,), MISO_ELIG, "commitment", MISO, offline=True)).solve(problem())
    assert res.notes["pricing"]["fast_start"]["ct"]["mode"] == "offline"
    assert res.prices()["n"]["lmp"] == pytest.approx(440.0)
    assert res.quantities.dispatch["ct"] == 0.0  # MW stay the dispatch run's


def test_offline_gsf_rule():
    """Without a shortage, an offline unit enters for a violated constraint where its |GSF| ≥ 6%."""
    p = Problem()
    p.add_area("A")
    for n, load in (("a", 0.0), ("b", 80.0), ("c", 0.0)):
        p.add_node(Node(n, "A", load=load))
    p.add_offer(Offer("g", "a", Curve.blocks([(200, 10.0)])))
    p.add_offer(Offer("ct", "c", Curve.blocks([(50, 40.0)]), three_part=ThreePart(startup=1e6, status="off")))
    vrl = PenaltyClass("vrl", ((0, 500.0),), "margin_mw")
    from chatlmp_markets.clearing import SolveOptions

    def source(sf):
        q = p.copy()
        q.add_row(Row("line", {"a": 1.0, "c": sf}, 50.0, penalty="vrl"))
        return q, q.solve(SolveOptions(classes=[vrl]))

    unit = FastStartUnit("ct", 8, 60)
    fs = FastStartPricing((unit,), MISO_ELIG, "commitment", MISO, offline=True)
    q, s = source(0.07)
    assert s.violation["line"] == pytest.approx(30.0)
    assert fs.offline_allowed(q, unit, s)
    q, s = source(0.05)
    assert not fs.offline_allowed(q, unit, s)
    assert FastStartPricing((unit,), MISO_ELIG, "commitment", MISO, offline=True,
                            offline_rule="always").offline_allowed(q, unit, s)


def test_fast_start_transform_refuses_a_free_commitment():
    fs = FastStartPricing((CT,), Eligibility(60, 180), "commitment", MISO)
    ctx = RunContext(Run("r", "dispatch", (), "t", "free", None, set()), None, {}, elmp_problem(130.0))
    with pytest.raises(FastStartError, match="free"):
        fs(elmp_problem(130.0), ctx)


# ---- proxy offers -------------------------------------------------------------------------------------------------
def test_proxy_offers_price_the_emergency_range_at_the_floor():
    """MISO emergency pricing: the emergency range (80–100 MW, offered at $200) is priced at a $500 proxy floor in the
    pricing run; the economic range is untouched."""
    p = Problem()
    p.add_area("A")
    p.add_node(Node("n", "A", load=190.0))
    p.add_offer(Offer("base", "n", Curve.blocks([(100, 20.0)])))
    p.add_offer(Offer("u", "n", Curve.blocks([(80, 50.0), (20, 200.0)])))
    runs = [Run("d", "dispatch", (), "none", "free", None, set()),
            Run("p", "pricing", ("proxy",), "none", "fixed", "d", {"lmp"})]
    res = Chain(runs, transforms={"proxy": ProxyOffers({"u": 80.0}, 500.0, 2000.0)}, tables={"none": None}).solve(p)
    assert res["d"].lam["A"] == pytest.approx(200.0)
    assert res.prices()["n"]["lmp"] == pytest.approx(500.0)
    # a sloped emergency range crossing the floor is split where it crosses
    o = Offer("s", "n", Curve(((0, 50.0), (80, 50.0), (80, 400.0), (100, 600.0))))
    q = Problem()
    q.add_area("A")
    q.add_node(Node("n", "A"))
    q.add_offer(o)
    ProxyOffers({"s": 80.0}, 500.0)(q, RunContext(runs[1], None, {}, q))
    assert flat(q.offers["s"].pieces()) == pytest.approx([80.0, 50.0, 0.0, 10.0, 500.0, 0.0, 10.0, 500.0, 10.0])
    assert isinstance(q.offers["s"].pieces()[0], Segment)
