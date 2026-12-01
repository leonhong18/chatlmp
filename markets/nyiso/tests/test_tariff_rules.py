"""Hand-solved tariff cases for NYISO's pricing rules, one per rule a defect once broke. Each case gives its arithmetic
and its public source (document, section, page). The documents are NYISO's
open eTariff sections (`docs/sources.md`); a section's version is named by its filing id (FID) and effective date.
"""
from __future__ import annotations

import datetime as dt
from types import SimpleNamespace as NS

import pandas as pd
import pytest

from chatlmp_markets.backcast import infer_commitment
from chatlmp_markets.backcast.commitment import InferenceOptions
from chatlmp_markets.backcast.masked import MaskedDay, MaskedOffer, SupplyMap
from chatlmp_markets.clearing import AreaSpec, Curve, Demand, Node, Offer, Problem, Row, ThreePart
from chatlmp_markets.model.dated import resolve
from chatlmp_nyiso import market as mk
from chatlmp_nyiso import tables
from chatlmp_nyiso.backcast import e2 as E2
from chatlmp_nyiso.backcast import run as R
from chatlmp_nyiso.commands import nyiso as N
from chatlmp_nyiso.rules import dam_passes, fast_start_pricing, proxy_external
from chatlmp_nyiso.rules import reserve_curves as rc
from chatlmp_nyiso.rules import reserves_nested as rn
from chatlmp_nyiso.rules import tsc_graduated as tsc

T = tables.table()
NOW = dt.date(2026, 11, 7)


# ---- real-time proxy prices at non-competitive buses (MST 17.1.6) ------------------------------------------
def test_noncompetitive_proxy_price_follows_the_rule_tables():
    """MST 17.1.6.3.3 (FID5470, eff 2026-09-16, p. 32), rules 1, 6 and 7, for a non-competitive bus that is not
    dynamically or variably scheduled (17.1.6.3.2, p. 31, rules 1, 4, 5, has the same arithmetic on the Rolling RTC):

    - rule 1, unconstrained: Real-Time LBMP = RTD LBMP. RTD -30 -> -30 (the old code floored it at 0); RTD 50 -> 50
      (the old code capped it at 0 for an export).
    - rule 6, RTC15 import-constrained, RTC proxy LBMP 40 > 0: RTD 30 + RTC congestion 5 = 35.
    - rule 6 otherwise (RTC proxy LBMP -10 <= 0): min(RTD, 0): RTD 25 -> 0, RTD -8 -> -8 (a ceiling, not a floor).
    - rule 7, RTC15 export-constrained, RTC proxy LBMP -10 < 0: 30 + 5 = 35; otherwise (RTC LBMP 20): RTD = 30.
    """
    p = proxy_external.rt_proxy_price
    assert p(-30.0, False, T, NOW) == -30.0
    assert p(50.0, False, T, NOW) == 50.0
    assert p(30.0, False, T, NOW, binding="import", rtc_lbmp=40.0, rtc_congestion=5.0) == 35.0
    assert p(25.0, False, T, NOW, binding="import", rtc_lbmp=-10.0, rtc_congestion=5.0) == 0.0
    assert p(-8.0, False, T, NOW, binding="import", rtc_lbmp=-10.0, rtc_congestion=5.0) == -8.0
    assert p(30.0, False, T, NOW, binding="export", rtc_lbmp=-10.0, rtc_congestion=5.0) == 35.0
    assert p(30.0, False, T, NOW, binding="export", rtc_lbmp=20.0, rtc_congestion=5.0) == 30.0


