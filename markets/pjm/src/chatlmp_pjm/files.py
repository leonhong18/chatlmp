"""PJM files you saved yourself, filed where this package's readers find them. This module names PJM's products and
days; the filing itself (atomic copies, versions, the walk) is the markets' shared `chatlmp_markets.files`. Standard
library only, plus that module and, once a file is checked, this package's own readers (`data`); nothing here touches
the network.

**Where.** `files_root()`: the folder `$CHATLMP_PJM_ARCHIVE` names, else `<CHATLMP_DATA>/pjm/files` (never under
`<CHATLMP_DATA>/markets/pjm`, the network release's asset folder, which `chatlmp markets fetch pjm` replaces whole). The readers
(`backcast/provider.py`) read it in two layouts: filed, `<root>/<product>/<YYYY-MM-DD>/<name>`, which `import_files`
writes; or plain, `<root>/<feed>[_YYYYMMDD].csv` and the pjm.com files under their own names, which you may keep by hand.

**Products.** A Data Miner 2 export of feed `<feed>` is product `dm-<feed with - for _>`, recognised by the names the
website gives it: `<feed>.csv`, a browser's second download `<feed> (1).csv`, or renamed with the first operating day
it covers, `<feed>_<YYYYMMDD>.csv` or `<feed>_<YYYY-MM-DD>.csv`. The pjm.com model files are products under their
fixed names (`STATIC`). Any other file is skipped and never copied, and so is one already under the files folder. A
file whose name is known but whose contents are not that product is skipped too, with the reason: first its first
bytes are checked (`content_problem`: a Data Miner export must start as UTF-8 CSV text, a workbook as a ZIP (`.xlsx`)
and the contingency list as XML), then the product's own reader reads it in full (`parse_problem`), so a file with a
known name but another feed's columns, or rows the reader refuses, is never filed.

**Days.** A file whose name carries a day is filed under that day. Any other (a snapshot such as the bus model, or an
export not renamed) is filed under the day it is imported: today's date on PJM's operating-day clock, EPT
(America/New_York), read from this machine's clock.

**Versions.** One folder keeps one file per name. Other bytes under a name already filed are written beside it as
`<stem>__<sha12>.<ext>` (`filed_name`), so no version overwrites another, and the same bytes filed again are kept with
their modification time renewed. A reader takes, per folder and original name, the newest filing (`in_force_files`).

**Safety.** Each copy is written to `.<name>.part` in its folder, flushed to disk and moved into place, so a reader
never sees half a file. Your own files are only read: never modified, moved or deleted. A folder is walked for at most
`MAX_FILES` entries in all, hidden files and folders left out.
"""
from __future__ import annotations

import datetime as dt
import errno
import re
from collections.abc import Callable, Iterable
from pathlib import Path

from chatlmp_markets import files as shared
from chatlmp_markets.files import STATUSES, ImportRow, in_force_files, original_name
from chatlmp_markets.files import versioned_name as filed_name

ARCHIVE_ENV = shared.archive_env("pjm")  # CHATLMP_PJM_ARCHIVE
CLOCK = "America/New_York"  # PJM's operating day: an undated file is filed under today's date there
# The terms of the files you saved from PJM, as a result's `provenance.terms` names them (`PjmData.terms`): PJM's terms
# for Data Miner 2 and pjm.com as read on the date given (`params/data_access.csv`): no republishing of the data or
# anything derived from it by a non-member.
TERMS_CODE = "pjm-user-files@2026-11-07"
# The same terms in words, on every result that may show figures read from those files (`PjmData.credit`, the PJM ops).
TERMS_NOTE = ("Figures read from the PJM files you saved are under PJM's terms for Data Miner 2 and pjm.com: no "
              "republishing of the data or anything derived from it.")

