"""Hand-solved rule cases for the three-pass what-if (`rules.passes`), the intertie clip and the offer floors.

Each test works its answer out by hand from the public rule it cites (document, section, page) and checks the code
against it. Sources:

- MR = IESO Renewed Market Rules, Chapter 7 (Issue 3.0, 2025-12-03) and its Appendices (Issue 3.0, 2026-04-01).
- MM 4.3 = IESO Market Manual 4.3, Operation of the Real-Time Market (Issue 5.0, 2026-07-14), Appendix A.
- MM 4.1 = IESO Market Manual 4.1, Submitting Dispatch Data in the Physical Markets (Issue 6.0, 2026-09-09).

The rule wording quoted and the table values restated here are IESO content, not licensed under the Apache License 2.0
(this package's NOTICE); they stay under IESO's Terms of Use:
Copyright © 2004-2026 Independent Electricity System Operator, all rights reserved. This information is subject to
the Terms of Use set out in the IESO’s website (www.ieso.ca)
"""
from __future__ import annotations

import math
from datetime import date, datetime, timezone

import pytest
from chatlmp_markets.clearing import (AreaSpec, Bid, Curve, Demand, DemandCurve, Node, Offer, Problem, ReserveOffer,
                                      ReserveRequirement)

from chatlmp_ieso import market
from chatlmp_ieso.rules import caps, interchange, passes

DAY = date(2026, 11, 8)
WHEN = datetime(2026, 11, 8, 18, tzinfo=timezone.utc)  # hour-ending 13 EST
HOURLY = {"xasi.export": 3000.0, "xasi.import": 400.0}
NISL_PEN = 500.0  # penalties.pric.nisl: MM 4.3 App. A Table A-2 (p.80), "NISL $500/MWh"
INTERTIES = ("XA.ALPHAPORT_XASI:LMP", "XB.BRAVOPORT_XBSI:LMP")  # invented: a real Market reads them from your files


@pytest.fixture(scope="module")
def m(table):
    return market.build(DAY, table, interties=INTERTIES)


# ---- Pass 3's pricing run prices on the offers its scheduling run cleared ---------------------------------
def test_pass_three_prices_on_the_mitigated_offers(m, table):
    """MR App. 7.5 s.21.1.1 (Chapter 7-162): the DAM Pricing algorithm uses the dispatch data with "reference level
    values for resources subject to section 21.2.2", the same mitigated data as the DAM Scheduling algorithm (s.20.1.1,
    s.20.2.2, Chapter 7-160); s.9.3.1 (Chapter 7-102): a pricing run solves the scheduling run's problem with the
    commitments fixed.

    Hand: one bus; g0 offers 100 MW at C$20, g1 300 MW at C$500; 150 MW of demand, so g1 is marginal. The what-if
    mitigates g1 to C$50: both Pass 3 runs clear g1 at C$50, the LMP is C$50 (inside [-C$100, C$2,000], no clip)."""
    def problem():
        p = Problem()
        p.add_area(AreaSpec("ONT"))
        p.add_node(Node("n1", "ONT"))
        p.add_offer(Offer("g0", "n1", Curve(((100.0, 20.0),), "block")))
        p.add_offer(Offer("g1", "n1", Curve(((300.0, 500.0),), "block")))
        return p

    d = Demand(fixed={"n1": 150.0})
    as_offered = passes.run_dam(m, table, DAY, problem(), forecast_avg=d, forecast_peak=d)
    assert as_offered.prices["n1"]["lmp"] == pytest.approx(500.0)
    r = passes.run_dam(m, table, DAY, problem(), forecast_avg=d, forecast_peak=d,
                       mitigated={"g1": Offer("g1", "n1", Curve(((300.0, 50.0),), "block"))})
    p3 = r.graph["p3"].result.solutions
    assert p3["dam.p3.sched"].lam["ONT"] == pytest.approx(50.0)
    assert p3["dam.p3.pric"].lam["ONT"] == pytest.approx(50.0)
    assert r.raw["n1"]["lmp"] == pytest.approx(50.0) and r.prices["n1"]["lmp"] == pytest.approx(50.0)


