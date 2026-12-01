"""The reserve framework's gate: cascade identities on PJM-, NYISO-, SPP- and MISO-shaped toy structures.

Each toy is one area with the market's product sets and location sets (fixtures/reserve_toys.py; quantities and
prices are made up). Three things are checked in every structure:
1. **The identity.** A product's clearing price at a node is the sum of the duals of every requirement whose
   product set and node set contain it (PJM's SRMCP = σ_SR + σ_PR + σ_30, NSRMCP = σ_PR + σ_30, SecRMCP = σ_30;
   SPP's MCP_RegUp = σ_RegUp + σ_RegUp+Spin + σ_OR; MISO's Reg MCP = σ_Reg + σ_Reg+Spin + σ_OR), zone rows included.
2. **The price is the marginal value.** Each MCP equals the objective saved by one free MW of that product at that
   node (`probe_value`, which reads no dual), so the substitution the identity encodes is the LP's own.
3. **The cascade.** When no zonal row binds, prices are uniform across nodes and fall with quality (spinning ≥
   10-minute ≥ 30-minute); a binding zonal minimum raises every product of its set inside the zone, and a binding
   zonal maximum (SPP's deliverability limit) lowers them; where an area and a zone are both short, their curves add.
"""
from __future__ import annotations

import math

import pytest

import samples
from reserve_toys import Toy, probe_value

from chatlmp_markets.clearing import DemandCurve, ResourceCap, location_nodes

INF = math.inf


def check_identity_and_probes(toy: Toy, s, products: dict[str, bool], nodes) -> None:
    """MCP = Σ containing duals (from the problem's own rows), and = the probe's marginal value."""
    p = s.problem
    for q, offline in products.items():
        for n in nodes:
            want = sum(s.sigma[r.id] for r in p.reserves.requirements.values()
                       if q in r.products and (r.nodes is None or n in r.nodes))
            assert s.mcp(q, n) == pytest.approx(want, abs=1e-9)
            assert s.mcp(q, n) == pytest.approx(probe_value(toy, q, n, offline=offline), abs=1e-6), (q, n)


def cascade(s, order: list[str], node: str) -> list[float]:
    prices = [s.mcp(q, node) for q in order]
    assert all(a >= b - 1e-9 for a, b in zip(prices, prices[1:])), (order, prices)
    return prices


# ---- PJM: synchronized ⊂ primary ⊂ 30-minute, RTO plus one sub-zone that counts toward it -------------------------
def pjm(mad_sr: float | None = None, mad_pr: float | None = None) -> Toy:
    t = Toy("RTO")
    t.node("n1").node("n2", load=500).node("n3").node("n4", load=300)
    t.product("SR", minutes=10).product("NSR", minutes=10, online=False, offline=True)
    t.product("SEC", minutes=30, offline=True)
    t.unit("a", "n1", 400, 20, reserves={"SR": (50, 1.0), "SEC": (80, 0.5)})
    t.unit("b", "n2", 300, 30, reserves={"SR": (60, 2.0), "SEC": (100, 0.5)})
    t.unit("c", "n3", 200, 35, reserves={"SR": (40, 1.5), "SEC": (60, 0.4)})
    t.unit("d", "n4", 150, 50, reserves={"SR": (80, 30.0)})
    t.unit("e", "n2", 100, 80, status="off", reserves={"NSR": (0, 4.0, 60), "SEC": (0, 0.2, 100)})
    t.unit("f", "n4", 60, 90, status="off", reserves={"NSR": (0, 5.0, 30)})
    t.extra.append(lambda p: p.add_resource_cap(ResourceCap("e_offline", "e", {"NSR", "SEC"}, 100)))
    # M11 §4.3.3: $850 up to the requirement (the $300 step beyond it is in test_reserves_framework)
    t.req("rto_sr", {"SR"}, 150, 850).req("rto_pr", {"SR", "NSR"}, 225, 850)
    t.req("rto_30", {"SR", "NSR", "SEC"}, 300, 850)
    mad = {"n3", "n4"}
    if mad_sr is not None:
        t.req("mad_sr", {"SR"}, mad_sr, 850, nodes=mad)
    if mad_pr is not None:
        t.req("mad_pr", {"SR", "NSR"}, mad_pr, 850, nodes=mad)
    return t