# The Data Miner 2 feeds the readers know (`data/dataminer.py` `FEEDS`; `tests/test_import.py` holds the two equal).
FEEDS = (
    "da_hrl_lmps", "rt_fivemin_hrl_lmps", "rt_unverified_fivemin_lmps", "rt_hrl_lmps", "da_marginal_value",
    "da_transconstraints", "rt_marginal_value", "rt_transn_constraints", "rt_default_mv_override",
    "da_reserve_market_results", "reserve_market_results", "reg_market_results", "energy_market_offers", "hrl_dmd_bids",
    "hrl_da_demand_bids", "hrl_da_incs_decs", "day_inc_dec_utc", "hrl_load_metered", "load_frcstd_7_day",
    "load_frcstd_hist", "hourly_wind_power_forecast", "hourly_solar_power_forecast", "five_min_tie_flows",
    "transfer_limits_and_flows", "da_interface_flows_and_limits", "m2m_rt_ffe", "agg_definitions", "pnode",
)
# pjm.com's model files, by the name PJM posts them under -> the product folder the readers read.
STATIC = {
    "lmp-bus-model.xlsx": "static-bus-model",
    "lmp-hub-definitions.xlsx": "static-hub-definitions",
    "lmp-aggregate-definitions.xlsx": "static-aggregate-definitions",
    "lmp-interface-definitions.xlsx": "static-interface-definitions",
    "pjm-contingency-list.xml": "static-contingency-list",
}
MAX_FILES = 20000  # entries one import walks at most: a folder named by mistake (a home folder) stops early

_FEED_NAME = re.compile(r"^(?P<feed>[a-z0-9_]+?)(?:_(?P<day>\d{8}|\d{4}-\d{2}-\d{2}))?(?: \(\d+\))?\.csv$")


def dm_product(feed: str) -> str:
    """The product folder of a Data Miner feed."""
    return f"dm-{feed.replace('_', '-')}"


def files_root() -> Path:
    """The folder PJM's files are filed in and read from (module docstring, "Where")."""
    # never under <data>/markets/pjm: that folder is the network release's asset, which `markets fetch` swaps whole
    return shared.env_root(ARCHIVE_ENV, lambda: shared.data_dir() / "pjm" / "files")


# ---- recognising a file ------------------------------------------------------------------------------------------------
def recognise(name: str) -> tuple[str | None, dt.date | None, str]:
    """(product, the day its name gives or None, why not) for a file name. Product None: not a file the readers read."""
    if name.startswith("."):
        return None, None, "a hidden file"
    if name in STATIC:
        return STATIC[name], None, ""
    m = _FEED_NAME.match(name)
    if m and m.group("feed") in FEEDS:
        day = m.group("day")
        if day is None:
            return dm_product(m.group("feed")), None, ""
        try:
            return dm_product(m.group("feed")), dt.date.fromisoformat(day if "-" in day else
                                                                      f"{day[:4]}-{day[4:6]}-{day[6:]}"), ""
        except ValueError:
            return None, None, f"{day!r} in the name is not a date"
    return None, None, ("not a name the PJM readers know: a Data Miner 2 export `<feed>.csv` (optionally "
                        "`<feed>_<YYYYMMDD>.csv`) of a known feed, or one of " + ", ".join(sorted(STATIC)))


HEAD_BYTES = 65536  # how much of a file `content_problem` reads


def content_problem(path: Path, name: str | None = None) -> str | None:
    """Why the first bytes of `path` cannot be the file its name (`name`, default the path's) says it is, or None.
    A cheap check of the kind only, so a binary or mislabelled file is refused at import instead of breaking a read
    later; the readers still check the columns."""
    name = name or path.name
    with open(path, "rb") as f:
        head = f.read(HEAD_BYTES)
    if name.endswith(".xlsx"):
        return None if head.startswith(b"PK\x03\x04") else "not an Excel workbook (an .xlsx file is a ZIP archive)"
    if name.endswith(".xml"):
        body = head.removeprefix(b"\xef\xbb\xbf").lstrip()
        return None if body.startswith(b"<") else "not XML (it does not start with '<')"
    if b"\x00" in head:
        return "not a CSV export: it holds binary bytes (NUL)"
    import codecs

    try:
        text = codecs.getincrementaldecoder("utf-8-sig")().decode(head, final=len(head) < HEAD_BYTES)
    except UnicodeDecodeError as e:
        return f"not a CSV export: not UTF-8 text (byte {e.start})"
    first = next((ln for ln in text.splitlines() if ln.strip()), "")
    if "," not in first:
        return "not a CSV export: its first line has no comma-separated header"
    return None


