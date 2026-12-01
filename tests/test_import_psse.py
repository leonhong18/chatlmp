"""PSS/E RAW importer (chatlmp.importers.psse).

Hand-written fixtures (tests/fixtures/psse) pin every revision's record layouts and the unit conversions against
values computed here by hand. Public reference data, when present in $CHATLMP_DATA, pins the importer to
other converters: Texas2k's MATPOWER export of the same case, MATPOWER's own psse2mpc results, PowerModels.jl's
MATPOWER equivalents and VeraGrid's v35 node-breaker files (see SOURCE.txt next to each download).
"""
import math
import re
from pathlib import Path

import numpy as np
import pytest
from chatlmp.config import CASES_DIR
from chatlmp.engine.acpf import ACOptions, ac_power_flow
from chatlmp.engine.network import make_ybus, topology
from chatlmp.importers.psse import detect_version, read_raw, section_order, tokenize
from chatlmp.model.case import NONE, REF, Case
from chatlmp.model.matpower import parse_matpower

FIX = Path(__file__).parent / "fixtures" / "psse"
TESTS = CASES_DIR / "psse-tests"
TEXAS = CASES_DIR / "texas2k"


def _need(path: Path) -> Path:
    if not path.is_file():
        pytest.skip(f"{path} not available (public test data, see SOURCE.txt in {path.parent})")
    return path


def _mpc_case(path: Path) -> Case:
    mpc = parse_matpower(path)
    return Case(id="m", name="m", base_mva=float(mpc["baseMVA"]), bus=mpc["bus"], gen=mpc["gen"],
                branch=mpc["branch"])


def _ybus_by_number(case: Case):
    """Ybus with rows/columns in ascending bus-number order (independent of row order in the case)."""
    order = np.argsort(case.bus_ids)
    Y = make_ybus(case, topology(case))[0]
    return Y[order][:, order], order


def _ac(case: Case, limits: bool, flat: bool):
    return ac_power_flow(case, topology(case), opts=ACOptions(enforce_q_limits=limits, flat_start=flat, tol=1e-10))


def _row(case: Case, f: int, t: int, ckt: str | None = None) -> int:
    rows = [k for k in range(case.nl) if {int(case.branch[k, 0]), int(case.branch[k, 1])} == {f, t}
            and (ckt is None or case.branch_ckt[k] == ckt)]
    assert len(rows) == 1, rows
    return rows[0]


# ---- tokenizer and version detection ---------------------------------------------------------------------
def test_tokenizer_fields_quotes_and_comments():
    toks, c = tokenize("    1 'Line 1   '  1.1000 -.1   1.1e-2   '1'   '1.1'    A,,   'A'   /, \"comment 1\"")
    assert toks == ["1", "Line 1   ", "1.1000", "-.1", "1.1e-2", "1", "1.1", "A", None, "A"]
    assert c == ', "comment 1"'
    toks, c = tokenize("2,'Line, \"2\"', 2.2000 , -0.2\t, 0.022,\t'2 '   ,' 2.2',B , , 'B' / comment, '2'")
    assert toks == ["2", 'Line, "2"', "2.2000", "-0.2", "0.022", "2 ", " 2.2", "B", None, "B"]
    assert c == "comment, '2'"
    toks, _ = tokenize("3\t\"Line, '3'\"\t3.3000\t-0.3\t33E-3 / tail")
    assert toks == ["3", "Line, '3'", "3.3000", "-0.3", "33E-3"]
    # PowerWorld writes inner apostrophes unescaped; a quote only closes before a separator.
    toks, _ = tokenize(" 1485,'O'Donnell ~1', 115.0000,1")
    assert toks == ["1485", "O'Donnell ~1", "115.0000", "1"]
    assert tokenize(",,,,,")[0] == [None] * 5
    assert tokenize("'A/B', 1 / c")[0] == ["A/B", "1"]


@pytest.mark.parametrize("name,rev", [("v29_two_winding.raw", 29), ("v30_three_winding.raw", 30),
                                      ("v31_fixed_shunt.raw", 31), ("v33_dc_facts.raw", 33),
                                      ("v34_ratings.raw", 34), ("v35_node_breaker.raw", 35)])
def test_detect_version(name, rev):
    assert detect_version((FIX / name).read_text()) == rev


def test_byte_order_mark_is_not_data(tmp_path):
    """Windows editors save UTF-8 with a byte-order mark first: it must not turn the "@!" header into the first
    record, nor a .con's first CONTINGENCY line into an unknown one."""
    from chatlmp.importers.build import build_case

    data = (FIX / "v35_node_breaker.raw").read_bytes()
    plain, rep = read_raw(data)
    for source in (b"\xef\xbb\xbf" + data, "\ufeff" + data.decode()):
        case, rep_bom = read_raw(source)
        assert rep_bom.counts == rep.counts and rep_bom.warnings == rep.warnings and case.name == plain.name
        assert all(np.array_equal(getattr(case, a), getattr(plain, a)) for a in ("bus", "gen", "branch"))
    for name, body in (("v35.raw", data), ("v35.con", b"\xef\xbb\xbf" + b"CONTINGENCY 'NS'\n OPEN BRANCH FROM BUS 2 "
                                                                          b"TO BUS 5 CKT 1\nEND\nEND\n")):
        (tmp_path / name).write_bytes(body)
    case, rep = build_case("upload-bom", "bom", [tmp_path / "v35.raw", tmp_path / "v35.con"], tmp_path / "work")
    assert [c.branches for c in case.meta["contingencies"]] == [(_row(case, 1, 5),)]


@pytest.mark.parametrize("cut, where, lost", [
    ("     3,'CENTRAL", "in the bus data", True),
    ("     2,     5,'1 '", "in the branch data", True),
    ("0 / END OF AREA DATA", "in the area data", False),
])
def test_truncated_file_warns(cut, where, lost):
    """An interrupted copy or download reads as a smaller network: say so, louder when it stops before the
    transformer data."""
    text = (FIX / "v35_node_breaker.raw").read_text()
    _, rep = read_raw(text[:text.index(cut)].encode())
    (w,) = [x for x in rep.warnings if x["key"] == "truncated"]
    assert where in w["message"] and ("incomplete" in w["message"]) == lost


def test_a_file_that_ends_after_its_last_section_is_complete():
    text = (FIX / "v35_node_breaker.raw").read_text()
    for body in (text, re.sub(r"\nQ\s*$", "\n", text)):  # with Q, and without it after the last section's 0
        _, rep = read_raw(body.encode())
        assert "truncated" not in {w["key"] for w in rep.warnings}


