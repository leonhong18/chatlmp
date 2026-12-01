"""MATPOWER import: `mpc.dcline` rows become the RAW importer's fixed P injections, and a bus type outside 1 to 4
is reported and read as PQ (`importers/build.py`, `_matpower_dclines` and `_matpower_bus_types`)."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from chatlmp.config import CASES_DIR
from chatlmp.engine.acpf import ACOptions, ac_power_flow
from chatlmp.engine.network import topology
from chatlmp.importers.build import build_case
from chatlmp.model.case import BUS_TYPE, PD, PQ

TWINS = CASES_DIR / "psse-tests" / "matpower"

HEAD = """function mpc = tiny
mpc.version = '2';
mpc.baseMVA = 100;
mpc.bus = [
\t1\t3\t0\t0\t0\t0\t1\t1.0\t0\t230\t1\t1.1\t0.9;
\t2\t2\t60\t20\t0\t0\t1\t1.0\t0\t230\t1\t1.1\t0.9;
\t3\t{t3}\t90\t30\t0\t0\t1\t1.0\t0\t230\t1\t1.1\t0.9;
\t4\t1\t50\t10\t0\t0\t1\t1.0\t0\t230\t1\t1.1\t0.9;
];
mpc.gen = [
\t1\t0\t0\t300\t-300\t1.02\t100\t1\t400\t0;
\t2\t80\t0\t300\t-300\t1.01\t100\t1\t200\t0;
\t3\t30\t5\t300\t-300\t1.0\t100\t1\t100\t0;
];
mpc.branch = [
\t1\t2\t0.01\t0.08\t0.02\t0\t0\t0\t0\t0\t1\t-360\t360;
\t2\t3\t0.02\t0.10\t0.02\t0\t0\t0\t0\t0\t1\t-360\t360;
\t1\t4\t0.01\t0.06\t0.01\t0\t0\t0\t0\t0\t1\t-360\t360;
\t3\t4\t0.02\t0.09\t0.02\t0\t0\t0\t0\t0\t1\t-360\t360;
];
"""
DCLINE = """%\tfbus\ttbus\tstatus\tPf\tPt\tQf\tQt\tVf\tVt\tPmin\tPmax\tQminF\tQmaxF\tQminT\tQmaxT\tloss0\tloss1
mpc.dcline = [
\t1\t3\t1\t40\t37\t0\t0\t1\t1\t0\t100\t-50\t50\t-50\t50\t1\t0.05;
\t4\t2\t0\t25\t25\t0\t0\t1\t1\t0\t100\t-50\t50\t-50\t50\t0\t0;
];
"""


def _write(tmp_path: Path, name: str, text: str) -> Path:
    p = tmp_path / name
    p.write_text(text)
    return p


def _import(tmp_path: Path, name: str, text: str):
    return build_case(f"t-{name}", name, [_write(tmp_path, f"{name}.m", text)], tmp_path / f"work-{name}")


def _va(case) -> np.ndarray:
    r = ac_power_flow(case, topology(case), opts=ACOptions(enforce_q_limits=False, tol=1e-10))
    assert r.converged
    return r.va


def _warning(report, start: str) -> dict:
    hits = [w for w in report.as_dict()["warnings"] if w["message"].startswith(start)]
    assert len(hits) == 1, report.as_dict()["warnings"]
    return hits[0]


def test_an_in_service_dcline_is_pf_drawn_at_the_from_bus_and_pt_injected_at_the_to_bus(tmp_path):
    case, rep = _import(tmp_path, "dc", HEAD.format(t3=1) + DCLINE)
    plain, _ = _import(tmp_path, "nodc", HEAD.format(t3=1))
    # PF = 40 drawn at bus 1, the file's PT = 37 injected at bus 3; the out-of-service 4->2 row carries nothing
    assert case.bus[:, PD] - plain.bus[:, PD] == pytest.approx([40, 0, -37, 0], abs=0)
    w = _warning(rep, "DC line modelled as fixed P injections")
    assert w["count"] == 1 and w["examples"] == ["dcline row 1: 1->3"]
    assert "reactive power" in w["message"]
    assert {(s["record"], s["reason"]) for s in rep.skipped} == {("dcline", "out of service (BR_STATUS=0)")}
    assert rep.counts["dcline"] == 2
    # the same solve as the file with those injections written as loads
    loads = HEAD.format(t3=1).replace("\t1\t3\t0\t0\t0\t0\t1", "\t1\t3\t40\t0\t0\t0\t1").replace(
        "\t3\t1\t90\t30", "\t3\t1\t53\t30")
    twin, _ = _import(tmp_path, "loads", loads)
    assert np.abs(_va(case) - _va(twin)).max() < 1e-9
    assert np.abs(_va(case) - _va(plain)).max() > 1e-3  # the DC line moves the solution


def test_dcline_injections_survive_the_pypsa_build(tmp_path):
    from chatlmp.pypsa_model.build import network_from_case
    from chatlmp.pypsa_model.view import View

    case, _ = _import(tmp_path, "dc", HEAD.format(t3=1) + DCLINE)
    view = View(network_from_case(case)).case
    assert view.bus[:, PD] == pytest.approx([40, 60, 53, 50], abs=1e-12)
    assert np.abs(_va(view) - _va(case)).max() < 1e-9


def test_a_dcline_to_a_missing_bus_is_skipped(tmp_path):
    text = HEAD.format(t3=1) + "mpc.dcline = [\n\t1\t9\t1\t10\t10\t0\t0\t1\t1\t0\t100\t0\t0\t0\t0\t0\t0;\n];\n"
    case, rep = _import(tmp_path, "missing", text)
    plain, _ = _import(tmp_path, "nodc", HEAD.format(t3=1))
    assert case.bus[:, PD] == pytest.approx(plain.bus[:, PD], abs=0)
    assert {(s["record"], s["reason"]) for s in rep.skipped} == {
        ("dcline", "refers to a bus that is not in the bus data")}


def test_a_bus_type_outside_1_to_4_is_reported_and_read_as_pq(tmp_path):
    case, rep = _import(tmp_path, "t0", HEAD.format(t3=0))
    pq, rep_pq = _import(tmp_path, "t1", HEAD.format(t3=1))
    w = _warning(rep, "bus type outside 1 to 4 read as a PQ bus")
    assert w["examples"] == ["bus 3: type 0"] and "fixed P and Q" in w["message"]
    assert not any(x["message"].startswith("bus type") for x in rep_pq.as_dict()["warnings"])
    assert case.bus[2, BUS_TYPE] == PQ
    assert np.abs(_va(case) - _va(pq)).max() < 1e-12


def _need(path: Path) -> Path:
    if not path.is_file():
        pytest.skip(f"{path} not available (public test data, see SOURCE.txt in {path.parent})")
    return path


def test_t_case9_save2psse_matches_its_raw_twin(tmp_path):
    va, reps = {}, {}
    for ext in ("m", "raw"):
        src = _need(TWINS / f"t_case9_save2psse.{ext}")
        case, reps[ext] = build_case(f"t9-{ext}", "t_case9_save2psse", [src], tmp_path / ext)
        va[ext] = _va(case)
    assert np.abs(va["m"] - va["raw"]).max() < 1e-9
    assert _warning(reps["m"], "DC line modelled as fixed P injections")["count"] == 2
    assert _warning(reps["raw"], "two-terminal DC line modelled as fixed P injections")["count"] == 2