def reader_key(name: str) -> str | None:
    """The key of the reader (`data.ADAPTERS`) for a file name `recognise` knows: the feed of a Data Miner export, the
    file name of a pjm.com model file; None for any other name."""
    if name in STATIC:
        return name
    m = _FEED_NAME.match(name)
    return m.group("feed") if m and m.group("feed") in FEEDS else None


def parse_problem(path: Path, name: str | None = None) -> str | None:
    """Why the product's own reader refuses `path` (the product its name, `name` or the path's, says it is), or None.
    The file is read in full, so a file with a known name but another feed's columns (a Data Miner export needs its
    feed's columns within its first five lines), or rows the reader cannot read, is skipped at import instead of
    breaking a later read. The readers load only when a file is checked: importing this module stays light."""
    key = reader_key(name or path.name)
    if key is None:
        return None
    from .data import AdapterError, parse

    try:
        parse(key, path)
    except AdapterError as e:
        return f"the {key} reader cannot read it ({e})"
    return None


def today() -> dt.date:
    """Today on the operating-day clock (`CLOCK`)."""
    from zoneinfo import ZoneInfo

    return shared.day_on(ZoneInfo(CLOCK))


# ---- importing ---------------------------------------------------------------------------------------------------------
def _classify(src: Path, root: Path, day: dt.date) -> shared.Target | shared.Skip:
    """What `src` is: where it is filed, or why it is skipped. `day`: the import day, for a name that gives none."""
    try:
        src.stat()
    except OSError as e:  # missing, a name too long, a loop of links, no permission: say so, never stop the import
        return shared.Skip("no such file or folder" if e.errno == errno.ENOENT else f"cannot be read: {e.strerror or e}")
    if not src.is_file():
        return shared.Skip("not a regular file or folder" if src.exists() else "no such file or folder")
    try:
        inside = src.resolve().is_relative_to(root.resolve())
    except OSError:
        inside = False
    if inside:
        return shared.Skip(f"already under the files folder {root}")
    product, named_day, why = recognise(src.name)
    if product is None:
        return shared.Skip(why)
    try:
        bad = content_problem(src) or parse_problem(src)
    except OSError as e:  # unreadable after all: say so, never stop the import
        return shared.Skip(f"cannot be read: {e.strerror or e}", product, named_day)
    if bad is not None:
        return shared.Skip(f"{bad}; nothing copied", product, named_day)
    how = f"day from the {'name' if named_day else f'import date ({CLOCK})'}"
    return shared.Target(product, named_day or day, src.name, how)


def _words(t: shared.Target, o: shared.Outcome) -> str:
    if o.status == "kept":
        return f"the same bytes are filed{'' if o.path.name == t.name else ' as a version'}; {t.note}"
    if o.status == "versioned":
        return f"other bytes than the filed {t.name}, kept beside it; {t.note}"
    return t.note


# A kept copy's time is renewed (the newest filing is in force); a folder is walked for at most MAX_FILES entries.
FILING = shared.Filing(words=_words, failed=lambda e: f"could not be read or written: {e}", max_entries=MAX_FILES,
                       renew_kept=True)


def import_files(paths: Iterable[Path | str], root: Path | str | None = None, *,
                 hook: Callable[[Path], None] | None = None, on: dt.date | None = None) -> list[ImportRow]:
    """File each of `paths` (files, or folders walked for files) under `root` (default `files_root()`), one row per
    file, in order (module docstring). `on`: the import day for files whose name gives none (default `today()`).
    `hook` is called with each destination just before it is moved into place (tests stop a run there)."""
    root = Path(root).expanduser() if root is not None else files_root()
    day = on or today()
    at = None if hook is None else (lambda stage, dest: hook(dest) if stage == "part" else None)
    return shared.import_files(paths, root, lambda src: _classify(src, root, day), FILING, hook=at)


__all__ = ["ARCHIVE_ENV", "CLOCK", "FEEDS", "ImportRow", "STATIC", "STATUSES", "TERMS_CODE", "content_problem", "dm_product",
           "filed_name", "files_root", "import_files", "in_force_files", "original_name", "parse_problem", "reader_key",
           "recognise", "TERMS_NOTE", "today"]