def test_version_from_comment_or_layout_with_warning():
    text = (FIX / "v29_two_winding.raw").read_text().replace(" 0,   100.00, 29     / PSS/E-29",
                                                               " 0,   100.00     / PSS/E-29")
    case, rep = read_raw(text.encode())
    assert rep.version == "29" and any("taken from the file comment" in w["message"] for w in rep.warnings)
    assert case.nb == 3
    # No REV and no comment: the section layout decides (17 sections before Q = v31).
    text = (FIX / "v31_fixed_shunt.raw").read_text()
    text = text.replace("0,   100.00, 31, 0, 0, 60.00     / PSS(tm)E-31 synthetic fixture", "0, 100.00")
    text = "\n".join(ln.split("/")[0] if ln.startswith("0 /") else ln for ln in text.splitlines())
    case, rep = read_raw(text.encode())
    assert rep.version == "31" and any("inferred" in w["message"] for w in rep.warnings)
    assert case.nb == 4 and case.bus[case.bus_index(2), 5] == pytest.approx(17.0)
    with pytest.raises(ValueError):
        detect_version("0, 100.0, 26\nA\nB\n")


def test_section_orders():
    assert section_order(30)[-1] == "facts device" and "fixed shunt" not in section_order(30)
    assert section_order(31)[2] == "fixed shunt" and section_order(31)[-1] == "switched shunt"
    assert section_order(33)[-2:] == ["gne device", "induction machine"]
    o = section_order(35)
    assert o[o.index("branch") + 1] == "system switching device" and o[-1] == "substation"


# ---- hand-written fixtures, one per layout ---------------------------------------------------------------
def test_v29_bus_shunts_loads_and_cw2_cz2_cm2_transformer():
    case, rep = read_raw(FIX / "v29_two_winding.raw", "v29")
    assert case.meta["source_format"] == "psse-raw" and case.meta["psse_version"] == 29
    assert rep.counts["bus"] == 3 and rep.counts["load"] == 2 and rep.counts["two-winding transformer"] == 1
    assert case.bus_names == ["GEN 1", "HV 2", "LOAD 3"]
    assert case.area_names == {1: "NORTH", 2: "SOUTH"} and case.zone_names == {1: "ZONE ONE"}
    assert case.meta["owners"] == {1: "OWNER ONE"} and case.meta["psse"]["owners"] == {1: "OWNER ONE"}
    b = {int(r[0]): r for r in case.bus}
    # Load: PL+IP at 1 p.u., YP/YQ to the shunt (YQ<0 is inductive); the out-of-service load is dropped.
    assert b[3][2] == pytest.approx(110.0) and b[3][3] == pytest.approx(35.0)
    assert any(s["record"] == "load" and s["reason"] == "out of service" for s in rep.skipped)
    # Bus 3 shunt: line shunt GJ/BJ (0.003/-0.004 p.u.) + load admittance (4/-3) + switched shunt BINIT 15.
    assert b[3][4] == pytest.approx(0.3 + 4.0) and b[3][5] == pytest.approx(-0.4 - 3.0 + 15.0)
    # Bus 2: v29 GL/BL (1/-2) + line shunt GI/BI (0.001/-0.002 p.u.).
    assert b[2][4] == pytest.approx(1.1) and b[2][5] == pytest.approx(-2.2)
    # CW=2: ratios from kV; CZ=2: SBASE1-2 = 200 MVA and NOMV1 = 13.2 kV on a 13.8 kV bus; PSS/E's t2^2.
    t1, t2 = 14.49 / 13.8, 236.9 / 230.0
    zscale = (100 / 200) * (13.2 / 13.8) ** 2 * t2 ** 2
    k = _row(case, 1, 2)
    assert case.branch_kind[k] == "transformer" and case.branch_ckt[k] == "T1"
    assert case.branch[k, 8] == pytest.approx(t1 / t2, rel=1e-12)
    assert case.branch[k, 2] == pytest.approx(0.004 * zscale, rel=1e-12)
    assert case.branch[k, 3] == pytest.approx(0.12 * zscale, rel=1e-12)
    assert list(case.branch[k, 5:8]) == [200.0, 220.0, 240.0]
    # CM=2: 50 kW no-load loss and 0.5 % exciting current on 200 MVA / 13.2 kV, at the winding-1 bus.
    g = 50000e-6 / 200
    y = complex(g, -math.sqrt(0.005 ** 2 - g ** 2)) * (200 / 100) * (13.8 / 13.2) ** 2 * 100
    assert b[1][4] == pytest.approx(y.real, rel=1e-12) and b[1][5] == pytest.approx(y.imag, rel=1e-12)
    assert case.gen[0, 3] == 80 and case.gen[0, 4] == -40 and case.gen[0, 8] == 200 and case.gen[0, 9] == 10
    assert case.meta["gen_ids"] == ["1"] and case.gen_fuel == ["unknown"]
    assert case.gencost is None and case.bus_lon is None and not case.geo


def test_blank_windv_is_the_bus_base_for_cw2_and_isolated_buses_take_branch_shunts_out():
    text = (FIX / "v29_two_winding.raw").read_text()
    # CW=2 with WINDV1 and WINDV2 left blank: 13.8 and 230 kV, the buses' own bases, so the ratio is 1.
    case, _ = read_raw(text.replace(" 14.4900, 13.200", " , 13.200").replace(" 236.900, 230.000", " , 230.000"))
    k = _row(case, 1, 2)
    assert case.branch[k, 8] == 1.0 and case.branch[k, 3] == pytest.approx(0.12 * (100 / 200) * (13.2 / 13.8) ** 2)
    # Bus 3 isolated (IDE=4) takes branch 2-3 out, and its line shunts (GI/BI at bus 2, GJ/BJ at bus 3) with it.
    case, _ = read_raw(text.replace("230.0000,1,     0.000,     0.000,   2", "230.0000,4,     0.000,     0.000,   2"))
    b = {int(r[0]): r for r in case.bus}
    assert case.branch[_row(case, 2, 3), 10] == 0 and b[2][4:6].tolist() == [1.0, -2.0]
    assert not [s for s in case.meta["psse"]["branch_shunts"] if s["kind"] == "line"]
    # Bus 2 isolated takes the transformer out, and its magnetizing admittance off bus 1.
    case, rep = read_raw(text.replace("230.0000,1,     1.000", "230.0000,4,     1.000"))
    assert case.bus[case.bus_index(1), 4:6].tolist() == [0, 0] and not case.meta["psse"]["branch_shunts"]
    assert "2 connected branch(es) taken out" in {w["key"]: w for w in rep.warnings}["isolated"]["message"]


def test_vsc_line_with_an_out_of_service_converter_carries_nothing():
    text = (FIX / "v34_8_layout.raw").read_text()
    head = "0 / END OF TWO-TERMINAL DC DATA, BEGIN VSC DC LINE DATA\n"

    def with_vsc(type2: int) -> str:
        return text.replace(head, head + "'VSC 1-3     ',1, 0.7100,   1,1.0000\n"
                                          "     1,   2,   2, -50.00,1.00000\n"
                                          f"     3,   {type2},   1,  50.00,1.00000\n")

    case, rep = read_raw(with_vsc(1).encode())
    assert [(x["bus"], x["p"]) for x in case.meta["psse"]["injections"]] == [(1, -50.0), (3, 50.0)]
    case, rep = read_raw(with_vsc(0).encode())
    assert not case.meta["psse"]["injections"] and case.bus[:, 2].tolist() == [0, 0, 140]
    assert {(s["record"], s["reason"]) for s in rep.skipped} == {("vsc dc", "a converter is out of service (TYPE=0)")}


