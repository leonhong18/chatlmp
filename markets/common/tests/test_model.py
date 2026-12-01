"""The data model's records: immutability, field checks, cross-references."""
from __future__ import annotations

import dataclasses
from dataclasses import replace

import pytest

from chatlmp_markets import Market  # re-exported at the package's top
from chatlmp_markets.model import (Area, FrozenMap, Link, Location, ModelError, PenaltyClass, Product, Reference,
                                   Requirement, Rung, Run, WeightSet)
from samples import MARCY, nyiso_like, spp_like


def test_records_are_frozen_and_hashable():
    m = nyiso_like()
    with pytest.raises(dataclasses.FrozenInstanceError):
        m.id = "x"  # type: ignore[misc]
    assert hash(m) == hash(nyiso_like()) and m == nyiso_like()
    assert isinstance(m.areas, tuple) and isinstance(m.requirements[0].products, frozenset)


def test_containers_are_frozen_on_construction():
    areas = [Area("A", "east", MARCY, MARCY, "SMP")]
    from chatlmp_markets.model import Component

    c = Component("energy", {"da": "SMP"}, {"da": 1})
    assert isinstance(c.source_names, FrozenMap)
    with pytest.raises(TypeError):
        c.source_names["rt"] = "x"  # type: ignore[index]
    m = Market("a", "A", "UTC", areas=areas, components=[c])
    areas.append(Area("B", "east", MARCY, MARCY, "SMP"))
    assert len(m.areas) == 1
    r = Rung("E0", "m", "b", config={"hours": [1, 2]})
    assert r.config["hours"] == (1, 2) and hash(r)


@pytest.mark.parametrize("make, match", [
    (lambda: Area("A", "eastern", MARCY, MARCY, "SMP"), "interconnection"),
    (lambda: Link("L", "hvdc", "A", "B", "x", "y"), "kind"),
    (lambda: Location("N", "bus", "A"), "kind"),
    (lambda: WeightSet("w", "average", "m"), "rule"),
    (lambda: Product("p", "sideways", 10, True, False), "direction"),
    (lambda: Requirement("r", {"p"}, "A", "minimum", "q", None), "sense"),
    (lambda: PenaltyClass("c", ((0, 1),), "percent"), "basis"),
    (lambda: Run("r", "dispatch", (), "p", "integer", None, ()), "integers"),
    (lambda: Rung("E9", "m", "b"), "id"),
])
def test_literal_fields_are_checked(make, match):
    with pytest.raises(ModelError, match=match):
        make()


@pytest.mark.parametrize("make, match", [
    (lambda: Reference("bus"), "needs `bus`"),
    (lambda: Reference("weights", bus="X"), "needs `weights`"),
    (lambda: Link("L", "dc", "A", "A", "x", "y"), "itself"),
    (lambda: Link("L", "dc", "A", "B", "x", "y", loss=((10, 1), (5, 0))), "increase"),
    (lambda: Product("p", "up", -1, True, False), "response_min"),
    (lambda: Product("p", "up", 10, False, False), "neither"),
    (lambda: Requirement("r", set(), "A", "min", "q", None), "no product"),
    (lambda: Requirement("r", "spin", "A", "min", "q", None), "not a string"),
    (lambda: PenaltyClass("c", (), "pct"), "no bands"),
    (lambda: PenaltyClass("c", ((5, 1), (5, 2)), "pct"), "increase"),
    (lambda: WeightSet("w", "load_lagged", "m"), "lag"),
    (lambda: Area(" A", "east", MARCY, MARCY, "SMP"), "id"),
])
def test_field_rules(make, match):
    with pytest.raises(ModelError, match=match):
        make()


def test_an_external_penalty_needs_no_bands():
    assert PenaltyClass("m2m", (), "pct", external="miso.shadow_price").external


def test_cross_references():
    m = spp_like()
    with pytest.raises(ModelError, match="link 'west_dc' names area 'X'"):
        replace(m, links=(replace(m.links[0], b="X"),))
    with pytest.raises(ModelError, match="weight set 'nope'"):
        replace(m, locations=(Location("H", "hub", "SWPP", weights="nope"),))
    with pytest.raises(ModelError, match="two areas"):
        replace(m, areas=(*m.areas, m.areas[0]))
    with pytest.raises(ModelError, match="IANA"):
        replace(m, display_tz="Central")
    with pytest.raises(ModelError, match="neither components nor reserve products"):
        replace(m, runs=(m.runs[0], replace(m.runs[1], publishes={"energy", "mystery"})))


def test_lookups():
    m = nyiso_like()
    assert m.run("pricing").from_run == "dispatch" and m.product("op30").response_min == 30
    with pytest.raises(KeyError, match="has no run 'x'; it has: dispatch, pricing"):
        m.run("x")
