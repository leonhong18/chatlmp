"""CIM / CGMES importer: a hand-written EQ+TP+SSH+GL set with hand-computed per-unit values, and the ENTSO-E
conformity models (when downloaded to $CHATLMP_DATA/cases/cgmes, see SOURCE.txt there) compared with their
own SV solutions.
"""
import math
import os
import subprocess
import sys
import zipfile
from pathlib import Path
from xml.etree import ElementTree

import numpy as np
import pytest

from chatlmp.config import DATA
from chatlmp.engine.acpf import ACOptions, ac_power_flow
from chatlmp.engine.network import topology
from chatlmp.importers.cgmes import is_cgmes, read_cgmes
from chatlmp.model.case import (
    BASE_KV,
    BR_B,
    BR_R,
    BR_STATUS,
    BR_X,
    BS,
    BUS_TYPE,
    F_BUS,
    GEN_BUS,
    GEN_STATUS,
    MBASE,
    PD,
    PG,
    PMAX,
    PMIN,
    PQ,
    QD,
    QG,
    QMAX,
    QMIN,
    RATE_A,
    RATE_B,
    RATE_C,
    REF,
    SHIFT,
    T_BUS,
    TAP,
    VG,
)

FIX = Path(__file__).parent / "fixtures" / "cgmes"
TINY = [FIX / f"tiny_{p}.xml" for p in ("EQ", "TP", "SSH", "GL")]
MODELS = DATA / "cases" / "cgmes"


def tiny_files(**replace) -> dict[str, bytes]:
    files = {p.name: p.read_bytes() for p in TINY}
    for name, (old, new) in replace.items():
        assert old.encode() in files[name]
        files[name] = files[name].replace(old.encode(), new.encode())
    return files


# ---- hand-written set ------------------------------------------------------------------------------------------
def test_tiny_buses_and_metadata():
    case, rep = read_cgmes(TINY, "tiny", "Tiny")
    assert rep.version == "CGMES 2.4.15"
    assert any("TopologicalNodes from the TP profile" in n for n in rep.notes)
    # A1 and A2 share a TopologicalNode (closed breaker); A3 sits behind the open breaker
    assert case.bus_names == ["ALPHA110", "ALPHA110-3", "BETA110", "BETA20"]
    assert case.meta["cim"]["bus_mrid"] == ["tnA", "tnA3", "tnB", "tnC"]
    assert case.meta["source_format"] == "cgmes"
    assert list(case.bus_sub) == [0, 0, 1, 1] and case.sub_names == {0: "Alpha", 1: "Beta"}
    assert case.area_names == {1: "Test region"}
    assert list(case.bus[:, BASE_KV]) == [110, 110, 110, 20]
    assert list(case.bus[:, BUS_TYPE]) == [REF, PQ, PQ, PQ]
    # loads: SSH p/q (EnergyConsumer at A2 lands on ALPHA110)
    assert list(case.bus[:, PD]) == [30, 5, 0, 20] and list(case.bus[:, QD]) == [10, 1, 0, 5]
    # shunt: 2 sections x 8.2644628e-4 S x 110 kV^2 = 20 MVAr
    assert case.bus[2, BS] == pytest.approx(20.0, abs=1e-4)
    # GL: per-substation WGS84 points (the PositionPoint refers to its Location by urn:uuid)
    assert case.geo and case.meta["coordinates"] == "cgmes-gl"
    assert list(case.bus_lon) == [4.35, 4.35, 4.40, 4.40] and list(case.bus_lat) == [50.85, 50.85, 51.2, 51.2]


def test_tiny_line_transformer_generator_per_unit():
    case, _ = read_cgmes(TINY, "tiny")
    assert case.meta["cim"]["branch_mrid"] == ["lineAB", "tr"]
    assert list(case.branch_kind) == ["line", "transformer"]
    line, xf = case.branch
    # line: Zbase = 110^2 / 100 = 121 ohm; r = 2.42/121, x = 12.1/121, b = 4.1322314e-5 * 121
    assert (line[F_BUS], line[T_BUS]) == (1, 3)
    assert line[[BR_R, BR_X, BR_B]] == pytest.approx([0.02, 0.1, 0.005], abs=1e-9)
    assert line[TAP] == 0 and line[SHIFT] == 0
    # ratings: PATL 500 A and TATL 600 A at 110 kV -> sqrt(3) * 110 * I / 1000 MVA
    assert line[RATE_A] == pytest.approx(math.sqrt(3) * 110 * 0.5)
    assert line[RATE_B] == line[RATE_C] == pytest.approx(math.sqrt(3) * 110 * 0.6)
    # transformer 110/21 kV on 110/20 kV buses, impedance on end 1 (1.21 + j24.2 ohm at 110 kV = 0.01 + j0.2 pu
    # on its own base), ratio tap changer on end 1 at step 2 x 1.25 % -> ratio 1.025:
    #   tau1 = 1.025 * 110 / 110, tau2 = 21 / 20, TAP = tau1 / tau2, z = (0.01 + j0.2) * tau2^2
    assert (xf[F_BUS], xf[T_BUS]) == (3, 4)
    assert xf[TAP] == pytest.approx(1.025 / 1.05, abs=1e-12)
    assert xf[[BR_R, BR_X, BR_B]] == pytest.approx([0.01 * 1.05**2, 0.2 * 1.05**2, 0.0], abs=1e-12)
    assert xf[RATE_A] == 40  # no limit set: the smaller end ratedS
    assert case.branch[:, BR_STATUS].tolist() == [1, 1]
    # machine: load sign convention p = -50, q = -10; AVR target 112.2 kV / 110 kV
    (gen,) = case.gen
    assert gen[GEN_BUS] == 1
    assert gen[[PG, QG, QMAX, QMIN, VG, PMAX, PMIN, MBASE]] == pytest.approx([50, 10, 40, -30, 1.02, 100, 0, 120])
    assert case.gen_fuel == ["hydro"] and case.meta["gen_ids"] == ["Alpha G1"]
    assert case.meta["cim"]["gen_mrid"] == ["sm"]


