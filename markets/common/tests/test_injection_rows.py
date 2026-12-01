"""The injection-row gate: aggregate-injection rows from `model.InjectionRow` records.

- MISO's RDT on a three-region toy: its dual appears in every node's congestion component, and a brute force (no LP)
  agrees with the prices.
- IESO's radial intertie with an hour-to-hour NISL row binding: sequential hours through the `delta` row, and a joint
  two-hour problem whose NISL dual enters both hours' intertie prices.
- NYISO's DNI rows and SPP's Instantaneous Load Capacity.
"""
from __future__ import annotations

import math
from datetime import date, datetime, timezone

import pytest

from chatlmp_markets.clearing import (AreaSpec, Bid, Curve, LinkSpec, Node, Offer, Problem, Row, SolveOptions, ThreePart,
                                      assemble, injection_rows_from_market, intertie_split)
from chatlmp_markets.model import (Area, Citation, InjectionRow, Link, Location, LocationSet, Market, Param, PenaltyClass,
                                   Reference)
from chatlmp_markets.params import ParamTable

CITE = Citation("Toy tariff", "2026-11-08", "§1")
BUS = Reference("bus", bus="n")
D0 = date(2026, 1, 1)
WHEN = datetime(2026, 6, 1, 18, tzinfo=timezone.utc)


def table(rows) -> ParamTable:
    return ParamTable("toy", [Param("toy", k, v, D0, None, CITE, "high") for k, v in rows])


def market(**over) -> Market:
    kw = dict(id="toy", title="toy", display_tz="UTC", areas=(Area("MISO", "east", BUS, BUS, "MEC"),),
              locations=(Location("n", "node", "MISO"),))
    kw.update(over)
    return Market(**kw)


# ---- the RDT three-region toy --------------------------------------------------------------------------------------
LOADS = {"n": 200.0, "c": 100.0, "s": 400.0}
OFFERS = {"n": [(1000.0, 10.0)], "c": [(300.0, 25.0)], "s": [(600.0, 50.0)]}
NS, SN = 150.0, 100.0  # North/Central → South and South → North/Central limits, MW
NC = ("n", "c")


def rdt_market() -> Market:
    sets = (LocationSet("north_central", ("MISO",)),)
    row = InjectionRow("rdt", "transfer", limit="rdt.ns", reverse_limit="rdt.sn", sets={"north_central": 1.0})
    return market(location_sets=sets, injection_rows=(row,))


def rdt_table() -> ParamTable:
    return table([("rdt.ns", NS), ("rdt.sn", SN)])


def rdt_problem(rows) -> Problem:
    p = Problem()
    p.add_area(AreaSpec("MISO"))
    for n, load in LOADS.items():
        p.add_node(Node(n, "MISO", load=load))
    for n, blocks in OFFERS.items():
        p.add_offer(Offer(n, n, Curve.blocks(blocks)))
    p.add_rows(rows)
    return p


def merit_cost(blocks, q):
    """Cheapest cost of q MW from (width, price) blocks; inf when short."""
    if q < -1e-9:
        return math.inf
    cost, left = 0.0, q
    for w, pr in sorted(blocks, key=lambda b: b[1]):
        take = min(w, left)
        cost += take * pr
        left -= take
    return cost if left <= 1e-9 else math.inf


def rdt_brute(loads) -> tuple[float, float]:
    """The cheapest system cost and its North/Central export x, under the RDT. x is North/Central's net injection; each
    side then buys its own load plus or minus x from its merit order. The cost is piecewise linear in x, so the
    minimum is at a limit or a block end."""
    nc_blocks = [b for n in NC for b in OFFERS[n]]
    load_nc = sum(loads[n] for n in NC)
    s_blocks = OFFERS["s"]
    cand = {NS, -SN, 0.0}
    cand |= {sum(w for w, _ in nc_blocks) - load_nc, sum(w for w, _ in s_blocks) * -1 + loads["s"]}
    acc = 0.0
    for w, _ in sorted(nc_blocks, key=lambda b: b[1]):
        acc += w
        cand.add(acc - load_nc)
    best, bx = math.inf, None
    for x in sorted(cand):
        if x > NS + 1e-9 or x < -SN - 1e-9:
            continue
        c = merit_cost(nc_blocks, load_nc + x) + merit_cost(s_blocks, loads["s"] - x)
        if c < best - 1e-9:
            best, bx = c, x
    return best, bx