def test_competitive_proxy_price_and_missing_rtc_state():
    """MST 17.1.6.2.3 (FID5470, pp. 29-30), rules 1 and 3: a competitive bus whose RTC15 run is constrained prices at
    RTD + RTC15 External Interface Congestion whatever the sign of RTC's price: 30 + 5 = 35. A constrained interval
    without RTC's state cannot be priced: that state is not published, so the function refuses rather than guess."""
    p = proxy_external.rt_proxy_price
    assert p(-5.0, True, T, NOW) == -5.0
    assert p(30.0, True, T, NOW, binding="import", rtc_lbmp=-10.0, rtc_congestion=5.0) == 35.0
    assert p(30.0, True, T, NOW, binding="export", rtc_congestion=5.0) == 35.0  # rule 3 needs no RTC price
    with pytest.raises(ValueError, match="RTC"):
        p(30.0, False, T, NOW, binding="import")
    with pytest.raises(ValueError, match="RTC's proxy LBMP"):
        p(30.0, False, T, NOW, binding="import", rtc_congestion=5.0)


def test_noncompetitive_components_rebuild_congestion_when_zeroed():
    """MST 17.1.6.5 (FID5470, p. 34): when the rule sets the price to zero, losses are RTD's and congestion is
    -(reference energy + RTD losses). RTD components energy 30, losses 1, congestion -6 (total 25), import-constrained,
    RTC proxy LBMP -10: total min(25, 0) = 0, losses 1, congestion -(30 + 1) = -31."""
    rtd = {"PX": {"energy": 30.0, "loss": 1.0, "congestion": -6.0, "lmp": 25.0}}
    out = proxy_external.proxy_prices(rtd, {"PX": proxy_external.RtcState("import", -10.0, 5.0)}, T, NOW)
    px = out["PX"]
    assert px["lmp"] == 0.0 and px["loss"] == 1.0 and px["congestion"] == pytest.approx(-31.0)
    assert px["energy"] == 30.0
    free = proxy_external.proxy_prices(rtd, {"PX": proxy_external.RtcState(None)}, T, NOW)["PX"]
    assert free["lmp"] == 25.0 and free["congestion"] == -6.0  # rule 1: the RTD price unchanged


# ---- a generator row the MST 4.4.4 table does not list is not a proxy bus ------------------------------------------
def test_a_row_outside_the_proxy_table_is_not_built_as_a_proxy_bus():
    """The proxy buses are the MST 4.4.4 table's rows (`interchange.proxy.<key>.kind`). A generator-file row named like
    one but not in the table (invented: `HQ_GEN_SYNTHX`) is no proxy Location, no proxy link, not in `nyiso.proxy`'s
    list, and E1 reads it as a bus inside New York."""
    m = mk.on(NOW)
    proxies = {loc.id for loc in m.locations if loc.kind == "proxy"}
    assert "HQ_GEN_SYNTHX" not in proxies and "HQ_GEN_CEDARS_PROXY" in proxies
    assert "proxy.HQ_GEN_SYNTHX" not in {link.id for link in m.links}
    assert "HQ_GEN_SYNTHX" not in {r["key"] for r in N._proxy_rows(T)}
    ro = pd.DataFrame({"location": ["HQ_GEN_SYNTHX", "HQ_GEN_CEDARS_PROXY"], "x": [1, 2]})
    assert list(R._internal(ro, m).location) == ["HQ_GEN_SYNTHX"]


# ---- where the uncertainty reserve applies (MST 15.4.7) ---------------------------------------------
def test_seny_10_minute_requirement_carries_no_uncertainty_reserve():
    """MST 15.4.7 (FID5468/5469, eff 2026-09-16, p. 29): the requirements that include an Uncertainty Reserve
    Requirement are Total, Eastern, New York City and Long Island 10-minute and every 30-minute one; SENY 10-minute
    is not listed. The SENY 10-minute target is 0 MW (`reserves.seny.t10.mw`), so in real time with a 100 MW URR it
    stays 0 + 0 = 0 MW; NYCA 10-minute takes it: 1310 + 100 = 1410 MW."""
    req = {r.id: r for r in mk.on(NOW).requirements}
    assert rn.requirement_mw(T, req["t10.seny"], NOW, 12, "rt", urr_mw=100.0) == 0.0
    assert rn.requirement_mw(T, req["t10.nyca"], NOW, 12, "rt", urr_mw=100.0) == 1410.0


