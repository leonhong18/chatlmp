"""What PJM's real files showed that the first synthetic fixtures did not, each as a synthetic file in the real file's
layout, kept as a format fact (`tests/test_real_files.py` reads the real ones when they are available). Every station,
id, name, number, title line and footnote here is invented; the dates in the workbooks' titles are the posting dates the
tables cite (`params/aggregates.csv`).
"""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "fixtures"))

import xlsx_writer  # noqa: E402

from chatlmp_pjm import data  # noqa: E402
from chatlmp_pjm.data import model_files  # noqa: E402

FTR = "long-term-ftr-auction-contingencies-modeled.csv"


def _bus_model(path: Path) -> None:
    xlsx_writer.write(path, "Sheet1", [
        ["Synthetic bus list, as of September 16, 2026"], [None],
        ["Pnode ID", "Transmission Zone", "Substation", "Voltage", "Equipment", "Type"],
        ["1000001", "AECO", "ALDERTON", "138 KV", "T1", "LOAD"],
        ["1000002", "AECO", "BIRCHVAL", "230 KV", "G1", "GEN"],
        ["1000003", "AEP", "DUNMORE", "", "", "EHV"]])


def _hubs(path: Path) -> None:
    xlsx_writer.write(path, "Hub_Definitions_09162026", [
        ["Synthetic hub list"], ["Dated September 16, 2026"], [None],
        ["Hub\nPnode ID", "Hub", "Hub Type", "Bus Pnode ID", "Station", "Voltage", "Equipment", "Factor", "Bus Type"],
        [3000001, "ALPHA HUB", "HUB", 1000001, "ALDERTON", "138 KV  ", "T1", 0.5, "LOAD"],
        # an EHV pricing point: in the hub, not in the bus model, with no voltage
        [3000001, "ALPHA HUB", "HUB", 2000001, "QUILLTON", "", "LMP", 0.5, "EHV"]])


def _aggregates(path: Path) -> None:
    head = ["Aggregate\nPnode ID", "Aggregate", "Aggregate Type", "Zone", "Bus\nPnode ID", "Station", "Voltage", "Equipment",
            "Bus Type"]
    xlsx_writer.write(path, "Aggregate_Definitions_09162026", [
        ["Synthetic aggregate list"], ["Dated September 16, 2026"], [None], head,
        [4000001, "AECO", "ZONE", "AECO", 1000001, "ALDERTON", "138 KV  ", "T1", "LOAD"],
        [4000002, "NORTH", "INTERFACE", "", 2000002, "HILVANEX", "345 KV  ", "", "EXT"],
        # interfaces the interface file does not hold
        [4000003, "MIXED", "INTERFACE", "", 2000002, "HILVANEX", "345 KV  ", "", "EXT"],
        [4000004, "TIELINE", "INTERFACE", "", 2000003, "ROVANTEX", "230 KV  ", "", "EXT"],
        # an aggregate with a bus outside the bus model
        [4000005, "FAR SIDE", "AGGREGATE", "", 2000003, "ROVANTEX", "230 KV  ", "", "EXT"]])


def _interfaces(path: Path) -> None:
    xlsx_writer.write(path, "Interface_Definitions_08232023", [
        ["Synthetic interface list"], ["Dated August 23, 2023"], [None],
        ["Aggregate\nPnode ID", "Aggregate", "Aggregate Type", "Bus\nPnode ID", "Station", "Voltage", "Bus Type", "Weight"],
        [4000003, "MIXED*", "INTERFACE"],
        [4000002, "NORTH", "INTERFACE", 2000002, "HILVANEX", "345 KV  ", "EXT", 1.0]])


def test_registry_takes_members_the_bus_model_does_not_list_and_interfaces_only_the_aggregate_file_holds(tmp_path):
    from chatlmp_markets.nodes.registry import load

    for name, write in (("lmp-bus-model.xlsx", _bus_model), ("lmp-hub-definitions.xlsx", _hubs),
                        ("lmp-aggregate-definitions.xlsx", _aggregates), ("lmp-interface-definitions.xlsx", _interfaces)):
        write(tmp_path / name)
    bus = data.parse("lmp-bus-model.xlsx", tmp_path / "lmp-bus-model.xlsx")
    defs = [data.parse(n, tmp_path / n) for n in ("lmp-hub-definitions.xlsx", "lmp-aggregate-definitions.xlsx",
                                                  "lmp-interface-definitions.xlsx")]
    rows = model_files.registry_rows(bus, *defs)
    out = tmp_path / "registry"
    model_files.write_registry(rows, out)
    reg = load(out, market="pjm")
    day = date(2026, 10, 1)
    assert reg.weights("3000001", day) == {"1000001": 0.5, "2000001": 0.5}
    ehv = reg.node("2000001", day)
    assert (ehv.kind, ehv.station, ehv.kv, ehv.area) == ("pnode", "QUILLTON", None, "PJM")
    assert "not listed in lmp-bus-model" in ehv.source
    ext = reg.node("2000002", day)
    assert (ext.kind, ext.kv, ext.area) == ("external", 345.0, None)
    by_id = {a["id"]: a for a in rows["aggregates"]}
    assert set(by_id) == {"3000001", "4000001", "4000002", "4000003", "4000004", "4000005"}
    assert by_id["4000004"]["kind"] == "interface"
    mem = [m for m in rows["memberships"] if m["aggregate"] == "4000002"]
    assert [m["weight"] for m in mem] == ["1.0"]  # the interface file's row, not the aggregate file's
    assert [n["id"] for n in rows["nodes"]].count("2000002") == 1


def test_ftr_file_without_a_final_line_break_is_clean():
    body = ("Date Posted - 20260101,\r\nContingency Description,Contingency ID\r\n"
            "ALDERTON 230 kV,20000001\r\nBIRCHVAL 500 kV,20000002").encode()
    p = data.parse(FTR, body)
    assert len(p) == 2 and p.issues == ()


def test_ftr_file_cut_inside_its_last_id_says_so():
    body = ("Date Posted - 20260101,\r\nContingency Description,Contingency ID\r\n"
            "ALDERTON 230 kV,20000001\r\nBIRCHVAL 500 kV,2000").encode()
    p = data.parse(FTR, body)
    assert len(p) == 2 and any("last row may be truncated" in i for i in p.issues)