def test_every_pricing_run_takes_its_scheduling_runs_inputs(m):
    """The transforms that change a run's inputs (offers replaced, intertie schedules fixed) are on both runs of a
    pass; the pricing run differs only in its penalty table and pricing rules (MR App. 7.5 s.9.3.1)."""
    runs = {r.id: r for r in m.runs}
    inputs = set(market.INPUT_TRANSFORMS)
    for r in m.runs:
        if r.role == "pricing":
            sched = runs[r.from_run]
            assert inputs & set(sched.transforms) == inputs & set(r.transforms), r.id


def test_real_time_pricing_keeps_the_fixed_intertie_schedules(m, table):
    """MR App. 7.6 s.4.2.10 (rows `interchange.*`): real time fixes the intertie schedules at pre-dispatch's. Hand: an
    import offer at C$15 would take the whole 400 MW import limit against Ontario's C$40; the schedule fixes the import
    at 100 MW, in the RT scheduling run and in its pricing run alike."""
    p = Problem()
    p.add_area(AreaSpec("ONT"))
    p.add_node(Node("ont", "ONT", load=500.0))
    p.add_offer(Offer("gen", "ont", Curve.blocks([(1000.0, 40.0)])))
    interchange.add_interties(p, m, table, WHEN, "ont", zones=("XASI",), hourly=HOURLY, nisl_row=False)
    p.add_offer(Offer("import_mi", "XASI", Curve.blocks([(400.0, 15.0)])))
    g = passes.graph(m, "rt", table, DAY, schedules={"ONT-XASI": -100.0})
    res = g.solve(p, {"forecast_avg": Demand()}, prior={"p3": {}})
    assert res["pd"].result.solutions["pd.pric"].flows["ONT-XASI"] == pytest.approx(-400.0)  # PD is free
    rt = res["rt"].result.solutions
    assert rt["rt.sched"].flows["ONT-XASI"] == pytest.approx(-100.0)
    assert rt["rt.pric"].flows["ONT-XASI"] == pytest.approx(-100.0)


# ---- the intertie clip, MR App. 7.5 s.23.3.2.3-23.3.2.7 (Chapter 7-183 to 7-184) -------------------------
def _tie(pref, loss, cong, ext, nisl):
    return {"energy": pref, "loss": loss, "congestion": cong, "ext_congestion": ext, "nisl": nisl,
            "lmp": pref + loss + cong + ext + nisl}


@pytest.mark.parametrize("given,want", [
    # InitExtLMP = 1,950 + 200 = 2,150 > 2,000. s.23.3.2.3: the border price 1,950 is in bounds and stays, with PRef,
    # PLoss, PIntCong. s.23.3.2.4: ExtLMP = 2,000. s.23.3.2.6: PNISL = (2,000 - 1,950) x 0 / (0 + 200) = 0,
    # PExtCong = 2,000 - 1,950 - 0 = 50.
    (_tie(1900.0, 30.0, 20.0, 200.0, 0.0), _tie(1900.0, 30.0, 20.0, 50.0, 0.0)),
    # InitExtLMP = 2,100 - 200 = 1,900 is within the settlement bounds: s.23.3.2.3 and s.23.3.2.4 do not apply, and
    # s.23.3.2.6 gives back the initial split (PNISL = -200 x 0 / -200 = 0). The border price stays 2,100.
    (_tie(2000.0, 60.0, 40.0, -200.0, 0.0), _tie(2000.0, 60.0, 40.0, -200.0, 0.0)),
    # The re-split of the ICP: InitExtLMP = 1,950 + 150 + 50 = 2,150; ExtLMP = 2,000; PNISL = 50 x 50 / 200 = 12.5;
    # PExtCong = 50 - 12.5 = 37.5.
    (_tie(1950.0, 0.0, 0.0, 150.0, 50.0), _tie(1950.0, 0.0, 0.0, 37.5, 12.5)),
    # NISLPen bounds PNISL: InitExtLMP = 1,998.5 - 998 + 1,000 = 2,000.5; ExtLMP = 2,000; PNISL = 1.5 x 1,000 / 2 =
    # 750 > 500, so PNISL = 500 and PExtCong = 1.5 - 500 = -498.5.
    (_tie(1998.5, 0.0, 0.0, -998.0, 1000.0), _tie(1998.5, 0.0, 0.0, -498.5, 500.0)),
    # Below the floor: InitExtLMP = -50 - 100 - 20 = -170 < -100; the border -50 stays; ExtLMP = -100;
    # PNISL = (-100 + 50) x -20 / -120 = -8.333...; PExtCong = -50 + 8.333... = -41.666...
    (_tie(-50.0, 0.0, 0.0, -100.0, -20.0), _tie(-50.0, 0.0, 0.0, -50.0 + 50.0 / 6.0, -50.0 / 6.0)),
])
def test_intertie_clip_hand_cases(given, want):
    got = passes.clip_node(given, -100.0, 2000.0, nisl_pen=NISL_PEN)
    for k, v in want.items():
        assert got[k] == pytest.approx(v), k
    assert got["lmp"] == pytest.approx(sum(got[k] for k in ("energy", "loss", "congestion", "ext_congestion", "nisl")))


