"""Hand-solved regression cases for the clearing engine's market rules. Each test works its arithmetic in the
docstring and cites the public source of the rule it holds; every one failed on the code before its change and passes
after it."""
from __future__ import annotations

import dataclasses
import math

import pandas as pd
import pytest

import schemas as S
from chatlmp_markets.backcast import check_e1, e1_spec
from chatlmp_markets.backcast.e2 import E2Hour, copper_plate
from chatlmp_markets.backcast.masked import MaskedDay, MaskedOffer, SupplyMap
from chatlmp_markets.clearing import (AreaSpec, ClearingError, ConstraintError, Curve, KvTiers, Node, Offer,
                                      PenaltyRule, PenaltyTable, Problem, Relaxation, Row, SolveOptions, ThreePart)
from chatlmp_markets.clearing.curves import steps
from chatlmp_markets.clearing.fast_start import Amortization, Eligibility, FastStartUnit, composite
from chatlmp_markets.clearing.reserves import DemandCurve, ReserveRequirement
from chatlmp_markets.model import PenaltyClass, Product

import masked_world as W


# ---- each side of a two-sided row sizes its percentage bands on its own limit --------------------------------------
# MISO's RDT: 3,000 MW from MISO Midwest to MISO South, 2,500 MW from South to Midwest (FERC, 154 FERC ¶ 61,023,
# Docket ER16-56-000, issued 2016-01-21, ¶ 11 note 21: "3,000 MW for flows from MISO Midwest to MISO South and 2,500 MW
# for flows from MISO South to MISO Midwest ... referred to as Regional Directional Transfer Limits"). Its demand
# curve: $40 at the limit, $500 from 102% of the modelled limit (Potomac Economics, 2025 State of the Market Report
# for the MISO Electricity Markets, June 2026, the RDT transfer constraint, pp. 61-62; MISO's market
# package's penalty table, rows tcdc.rdt.step1_price, tcdc.rdt.step2_price, tcdc.rdt.step2_start_fraction).
RDT = {"rdt": PenaltyClass("rdt", ((0.0, 40.0), (2.0, 500.0)), "pct")}


def _rdt_case(upper, lower, load, sf=-1.0):
    """g1 $20 at n1, `load` MW at n2; the row reads −(injection at n1) for sf = −1, so south-to-north flow is
    negative and loads the lower side."""
    p = Problem()
    p.add_area(AreaSpec("A"))
    p.add_node(Node("n1", "A"))
    p.add_node(Node("n2", "A", load=load))
    p.add_offer(Offer("g1", "n1", Curve(((10000.0, 20.0),), "block")))
    p.add_row(Row("rdt", {"n1": sf}, upper, lower=lower, penalty="rdt"))
    return p.solve(SolveOptions(classes=RDT))


def test_south_to_north_rdt_steps_at_102pct_of_2500():
    """Flow −2,555 MW against the 2,500 MW south-to-north limit: 55 MW over. The $500 step starts at 2% of
    2,500 = 50 MW, so the last 5 MW are on it: μ = −$500 (the lower side binds), LMP n2 = $20 + $500 = $520.
    Sized on the 3,000 MW upper limit (the earlier code), 2% = 60 MW and 55 MW stays on the $40 step: LMP $60."""
    s = _rdt_case(3000.0, -2500.0, 2555.0)
    assert s.ok and s.violation["rdt"] == pytest.approx(55.0)
    assert s.mu["rdt"] == pytest.approx(-500.0)
    assert s.lmp("n2") == pytest.approx(520.0)
    # the north-to-south side keeps its own 3,000 MW base: 3,055 MW is 55 MW over, under 2% (60 MW): $40, LMP $60
    s = _rdt_case(3000.0, -2500.0, 3055.0, sf=1.0)
    assert s.mu["rdt"] == pytest.approx(40.0) and s.lmp("n2") == pytest.approx(60.0)
    # and the same row written one-sided agrees with the two-sided one on each side
    assert _rdt_case(None, -2500.0, 2555.0).lmp("n2") == pytest.approx(520.0)