def test_curve_band_and_requirement_agree_on_the_uncertainty_reserve():
    """MST 15.4.7 (FID5468/5469, p. 29; reserves.urr.dam_applies_to and rt_applies_to): day ahead, the URR enters the
    30-minute requirements only, so a day-ahead NYCA 10-minute curve has no $40 band: ((None, 750),); real time it
    does: ((100, 40), (None, 750)) per 15.4.7(f). For every requirement and process, the curve has a URR band exactly
    when the requirement adds the URR MW."""
    m = mk.on(NOW)
    with pytest.raises(ValueError, match="process"):  # the old curve built the $40 band without knowing the process
        rc.curve(T, "nyiso.curve.t10.nyca", NOW, urr_mw=100.0)
    assert rc.curve(T, "nyiso.curve.t10.nyca", NOW, urr_mw=100.0, process="da").steps == ((None, 750.0),)
    assert rc.curve(T, "nyiso.curve.t10.nyca", NOW, urr_mw=100.0, process="rt").steps == ((100.0, 40.0), (None, 750.0))
    for r in m.requirements:
        if r.id.startswith("regulation"):
            continue
        for process in ("da", "rt"):
            extra = (rn.requirement_mw(T, r, NOW, 12, process, urr_mw=150.0, li_t30_mw=300.0)
                     - rn.requirement_mw(T, r, NOW, 12, process, urr_mw=0.0, li_t30_mw=300.0))
            c = rc.curve(T, r.curve, NOW, urr_mw=150.0, process=process, seny_incr_mw=0.0)
            band = c.steps[0][0] == 150.0 and len(c.steps) > 1
            assert (extra == 150.0) == band, (r.id, process, extra, c.steps)


# ---- the SENY 30-minute curve's $500 step (MST 15.4.7(m)) --------------------------------------------------
def test_seny_30_minute_curve_prices_deep_shortage_at_500():
    """MST 15.4.7(m) (FID5468/5469, eff 2026-09-16, pp. 43-44): quantities at or below target - (URR + the SENY
    incremental target, at most 500 MW) price at $500/MW; above that up to target - URR at $40; the URR band at $20.
    Incremental target 300 MW, no URR: steps ((300, 40), (None, 500)): 600 MW short -> $500 (the old curve gave $40),
    200 MW short -> $40. With a 100 MW URR in real time: ((100, 20), (300, 40), (None, 500)), 450 MW short -> $500."""
    with pytest.raises(ValueError, match="incremental"):  # the old curve priced every MW short at $40
        rc.curve(T, "nyiso.curve.t30.seny", NOW)
    c = rc.curve(T, "nyiso.curve.t30.seny", NOW, seny_incr_mw=300.0)
    assert c.steps == ((300.0, 40.0), (None, 500.0))
    assert c.price(600.0) == 500.0 and c.price(200.0) == 40.0
    u = rc.curve(T, "nyiso.curve.t30.seny", NOW, urr_mw=100.0, process="rt", seny_incr_mw=300.0)
    assert u.steps == ((100.0, 20.0), (300.0, 40.0), (None, 500.0)) and u.price(450.0) == 500.0
    with pytest.raises(ValueError, match="500"):
        rc.curve(T, "nyiso.curve.t30.seny", NOW, seny_incr_mw=600.0)


def test_seny_30_minute_curve_by_regime():
    """Before 2021-06-17 the SENY 30-minute curve is one $500 step (MST 15.4.7(m), FID1469, eff 2019-06-26); from
    2021-06-17 the incremental slice is $25 (FID1787, eff 2021-06-17, pp. 33-34) and from 2021-07-13 $40, deeper
    shortage $500."""
    assert rc.curve(T, "nyiso.curve.t30.seny", dt.date(2020, 1, 1)).steps == ((None, 500.0),)
    assert rc.curve(T, "nyiso.curve.t30.seny", dt.date(2021, 6, 20), seny_incr_mw=200.0).steps == \
        ((200.0, 25.0), (None, 500.0))


