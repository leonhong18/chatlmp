"""Flowgate and binding-constraint files, on synthetic files: a `Voltage` cell may name each winding (`765/345`), the
daily real-time binding-constraint file is read under its portal name, `RTBM-DAILY-BC-YYYYMMDD.csv`, and a real-time
row relaxed at its VRL carries the state `BREACHED`."""
from __future__ import annotations

import csv
import io
from datetime import date
from pathlib import Path

import pytest

from chatlmp_spp import data
from chatlmp_spp import files as F
from chatlmp_spp.backcast.data import SppData
from chatlmp_spp.data import FormatError, names

FX = Path(__file__).resolve().parent / "fixtures" / "spp"
DAILY = "RTBM-DAILY-BC-20261107.csv"


def flowgates_with(voltage: str, name: str = "Flowgates.csv") -> str:
    """The synthetic flowgate file with the first row's `Voltage` cell replaced."""
    rows = list(csv.reader(io.StringIO((FX / name).read_text(), newline="")))
    rows[1][rows[0].index("Voltage")] = voltage
    buf = io.StringIO()
    csv.writer(buf, quoting=csv.QUOTE_ALL, lineterminator="\r\n").writerows(rows)
    return buf.getvalue()


@pytest.mark.parametrize("name,product", [("Flowgates.csv", "spp.flowgates"), ("Temp_Flowgate.csv", "spp.temp-flowgates")])
@pytest.mark.parametrize("cell,kv,voltages", [("765/345", 765.0, (765.0, 345.0)), ("345/138", 345.0, (345.0, 138.0)),
                                              ("345/230/13.8", 345.0, (345.0, 230.0, 13.8)), ("345", 345.0, (345.0,)),
                                              (" 765 / 345 ", 765.0, (765.0, 345.0)), ("", None, ())])
def test_a_voltage_cell_may_name_each_winding(name, product, cell, kv, voltages):
    rec = data.parse(flowgates_with(cell, name), product, name=name).records[0]
    assert rec.kv == kv and rec.voltages == voltages


@pytest.mark.parametrize("cell", ["765/", "/345", "765//345", "765/abc", "765/nan", "765/inf"])
def test_a_damaged_voltage_cell_is_still_refused(cell):
    with pytest.raises(FormatError):
        data.parse(flowgates_with(cell), "spp.flowgates", name="Flowgates.csv")


def test_the_daily_binding_constraint_file_has_its_portal_name():
    f = names.identify(DAILY)
    assert (f.product, f.day, f.kind, f.version) == ("spp.rtbm-bc", date(2026, 11, 7), "day", "final")
    assert [f.key for f in F.matching(DAILY)] == ["spp.rtbm-bc"]
    assert "spp.rtbm-bc" not in F.UNVERIFIED


def test_a_name_the_portal_does_not_use_is_not_accepted():
    with pytest.raises(ValueError):
        names.identify("RTBM-BC-DAILY-20261107.csv")
    assert not F.matching("RTBM-BC-DAILY-20261107.csv")


def test_the_interval_and_latest_files_keep_their_own_names():
    assert names.identify("RTBM-BC-202611072210.csv").kind == "interval"
    assert names.identify("RTBM-BC-latestInterval.csv").kind == "latest"


def test_the_files_folder_finds_the_daily_file_by_its_portal_name(tmp_path):
    (tmp_path / DAILY).write_bytes((FX / DAILY).read_bytes())
    assert SppData(tmp_path).files().at("spp.rtbm-bc", date(2026, 11, 7)) == tmp_path / DAILY


def test_a_breached_constraint_is_a_bound_one_and_an_activated_one_is_not(tmp_path):
    """Real-time rows carry `BREACHED` when a constraint is relaxed at its VRL: exactly the rows a VRL count is about."""
    rows = list(csv.reader(io.StringIO((FX / DAILY).read_text(), newline="")))
    state, price = rows[0].index("State"), rows[0].index("Shadow Price")
    rows[1][state], rows[1][price] = "BREACHED", "-1500.0000"
    buf = io.StringIO()
    csv.writer(buf, lineterminator="\r\n").writerows(rows)
    (tmp_path / DAILY).write_text(buf.getvalue())
    cons = SppData(tmp_path).constraints(date(2026, 11, 7), "rtbm_lmp_by_location").frame
    assert len(cons) == 3, cons  # two BINDING and one BREACHED; the ACTIVATED row stays out
    assert cons.iloc[0]["shadow_price"] == -1500.0 and bool(cons.iloc[0]["penalty_priced"])
