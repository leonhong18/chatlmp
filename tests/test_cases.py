"""Case parsing: sizes, transformer classification (the pandapower converter trap), geography."""
import numpy as np

from chatlmp.model.case import BRANCH_TRANSFORMER, F_BUS, T_BUS, classify_branches
from chatlmp.model.matpower import _parse_cells


def test_texas_sizes(texas):
    s = texas.summary()
    assert (s["buses"], s["branches"], s["generators"]) == (2007, 3043, 282)
    assert s["areas"] == 8
    assert abs(s["load_mw"] - 49775.5) < 0.1


def test_texas_transformers_classified(texas):
    """The case lists 562 transformers; pandapower's MATPOWER importer finds 0 because their tap is 1.0."""
    n_x = int(np.sum(texas.branch_kind == BRANCH_TRANSFORMER))
    assert n_x == 562 == texas.meta["aux_transformers"]
    # every generator step-up (13.8 kV → 345/115 kV) is a transformer even with tap ratio 1.0
    kv = texas.bus[:, 9]
    gsu = (kv[texas.f] == 13.8) | (kv[texas.t] == 13.8)
    assert np.all(texas.branch_kind[gsu] == BRANCH_TRANSFORMER)
    assert np.all(texas.branch[gsu, 8] == 1.0)


def test_texas_geography(texas):
    assert texas.geo
    assert -107 < texas.bus_lon.min() and texas.bus_lon.max() < -93
    assert 25 < texas.bus_lat.min() and texas.bus_lat.max() < 37
    assert set(texas.area_names.values()) == {"NCENT", "NORTH", "EAST", "SCENT", "WEST", "FWEST", "COAST", "SOUTH"}


def test_powerworld_apostrophes():
    assert _parse_cells(["'O'Donnell 115';", "'Plain 345';"]) == ["O'Donnell 115", "Plain 345"]


def test_texas_names_aligned(texas):
    assert len(texas.bus_names) == texas.nb
    assert texas.bus_names[texas.bus_index(2)] == "Dallas 115"


def test_ieee_sizes(ieee118, ieee300):
    assert (ieee118.nb, ieee118.nl, ieee118.ng) == (118, 186, 54)
    assert (ieee300.nb, ieee300.nl, ieee300.ng) == (300, 411, 69)
    assert not ieee118.geo and ieee118.bus_lon is not None


def test_classify_by_voltage_without_aux():
    bus = np.zeros((3, 13))
    bus[:, 0] = [1, 2, 3]
    bus[:, 9] = [345, 345, 138]
    branch = np.zeros((2, 13))
    branch[0, [F_BUS, T_BUS]] = [1, 2]
    branch[1, [F_BUS, T_BUS]] = [2, 3]
    branch[:, 8] = 1.0
    kinds = classify_branches(bus, branch)
    assert list(kinds) == ["line", "transformer"]