PJM = {"SR": False, "NSR": True, "SEC": False}


@pytest.mark.parametrize("mad", [(None, None), (70.0, 90.0)], ids=["rto-only", "sub-zone-slack"])
def test_pjm_prices_cascade_when_no_sub_zone_row_binds(mad):
    t = pjm(*mad)
    s = t.solve()
    assert all(abs(s.sigma[r]) < 1e-9 for r in s.sigma if r.startswith("mad"))
    check_identity_and_probes(t, s, PJM, ["n1", "n3"])
    sr, nsr, sec = cascade(s, ["SR", "NSR", "SEC"], "n1")
    assert sr > nsr > sec > 0  # every RTO row binds, so the cascade is strict
    assert sr == pytest.approx(s.sigma["rto_sr"] + s.sigma["rto_pr"] + s.sigma["rto_30"])
    assert nsr == pytest.approx(s.sigma["rto_pr"] + s.sigma["rto_30"])
    assert sec == pytest.approx(s.sigma["rto_30"])
    for q in PJM:
        assert s.mcp(q, "n3") == pytest.approx(s.mcp(q, "n1"))  # one price across the RTO


def test_pjm_sub_zone_binding_raises_its_products_inside_the_sub_zone():
    t = pjm(None, 140.0)
    s = t.solve()
    assert s.sigma["mad_pr"] > 1.0 and not s.penalty_priced[("requirement", "mad_pr")]  # redispatch, not the curve
    check_identity_and_probes(t, s, PJM, ["n1", "n3"])
    for n in ("n1", "n3"):
        cascade(s, ["SR", "NSR", "SEC"], n)
    for q in ("SR", "NSR"):
        assert s.mcp(q, "n3") == pytest.approx(s.mcp(q, "n1") + s.sigma["mad_pr"])
        assert ("requirement", "mad_pr") in s.mcp_terms(q, "n4")
        assert ("requirement", "mad_pr") not in s.mcp_terms(q, "n2")
    assert s.mcp("SEC", "n3") == pytest.approx(s.mcp("SEC", "n1"))  # 30-minute reserve is not in the sub-zone set
    assert s.procured["mad_pr"] == pytest.approx(140.0)


# ---- NYISO: spinning ⊂ 10-minute ⊂ 30-minute over NYCA ⊃ EAST ⊃ SENY ⊃ {NYC, LI} ----------------------------------
def nyiso(nyc30: float = 20.0, east10: float = 60.0) -> Toy:
    t = Toy("NYCA")
    t.node("nW", load=900).node("nF", load=300).node("nG", load=200).node("nJ", load=500).node("nK", load=150)
    t.product("SPIN", minutes=10).product("NSYN", minutes=10, online=False, offline=True)
    t.product("R30", minutes=30, offline=True)
    t.unit("w1", "nW", 1200, 18, reserves={"SPIN": (80, 1.0), "R30": (150, 0.5)})
    t.unit("w2", "nW", 400, 26, reserves={"SPIN": (60, 2.0), "R30": (100, 0.8)})
    t.unit("f1", "nF", 300, 30, reserves={"SPIN": (50, 2.5), "R30": (80, 1.0)})
    t.unit("g1", "nG", 200, 40, reserves={"SPIN": (30, 3.0), "R30": (40, 1.5)})
    t.unit("j1", "nJ", 300, 55, reserves={"SPIN": (40, 4.0), "R30": (60, 6.0)})
    t.unit("f2", "nF", 100, 70, reserves={"SPIN": (60, 45.0)})   # dear: used only when a regional row binds
    t.unit("j2", "nJ", 150, 75, reserves={"R30": (100, 40.0)})
    t.unit("jgt", "nJ", 80, 120, status="off", reserves={"NSYN": (0, 3.0, 50), "R30": (0, 2.0, 80)})
    t.unit("kgt", "nK", 60, 140, status="off", reserves={"NSYN": (0, 3.5, 30), "R30": (0, 2.5, 60)})
    t.extra.append(lambda p: p.add_resource_cap(ResourceCap("jgt_off", "jgt", {"NSYN", "R30"}, 80)))
    t.extra.append(lambda p: p.add_resource_cap(ResourceCap("kgt_off", "kgt", {"NSYN", "R30"}, 60)))
    t.extra.append(lambda p: setattr(t, "sets", location_nodes(
        samples.nyiso_like(), p, listed={"EAST": ["nF"], "SENY": ["nG"], "NYC": ["nJ"], "LI": ["nK"]})))
    return t


