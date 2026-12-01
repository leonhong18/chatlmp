"""MISO's files as a person saved them: where they are filed, which product a file name is, and filing them.

MISO's website terms forbid automated access ("agents, robots, scripts, or spiders"), so this package never downloads
anything and contacts no host. A person saves reports by hand from MISO's public site, then files them with
`chatlmp miso import --files <folder>` (`commands/files.py`), which calls `import_files`. This module names MISO's
products and days; the filing itself (atomic copies, versions, the walk, the lock) is the markets' shared
`chatlmp_markets.files`. Standard library only, plus that module.

**The archive.** `<root>/<product>/<YYYY-MM-DD>/<name>`: `product` is a key of `PATTERNS` (the folder names the readers
read, `backcast/data.py`), the day is the one in the file's name (the operating day for price files, the publish day for
the constraint, power-balance, load, fuel-mix, margin and interchange reports), and `name` is the name MISO gave the
file. A year-to-date file (`2026_da_bc_HIST.csv`) names no day: it is filed under the day it is imported, on MISO's time
base (EST, UTC-5 all year). Root: `$CHATLMP_MISO_ARCHIVE`, else `<data dir>/miso/archive` (`files_root`). Everything
of MISO's own (this archive, masked supply, back-cast results) lives under `<data dir>/miso/` (`data_home`), never
inside the network release's asset folder `<data dir>/markets/miso/`, which `chatlmp markets fetch miso` replaces
whole.

**Versions.** A file whose name is already filed that day with other bytes is filed beside it as
`<stem>__<sha12>.<ext>` (the stem is everything before the first dot; `sha12` the first 12 hex digits of its SHA-256).
Readers match products on `original_name` and read the copy `in_force_files` picks: per folder and original name, the
newest by modification time, the suffixed name winning a tie. A copy whose bytes are already filed is `kept`: nothing
is written, so an older download dropped again never displaces a correction filed after it.

Filing copies; it never modifies, moves or deletes the person's file. Each copy is written to `.<name>.part` beside its
target, flushed to disk, then moved into place, so a reader never sees half a file. One import runs at a time per
archive (a lock file at its root, `LOCK`).
"""
from __future__ import annotations

import datetime as dt
import re
from collections.abc import Callable, Iterable
from pathlib import Path

from chatlmp_markets import files as shared
from chatlmp_markets.files import STATUSES, ImportRow, in_force_files, original_name, versioned_name

ARCHIVE_ENV = shared.archive_env("miso")  # CHATLMP_MISO_ARCHIVE
MARKET_ID = "miso"
EST = dt.timezone(dt.timedelta(hours=-5), "EST")  # MISO's time base: no daylight saving
LOCK = ".import.lock"

_D = r"(?P<day>\d{8})"
# One name pattern per product (the product key is the archive folder the readers read). Every pattern is matched in
# full; no two match the same name (tests/test_inbox.py). An NSI or NAI series (`nsi_5min`, `nai`) has no file name of
# its own: a person names the file they save as shown here.
PATTERNS: dict[str, str] = {
    "da_exante_lmp": _D + r"_da_exante_lmp\.csv",
    "da_expost_lmp": _D + r"_da_expost_lmp\.csv",
    "rt_lmp": _D + r"_rt_lmp_(?P<version>prelim|final)\.csv",
    "rt_5min_expost_lmp": _D + r"_5MIN_LMP\.zip",
    "da_exante_asm_mcp": _D + r"_asm_exante_damcp\.csv",
    "da_expost_asm_mcp": _D + r"_asm_expost_damcp\.csv",
    "rt_asm_mcp": _D + r"_asm_rtmcp_(?P<version>prelim|final)\.csv",
    "rt_5min_exante_asm_mcp": _D + r"_5min_exante_mcp\.xlsx",
    "rt_5min_expost_asm_mcp": _D + r"_5min_expost_mcp\.xlsx",
    "da_exante_str_mcp": _D + r"_da_exante_str_mcp\.xlsx",
    "da_expost_str_mcp": _D + r"_da_expost_str_mcp\.xlsx",
    "da_exante_ramp_mcp": _D + r"_da_exante_ramp_mcp\.xlsx",
    "da_expost_ramp_mcp": _D + r"_da_expost_ramp_mcp\.xlsx",
    "da_bc": _D + r"_da_bc\.xls",
    "rt_bc": _D + r"_rt_bc\.xls",
    "rt_bc_override": _D + r"_rt_or\.xls",
    "da_bc_hist": r"(?P<year>\d{4})_da_bc_HIST\.csv",
    "rt_bc_hist": r"(?P<year>\d{4})_rt_bc_HIST\.csv",
    "da_bcsf": _D + r"_(?:DA|da)_(?:bcsf|BCSF)\.xls",
    "da_pbc": _D + r"_da_pbc\.csv",
    "rt_pbc": _D + r"_rt_pbc\.csv",
    "rt_irsf": _D + r"_rt_irsf\.csv",
    "df_al": _D + r"_df_al\.xls",
    "sr_la_rg": _D + r"_sr_la_rg\.csv",
    "sr_gfm": _D + r"_sr_gfm\.xlsx",
    "mom": _D + r"_mom\.xlsx",
    "sr_nd_is": _D + r"_sr_nd_is\.xls",
    "nsi_5min": _D + r"(?:T\d{4})?_nsi_5min\.json",
    "nai": _D + r"(?:T\d{4})?_nai\.json",
}
PRODUCT_KEYS = tuple(PATTERNS)
_COMPILED = {k: re.compile(v) for k, v in PATTERNS.items()}