def test_tiny_ac_power_flow():
    case, _ = read_cgmes(TINY, "tiny")
    res = ac_power_flow(case, topology(case))
    assert res.converged
    assert res.vm[1] == 0  # ALPHA110-3: load behind the open breaker, no generation -> dead island
    assert res.vm[0] == pytest.approx(1.02)
    losses = float(np.sum(res.sf.real + res.st.real))
    assert res.pg[0] == pytest.approx(50 + losses, abs=1e-6) and 0 < losses < 2


def test_tiny_without_tp_collapses_connectivity_nodes():
    tp, _ = read_cgmes(TINY, "tiny")
    cn, rep = read_cgmes([p for p in TINY if "_TP" not in p.name], "tiny")
    assert any("no TP profile" in n and "1 closed switch" in n for n in rep.notes)
    assert cn.bus_names == ["Alpha BB", "Alpha node 3", "Beta 110", "Beta 20"]  # busbar section names the bus
    for a in ("bus", "branch", "gen"):
        np.testing.assert_allclose(getattr(cn, a), getattr(tp, a))
    # without TP the SSH switch state decides: opening A1-A2 leaves the A2 load on its own bus
    files = tiny_files(**{"tiny_SSH.xml": ('"#_brkA12"><cim:Switch.open>false', '"#_brkA12"><cim:Switch.open>true')})
    del files["tiny_TP.xml"]
    opened, _ = read_cgmes(files, "tiny")
    assert opened.nb == 5 and "Alpha node 2" in opened.bus_names


def test_tiny_disconnected_terminal_takes_the_line_out():
    files = tiny_files(**{"tiny_SSH.xml": ('"#_t_lineB"><cim:ACDCTerminal.connected>true',
                                           '"#_t_lineB"><cim:ACDCTerminal.connected>false')})
    case, _ = read_cgmes(files, "tiny")
    assert case.branch[:, BR_STATUS].tolist() == [0, 1]


def test_tiny_inputs_dict_zip_and_directory(tmp_path):
    ref, _ = read_cgmes(TINY, "tiny")
    z = tmp_path / "tiny.zip"
    with zipfile.ZipFile(z, "w") as f:
        for p in TINY:
            f.write(p, p.name)
    for src in (tiny_files(), z, FIX, {"bundle.zip": z.read_bytes()}):
        case, _ = read_cgmes(src, "tiny")
        np.testing.assert_allclose(case.branch, ref.branch)
        assert case.bus_names == ref.bus_names


def test_sniffing_and_refusals():
    assert is_cgmes(TINY[0].read_bytes())
    assert not is_cgmes(b"function mpc = case9\nmpc.baseMVA = 100;\n")
    assert not is_cgmes(b"<?xml version='1.0'?><svg xmlns='http://www.w3.org/2000/svg'/>")
    bomb = tiny_files(**{"tiny_EQ.xml": ("<rdf:RDF ", '<!DOCTYPE r [<!ENTITY a "aaaa">]>\n<rdf:RDF ')})
    with pytest.raises(ValueError, match="DOCTYPE"):
        read_cgmes(bomb, "tiny")
    # a comment or processing instruction before the DOCTYPE holding "<x" does not hide it (the entity used to
    # expand: a 16 KB file gave a 1,000,000-character substation name)
    entity = '<!DOCTYPE r [<!ENTITY a "INJECTED">]>\n<rdf:RDF '
    for before in ("<!-- <x -->\n", "<?pi <a?>\n"):
        with pytest.raises(ValueError, match="DOCTYPE"):
            read_cgmes(tiny_files(**{"tiny_EQ.xml": ("<rdf:RDF ", before + entity)}), "tiny")
    # CIM before CGMES (TransformerWinding, not PowerTransformerEnd) would lose every transformer: refused
    for old in ("2009/CIM-schema-cim14", "2005/CIM-schema-cim10"):
        files = {k: v.replace(b"2013/CIM-schema-cim16", old.encode()) for k, v in tiny_files().items()}
        with pytest.raises(ValueError, match=rf"CIM{old[-2:]} \(http://iec.ch/TC57/{old}#\) predates CGMES"):
            read_cgmes(files, "tiny")
    # ... whatever its namespace is called: the TransformerWindings themselves give it away
    for ns in ("http://iec.ch/TC57/CIM10#", "http://www.example.com/CIM-cim14#"):
        files = {k: v.replace(b"http://iec.ch/TC57/2013/CIM-schema-cim16#", ns.encode())
                 for k, v in tiny_files().items()}
        files["tiny_EQ.xml"] = files["tiny_EQ.xml"].replace(b"cim:PowerTransformerEnd", b"cim:TransformerWinding")
        with pytest.raises(ValueError, match=rf"CIM with 2 TransformerWinding\(s\) \({ns}\) predates CGMES"):
            read_cgmes(files, "tiny")
    with pytest.raises(ElementTree.ParseError):  # malformed: left to ElementTree, which says where
        read_cgmes({"tiny_EQ.xml": TINY[0].read_bytes()[:-12]}, "tiny")
    with pytest.raises(ValueError):
        read_cgmes({"x.m": b"mpc = 1;"}, "tiny")


