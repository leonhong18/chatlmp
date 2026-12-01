"""The shared filing of files a person saved (`chatlmp_markets.files`), on its own: filed by product and day, the same
bytes again kept with nothing written, other bytes versioned as `<stem>__<sha12>.<ext>`, an over-long name skipped with
the reason, a copy interrupted or raced never left half-made or replacing another, the person's files untouched and
nothing written outside the root. Every file here is invented, written at test time into the test's own temporary
folder under invented names (`inv_<product>`); no market's file is read and nothing contacts a host."""
from __future__ import annotations

import datetime as dt
import hashlib
import os
import re
from pathlib import Path

import pytest

from chatlmp_markets import files as S

ON = dt.date(2026, 11, 20)  # the import day the tests give an undated file
NAME = re.compile(r"(?:(?P<day>\d{8})_)?inv_(?P<product>[a-z]+)(?:-[a-z]+)*\.csv")


def classify(src: Path) -> S.Target | S.Skip:
    """An invented market: `[YYYYMMDD_]inv_<product>[-<words>].csv`, filed under the name's day, else `ON`."""
    if not src.is_file():
        return S.Skip("no such file")
    m = NAME.fullmatch(src.name)
    if m is None:
        return S.Skip("not an invented product name")
    day = dt.datetime.strptime(m["day"], "%Y%m%d").date() if m["day"] else ON
    return S.Target(m["product"], day, src.name, "" if m["day"] else "no day in the name")


def saved(folder: Path, files: dict[str, bytes]) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    for name, body in files.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(body)
    return folder


def tree(folder: Path, leave_out: Path | None = None) -> dict[str, tuple[bytes, int] | None]:
    """Every entry under `folder` (a file's bytes and modification time, a folder as None), `leave_out` excluded."""
    out: dict[str, tuple[bytes, int] | None] = {}
    for p in folder.rglob("*"):
        if leave_out is not None and (p == leave_out or leave_out in p.parents):
            continue
        out[str(p.relative_to(folder))] = (p.read_bytes(), p.stat().st_mtime_ns) if p.is_file() else None
    return out


def filed(root: Path) -> list[str]:
    return sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file())


def name_max(folder: Path) -> int:
    try:
        return os.pathconf(folder, "PC_NAME_MAX")
    except (OSError, ValueError, AttributeError):
        pytest.skip("this file system does not say its longest file name")


def test_each_file_is_filed_under_its_product_and_day_in_walk_order(tmp_path):
    root = tmp_path / "root"
    src = saved(tmp_path / "downloads", {
        "20261106_inv_prices.csv": b"invented,1\n", "inv_list.csv": b"invented,2\n", "notes.txt": b"not filed\n",
        ".hidden_inv_prices.csv": b"hidden\n", "sub/20261107_inv_prices.csv": b"invented,3\n",
        ".cache/20261108_inv_prices.csv": b"hidden folder\n"})
    rows = S.import_files([src], root, classify)
    assert [(Path(r.file).name, r.status) for r in rows] == [
        ("20261106_inv_prices.csv", "filed"), ("inv_list.csv", "filed"), ("notes.txt", "skipped"),
        ("20261107_inv_prices.csv", "filed")], "a folder's own files, then its sub-folders'; hidden ones left out"
    by = {Path(r.file).name: r for r in rows}
    r = by["20261106_inv_prices.csv"]
    assert (r.product, r.day) == ("prices", "2026-11-06") and r.file == str(src / "20261106_inv_prices.csv")
    assert r.path == str(root / "prices" / "2026-11-06" / "20261106_inv_prices.csv")
    assert by["inv_list.csv"].day == ON.isoformat() and "no day in the name" in by["inv_list.csv"].reason
    assert by["notes.txt"].path is None and by["notes.txt"].reason == "not an invented product name"
    assert filed(root) == ["list/2026-11-20/inv_list.csv", "prices/2026-11-06/20261106_inv_prices.csv",
                           "prices/2026-11-07/20261107_inv_prices.csv"]
    assert all(set(r.to_dict()) == {"file", "product", "day", "status", "path", "reason"} for r in rows)
    assert rows[0].as_dict() == rows[0].to_dict()


def test_the_same_bytes_again_are_kept_and_nothing_is_written(tmp_path):
    root = tmp_path / "root"
    src = saved(tmp_path / "downloads", {"20261106_inv_prices.csv": b"invented,1\n"})
    S.import_files([src], root, classify)
    before = tree(root)
    again = S.import_files([src / "20261106_inv_prices.csv"], root, classify)
    assert [r.status for r in again] == ["kept"] and "already filed" in again[0].reason
    assert tree(root) == before, "a kept file is neither written nor touched"
    # a market that renews a kept copy's time (the newest filing is in force) still writes no bytes
    kept = root / "prices" / "2026-11-06" / "20261106_inv_prices.csv"
    os.utime(kept, ns=(10**18, 10**18))
    [r] = S.import_files([src / "20261106_inv_prices.csv"], root, classify, S.Filing(renew_kept=True))
    assert r.status == "kept" and kept.stat().st_mtime_ns > 10**18
    assert filed(root) == ["prices/2026-11-06/20261106_inv_prices.csv"] and kept.read_bytes() == b"invented,1\n"