def test_a_closed_forward_side_leaves_the_reverse_bands_their_width():
    """A directional row closed forward (upper 0) and 2,500 MW in reverse, under the RDT curve above. Flow
    −2,530 MW is 30 MW over the reverse limit; 2% of 2,500 = 50 MW, so it is on the $40 step: μ = −$40, LMP n2 =
    $20 + $40 = $60. Sized on the zero upper limit (the earlier code), every band is 0 MW wide and the 30 MW price
    at the $500 top step: LMP $520. Forward, any MW over a 0 MW limit is an unbounded overload: the top step."""
    s = _rdt_case(0.0, -2500.0, 2530.0)
    assert s.ok and s.violation["rdt"] == pytest.approx(30.0)
    assert s.mu["rdt"] == pytest.approx(-40.0) and s.lmp("n2") == pytest.approx(60.0)
    s = _rdt_case(0.0, -2500.0, 10.0, sf=1.0)
    assert s.mu["rdt"] == pytest.approx(500.0) and s.lmp("n2") == pytest.approx(520.0)


# ---- a row without a kV is not priced on the cheapest voltage tier --------------------------------------------------
# MISO's Schedule 28A Group 1 transmission constraint demand curve, by voltage: above 100% and below 102% of the limit
# $400 (≤ 100 kV), $700 (100-161 kV), $1,000 (≥ 161 kV); at or above 102% $500, $1,000, $2,000 (MISO slides at the
# FERC technical conference on congestion management, 2015-06-22, slide 6; MISO's market package's penalty table,
# rows tcdc.group1.*).
MISO_TIERS = KvTiers(((0.0, "le_100kv"), (100.0, "100_161kv"), (161.0, "ge_161kv")))
MISO_TCDC = {"g1_le_100kv": PenaltyClass("g1_le_100kv", ((0.0, 400.0), (2.0, 500.0)), "pct"),
             "g1_100_161kv": PenaltyClass("g1_100_161kv", ((0.0, 700.0), (2.0, 1000.0)), "pct"),
             "g1_ge_161kv": PenaltyClass("g1_ge_161kv", ((0.0, 1000.0), (2.0, 2000.0)), "pct")}
MISO_TABLE = PenaltyTable("tcdc", tuple(PenaltyRule("group1", t, f"g1_{t}") for _, t in MISO_TIERS.tiers), MISO_TIERS)


def _tcdc_case(kv):
    """g1 $20 at n1, 150 MW at n2, a group-1 line limited to 100 MW: 50% over, on the top step. LMP n2 = $20 + the
    tier's top step: $2,020 at 345 kV, $1,020 at 138 kV."""
    p = Problem()
    p.add_area(AreaSpec("A"))
    p.add_node(Node("n1", "A"))
    p.add_node(Node("n2", "A", load=150.0))
    p.add_offer(Offer("g1", "n1", Curve(((10000.0, 20.0),), "block")))
    p.add_row(Row("line", {"n1": 1.0}, 100.0, cls="group1", kv=kv))
    return p.solve(SolveOptions(penalties=MISO_TABLE, classes=MISO_TCDC))


def test_a_row_with_no_kv_is_refused_where_the_tier_decides_its_price():
    """345 kV prices $2,020 and 138 kV $1,020 at n2; with no kV the earlier code took the first tier
    (≤ 100 kV) and priced $520, $1,500 low on a 345 kV line, with no flag. No tier is right for a row whose voltage is
    unknown, so the build refuses it and names the row."""
    assert _tcdc_case(345.0).lmp("n2") == pytest.approx(2020.0)
    assert _tcdc_case(138.0).lmp("n2") == pytest.approx(1020.0)
    with pytest.raises(ConstraintError, match="'line'.*kV"):
        _tcdc_case(None)


