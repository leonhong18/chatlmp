"""`spp.import` (`chatlmp spp import --files PATH`) on invented files: it copies only names the package reads into your SPP files
folder, reports each file `imported`, `unchanged` or `refused`, never overwrites other bytes, never writes outside the
folder, and fetches nothing. The files are copies of the synthetic fixtures (`tests/fixtures/spp`, marked SYNTHETIC)."""
from __future__ import annotations

import json
import shutil
from datetime import date
from pathlib import Path

import pytest

from chatlmp.agent.errors import AgentError
from chatlmp_spp import files as F
from chatlmp_spp.commands.import_files import ImportIn, run_import
from variants import FX, cli_env, op

DAY_FILE = "DA-LMP-SL-202611070100.csv"
SNAPSHOT = "Hub_Definitions.csv"


@pytest.fixture
def folder(tmp_path, monkeypatch) -> Path:
    root = tmp_path / "files"
    monkeypatch.setenv(F.FILES_ENV, str(root))
    return root


def _run(*paths) -> dict:
    return run_import(ImportIn(files=[str(p) for p in paths]), None)


def _tree(root: Path) -> list[str]:
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())


def test_a_day_file_and_a_snapshot_are_imported_then_unchanged(folder, tmp_path):
    got = _run(FX / DAY_FILE, FX / SNAPSHOT)
    assert (got["imported"], got["unchanged"], got["refused"]) == (2, 0, 0)
    assert {(r["product"], r["day"], r["to"]) for r in got["files"]} == {
        ("spp.da-lmp-sl", "2026-11-07", f"da-lmp-by-settlement-location/{DAY_FILE}"),
        ("spp.hub-definitions", None, f"modeling-reports/{SNAPSHOT}")}
    assert (folder / "da-lmp-by-settlement-location" / DAY_FILE).read_bytes() == (FX / DAY_FILE).read_bytes()
    again = _run(FX / DAY_FILE, FX / SNAPSHOT)
    assert (again["imported"], again["unchanged"], again["refused"]) == (0, 2, 0)
    assert _tree(folder) == sorted([f"da-lmp-by-settlement-location/{DAY_FILE}", f"modeling-reports/{SNAPSHOT}"])
    assert any("Nothing was fetched" in n for n in got["notes"])


def test_other_bytes_under_a_known_name_are_kept_beside_it_never_overwritten(folder, tmp_path):
    _run(FX / DAY_FILE)
    first = (folder / "da-lmp-by-settlement-location" / DAY_FILE).read_bytes()
    changed = tmp_path / "dl" / DAY_FILE
    changed.parent.mkdir()
    changed.write_bytes(first.replace(b"\n", b"\n", 1) + b"")  # same bytes: unchanged
    assert _run(changed)["unchanged"] == 1
    changed.write_bytes(first + first.splitlines(keepends=True)[-1])  # one more row: other bytes
    got = _run(changed)
    row = got["files"][0]
    assert row["status"] == "imported" and "kept beside it" in row["reason"] and "__" in row["to"]
    assert (folder / "da-lmp-by-settlement-location" / DAY_FILE).read_bytes() == first  # the first is untouched
    assert _run(changed)["files"][0]["status"] == "unchanged"  # the kept copy holds the same bytes
    assert len(_tree(folder)) == 2


@pytest.mark.parametrize("name,why", [
    ("prices.csv", "not a file name the package reads"),
    ("RTBM-LMP-SL-202611072210.csv", "the interval version"),
    ("RTBM-BC-latestInterval.csv", "the latest version"),
    ("DA-LMP-MONTHLY-SL-202611.csv", "the monthly version"),
    ("2026.zip", "not a file name the package reads"),
    ("DA-LMP-SL-202613400100.csv", "not a calendar day"),
])
def test_names_the_package_does_not_read_are_refused(folder, tmp_path, name, why):
    p = tmp_path / "dl" / name
    p.parent.mkdir()
    p.write_text("invented,content\n1,2\n")
    got = _run(p)
    assert got["refused"] == 1 and why in got["files"][0]["reason"], got["files"]
    assert not folder.exists() or _tree(folder) == []