# ---- a breakpoint takes the higher step (MST 15.4.7, 15.3.7) ------------------------------------------------
def test_breakpoints_take_the_higher_step():
    """MST 15.4.7(k) (FID5468/5469, pp. 34-36) prices quantities "less than or equal to the target level minus X MW" at
    the deeper step, so a shortfall of exactly X MW takes it: NYCA 30-minute, no URR, 200 MW short -> $100 (not $40),
    600 -> $625 (not $500), 655 -> $750 (not $625); exactly at target (0 short) the quantity is "less than or equal
    to the target level": $40; above target $0. The Scarcity Reserve Demand Curve (15.4.7, p. 51) prices quantities
    "less than or equal to the Scarcity Reserve Requirement" at $500, so a requirement exactly met prices $500."""
    c = rc.curve(T, "nyiso.curve.t30.nyca", NOW)
    assert [c.price(s) for s in (200, 325, 600, 655)] == [100, 175, 625, 750]
    assert c.price(199.9) == 40 and c.price(0) == 40 and c.price(-1) == 0
    assert rc.scarcity_curve(T, NOW).price(0.0) == 500.0


# ---- the six-step curve for a non-standard margin (MST 17.1.4) --------------------------------------
def test_six_step_curve_rounds_cumulative_boundaries():
    """MST 17.1.4 (FID5164, eff 2024-04-16, pp. 22-23): step k covers capacity "equal to or less than" a cumulative
    share of the CRM (20/40/60/80/100%), step 6 capacity "greater than the applicable constraint reliability margin",
    each step's MW value rounded to the nearest whole number. CRM 12: 2.4, 4.8, 7.2, 9.6, 12 -> 2, 5, 7, 10, 12, so a
    facility 11 MW short is on step 5 at $2,500 (the old code began step 6 at 10 MW: $4,000). CRM 8: 1.6, 3.2, 4.8,
    6.4, 8 -> 2, 3, 5, 6, 8. CRM 2: 0.4, 0.8, 1.2, 1.6, 2 -> 0, 1, 1, 2, 2 (steps 1, 3 and 5 are 0 MW, dropped).
    CRM 12.5 (a fractional margin; every step's MW value is rounded, halves up): 2.5, 5, 7.5, 10, 12.5 -> 3, 5, 8,
    10, 13."""
    assert tsc.bands_for_crm(T, NOW, 12) == ((0, 200), (2, 350), (5, 600), (7, 1500), (10, 2500), (12, 4000))
    assert tsc.bands_for_crm(T, NOW, 8) == ((0, 200), (2, 350), (3, 600), (5, 1500), (6, 2500), (8, 4000))
    assert tsc.bands_for_crm(T, NOW, 2) == ((0, 350), (1, 1500), (2, 4000))
    assert tsc.bands_for_crm(T, NOW, 12.5) == ((0, 200), (3, 350), (5, 600), (8, 1500), (10, 2500), (13, 4000))
    assert tsc.bands_for_crm(T, NOW, 20) ==((0, 200), (4, 350), (8, 600), (12, 1500), (16, 2500), (20, 4000))


def _one_line(load: float, penalty: str | None = None) -> Problem:
    """g1 ($20) at n1, load at n2, one line (shift factor 1 on n1) limited to 100 MW."""
    p = Problem()
    p.add_area(AreaSpec("NYCA"))
    p.add_node(Node("n1", "NYCA"))
    p.add_node(Node("n2", "NYCA", load=load))
    p.add_offer(Offer("g1", "n1", Curve(((300.0, 20.0),), "block")))
    p.add_row(Row("l", {"n1": 1.0}, 100.0, lower=-100.0, penalty=penalty))
    return p


