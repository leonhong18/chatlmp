"""`caiso.import` and `caiso.files` on invented OASIS files (`tests/fixtures/oasis`, zipped at run time): what is taken,
what is refused and why, that nothing is overwritten, that the readers see what was imported, and that the results carry
the California ISO credit. Nothing contacts a host."""
from __future__ import annotations

import json
import re
import subprocess
import sys
import zipfile

import hardening_support as H
from chatlmp_caiso import files as F
from chatlmp_caiso import importer
from chatlmp_caiso.backcast.provider import CaisoData
from chatlmp_caiso.commands import notes as N
from oasis_fixtures import build

DAM = "20261101_20261101_DAM_LMP_GRP_N_N_v12_csv"
NOMOGRAM = "PRC_NOMOGRAM"


def _given(box, *fragments):
    out = box / "downloads"
    out.mkdir(parents=True, exist_ok=True)
    return [build(f, out) for f in fragments]


def _by_name(outcomes):
    return {o.name: o for o in outcomes}


def test_import_copies_known_files_and_the_readers_see_them():
    box = H.fresh("import-basic")
    root = box / "files"
    dam, nom = _given(box, DAM, NOMOGRAM)
    folder, got, hidden = importer.run([str(dam), str(nom)], root)
    assert folder == root and hidden == 0
    by = _by_name(got)
    assert by[dam.name].status == "imported" and by[dam.name].stored == f"dam-lmp-grp/2026-11-01/{dam.name}"
    assert by[nom.name].status == "imported" and by[nom.name].product == "dam-nomogram"
    d = CaisoData(root)
    assert [x.isoformat() for x in d.days("dam-lmp-grp")] == ["2026-11-01"]
    assert d.files("dam-lmp-grp", d.days("dam-lmp-grp")[0])[0].read_bytes() == dam.read_bytes()


def test_the_same_bytes_again_are_unchanged_and_other_bytes_are_refused():
    box = H.fresh("import-again")
    root = box / "files"
    (dam,) = _given(box, DAM)
    importer.run([str(dam)], root)
    assert [o.status for o in importer.run([str(dam)], root)[1]] == ["unchanged"]
    other = box / "edited" / dam.name
    other.parent.mkdir()
    build(DAM, other.parent, transform=lambda name, text: text.replace("\n", "\r\n", 1))
    (o,) = importer.run([str(other)], root)[1]
    assert o.status == "refused" and "already in the folder" in o.reason and "remove it first" in o.reason
    stored = root / "dam-lmp-grp" / "2026-11-01" / dam.name
    assert stored.read_bytes() == dam.read_bytes()  # never overwritten
    assert not [p for p in stored.parent.iterdir() if p.name.startswith(".import-")]  # no temporary file left


def _junk(name: str, text: str) -> str:
    """A member with its header kept and every row's data item one no reader knows."""
    lines = text.splitlines()
    return "\n".join([lines[0], *(re.sub(r",LMP_[A-Z_]*PRC,", ",g,", x) for x in lines[1:])]) + "\n"


def test_rows_no_reader_reads_under_a_valid_header_are_refused_and_a_good_copy_replaces_a_bad_one():
    """The whole file is read with its report's own adapter at import, as the ops read it: a file with OASIS's header
    and no row that reads is refused here, not filed for `markets decompose` to fail on later. A copy that reads then
    replaces one under the same name that does not (a file filed before this check, or put there by hand), and says
    so; one that reads is never replaced."""
    box = H.fresh("import-junk")
    root = box / "files"
    bad = box / "bad"
    bad.mkdir(parents=True)
    junk = build(DAM, bad, transform=_junk)
    (o,) = importer.run([str(junk)], root)[1]
    assert o.status == "refused" and "no row of it reads as dam-lmp-grp" in o.reason and "unknown_item" in o.reason, o
    assert "download the report again" in o.reason
    assert not any(p.is_file() for p in root.rglob("*"))
    stored = root / "dam-lmp-grp" / "2026-11-01" / junk.name  # a bad copy already in the folder
    stored.parent.mkdir(parents=True)
    stored.write_bytes(junk.read_bytes())
    (good,) = _given(box, DAM)
    (o,) = importer.run([str(good)], root)[1]
    assert o.status == "imported" and "replaced the copy" in o.reason and "could not read" in o.reason, o
    assert stored.read_bytes() == good.read_bytes()
    assert not [p for p in stored.parent.iterdir() if p.name.startswith(".import-")]