def test_a_row_with_no_kv_is_priced_where_no_rule_reads_the_tier():
    """A table whose matching rule takes any tier ("*") prices a row without a kV as before."""
    table = PenaltyTable("t", (PenaltyRule("ctg", "ge_161kv", "g1_ge_161kv"), PenaltyRule("group1", "*", "g1_100_161kv")),
                         MISO_TIERS)
    assert table.lookup("group1", None) == "g1_100_161kv"
    with pytest.raises(ConstraintError):
        table.lookup("ctg", None)
    assert table.lookup("ctg", 345.0) == "g1_ge_161kv" and table.lookup("ctg", 138.0) is None


# ---- market-to-market rows priced at each row's own external shadow price -------------------------------------------
# A market may price its market-to-market rows at the other operator's shadow price for each row (a penalty class
# with an external series, here `other_sp`), so two rows whose external shadow prices are $300 and $900 price at $300
# and $900.
M2M = {"m2m": PenaltyClass("m2m", (), "margin_mw", external="other_sp")}


def _m2m_case(external):
    """Two unlinked areas, each a $20 unit at a1/b1 and 200 MW of load at a2/b2 with a $2,000 unit; a market-to-market
    row on each $20 unit's injection, limited to 100 MW. Violating at the row's price beats the $2,000 unit, so each row
    is 100 MW over and binds at its price: μ_fg1 = $300, λ_A = $20 + $300 = $320; μ_fg2 = $900, λ_B = $920."""
    p = Problem()
    for a, fg in (("A", "fg1"), ("B", "fg2")):
        p.add_area(AreaSpec(a))
        p.add_node(Node(f"{a}1", a))
        p.add_node(Node(f"{a}2", a, load=200.0))
        p.add_offer(Offer(f"cheap{a}", f"{a}1", Curve(((1000.0, 20.0),), "block")))
        p.add_offer(Offer(f"dear{a}", f"{a}2", Curve(((1000.0, 2000.0),), "block")))
        p.add_row(Row(fg, {f"{a}1": 1.0}, 100.0, cls="m2m", penalty="m2m"))
    return p.solve(SolveOptions(classes=M2M, external=external))


def test_each_m2m_row_prices_at_its_own_external_shadow_price():
    """`SolveOptions.external` keyed `<series>@<row id>` prices each row at its own value; the bare series
    key stays the class-wide value for rows not named."""
    s = _m2m_case({"other_sp@fg1": 300.0, "other_sp@fg2": 900.0})
    assert s.ok
    assert s.mu["fg1"] == pytest.approx(300.0) and s.mu["fg2"] == pytest.approx(900.0)
    assert s.lam["A"] == pytest.approx(320.0) and s.lam["B"] == pytest.approx(920.0)
    s = _m2m_case({"other_sp": 300.0, "other_sp@fg2": 900.0})
    assert s.mu["fg1"] == pytest.approx(300.0) and s.mu["fg2"] == pytest.approx(900.0)
    s = _m2m_case({"other_sp": 500.0})
    assert s.mu["fg1"] == pytest.approx(500.0) and s.mu["fg2"] == pytest.approx(500.0)
    with pytest.raises(ConstraintError, match="fg2"):
        _m2m_case({"other_sp@fg1": 300.0})


# ---- MISO's over-relaxation is a share of the violation --------------------------------------------------------------
# A violated constraint without a demand curve is relaxed by its violation plus a configurable share of about 1% (MISO
# BPM-002 Attachment B, r26, §6.3; MISO's market package's penalty table, row relaxation.over_relax_fraction, unit
# fraction_of_violation).
def test_over_relaxation_sized_on_the_violation(monkeypatch):
    """Limit 100 MW, a $1,000 penalty, g1 $20 at n1 and 102 MW of load at n2 with a $5,000 unit: the dispatch
    run violates by 2 MW (flow 102). MISO's 1% is of the violation: the pricing limit is 102 + 1% × 2 = 102.02 MW
    (`over_of="violation"`); sized on the flow, the default kept for other callers, it is 102 + 1% × 102 = 103.02 MW."""
    assert Relaxation("over_relax").over_of == "flow"
    assert _over_relaxed_upper(monkeypatch, Relaxation("over_relax", over=0.01, over_of="violation")) == \
        pytest.approx(102.02, abs=1e-6)
    assert _over_relaxed_upper(monkeypatch, Relaxation("over_relax", over=0.01)) == pytest.approx(103.02, abs=1e-6)
    # below the flow (raise_to_flow) is unchanged by the basis
    assert _over_relaxed_upper(monkeypatch, Relaxation("raise_to_flow", over_of="violation")) < 102.0