def test_v30_order_only_three_winding_cw3_cz3_and_impedance_tables():
    case, rep = read_raw(FIX / "v30_three_winding.raw", "v30")
    assert rep.version == "30" and rep.counts["three-winding transformer"] == 1
    ps = case.meta["psse"]
    (x3,) = ps["xfmr3"]
    assert (x3["i"], x3["j"], x3["k"], x3["ckt"], x3["star"]) == (1, 2, 3, "T3", 11)  # 10^ceil(log10(7)) + 1
    star = case.bus[case.bus_index(11)]
    assert star[1] == 1 and star[7] == 1.01 and star[8] == -5.0 and star[9] == 1.0
    # CZ=3: load loss (W) and |Z| on each pair's MVA base and the first winding's NOMV.
    def z(loss_w, zmag, s, nom, kv):
        r = loss_w * 1e-6 / s
        return complex(r, math.sqrt(zmag ** 2 - r ** 2)) * (100 / s) * (nom / kv) ** 2
    z12, z23, z31 = z(150000, 0.10, 300, 345, 345), z(60000, 0.08, 100, 132, 138), z(90000, 0.12, 150, 13.8, 13.8)
    legs = [(z12 + z31 - z23) / 2, (z12 + z23 - z31) / 2, (z23 + z31 - z12) / 2]
    taps = [1.02, 132 / 138, 1.05]  # CW=3: WINDV * NOMV / bus kV
    for n, k in enumerate(x3["legs"]):
        assert case.branch_kind[k] == "transformer" and int(case.branch[k, 1]) == 11
        assert complex(case.branch[k, 2], case.branch[k, 3]) == pytest.approx(legs[n], rel=1e-12)
        assert case.branch[k, 8] == pytest.approx(taps[n], rel=1e-12)
    assert case.branch[x3["legs"][2], 9] == 30.0
    # Magnetizing admittance (CM=1) at the winding-1 bus.
    assert case.bus[case.bus_index(1), 4:6] == pytest.approx([0.1, -0.2])
    # Phase shifter (COD=3) corrected at its angle: table 1 gives 1.1 at 15 degrees.
    k = _row(case, 2, 4)
    assert case.branch[k, 9] == 15.0 and complex(*case.branch[k, 2:4]) == pytest.approx(complex(0.001, 0.05) * 1.1)
    # Ratio table 2 at WINDV1 = 1.05 gives 0.95.
    k2 = _row(case, 2, 6)
    assert complex(*case.branch[k2, 2:4]) == pytest.approx(complex(0.002, 0.08) * 0.95)
    assert ps["impedance_correction"] == {k: [1.1, 0.0], k2: [0.95, 0.0]}
    # Multi-section line 4-5-6 '&1' (no MET before v31) picks the '&1' section between 4 and 5.
    (ms,) = ps["multisection"]
    assert (ms["i"], ms["j"], ms["id"]) == (4, 6, "&1")
    assert [case.branch_ckt[k] for k in ms["branches"]] == ["&1", "&1"]
    assert [int(case.branch[k, 2] * 1000) for k in ms["branches"]] == [2, 3]
    assert case.bus[case.bus_index(3), 5] == 12.5  # v30 switched shunt BINIT


def test_v31_fixed_shunts_isolated_bus_and_zero_impedance():
    case, rep = read_raw(FIX / "v31_fixed_shunt.raw")
    b2 = case.bus[case.bus_index(2)]
    assert b2[4] == 0.5 and b2[5] == 17.0  # fixed shunt 1 (shunt 2 out) + switched shunt BINIT 7
    assert case.bus[case.bus_index(3), 1] == NONE
    assert case.branch[_row(case, 2, 3), 10] == 0  # branch to the isolated bus
    assert list(case.gen[:, 7]) == [1, 0, 0]  # out-of-service unit kept; unit on the isolated bus out
    assert case.branch[_row(case, 2, 4), 3] == 1e-4  # R = X = 0 -> THRSHZ
    keys = " ".join(w["message"] for w in rep.warnings)
    assert "IREG" in keys and "isolated" in keys and "zero-impedance" in keys
    assert {(s["record"], s["reason"]) for s in rep.skipped} >= {("fixed shunt", "out of service"),
                                                                  ("switched shunt", "out of service")}
    r = _ac(case, True, False)
    assert r.converged and r.vm[case.bus_index(3)] == 0.0


def test_v33_limits_dc_facts_multisection_and_skips():
    case, rep = read_raw(FIX / "v33_dc_facts.raw")
    assert case.bus_names[0] == "O'Donnell 345"
    assert list(case.bus[case.bus_index(2), 11:13]) == [1.06, 0.94]
    # Two-terminal DC in power mode: 200 MW at the rectifier, 500 kV scheduled, 10 ohm.
    i_ka = (-500 + math.sqrt(500 ** 2 + 4 * 10 * 200)) / (2 * 10)
    p_inv = 200 - 10 * i_ka ** 2
    # FACTS series device: 50 MW / 10 Mvar from bus 2 to bus 5.
    assert case.bus[case.bus_index(2), 2] == pytest.approx(200 + 50)
    assert case.bus[case.bus_index(3), 2] == pytest.approx(100 - p_inv)
    assert case.bus[case.bus_index(5), 2:4].tolist() == [-50.0, -10.0]
    kinds = [(i["kind"], i["bus"]) for i in case.meta["psse"]["injections"]]
    assert kinds == [("two-terminal dc", 2), ("two-terminal dc", 3), ("facts device", 2), ("facts device", 5)]
    (ms,) = case.meta["psse"]["multisection"]
    assert [tuple(sorted(case.branch[k, :2].astype(int))) for k in ms["branches"]] == [(2, 4), (3, 4)]
    assert rep.counts["gne device"] == 1 and rep.counts["induction machine"] == 1
    msgs = " ".join(w["message"] for w in rep.warnings)
    assert "GNE" in msgs and "shunt-only" in msgs
    assert _ac(case, True, True).converged


def test_v34_names_ratings_switches_complex_table_and_dgen():
    case, rep = read_raw(FIX / "v34_ratings.raw")
    k = _row(case, 1, 2)
    assert list(case.branch[k, 5:8]) == [101.0, 102.0, 103.0]
    sw = case.meta["psse"]["switches"]
    assert [case.branch_ckt[s] for s in sw] == ["BK", "BK"] and [case.branch[s, 10] for s in sw] == [1, 0]
    assert all(case.branch[s, 3] == 1e-4 for s in sw)  # X = max(X, THRSHZ)
    kt = _row(case, 2, 3)
    assert list(case.branch[kt, 5:8]) == [201.0, 202.0, 203.0]
    # Complex correction (v34+ triplets) at ratio 1.05, halfway between 1.0 and 0.9-0.1j.
    assert complex(*case.branch[kt, 2:4]) == pytest.approx(complex(0.002, 0.08) * complex(0.95, -0.05))
    assert case.bus[case.bus_index(3), 2:4].tolist() == [75.0, 19.0]  # DGENP/DGENQ netted
    assert rep.counts["system switching device"] == 2


