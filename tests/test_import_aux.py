"""PowerWorld AUX: the block reader (`model/powerworld_aux.py`) and the whole-case importer (`importers/aux_case.py`),
on small synthetic files (no case data needed)."""
import subprocess
import sys

import pytest

from chatlmp.model.powerworld_aux import read_aux

BUS = '''DATA (Bus, [BusNum,BusName,BusNomVolt,BusPUVolt,BusAngle,AreaNum,ZoneNum,BusSlack])
{
1 "One" 138 1.0 0 1 1 "YES"
2 "Two" 138 1.0 0 1 1 "NO "
3 "Three" 138 1.0 0 1 1 "NO "
}
DATA (Gen, [BusNum,GenID,GenStatus,GenMW,GenMVR,GenMWMin,GenMWMax,GenVoltSet,GenAVRAble])
{
1 "1" "Closed" 80 0 0 200 1.0 "YES"
}
DATA (Load, [BusNum,LoadID,LoadStatus,LoadSMW,LoadSMVR])
{
2 "1" "Closed" 50 10
3 "1" "Closed" 30 5
}
'''


def _bounded(path, timeout=30) -> str:
    """`read_aux(path)` in a child process: "rows <n>", or the error it raised. A reader that loops forever is killed
    at `timeout` and fails the test instead of hanging the suite."""
    code = ("import sys\nfrom chatlmp.model.powerworld_aux import read_aux\n"
            "try:\n    print('rows', sum(len(r) for _, r in read_aux(sys.argv[1])))\n"
            "except ValueError as e:\n    print('ValueError', e)\n")
    try:
        out = subprocess.run([sys.executable, "-c", code, str(path)], capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        pytest.fail(f"read_aux({path.name}) still running after {timeout} s")
    assert out.returncode == 0, out.stderr
    return out.stdout.strip()


def test_truncated_aux_is_refused_not_read_forever(tmp_path):
    whole = tmp_path / "whole.aux"
    whole.write_text(BUS)
    assert _bounded(whole) == "rows 6"
    cut = tmp_path / "cut.aux"
    cut.write_text(BUS[: BUS.rindex("}")])  # the last block never closes
    out = _bounded(cut)
    assert out.startswith("ValueError") and "Load" in out and "line 11" in out, out
    nobrace = tmp_path / "nobrace.aux"
    nobrace.write_text(BUS + "DATA (Shunt, [BusNum,ShuntID])\n")
    out = _bounded(nobrace)
    assert out.startswith("ValueError") and "Shunt" in out, out


def test_indented_closing_brace_ends_its_block(tmp_path):
    p = tmp_path / "indented.aux"
    p.write_text(BUS.replace("\n}\n", "\n  }\n"))
    assert _bounded(p) == "rows 6"
    blocks = dict(read_aux(p))
    assert [r["BusNum"] for r in blocks["Bus"]] == ["1", "2", "3"] and len(blocks["Load"]) == 2


def _branches(rows: str) -> str:
    return ('DATA (Branch, [BusNum,BusNum:1,LineCircuit,LineStatus,LineR,LineX,LineC,LineAMVA,LineTap,LinePhase,'
            'BranchDeviceType,LineShuntMW,LineShuntMVR,LineShuntMW:1,LineShuntMVR:1])\n{\n' + rows + '}\n')


def _case(tmp_path, rows: str, head: str = BUS):
    from chatlmp.importers.aux_case import read_aux_case

    p = tmp_path / "case.aux"
    p.write_text(head + _branches(rows))
    return read_aux_case(p)


def _ac(case):
    from chatlmp.engine.acpf import ACOptions, ac_power_flow
    from chatlmp.engine.network import topology

    return ac_power_flow(case, topology(case), opts=ACOptions())


def test_zero_impedance_branch_gets_the_threshold_reactance(tmp_path):
    """A breaker or jumper (R = X = 0) gets X = THRSHZ with a warning, as the PSS/E reader does, so AC converges."""
    from chatlmp.importers.psse import DEFAULT_THRSHZ
    from chatlmp.model.case import BR_R, BR_X

    case, report = _case(tmp_path, '1 2 "1" "Closed" 0.01 0.1 0.02 100 1.0 0 "Line" 0 0 0 0\n'
                                    '2 3 "1" "Closed" 0 0 0 0 1.0 0 "Breaker" 0 0 0 0\n'
                                    '1 3 "2" "Open" 0 0 0 0 1.0 0 "Breaker" 0 0 0 0\n')
    assert case.branch[:, BR_X].tolist() == [0.1, DEFAULT_THRSHZ, DEFAULT_THRSHZ]
    assert case.branch[1:, BR_R].tolist() == [0.0, 0.0]
    w = {x["key"]: x for x in report.warnings}
    assert "zero-z" in w and w["zero-z"]["count"] == 2, report.warnings
    assert _ac(case).converged


def test_an_open_branch_puts_no_line_shunt_or_magnetizing_on_its_buses(tmp_path):
    from chatlmp.model.case import BS, BR_STATUS

    rows = ('1 2 "1" "Closed" 0.01 0.1 0.02 100 1.0 0 "Line" 0 0 0 0\n'
            '1 3 "1" "Closed" 0.01 0.1 0.02 100 1.0 0 "Line" 0 0 0 0\n'
            '2 3 "1" "Open" 0.01 0.1 0.02 100 1.0 0 "Line" 0 0 0 -50\n')
    case, _ = _case(tmp_path, rows)
    assert case.branch[:, BR_STATUS].tolist() == [1, 1, 0]
    assert case.bus[:, BS].tolist() == [0, 0, 0]
    case, _ = _case(tmp_path, rows.replace('"Open"', '"Closed"'))
    assert case.bus[:, BS].tolist() == [0, 0, -50]


def test_without_branch_device_types_branches_are_classified_from_the_network(tmp_path):
    """An AUX that does not write BranchDeviceType says nothing about which branches are transformers: they are
    classified from kV, taps and phase shifts as for a MATPOWER file, not all made lines."""
    head = BUS.replace('3 "Three" 138', '3 "Three" 345')
    rows = ('DATA (Branch, [BusNum,BusNum:1,LineCircuit,LineStatus,LineR,LineX,LineC,LineAMVA,LineTap,LinePhase])\n{\n'
            '1 2 "1" "Closed" 0.01 0.1 0.02 100 1.0 0\n'
            '2 3 "1" "Closed" 0.0 0.05 0.0 100 1.0 0\n'
            '1 3 "1" "Closed" 0.0 0.05 0.0 100 1.02 0\n}\n')
    from chatlmp.importers.aux_case import read_aux_case

    p = tmp_path / "nokind.aux"
    p.write_text(head + rows)
    case, report = read_aux_case(p)
    assert list(case.branch_kind) == ["line", "transformer", "transformer"]
    assert report.counts["lines"] == 1 and report.counts["transformers"] == 2


def test_a_block_that_does_not_close_before_the_next_one_is_refused(tmp_path):
    gen = BUS[BUS.index("DATA (Gen"):BUS.index("DATA (Load")]
    p = tmp_path / "mid.aux"
    p.write_text(BUS.replace("3 \"Three\" 138 1.0 0 1 1 \"NO \"\n}\n", "3 \"Three\" 138 1.0 0 1 1 \"NO \"\n"))
    out = _bounded(p)
    assert out.startswith("ValueError") and "line 1" in out and "Bus" in out and "line 6" in out, out
    # an empty block on one line, a comment that mentions DATA (, and a `}` with a comment after it
    p.write_text("DATA (Shunt, [BusNum,ShuntID])\n{}\n// see DATA (Bus, [BusNum]) below\n" + gen.replace(
        "\n}\n", "\n} // end of units\n"))
    assert [(o, len(r)) for o, r in read_aux(p)] == [("Shunt", 0), ("Gen", 1)]