def _over_relaxed_upper(monkeypatch, rel):
    """The pricing run's limit of row `line` after `rel` (read from the run's adjusted limits)."""
    from chatlmp_markets.clearing import problem as P

    p = Problem()
    p.add_area(AreaSpec("A"))
    p.add_node(Node("n1", "A"))
    p.add_node(Node("n2", "A", load=102.0))
    p.add_offer(Offer("g1", "n1", Curve(((1000.0, 20.0),), "block")))
    p.add_offer(Offer("g2", "n2", Curve(((1000.0, 5000.0),), "block")))
    p.add_row(Row("line", {"n1": 1.0}, 100.0, penalty="soft"))
    classes = {"soft": PenaltyClass("soft", ((0.0, 1000.0),), "margin_mw")}
    seen = {}
    real = P._Run.build

    def spy(self):
        out = real(self)
        if self.opts.relaxation is not None:
            seen.update(self.adjust)
        return out

    disp = p.solve(SolveOptions(classes=classes))
    assert disp.violation["line"] == pytest.approx(2.0)
    monkeypatch.setattr(P._Run, "build", spy)
    p.solve(SolveOptions(classes=classes, relaxation=rel), source=disp)
    monkeypatch.setattr(P._Run, "build", real)
    return seen["line"][0]


# ---- PJM's composite cap cuts the start-up by the excess, it does not drop it ---------------------------------------
# PJM Manual 11, Rev 137, §2.7.4 and §2.7.5: Composite Energy Offer segments above $2,000/MWh have their amortized
# start-up, then no-load, adjusted down (PJM's market package: its caps table, row offer.fast_start_composite_cap, and
# its fast-start rule helper: "start-up is cut first, then no-load").
PJM_DA = Amortization("hour", fixed_min=60)


def _pjm_ct(startup):
    """g1 $20, 50 MW, always on; ct three-part, start-up `startup`, no-load $200/h, $30/MWh, 0 to 100 MW; load 80."""
    p = Problem()
    p.add_area(AreaSpec("PJM"))
    p.add_node(Node("n1", "PJM", load=80.0))
    p.add_offer(Offer("g1", "n1", Curve(((50.0, 20.0),), "block")))
    p.add_offer(Offer("ct", "n1", Curve(((100.0, 30.0),), "block"),
                      three_part=ThreePart(startup=startup, no_load=200.0, status="free")))
    return p


def test_pjm_composite_above_the_cap_lands_at_the_cap():
    """Day ahead the start-up is amortized over one hour at the 100 MW economic maximum: $300,000 / 100 =
    $3,000/MWh, no-load $200 / 100 = $2/MWh, composite $30 + $3,000 + $2 = $3,032. $1,032 over the $2,000 cap: the
    start-up is cut by $1,032 to $1,968/MWh ($196,800 per start, as PJM's own helper gives), the no-load stays, the
    composite is $2,000 and the ct, marginal in the pricing run, sets LMP $2,000. The earlier code dropped the whole
    start-up: $30 + $2 = $32."""
    from chatlmp_markets.clearing.fast_start import FastStartPricing

    unit = FastStartUnit("ct", start_min=10.0, min_run_min=60.0)
    o = _pjm_ct(300000.0).offers["ct"]
    c = composite(unit, o, PJM_DA, cap=2000.0)
    assert c.startup == pytest.approx(1968.0) and c.no_load == pytest.approx(2.0)
    assert 30.0 + c.adder == pytest.approx(2000.0)
    assert c.startup * 100.0 == pytest.approx(196800.0)
    assert c.dropped == ()
    from test_fast_start import two_runs

    chain = two_runs(FastStartPricing((unit,), Eligibility(60, 60), "composite", PJM_DA, cap=2000.0))
    res = chain.solve(_pjm_ct(300000.0))
    assert res.ok and res.quantities.dispatch == pytest.approx({"g1": 50.0, "ct": 30.0})
    assert res.prices()["n1"]["lmp"] == pytest.approx(2000.0)
    # under the cap nothing changes: start-up $600 → $30 + $6 + $2 = $38
    res = chain.solve(_pjm_ct(600.0))
    assert res.prices()["n1"]["lmp"] == pytest.approx(38.0)