def test_an_upload_without_ssh_says_so():
    """Without SSH every unit sits at 0 MW and the case still "converges"; only the loads used to be warned about."""
    assert not [w for w in read_cgmes(TINY, "tiny")[1].warnings if w["key"] == "no-ssh"]
    case, rep = read_cgmes([p for p in TINY if "_SSH" not in p.name], "tiny")
    assert rep.warnings[0]["key"] == "no-ssh" and rep.warnings[0]["message"].startswith("no SSH profile")
    assert case.gen[:, PG].tolist() == [0]
    # one model of a merged upload without its SSH: each unit left at 0 MW is warned about, as loads are
    case, rep = read_cgmes(tiny_files(**{"tiny_SSH.xml": ("<cim:RotatingMachine.p>-50</cim:RotatingMachine.p>", "")}),
                           "tiny")
    assert [(w["count"], w["examples"]) for w in rep.warnings if w["key"] == "gen-nop"] == [(1, ["Alpha G1"])]
    assert not [w for w in read_cgmes(TINY, "tiny")[1].warnings if w["key"] == "gen-nop"]


def test_terminal_on_an_undefined_topological_node_keeps_its_connectivity_node():
    """A TP whose terminal names a TopologicalNode no file defines (EQ and TP out of step) used to put the
    transformer's LV end on a new isolated bus, leaving the 20 MW load there dead with no warning."""
    ref, _ = read_cgmes(TINY, "tiny")
    files = tiny_files(**{"tiny_TP.xml": ('"#_t_tr2"><cim:Terminal.TopologicalNode rdf:resource="#_tnC"',
                                          '"#_t_tr2"><cim:Terminal.TopologicalNode rdf:resource="#_tnGONE"')})
    case, rep = read_cgmes(files, "tiny")
    assert case.bus_names == ref.bus_names
    np.testing.assert_array_equal(case.branch, ref.branch)
    (w,) = [w for w in rep.warnings if w["key"] == "tn-missing"]
    assert w["examples"] == ["Beta T1: tnGONE"]


def test_transformer_end_without_rated_voltage():
    """ratedU is mandatory in CGMES: without it the transformer used to be a NaN branch, so no AC solve converged.
    The end's base voltage stands in (20 kV here, not the 21 kV rating), with a warning."""
    files = tiny_files(**{"tiny_EQ.xml": ("<cim:PowerTransformerEnd.ratedU>21</cim:PowerTransformerEnd.ratedU>", "")})
    case, rep = read_cgmes(files, "tiny")
    assert np.isfinite(case.branch).all()
    assert case.branch[1, TAP] == pytest.approx(1.025) and case.branch[1, BR_X] == pytest.approx(0.2)
    (w,) = [w for w in rep.warnings if w["key"] == "xf-ratedu"]
    assert w["examples"] == ["Beta T1 LV: 20 kV"]
    assert ac_power_flow(case, topology(case)).converged
    # with no base voltage either (end, node or voltage level), the branch is skipped and says why
    for name, cls in (("tiny_EQ.xml", "TransformerEnd"), ("tiny_EQ.xml", "VoltageLevel"),
                      ("tiny_TP.xml", "TopologicalNode")):
        files[name] = files[name].replace(f'<cim:{cls}.BaseVoltage rdf:resource="#_bv20"/>'.encode(), b"")
    case, rep = read_cgmes(files, "tiny")
    assert np.isfinite(case.branch).all() and np.isfinite(case.bus).all() and case.nl == 1
    assert [(s["record"], s["count"], s["reason"]) for s in rep.skipped] == [
        ("PowerTransformer", 1, "an end has no ratedU and no base voltage")]
    assert not [w for w in rep.warnings if w["key"] == "xf-ratedu"]  # no base voltage was used
    assert ac_power_flow(case, topology(case)).converged
    # the HV end without its ratedU too: it finds its base voltage, but the transformer is skipped all the same, so
    # no warning may say a base voltage was used for it
    files["tiny_EQ.xml"] = files["tiny_EQ.xml"].replace(b"<cim:PowerTransformerEnd.ratedU>110</cim:PowerTransformerEnd"
                                                        b".ratedU>", b"")
    case, rep = read_cgmes(files, "tiny")
    assert case.nl == 1 and [s["reason"] for s in rep.skipped] == ["an end has no ratedU and no base voltage"]
    assert not [w for w in rep.warnings if w["key"] == "xf-ratedu"]