def test_other_bytes_are_versioned_beside_the_filed_copy(tmp_path):
    root = tmp_path / "root"
    name = "20261106_inv_prices.csv"
    src = saved(tmp_path / "downloads", {name: b"invented,1\n"})
    S.import_files([src], root, classify)
    (src / name).write_bytes(b"invented,1 corrected\n")
    [r] = S.import_files([src / name], root, classify)
    sha12 = hashlib.sha256(b"invented,1 corrected\n").hexdigest()[:12]
    assert r.status == "versioned" and Path(r.path).name == f"20261106_inv_prices__{sha12}.csv"
    assert Path(r.path).read_bytes() == b"invented,1 corrected\n"
    folder = root / "prices" / "2026-11-06"
    assert (folder / name).read_bytes() == b"invented,1\n", "no version overwrites another"
    assert S.original_name(Path(r.path).name) == name and S.versioned_name("a.b.csv", "0123456789abcdef") == \
        "a__0123456789ab.b.csv"
    os.utime(folder / name, ns=(10**18, 10**18))
    assert S.in_force_files(folder.iterdir()) == [Path(r.path)], "the newest copy is in force"
    (src / name).write_bytes(b"invented,1\n")  # the first download, dropped again
    [again] = S.import_files([src / name], root, classify)
    assert again.status == "kept" and Path(again.path) == folder / name and "(newer) is in force" in again.reason
    assert S.in_force_files(folder.iterdir()) == [Path(r.path)], "an older copy dropped again changes nothing"


def test_an_over_long_name_is_skipped_with_the_reason_and_leaves_nothing(tmp_path):
    top = name_max(tmp_path)
    root = tmp_path / "root"
    fits = "20261106_inv_prices-" + "x" * (top - 2 - len("20261106_inv_prices-.csv")) + ".csv"  # `.part` does not fit
    assert len(fits) == top - 2
    src = saved(tmp_path / "downloads", {fits: b"invented\n", "20261106_inv_prices.csv": b"invented,1\n"})
    too_long = tmp_path / ("y" * (top + 20) + ".csv")
    rows = S.import_files([too_long, src], root, classify)
    assert [r.status for r in rows] == ["skipped", "skipped", "filed"], rows
    assert rows[0].path is None and rows[1].reason.startswith("cannot be read or filed:"), rows[1]
    assert filed(root) == ["prices/2026-11-06/20261106_inv_prices.csv"], "nothing half-made is left behind"
    with pytest.raises(OSError):  # a market that lets an error stop the import
        S.import_files([src / fits], root, classify, S.Filing(failed=None))
    # a name that fits, filed; its version's name (14 characters longer) does not: skipped, the first copy kept
    near = "20261106_inv_prices-" + "z" * (top - 10 - len("20261106_inv_prices-.csv")) + ".csv"
    saved(src, {near: b"invented\n"})
    assert [r.status for r in S.import_files([src / near], root, classify)] == ["filed"]
    (src / near).write_bytes(b"invented, other bytes\n")
    [r] = S.import_files([src / near], root, classify)
    assert r.status == "skipped" and "cannot be read or filed" in r.reason
    assert (root / "prices" / "2026-11-06" / near).read_bytes() == b"invented\n"
    assert not [p for p in root.rglob("*.part")]


def test_the_persons_files_are_untouched_and_nothing_outside_the_root_is_written(tmp_path):
    root = tmp_path / "work" / "root"
    src = saved(tmp_path / "work" / "downloads", {"20261106_inv_prices.csv": b"invented,1\n", "inv_list.csv": b"a\n",
                                                  "notes.txt": b"kept by the person\n"})
    S.import_files([src], root, classify)
    (src / "20261106_inv_prices.csv").write_bytes(b"invented,2\n")
    before = tree(tmp_path, leave_out=root)
    for _ in range(2):  # versioned, then kept
        S.import_files([src, tmp_path / "work" / "missing.csv"], root, classify,
                       S.Filing(keep_mtime=True, renew_kept=True))
    assert tree(tmp_path, leave_out=root) == before, "only the root was written"
    assert not [p for p in root.rglob("*") if p.name.startswith(".")], "no part file or lock is left in the root"