def test_the_cap_cuts_no_load_only_after_the_whole_start_up():
    """A $1,999 curve with the IMP example's adders ($20 start-up, $5 no-load, PJM real time): $2,024, $24 over. The
    start-up goes to $0 (cut by $20, so it is dropped), then the no-load is cut by the remaining $4 to $1: $2,000."""
    from test_fast_start import EXAMPLE, PJM_RT

    o = Offer("fsr", "n", Curve.blocks([(10, 1999.0)]), three_part=ThreePart(100.0, 50.0, 0.0))
    c = composite(EXAMPLE, o, PJM_RT, cap=2000.0)
    assert (c.startup, c.no_load) == pytest.approx((0.0, 1.0))
    assert c.dropped == ("startup",) and 1999.0 + c.adder == pytest.approx(2000.0)


# ---- a three-part offer cut into segments states the cost of its minimum --------------------------------------------
CURVE = Curve(((0.0, 30.0), (100.0, 40.0)))


def _g1(status, stepped, min_energy=None):
    """G1: three-part, min 50 MW, max 100 MW, $30 + $0.10/MW from 0 MW. Its minimum costs ∫₀⁵⁰ (30 + 0.1x) dx =
    $1,500 + $125 = $1,625/h. `stepped`: cut into $0.10 steps from its minimum, as MISO's SteppedOffers does."""
    o = Offer("G1", "n", CURVE, max_mw=100.0, three_part=ThreePart(min_mw=50.0, status=status, min_energy=min_energy))
    if stepped:
        o = dataclasses.replace(o, curve=None, segments=tuple(steps(CURVE, o.lo, o.hi, 0.10, 100)))
    return o


def _segments_case(load, status, stepped, min_energy=None):
    p = Problem()
    p.add_area(AreaSpec("A"))
    p.add_node(Node("n", "A", load=load))
    p.add_offer(_g1(status, stepped, min_energy))
    p.add_offer(Offer("G2", "n", Curve(((0.0, 25.0), (100.0, 25.0)))))
    return p.solve(SolveOptions())


def test_segments_without_the_minimums_cost_are_refused():
    """Cut into segments, the offer says nothing of its first 50 MW; the earlier code priced them at $0 and
    committed G1 (G1 50, objective $1,250 where the curve gives G1 0, $2,500). The offer is refused, naming
    min_energy."""
    with pytest.raises(ClearingError, match="min_energy"):
        _g1("free", True)


def test_segments_with_the_minimums_cost_clear_as_the_curve():
    """With min_energy = $1,625: (A) free, load 100: G1 off (100 × $25 = $2,500 against $1,625 + 50 × $25 = $2,875);
    (B) relaxed, load 120: G2 100 MW at $25, the last 20 MW from u × 50 MW at $1,625/50 = $32.50 (cheaper than G1's
    pieces above its minimum, $35-40): u = 0.4, LMP $32.50."""
    for stepped in (False, True):
        a = _segments_case(100.0, "free", stepped, 1625.0 if stepped else None)
        assert a.dispatch.get("G1", 0.0) == pytest.approx(0.0) and a.objective == pytest.approx(2500.0)
        b = _segments_case(120.0, "relaxed", stepped, 1625.0 if stepped else None)
        assert b.lmp("n") == pytest.approx(32.5) and b.objective == pytest.approx(2500.0 + 0.4 * 1625.0)