def test_two_versions_of_a_profile_are_refused():
    """Two hours (or variants) of one model in one upload: a later SSH used to overwrite the earlier one's loads by
    mRID while the first SV's voltages were kept, with no warning (MicroGrid BE: 802 MW of load, double)."""
    files = tiny_files()
    files["tiny_SSH_2.xml"] = files["tiny_SSH.xml"].replace(b"<cim:EnergyConsumer.p>30<", b"<cim:EnergyConsumer.p>60<")
    with pytest.raises(ValueError, match="tiny_SSH.xml and tiny_SSH_2.xml both set Terminal t_bbA in the SSH profile: "
                                         "two versions of one model"):
        read_cgmes(files, "tiny")
    # with FullModel headers: the same profile and modelingAuthoritySet twice, named with the scenario times
    header = "<md:Model.profile>http://entsoe.eu/CIM/SteadyStateHypothesis/1/1</md:Model.profile>"
    for name, hour in (("tiny_SSH.xml", "15"), ("tiny_SSH_2.xml", "16")):
        files[name] = files[name].replace(header.encode(), (
            f"<md:Model.scenarioTime>2026-10-20T{hour}:30:00Z</md:Model.scenarioTime>{header}"
            "<md:Model.modelingAuthoritySet>http://tiny.test/CGMES</md:Model.modelingAuthoritySet>").encode())
    with pytest.raises(ValueError, match=r"two versions of the SSH profile of one model \(http://tiny.test/CGMES, "
                                         r"scenarioTime 2026-10-20T15:30:00Z and 2026-10-20T16:30:00Z\)"):
        read_cgmes(files, "tiny")
    del files["tiny_SSH_2.xml"]
    assert read_cgmes(files, "tiny")[0].bus[:, PD].sum() == 55


def test_two_versions_under_one_file_name_are_refused(tmp_path):
    """Exporters that write one fixed name per profile give one folder or zip per hour: two hours of one model then
    reach the importer as two files of one name, which used to pass for one file and merge silently."""
    from chatlmp.importers.build import build_case

    hour2 = tiny_files()["tiny_SSH.xml"].replace(b"<cim:EnergyConsumer.p>30<", b"<cim:EnergyConsumer.p>60<")
    (tmp_path / "h1").mkdir()
    (tmp_path / "h2").mkdir()
    for p in TINY:
        (tmp_path / "h1" / p.name).write_bytes(p.read_bytes())
    (tmp_path / "h2" / "tiny_SSH.xml").write_bytes(hour2)
    with pytest.raises(ValueError, match=r"tiny_SSH.xml \[1\] and tiny_SSH.xml \[2\] both set Terminal t_bbA"):
        read_cgmes([tmp_path / "h1", tmp_path / "h2"], "tiny")
    # the same through an upload: one zip holding a zip per hour (expanded into a folder each, names kept)
    outer = tmp_path / "hours.zip"
    with zipfile.ZipFile(outer, "w") as z:
        z.writestr("h1530.zip", _zip({p.name: p.read_bytes() for p in TINY}))
        z.writestr("h1630.zip", _zip({"tiny_SSH.xml": hour2}))
    with pytest.raises(ValueError, match=r"tiny_SSH.xml \[1\] and tiny_SSH.xml \[2\]"):
        build_case("upload-x", "hours", [outer], tmp_path / "work")