def test_psse_34_8_layout_follows_the_file_header():
    """PSS/E 34.8 writes a unit's NREG and a winding's NOD last, where its "@!" headers put them (v35 puts them after
    IREG and CONT), and closes each impedance correction table with 0, 0, 0 on the table's own last line."""
    case, rep = read_raw(FIX / "v34_8_layout.raw")
    #                         bus   PG  QG   QT    QB    VS  MBASE stat  PT  PB
    assert case.gen[:, :10].tolist() == [[1, 100, 0, 200, -200, 1.02, 300, 1, 250, 10],
                                         [2, 120, 0, 80, -80, 1.01, 150, 0, 140, 20],  # out of service, PG kept
                                         [2, 30, 0, 40, -40, 1.01, 60, 1, 50, 5]]  # NREG omitted, as PSS/E does
    # TAB1 is table 2 (not CR1): at the winding's 20 degrees (COD -3), 1.3 + 0.01j times R + jX = 0.01 + 0.1j.
    k = _row(case, 2, 3)
    assert case.branch[k, 9] == 20 and case.meta["psse"]["impedance_correction"] == {k: [1.3, 0.01]}
    assert complex(*case.branch[k, 2:4]) == pytest.approx(complex(0.01, 0.1) * complex(1.3, 0.01))
    assert rep.counts["impedance correction"] == 2 and not rep.warnings
    assert _ac(case, True, True).converged


def test_v35_system_wide_and_node_breaker_collapse():
    case, rep = read_raw(FIX / "v35_node_breaker.raw")
    assert rep.version == "35" and rep.counts["system-wide"] == 8
    assert case.meta["psse"]["system_wide"]["GENERAL"]["THRSHZ"] == "0.0002"
    assert rep.counts["substation"] == 2 and rep.counts["substation node"] == 6
    assert rep.counts["substation switching device"] == 4 and rep.counts["substation terminal"] == 7
    # The closed breaker N2-N3 joins buses 1 and 2: bus 2 merges into the swing bus 1 (with its fixed shunt).
    assert sorted(case.bus_ids) == [1, 3, 4, 5]
    assert case.bus[case.bus_index(1), 1] == REF and case.bus[case.bus_index(1), 5] == 12.0
    assert _row(case, 1, 5) is not None  # branch 2-5 now starts at bus 1
    assert any(s["reason"].startswith("both ends on one bus") for s in rep.skipped)  # branch 1-2
    # The open breaker N1-N4 cuts off N4, bus 3's only node, which holds nothing: bus 3 stays as it is. The terminal
    # moves the bus-3 load to node S1 (bus 4).
    assert case.bus[case.bus_index(3), 2] == 0 and case.bus[case.bus_index(4), 2] == 50.0
    assert case.meta["psse"]["load_ids"] == [[4, "1"], [5, "1"]]
    msgs = {w["key"]: w for w in rep.warnings}
    assert msgs["terminal-move"]["count"] == 1 and "follows the node" in msgs["terminal-move"]["message"]
    assert "1 bus(es) merged" in msgs["node-merge"]["message"]
    assert "2 substation(s), 6 node(s), 4 switching device(s)" in msgs["node-breaker"]["message"]
    # v35 generator layout (NREG, BASLOD) and switched shunt with an ID.
    assert case.gen[1].tolist()[:10] == [4, 30, 0, 60, -60, 1.02, 80, 1, 120, 5]
    assert case.bus[case.bus_index(5), 5] == 8.0
    k = _row(case, 4, 5)
    assert case.meta["psse"]["switches"] == [k] and case.branch[k, 3] == 2e-4  # THRSHZ from GENERAL
    assert _ac(case, True, True).converged
    assert case.meta["psse"]["bus_alias"] == [[2, 1]]
    # Substations keep their names, coordinates and node map (node N3 sits on bus 2, merged into bus 1).
    north, south = case.meta["psse"]["substations"]
    assert (north["num"], north["name"], north["lat"], north["lon"]) == (1, "NORTH SUB", 32.0, -97.0)
    assert north["nodes"] == [[1, "N1", 1, 1], [2, "N2", 1, 1], [3, "N3", 1, 1], [4, "N4", 3, 1]]
    assert south["nodes"] == [[1, "S1", 4, 1], [2, "S2", 5, 1]]
    (sw,) = [x for x in case.meta["psse"]["shunts"] if x["kind"] == "switched"]
    assert {k: sw[k] for k in ("modsw", "adjm", "vswhi", "vswlo", "swrem", "nreg", "rmpct", "blocks")} == {
        "modsw": 1, "adjm": 0, "vswhi": 1.05, "vswlo": 0.95, "swrem": 0, "nreg": 0, "rmpct": 100.0, "blocks": [[2, 4.0]]}


def _close_all(text: str) -> str:
    """The node-breaker switching fixture with every switching device closed and every node in service."""
    text = re.sub(r"',     2,     0,     1,", "',     2,     1,     1,", text)
    return re.sub(r"^(\s+\d+,'[^']*',\s+\d+,)\s+0$", r"\1     1", text, flags=re.MULTILINE)


def test_v35_open_switching_devices_and_out_of_service_nodes():
    """One star of breakers per bus, as PSS/E writes node-breaker substations: open breakers and nodes at STATUS 0
    change the network the BUS DATA describes."""
    text = (FIX / "v35_node_breaker_switching.raw").read_text()
    case, rep = read_raw(text.encode())
    # Bus 5's nodes are all out of service: it is isolated, with its load and line 4-5. The open coupler in CHARLIE
    # splits off nodes 7-9 (line 3-4 #2 and load 3 #3) as bus 6, numbered after the file's buses.
    assert case.bus_ids.tolist() == [1, 2, 3, 4, 5, 6]
    assert case.bus[:, 1].tolist() == [REF, 2, 1, 1, NONE, 1]
    assert case.bus_names[5] == "CHARLIE 230 / C HUB2" and case.bus[5, [6, 9, 10]].tolist() == [1, 230, 1]
    # Unit 2 #1's breaker is open; load 3 #1 sits on a node at STATUS 0.
    assert case.gen[:, 7].tolist() == [1, 0, 1]
    assert case.bus[:, 2].tolist() == [0, 40, 50, 60, 0, 20]
    # Line 3-4 #1's breaker at CHARLIE is open, so the line ends there: out of service. Line 3-4 #2 runs 6-4.
    k1, k2, k45 = _row(case, 3, 4, "1"), _row(case, 6, 4, "2"), _row(case, 4, 5)
    assert case.branch[[k1, k2, k45], 10].tolist() == [0, 1, 0]
    psse = case.meta["psse"]
    assert psse["split_buses"] == [{"num": 6, "split_from": 3, "substation": 3, "nodes": [7, 8, 9]}]
    assert psse["file_ends"] == {"branch": [[k2, 3, 4]], "gen": []}
    assert psse["substations"][2]["nodes"][1:] == [
        [2, "C LD1", None, 0], [3, "C LD2", 3, 1], [4, "C L13", 3, 1], [5, "C L23", 3, 1], [6, "C L34A", None, 1],
        [7, "C HUB2", 6, 1], [8, "C LD3", 6, 1], [9, "C L34B", 6, 1]]
    msgs = {w["key"]: w for w in rep.warnings}
    assert msgs["node-cut"]["count"] == 5 and msgs["node-dead-bus"]["examples"] == ["bus 5"]
    assert msgs["node-split"]["examples"] == ["bus 3 -> 6 (substation 3, nodes 7, 8, 9)"]
    assert "(3 open; 0 terminal re-attachment(s), 0 bus merge(s), 1 bus split(s), 1 isolated bus(es))" in \
        msgs["node-breaker"]["message"]
    (cut,) = [s for s in rep.skipped if s["record"] == "load"]
    assert cut["count"] == 2 and cut["reason"].startswith("cut off by open switching devices")
    # Solved: the slack unit picks up unit 2 #1's 80 MW, and bus 6's load comes in over line 6-4 alone.
    r = _ac(case, True, True)
    assert r.converged and r.pg[1] == 0 and r.pg[0] > 150
    assert r.sf[k1].real == 0 and r.sf[k2].real == pytest.approx(-20, abs=1e-6)
    # Closing every device and node gives the BUS DATA's bus-branch network back.
    whole, rep0 = read_raw(_close_all(text).encode())
    assert whole.bus_ids.tolist() == [1, 2, 3, 4, 5] and whole.bus[:, 1].tolist() == [REF, 2, 1, 1, 1]
    assert whole.gen[:, 7].all() and whole.branch[:, 10].all() and whole.bus[:, 2].sum() == 210
    assert not {"node-cut", "node-split", "node-dead-bus"} & {w["key"] for w in rep0.warnings}
    assert _ac(whole, True, True).converged


