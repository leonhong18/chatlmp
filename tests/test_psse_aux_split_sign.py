"""A .mon interface member on a node-breaker case whose open switching device moved the branch's FROM end to a split
bus (`psse_aux.resolve_monitor`): the member is found by the file's own bus numbers (`meta["psse"]["file_ends"]`),
and its sign must come from them too. It came from comparing the row's F_BUS (now the split bus) with the file's
FROM bus, so the member counted with -1, flipping its flow in the interface sum, its N-1 loading and its transfer
limit, with no warning.

The public IEEE 14 v35 node-breaker file (VeraGrid's test set, `scripts/fetch_test_models.py`): in bus 12's
substation the switch node 1 - node 2 is opened and the load moved to node 2, so node 2 (the 12-13 branch end and
the load) becomes a bus of its own."""
import re

import numpy as np
import pytest

from chatlmp.config import CASES_DIR
from chatlmp.importers.psse import read_raw
from chatlmp.importers.psse_aux import read_mon, resolve_monitor
from chatlmp.model.case import F_BUS, T_BUS

RAW = CASES_DIR / "psse-tests" / "veragrid" / "IEEE_14_v35_3_nudox_1_hvdc_substations_x_desf.raw"
MON = "INTERFACE 'I12' 100\n  BRANCH FROM BUS 12 TO BUS 13 CKT 1\nEND\nEND\n"
MON_REVERSED = "INTERFACE 'I12' 100\n  BRANCH FROM BUS 13 TO BUS 12 CKT 1\nEND\nEND\n"


def _opened(tmp_path):
    if not RAW.is_file():
        pytest.skip(f"{RAW.name} missing (scripts/fetch_test_models.py)")
    lines = RAW.read_text(errors="replace").splitlines()
    h = next(i for i, s in enumerate(lines) if "BEGIN SUBSTATION SWITCHING DEVICE DATA" in s.upper())
    k = next(i for i in range(h + 1, len(lines)) if not lines[i].lstrip().startswith("@!"))
    assert re.match(r"\s*1,\s*2,", lines[k]), lines[k]  # bus 12's substation comes first
    f = lines[k].split(",")
    f[5] = "     0"  # STATUS: open
    lines[k] = ",".join(f)
    t = next(i for i in range(k, len(lines)) if re.match(r"\s*12,\s*4,\s*'L'", lines[i]))
    lines[t] = lines[t].replace("4,", "2,", 1)  # the load on node 2 too
    p = tmp_path / "ieee14_nb_open.raw"
    p.write_text("\n".join(lines) + "\n")
    return p


@pytest.mark.parametrize("mon, sign", [(MON, 1.0), (MON_REVERSED, -1.0)], ids=["as-listed", "reversed"])
def test_a_member_moved_to_a_split_bus_keeps_the_files_sign(tmp_path, mon, sign):
    for raw, split in ((RAW, False), (_opened(tmp_path), True)):
        case, rep = read_raw(raw, case_id="t")
        spec, mrep = read_mon(mon)
        res = resolve_monitor(case, spec, report=mrep)
        (itf,) = res.interfaces
        (row,) = itf["branches"]
        ends = (int(case.branch[row, F_BUS]), int(case.branch[row, T_BUS]))
        assert (ends[0] != 12) == split, ends  # opened: the row's FROM end is the split bus
        assert np.asarray(itf["weights"]).tolist() == [sign], (raw.name, ends, itf)