def test_a_file_given_twice_is_read_once(tmp_path):
    """One boundary set bundled with each IGM (or any file uploaded twice) is the same bytes, not a second version."""
    from chatlmp.importers.build import build_case

    ref, _ = read_cgmes(TINY, "tiny")
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    for p in TINY:
        (tmp_path / "a" / p.name).write_bytes(p.read_bytes())
    (tmp_path / "b" / "tiny_EQ.xml").write_bytes(TINY[0].read_bytes())
    case, rep = read_cgmes([tmp_path / "a", tmp_path / "b"], "tiny")
    np.testing.assert_array_equal(case.branch, ref.branch)
    assert "tiny_EQ.xml: the same bytes as tiny_EQ.xml, read once" in rep.notes
    # a copy saved with Windows line endings is the same file, not a second version of the profile
    (tmp_path / "c").mkdir()
    (tmp_path / "c" / "tiny_EQ.xml").write_bytes(TINY[0].read_bytes().replace(b"\n", b"\r\n"))
    case, rep = read_cgmes([tmp_path / "a", tmp_path / "c"], "tiny")
    np.testing.assert_array_equal(case.branch, ref.branch)
    assert "tiny_EQ.xml: the same as tiny_EQ.xml but for its line endings, read once" in rep.notes
    # MicroGrid BE and NL zipped each with its own copy of the boundary set import as BE + NL + BD do
    be, nl, bd = (MODELS / n for n in ("cgmes3-microgrid-be", "cgmes3-microgrid-nl", "cgmes3-microgrid-bd"))
    _paths(be.name, nl.name, bd.name)
    zips = []
    for name, dirs in (("be.zip", (be, bd)), ("nl.zip", (nl, bd))):
        zips.append(tmp_path / name)
        zips[-1].write_bytes(_zip({p.name: p.read_bytes() for d in dirs for p in sorted(d.glob("*.xml"))}))
    case, rep = build_case("upload-x", "be-nl", zips, tmp_path / "work")
    merged, _ = read_cgmes([be, nl, bd], "be-nl")
    assert (case.nb, case.nl, case.ng) == (merged.nb, merged.nl, merged.ng) == (16, 22, 16)
    assert case.bus[:, PD].sum() == pytest.approx(987.0)
    assert any("the same bytes as" in n for n in rep.notes)


def _zip(files: dict[str, bytes]) -> bytes:
    import io

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


# ---- the same rows in every process -------------------------------------------------------------------------------
# Equipment of several classes from one group (SynchronousMachine with ExternalNetworkInjection and
# EquivalentInjection; ACLineSegment with SeriesCompensator; several load classes on one bus) used to come out in
# the order of a set, which depends on the hash seed: N-1 pool workers re-import an upload and applied the parent's
# outage and dispatch row indices to differently ordered rows.
MIXED_EQ = """
  <cim:ExternalNetworkInjection rdf:ID="_eniB"><cim:IdentifiedObject.name>Beta grid</cim:IdentifiedObject.name>
    <cim:Equipment.EquipmentContainer rdf:resource="#_vlB110"/></cim:ExternalNetworkInjection>
  <cim:Terminal rdf:ID="_t_eniB"><cim:ACDCTerminal.sequenceNumber>1</cim:ACDCTerminal.sequenceNumber>
    <cim:Terminal.ConductingEquipment rdf:resource="#_eniB"/><cim:Terminal.ConnectivityNode rdf:resource="#_cnB1"/>
  </cim:Terminal>
  <cim:EquivalentInjection rdf:ID="_eiA"><cim:IdentifiedObject.name>Alpha equivalent</cim:IdentifiedObject.name>
    <cim:Equipment.EquipmentContainer rdf:resource="#_vlA110"/></cim:EquivalentInjection>
  <cim:Terminal rdf:ID="_t_eiA"><cim:ACDCTerminal.sequenceNumber>1</cim:ACDCTerminal.sequenceNumber>
    <cim:Terminal.ConductingEquipment rdf:resource="#_eiA"/><cim:Terminal.ConnectivityNode rdf:resource="#_cnA1"/>
  </cim:Terminal>
  <cim:SeriesCompensator rdf:ID="_scAB"><cim:IdentifiedObject.name>Alpha-Beta series</cim:IdentifiedObject.name>
    <cim:SeriesCompensator.r>0.5</cim:SeriesCompensator.r><cim:SeriesCompensator.x>10</cim:SeriesCompensator.x>
  </cim:SeriesCompensator>
  <cim:Terminal rdf:ID="_t_scA"><cim:ACDCTerminal.sequenceNumber>1</cim:ACDCTerminal.sequenceNumber>
    <cim:Terminal.ConductingEquipment rdf:resource="#_scAB"/><cim:Terminal.ConnectivityNode rdf:resource="#_cnA1"/>
  </cim:Terminal>
  <cim:Terminal rdf:ID="_t_scB"><cim:ACDCTerminal.sequenceNumber>2</cim:ACDCTerminal.sequenceNumber>
    <cim:Terminal.ConductingEquipment rdf:resource="#_scAB"/><cim:Terminal.ConnectivityNode rdf:resource="#_cnB1"/>
  </cim:Terminal>
  <cim:StationSupply rdf:ID="_ssA"><cim:IdentifiedObject.name>Alpha station supply</cim:IdentifiedObject.name>
    <cim:EnergyConsumer.pfixed>0.1</cim:EnergyConsumer.pfixed></cim:StationSupply>
  <cim:Terminal rdf:ID="_t_ssA"><cim:ACDCTerminal.sequenceNumber>1</cim:ACDCTerminal.sequenceNumber>
    <cim:Terminal.ConductingEquipment rdf:resource="#_ssA"/><cim:Terminal.ConnectivityNode rdf:resource="#_cnA1"/>
  </cim:Terminal>
</rdf:RDF>"""

ROWS = """
import hashlib, sys
from chatlmp.importers.cgmes import read_cgmes
case, _ = read_cgmes(sys.argv[1:], "rows")
h = hashlib.sha256()
for a in (case.bus, case.gen, case.branch):
    h.update(a.tobytes())
cim = case.meta["cim"]
h.update(repr((cim["bus_mrid"], cim["branch_mrid"], cim["gen_mrid"], case.bus_names, case.area_names)).encode())
print(h.hexdigest())
"""