def test_intertie_clip_resplits_a_border_price_above_the_cap():
    """InitPRef 2,050, InitPLoss 20 (MglLoss 20/2,050), InitPIntCong 30: InitIntLMP 2,100; ICP +100: InitExtLMP
    2,200 > 2,000, so s.23.3.2.3 modifies the border: PRef = 2,000 (s.23.3.1.3), IntLMP = 2,000 (s.23.3.1.4),
    PLoss = 20/2,050 x 2,000 = 19.51 (s.23.3.1.5); 2,000 - 2,000 - 19.51 < 0 against +30, so PIntCong = 0 and
    PLoss = 0 (s.23.3.1.6). ExtLMP = 2,000 = IntLMP, so PExtCong = PNISL = 0 (s.23.3.2.5)."""
    got = passes.clip_node(_tie(2050.0, 20.0, 30.0, 100.0, 0.0), -100.0, 2000.0, nisl_pen=NISL_PEN)
    assert got == pytest.approx(_tie(2000.0, 0.0, 0.0, 0.0, 0.0))


def test_an_intertie_clip_needs_the_nisl_penalty():
    with pytest.raises(ValueError, match="nisl_pen"):
        passes.clip_node(_tie(1900.0, 30.0, 20.0, 200.0, 0.0), -100.0, 2000.0)


def test_the_what_if_publishes_the_intertie_split_clipped(m, table):
    """The same rule through `run_dam`. Hand: Ontario's offer at C$1,950 is marginal (100 MW of load plus 500 MW of
    export on 1,000 MW); the export bid at C$2,150 is cut by the 500 MW export limit, so the zone clears at C$2,150:
    InitIntLMP 1,950, InitPExtCong 200, no NISL row. Published (s.23.3.2.4, 23.3.2.6): ExtLMP 2,000 = 1,950 + 50."""
    p = Problem()
    p.add_area(AreaSpec("ONT"))
    p.add_node(Node("ont", "ONT", load=100.0))
    p.add_offer(Offer("gen", "ont", Curve.blocks([(1000.0, 1950.0)])))
    interchange.add_interties(p, m, table, WHEN, "ont", zones=("XASI",), hourly={"xasi.export": 500.0, "xasi.import": 400.0},
                              nisl_row=False)
    p.add_bid(Bid("export_mi", "XASI", Curve.blocks([(600.0, 2150.0)], side="bid")))
    r = passes.run_dam(m, table, DAY, p, forecast_avg=Demand(), forecast_peak=Demand())
    for k, v in _tie(1950.0, 0.0, 0.0, 200.0, 0.0).items():
        assert r.raw["XASI"][k] == pytest.approx(v), k
    for k, v in _tie(1950.0, 0.0, 0.0, 50.0, 0.0).items():
        assert r.prices["XASI"][k] == pytest.approx(v), k
    assert r.prices["ont"]["lmp"] == pytest.approx(1950.0)


