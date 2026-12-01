"""Files read as they were imported: a repeated tie row counted once, a re-dropped day file read in place of the first, a
cut download refused. Each test reproduces one such case through this package's own surface, on copies of the synthetic
real-shape fixtures (`tests/fixtures/spp`)."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

from chatlmp.agent.errors import AgentError
from chatlmp_spp import data as D
from chatlmp_spp.backcast.data import SppData, checked
from variants import FX, cli_env


def _ties_archive(tmp_path: Path, extra_rows) -> Path:
    root = tmp_path / "ties"
    root.mkdir(parents=True)
    lines = (FX / "DA-DC-TIEFLOW-20261107.csv").read_text().splitlines(keepends=True)
    (root / "DA-DC-TIEFLOW-20261107.csv").write_text("".join(lines + extra_rows(lines)))
    return root


def _dc_ties(root: Path, tmp_path: Path) -> dict:
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", "spp", "dc-ties", "--day", "2026-11-07", "--tie", "STEGALL"],
                       env=cli_env(root, tmp_path), capture_output=True, text=True, timeout=180, stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stdout[:1500] + p.stderr[-1500:]
    return json.loads(p.stdout)


def test_a_repeated_dc_tie_row_does_not_double_the_flow(tmp_path):
    """`_tie_row` summed every row per interval, so one repeated STEGALL row doubled that hour's net flow (above
    the tie's rating), with only a generic duplicate note. A row repeated exactly counts once; a repeat that posts other
    MW leaves its interval out with the reason."""
    def stegall_max(lines):
        rows = [x for x in lines[1:] if x.startswith("STEGALL,")]
        return max(rows, key=lambda x: abs(float(x.split(",")[2])))

    clean = _dc_ties(_ties_archive(tmp_path / "a", lambda lines: []), tmp_path / "a")
    want = clean["flows"][0]["net_ew_mw"]
    same = _dc_ties(_ties_archive(tmp_path / "b", lambda lines: [stegall_max(lines)]), tmp_path / "b")
    assert same["flows"][0]["net_ew_mw"] == want and same["flows"][0]["intervals"] == clean["flows"][0]["intervals"]

    def conflicting(lines):
        c = stegall_max(lines).split(",")
        c[2] = f"{float(c[2]) / 2:.3f}"
        return [",".join(c)]
    other = _dc_ties(_ties_archive(tmp_path / "c", conflicting), tmp_path / "c")
    assert other["flows"][0]["intervals"] == clean["flows"][0]["intervals"] - 1
    assert abs(other["flows"][0]["net_ew_mw"]["max"]) <= abs(want["max"]) + 1e-9
    assert any("STEGALL" in n and "different MW" in n for n in other["notes"]), other["notes"]

    def other_price(lines):  # the same MW at another shadow price: which one is in force is not known
        c = stegall_max(lines).split(",")
        c[3] = "-99.0000"
        return [",".join(c)]
    priced = _dc_ties(_ties_archive(tmp_path / "d", other_price), tmp_path / "d")
    assert priced["flows"][0]["intervals"] == clean["flows"][0]["intervals"] - 1, priced["notes"]


def test_a_redropped_day_file_is_read_in_place_of_the_first(tmp_path, monkeypatch):
    """`spp import` keeps a changed re-drop of a day file beside the first as `<name>__<sha12>.csv`; `identify` reads
    the suffixed name as the day file and `SppData` reads the newest, so a repricing downloaded under the day file's name
    is read. Here the day file is imported twice, the second with every LMP and MEC $5 higher."""
    from chatlmp_spp.commands.import_files import ImportIn, run_import

    monkeypatch.setenv("CHATLMP_SPP_FILES", str(tmp_path / "archive"))
    sl = tmp_path / "downloads"
    sl.mkdir()
    name = "DA-LMP-SL-202611070100.csv"
    shutil.copy(FX / name, sl / name)
    got = run_import(ImportIn(files=[str(sl / name)]), None)
    assert [(r["status"], Path(r["to"]).name) for r in got["files"]] == [("imported", name)]
    first = SppData(str(tmp_path / "archive")).prices(date(2026, 11, 7)).frame
    lines = (FX / name).read_text().splitlines(keepends=True)
    head = lines[0].strip().split(",")
    i, j = head.index("LMP"), head.index("MEC")
    out = [lines[0]]
    for x in lines[1:]:
        c = x.rstrip("\r\n").split(",")
        c[i], c[j] = f"{float(c[i]) + 5:.4f}", f"{float(c[j]) + 5:.4f}"
        out.append(",".join(c) + x[len(x.rstrip("\r\n")):])
    (sl / name).write_text("".join(out))
    again = run_import(ImportIn(files=[str(sl)]), None)
    assert [r["status"] for r in again["files"]] == ["imported"] and "kept beside it" in again["files"][0]["reason"]
    filed = sorted(p.name for p in (tmp_path / "archive").rglob("DA-LMP-SL-*.csv"))
    assert len(filed) == 2 and any("__" in n for n in filed), filed  # the second version sits beside the first
    second = SppData(str(tmp_path / "archive")).prices(date(2026, 11, 7)).frame
    assert (second["LMP"] - first["LMP"]).round(4).eq(5.0).all()


@pytest.mark.parametrize("cut", [0, 1])
def test_a_download_cut_inside_its_last_cell_is_refused(tmp_path, cut):
    """A portal file ends with a line break; a download cut inside its last cell kept the cell count and was read
    with no issue (the last cell short or empty). It is refused now, by name, at the reader and through `SppData`. `cut`
    is how many bytes of the last cell are lost besides the line break (its last cell is `0`, so 1 leaves it empty)."""
    name = "DA-MC-202611070100.csv"
    text = (FX / name).read_bytes()
    assert text.endswith(b"\n")
    body = text.rstrip(b"\r\n")
    (tmp_path / name).write_bytes(body[:len(body) - cut])
    with pytest.raises(D.FormatError, match="does not end with a line break"):
        D.read(tmp_path / name)
    with pytest.raises(AgentError, match=name):
        checked(tmp_path / name, "spp.da-market-clearing", date(2026, 11, 7))
    (tmp_path / name).write_bytes(text)
    assert D.read(tmp_path / name).records  # the whole file reads
