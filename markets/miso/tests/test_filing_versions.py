"""Second versions of a filed report, through the import (`chatlmp_miso.data.inbox.import_files`) and the archive
reader (`MisoData`): a re-drop of an older copy is kept as it is and never displaces the correction filed after it, the
newest filing is the one in force, and a suffixed second copy parses under the name MISO gave it."""
from __future__ import annotations

import datetime as dt

from conftest import SYNTHETIC, invented_archive

from chatlmp_miso import data
from chatlmp_miso.backcast.data import MisoData
from chatlmp_miso.data.inbox import import_files

LMP = "20260308_da_exante_lmp.csv"
DAY = dt.date(2026, 3, 8)


def _drop(folder, name: str, body: bytes):
    folder.mkdir(exist_ok=True)
    (folder / name).write_bytes(body)
    return folder / name


def _corrected(body: bytes) -> bytes:
    """The same report with one HE 1 LMP corrected by a cent (and its MCC, so the identity still holds)."""
    lines = body.decode().split("\n")
    for i, l in enumerate(lines):
        if l.startswith("SYN.ALPHA,Gennode,LMP,"):
            c = l.split(",")
            c[3] = f"{float(c[3]) + 0.01:.2f}"
            lines[i] = ",".join(c)
        elif l.startswith("SYN.ALPHA,Gennode,MCC,"):
            c = l.split(",")
            c[3] = f"{float(c[3]) + 0.01:.2f}"
            lines[i] = ",".join(c)
    return "\n".join(lines).encode()


def test_a_re_dropped_older_copy_never_displaces_the_correction(tmp_path):
    """The newest modification time is in force, so refiling the first download after its correction would displace
    the correction. The import keeps bytes it already holds (nothing is written), and the reader keeps the newest."""
    saved, root = tmp_path / "downloads", invented_archive(tmp_path / "archive")  # its files are invented
    first = (SYNTHETIC / LMP).read_bytes()
    second = _corrected(first)
    assert second != first
    assert [r.status for r in import_files([_drop(saved, LMP, first)], root)] == ["filed"]
    rows = import_files([_drop(saved, LMP, second)], root)
    assert [r.status for r in rows] == ["versioned"], rows
    rows = import_files([_drop(saved, LMP, first)], root)  # the older download, dropped again
    assert [r.status for r in rows] == ["kept"], rows
    d = MisoData(root=root)
    read = d.prices(DAY)
    assert any("filed 2 times" in x and "newest filing" in x for x in read.issues), read.issues
    alpha = read.frame[(read.frame["location"] == "SYN.ALPHA")].sort_values("interval_end").iloc[0]
    want = next(r for r in data.parse(second, LMP).records if r.node == "SYN.ALPHA")
    assert alpha["LMP"] == want.lmp


def test_the_second_copy_of_a_one_name_yearly_file_parses(tmp_path):
    """The import files a second `2026_da_bc_HIST.csv` as `2026_da_bc_HIST__<sha12>.csv`; it parses under the name
    MISO gave it."""
    name = "2026_da_bc_HIST.csv"
    body = (SYNTHETIC / name).read_bytes()
    filed = tmp_path / "2026_da_bc_HIST__0123456789ab.csv"
    filed.write_bytes(body)
    assert len(data.parse(filed).records) == len(data.parse(SYNTHETIC / name).records)
    # through the import: the refreshed file (one shadow price changed) is filed beside the first, suffixed, and parses
    saved, root = tmp_path / "downloads", invented_archive(tmp_path / "archive")  # its files are invented
    import_files([_drop(saved, name, body)], root)
    refreshed = body.replace(b",-12.0,", b",-12.75,", 1)
    assert refreshed != body
    rows = import_files([_drop(saved, name, refreshed)], root)
    assert [r.status for r in rows] == ["versioned"], rows
    second = root / rows[0].path
    assert second.name != name and second.name.startswith("2026_da_bc_HIST__")
    got = data.parse(second)
    assert got.info.product == "da_bc_hist" and any(r.shadow_price == -12.75 for r in got.records)
