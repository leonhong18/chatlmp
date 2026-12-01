"""Files a person saved by hand from MISO's public site: check each one, then file it (`files.import_files`).

MISO's terms forbid automated access, so nothing here downloads anything or contacts a host: a person saves reports in
a browser, then runs `chatlmp miso import --files <folder>`. Before a file is copied into the archive:

1. **Name.** Exactly one product's name pattern (`files.PATTERNS`) matches the file name.
2. **Layout.** The product's reader reads the whole file (`chatlmp_miso.data`): the reader its Readers' Guide documents,
   or the generic reader through your column mapping (`data/mapped.py`); a product that needs a mapping is skipped,
   with that reason, until you give one. A file that does not fit is skipped with the reader's reason, never filed.
3. **Not invented.** A file carrying Chat LMP's invented-data mark (`_read.INVENTED`: this package's own test files)
   is skipped unless the archive itself is marked invented (a `SYNTHETIC` file at its root, the test and benchmark
   world): filed into a real archive, invented prices would come back as MISO's published ones.

Then `files.import_files` copies it (`filed`, `kept` for bytes already filed, `versioned` for new bytes under a filed
name). The person's file is never moved, changed or deleted. The write path has named test-hook points (`HOOKS`).
"""
from __future__ import annotations

import os
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from .. import files
from . import marked, product_of, read
from ._read import FormatError

# Named points in the write path, for the kill-and-resume tests (chatlmp.agent.testhooks; docs/testing.md in the core).
HOOKS = ("miso.import.part", "miso.import.filed")


def _hook(point: str) -> None:
    if "CHATLMP_TEST_HOOKS" in os.environ:  # never set outside a test
        from chatlmp.agent.testhooks import at

        at(point)


@dataclass(frozen=True)
class Verdict:
    file: str
    ok: bool
    product: str | None
    reason: str
    records: int = 0
    days: tuple = ()
    notes: tuple[str, ...] = ()
    invented: str | None = None  # Chat LMP's invented-data mark when the file carries it (`FileInfo.invented`)


def validate(path: Path | str) -> Verdict:
    """Whether a file a person saved is a well-formed MISO file of a known product. `invented` carries the
    invented-data mark when the file has one; whether such a file may be filed depends on the archive (`check`)."""
    p = Path(path)
    try:
        product = product_of(p.name)
    except FormatError as e:
        return Verdict(p.name, False, None, e.why)
    try:
        data = p.read_bytes()
        parsed = marked(read(data, files.original_name(p.name)), data)
    except FormatError as e:
        return Verdict(p.name, False, product, e.why)
    except OSError as e:
        return Verdict(p.name, False, product, f"unreadable: {e}")
    except Exception as e:  # noqa: BLE001 - a person's download must never crash a filing pass: it is skipped
        return Verdict(p.name, False, product, f"could not be read ({type(e).__name__}: {e})")
    mark = parsed.info.invented
    if not parsed.records:
        return Verdict(p.name, True, product, "well-formed, no rows (nothing bound that day)", 0, parsed.info.days,
                       invented=mark)
    return Verdict(p.name, True, product, "well-formed", len(parsed.records), parsed.info.days, parsed.notes, mark)


def invented_refusal(v: Verdict) -> str:
    """Why an invented file is not filed into an archive not marked invented."""
    return (f"an invented test file, not a MISO download: it carries Chat LMP's invented-data mark ({v.invented!r}), "
            "and this archive is not marked invented (no SYNTHETIC file at its root), so its prices would be read as "
            "MISO's published ones; file MISO's own report instead")


def check(path: Path, product: str, root: Path) -> str | None:
    """`files.import_files`'s check: why `path` must not be filed into `root`, or None (module docstring)."""
    from chatlmp_markets.data import archive_mark

    v = validate(path)
    if not v.ok:
        return f"not filed: {v.reason}"
    if v.invented and archive_mark(root) is None:
        return invented_refusal(v)
    return None


def import_files(paths: Iterable[Path | str], root: Path | str | None = None) -> list[files.ImportRow]:
    """Check and file the files given (and those inside the folders given) into `root` (default `files.files_root()`):
    one `files.ImportRow` per file."""
    return files.import_files(paths, root, check=check, hook=_hook)


__all__ = ["HOOKS", "Verdict", "check", "import_files", "invented_refusal", "validate"]