def test_content_that_is_not_the_named_format_is_refused(folder, tmp_path):
    """A file under a portal name whose content is not that product's format (binary junk, another product's header, a
    damaged archive) is refused at import, so no other op later trips on it; a file lacking only `BAA`, as older files
    do, is taken."""
    dl = tmp_path / "dl"
    dl.mkdir()
    (dl / "DA-LMP-SL-202611080100.csv").write_bytes(bytes(range(256)) * 8)
    (dl / "DA-LMP-SL-202611090100.csv").write_text("Interval,GMTIntervalEnd,Constraint Name,Shadow Price\n1,2,3,4\n")
    (dl / "DA-BC-202611080100.csv").write_bytes((FX / DAY_FILE).read_bytes())  # a price file under a constraint name
    got = _run(*sorted(dl.iterdir()))
    assert (got["imported"], got["refused"]) == (0, 3), got["files"]
    why = {Path(r["file"]).name: r["reason"] for r in got["files"]}
    assert "not text" in why["DA-LMP-SL-202611080100.csv"]
    assert "no spp.da-lmp-sl header" in why["DA-LMP-SL-202611090100.csv"]
    assert "no spp.da-bc header" in why["DA-BC-202611080100.csv"]
    assert not folder.exists() or _tree(folder) == []
    text = (FX / DAY_FILE).read_text().splitlines()
    head = text[0].split(",")
    col = head.index("BAA")
    older = tmp_path / "older" / "DA-LMP-SL-202603010100.csv"
    older.parent.mkdir()
    older.write_text("\n".join(",".join(c for i, c in enumerate(line.split(",")) if i != col) for line in text) + "\n")
    assert _run(older)["imported"] == 1


def test_a_result_names_the_terms_of_the_products_on_file_only(folder):
    """With one price file on file, prices name its terms code alone (not the bus file's, nor the constraint files'),
    and constraints name none; `data`, what the guide lists, names every product's."""
    from chatlmp_spp.backcast.data import SppData

    _run(FX / DAY_FILE)
    d = SppData()
    assert d.terms("prices", ["da_lmp_by_location"]) == (F.terms_code("spp.da-lmp-sl"),)
    assert d.terms("constraints", ["da_lmp_by_location"]) == ()
    assert len(d.terms("data")) > 4


def test_rows_that_are_not_the_format_under_a_valid_header_are_refused(folder, tmp_path):
    """The whole file is read with the product's own adapter at import, as the ops read it: text below a valid header
    is refused here with the reader's reason, never filed for `spp areas` or `markets decompose` to fail on later."""
    head = (FX / DAY_FILE).read_text().splitlines()[0]
    junk = tmp_path / "dl" / "DA-LMP-SL-202611100100.csv"
    junk.parent.mkdir()
    junk.write_text(head + "\n" + ",".join(["also not"] * len(head.split(","))) + "\n")
    got = _run(junk)
    row = got["files"][0]
    assert row["status"] == "refused" and "does not read as spp.da-lmp-sl" in row["reason"], row
    assert "Download it again" in row["reason"]
    assert not folder.exists() or _tree(folder) == []


def test_bad_paths_are_refused_cleanly(folder, tmp_path):
    empty = tmp_path / DAY_FILE
    empty.write_bytes(b"")
    got = _run(tmp_path / "missing.csv", "", "bad\x00path", empty)
    assert got["refused"] == 4 and got["imported"] == 0
    reasons = [r["reason"] for r in got["files"]]
    assert "no such file" in reasons[0] and "not a usable path" in reasons[1] and "not a usable path" in reasons[2]
    assert "empty file" in reasons[3]
    assert _tree(folder) == []


def test_a_folder_gives_every_file_under_it_hidden_names_skipped(folder, tmp_path):
    dl = tmp_path / "dl"
    (dl / "sub").mkdir(parents=True)
    shutil.copy(FX / DAY_FILE, dl / DAY_FILE)
    shutil.copy(FX / "DA-BC-202611070100.csv", dl / "sub" / "DA-BC-202611070100.csv")
    (dl / ".DS_Store").write_text("x")
    (dl / ".hidden").mkdir()
    shutil.copy(FX / SNAPSHOT, dl / ".hidden" / SNAPSHOT)
    (dl / "notes.txt").write_text("mine")
    got = _run(dl)
    assert (got["imported"], got["refused"]) == (2, 1)
    assert [r["file"] for r in got["files"] if r["status"] == "refused"] == [str(dl / "notes.txt")]
    assert _tree(folder) == ["da-binding-constraints/DA-BC-202611070100.csv",
                             f"da-lmp-by-settlement-location/{DAY_FILE}"]


