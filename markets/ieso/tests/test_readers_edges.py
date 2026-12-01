"""File readers on shapes no adapter may read as data, and the reader's choice among copies and versions, all offline on
invented files (`synthetic`, `synthetic_backcast`). Importing is `test_data_import.py`."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import kit
import synthetic as S
import synthetic_backcast as W
from chatlmp_ieso.data import constraints as C
from chatlmp_ieso.data import imports, prices as P, system as SY
from chatlmp_ieso.data.files import ParseError
from chatlmp_ieso.data.market_data import IesoData

FX = S.fixtures()
DA = "PUB_DAHourlyEnergyLMP_20261106_v1.csv"
D0 = W.DAYS[0]


def put(folder: Path, name: str, text) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    p = folder / name
    p.write_bytes(text.encode() if isinstance(text, str) else text)
    return p


def markets(root: Path | None, tmp: Path, *args: str) -> tuple[int, dict]:
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", "markets", *args], capture_output=True, text=True,
                       stdin=subprocess.DEVNULL, timeout=300,
                       env=kit.env(root, CHATLMP_AGENT_DATA=str(tmp / "agent"), CHATLMP_DATA=str(tmp / "data")))
    return p.returncode, json.loads(p.stdout.strip().splitlines()[-1])


@pytest.mark.parametrize("text,why", [
    (b"", "empty"),
    (b"<html><body>Service unavailable</body></html>", "HTML"),
    (S.xml("Adequacy3", "Adequacy Report", "2026-11-05T10:00:00", [])[:-30], "XML"),
    (S.xml("Adequacy3", "Adequacy Report", "2026-11-05T10:00:00", []), "body is empty"),
    (S.xml("Adequacy3", "Adequacy Report", "2026-11-05T10:00:00", ["<DeliveryDate>2026-11-06</DeliveryDate>"]),
     "nothing but its date"),
    (FX["PUB_DATotals_20261106.xml"].replace("PUB_DATotals", "x"), "docID"),
])
def test_a_junk_download_of_a_report_without_an_adapter_is_refused(tmp_path, text, why):
    name = "PUB_Adequacy3_20261106_v4.xml"
    rows = imports.import_paths([put(tmp_path / "dl", name, text)], tmp_path / "files")
    assert rows[0]["status"] == "refused" and why.lower() in rows[0]["reason"].lower(), rows


def test_the_newest_copy_of_a_name_is_read_not_its_older_bytes(tmp_path):
    root = tmp_path / "files"
    W.write(root)
    name = f"PUB_DAHourlyEnergyLMP_{D0:%Y%m%d}_v1.csv"
    old = (root / name).read_text(encoding="utf-8")
    lines = old.splitlines(keepends=True)
    cells = lines[2].split(",")
    lines[2] = ",".join([cells[0], cells[1], f"{float(cells[2]) + 1:.2f}", f"{float(cells[3]) + 1:.2f}", cells[4]])
    newer = root / f"PUB_DAHourlyEnergyLMP_{D0:%Y%m%d}_v1__abcdef012345.csv"
    newer.write_text("".join(lines), encoding="utf-8")
    t = (root / name).stat().st_mtime
    os.utime(newer, (t + 60, t + 60))
    frame = IesoData(root).prices(D0, "da_lmp")
    row = frame[(frame["location"] == cells[1]) & (frame["interval_end"] == frame["interval_end"].min())]
    assert float(row["LMP"].iloc[0]) == pytest.approx(float(cells[2]) + 1)


def test_a_second_run_of_a_da_shadow_price_is_refused_not_summed(tmp_path):
    root = tmp_path / "files"
    W.write(root)
    p = root / f"PUB_DAConstrShadowPrices_{D0:%Y%m%d}_v1.xml"
    t = p.read_text(encoding="utf-8")
    i = t.index("<HourlyPrice>")
    j = t.index("</HourlyPrice>") + len("</HourlyPrice>")
    p.write_text(t[:j] + t[i:j].replace("<RunNo>1</RunNo>", "<RunNo>2</RunNo>") + t[j:], encoding="utf-8")
    with pytest.raises(ParseError, match="RunNo"):
        C.shadow_prices(p)
    code, out = markets(root, tmp_path, "constraints", "--market", "ieso", "--day", D0.isoformat())
    assert code == 4 and "RunNo" in out["error"]["message"], out


def test_a_reissued_real_time_hour_is_read_from_its_highest_version_only(tmp_path):
    """v3 holds hour 3 with both constraints; v25 re-issues hour 3 with only the first. The second must not survive
    from the older version."""
    w = W.World()
    v3 = W.rt_shadow(w, D0, 3, f"{D0}T12:00:00")
    second = W.CONSTRAINTS[1]
    i = v3.index(f"<ConstraintName>{second}</ConstraintName>")
    start, end = v3.rindex("<HourlyPrice>", 0, i), v3.index("</HourlyPrice>", i) + len("</HourlyPrice>")
    v25 = v3[:start] + v3[end:]
    a = put(tmp_path, f"PUB_RealtimeConstrShadowPrices_{D0:%Y%m%d}_v3.xml", v3)
    b = put(tmp_path, f"PUB_RealtimeConstrShadowPrices_{D0:%Y%m%d}_v25.xml", v25)
    merged = C.merge_versions([C.shadow_prices(a), C.shadow_prices(b)])
    keys = {r.constraint.key for r in merged}
    assert keys == {W.KEYS[0]} and len(merged) == 12


def test_a_renamed_shadow_price_element_is_refused_not_nothing_binding(tmp_path):
    t = W.da_shadow(W.World(), D0, f"{D0}T08:00:00").replace("HourlyPrice>", "HourlyPrices>")
    p = put(tmp_path, f"PUB_DAConstrShadowPrices_{D0:%Y%m%d}_v1.xml", t)
    with pytest.raises(ParseError, match="no <HourlyPrice>"):
        C.shadow_prices(p)
    t = FX["PUB_DASecurityConstraints2_20261106.xml"].replace("HourlyConstraint>", "HourlyConstraints>")
    with pytest.raises(ParseError, match="no <HourlyConstraint>"):
        C.security_constraints(put(tmp_path, "PUB_DASecurityConstraints2_20261106.xml", t))


def test_an_empty_totals_body_is_refused_in_the_adapter_and_on_import(tmp_path):
    t = S.xml("DATotals", "Day-Ahead Totals Report", "2026-11-05T13:32:00", ["<DeliveryDate>2026-11-06</DeliveryDate>"])
    p = put(tmp_path, "PUB_DATotals_20261106.xml", t)
    with pytest.raises(ParseError, match="no hourly section"):
        SY.totals(p)
    v = imports.validate(p)
    assert not v.ok and "no hourly section" in v.reason


def test_a_repeated_intertie_location_is_refused(tmp_path):
    t = FX["PUB_DAHourlyIntertieLMP_20261106.xml"]
    i = t.index("<IntertieLMPrice>")
    j = t.index("</IntertieLMPrice>") + len("</IntertieLMPrice>")
    p = put(tmp_path, "PUB_DAHourlyIntertieLMP_20261106.xml", t[:j] + t[i:j] + t[j:])
    with pytest.raises(ParseError, match="repeated"):
        P.intertie_lmp(p)


def test_a_limits_snapshot_dated_years_from_its_name_is_refused(tmp_path):
    t = FX["PUB_TxLimitsAllInService0to34Days_20261106.xml"].replace("<DateRangeStart>2026-", "<DateRangeStart>2023-")
    with pytest.raises(ParseError, match="misfiled or stale"):
        SY.interface_limits(put(tmp_path, "PUB_TxLimitsAllInService0to34Days_20261106.xml", t))
    SY.interface_limits(put(tmp_path / "ok", "PUB_TxLimitsAllInService0to34Days_20261107.xml",
                            FX["PUB_TxLimitsAllInService0to34Days_20261106.xml"]))  # a day apart


def test_params_before_the_renewed_market_answers_unavailable_with_its_start(tmp_path):
    code, out = markets(None, tmp_path, "params", "--market", "ieso", "--at", "2024-06-01", "--limit", "3")
    assert code == 4 and out["error"]["code"] == "unavailable", out
    assert "2025-05-01" in out["error"]["message"] + json.dumps(out["error"].get("details", {})), out
    assert "report it" not in out["error"].get("fix", "")