def test_only_the_markets_interties_are_split(m, table):
    """A one-ended link the caller adds to another area (here a lossy one) is not an IESO intertie: its far node keeps
    its own price and is clipped as a delivery point, and the what-if still solves."""
    from chatlmp_markets.clearing import LinkSpec

    p = Problem()
    p.add_area(AreaSpec("ONT"))
    p.add_node(Node("ont", "ONT", load=100.0))
    p.add_offer(Offer("gen", "ont", Curve.blocks([(1000.0, 30.0)])))
    p.add_area(AreaSpec("XX"))
    p.add_node(Node("xx", "XX"))
    p.add_link(LinkSpec("ONT-XX", "ac_transfer", "ONT", "XX", 200.0, 200.0, loss_rate=0.02, at_a="ont"))
    p.add_bid(Bid("far", "xx", Curve.blocks([(50.0, 60.0)], side="bid")))
    r = passes.run_dam(m, table, DAY, p, forecast_avg=Demand(), forecast_peak=Demand())
    assert "ext_congestion" not in r.prices["xx"] and r.prices["ont"]["lmp"] == pytest.approx(30.0)


# ---- per-run reserve curves and the reserve price clip ----------------------------------------------------
INF = math.inf
SCHED_FLAT = {"tot10s": 12000.0, "tot10r": 10000.0, "tot30r": 6000.0, "regmin10r": 4000.0, "regmin30r": 4000.0}


def _reserve_problem(m, *, regional=False, offer_10s=0.0) -> Problem:
    """One bus, 500 MW of demand on a 1,000 MW unit, and the three cascaded requirements at their Table A-3 nominal
    sizes (10S 237 MW, 10-minute 945 MW, 30-minute 1,418 MW). The caller gives every requirement one flat curve (the
    scheduling run's, MM 4.3 Table A-1); the market's own curves must replace it run by run."""
    p = Problem()
    p.add_area(AreaSpec("ONT"))
    p.add_node(Node("ont", "ONT"))
    p.add_offer(Offer("gen", "ont", Curve.blocks([(1000.0, 40.0)])))
    for prod in m.products:
        p.add_product(prod)
    if offer_10s:
        p.add_reserve_offer(ReserveOffer("gen", "10S", offer_10s, 0.0))
    rows = [("tot10s", {"10S"}, 237.0), ("tot10r", {"10S", "10N"}, 945.0), ("tot30r", {"10S", "10N", "30R"}, 1418.0)]
    if regional:
        rows += [("regmin10r", {"10S", "10N"}, 100.0), ("regmin30r", {"10S", "10N", "30R"}, 100.0)]
    for rid, prods, mw in rows:
        regional_row = rid.startswith("reg")
        p.add_requirement(ReserveRequirement(f"{rid}:R1" if regional_row else rid, frozenset(prods), "min", mw,
                                             DemandCurve(((INF, SCHED_FLAT[rid]),)),
                                             nodes=frozenset({"ont"}) if regional_row else None,
                                             kind="zonal" if regional_row else "cumulative"))
    return p


def _dam(m, table, p):
    d = Demand(fixed={"ont": 500.0})
    return passes.run_dam(m, table, DAY, p, forecast_avg=d, forecast_peak=d)


def test_pricing_run_prices_reserve_shortage_on_the_laminations(m, table):
    """MM 4.3 App. A: the scheduling run prices a reserve shortfall at Table A-1's flat penalties (p.77: 10S
    C$12,000, 10-minute C$10,000, 30-minute C$6,000), the pricing run on Table A-3's laminations (p.81).

    Hand, with no reserve offered: every requirement is wholly short. Scheduling run: 10S = 12,000 + 10,000 + 6,000 =
    28,000. Pricing run: the deepest lamination of each curve sets its dual (the first MW of a requirement are its
    dearest): 10S = 600 + 550 + 350 = 1,500, Table A-3's top cumulative price; 10N = 550 + 350 = 900; 30R = 350."""
    r = _dam(m, table, _reserve_problem(m))
    sched = r.graph["p3"].result.solutions["dam.p3.sched"]
    assert sched.mcp("10S", "ont") == pytest.approx(28000.0)
    assert r.graph.result.mcp("10S", "ont") == pytest.approx(1500.0)
    assert r.reserve_prices["ont"] == pytest.approx({"10S": 1500.0, "10N": 900.0, "30R": 350.0})