def _insert_after(text: str, pattern: str, line: str) -> str:
    """`line` inserted after the first line matching `pattern` (a regular expression)."""
    out, n = re.subn(rf"^(.*{pattern}.*\n)", lambda m: m.group(1) + line + "\n", text, count=1, flags=re.MULTILINE)
    assert n == 1, pattern
    return out


def _sw(ni: int, nj: int, name: str, status: int = 1) -> str:
    """A substation switching-device line (a breaker, X 1e-4) in the fixture's layout."""
    return f"     {ni},  {nj}, '1 ','{name}',     2,     {status},     1, 0.00010,   0.00,   0.00,   0.00"


def _switching(*edits) -> tuple[Case, object, str]:
    """The node-breaker switching fixture with lines inserted: (pattern, line) pairs, or (old, None) to drop one."""
    text = (FIX / "v35_node_breaker_switching.raw").read_text()
    for pattern, line in edits:
        if line is None:
            assert text.count(pattern) == 1, pattern
            text = text.replace(pattern, "")
        else:
            text = _insert_after(text, pattern, line)
    case, rep = read_raw(text.encode())
    return case, rep, text


def test_a_bus_keeps_the_part_holding_its_equipment():
    """Bus 1's unit and lines sit on a four-node part; an open coupler cuts off five bare nodes. The bus keeps the
    part with its equipment (most nodes only breaks a tie), so the swing bus and its unit keep their number."""
    plain, _ = read_raw(FIX / "v35_node_breaker_switching.raw")
    edits = [("'A L13 BREAKER", _sw(1, 5, "A COUPLER (OPEN)", 0))]
    for n in range(5, 10):
        edits.insert(0, ("'A L13 +',", f"     {n},'A BARE {n}',     1,     1"))
        if n > 5:
            edits.append(("'A COUPLER", _sw(5, n, f"A BARE {n}")))
    case, rep, _ = _switching(*edits)
    assert all(np.array_equal(getattr(case, a), getattr(plain, a)) for a in ("bus", "gen", "branch"))
    assert [nd[2] for nd in case.meta["psse"]["substations"][0]["nodes"]] == [1, 1, 1, 1, None, None, None, None, None]
    split = {w["key"]: w for w in rep.warnings}["node-split"]
    assert split["examples"] == ["bus 3 -> 6 (substation 3, nodes 7, 8, 9)"]  # the fixture's own split, alone


def test_equipment_on_a_node_closed_onto_another_bus_follows_it_with_a_warning():
    """Line 3-4 #2's bus-3 end sits on a node of bus 3 in DELTA's substation, closed onto DELTA's hub: the line
    has both ends on bus 4, and the report says why."""
    case, rep, _ = _switching(("'D L45 +',", "     7,'D C34',     3,     1"),
                              ("'D L45 BREAKER", _sw(1, 7, "D C34 BREAKER")),
                              ("     4,  6, 'B',     5,", "     3,  7, 'B',     4,       '2 '"),
                              ("     3,  9, 'B',     4,       '2 '\n", None))
    msgs = {w["key"]: w for w in rep.warnings}
    assert msgs["terminal-move"]["examples"] == ["line 167: B at bus 3 #2 -> bus 4"]
    (skip,) = [x for x in rep.skipped if x["record"] == "branch"]
    assert skip["reason"].startswith("both ends on one bus once node-breaker data set the buses")
    assert case.bus_ids.tolist() == [1, 2, 3, 4, 5]  # the CHARLIE part left with load 3 #3 alone is cut off


def test_a_vsc_converter_follows_its_terminal_like_any_equipment():
    """A VSC line 2-4 whose bus-4 converter sits on a node at STATUS 0 is cut off, like any equipment; with the node
    in service it injects as usual, and neither file warns about the terminals."""
    def with_vsc(status: int):
        vsc = "'VSC 2-4',1, 0.7100,   1,1.0000\n     2,   2,   1, -30.00,1.00000\n     4,   1,   1,  30.00,1.00000"
        return _switching(("BEGIN VSC DC LINE DATA", vsc),
                          ("'B L24 +',", "     8,'B VSC',     2,     1"),
                          ("'B L24 BREAKER", _sw(1, 8, "B VSC BREAKER")),
                          ("     2,  7, 'B',     4,", "     2,  8, 'V','VSC 2-4'"),
                          ("'D L45 +',", f"     7,'D VSC',     4,     {status}"),
                          ("'D L45 BREAKER", _sw(1, 7, "D VSC BREAKER")),
                          ("     4,  6, 'B',     5,", "     4,  7, 'V','VSC 2-4'"))[:2]

    case, rep = with_vsc(1)
    assert [(x["bus"], x["p"]) for x in case.meta["psse"]["injections"]] == [(2, -30.0), (4, 30.0)]
    assert not {"terminal-kind", "terminal-missing"} & {w["key"] for w in rep.warnings}
    case, rep = with_vsc(0)
    assert not case.meta["psse"]["injections"]
    assert ("vsc dc", "cut off by open switching devices or an out-of-service node") in {
        (x["record"], x["reason"]) for x in rep.skipped}
    cut = {w["key"]: w for w in rep.warnings}["node-cut"]
    assert cut["count"] == 6 and any("V at bus 4 #VSC 2-4" in e for e in cut["examples"])
    assert not {"terminal-kind", "terminal-missing"} & {w["key"] for w in rep.warnings}