def test_a_custom_margin_class_has_its_own_id():
    """MST 17.1.4 (FID5164, pp. 22-23): a standard 20 MW-CRM facility 11 MW over is on step 3 (8-12 MW, $600): LMP at
    n2 = 20 + 600 = 620. A 10 MW-CRM facility 11 MW over is beyond its CRM: $4,000, LMP 4,020. One problem holding both
    classes must keep both curves, so the custom class cannot share the default's id."""
    from chatlmp_markets.clearing import SolveOptions

    d = tsc.class_for(T, NOW)
    c10 = tsc.class_for(T, NOW, crm_mw=10.0)
    assert c10.id != d.id and tsc.class_for(T, NOW, crm_mw=20.0).id == d.id
    classes = {c.id: c for c in (d, c10)}
    std = _one_line(111.0, d.id).solve(SolveOptions(classes=classes))
    custom = _one_line(111.0, c10.id).solve(SolveOptions(classes=classes))
    assert std.lmp("n2") == pytest.approx(620.0) and custom.lmp("n2") == pytest.approx(4020.0)


# ---- the pre-2023-11-14 shortage curve ----------------------------------------------
def _graph_lmp(day: dt.date, load: float) -> float:
    m = resolve(mk.on(day, T), T, day)
    g = dam_passes.graph(m, T, day)
    need = sorted({p.demand for p in g.passes.values()})
    p = _one_line(0.0)
    res = g.solve(p, {k: Demand(fixed={"n2": load}) for k in need}, only=dam_passes.PRICE_PASSES)
    return res.prices()["n2"]["total"]


@pytest.mark.parametrize("day", [dt.date(2022, 1, 1), dt.date(2023, 6, 1)])
def test_day_ahead_graph_clears_on_the_legacy_curve(day):
    """MST 17.1.4 (FID1424, eff 2018-11-21; same text to 2023-11-13): a non-zero-margin facility has 5 MW at $350,
    then 15 MW at $1,175, shadow price at most $4,000. Load 110 MW behind a 100 MW line: 10 MW over, on step 2:
    LMP at n2 = 20 + 1,175 = 1,195 (the six-step curve would give 20 + 600 = 620; the old pass table refused)."""
    assert _graph_lmp(day, 110.0) == pytest.approx(1195.0)


def test_legacy_curve_has_its_1175_step_from_2017_06_20():
    """MST 17.1.4 (FID1271, eff 2017-06-20, pp. 18-19): "up to an additional 5 MW ... at $350/MWh and up to an
    additional 15 MW ... at $1,175/MWh", shadow price at most $4,000. On 2018-01-15, 10 MW over: 20 + 1,175 = 1,195
    (without the step 2 rows the curve jumped to $4,000 at 5 MW: 4,020)."""
    day = dt.date(2018, 1, 15)
    assert tsc.class_for(T, day).bands == ((0, 350), (5, 1175), (20, 4000))
    assert _graph_lmp(day, 110.0) == pytest.approx(1195.0)


def test_no_shortage_curve_before_the_tables_is_a_clear_refusal():
    """The tables start the transmission shortage curve on 2017-06-20 (FID1271). On 2017-06-19 the market builds with
    no shortage class, and the pass graph refuses with the reason instead of a band-order error."""
    day = dt.date(2017, 6, 19)
    m = mk.on(day, T)
    assert not [c for c in m.penalty_classes if c.id.startswith("tsc_legacy")]
    with pytest.raises(ValueError, match="no Transmission Shortage Cost curve is in force in the market on 2017-06-19"):
        dam_passes.graph(resolve(m, T, day), T, day)


def test_limit_relaxation_is_in_the_2017_tariff():
    """MST 17.1.4 (FID1271, eff 2017-06-20, p. 19): a constraint the available capacity cannot solve has its limit
    raised to the achievable flow "plus 0.2 MW". On 2019-03-01, 100 MW achievable -> 100.2 MW."""
    assert tsc.relaxed_limit(100.0, T, dt.date(2019, 3, 1)) == pytest.approx(100.2)