def test_what_is_refused_and_why():
    box = H.fresh("import-refused")
    root = box / "files"
    given = box / "downloads"
    given.mkdir()
    unknown = given / "prices.zip"
    unknown.write_bytes(b"PK")
    week = given / "20261101_20261107_PRC_NOMOGRAM_DAM_20261108_01_00_00_v1.zip"
    build(NOMOGRAM, given, name=week.name)
    not_zip = given / "20261101_20261101_PRC_NOMOGRAM_DAM_20261102_01_00_00_v1.zip"
    not_zip.write_bytes(b"not a zip at all")
    error = given / "20261001_20261001_PRC_AS_DAM_20261101_10_00_05_v1.zip"
    with zipfile.ZipFile(error, "w") as z:
        z.writestr("INVALID_REQUEST.xml", "<m:ERR_CODE>1001</m:ERR_CODE><m:ERR_DESC>Invalid</m:ERR_DESC>")
    wrong = given / "20261001_20261001_PRC_AS_DAM_20261101_10_00_06_v1.zip"
    with zipfile.ZipFile(wrong, "w") as z:
        z.writestr("x.csv", "A,B,C\n1,2,3\n")
    by = _by_name(importer.run([str(given), str(box / "nowhere.zip"), ""], root)[1])
    assert "not the name of an OASIS download" in by["prices.zip"].reason
    assert "one operating day per file" in by[week.name].reason
    assert "not a readable zip" in by[not_zip.name].reason
    assert "OASIS error file" in by[error.name].reason
    assert "does not start with" in by[wrong.name].reason
    assert by["nowhere.zip"].reason == "no such file or folder"
    assert by[""].reason == "an empty or malformed path"
    assert {o.status for o in by.values()} == {"refused"}
    assert not any(p.is_file() for p in root.rglob("*"))  # nothing written


def test_a_folder_is_taken_whole_and_hidden_files_are_skipped():
    box = H.fresh("import-folder")
    root = box / "files"
    _given(box, DAM, NOMOGRAM, "ATL_APNODE")
    (box / "downloads" / ".DS_Store").write_bytes(b"\0")
    _, got, hidden = importer.run([str(box / "downloads")], root)
    assert sorted(o.status for o in got) == ["imported"] * 3 and hidden == 1


def test_a_link_out_of_the_folder_is_not_followed():
    box = H.fresh("import-link")
    root = box / "files"
    outside = box / "outside"
    outside.mkdir()
    root.mkdir()
    (root / "dam-lmp-grp").symlink_to(outside, target_is_directory=True)
    (dam,) = _given(box, DAM)
    (o,) = importer.run([str(dam)], root)[1]
    assert o.status == "refused" and "outside the files folder" in o.reason
    assert not list(outside.iterdir())


def test_the_providers_import_hook():
    """`CaisoData.import_files` and `files_dir`: the hook the shared layer's `markets import` is to call."""
    box = H.fresh("import-hook")
    root = box / "files"
    (dam,) = _given(box, DAM)
    d = CaisoData(root)
    assert d.files_dir() == root
    got = d.import_files([dam])
    assert (got["folder"], got["imported"], got["unchanged"], got["refused"], got["hidden"]) == (str(root), 1, 0, 0, 0)
    assert got["files"][0]["status"] == "imported" and got["files"][0]["product"] == "dam-lmp-grp"
    assert d.days("dam-lmp-grp") and d.import_files([str(dam)])["unchanged"] == 1


def _cli(env, *args):
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *args], capture_output=True, text=True, env=env,
                       stdin=subprocess.DEVNULL, timeout=240, cwd=H.ROOT)
    return p, json.loads(p.stdout.strip().splitlines()[-1]) if p.stdout.strip() else None


def test_the_ops_through_the_cli():
    box = H.fresh("import-cli")
    root = box / "files"
    _given(box, DAM, NOMOGRAM)
    env = H.environment(root, box / "results")
    p, doc = _cli(env, "caiso", "files")
    assert p.returncode == 0, p.stderr[-2000:]
    assert doc["exists"] is False and doc["products"] == [] and doc["terms"]["credit"] == F.CREDIT
    assert doc["provenance"]["credit"] == N.CREDIT and doc["provenance"]["terms"] == [N.TERMS_CODE]
    p, doc = _cli(env, "caiso", "import", "--files", str(box / "downloads"))
    assert p.returncode == 0, p.stderr[-2000:]
    assert (doc["imported"], doc["unchanged"], doc["refused"]) == (2, 0, 0) and doc["folder"] == str(root)
    assert doc["provenance"]["credit"] == N.CREDIT
    p, doc = _cli(env, "caiso", "files")
    rows = {r["product"]: r for r in doc["products"]}
    assert rows["dam-lmp-grp"]["days"] == 1 and rows["dam-nomogram"]["first"] == "2026-10-01"
    dam, nom = sorted((box / "downloads").iterdir())
    p, doc = _cli(env, "caiso", "import", "--files", str(dam), "--files", str(nom))  # --files repeats
    assert (doc["imported"], doc["unchanged"], doc["refused"]) == (0, 2, 0)
    p, doc = _cli(env, "caiso", "import")  # no --files: refused with how to name one
    assert p.returncode == 2 and "--files <path>" in json.dumps(doc), doc