def _rows_by_seed(paths, seeds) -> dict[str, list[int]]:
    """Import in one fresh process per PYTHONHASHSEED: digest of every row and row id -> the seeds that gave it."""
    procs = {s: subprocess.Popen([sys.executable, "-c", ROWS, *map(str, paths)], stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True, env={**os.environ, "PYTHONHASHSEED": str(s)})
             for s in seeds}
    out: dict[str, list[int]] = {}
    for s, p in procs.items():
        stdout, stderr = p.communicate(timeout=600)
        assert p.returncode == 0, stderr
        out.setdefault(stdout.strip(), []).append(s)
    return out


def test_rows_are_the_same_in_every_process(tmp_path):
    files = tiny_files(**{"tiny_EQ.xml": ("</rdf:RDF>", MIXED_EQ)})
    for name, data in files.items():
        (tmp_path / name).write_bytes(data)
    case, _ = read_cgmes(sorted(tmp_path.iterdir()), "mixed")
    # rows go class by class in the importer's fixed order, then in file order
    assert case.meta["cim"]["gen_mrid"] == ["sm", "eniB", "eiA"]
    assert case.meta["cim"]["branch_mrid"] == ["lineAB", "scAB", "tr"]
    digests = _rows_by_seed(sorted(tmp_path.iterdir()), range(8))
    assert len(digests) == 1, digests


@pytest.mark.parametrize("names", [["cgmes3-smallgrid"], ["microgrid-bc-BE", "microgrid-bc-NL", "microgrid-bd"]],
                         ids=["cgmes3-smallgrid", "microgrid-be-nl"])
def test_conformity_model_rows_are_the_same_in_every_process(names):
    digests = _rows_by_seed(_paths(*names), range(6))
    assert len(digests) == 1, digests


# ---- ENTSO-E conformity models -----------------------------------------------------------------------------------
def _paths(*names: str) -> list[Path]:
    paths = [MODELS / n for n in names]
    missing = [p for p in paths if not p.exists()]
    if missing:
        pytest.skip(f"CGMES test model not downloaded: {missing[0]}")
    return paths


def _sv_deviation(case, res) -> tuple[float, float]:
    vm = np.array([np.nan if v is None else v for v in case.meta["cim"]["sv_vm"]])
    va = np.array([np.nan if v is None else v for v in case.meta["cim"]["sv_va"]])
    m = ~np.isnan(vm) & (res.vm > 0)
    return float(np.max(np.abs(res.vm - vm)[m])), float(np.max(np.abs(res.va - va)[m]))


# name, files, buses, branches, generators, load MW, Q limits, max |dV| p.u., max |dangle| deg.
# The models are solved with their SV tap steps and shunt sections (state="sv"): the SSH steps are the operator's
# hypothesis before the exporter's tap controls acted (MicroGrid BE: PST at 10 in SSH, 16 in SV), and Chat LMP
# does not simulate tap control. Q limits follow what each exporter did: the CGMES 2.4.15 MicroGrid NL SV has
# NL-G2/G3 absorbing 27 MVAr below their minQ = 0 (limits not enforced there), while the CGMES 3.0 MicroGrid BE SV
# holds its SVC at the 10 MVAr its ratings allow (limits enforced).
SV_CASES = [
    ("microgrid-be", ["microgrid-bc-BE", "microgrid-bd"], 12, 13, 7, 401.0, False, 2e-4, 0.006),
    ("microgrid-nl", ["microgrid-bc-NL", "microgrid-bd"], 9, 8, 8, 586.0, False, 2e-4, 0.02),
    ("microgrid-be-nl", ["microgrid-bc-BE", "microgrid-bc-NL", "microgrid-bd"], 16, 21, 15, 987.0, False, 2e-4, 0.02),
    ("minigrid", ["minigrid-t1"], 13, 17, 5, 9.0, False, 2e-4, 0.002),
    ("smallgrid", ["smallgrid"], 118, 186, 22, 4032.0, False, 3e-4, 0.01),
    ("cgmes3-microgrid-be", ["cgmes3-microgrid-be", "cgmes3-microgrid-bd"], 13, 14, 8, 401.0, True, 2e-4, 0.006),
    ("cgmes3-microgrid-nl", ["cgmes3-microgrid-nl", "cgmes3-microgrid-bd"], 8, 8, 8, 586.0, True, 2e-4, 0.006),
    ("cgmes3-minigrid", ["cgmes3-minigrid"], 15, 19, 7, 9.0, True, 1e-5, 1e-4),
    ("cgmes3-pst-linear-1", ["cgmes3-pst-Type1"], 2, 2, 1, 400.0, True, 1e-5, 1e-4),
    ("cgmes3-pst-linear-2", ["cgmes3-pst-Type2"], 2, 2, 1, 400.0, True, 1e-5, 1e-4),
    ("cgmes3-pst-table-3", ["cgmes3-pst-Type3"], 2, 2, 1, 400.0, True, 1e-5, 1e-4),
    ("cgmes3-powerflow", ["cgmes3-powerflow"], 2, 2, 1, 332.0, True, 1e-5, 1e-4),
]