def brute_price(node: str, d: float = 1e-3) -> float:
    base, _ = rdt_brute(LOADS)
    up, _ = rdt_brute({**LOADS, node: LOADS[node] + d})
    return (up - base) / d


def rdt_solved():
    rows = injection_rows_from_market(rdt_market(), rdt_table(), WHEN, "UTC", members={"north_central": NC})
    return rows, rdt_problem(rows).solve()


def test_rdt_binds_and_the_prices_match_the_brute_force():
    rows, s = rdt_solved()
    assert (rows[0].upper, rows[0].lower, rows[0].kind) == (NS, -SN, "aggregate")
    cost, x = rdt_brute(LOADS)
    assert x == pytest.approx(NS)  # the export is at its limit
    assert s.objective == pytest.approx(cost)
    assert s.row_flow["rdt"] == pytest.approx(NS) and s.eta["rdt"] == pytest.approx(40.0)
    for n in LOADS:
        assert s.lmp(n) == pytest.approx(brute_price(n), abs=1e-3), n


def test_rdt_dual_enters_every_nodes_congestion_component_against_a_load_weighted_reference():
    """MISO prices against load-weighted weights, so the row is written against that reference and its dual is in the
    MCC of every node, including those whose coefficient on the row is zero (BPM-002 eq. 5-7)."""
    rows, s = rdt_solved()
    total = sum(LOADS.values())
    w = {n: LOADS[n] / total for n in LOADS}
    pr = assemble(s, references={"MISO": w})
    lam = sum(w[n] * s.lmp(n) for n in LOADS)
    assert pr["n"]["energy"] == pytest.approx(lam)
    share = sum(w[n] for n in NC)
    for n, price in pr.items():
        coeff = 1.0 if n in NC else 0.0
        assert price["congestion"] == pytest.approx(-s.eta["rdt"] * (coeff - share)), n
        assert abs(price["congestion"]) > 1.0, n
        assert price["lmp"] == pytest.approx(brute_price(n), abs=1e-3), n


def inyc() -> dict[str, float]:
    """Injection coefficients against the load-weighted reference: every node's is nonzero (InyC(k,r))."""
    total = sum(LOADS.values())
    share = sum(LOADS[n] for n in NC) / total
    return {n: (1.0 if n in NC else 0.0) - share for n in LOADS}


def test_injection_coefficients_put_the_dual_in_every_node_with_the_same_prices():
    """Published coefficients, read through `members`, give the same dispatch and prices with no re-reference."""
    t = rdt_table()
    row = InjectionRow("rdt", "transfer", limit="rdt.ns", reverse_limit="rdt.sn", members="series:rdt.inyc")
    m = market(injection_rows=(row,))

    def resolve(text, when):
        return inyc() if text == "series:rdt.inyc" else t.at_interval(text, when, "UTC").value

    rows = injection_rows_from_market(m, t, WHEN, "UTC", resolve=resolve)
    s = rdt_problem(rows).solve()
    pr = assemble(s)
    for n, c in inyc().items():
        assert abs(c) > 0.1
        assert pr[n]["congestion"] == pytest.approx(-s.eta["rdt"] * c)
        assert pr[n]["lmp"] == pytest.approx(brute_price(n), abs=1e-3)
    assert pr["n"]["energy"] == pytest.approx(sum(LOADS[n] * pr[n]["lmp"] for n in LOADS) / sum(LOADS.values()))


def test_members_coefficients_are_required_when_there_is_no_resolver():
    row = InjectionRow("rdt", "transfer", limit="rdt.ns", members="series:rdt.inyc")
    with pytest.raises(Exception, match="pass them as"):
        injection_rows_from_market(market(injection_rows=(row,)), rdt_table(), WHEN, "UTC")


def test_rdt_at_a_penalty_step_is_flagged():
    """Schedule 28B's first step is $40 at the limit; a binding row priced by it is penalty-priced."""
    pc = PenaltyClass("rdt", ((0, 40.0),), "margin_mw")
    row = InjectionRow("rdt", "transfer", limit="rdt.ns", reverse_limit="rdt.sn", sets={"north_central": 1.0}, penalty="rdt")
    m = market(location_sets=(LocationSet("north_central", ("MISO",)),), injection_rows=(row,), penalty_classes=(pc,))
    rows = injection_rows_from_market(m, rdt_table(), WHEN, "UTC", members={"north_central": NC})
    s = rdt_problem(rows).solve(SolveOptions(classes=m.penalty_classes))
    assert s.eta["rdt"] == pytest.approx(40.0) and s.penalty_priced[("aggregate", "rdt")] is True


