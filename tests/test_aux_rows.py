"""PowerWorld AUX: nothing a file holds is lost or changed without a word in the import report.

* A cost field that is not a number (a decimal comma, say) read as 0, so the unit offered at 0 $/MWh, was dispatched
  first and lowered every LMP (model/costs.py `costs_from_aux`). It now keeps its default cost, with a warning naming it.
* A whole-case AUX dropped a generator on a bus the Bus block does not hold, and any row missing a key field, and
  merged two rows of one key in one block, all silently (importers/aux_case.py), where the switched-shunt path already
  reported its skips. Each is now in the report.
"""
from __future__ import annotations

import json

import numpy as np

BUS = '''DATA (Bus, [BusNum,BusName,BusNomVolt,BusPUVolt,BusAngle,AreaNum,ZoneNum,BusSlack])
{
1 "One" 138 1.0 0 1 1 "YES"
2 "Two" 138 1.0 0 1 1 "NO "
3 "Three" 138 1.0 0 1 1 "NO "
}
DATA (Load, [BusNum,LoadID,LoadStatus,LoadSMW,LoadSMVR])
{
2 "1" "Closed" 50 10
3 "1" "Closed" 30 5
}
DATA (Branch, [BusNum,BusNum:1,LineCircuit,LineStatus,LineR,LineX,LineC,LineAMVA])
{
1 2 "1" "Closed" 0.01 0.1 0.0 100
2 3 "1" "Closed" 0.01 0.1 0.0 100
}
'''


def test_an_unreadable_aux_cost_keeps_the_default_and_says_so(ieee118, tmp_path):
    from chatlmp.importers.report import ImportReport
    from chatlmp.model.costs import costs_from_aux, default_gencost

    aux = tmp_path / "costs.aux"
    aux.write_text('DATA (Gen, [BusNum, GenID, GenIOA, GenIOB, GenIOC, GenFuelCost])\n{\n'
                   '10 "1" 0 "12,5" 0.0 1.0\n12 "1" 0 20.0 0.0 1.0\n}\n')
    base = default_gencost(ieee118)
    rep = ImportReport("aux")
    out = costs_from_aux(aux, ieee118, base, rep)
    bus = ieee118.gen[:, 0].astype(int)
    g10, g12 = int(np.flatnonzero(bus == 10)[0]), int(np.flatnonzero(bus == 12)[0])
    assert np.allclose(out[g10, :7], base[g10, :7])  # not a free unit: its default cost
    assert np.isclose(out[g12, 5], 20.0)
    w = [x for x in rep.as_dict()["warnings"] if "not a number" in x["message"]]
    assert len(w) == 1 and "GenIOB" in json.dumps(w[0]["examples"]) and "10" in json.dumps(w[0]["examples"]), \
        rep.as_dict()["warnings"]


def test_an_uploaded_whole_case_aux_reports_an_unreadable_cost(tmp_path):
    """The user's route: a whole-case AUX upload reads its own Gen costs, and the warning reaches the
    upload's import report."""
    from chatlmp.agent.ops import run_op
    from chatlmp.cases import uploads as U

    p = tmp_path / "case.aux"
    p.write_text(BUS + 'DATA (Gen, [BusNum,GenID,GenStatus,GenMW,GenMVR,GenMWMin,GenMWMax,GenIOA,GenIOB,GenIOC,'
                       'GenFuelCost])\n{\n1 "1" "Closed" 80 0 0 200 0 "12,5" 0 1.0\n}\n')
    out = run_op("cases.import", {"files": [str(p)], "title": "aux costs"})
    try:
        text = json.dumps(out["report"])
        assert "not a number" in text and "GenIOB" in text, out["report"]
    finally:
        U.delete(out["case"]["id"].removeprefix(U.PREFIX))


def _read(tmp_path, gen_rows: str, gen_fields: str = "BusNum,GenID,GenStatus,GenMW,GenMVR,GenMWMin,GenMWMax"):
    from chatlmp.importers.aux_case import read_aux_case

    p = tmp_path / "case.aux"
    p.write_text(BUS + f"DATA (Gen, [{gen_fields}])\n{{\n{gen_rows}}}\n")
    case, rep = read_aux_case(p)
    return case, rep.as_dict()


def test_a_generator_on_an_unknown_bus_is_reported(tmp_path):
    case, rep = _read(tmp_path, '1 "1" "Closed" 80 0 0 200\n999999 "1" "Closed" 2150 0 729 2430\n')
    assert case.ng == 1
    s = [x for x in rep["skipped"] if x["record"] == "generator"]
    assert s and s[0]["count"] == 1 and "999999" in json.dumps(s[0]["examples"]), rep["skipped"]


def test_a_row_without_its_key_or_a_generator_without_its_output_is_reported(tmp_path):
    # a Gen block without the GenID field: its rows cannot be keyed (Gen is keyed by BusNum and GenID)
    case, rep = _read(tmp_path, '1 "Closed" 80 0 0 200\n2 "Closed" 40 0 0 100\n',
                      "BusNum,GenStatus,GenMW,GenMVR,GenMWMin,GenMWMax")
    assert case.ng == 0
    s = [x for x in rep["skipped"] if x["record"] == "Gen"]
    assert s and s[0]["count"] == 2 and "GenID" in s[0]["reason"], rep["skipped"]
    # a generator whose rows never give GenMW is not built: say so
    case, rep = _read(tmp_path, '1 "1" "Closed"\n', "BusNum,GenID,GenStatus")
    assert case.ng == 0
    assert any(x["record"] == "generator" and "GenMW" in x["reason"] for x in rep["skipped"]), rep["skipped"]


def test_two_rows_of_one_key_in_one_block_are_reported(tmp_path):
    case, rep = _read(tmp_path, '1 "1" "Closed" 80 0 0 200\n1 "1" "Closed" 90 0 0 300\n')
    assert case.ng == 1 and case.gen[0, 8] == 300  # the later row's fields, as before
    w = [x for x in rep["warnings"] if "same key" in x["message"]]
    assert w and "Gen" in w[0]["message"], rep["warnings"]