def test_a_files_folder_that_cannot_be_made_is_refused(tmp_path, monkeypatch):
    blocker = tmp_path / "a-file"
    blocker.write_text("x")
    monkeypatch.setenv(F.FILES_ENV, str(blocker))
    with pytest.raises(AgentError) as e:
        _run(FX / DAY_FILE)
    assert e.value.code == "unavailable" and F.FILES_ENV in e.value.fix


def test_the_market_data_hook_imports_into_its_own_folder(tmp_path, monkeypatch):
    """`SppData.import_files` and `files_dir`: the hook the op calls (and a shared `markets import` would), its own logic."""
    from chatlmp_spp.backcast.data import SppData

    monkeypatch.setenv(F.FILES_ENV, str(tmp_path / "elsewhere"))
    d = SppData(tmp_path / "mine")
    assert d.files_dir() == tmp_path / "mine" and SppData().files_dir() == tmp_path / "elsewhere"
    got = d.import_files([str(FX / DAY_FILE), str(tmp_path / "missing.csv")])
    assert (got["imported"], got["refused"], got["folder"]) == (1, 1, str(tmp_path / "mine"))
    assert d.files().days("spp.da-lmp-sl") == [date(2026, 11, 7)]  # read at once, not after the listing's lifetime
    assert not (tmp_path / "elsewhere").exists()


def test_the_default_folder_is_under_the_data_root(monkeypatch):
    from chatlmp import config

    monkeypatch.delenv(F.FILES_ENV, raising=False)
    assert F.folder() == Path(config.DATA) / "spp" / "files"
    assert F.folder({F.FILES_ENV: "  "}) == Path(config.DATA) / "spp" / "files"


def test_a_release_fetch_replacing_the_asset_folder_leaves_your_data_in_place(tmp_path, monkeypatch):
    """`chatlmp markets fetch spp` replaces `<data>/markets/spp/` whole: the package keeps nothing of its own there, so
    your files, the back-cast's results, a copied node registry and curated decisions survive it."""
    from chatlmp import config

    from chatlmp_spp.backcast.data import SppData

    data = tmp_path / "data"
    monkeypatch.setattr(config, "DATA", data)
    monkeypatch.delenv(F.FILES_ENV, raising=False)
    monkeypatch.delenv("CHATLMP_MARKETS_CURATION", raising=False)
    d = SppData()
    assert d.import_files([str(FX / DAY_FILE)])["imported"] == 1
    kept = [d.files_dir(), d.results_root(), F.nodes_folder(), F.curation_dir()]
    for p in kept[1:]:
        p.mkdir(parents=True, exist_ok=True)
        (p / "INVENTED").write_text("x")
    asset = data / "markets" / "spp"
    assert all(asset not in p.parents and p != asset for p in kept), kept
    asset.mkdir(parents=True)
    (asset / "asset.json").write_text("{}")
    shutil.rmtree(asset)  # what a fetch does before it unpacks the new asset (only this invented sandbox folder)
    asset.mkdir(parents=True)
    assert (d.files_dir() / "da-lmp-by-settlement-location" / DAY_FILE).is_file()
    assert all((p / "INVENTED").is_file() for p in kept[1:])


def test_the_cli_imports_and_the_ops_read_the_files(tmp_path):
    """End to end: `chatlmp spp import --files` on downloads, then `chatlmp spp areas` reads the imported day."""
    dl = tmp_path / "dl"
    dl.mkdir()
    for name in (DAY_FILE, "DA-LMP-B-202611070100.csv", "SYNTHETIC"):
        shutil.copy(FX / name, dl / name)
    root = tmp_path / "files"
    env = cli_env(root, tmp_path)
    got = op(env, "spp", "import", "--files", str(dl / DAY_FILE), "--files", str(dl / "DA-LMP-B-202611070100.csv"))
    assert (got["imported"], got["refused"]) == (2, 0) and got["folder"] == str(root)
    refused = op(env, "spp", "import", code=2)  # no --files: refused as invalid input, never an import of nothing
    assert "--files" in json.dumps(refused)
    shutil.copy(FX / "SYNTHETIC", root / "SYNTHETIC")  # the invented-data mark, as a fixture world carries it
    areas = op(env, "spp", "areas", "--day", "2026-11-07")
    assert areas.get("synthetic") and areas["day"] == "2026-11-07"