# ---- Pass 6 holds Pass 1's fixed blocks at maximum (MST 17.1.3) -------------------------------------
def test_pass_6_takes_fixed_blocks_from_pass_1():
    """MST 17.1.3 (FID5164, eff 2024-04-16, pp. 20-21): "Fixed Block Units committed in [Pass 2] are not included in the
    least cost dispatches of Passes 5 or 6", and Pass 6 runs "with the schedules of all Fixed Block Units committed in
    the final step of Pass 1 blocked on at maximum Capacity". Bid load 150 MW, forecast 235 MW. Pass 1: base (0-120 MW,
    $20) and the fixed block quick (20-50 MW, $40) serve 150 MW (120 x 20 + 30 x 40 = $3,600, against $4,100 with
    slow and $4,200 with gt); the $60 fixed block gt (10-30 MW) stays off. Pass 2 adds slow (40-60 MW) and gt for
    235 MW. Pass 6: quick, a Pass 1 fixed block, runs at its 50 MW maximum; gt, committed only by Pass 2, is off; slow
    holds its 40 MW minimum; base takes the rest, 150 - 50 - 40 = 60 MW. (The old graph carried gt from Pass 2 and held
    it at 30 MW too.)"""
    day = dt.date(2026, 7, 14)
    m = resolve(mk.on(day), T, day)
    g = dam_passes.graph(m, T, day, fixed_blocks=frozenset({"quick", "gt"}))
    p = Problem()
    p.add_area(AreaSpec("NYCA"))
    p.add_node(Node("n", "NYCA"))
    for u, (lo, hi, price, start, nl) in {"base": (0, 120, 20.0, 0.0, 0.0), "slow": (40, 60, 30.0, 500.0, 200.0),
                                         "quick": (20, 50, 40.0, 0.0, 0.0), "gt": (10, 30, 60.0, 0.0, 0.0)}.items():
        p.add_offer(Offer(u, "n", Curve.blocks([(hi, price)]), three_part=ThreePart(start, nl, lo)))
    res = g.solve(p, {"bids": Demand(fixed={"n": 150.0}), "forecast_avg": Demand(fixed={"n": 235.0})})
    assert res["dam_pass1"].commitments["quick"] == 1 and res["dam_pass1"].commitments["gt"] == 0
    assert res["dam_pass2"].commitments["gt"] == 1
    assert res["dam_pass6"].ok and res["dam_pass6"].commitments["gt"] == 0
    assert res["dam_pass6"].result.notes["dam_p6"][dam_passes.FIXED_BLOCK] == ["quick"]
    disp = res["dam_pass6"].result.solutions["dam_p6"].dispatch
    assert disp["quick"] == pytest.approx(50.0) and disp["base"] == pytest.approx(60.0)


# ---- RTD's pricing pass relaxes uncommitted 10-minute fixed blocks (MST 17.1.2.1.2.2) ----------------------
def test_rtd_pricing_pass_relaxes_offline_ten_minute_fixed_blocks():
    """MST 17.1.2.1.2.2 (FID5164, eff 2024-04-16, p. 14): RTD's second pass treats as flexible "(ii) all Fixed Block
    Units meeting Minimum Generation Levels and capable of starting in ten minutes that have not been committed by
    RTC". An off 10-minute fixed block (b, 0 to 40 MW) becomes dispatchable 0 to 40 MW in the real-time pricing pass;
    day ahead (17.1.3) only committed Fast-Start Resources flex, so it stays off there."""
    p = Problem()
    p.add_area(AreaSpec("NYCA"))
    p.add_node(Node("n", "NYCA"))
    p.add_offer(Offer("b", "n", Curve.blocks([(40.0, 80.0)]), three_part=ThreePart(0.0, 0.0, 40.0, status="off")))
    ctx = NS(notes={})
    rt = fast_start_pricing.flexible((), T, "rt", NOW, ten_minute_blocks=("b",))(p, ctx)
    tp = rt.offers["b"].three_part
    assert tp.status == "relaxed" and tp.min_mw == 0.0 and ctx.notes["fast_start_flexible"] == ["b"]
    p2 = Problem()
    p2.add_area(AreaSpec("NYCA"))
    p2.add_node(Node("n", "NYCA"))
    p2.add_offer(Offer("b", "n", Curve.blocks([(40.0, 80.0)]), three_part=ThreePart(0.0, 0.0, 40.0, status="off")))
    da = fast_start_pricing.flexible((), T, "da", NOW, ten_minute_blocks=("b",))(p2, NS(notes={}))
    assert da.offers["b"].three_part.status == "off"