def test_pricing_run_laminations_scale_and_cascade(m, table):
    """Table A-3 read in requirement order from 0 MW: 10S C$600 to 118 MW, C$400 to 237 MW. With 150 MW of 10S
    offered at C$0, 10S is 87 MW short, inside its last lamination: C$400. The 10-minute curve is 945 - 150 = 795 MW
    short, past its C$350 and C$450 laminations (236 MW each, 472 MW) into the C$550 one; the 30-minute curve 1,268
    MW short, past 316 MW into C$350. 10S = 400 + 550 + 350 = 1,300, Table A-3's second cumulative price."""
    r = _dam(m, table, _reserve_problem(m, offer_10s=150.0))
    assert r.reserve_prices["ont"]["10S"] == pytest.approx(1300.0)


def test_reserve_prices_are_clipped_to_morp(m, table):
    """MR App. 7.5 s.23.4.1.4 (Chapter 7-190): an operating reserve LMP outside [ORPrcFlr, MORP] is set to the bound;
    `caps.morp` C$2,000, `caps.orp_floor` C$0. The minimum area rows price at MM 4.3 Table A-2's C$350 (p.80).

    Hand, wholly short again, with a regional 10-minute and 30-minute minimum on the bus: 10S = 600 + 550 + 350 +
    350 + 350 = 2,200, clipped to 2,000; 10N = 550 + 350 + 350 + 350 = 1,600; 30R = 350 + 350 = 700."""
    r = _dam(m, table, _reserve_problem(m, regional=True))
    assert r.raw_reserve_prices["ont"]["10S"] == pytest.approx(2200.0)
    assert r.reserve_prices["ont"] == pytest.approx({"10S": 2000.0, "10N": 1600.0, "30R": 700.0})


def test_reserve_prices_are_for_delivery_points_only(m, table):
    """MR App. 7.5 s.23.4.1 prices operating reserve at delivery points; an intertie zone's reserve price is s.23.4.2,
    which the what-if does not model, so the zone's node gets none rather than the internal cascade."""
    p = _reserve_problem(m)
    interchange.add_interties(p, m, table, WHEN, "ont", zones=("XASI",), hourly=HOURLY, nisl_row=False)
    r = _dam(m, table, p)
    assert set(r.reserve_prices) == {"ont"} and r.reserve_prices["ont"]["10S"] == pytest.approx(1500.0)


# ---- the NISL in hour 1 ------------------------------------------------------------------------------------
def _export_hour(m, table, prior, *, bid_mw, nisl_row=None):
    """Ontario's C$10 unit and an export bid at C$50 into XASI (limit 3,000 MW); the NISL at its normal 700 MW."""
    p = Problem()
    p.add_area(AreaSpec("ONT"))
    p.add_node(Node("ont", "ONT"))
    p.add_offer(Offer("gen", "ont", Curve.blocks([(4000.0, 10.0)])))
    interchange.add_interties(p, m, table, WHEN, "ont", zones=("XASI",), prior=prior, hourly=HOURLY, nisl=700.0,
                              nisl_row=prior is not None if nisl_row is None else nisl_row)
    p.add_bid(Bid("export_mi", "XASI", Curve.blocks([(bid_mw, 50.0)], side="bid")))
    return p


def test_a_nisl_row_needs_the_prior_hour(m, table):
    """The NISL bounds the change of net interchange from the hour before (MR Ch.7 s.3A.1.4.3). With no prior flows
    there is nothing to bound the change from; reading them as 0 would hold net interchange to plus or minus 700 MW
    absolute. A row with no prior is refused."""
    with pytest.raises(ValueError, match="prior"):
        _export_hour(m, table, None, bid_mw=1500.0, nisl_row=True)


@pytest.mark.parametrize("prior", [{}, {"ONT-XBSI": 0.0}])
def test_a_nisl_row_needs_every_links_prior_flow(m, table, prior):
    """An empty prior, or one that leaves a link out, would also be read as 0 MW on that link: refused."""
    with pytest.raises(ValueError, match="ONT-XASI"):
        _export_hour(m, table, prior, bid_mw=1500.0, nisl_row=True)


