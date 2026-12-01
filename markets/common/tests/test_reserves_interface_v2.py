"""The reserve framework reading what interface version 2 widened: symmetric products, products without a response
window, durations per market process, references in place of parameter keys, families of regions and the mileage
requirement kind. Each of these was written against a different branch, so this file holds the two together."""
from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timezone

import pytest

import samples
from reserve_toys import Toy

from chatlmp_markets.clearing import (DemandCurve, EnergyLimit, RampShare, ReserveError, Scenario, location_nodes,
                                      requirements_from_market)

END = datetime(2026, 3, 1, 17, tzinfo=timezone.utc)


# ---- symmetric products --------------------------------------------------------------------------------------------
@pytest.mark.parametrize("load,award", [(60.0, 40.0), (30.0, 30.0)])
def test_a_symmetric_award_needs_headroom_and_room_above_the_minimum(load, award):
    """100 MW unit, no minimum: 40 MW of headroom at 60 MW of load, 30 MW of room to come down at 30 MW."""
    t = Toy().node("n", load=load).product("REG", "symmetric")
    t.unit("g", "n", 100, 20, reserves={"REG": (100, 1.0)})
    t.req("reg", {"REG"}, 80, 500)
    s = t.solve()
    assert s.reserve[("g", "REG")] == pytest.approx(award)
    assert s.reserve_shortfall["reg"] == pytest.approx(80 - award)


def test_an_up_and_a_down_product_still_each_see_one_side():
    t = Toy().node("n", load=60.0).product("UP").product("DN", "down")
    t.unit("g", "n", 100, 20, reserves={"UP": (100, 1.0), "DN": (100, 1.0)})
    t.req("up", {"UP"}, 80, 500).req("dn", {"DN"}, 80, 500)
    s = t.solve()
    assert s.reserve[("g", "UP")] == pytest.approx(40.0)
    assert s.reserve[("g", "DN")] == pytest.approx(60.0)


@pytest.mark.parametrize("direction", ["up", "down"])
def test_a_symmetric_product_counts_in_an_energy_limit_of_either_direction(direction):
    t = Toy().node("n", load=30).product("REG", "symmetric", duration_h=2.0)  # 30 MW of room each way covers 20 MW
    t.unit("bat", "n", 100, 0.0, reserves={"REG": (50, 0.1)})
    t.extra.append(lambda p: p.add_energy_limit(EnergyLimit("soc", "bat", 40.0, direction)))
    t.req("reg", {"REG"}, 50, 500)
    assert t.solve().reserve[("bat", "REG")] == pytest.approx(20.0)


def test_a_scenario_refuses_a_symmetric_product():
    t = Toy().node("n").product("REG", "symmetric")
    t.extra.append(lambda p: p.add_scenario(Scenario("dep", {"REG"}, 0.5)))
    with pytest.raises(ReserveError, match="symmetric"):
        t.build()


def test_a_ramp_share_refuses_a_symmetric_product():
    t = Toy().node("n").product("REG", "symmetric")
    t.unit("g", "n", 100, 20, reserves={"REG": (100, 1.0)})
    t.extra.append(lambda p: p.add_ramp_share(RampShare("r", "g", 10.0, frozenset({"REG"}))))
    with pytest.raises(ReserveError, match="symmetric"):
        t.build()


# ---- no response window --------------------------------------------------------------------------------------------
def test_a_product_without_a_response_window_needs_its_minutes_stated_for_a_ramp_share():
    t = Toy().node("n").product("RC", minutes=None)
    t.unit("g", "n", 100, 20, reserves={"RC": (100, 1.0)})
    t.extra.append(lambda p: p.add_ramp_share(RampShare("r", "g", 10.0, frozenset({"RC"}))))
    with pytest.raises(ReserveError, match="no response window"):
        t.build()


def test_a_product_without_a_response_window_clears_and_can_state_its_ramp_minutes():
    t = Toy().node("n", load=10).product("RC", minutes=None)
    t.unit("g", "n", 100, 20, reserves={"RC": (100, 1.0)})
    t.extra.append(lambda p: p.add_ramp_share(RampShare("r", "g", 2.0, {"RC": 10.0})))
    t.req("rc", {"RC"}, 50, 500)
    assert t.solve().reserve[("g", "RC")] == pytest.approx(20.0)  # 2 MW/min for 10 minutes


# ---- durations per process -----------------------------------------------------------------------------------------
@pytest.mark.parametrize("process,award", [("da", 40.0), ("rt", 80.0)])
def test_an_energy_limit_reads_the_duration_of_its_process(process, award):
    t = Toy().node("n", load=10).product("REG", durations={"da": 1.0, "rt": 0.5})
    t.unit("bat", "n", 200, 0.0, reserves={"REG": (100, 0.1)})
    t.extra.append(lambda p: p.add_energy_limit(EnergyLimit("soc", "bat", 40.0, process=process)))
    t.req("reg", {"REG"}, 100, 500)
    assert t.solve().reserve[("bat", "REG")] == pytest.approx(award)


