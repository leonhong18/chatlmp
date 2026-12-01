"""PSS/E .con / .mon / .sub: what a file leaves out, or says twice, is read as the module's own rules say and reported.

* An outage named without a circuit id means circuit '1' (the module's rule, and PSS/E's default id), but beside a
  multi-section line between the same buses it opened the multi-section line's sections instead of the ordinary
  circuit 1, with no warning.
* A .mon voltage range's second (emergency) pair is kept but no check applies it: the import report now says so.
* Two SUBSYSTEM blocks of one label: every reference resolves to the first, and the report now says the second is unused.
"""
from __future__ import annotations

import json

import numpy as np
import pytest

from chatlmp.importers.psse_aux import read_con, read_mon, read_sub, resolve_contingencies, resolve_monitor
from chatlmp.model.case import BR_STATUS, Case


@pytest.fixture
def case() -> Case:
    """Buses 1, 2 and 9 (a multi-section line's dummy bus): an ordinary circuit '1' from 1 to 2 (row 0), and the
    multi-section line '&1' from 1 to 2 through 9 (rows 1 and 2), and a 2-3 line to a load."""
    bus = np.array([[1, 3, 0, 0, 0, 0, 1, 1, 0, 345, 1, 1.1, 0.9],
                    [2, 1, 50, 10, 0, 0, 1, 1, 0, 345, 1, 1.1, 0.9],
                    [3, 1, 30, 5, 0, 0, 1, 1, 0, 345, 1, 1.1, 0.9],
                    [9, 1, 0, 0, 0, 0, 1, 1, 0, 345, 1, 1.1, 0.9]], dtype=float)
    gen = np.array([[1, 80, 0, 50, -50, 1, 100, 1, 200, 0]], dtype=float)
    pairs = [(1, 2), (1, 9), (9, 2), (2, 3)]
    branch = np.zeros((len(pairs), 13))
    for k, (f, t) in enumerate(pairs):
        branch[k, :6] = [f, t, 0.01, 0.1, 0.0, 100.0]
        branch[k, 8] = 1.0
        branch[k, BR_STATUS] = 1.0
    return Case(id="t", name="t", base_mva=100.0, bus=bus, gen=gen, branch=branch,
                bus_names=["ONE", "TWO", "THREE", "MID"], branch_ckt=["1", "1", "1", "1"],
                meta={"gen_ids": ["1"], "psse": {"multisection": [{"i": 1, "j": 2, "id": "&1", "branches": [1, 2]}]}})


def _opens(case, con_text: str):
    cons, autos, rep = read_con(con_text)
    res = resolve_contingencies(case, cons, autos, report=rep)
    return {r.name: sorted(r.branches) for r in res}, rep.as_dict()


def test_an_outage_without_a_circuit_id_is_circuit_1(case):
    got, rep = _opens(case, "CONTINGENCY 'NO_CKT'\n  OPEN BRANCH FROM BUS 1 TO BUS 2\nEND\n"
                            "CONTINGENCY 'CKT1'\n  OPEN BRANCH FROM BUS 1 TO BUS 2 CKT 1\nEND\n"
                            "CONTINGENCY 'MS'\n  OPEN BRANCH FROM BUS 1 TO BUS 2 CKT &1\nEND\nEND\n")
    assert got["CKT1"] == [0] and got["MS"] == [1, 2]
    assert got["NO_CKT"] == got["CKT1"], got  # the ordinary circuit 1, as an explicit CKT 1
    w = [x for x in rep["warnings"] if "circuit id" in x["message"]]  # it says which one it took, and the other
    assert len(w) == 1 and w[0]["count"] == 1 and "&1" in json.dumps(w[0]), rep["warnings"]


def test_a_lone_multisection_line_named_without_its_id_is_still_found(case):
    lone = case.copy()
    lone.branch = lone.branch[1:]  # no ordinary circuit between 1 and 2 any more
    lone.branch_ckt = lone.branch_ckt[1:]
    lone.meta = {**lone.meta, "psse": {"multisection": [{"i": 1, "j": 2, "id": "&1", "branches": [0, 1]}]}}
    got, _ = _opens(lone, "CONTINGENCY 'NO_CKT'\n  OPEN BRANCH FROM BUS 1 TO BUS 2\nEND\nEND\n")
    assert got["NO_CKT"] == [0, 1]


def test_an_emergency_voltage_range_is_reported_as_not_applied(case):
    spec, rep = read_mon("MONITOR VOLTAGE RANGE AREA 1 0.95 1.05 0.90 1.10\nEND\n")
    assert spec.voltage_ranges[0].emergency == (0.9, 1.1)
    resolve_monitor(case, spec, (), rep)
    w = [x for x in rep.as_dict()["warnings"] if "emergency" in x["message"]]
    assert w and "normal" in w[0]["message"], rep.as_dict()["warnings"]
    spec, rep = read_mon("MONITOR VOLTAGE RANGE AREA 1 0.95 1.05\nEND\n")
    resolve_monitor(case, spec, (), rep)
    assert not [x for x in rep.as_dict()["warnings"] if "emergency" in x["message"]]


def test_a_repeated_subsystem_label_is_reported(case):
    subs, rep = read_sub("SUBSYSTEM 'NORTH'\n  BUSES 1 2\nEND\nSUBSYSTEM 'north'\n  BUSES 3 9\nEND\nEND\n")
    assert [s.name.upper() for s in subs] == ["NORTH", "NORTH"]
    w = [x for x in rep.as_dict()["warnings"] if "SUBSYSTEM" in x["message"] or "subsystem" in x["message"]]
    assert w and "line 1" in json.dumps(w[0]["examples"]) and "line 4" in json.dumps(w[0]["examples"]), \
        rep.as_dict()["warnings"]