# ---- IESO's NISL ------------------------------------------------------------------------------------------------------
IMPORT, INTERNAL, SINK = 15.0, 40.0, 5.0  # $/MWh: the import, internal generation, a low-value load
LIM = 400.0


def nisl_market() -> Market:
    areas = (Area("ONT", "east", BUS, BUS, "SPL"), Area("MI", "east", BUS, BUS, "ICP"))
    link = Link("MI-ONT", "radial_intertie", "MI", "ONT", "lim", "lim")
    row = InjectionRow("nisl", "nisl", limit="nisl.mw", reverse_limit="nisl.mw", links={"MI-ONT": 1.0}, delta=True,
                       component="nisl")
    return market(areas=areas, links=(link,), locations=(Location("n", "node", "ONT"),), injection_rows=(row,))


NISL_TABLE = table([("nisl.mw", 150.0), ("lim", LIM)])


def nisl_hour(load: float, prior: float | None) -> tuple[Problem, object]:
    p = Problem()
    p.add_area(AreaSpec("ONT"))
    p.add_area(AreaSpec("MI"))
    p.add_node(Node("ont", "ONT", load=load))
    p.add_node(Node("mi", "MI"))
    p.add_offer(Offer("gen", "ont", Curve.blocks([(1000.0, INTERNAL)])))
    p.add_offer(Offer("import", "mi", Curve.blocks([(600.0, IMPORT)])))
    p.add_bid(Bid("sink", "ont", Curve.blocks([(600.0, SINK)], side="bid")))  # takes an import NISL holds up
    p.add_link(LinkSpec("MI-ONT", "radial_intertie", "MI", "ONT", LIM, LIM, at_b="ont"))
    p.add_rows(injection_rows_from_market(nisl_market(), NISL_TABLE, WHEN, "UTC", delta_rows=prior is not None,
                                          prior={"MI-ONT": prior or 0.0}))
    return p, p.solve()


def best_flow(load: float, prior: float | None, step: float = 1.0) -> tuple[float, float]:
    """Scan the intertie's flow (no LP): the cheapest flow and its cost."""
    lo, hi = -LIM, LIM
    if prior is not None:
        lo, hi = max(lo, prior - 150.0), min(hi, prior + 150.0)
    best, bf = math.inf, None
    f = max(lo, 0.0)
    while f <= hi + 1e-9:
        c = f * IMPORT + max(load - f, 0.0) * INTERNAL - max(f - load, 0.0) * SINK
        if c < best - 1e-9:
            best, bf = c, f
        f += step
    return bf, best


def test_nisl_is_disregarded_in_the_first_hour():
    _, s = nisl_hour(500.0, None)
    assert "nisl" not in s.eta and s.flows["MI-ONT"] == pytest.approx(LIM)


def test_nisl_binds_hour_to_hour_and_prices_into_the_intertie():
    _, s1 = nisl_hour(500.0, None)
    prior = s1.flows["MI-ONT"]
    # the next hour's load falls, so the schedule wants to drop: NISL holds it within 150 MW of the prior flow, and
    # what the load cannot take goes to the low-value bid
    p, s2 = nisl_hour(200.0, prior)
    bf, cost = best_flow(200.0, prior)
    assert s2.flows["MI-ONT"] == pytest.approx(prior - 150.0) == pytest.approx(bf)
    assert s2.objective == pytest.approx(cost)
    assert s2.eta["nisl"] == pytest.approx(-10.0)  # the lower side binds: the import is held up
    sp = intertie_split(s2, "MI-ONT")
    assert (sp["zone"], sp["internal"]) == pytest.approx((IMPORT, SINK))
    assert sp["zone"] == pytest.approx(sp["internal"] + sp["ext_cong"] + sp["nisl"])
    assert sp["nisl"] == pytest.approx(10.0) and sp["ext_cong"] == pytest.approx(0.0)
    assert assemble(s2)["ont"]["lmp"] == pytest.approx(s2.lam["ONT"])