def test_contingency_files_resolve_through_node_breaker_changes():
    """A .con names elements by the RAW file's bus numbers, before merges, terminal moves and splits."""
    from chatlmp.importers.psse_aux import load_aux

    merged, _ = read_raw(FIX / "v35_node_breaker.raw")  # bus 2 merged into bus 1
    out = load_aux(merged, con_text="CONTINGENCY 'NORTH-SOUTH'\n OPEN BRANCH FROM BUS 2 TO BUS 5 CKT 1\nEND\n"
                                    "CONTINGENCY 'GEN4'\n TRIP MACHINE 1 FROM BUS 4\nEND\nEND\n",
                   sub_text="SUBSYSTEM 'NORTH'\n BUS 2\nEND\nEND\n")
    assert [(c.name, c.branches, c.gens) for c in out["contingencies"]] == [
        ("NORTH-SOUTH", [_row(merged, 1, 5)], []), ("GEN4", [], [1])]
    assert [(x["name"], x["buses"]) for x in out["subsystems"]] == [("NORTH", [1])]

    case, _ = read_raw(FIX / "v35_node_breaker_switching.raw")  # line 3-4 #2 moved to bus 6, split off bus 3
    con = ("CONTINGENCY 'CD2'\n OPEN BRANCH FROM BUS 3 TO BUS 4 CKT 2\nEND\n"
           "CONTINGENCY 'BG2'\n TRIP MACHINE 2 FROM BUS 2\nEND\n"
           "CONTINGENCY 'CHARLIE'\n DISCONNECT BUS 3\nEND\nEND\n")
    sub = "SUBSYSTEM 'C'\n BUS 3\nEND\nSUBSYSTEM 'R'\n BUSES 3 TO 3\nEND\nEND\n"
    out = load_aux(case, con_text=con, sub_text=sub)
    got = {c.name: (sorted(c.branches), c.gens) for c in out["contingencies"]}
    at3 = sorted([_row(case, 1, 3), _row(case, 2, 3), _row(case, 3, 4, "1"), _row(case, 6, 4, "2")])
    assert got == {"CD2": ([_row(case, 6, 4, "2")], []), "BG2": ([], [2]), "CHARLIE": (at3, [])}
    assert [(x["name"], x["buses"]) for x in out["subsystems"]] == [("C", [3, 6]), ("R", [3, 6])]


def test_bus_owners_select_in_subsystems_and_monitors():
    """OWNER in a .sub or .mon selects the buses whose OWNER field says so (a split-off bus keeps its bus's)."""
    from chatlmp.importers.psse_aux import load_aux

    case, rep = read_raw(FIX / "v35_node_breaker_switching.raw")
    assert case.meta["bus_owner"] == [1, 2, 2, 1, 1, 2] and case.meta["owners"] == {1: "OWNER ONE", 2: "OWNER TWO"}
    out = load_aux(case, sub_text="SUBSYSTEM 'TWO'\n OWNER 2\nEND\nEND\n",
                   mon_text="MONITOR BRANCHES IN SUBSYSTEM 'TWO'\nEND\n")
    assert [(x["name"], x["buses"]) for x in out["subsystems"]] == [("TWO", [2, 3, 6])]
    inside = [k for k in range(case.nl) if {int(case.branch[k, 0]), int(case.branch[k, 1])} <= {2, 3, 6}]
    assert np.flatnonzero(out["monitor"].branches).tolist() == inside
    assert "no-owner" not in {w["key"].split(":")[-1] for w in out["report"].warnings}


def _veragrid_edit(text: str, sub: str, switch: tuple[int, int] | None = None, node: int | None = None) -> str:
    """VeraGrid's IEEE 14 node-breaker file with one switching device opened, or one node out of service."""
    out, cur = [], None
    for ln in text.splitlines():
        m = re.match(r"\s*\d+,'(SUBSTATION_\d+)\s*'", ln)
        if m:
            cur = m.group(1)
        if cur == sub and switch and re.match(rf"\s*{switch[0]},\s*{switch[1]}, '1 '", ln):
            parts = ln.split(",")
            parts[5] = "     0"
            ln = ",".join(parts)
        if cur == sub and node and re.match(rf"\s*{node},'{sub}_", ln):
            ln = re.sub(r",\s*1$", ",     0", ln)
        out.append(ln)
    return "\n".join(out) + "\n"


@pytest.mark.parametrize("edit, check", [
    (("SUBSTATION_2", (1, 8), None), "unit"),  # the breaker of the unit at bus 2
    (("SUBSTATION_8", (10, 11), None), "line"),  # the breaker of line 4-5 at bus 4
    (("SUBSTATION_2", None, 7), "load"),  # the node of the load at bus 2
    (("SUBSTATION_10", (1, 5), None), "vsc"),  # the breaker of VSC line CBX-CS1's converter at bus 10
])
def test_veragrid_node_breaker_switching(edit, check):
    """PSS/E 35.3's IEEE 14 node-breaker file: each change of switch or node state changes the network."""
    text = _need(TESTS / "veragrid" / "IEEE_14_v35_3_nudox_1_hvdc_substations_x_desf.raw").read_text()
    base, _ = read_raw(text.encode())
    case, rep = read_raw(_veragrid_edit(text, *edit).encode())
    assert {w["key"] for w in rep.warnings} - {"node-breaker", "vsc", "cod-3"} == {
        "node-cut", "IC=1: the file is marked as a change case; it is imported as a complete case"}
    if check == "unit":
        g = int(np.flatnonzero(case.gen[:, 0] == 2)[0])
        assert base.gen[g, 7] == 1 and case.gen[g, 7] == 0
    elif check == "line":
        assert base.branch[_row(base, 4, 5), 10] == 1 and case.branch[_row(case, 4, 5), 10] == 0
    elif check == "load":
        assert base.bus[base.bus_index(2), 2] - case.bus[case.bus_index(2), 2] == pytest.approx(21.7)
    else:
        assert [x["name"] for x in case.meta["psse"]["injections"]] == ["CBX-CS2", "CBX-CS2"]
        assert {(x["record"], x["reason"]) for x in rep.skipped} == {
            ("vsc dc", "cut off by open switching devices or an out-of-service node")}
    assert _ac(case, False, False).converged  # with Q limits, losing the 319 MW unit at bus 2 collapses the voltage