# ---- E2's reading of a NYISO bid (MPUG) -------------------------------------------------------------
def _bid(**kw):
    base = dict(curve=((50.0, 30.0), (100.0, 40.0)), curve_format="CURVE", upper_limit_mw=100.0, fixed_min_gen_mw=50.0,
                fixed_min_gen_cost=1500.0, self_commit_mw=(), reserves=(), masked_gen="A")
    return NS(**{**base, **kw})


def test_fixed_min_gen_cost_is_the_whole_cost_at_minimum():
    """NYISO's Market Participant's User Guide (bid data dictionary: "Fixed Min Gen Cost ($): Bid cost for the unit to
    reach the minimum operating point"; bidding screens: the MIS takes the minimum-generation bid "as the generator's
    total cost for supplying service at that level"). Unit A: minimum 50 MW at $1,500/h, curve (50, $30), (100, $40).
    Unit B: $35/MWh, no minimum, no cost stated beyond its curve. 50 MW of load: A costs $1,500/h; B at least
    50 x 35 = $1,750/h (the shared inference also charges it a stand-in no-load, $1,050 here, so $2,800), so A is
    committed. The old offer charged A $1,500 plus the curve's $1,500 to its minimum ($3,000/h) and committed B.
    A stated $0 Fixed Min Gen Cost is a value too: that unit's whole cost at its minimum is $0."""
    a = E2._offer(_bid(), 1, None)
    assert a.no_load + a.curve.cost(0.0, a.floor) == pytest.approx(1500.0)  # what commitment.py charges at minimum
    z = E2._offer(_bid(fixed_min_gen_cost=0.0), 1, None)
    assert z.no_load + z.curve.cost(0.0, z.floor) == pytest.approx(0.0)
    stack = MaskedDay(dt.date(2026, 7, 1), (1,), (a, MaskedOffer("B", 1, Curve.blocks([(100.0, 35.0)]))))
    pub = pd.DataFrame([{"hour": 1, "area": "NYCA", "demand": 50.0, "net_interchange": 0.0, "generation": 50.0}])
    got = infer_commitment(stack, pub, SupplyMap.of(("NYCA",), None, stack), options=InferenceOptions(fit_capacity=False))
    on = got.status.set_index("code").on
    assert bool(on["A"]) and not bool(on["B"])


def test_offer_ends_at_the_lower_of_upper_limit_and_last_curve_point():
    """MPUG (bid entry, Special Notes): the MIS uses the lower of the Bid Upper Limit and the last bid-curve point.
    Upper Operating Limit 90 MW, curve ending at 85 MW: offered up to 85 MW (the old offer gave 90 MW, 5 MW unpriced)."""
    o = E2._offer(_bid(curve=((50.0, 30.0), (85.0, 40.0)), upper_limit_mw=90.0), 1, None)
    assert o.cap == 85.0
    assert E2._offer(_bid(curve=((50.0, 30.0), (100.0, 40.0)), upper_limit_mw=90.0), 1, None).cap == 90.0