# ---- E2's free headroom does not fill a cascaded requirement whose own products are offered ------------------------
# CAISO's Spin requirement is met by Reg Up and Spin (cascade Reg Up → Spin → Non-Spin, BPM for Market Operations
# V107 §4.2.6-4.2.8); its scarcity value under the soft regime is 10% of the $1,000 soft energy bid cap, $100/MW
# (CAISO Tariff §27.1.2.3.5; CAISO's market package gives it as its reserve scarcity curve).
REG_UP = Product("reg_up", "up", 10, True, False)
SPIN = Product("spin", "up", 10, True, False)


def test_spin_short_prices_at_its_scarcity_value():
    """Energy offers A 100 MW at $20 and B 100 MW at $50, demand 150 MW: λ = $50 (B marginal). B offers 10
    MW of Spin at $3; nothing offers Reg Up. The Spin requirement (Reg Up + Spin) of 50 MW gets the 10 MW: 40 MW short
    on the $100 scarcity step, so Spin's MCP is $100 and λ stays $50. The earlier code gave every unit's unused
    headroom to Reg Up at $0, filled the requirement for free and priced Spin at $0."""
    stack = MaskedDay(W.DAY, (1,), (MaskedOffer("A", 1, Curve(((100.0, 20.0),), "block"), area="CISO"),
                                    MaskedOffer("B", 1, Curve(((100.0, 50.0),), "block"), area="CISO",
                                                reserve={"spin": 3.0}, reserve_mw={"spin": 10.0})))
    req = ReserveRequirement("spin_req", frozenset({"reg_up", "spin"}), "min", 50.0,
                             curve=DemandCurve(((math.inf, 100.0),)))
    hour = E2Hour(1, W.interval_end(W.DAY, 1), (AreaSpec("CISO", price_cap=W.PRICE_CAP),), {"CISO": 150.0},
                  products=(REG_UP, SPIN), requirements=(req,))
    p, meta = copper_plate(hour, stack, SupplyMap.of(("CISO",), None, stack), {k: True for k in stack.keys()})
    s = p.solve()
    assert s.ok and not meta["withheld"]
    assert s.lam["CISO"] == pytest.approx(50.0)
    assert s.mcp("spin", "CISO") == pytest.approx(100.0)
    assert s.reserve_shortfall["spin_req"] == pytest.approx(40.0)


def test_a_requirement_nothing_offers_for_still_holds_free_headroom():
    """SPP's case is unchanged: no product of the requirement is offered at all, so committed headroom holds it at
    no cost and its price is not scored (`withheld`)."""
    stack = MaskedDay(W.DAY, (1,), (MaskedOffer("A", 1, Curve(((200.0, 20.0),), "block")),))
    req = ReserveRequirement("spin_req", frozenset({"reg_up", "spin"}), "min", 50.0)
    hour = E2Hour(1, W.interval_end(W.DAY, 1), (AreaSpec("N", price_cap=W.PRICE_CAP),), {"N": 100.0},
                  products=(REG_UP, SPIN), requirements=(req,))
    p, meta = copper_plate(hour, stack, SupplyMap.of(("N",), None, stack), {k: True for k in stack.keys()})
    assert meta["withheld"] == {"reg_up", "spin"}
    assert p.solve().lam["N"] == pytest.approx(20.0)


# ---- E1's sign reason does not advise a sign already in force -------------------------------------------------------
def test_the_sign_reason_names_the_rows_and_the_flag_when_the_sign_is_already_minus_one():
    """A market posting −μ (shadow_sign = −1) whose table holds a row posted with the other sign (a market whose
    rows of some types post either sign): E1 still fails on it, but names the row, says the market's shadow_sign is
    already −1, and points to the `sign_bearing` flag instead of advising −1 again."""
    c, spec, e0, odd = _odd_sign_case()
    assert spec.shadow_sign == -1
    r = check_e1(c.market, spec, e0, pd.concat([_canonical(c), odd], ignore_index=True))
    assert r.constraints > 1  # the market's own rows are read too
    reason = next(x for x in r.reasons if "ODD_MA" in x)
    assert "needs shadow_sign=-1" not in reason
    assert "already -1" in reason and "either_sign=true" in reason
    assert "drop them from the fit" in reason  # dropping rows (sign_bearing=false) is not presented as free