@pytest.mark.parametrize("name,files,nb,nl,ng,load,qlim,dv_max,da_max", SV_CASES, ids=[c[0] for c in SV_CASES])
def test_conformity_model_matches_its_sv_solution(name, files, nb, nl, ng, load, qlim, dv_max, da_max):
    case, rep = read_cgmes(_paths(*files), name, state="sv")
    assert (case.nb, case.nl, case.ng) == (nb, nl, ng)
    assert case.bus[:, PD].sum() == pytest.approx(load)
    res = ac_power_flow(case, topology(case), opts=ACOptions(enforce_q_limits=qlim))
    assert res.converged
    dv, da = _sv_deviation(case, res)
    assert dv < dv_max and da < da_max, (dv, da)


def test_cgmes3_smallgrid_sv_ignores_in_service_flags():
    """CGMES 3.0 SmallGrid: five 33 kV lines have SSH Equipment.inService = false (and SvStatus false), yet the SV
    solution carries 0.8 MW on each. Honouring the flags (as Chat LMP does) leaves a 0.5 deg difference; with
    the flags removed from the SSH the import reproduces the SV solution exactly."""
    paths = _paths("cgmes3-smallgrid")
    case, _ = read_cgmes(paths, "small3", state="sv")
    assert (case.nb, case.nl, case.ng) == (125, 199, 27)
    res = ac_power_flow(case, topology(case))
    dv, da = _sv_deviation(case, res)
    assert res.converged and 0.1 < da < 0.6 and dv < 1e-3, (dv, da)
    from chatlmp.importers.cgmes import _collect

    files = {k: v.replace(b"<cim:Equipment.inService>false<", b"<cim:Equipment.inService>true<")
             for k, v in _collect(paths)}
    case, _ = read_cgmes(files, "small3", state="sv")
    res = ac_power_flow(case, topology(case))
    dv, da = _sv_deviation(case, res)
    assert res.converged and dv < 1e-5 and da < 1e-4, (dv, da)


def test_merged_igms_replace_the_boundary_injections_at_paired_x_nodes():
    """Merged BE+NL: at each X-node both sides' tie lines meet, so their boundary EquivalentInjections (each the
    other side's equivalent) are out of service. They used to stay in: raising one NL injection by 20 MW put a
    20 MW phantom injection on the X-node and moved the slack and the tie flows."""
    from chatlmp.importers.cgmes import _collect

    paths = _paths("microgrid-bc-BE", "microgrid-bc-NL", "microgrid-bd")
    files = dict(_collect(paths))
    base, rep = read_cgmes(files, "be-nl", state="sv")
    ei = [k for k, f in enumerate(base.gen_fuel) if f == "equivalent"]
    assert len(ei) == 10 and not base.gen[ei, GEN_STATUS].any()
    assert any(n.startswith("10 EquivalentInjection(s) at X-nodes") for n in rep.notes)
    nl = next(k for k in files if "BC_NL_SSH" in k)
    i = files[nl].index(b"_83bea592-913e-4473-8d17-969968ff83a2")
    j, e = files[nl].index(b"<cim:EquivalentInjection.p>", i), files[nl].index(b"</cim:EquivalentInjection.p>", i)
    files[nl] = files[nl][:j] + b"<cim:EquivalentInjection.p>66.816625" + files[nl][e:]
    moved, _ = read_cgmes(files, "be-nl", state="sv")
    a, b = (ac_power_flow(c, topology(c), opts=ACOptions(enforce_q_limits=False)) for c in (base, moved))
    assert a.converged and b.converged
    np.testing.assert_allclose(b.pg, a.pg, atol=1e-6)
    np.testing.assert_allclose(b.sf, a.sf, atol=1e-6)
    # one model alone keeps its boundary injections: they stand for the neighbour it does not have
    be, _ = read_cgmes(_paths("microgrid-bc-BE", "microgrid-bd"), "be")
    assert be.gen[[k for k, f in enumerate(be.gen_fuel) if f == "equivalent"], GEN_STATUS].all()


def test_microgrid_ssh_state_warns_about_tap_controls():
    _, rep = read_cgmes(_paths("microgrid-bc-BE", "microgrid-bd"), "be")
    taps = [w for w in rep.warnings if w["message"].startswith("SSH tap step differs")]
    assert taps and taps[0]["count"] == 2 and "BE-TR2_1: 10 vs 16" in taps[0]["examples"]
    assert rep.counts["PhaseTapChangerAsymmetrical"] == 1 and rep.counts["EquivalentInjection"] == 5