def nyiso_reqs(t: Toy, nyc30: float, east10: float) -> Toy:
    """MST §15.4.7's shape: NYCA spinning $775, 10-minute $750, 30-minute a staircase by shortfall; regional rows
    at $25 to $775."""
    probe = t.build()  # resolve the location sets once
    sets = t.sets
    t.reqs.clear()
    stair = DemandCurve(((50, 40.0), (50, 100.0), (55, 300.0), (INF, 750.0)))
    t.req("spin_nyca", {"SPIN"}, 180, 775).req("10t_nyca", {"SPIN", "NSYN"}, 240, 750)
    t.req("30_nyca", {"SPIN", "NSYN", "R30"}, 480, curve=stair)
    t.req("spin_east", {"SPIN"}, 30, 40, nodes=sets["EAST"]).req("10t_east", {"SPIN", "NSYN"}, east10, 775,
                                                                    nodes=sets["EAST"])
    t.req("30_seny", {"SPIN", "NSYN", "R30"}, 60, 500, nodes=sets["SENY"])
    t.req("10t_nyc", {"SPIN", "NSYN"}, 20, 25, nodes=sets["NYC"])
    t.req("30_nyc", {"SPIN", "NSYN", "R30"}, nyc30, 25, nodes=sets["NYC"])
    t.req("30_li", {"SPIN", "NSYN", "R30"}, 20, 25, nodes=sets["LI"])
    assert probe is not None and sets["SENY"] == frozenset({"nG", "nJ", "nK"}) and sets["NYCA"] >= sets["EAST"]
    return t


NYISO = {"SPIN": False, "NSYN": True, "R30": False}
NY_NODES = ["nW", "nF", "nG", "nJ", "nK"]


def test_nyiso_prices_cascade_and_are_uniform_when_no_regional_row_binds():
    t = nyiso_reqs(nyiso(), 20.0, 60.0)
    s = t.solve()
    regional = [r for r in s.sigma if not r.endswith("_nyca")]
    assert all(abs(s.sigma[r]) < 1e-9 for r in regional), {r: s.sigma[r] for r in regional}
    check_identity_and_probes(t, s, NYISO, ["nW", "nJ"])
    for q in NYISO:
        assert len({round(s.mcp(q, n), 9) for n in NY_NODES}) == 1, q
    spin, ten, thirty = cascade(s, ["SPIN", "NSYN", "R30"], "nW")
    assert spin > ten > thirty > 0


def test_nyiso_nested_regions_add_up_inside_new_york_city():
    t = nyiso_reqs(nyiso(), 220.0, 230.0)
    s = t.solve()
    assert s.sigma["30_nyc"] > 1e-3 and s.sigma["10t_east"] > 1e-3
    check_identity_and_probes(t, s, NYISO, ["nW", "nF", "nJ"])
    for n in NY_NODES:
        cascade(s, ["SPIN", "NSYN", "R30"], n)
    # NYC's 30-minute price = NYCA's + every containing region's dual (EAST holds no 30-minute row here)
    terms = s.mcp_terms("R30", "nJ")
    assert set(terms) == {("requirement", r) for r in ("30_nyca", "30_seny", "30_nyc")}
    assert s.mcp("R30", "nJ") == pytest.approx(s.mcp("R30", "nW") + s.sigma["30_seny"] + s.sigma["30_nyc"])
    assert s.mcp("SPIN", "nF") == pytest.approx(s.mcp("SPIN", "nW") + s.sigma["spin_east"] + s.sigma["10t_east"])
    assert s.mcp("SPIN", "nJ") > s.mcp("SPIN", "nF") > s.mcp("SPIN", "nW")