def _canonical(c):
    """The case's binding-constraint table under check_e1's default column names."""
    return c.constraints.rename(columns={c.e1.get("key", "constraint"): "constraint",
                                         c.e1.get("shadow", "shadow_price"): "shadow_price"})


def _odd_sign_case():
    """A −μ market (NYISO's shape) and one extra row, ODD_MA, posted with the other sign (+99, so −99 canonical)."""
    c = S.case("nyiso")
    odd = _canonical(c).iloc[[0]].assign(constraint="ODD_MA", shadow_price=99.0)
    return c, e1_spec(c.market), S.run_e0(c), odd


def test_an_either_sign_row_stays_in_the_fit_and_skips_only_the_sign_test():
    """The shared check's half: a market whose rows of some types post either sign. `sign_bearing=false` drops
    a row from the fit itself (one constraint fewer, so the fit loses what that row explains); `either_sign=true` keeps
    the row in the regression and exempts it from the sign test only."""
    c, spec, e0, odd = _odd_sign_case()
    table = pd.concat([_canonical(c), odd], ignore_index=True)
    dropped = check_e1(c.market, spec, e0, table.assign(sign_bearing=table["constraint"] != "ODD_MA"))
    kept = check_e1(c.market, spec, e0, table.assign(either_sign=table["constraint"] == "ODD_MA"))
    assert not any("negative canonical" in x for x in kept.reasons), kept.reasons
    assert not any("negative canonical" in x for x in dropped.reasons)
    assert kept.constraints == dropped.constraints + 1  # ODD_MA is still in the fit
    assert any("ODD_MA" in n and "either sign" in n for n in kept.notes)


def test_a_sign_bearing_wrong_signed_row_still_fails_beside_an_either_sign_one():
    """The marker exempts only the rows it is on: a second wrong-signed row without it still fails the sign test."""
    c, spec, e0, odd = _odd_sign_case()
    bad = _canonical(c).iloc[[1]].assign(constraint="BAD_FG", shadow_price=55.0)
    table = pd.concat([_canonical(c), odd, bad], ignore_index=True)
    r = check_e1(c.market, spec, e0, table.assign(either_sign=table["constraint"] == "ODD_MA"))
    reason = next(x for x in r.reasons if "negative canonical" in x)
    assert "BAD_FG" in reason and "ODD_MA" not in reason
    assert "sign fault" in reason


def test_the_exemption_is_per_row_not_per_cell():
    """Two rows of one constraint in one interval: a marked one posting −10 (canonical +10) and an unmarked one posting
    +50 (canonical −50, a real fault). Their summed μ is −40; the marked row must not hide the unmarked row's sign."""
    c, spec, e0, odd = _odd_sign_case()
    base = _canonical(c).iloc[[0]]
    dup = pd.concat([base.assign(constraint="DUP", shadow_price=-10.0, either_sign=True),
                     base.assign(constraint="DUP", shadow_price=50.0, either_sign=False)], ignore_index=True)
    r = check_e1(c.market, spec, e0, pd.concat([_canonical(c).assign(either_sign=False), dup], ignore_index=True))
    assert any("DUP" in x and "negative canonical" in x for x in r.reasons), r.reasons


def test_the_marker_works_on_constraint_ids_that_are_not_text():
    """Integer constraint ids (the regression keys them as text): a marked row is exempt there too."""
    c, spec, e0, odd = _odd_sign_case()
    table = _canonical(c)
    ids = {k: i for i, k in enumerate(sorted(table["constraint"].unique()), start=1)}
    table = table.assign(constraint=table["constraint"].map(ids))
    odd = table.iloc[[0]].assign(constraint=999, shadow_price=99.0, either_sign=True)
    r = check_e1(c.market, spec, e0, pd.concat([table.assign(either_sign=False), odd], ignore_index=True))
    assert not any("negative canonical" in x for x in r.reasons), r.reasons