def test_nisl_binds_when_imports_rise_too():
    _, s = nisl_hour(500.0, 100.0)  # imports want 400, NISL allows 250
    assert s.flows["MI-ONT"] == pytest.approx(250.0)
    sp = intertie_split(s, "MI-ONT")
    assert sp["zone"] == pytest.approx(IMPORT) and sp["internal"] == pytest.approx(INTERNAL)
    assert sp["nisl"] == pytest.approx(IMPORT - INTERNAL)  # −$25: the import is held back, so the zone is cheap


def test_a_joint_two_hour_nisl_row_prices_both_hours():
    """IESO's PNISL is "backward/forward" (App. 7.5 §23.3.2): when two hours are one problem, the row's dual enters each
    hour's intertie price with the row's sign. Hour 1's import is held up by its low load, hour 2 cannot rise above it
    plus the NISL; one more MW in hour 1 also frees one in hour 2, so hour 1's internal price is below the import
    offer."""
    p = Problem()
    for h in (1, 2):
        p.add_area(AreaSpec(f"ONT{h}"))
        p.add_area(AreaSpec(f"MI{h}"))
        p.add_node(Node(f"ont{h}", f"ONT{h}", load={1: 100.0, 2: 300.0}[h]))
        p.add_node(Node(f"mi{h}", f"MI{h}"))
        p.add_offer(Offer(f"gen{h}", f"ont{h}", Curve.blocks([(1000.0, INTERNAL)])))
        p.add_offer(Offer(f"import{h}", f"mi{h}", Curve.blocks([(600.0, IMPORT)])))
        p.add_link(LinkSpec(f"L{h}", "radial_intertie", f"MI{h}", f"ONT{h}", LIM, LIM, at_b=f"ont{h}"))
    p.add_row(Row("nisl", {}, 50.0, lower=-50.0, links={"L2": 1.0, "L1": -1.0}, kind="aggregate", cls="nisl",
                  component="nisl"))
    s = p.solve()
    assert (s.flows["L1"], s.flows["L2"]) == pytest.approx((100.0, 150.0))
    assert s.eta["nisl"] == pytest.approx(25.0)
    for link in ("L1", "L2"):
        sp = intertie_split(s, link)
        assert sp["zone"] == pytest.approx(sp["internal"] + sp["ext_cong"] + sp["nisl"]), link
    assert intertie_split(s, "L1")["nisl"] == pytest.approx(25.0)   # backward: hour 1 is priced up
    assert intertie_split(s, "L2")["nisl"] == pytest.approx(-25.0)  # forward: hour 2 is priced down
    assert s.lmp("ont1") == pytest.approx(-10.0) and s.lmp("ont2") == pytest.approx(INTERNAL)


# ---- NYISO's DNI ------------------------------------------------------------------------------------------------------
def test_a_dni_row_binds_on_a_proxy_bus_and_prices_its_congestion():
    row = InjectionRow("synth_dni", "interchange", limit="dni.hq.up", reverse_limit="dni.hq.dn", sets={"hq": 1.0},
                       published=("SYNTH ACTIVE DNI",))
    sets = (LocationSet("hq", ("NYCA",)),)
    m = market(areas=(Area("NYCA", "east", BUS, BUS, "LBMP"),), location_sets=sets, injection_rows=(row,),
               locations=(Location("n", "node", "NYCA"), Location("hq", "proxy", "NYCA")))
    t = table([("dni.hq.up", 300.0), ("dni.hq.dn", 300.0)])
    p = Problem()
    p.add_area(AreaSpec("NYCA"))
    p.add_node(Node("n", "NYCA", load=500.0))
    p.add_node(Node("hq", "NYCA"))
    p.add_offer(Offer("gen", "n", Curve.blocks([(1000.0, 40.0)])))
    p.add_offer(Offer("hq_import", "hq", Curve.blocks([(600.0, 20.0)])))
    p.add_rows(injection_rows_from_market(m, t, WHEN, "UTC", members={"hq": ["hq"]}))
    s = p.solve()
    pr = assemble(s)
    assert s.dispatch["hq_import"] == pytest.approx(300.0) and s.eta["synth_dni"] == pytest.approx(20.0)
    assert pr["hq"]["lmp"] == pytest.approx(20.0) and pr["hq"]["congestion"] == pytest.approx(-20.0)
    assert pr["n"]["lmp"] == pytest.approx(40.0) and pr["n"]["congestion"] == pytest.approx(0.0)