# ---- SPP: Reg-Up ⊂ Reg-Up+Spin ⊂ Reg-Up+Contingency Reserve, at the BAA and in reserve zones (min and max) ---------
def spp(z1_or_min: float = 10.0, z2_or_max: float | None = None, baa_or: float = 300.0,
        baa_curve: DemandCurve | None = None) -> Toy:
    t = Toy("SWPP")
    t.node("n1", load=400).node("n2", load=150).node("n3", load=50)
    t.product("REGUP", minutes=5, mileage=True).product("SPIN", minutes=10)
    t.product("SUPP", minutes=10, offline=True)
    t.unit("u1", "n1", 700, 20, reserves={"REGUP": (40, 3.0), "SPIN": (80, 1.0), "SUPP": (100, 0.5)})
    t.unit("u2", "n2", 300, 28, reserves={"REGUP": (30, 4.0), "SPIN": (60, 1.5), "SUPP": (60, 0.6)})
    t.unit("u3", "n3", 150, 45, reserves={"REGUP": (20, 6.0), "SPIN": (40, 5.0), "SUPP": (40, 2.0)})
    t.unit("ct3", "n3", 50, 110, status="off", reserves={"SUPP": (0, 1.0, 40)})
    # IMP §4.1.5.2: the contingency-reserve curve is a factor × $1,100 by shortage share (0.25, 0.5, 1.0)
    t.req("regup_baa", {"REGUP"}, 60, 600).req("regspin_baa", {"REGUP", "SPIN"}, 180, 600)
    t.req("or_baa", {"REGUP", "SPIN", "SUPP"}, baa_or,
          curve=baa_curve or DemandCurve(((0.25, 275.0), (0.25, 550.0), (INF, 1100.0)), basis="share"))
    t.req("or_z1", {"REGUP", "SPIN", "SUPP"}, z1_or_min, 100, nodes={"n3"}, kind="zonal")
    if z2_or_max is not None:
        t.req("or_z2_max", {"REGUP", "SPIN", "SUPP"}, z2_or_max, 50, nodes={"n1"}, sense="max",
              kind="deliverability")
    return t


SPP = {"REGUP": False, "SPIN": False, "SUPP": False}


def test_spp_price_cascading_with_no_zone_row_binding():
    t = spp()
    s = t.solve()
    assert abs(s.sigma["or_z1"]) < 1e-9
    check_identity_and_probes(t, s, SPP, ["n1", "n3"])
    reg, spin, supp = cascade(s, ["REGUP", "SPIN", "SUPP"], "n1")
    assert reg == pytest.approx(s.sigma["regup_baa"] + s.sigma["regspin_baa"] + s.sigma["or_baa"])
    assert spin == pytest.approx(s.sigma["regspin_baa"] + s.sigma["or_baa"])
    assert supp == pytest.approx(s.sigma["or_baa"])
    assert reg > spin > supp > 0


def test_spp_zone_maximum_lowers_the_zone_price():
    t = spp(z2_or_max=60.0)
    s = t.solve()
    assert s.sigma["or_z2_max"] < -1e-3  # a binding maximum has a dual ≤ 0
    assert s.procured["or_z2_max"] == pytest.approx(60.0)
    check_identity_and_probes(t, s, SPP, ["n1", "n2"])
    for q in SPP:
        assert s.mcp(q, "n1") == pytest.approx(s.mcp(q, "n2") + s.sigma["or_z2_max"])
        assert s.mcp(q, "n1") < s.mcp(q, "n2")
    for n in ("n1", "n2"):
        cascade(s, ["REGUP", "SPIN", "SUPP"], n)