def test_a_market_not_yet_on_minus_one_is_told_to_set_it():
    """With shadow_sign +1 on a market posting −μ on every row, the reason still advises shadow_sign=-1."""
    c = S.case("nyiso")
    spec = dataclasses.replace(e1_spec(c.market), shadow_sign=1)
    r = check_e1(c.market, spec, S.run_e0(c), _canonical(c))
    assert any("needs shadow_sign=-1" in x for x in r.reasons), r.reasons


# ---- further cases of the rules above --------------------------------------------------------------------------------
def test_a_reg_up_requirement_beside_does_not_leak_free_headroom_into_spin():
    """The Spin case above with CAISO's Reg Up requirement (5 MW, nothing offered) beside the Spin one: free Reg Up
    headroom would serve the Spin requirement too and price Spin at $0. The Reg Up requirement is left out
    (unmodelled); Spin is 40 MW short at $100 as in the case above."""
    stack = MaskedDay(W.DAY, (1,), (MaskedOffer("A", 1, Curve(((100.0, 20.0),), "block"), area="CISO"),
                                    MaskedOffer("B", 1, Curve(((100.0, 50.0),), "block"), area="CISO",
                                                reserve={"spin": 3.0}, reserve_mw={"spin": 10.0})))
    reqs = (ReserveRequirement("ru_req", frozenset({"reg_up"}), "min", 5.0, curve=DemandCurve(((math.inf, 200.0),))),
            ReserveRequirement("spin_req", frozenset({"reg_up", "spin"}), "min", 50.0,
                               curve=DemandCurve(((math.inf, 100.0),))))
    for order in (reqs, reqs[::-1]):
        hour = E2Hour(1, W.interval_end(W.DAY, 1), (AreaSpec("CISO", price_cap=W.PRICE_CAP),), {"CISO": 150.0},
                      products=(REG_UP, SPIN), requirements=order)
        p, meta = copper_plate(hour, stack, SupplyMap.of(("CISO",), None, stack), {k: True for k in stack.keys()})
        s = p.solve()
        assert not meta["withheld"] and "reg_up" in meta["unmodelled"]
        assert s.mcp("spin", "CISO") == pytest.approx(100.0) and s.reserve_shortfall["spin_req"] == pytest.approx(40.0)


def test_the_penalty_flag_reads_the_side_the_dual_prices():
    """A row closed forward (upper 0; its only band is the $500 top) and 2,500 MW in reverse (first band $40), binding
    forward with no slack: g1 $20 at n1 (10 MW load) is held to 0 MW of export, g2 $120 serves n2's 50 MW, μ = $100.
    $100 is below the forward side's $500 first band, so no penalty priced it (the reverse side's $40 is not that
    side's)."""
    p = Problem()
    p.add_area(AreaSpec("A"))
    p.add_node(Node("n1", "A", load=10.0))
    p.add_node(Node("n2", "A", load=50.0))
    p.add_offer(Offer("g1", "n1", Curve(((1000.0, 20.0),), "block")))
    p.add_offer(Offer("g2", "n2", Curve(((1000.0, 120.0),), "block")))
    p.add_row(Row("rdt", {"n1": 1.0}, 0.0, lower=-2500.0, penalty="rdt"))
    s = p.solve(SolveOptions(classes=RDT))
    assert s.mu["rdt"] == pytest.approx(100.0) and s.violation["rdt"] == pytest.approx(0.0)
    assert s.penalty_priced[("constraint", "rdt")] is False


def test_a_committed_or_off_offer_cut_into_segments_is_accepted():
    """On or off, the minimum's cost is a constant that moves no commitment or price, so segments without
    min_energy stay accepted there (MISO's SteppedOffers on committed units)."""
    for status in ("on", "off"):
        assert _g1(status, True).three_part.status == status
    with pytest.raises(ClearingError, match="min_energy"):
        _g1("relaxed", True)