def test_an_interrupted_copy_leaves_nothing_in_place(tmp_path):
    root = tmp_path / "root"
    src = saved(tmp_path / "downloads", {"20261106_inv_prices.csv": b"invented,1\n"})
    seen = []

    def stop(stage, dest):
        seen.append((stage, dest.name))
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        S.import_files([src], root, classify, hook=stop)
    assert seen == [("part", "20261106_inv_prices.csv")]
    assert filed(root) == [], "no half-written file, no .part"


def test_a_name_taken_meanwhile_is_never_replaced(tmp_path):
    """Another import files other bytes under the same name between this one's look and its move: the move refuses to
    replace them, looks again and files this copy beside them as a version."""
    root = tmp_path / "root"
    name = "20261106_inv_prices.csv"
    src = saved(tmp_path / "downloads", {name: b"invented,1\n"})
    stages = []

    def race(stage, dest):
        stages.append((stage, dest.name))
        if len(stages) == 1:
            dest.write_bytes(b"invented, filed by another import\n")

    [r] = S.import_files([src], root, classify, hook=race)
    assert r.status == "versioned", r
    folder = root / "prices" / "2026-11-06"
    assert (folder / name).read_bytes() == b"invented, filed by another import\n"
    assert Path(r.path).read_bytes() == b"invented,1\n"
    assert [s for s, _ in stages] == ["part", "part", "filed"]


def test_kept_times_relative_paths_and_links_as_a_market_picks(tmp_path):
    root = tmp_path / "root"
    src = saved(tmp_path / "downloads", {"20261106_inv_prices.csv": b"invented,1\n"})
    os.utime(src / "20261106_inv_prices.csv", ns=(10**18, 10**18))
    link = tmp_path / "20261107_inv_prices.csv"
    link.symlink_to(src / "20261106_inv_prices.csv")

    def no_links(p: Path):
        return S.Skip("a symbolic link") if p.is_symlink() else classify(p)

    rows = S.import_files([src, link], root, no_links, S.Filing(keep_mtime=True, relative_paths=True, links=False))
    assert [(r.status, r.path) for r in rows] == [("filed", "prices/2026-11-06/20261106_inv_prices.csv"),
                                                  ("skipped", None)]
    assert (root / rows[0].path).stat().st_mtime_ns == 10**18, "the copy keeps the saved file's time"
    [r] = S.import_files([link], tmp_path / "other", classify)  # links followed: the file it leads to
    assert r.status == "filed" and Path(r.path).name == link.name


def test_a_big_folder_stops_after_max_entries(tmp_path):
    src = saved(tmp_path / "downloads", {f"2026110{d}_inv_prices.csv": b"invented\n" for d in range(1, 6)})
    rows = S.import_files([src], tmp_path / "root", classify, S.Filing(max_entries=3))
    assert [r.status for r in rows] == ["filed"] * 3 + ["skipped"]
    assert rows[-1].file == str(src) and "stopped after 3 entries" in rows[-1].reason


def test_the_lock_is_taken_only_when_something_is_filed(tmp_path):
    root = tmp_path / "root"
    lock = S.Filing(lock=".import.lock", failed=None)
    src = saved(tmp_path / "downloads", {"notes.txt": b"not filed\n"})
    assert [r.status for r in S.import_files([src, tmp_path / "missing.csv"], root, classify, lock)] == ["skipped"] * 2
    assert not root.exists(), "an import that files nothing creates nothing"
    saved(src, {"20261106_inv_prices.csv": b"invented,1\n"})
    assert [r.status for r in S.import_files([src], root, classify, lock)] == ["filed", "skipped"]
    assert (root / ".import.lock").is_file()


def test_where_a_markets_files_go(monkeypatch, tmp_path):
    from chatlmp import config

    assert S.archive_env("inv") == "CHATLMP_INV_ARCHIVE"
    monkeypatch.setenv("CHATLMP_INV_ARCHIVE", "~/inv-files")
    assert S.env_root("CHATLMP_INV_ARCHIVE", lambda: tmp_path) == Path("~/inv-files").expanduser()
    monkeypatch.setenv("CHATLMP_INV_ARCHIVE", " ")
    assert S.env_root("CHATLMP_INV_ARCHIVE", lambda: tmp_path / "default") == tmp_path / "default"
    assert S.data_dir() == Path(config.DATA)
    monkeypatch.setenv("CHATLMP_DATA", str(tmp_path / "moved"))
    assert S.data_dir(follow_env=True) == tmp_path / "moved" and S.data_dir() == Path(config.DATA)
    assert S.day_on(dt.timezone(dt.timedelta(hours=-5)), dt.datetime(2026, 11, 10, 1, tzinfo=dt.timezone.utc)) == \
        dt.date(2026, 11, 9)


def test_a_hook_names_only_the_stages_there_are():
    with pytest.raises(ValueError, match="no such stage"):
        S.named_points(copied="inv.import.copied")
    S.named_points(part="inv.import.part")("part", Path("x"))  # without the test variable: nothing happens
