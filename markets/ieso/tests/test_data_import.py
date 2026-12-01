"""`ieso import`: reports a person downloaded are checked by name and content and copied into the files folder
atomically; a malformed one is refused with its reason; the same bytes again are `unchanged`; a different file under a
name already there takes the name and the earlier one is kept beside it, never lost. All on invented files (`synthetic`,
`fixtures/invented-reports`); nothing contacts a host."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest
import synthetic as S

import kit
from chatlmp_ieso import reports as R
from chatlmp_ieso.data import imports
from chatlmp_ieso.data.market_data import IesoData

FX = S.fixtures()
DA = "PUB_DAHourlyEnergyLMP_20261106_v1.csv"
ADEQUACY = S.xml("Adequacy3", "Adequacy Report", "2026-11-05T10:00:00",
                 ["<DeliveryDate>2026-11-06</DeliveryDate>", "<DailyForecast>", "<Hour>1</Hour>", "</DailyForecast>"])
# An invented demand file: the demand reports are accepted by name and shape only (no parser in this module).
DEMAND = "\\\\Hourly Demand Report (INVENTED test file),,,\r\nDate,Hour,Market Demand,Ontario Demand\r\n2026-01-01,1,100,90\r\n"


def put(folder, name, text):
    folder.mkdir(parents=True, exist_ok=True)
    p = folder / name
    p.write_bytes(text.encode() if isinstance(text, str) else text)
    return p


@pytest.mark.parametrize("name", sorted(FX))
def test_every_fixture_is_a_valid_download(tmp_path, name):
    v = imports.validate(put(tmp_path, name, FX[name]))
    assert v.ok, v.reason
    assert v.product in R.BY_KEY


@pytest.mark.parametrize("name,key", [
    ("PUB_GenOutputCapability_20261106.xml", "gen-output-capability"),
    ("PUB_GenOutputCapability_20261106_v3.xml", "gen-output-capability"),
    ("PUB_Demand.csv", "demand"), ("PUB_Demand_2025.csv", "demand"),
    ("PUB_DemandZonal.csv", "demand-zonal"), ("PUB_DemandZonal_2025.csv", "demand-zonal"),
    ("PUB_DemandZonal_2025__0123456789ab.csv", "demand-zonal"),
    ("PUB_DAHourlyEnergyLMP_20261106_v1.csv", "da-energy-lmp"),
    ("PUB_RealtimeEnergyLMP_2026110612_v3.csv", "rt-energy-lmp"),
    ("PUB_Nonsense_20261106.csv", None), ("PUB_Demand_20261106.csv", None), ("PUB_Demand.xml", None),
    ("../PUB_Demand.csv", None), ("PUB_DAHourlyEnergyLMP_2026110612.csv", None),
])
def test_the_identifier_knows_the_public_reports_and_nothing_else(name, key):
    spec = R.identify(name)
    assert (spec.key if spec else None) == key


def test_partial_and_unparsed_reports_are_accepted_and_say_so(tmp_path):
    v = imports.validate(put(tmp_path, "PUB_RealtimeEnergyLMP_2026110612_v3.csv",
                             FX["PUB_RealtimeEnergyLMP_2026110612_v3.csv"]))
    assert v.ok and v.reason == "partial version"
    v = imports.validate(put(tmp_path, "PUB_Adequacy3_20261106_v4.xml", "<x/>"))
    assert not v.ok and v.product == "adequacy" and "IESO <Document>" in v.reason
    v = imports.validate(put(tmp_path, "PUB_Adequacy3_20261106_v4.xml", ADEQUACY))
    assert v.ok and v.product == "adequacy" and "no adapter" in v.reason and "shape" in v.reason
    v = imports.validate(put(tmp_path, "PUB_Demand_2026.csv", DEMAND))
    assert v.ok and v.product == "demand" and "shape" in v.reason
    v = imports.validate(put(tmp_path, "PUB_DemandZonal.csv", "<html><body>Service unavailable</body></html>"))
    assert not v.ok and "not a CSV" in v.reason
    v = imports.validate(put(tmp_path, "PUB_DemandZonal_2025.csv", b""))
    assert not v.ok and "empty" in v.reason


@pytest.mark.parametrize("name,text,reason", [
    ("DAHourlyEnergyLMP_20261106.csv", FX[DA], "not an IESO public report name"),
    ("PUB_DAHourlyEnergyLMP_20261106.txt", FX[DA], "not an IESO public report name"),
    ("PUB_DAHourlyEnergyLMP_20261106.csv", FX[DA].replace("Pricing Location", "Location"), "header"),
    ("PUB_DAHourlyEnergyLMP_20261106.csv", FX[DA][: len(FX[DA]) // 2], "cells|line end|missing"),
    ("PUB_DAHourlyEnergyLMP_20261107.csv", FX[DA], "its name says"),
    ("PUB_DATotals_20261106.xml", FX["PUB_DATotals_20261106.xml"][:-40], "not well-formed"),
    ("PUB_DATotals_20261106.xml", FX["PUB_DAVirtualTransactions_20261106.xml"], "docID"),
    ("PUB_DAHourlyEnergyLMP_20261107_v1.csv",
     FX[DA].replace(FX[DA].splitlines()[0], "CREATED AT 2026/13/45 99:99:99 FOR 2026/99/99", 1), "real date"),
])
def test_malformed_downloads_are_refused(tmp_path, name, text, reason):
    v = imports.validate(put(tmp_path, name, text))
    assert not v.ok and re.search(reason, v.reason), v.reason


def test_import_copies_refuses_and_reports_unchanged(tmp_path):
    src, root = tmp_path / "downloads", tmp_path / "files"
    put(src, DA, FX[DA])
    put(src, "PUB_Adequacy3_20261106_v4.xml", ADEQUACY)
    put(src, "PUB_Demand_2026.csv", DEMAND)
    put(src, "notes.txt", "not a report")
    put(src, "PUB_DATotals_20261106.xml", FX["PUB_DATotals_20261106.xml"][:-40])
    (src / "sub").mkdir()
    put(src / "sub", "PUB_DATotals_20261106.xml", FX["PUB_DATotals_20261106.xml"])  # subfolders are not read
    rows = imports.import_paths([src], root)
    by = {r["file"]: r for r in rows}
    assert {k: v["status"] for k, v in by.items()} == {
        DA: "imported", "PUB_Adequacy3_20261106_v4.xml": "imported", "PUB_Demand_2026.csv": "imported",
        "notes.txt": "refused", "PUB_DATotals_20261106.xml": "refused"}, rows
    assert (root / "DAHourlyEnergyLMP" / DA).read_bytes() == FX[DA].encode()
    assert (root / "Demand" / "PUB_Demand_2026.csv").is_file()
    assert "parsed strictly" in by[DA]["reason"] and "shape only" in by["PUB_Adequacy3_20261106_v4.xml"]["reason"]
    assert not [p for p in root.rglob("*") if p.name.startswith(".")]  # no temporary file left behind
    again = imports.import_paths([src / DA], root)
    assert again[0]["status"] == "unchanged"
    assert IesoData(root).price_days("da_lmp")  # the readers read the folder as imported


def test_a_different_file_under_a_known_name_takes_the_name_and_the_earlier_is_kept(tmp_path):
    root = tmp_path / "files"
    first = put(tmp_path / "a", DA, FX[DA])
    lines = FX[DA].splitlines(keepends=True)
    cells = lines[2].split(",")
    lines[2] = ",".join([cells[0], cells[1], f"{float(cells[2]) + 1:.2f}", f"{float(cells[3]) + 1:.2f}", cells[4]])
    second = put(tmp_path / "b", DA, "".join(lines))
    assert imports.import_paths([first], root)[0]["status"] == "imported"
    target = root / "DAHourlyEnergyLMP" / DA
    t = target.stat().st_mtime
    os.utime(target, (t - 60, t - 60))
    row = imports.import_paths([second], root)[0]
    assert row["status"] == "imported" and "which is kept as" in row["reason"], row
    assert target.read_bytes() == "".join(lines).encode()  # the last import takes the name
    names = sorted(p.name for p in (root / "DAHourlyEnergyLMP").iterdir())
    assert len(names) == 2 and re.fullmatch(r"PUB_DAHourlyEnergyLMP_20261106_v1__[0-9a-f]{12}\.csv", names[1]), names
    assert (root / "DAHourlyEnergyLMP" / names[1]).read_bytes() == FX[DA].encode()  # the earlier bytes are never lost
    assert imports.import_paths([second], root)[0]["status"] == "unchanged"
    frame = IesoData(root).prices(date(2026, 11, 6), "da_lmp")
    row = frame[(frame["location"] == cells[1]) & (frame["interval_end"] == frame["interval_end"].min())]
    assert float(row["LMP"].iloc[0]) == pytest.approx(float(cells[2]) + 1)


INVENTED = Path(__file__).resolve().parent / "fixtures" / "invented-reports"


@pytest.mark.parametrize("name", ["PUB_GenOutputCapability_20260308.xml", "PUB_Demand.csv", "PUB_Demand_2025.csv",
                                  "PUB_DemandZonal.csv"])
def test_the_generator_and_demand_reports_are_imported(tmp_path, name):
    row = imports.import_paths([INVENTED / name], tmp_path / "files")[0]
    assert row["status"] == "imported", row


def test_the_provider_reads_generators_from_your_imported_files(tmp_path):
    d = IesoData(tmp_path / "files")
    assert d.generators(date(2026, 3, 8)) is None  # nothing imported yet
    out = d.import_files([INVENTED / "PUB_GenOutputCapability_20260308.xml"])
    assert out["counts"]["imported"] == 1 and Path(out["files_folder"]) == d.files_dir()
    report = d.generators(date(2026, 3, 8))
    assert report is not None and len(report.units) > 0 and len(report.hourly) > 0
    assert d.generators(date(2026, 3, 9)) is None


def test_the_provider_reads_an_hours_demand_from_your_imported_files(tmp_path):
    d = IesoData(tmp_path / "files")
    with pytest.raises(LookupError, match="chatlmp ieso import"):
        d.demand(date(2026, 3, 7), 1)
    d.import_files([INVENTED / "PUB_Demand.csv", INVENTED / "PUB_DemandZonal.csv"])
    hour = d.demand(date(2026, 3, 7), 1)
    assert hour.ontario_demand_mw == 13483 and hour.market_demand_mw == 15293  # the invented file's first row
    assert hour.zones is not None and hour.zones["Toronto"] == 4454


def test_the_reference_row_is_found_by_its_suffix_not_by_a_name(tmp_path):
    """A user's file names its reference station; the package names none: the row ending in `.REFERENCE:LMP` is the
    reference whatever it is called (an invented `ZEBRA-115.REFERENCE:LMP` here), and the prices derive from it."""
    from chatlmp_ieso.data import market_data as MD, prices as P

    other = "ZEBRA-115.REFERENCE:LMP"
    root = tmp_path / "files"
    put(root, DA, FX[DA].replace(S.REFERENCE, other))
    d = IesoData(root)
    assert MD.reference_location(date(2026, 11, 6), d) == other
    assert P.reference_label(FX[DA]) == S.REFERENCE == P.REFERENCE_PLACEHOLDER
    frame = d.prices(date(2026, 11, 6), "da_lmp")
    ref = frame[frame["location"] == other]
    assert len(ref) == 24 and (frame["Reference Price"].notna()).all()
    assert MD.market_on(date(2026, 11, 6), d).location(other).area == "ONT"


def test_the_identifier_agrees_with_the_generator_and_load_readers():
    """`reports.identify` and the readers' own patterns (`fleet.FILE_NAME`, `load.DEMAND_NAME`, `load.ZONAL_NAME`) accept
    the same names, so a file `ieso import` copies in is one those readers find."""
    from chatlmp_ieso import fleet, load

    names = ["PUB_GenOutputCapability_20260308.xml", "PUB_GenOutputCapability_20260308_v2.xml", "PUB_Demand.csv",
             "PUB_Demand_2025.csv", "PUB_DemandZonal.csv", "PUB_DemandZonal_2025.csv", "PUB_Demand_20260101.csv",
             "PUB_GenOutputCapability_2026.xml", "PUB_DemandZonal.xml"]
    for n in names:
        theirs = bool(fleet.FILE_NAME.match(n) or load.DEMAND_NAME.match(n) or load.ZONAL_NAME.match(n))
        spec = R.identify(n)
        ours = spec is not None and spec.key in ("gen-output-capability", "demand", "demand-zonal")
        assert ours == theirs, n


@pytest.mark.parametrize("bad", ["", "\x00", "~no-such-user-here/x", "/dev/null", "/no/such/folder/PUB_Demand.csv",
                                 "../" * 40, "x" * 5000])
def test_bad_paths_are_refused_cleanly_and_nothing_is_written(tmp_path, bad):
    root = tmp_path / "files"
    rows = imports.import_paths([bad], root)
    assert all(r["status"] == "refused" and r["reason"] for r in rows), rows
    assert not root.exists()


def test_the_op_copies_files_through_the_real_cli(tmp_path):
    put(tmp_path / "dl", DA, FX[DA])
    put(tmp_path / "dl", "PUB_Nonsense_20261106.csv", "x")
    files = tmp_path / "files"
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", "ieso", "import", "--files", str(tmp_path / "dl")],
                       capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=300,
                       env=kit.env(files, CHATLMP_AGENT_DATA=str(tmp_path / "agent"), CHATLMP_DATA=str(tmp_path / "d")))
    assert p.returncode == 0, p.stderr
    out = json.loads(p.stdout.strip().splitlines()[-1])
    assert out["counts"] == {"imported": 1, "unchanged": 0, "refused": 1}, out
    assert out["files_folder"] == str(files) and out["attribution"] == R.ATTRIBUTION
    assert (files / "DAHourlyEnergyLMP" / DA).is_file()


def test_the_folder_defaults_under_the_data_folder(monkeypatch, tmp_path):
    from chatlmp import config

    monkeypatch.delenv(R.FILES_ENV, raising=False)
    root = imports.files_root()
    assert root.relative_to(config.DATA).parts == ("ieso", "files")  # never under <data>/markets/
    monkeypatch.setenv(R.FILES_ENV, str(tmp_path))
    assert imports.files_root() == tmp_path


def test_the_cli_takes_repeatable_files_and_refuses_none(tmp_path):
    put(tmp_path / "a", DA, FX[DA])
    put(tmp_path / "b", "PUB_DATotals_20261106.xml", FX["PUB_DATotals_20261106.xml"])
    env = kit.env(tmp_path / "files", CHATLMP_AGENT_DATA=str(tmp_path / "agent"), CHATLMP_DATA=str(tmp_path / "d"))
    run = lambda *argv: subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", "ieso", "import", *argv],  # noqa: E731
                                       capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=300, env=env)
    p = run("--files", str(tmp_path / "a" / DA), "--files", str(tmp_path / "b"))
    assert p.returncode == 0, p.stdout[-1500:] + p.stderr[-1500:]
    assert json.loads(p.stdout.strip().splitlines()[-1])["counts"]["imported"] == 2
    p = run()
    assert p.returncode == 2 and "--files" in p.stdout + p.stderr, p.stdout[-1500:]


def test_a_fetch_replacing_the_asset_folder_leaves_files_results_and_registry(monkeypatch, tmp_path):
    """`chatlmp markets fetch ieso` replaces `<data>/markets/ieso/` whole: nothing this package keeps by default lives
    there, so files, back-cast results and the node registry survive a replacement."""
    import shutil

    from chatlmp import config

    from chatlmp_ieso.data import market_data as MD

    data = tmp_path / "data"
    monkeypatch.setattr(config, "DATA", data)
    monkeypatch.delenv(R.FILES_ENV, raising=False)
    monkeypatch.delenv(MD.NODES_ENV, raising=False)
    d = IesoData()
    d.import_files([put(tmp_path / "dl", DA, FX[DA])])
    MD.nodes_default().mkdir(parents=True)
    (MD.nodes_default() / "nodes.csv").write_text("node,station\nALPHA,ALPHA\n")  # an invented registry
    d.results_root().mkdir(parents=True)
    (d.results_root() / "hours.json").write_text("{}")
    asset = data / "markets" / "ieso"
    (asset / "cases" / "dc").mkdir(parents=True)
    (asset / "asset.json").write_text(json.dumps({"name": "ieso", "release": "old"}))
    shutil.rmtree(asset)  # the fetch's replacement, as it unpacks a new asset in place
    (asset / "cases").mkdir(parents=True)
    (asset / "asset.json").write_text(json.dumps({"name": "ieso", "release": "new"}))
    for kept in (d.files_dir(), d.results_root(), MD.nodes_default()):
        assert asset not in kept.parents and kept.is_dir(), kept
    assert IesoData().price_days("da_lmp") and IesoData().nodes_dir() == MD.nodes_default()
    assert (d.results_root() / "hours.json").is_file()