# ---- SPP's Instantaneous Load Capacity -----------------------------------------------------------------------------
def ilc_market() -> Market:
    row = InjectionRow("ilc", "capacity", floor="ilc.mw", sets={"SWPP": 1.0}, component="ilc")
    return market(areas=(Area("SWPP", "east", BUS, BUS, "MEC"),), location_sets=(), injection_rows=(row,),
                  locations=(Location("n", "node", "SWPP"),))


def ilc_problem(floor: float) -> Problem:
    t = table([("ilc.mw", floor)])
    p = Problem()
    p.add_area(AreaSpec("SWPP"))
    p.add_node(Node("n", "SWPP", load=100.0))
    p.add_offer(Offer("cheap", "n", Curve.blocks([(120.0, 10.0)]), three_part=ThreePart(0.0, 0.0, 0)))
    p.add_offer(Offer("reserve", "n", Curve.blocks([(80.0, 90.0)]), three_part=ThreePart(0.0, 200.0, 10)))
    p.add_offer(Offer("virtual", "n", Curve.blocks([(20.0, 5.0)])))
    rows = injection_rows_from_market(ilc_market(), t, WHEN, "UTC", members={"SWPP": ["cheap", "reserve"]})
    p.add_rows(rows)
    return p


def test_ilc_commits_capacity_with_no_price_and_counts_resources_only():
    """The floor is on committed capacity of the listed resources, not energy: the expensive unit is committed for it
    and the LMP stays the cheap unit's. The virtual offer counts nothing toward it."""
    s = ilc_problem(150.0).solve()
    assert s.commitment == {"cheap": 1, "reserve": 1}
    assert s.dispatch["reserve"] == pytest.approx(10.0)  # at its minimum, the energy goes to the cheap unit
    assert s.lmp("n") == pytest.approx(10.0) and s.row_flow["ilc"] == pytest.approx(200.0)
    d = next(d for d in s.duals() if d.id == "ilc")
    assert d.in_lmp is False
    assert "ilc" not in assemble(s)["n"]


def test_ilc_that_does_not_bind_commits_nothing_extra():
    s = ilc_problem(120.0).solve()
    assert s.commitment["reserve"] == 0 and s.row_flow["ilc"] == pytest.approx(120.0)


def test_ilc_short_is_infeasible():
    assert not ilc_problem(250.0).solve().ok


def test_ilc_offers_outside_the_problem_are_refused_and_removed_ones_count_nothing():
    p = ilc_problem(100.0)
    with pytest.raises(Exception, match="unknown offer"):
        p.add_row(Row("other", {}, None, lower=1.0, kind="aggregate", capacity={"ghost": 1.0}))
    p.remove_offer("reserve")
    assert p.solve().row_flow["ilc"] == pytest.approx(120.0)


@pytest.mark.parametrize("kw, match", [
    (dict(limit="x", floor=None, sets={"A": 1.0}), "needs a floor"),
    (dict(floor="x", links={"l": 1.0}), "takes no limit"),
    (dict(floor="x", limit="y", sets={"A": 1.0}), "takes no limit"),
])
def test_a_capacity_row_must_be_a_floor(kw, match):
    with pytest.raises(Exception, match=match):
        InjectionRow("ilc", "capacity", **kw)


def test_a_floor_and_a_reverse_limit_cannot_both_bound_it():
    with pytest.raises(Exception, match="both bound it"):
        InjectionRow("x", "other", floor="a", reverse_limit="b", sets={"A": 1.0})


def test_a_capacity_row_has_no_nodes_or_links():
    with pytest.raises(Exception, match="no nodes or links"):
        Row("x", {"n": 1.0}, None, lower=1.0, kind="aggregate", capacity={"u": 1.0})
    with pytest.raises(Exception, match="no nodes or links"):
        Row("x", {}, None, lower=1.0, capacity={"u": 1.0})


def test_a_generic_floor_is_a_lower_limit_on_injections():
    row = InjectionRow("g", "other", floor="f", sets={"south": 1.0})
    m = market(location_sets=(LocationSet("south", ("MISO",)),), injection_rows=(row,))
    got = injection_rows_from_market(m, table([("f", -30.0)]), WHEN, "UTC", members={"south": ["n"]})[0]
    assert got.lower == -30.0 and got.upper is None and dict(got.nodes) == {"n": 1.0}