def data_home() -> Path:
    """`<data dir>/miso` (the core's data directory, `chatlmp.config.DATA`): MISO's own files, outside the network
    release's asset folder `<data dir>/markets/miso`, which a fetch or a local build replaces whole."""
    return shared.data_dir() / MARKET_ID


def files_root() -> Path:
    """The archive MISO's files are filed in and read from: `$CHATLMP_MISO_ARCHIVE`, else `<data dir>/miso/archive`."""
    return shared.env_root(ARCHIVE_ENV, lambda: data_home() / "archive")


def identify(name: str) -> tuple[str, re.Match] | None:
    """(product key, the name's match) for a file name MISO gives one of its reports (`original_name` first), or None."""
    name = original_name(name)
    hits = [(k, m) for k, rx in _COMPILED.items() if (m := rx.fullmatch(name)) is not None]
    return hits[0] if len(hits) == 1 else None


def product_of(name: str) -> str | None:
    """The product key of a file name, or None."""
    hit = identify(name)
    return hit[0] if hit else None


def today() -> dt.date:
    """The import day on MISO's time base (EST), the folder an undated file is filed under."""
    return shared.day_on(EST)


def name_day(m: re.Match) -> dt.date | None:
    """The day a file name carries (`YYYYMMDD`), or None (a year-to-date file). Raises ValueError for a date that
    does not exist."""
    g = m.groupdict().get("day")
    return dt.datetime.strptime(g, "%Y%m%d").date() if g else None


def _classify(src: Path, root: Path, check) -> shared.Target | shared.Skip:
    """What `src` is: where it is filed (under the name MISO gave it), or why it is skipped."""
    if not src.is_file():
        return shared.Skip("not a file (missing, or not readable as one)")
    hit = identify(src.name)
    if hit is None:
        return shared.Skip("not a MISO report name this package reads: none of the product name patterns matches "
                           "(`chatlmp_miso.files.PATTERNS`); keep the name MISO gave it")
    product, m = hit
    try:
        named = name_day(m)
    except ValueError:
        return shared.Skip("the date in the file name does not exist", product)
    day = named or today()
    if check is not None:
        why = check(src, product, root)
        if why:
            return shared.Skip(why, product, day)
    when = "" if named else f" (no day in its name: filed under the import day, {day.isoformat()} EST)"
    return shared.Target(product, day, original_name(src.name), when)


def _words(t: shared.Target, o: shared.Outcome) -> str:
    if o.status == "kept":
        return "the same bytes are already filed: nothing written"
    if o.status == "versioned":
        return (f"other bytes are filed under {t.name} that day: filed beside them as {o.path.name}, now the copy "
                f"in force{t.note}")
    return "filed" + t.note


# Rows give paths relative to the archive; an error reading or writing a file stops the import; one import at a time.
FILING = shared.Filing(words=_words, failed=None, relative_paths=True, lock=LOCK)


def import_files(paths: Iterable[Path | str], root: Path | str | None = None, *,
                 check: Callable[[Path, str, Path], str | None] | None = None,
                 hook: Callable[[str], None] | None = None) -> list[ImportRow]:
    """File the files given (and those inside the folders given) into the archive `root` (default `files_root()`):
    one `ImportRow` per file, in order. A file whose name is no product's is `skipped` and never copied; so is one
    `check(path, product, root)` gives a reason for (`data/inbox.py` reads the whole file with its parser). `hook` is
    called at the named points `miso.import.part` and `miso.import.filed` (the kill-and-resume tests). An import that
    files nothing creates no archive. Never touches the network, and never modifies, moves or deletes a file it is
    given."""
    root = Path(root).expanduser() if root is not None else files_root()
    at = None if hook is None else (lambda stage, dest: hook(f"miso.import.{stage}"))
    return shared.import_files(paths, root, lambda src: _classify(src, root, check), FILING, hook=at)


__all__ = ["ARCHIVE_ENV", "ImportRow", "PATTERNS", "PRODUCT_KEYS", "STATUSES", "data_home", "files_root", "identify",
           "import_files", "in_force_files", "original_name", "product_of", "today", "versioned_name"]