def test_a_product_with_only_process_durations_is_not_skipped_silently():
    t = Toy().node("n", load=10).product("REG", durations={"da": 1.0, "rt": 0.5})
    t.unit("bat", "n", 200, 0.0, reserves={"REG": (100, 0.1)})
    t.extra.append(lambda p: p.add_energy_limit(EnergyLimit("soc", "bat", 40.0)))
    t.req("reg", {"REG"}, 100, 500)
    with pytest.raises(ReserveError, match="duration per process"):
        t.solve()


def test_a_product_with_a_plain_duration_falls_back_to_it():
    t = Toy().node("n", load=10).product("REG", duration_h=2.0, durations={"rt": 0.5})
    t.unit("bat", "n", 200, 0.0, reserves={"REG": (100, 0.1)})
    t.extra.append(lambda p: p.add_energy_limit(EnergyLimit("soc", "bat", 40.0, process="da")))
    t.req("reg", {"REG"}, 100, 500)
    assert t.solve().reserve[("bat", "REG")] == pytest.approx(20.0)


# ---- from the data model -------------------------------------------------------------------------------------------
def _east_by_series(m):
    return replace(m, location_sets=tuple(replace(s, members="series:east") if s.id == "EAST" else s
                                          for s in m.location_sets))


def test_a_location_sets_members_can_be_a_reference():
    m = _east_by_series(samples.nyiso_like())
    p = Toy("NYCA").node("a").node("b").build()
    seen = []

    def resolve(text, end):
        seen.append((text, end))
        return ("b",)

    nodes = location_nodes(m, p, interval_end=END, resolve=resolve)
    assert nodes["EAST"] == {"b"} and seen == [("series:east", END)]


def test_a_requirement_quantity_can_be_a_reference():
    m = samples.nyiso_like()
    p = Toy("NYCA").node("w").build()
    nodes = location_nodes(m, p)
    quantity = {r.id: f"series:{r.id}" for r in m.requirements}
    m2 = replace(m, requirements=tuple(replace(r, quantity=quantity[r.id]) for r in m.requirements))
    curves = {r.curve: DemandCurve(((float("inf"), 100.0),)) for r in m.requirements if r.curve}
    values = {t: 100.0 + i for i, t in enumerate(quantity.values())}
    reqs, _ = requirements_from_market(m2, None, END, "EPT", nodes, curves=curves, resolve=lambda t, e: values[t])
    assert [r.quantity for r in reqs] == list(values.values())


def _family(m):
    return replace(m, location_sets=m.location_sets + (replace(m.location_sets[0], id="REGIONS", within=(),
                                                               members="series:regions", family=True),))


def test_a_family_of_regions_has_no_single_node_set():
    m = _family(samples.nyiso_like())
    p = Toy("NYCA").node("a").build()
    nodes = location_nodes(m, p, resolve=lambda t, e: pytest.fail(f"read {t}"), interval_end=END)
    assert "REGIONS" not in nodes


def test_a_requirement_over_a_family_is_refused_until_it_has_its_rows():
    m = _family(samples.nyiso_like())
    m2 = replace(m, requirements=(replace(m.requirements[0], locations="REGIONS"),) + m.requirements[1:])
    with pytest.raises(ReserveError, match="family of regions"):
        requirements_from_market(m2, None, END, "EPT", {"REGIONS": frozenset()}, resolve=lambda t, e: 1.0)


def test_a_mileage_requirement_is_a_valid_record_the_framework_refuses_to_clear():
    m = samples.nyiso_like()
    m2 = replace(m, requirements=(replace(m.requirements[0], kind="mileage"),) + m.requirements[1:])
    assert m2.requirements[0].kind == "mileage"
    with pytest.raises(ReserveError, match="no mileage rows"):
        requirements_from_market(m2, None, END, "EPT", {m.requirements[0].locations: frozenset()},
                                 resolve=lambda t, e: 1.0)


def test_a_parameter_table_still_serves_requirements_without_a_resolver():
    """The v1 path: no resolver, keys read from the table (date only used to build the table's row)."""
    from chatlmp_markets.model import Citation, Param
    from chatlmp_markets.params import ParamTable

    m = samples.nyiso_like()
    p = Toy("NYCA").node("w").build()
    nodes = location_nodes(m, p)
    day = date(2026, 1, 1)
    cite = Citation("MST", "2026-09-16", "§15.4.7")
    table = ParamTable("nyiso_like", [Param("nyiso_like", r.quantity, 100.0, day, None, cite, "high")
                                      for r in m.requirements])
    curves = {r.curve: DemandCurve(((float("inf"), 100.0),)) for r in m.requirements if r.curve}
    reqs, _ = requirements_from_market(m, table, END, "EPT", nodes, curves=curves)
    assert {r.quantity for r in reqs} == {100.0}