def test_hour_one_is_free_of_the_nisl_and_hour_two_is_not(m, table):
    """MR Ch.7 s.4.2.1 (Chapter 7-62): "When determining the day-ahead schedule applicable to the first hour of the
    next dispatch day, the IESO may disregard the net interchange schedule limit" (`interchange.nisl_hour1_exempt`
    true). Hand: hour 1 exports the whole 1,500 MW bid; hour 2 bids 2,500 MW but may move only 700 MW from 1,500:
    2,200 MW."""
    seen = []

    def hour(he, prior):
        seen.append(prior)
        return _export_hour(m, table, prior, bid_mw=1500.0 if he == 1 else 2500.0), Demand(), Demand()

    out = passes.run_dam_day(m, table, DAY, hour)
    assert seen[0] is None
    assert out[1].graph.quantities.flows["ONT-XASI"] == pytest.approx(1500.0)
    assert out[2].graph.quantities.flows["ONT-XASI"] == pytest.approx(2200.0)


def test_an_exempt_hour_one_refuses_a_nisl_row(m, table):
    """A day whose hour 1 holds a NISL row around made-up flows (here 0 MW) is refused, not cleared at plus or minus
    700 MW from 0."""
    def hour(he, prior):
        return _export_hour(m, table, prior or {"ONT-XASI": 0.0}, bid_mw=1500.0), Demand(), Demand()

    with pytest.raises(ValueError, match="hour 1"):
        passes.run_dam_day(m, table, DAY, hour)


class _Exempt:
    """The parameter table with `interchange.nisl_hour1_exempt` read as `value`."""

    def __init__(self, t, value: bool):
        self.t, self.v = t, value

    def value(self, key, day):
        return self.v if key == "interchange.nisl_hour1_exempt" else self.t.value(key, day)

    def __getattr__(self, name):
        return getattr(self.t, name)

    def __contains__(self, key):
        return key in self.t


def test_a_binding_hour_one_takes_the_flows_before_it(m, table):
    """With the exemption off, hour 1 is bounded like any other hour, from the flows of the hour before the day (the
    previous day's hour 24), which the caller must give. Hand: 1,000 MW before, 1,500 MW bid: 1,500 (within 700)."""
    t = _Exempt(table, False)

    def hour(he, prior):
        return _export_hour(m, t, prior, bid_mw=1500.0), Demand(), Demand()

    with pytest.raises(ValueError, match="prior="):
        passes.run_dam_day(m, t, DAY, hour)
    with pytest.raises(ValueError, match="ONT-XASI"):  # an empty prior is no better than none
        passes.run_dam_day(m, t, DAY, hour, prior={})
    out = passes.run_dam_day(m, t, DAY, hour, prior={"ONT-XASI": 1000.0})
    assert out[1].graph.quantities.flows["ONT-XASI"] == pytest.approx(1500.0)


# ---- offer floors by resource class ------------------------------------------------------------------------
@pytest.mark.parametrize("cls,want", [("general", -2000.0), ("flexible_nuclear", -5.0), ("solar_wind", -3.0),
                                      ("wind_last10pct", -15.0)])
def test_offer_floor_by_class(table, cls, want):
    """MM 4.1 s.2.1.1.1 (p.5): flexible nuclear no less than -C$5/MWh; a solar or wind resource no less than -C$3/MWh,
    the last 10% of a wind resource's capacity -C$15/MWh; anything else the general floor -MMCP (MR Ch.7 s.3.5.5.1)."""
    assert caps.offer_floor(table, DAY, cls) == want


@pytest.mark.parametrize("cls", ["solar", "wind", "Solar_Wind", "gas"])
def test_offer_floor_refuses_an_unknown_class(table, cls):
    """A plain 'solar' or 'wind' used to get the general -C$2,000 where MM 4.1 s.2.1.1.1 gives -C$3: a class the
    table does not name is refused, naming the classes."""
    with pytest.raises(ValueError, match="solar_wind"):
        caps.offer_floor(table, DAY, cls)