# ---- Texas2k: the RAW against the MATPOWER file of the same release ----------------------------------------
def test_texas2k_raw_matches_matpower_export():
    raw_path = _need(TEXAS / "Texas2000_June2016.RAW")
    m = _mpc_case(_need(TEXAS / "Texas2000_June2016.m"))
    case, rep = read_raw(raw_path, "texas2k-raw")
    assert rep.version == "32" and not rep.warnings and not rep.skipped
    assert (case.nb, case.ng, case.nl) == (2007, 282, 3043)
    assert rep.counts["two-winding transformer"] == 562 and int(np.sum(case.branch_kind == "transformer")) == 562
    assert np.array_equal(case.bus_ids, m.bus_ids)
    # The RAW lists lines then transformers; the .m interleaves them. Align rows by (from, to, occurrence).
    rows: dict = {}
    for k, (f, t) in enumerate(m.branch[:, :2].astype(int)):
        rows.setdefault((f, t), []).append(k)
    perm = np.array([rows[(f, t)].pop(0) for f, t in case.branch[:, :2].astype(int)])
    mb = m.branch[perm]
    # Everything but the printed precision is identical: types, areas, kV, shunts, taps, shifts, ratings,
    # statuses and the generator table's structure.
    assert np.array_equal(case.bus[:, [1, 4, 5, 6, 9, 10]], m.bus[:, [1, 4, 5, 6, 9, 10]])
    tap_raw = np.where(case.branch[:, 8] == 0, 1.0, case.branch[:, 8])
    assert np.array_equal(tap_raw, np.where(mb[:, 8] == 0, 1.0, mb[:, 8]))
    assert np.array_equal(case.branch[:, [5, 6, 7, 9, 10]], mb[:, [5, 6, 7, 9, 10]])
    assert np.array_equal(case.gen[:, [0, 5, 6, 7, 8, 9]], m.gen[:, [0, 5, 6, 7, 8, 9]])
    # Print precision: the RAW has R/X/B to 5 decimals, the .m to 6; the RAW has MW/Mvar to 3 decimals, the
    # .m to 2; voltages to 5 vs 7. Every value agrees within the two half-units, and where it does not equal
    # the 5-decimal rounding of the .m value, the .m value is an exact tie (6th decimal 5).
    dz = np.abs(case.branch[:, 2:5] - mb[:, 2:5])
    assert dz.max() <= 0.5e-5 + 0.5e-6 + 1e-12
    ties = np.abs(np.round(mb[:, 2:5] * 1e6) % 10 - 5) < 1e-6
    assert np.all((np.abs(case.branch[:, 2:5] - np.round(mb[:, 2:5], 5)) < 1e-12) | ties)
    assert np.abs(case.bus[:, 2:4] - m.bus[:, 2:4]).max() <= 0.0055
    assert np.abs(case.gen[:, 1:5] - m.gen[:, 1:5]).max() <= 0.0055
    # The true differences that print precision causes (measured, kept as regression bounds).
    Yr, _ = _ybus_by_number(case)
    Ym, _ = _ybus_by_number(m)
    assert abs(Yr - Ym).max() < 35.2  # 35.17 p.u. at bus 1885 (X 0.00074 vs 0.000743), |Y| up to 9589
    for lim in (False, True):
        a, b = _ac(case, lim, False), _ac(m, lim, False)
        assert a.converged and b.converged
        assert np.abs(a.vm - b.vm).max() < 2e-4 and np.abs(a.va - b.va).max() < 0.021
    # Harmonized: take the RAW value wherever the two files agree within print precision. Ybus is then
    # identical and the AC solution identical to 1e-8 p.u. / degrees, flat or case start, with or without
    # reactive limits: the importer adds nothing beyond the printed digits.
    h = m.copy()
    h.branch = h.branch[perm]  # same row order, so even the floating-point summation order matches
    h.branch[:, 2:5] = case.branch[:, 2:5]
    h.bus[:, 2:4] = case.bus[:, 2:4]
    h.bus[:, 7:9] = case.bus[:, 7:9]
    h.gen[:, 1:5] = case.gen[:, 1:5]
    Yh, _ = _ybus_by_number(h)
    assert abs(Yr - Yh).max() == 0.0
    for lim in (False, True):
        for flat in (True, False):
            a, b = _ac(case, lim, flat), _ac(h, lim, flat)
            assert a.converged and b.converged
            assert np.abs(a.vm - b.vm).max() < 1e-8 and np.abs(a.va - b.va).max() < 1e-8


# ---- MATPOWER's PSS/E tests (psse2mpc expected conversions) ----------------------------------------------
def _matpower_conventions(case: Case) -> Case:
    """Our case in psse2mpc's conventions: no magnetizing admittance, no impedance correction, no DC/FACTS
    injections, and constant-current/admittance loads folded into PD/QD at the case voltage."""
    c = case.copy()
    ps = c.meta["psse"]
    for s in ps["branch_shunts"]:
        if s["kind"] == "magnetizing":
            i = c.bus_index(s["bus"])
            c.bus[i, 4] -= s["g"]
            c.bus[i, 5] -= s["b"]
    for ld in ps["loads"]:
        i = c.bus_index(ld["bus"])
        vm = c.bus[i, 7]
        c.bus[i, 4] -= ld["yp"]
        c.bus[i, 5] -= ld["yq"]
        c.bus[i, 2] += ld["ip"] * (vm - 1) + ld["yp"] * vm ** 2
        c.bus[i, 3] += ld["iq"] * (vm - 1) - ld["yq"] * vm ** 2
    for inj in ps["injections"]:
        i = c.bus_index(inj["bus"])
        c.bus[i, 2] += inj["p"]
        c.bus[i, 3] += inj["q"]
    for k, (fr, fi) in ps["impedance_correction"].items():
        z = complex(c.branch[k, 2], c.branch[k, 3]) / complex(fr, fi)
        c.branch[k, 2], c.branch[k, 3] = z.real, z.imag
    return c


def _sorted_branches(br):
    br = br[:, :11].copy()
    br[br[:, 8] == 0, 8] = 1.0
    return br[np.lexsort((br[:, 9], br[:, 8], br[:, 4], br[:, 3], br[:, 2], br[:, 1], br[:, 0]))]


@pytest.mark.parametrize("name", ["t_psse_case2", "t_psse_case3", "t_case9_save2psse"])
def test_matches_matpower_psse2mpc(name):
    d = TESTS / "matpower"
    case, rep = read_raw(_need(d / f"{name}.raw"), name)
    m = _mpc_case(_need(d / f"{name}.m"))
    c = _matpower_conventions(case)
    ob, om = np.argsort(c.bus_ids), np.argsort(m.bus_ids)
    assert np.array_equal(c.bus_ids[ob], m.bus_ids[om])
    np.testing.assert_allclose(c.bus[ob, :13], m.bus[om, :13], rtol=0, atol=5e-6)  # .m prints 6 digits
    np.testing.assert_allclose(c.gen[:, :10], m.gen[:, :10], rtol=0, atol=1e-9)
    np.testing.assert_allclose(_sorted_branches(c.branch), _sorted_branches(m.branch), rtol=0, atol=1e-9)
    Yc, _ = _ybus_by_number(c)
    Ym, _ = _ybus_by_number(m)
    assert abs(Yc - Ym).max() < 1e-9
    if name == "t_psse_case2":  # no DC data: the AC solutions must agree too
        for lim in (False, True):
            a, b = _ac(case, lim, True), _ac(m, lim, True)
            assert np.abs(a.vm[ob] - b.vm[om]).max() < 1e-8 and np.abs(a.va[ob] - b.va[om]).max() < 1e-8
    if name == "t_psse_case3":  # star buses numbered as MATPOWER numbers them; all four DC/FACTS kinds warned
        assert [x["star"] for x in case.meta["psse"]["xfmr3"]] == [100001, 100002, 100003, 100004]
        keys = {w["key"] for w in rep.warnings}
        assert {"dc2", "vsc", "facts", "facts-skip", "mtdc"} <= keys
        assert case.meta["psse"]["multisection"][0]["id"] == "&1"