def test_spp_balancing_area_and_zone_curves_add():
    """Both the BAA's contingency reserve and zone 1's are short: a zone resource's price is the BAA curve's step
    price plus the zone curve's (IMP §4.1.5: the BAA's and the zone's curves add up)."""
    t = spp(z1_or_min=150.0, baa_or=520.0)
    s = t.solve()
    assert s.reserve_shortfall["or_baa"] > 1 and s.reserve_shortfall["or_z1"] > 1
    assert s.penalty_priced[("requirement", "or_baa")] and s.penalty_priced[("requirement", "or_z1")]
    assert s.sigma["or_z1"] == pytest.approx(100.0)
    assert s.sigma["or_baa"] in (pytest.approx(275.0), pytest.approx(550.0), pytest.approx(1100.0))
    assert s.mcp("SUPP", "n3") == pytest.approx(s.sigma["or_baa"] + 100.0)
    assert s.mcp("SUPP", "n1") == pytest.approx(s.sigma["or_baa"])
    check_identity_and_probes(t, s, SPP, ["n1", "n3"])


# ---- MISO: Reg ⊂ Reg+Spin ⊂ Operating Reserve, zonal minimums, a per-resource cap --------------------------------
def miso(zone_or: float = 20.0, share: float | None = None) -> Toy:
    t = Toy("MISO")
    t.node("n1", load=500).node("n2", load=200).node("n3", load=150)
    t.product("REG", minutes=5).product("SPIN", minutes=10).product("SUPP", minutes=10, offline=True)
    t.unit("m1", "n1", 900, 22, reserves={"REG": (100, 2.0), "SPIN": (120, 1.0), "SUPP": (150, 0.3)})
    t.unit("m2", "n2", 400, 30, reserves={"REG": (40, 5.0), "SPIN": (80, 2.0), "SUPP": (80, 0.8)})
    t.unit("m3", "n3", 300, 42, reserves={"REG": (30, 20.0), "SPIN": (50, 15.0), "SUPP": (60, 12.0)})
    t.unit("ct", "n3", 80, 100, status="off", reserves={"SUPP": (0, 2.0, 70)})
    # Att. B §§4.2.5: each nested requirement with a market-wide curve; zonal minimums on operating reserve
    t.req("reg", {"REG"}, 80, 500, share_cap=share).req("regspin", {"REG", "SPIN"}, 250, 98)
    t.req("or", {"REG", "SPIN", "SUPP"}, 450, 1100)
    t.req("or_z3", {"REG", "SPIN", "SUPP"}, zone_or, 1100, nodes={"n3"}, kind="zonal")
    return t


MISO = {"REG": False, "SPIN": False, "SUPP": False}


def test_miso_nested_prices_with_no_zonal_minimum_binding():
    t = miso()
    s = t.solve()
    assert abs(s.sigma["or_z3"]) < 1e-9
    check_identity_and_probes(t, s, MISO, ["n1", "n3"])
    reg, spin, supp = cascade(s, ["REG", "SPIN", "SUPP"], "n2")
    assert reg == pytest.approx(s.sigma["reg"] + s.sigma["regspin"] + s.sigma["or"])
    assert reg >= spin >= supp > 0 and reg > supp


def test_miso_zonal_minimum_and_per_resource_cap():
    t = miso(zone_or=120.0, share=0.4)
    s = t.solve()
    assert s.sigma["or_z3"] > 1e-3
    assert s.reserve[("m1", "REG")] == pytest.approx(0.4 * 80)  # the share cap binds on the cheap regulator
    assert not s.penalty_priced[("requirement", "reg")]
    check_identity_and_probes(t, s, MISO, ["n1", "n3"])
    for n in ("n1", "n3"):
        cascade(s, ["REG", "SPIN", "SUPP"], n)
    for q in MISO:
        assert s.mcp(q, "n3") == pytest.approx(s.mcp(q, "n1") + s.sigma["or_z3"])