def test_minigrid_three_winding_and_missing_boundary():
    case, rep = read_cgmes(_paths("minigrid-t1"), "mini", state="sv")
    assert rep.counts["transformer:3-winding"] == 2 and sum(n.endswith(" star") for n in case.bus_names) == 2
    # the zip has no boundary set: the two lines to X-nodes and their equivalent injections are reported, not lost
    skipped = {(s["record"], s["count"]) for s in rep.skipped}
    assert ("ACLineSegment", 2) in skipped and ("EquivalentInjection", 2) in skipped


def test_microgrid_t4_node_breaker_with_and_without_tp():
    """Type 4 MicroGrid (node-breaker, SVC, series compensator, non-linear shunt). Its SV is not a solution of its
    SSH (the boundary injections' SvPowerFlow differs from SSH p, e.g. XZE_ST24 86.8 vs 106.1 MW), so it is checked
    for structure, not compared with SV."""
    paths = _paths("microgrid-t4", "microgrid-bd")
    tp, _ = read_cgmes(paths, "t4")
    from chatlmp.importers.cgmes import _collect

    files = {k: v for k, v in _collect(paths) if "_TP_" not in k}
    cn, rep = read_cgmes(files, "t4")
    assert any("no TP profile" in n for n in rep.notes)
    assert (cn.nb, cn.nl, cn.ng) == (tp.nb, tp.nl, tp.ng) == (13, 14, 8)
    np.testing.assert_allclose(np.sort(cn.branch[:, BR_X]), np.sort(tp.branch[:, BR_X]))
    for c in (tp, cn):
        assert ac_power_flow(c, topology(c)).converged


@pytest.mark.parametrize("files,version,ng", [
    (["fullgrid-v2/CGMES_v2.4.15_FullGridTestConfiguration_BB_BE_v1.zip",
      "fullgrid-v2/CGMES_v2.4.15_FullGridTestConfiguration_BD_v1.zip"], "CGMES 2.4.15", 15),
    (["fullgrid-v2/CGMES_v2.4.15_FullGridTestConfiguration_NB_BE_v3.zip",
      "fullgrid-v2/CGMES_v2.4.15_FullGridTestConfiguration_BD_v1.zip"], "CGMES 2.4.15", 15),
    (["fullgrid-v3"], "CGMES 3.0", 18),
], ids=["fullgrid-bb", "fullgrid-nb", "fullgrid-cgmes3"])
def test_fullgrid_class_coverage(files, version, ng):
    """FullGrid exercises every class with placeholder values (a 0.99 S non-linear shunt is 50 GVAr at 225 kV), so
    its SV is not reproducible by a physical solve: import and class handling only."""
    case, rep = read_cgmes(_paths(*files), "full")
    assert rep.version == version
    assert (case.nb, case.nl, case.ng) == (22, 26, ng)
    assert rep.counts["transformer:3-winding"] == 1 and rep.counts["converter:VsConverter"] == 2
    hvdc = next(w for w in rep.warnings if w["key"] == "hvdc")
    assert hvdc["count"] == 4
    assert any(s["record"] == "DCLineSegment" for s in rep.skipped)
    assert {"svc", "external", "equivalent"} <= set(case.gen_fuel)
    if version == "CGMES 3.0":
        assert rep.counts["gen:PowerElectronicsConnection"] == 3


def test_cgmes3_realgrid_imports():
    """CGMES 3.0 RealGrid: its SSH dispatch (51.7 GW from in-service machines) does not cover its 53.5 GW load,
    while the SV has the machines at 54.7 GW: the 3 GW gap lands on one slack bus and the AC solve diverges, so this
    checks the import only."""
    case, rep = read_cgmes(_paths("cgmes3-realgrid"), "real3")
    assert rep.version == "CGMES 3.0"
    assert (case.nb, case.nl, case.ng) == (6250, 9070, 1350)
    assert rep.counts["PhaseTapChangerTabular"] == 9


def test_realgrid():
    """RealGrid (6,250 buses). Three SVCs have controlEnabled = false and q = 0 in SSH, yet the SV solution has
    them absorbing 158 / 109 / 80 MVAr: with SSH taken literally the voltages differ by up to 0.03 p.u. around
    them. Given the SV reactive output, the rest of the model reproduces SV to 0.008 p.u. / 0.1 deg."""
    case, rep = read_cgmes(_paths("realgrid"), "real", state="sv")
    assert (case.nb, case.nl, case.ng) == (6250, 9070, 1350)
    assert rep.counts["ACLineSegment"] == 7561 and rep.counts["PowerTransformer"] == 1509
    sv_q = {"1743567284_SVC": 158.206237, "1430012604_SVC": 108.958981, "413523709_SVC": 80.317241}
    opts = ACOptions(enforce_q_limits=False)
    res = ac_power_flow(case, topology(case), opts=opts)
    assert res.converged and _sv_deviation(case, res)[0] > 0.02
    for k, m in enumerate(case.meta["cim"]["gen_mrid"]):
        if m in sv_q:
            case.gen[k, QG] = -sv_q[m]  # SvPowerFlow uses the load sign convention
    res = ac_power_flow(case, topology(case), opts=opts)
    dv, da = _sv_deviation(case, res)
    assert res.converged and dv < 0.008 and da < 0.1, (dv, da)
