"""A CIM/CGMES file's numbers must be finite in every row the importer builds, not only in branch rows: an infinite
load, an infinite or NaN unit limit or a NaN shunt reached the case and every solve on it. Such a file is refused,
naming the element and the field, as a model whose numbers do not read (`importers/cgmes.py`)."""
import numpy as np
import pytest

from test_import_cgmes import tiny_files

from chatlmp.importers.cgmes import read_cgmes


@pytest.mark.parametrize("profile, old, new, field", [
    ("tiny_SSH.xml", "<cim:EnergyConsumer.p>30<", "<cim:EnergyConsumer.p>1e999<", "PD"),
    ("tiny_SSH.xml", "<cim:RotatingMachine.p>-50<", "<cim:RotatingMachine.p>-1e999<", "PG"),
    ("tiny_EQ.xml", "<cim:GeneratingUnit.minOperatingP>0<", "<cim:GeneratingUnit.minOperatingP>-1e999<", "PMIN"),
    ("tiny_EQ.xml", "<cim:RotatingMachine.ratedS>120<", "<cim:RotatingMachine.ratedS>nan<", "MBASE"),
    ("tiny_EQ.xml", "<cim:LinearShuntCompensator.bPerSection>8.2644628e-4<",
     "<cim:LinearShuntCompensator.bPerSection>nan<", "BS"),
], ids=["load", "unit-p", "pmin", "rated-s", "shunt"])
def test_a_number_that_is_not_finite_never_reaches_the_case(profile, old, new, field):
    """Either the importer already reads the value as a default (a load: 0 with a warning; a unit's minimum: the rule
    for a missing one), or the file is refused naming the element and the field; a non-finite number in a built row never
    gets through. Earlier, the unit's p, its rated S and the shunt's susceptance did."""
    files = tiny_files(**{profile: (old, new)})
    try:
        case, _ = read_cgmes(files)
    except ValueError as e:
        assert "not finite" in str(e) and field in str(e), e
        return
    for a in (case.bus, case.gen, case.branch):
        assert np.isfinite(a).all(), field


def test_the_tiny_set_itself_still_reads():
    case, _ = read_cgmes(tiny_files())
    assert case.nb > 0 and case.ng > 0