# ---- PowerModels.jl PTI test files ---------------------------------------------------------------------
@pytest.mark.parametrize("name", ["case24", "frankenstein_00", "case30", "case14"])
def test_matches_powermodels_matpower_equivalents(name):
    d = TESTS / "powermodels"
    case, _ = read_raw(_need(d / "pti" / f"{name}.raw"), name)
    m = _mpc_case(_need(d / "matpower" / f"{name}.m"))
    # Data differences between PowerModels' paired files (not conversions): its RAW files write R = 1e-7
    # where the .m has 0, and case14.raw declares bus 8 PV where case14.m has it PQ.
    c = case.copy()
    c.branch[c.branch[:, 2] == 1e-7, 2] = 0.0
    if name == "case14":
        c.bus[c.bus_index(8), 1] = m.bus[m.bus_index(8), 1]
    Yc, oc = _ybus_by_number(c)
    Ym, om = _ybus_by_number(m)
    assert abs(Yc - Ym).max() < 1e-12
    for lim in (False, True):
        a, b = _ac(c, lim, False), _ac(m, lim, False)
        assert a.converged and b.converged
        assert np.abs(a.vm[oc] - b.vm[om]).max() < 1e-8 and np.abs(a.va[oc] - b.va[om]).max() < 1e-8


def test_powermodels_transformer_conversions():
    d = TESTS / "powermodels" / "pti"
    # three_winding_test.raw: PowerModels' expected legs (r, x, tap) and statuses STAT 0/1/2/3/4.
    case, _ = read_raw(_need(d / "three_winding_test.raw"))
    assert case.nb == 8 and case.nl == 15
    for k, (r, x, tap) in enumerate([(0.00225, 0.05, 1.1), (0.00225, 0.15, 1.0), (-0.00155, 0.15, 1.0)] * 5):
        assert case.branch[k, 2:4] == pytest.approx([r, x], abs=1e-4) and case.branch[k, 8] == pytest.approx(tap)
    assert [k for k in range(15) if case.branch[k, 10] == 0] == [0, 1, 2, 7, 11, 12]
    assert case.bus[case.bus_index(10001), 1] == NONE
    case, _ = read_raw(_need(d / "three_winding_test_2.raw"))
    assert case.branch[:, 3] == pytest.approx([0.05, 0.15, 0.15], abs=1e-4) and case.branch[0, 8] == pytest.approx(1.1)
    case, _ = read_raw(_need(d / "frankenstein_00_2.raw"))
    k = int(np.flatnonzero(case.branch_kind == "transformer")[0])
    assert case.branch[k, 3] == pytest.approx(0.179, abs=1e-3) and case.branch[k, 8] == pytest.approx(1.019, abs=1e-3)
    # Magnetizing admittance g = 5e-3, b = 6.74e-3 p.u. (PowerModels' g_fr/b_fr) as a winding-1 bus shunt.
    for name, bus in (("two_winding_mag_test.raw", 2), ("three_winding_mag_test.raw", 1001)):
        case, _ = read_raw(_need(d / name))
        assert case.bus[case.bus_index(bus), 4:6] == pytest.approx([0.5, 0.674])


def test_powermodels_parse_robustness():
    d = TESTS / "powermodels" / "pti"
    _need(d / "frankenstein_70.raw")
    case, rep = read_raw(d / "frankenstein_70.raw")
    keys = {w["key"] for w in rep.warnings}
    assert {"vsc", "facts", "facts-skip", "mtdc"} <= keys and rep.counts["impedance correction"] == 2
    assert any(s["record"] == "two-terminal dc" and "blocked" in s["reason"] for s in rep.skipped)
    case, rep = read_raw(d / "case7_tplgy.raw")
    assert case.bus[case.bus_index(6), 1] == NONE and "isolated" in {w["key"] for w in rep.warnings}
    case, rep = read_raw(d / "parser_test_defaults.raw")  # every field defaulted, no REV
    assert rep.version == "31" and case.nb == 4 and rep.counts["three-winding transformer"] == 1
    for name in ("parser_test_a.raw", "parser_test_b.raw", "parser_test_c.raw", "parser_test_h.raw",
                 "parser_test_k.raw", "case5.raw", "case73.raw", "case4_3wtf_vnom0_cw2.raw",
                 "case4_3wtf_vnom0_cw3.raw", "case3_2wtf_vmon0.raw", "two-terminal-hvdc_test.raw",
                 "vsc-hvdc_test.raw"):
        read_raw(d / name)


def test_veragrid_v35_node_breaker_file():
    path = _need(TESTS / "veragrid" / "IEEE_14_v35_3_nudox_1_hvdc_substations_x_desf.raw")
    case, rep = read_raw(path)
    assert rep.version == "35" and rep.counts["system-wide"] == 18
    assert (rep.counts["substation"], rep.counts["substation node"], rep.counts["substation switching device"],
            rep.counts["substation terminal"]) == (16, 93, 74, 76)
    assert case.nb == 20 and rep.counts["bus"] == 19 and len(case.meta["psse"]["xfmr3"]) == 1
    subs = case.meta["psse"]["substations"]
    assert len(subs) == 16 and sum(len(x["nodes"]) for x in subs) == 93
    assert subs[0]["name"] == "SUBSTATION_1" and subs[0]["lat"] is None  # the file's 0, 0 is no position
    assert _ac(case, True, False).converged
    # Every device closed and every node in service: nothing moves, nothing to warn about the terminals (its VSC
    # converters' terminals included).
    assert {w["key"] for w in rep.warnings} - {"node-breaker", "vsc", "cod-3"} == {
        "IC=1: the file is marked as a change case; it is imported as a complete case"}


# ---- full-precision round trip: the importer itself is exact ---------------------------------------------------
@pytest.mark.parametrize("fixture", ["texas", "ieee118", "ieee300"])
def test_full_precision_raw_round_trip_is_identical(fixture, request):
    """The published Texas2k RAW and .m differ in printed digits (above), so the importer is pinned exactly by
    writing the MATPOWER case as RAW with every digit and reading it back: Ybus identical, AC to 1e-8 p.u."""
    from chatlmp.importers.psse_write import write_raw

    m = request.getfixturevalue(fixture)
    case, rep = read_raw(write_raw(m).encode(), "rt")
    assert not rep.skipped
    assert (case.nb, case.ng, case.nl) == (m.nb, m.ng, m.nl)
    assert np.array_equal(case.bus_ids, m.bus_ids)
    Yr, _ = _ybus_by_number(case)
    Ym, _ = _ybus_by_number(m)
    assert abs(Yr - Ym).max() <= 1e-12 * abs(Ym).max()
    for lim in (False, True):
        a, b = _ac(case, lim, False), _ac(m, lim, False)
        assert a.converged and b.converged
        assert np.abs(a.vm - b.vm).max() < 1e-8 and np.abs(a.va - b.va).max() < 1e-8
