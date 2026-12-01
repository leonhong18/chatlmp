"""Copying OASIS files you downloaded into the files folder (`files.files_root()`, `<data>/caiso/files` by default): what
`chatlmp caiso import --files PATH` (op `caiso.import`) does. Nothing here contacts a host.

**What is taken.** Each path is a file or a folder (every file under it, hidden ones skipped). A file is taken only when
its name is an OASIS download name the readers know (`files.identify`: one product, one operating day) and its content
is what the name says: a zip that opens (an OASIS error file inside is refused: it holds no data) or a CSV, whose first
table starts with the product's leading header columns where the package knows them, and which the product's own
adapter reads as the ops read it (`read_problem`): a file none of whose rows reads is refused here, never filed for a
later op to fail on.

**Where it goes.** `<folder>/<product>/<YYYY-MM-DD>/<the OASIS name>`; the readers take any tree, so files you put there
yourself are read too.

**Never a silent overwrite.** Per file the answer is `imported`, `unchanged` (the same bytes are already there under that
name) or `refused` with the reason. A different file under a name already in the folder is refused: OASIS names carry a
generation stamp, so two downloads of one report and day have different names and are both kept (the newest stamp is
read); the same name with other bytes is a damaged or edited copy, and the one in the folder stays until you remove it,
unless the readers cannot read the one in the folder: then a copy that reads replaces it, and its row says so.

**Atomic.** Each file is copied to a temporary file in its target folder, then linked into place under its name (a link
fails when the name exists, so two imports at once never overwrite each other); where links are not supported it is
moved into place with `os.replace` after a check that the name is free.
"""
from __future__ import annotations

import csv
import hashlib
import io
import os
import shutil
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path

from chatlmp.agent import testhooks

from . import files as F

MAX_FILES = 100_000  # files taken from one call's folders: a larger tree is refused, never walked forever
HEADER_BYTES = 64 * 1024


@dataclass
class Outcome:
    """One file's answer."""

    path: str
    name: str
    status: str  # imported | unchanged | refused
    product: str | None = None
    day: str | None = None
    reason: str | None = None
    stored: str | None = None  # the path inside the folder, relative to it

    def row(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if v is not None}


def _sha(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _first_line(text: str) -> list[str]:
    row = next(csv.reader(io.StringIO(text.lstrip("﻿"))), [])
    return [c.strip().upper() for c in row]


def check_content(src: Path, product: F.Product) -> str | None:
    """Why `src` is not the file its name says (None when it is)."""
    head = None
    if src.suffix.lower() == ".zip":
        try:
            with zipfile.ZipFile(src) as z:
                names = [i for i in z.infolist() if not i.is_dir()]
                csvs = [i for i in names if i.filename.lower().endswith(".csv")]
                if not csvs:
                    xml = [i for i in names if i.filename.lower().endswith(".xml")]
                    if xml:
                        return ("an OASIS error file (it holds an XML error, no data): the request that made it failed; "
                                "download the report again")
                    return "a zip with no CSV in it"
                with z.open(sorted(csvs, key=lambda i: i.filename)[0]) as f:
                    head = f.read(HEADER_BYTES).decode("utf-8", "replace")
        except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError, EOFError, NotImplementedError, RuntimeError) as e:
            return f"not a readable zip ({type(e).__name__})"
    elif src.suffix.lower() == ".csv":
        try:
            with open(src, "rb") as f:
                head = f.read(HEADER_BYTES).decode("utf-8", "replace")
        except OSError as e:
            return f"cannot be read ({type(e).__name__})"
    else:
        return "not a zip or CSV"
    if product.header:
        try:
            cols = _first_line(head or "")
        except csv.Error:
            return "its first table is not a CSV"
        want = [c.upper() for c in product.header]
        if cols[: len(want)] != want:
            return (f"its first table does not start with {', '.join(product.header)} (the {product.report} layout): "
                    "not the report its name says")
    return None


def read_problem(src: Path, product: str) -> str | None:
    """Why the readers would find nothing in `src` (None when its product's adapter reads it, `data.parse_product`, as
    the ops do): a format error, an OASIS error file, or a table whose every row is refused. Rows the adapter names
    and reads past (a repeated interval, a missing one) are not refusals: the ops list them as issues."""
    from .data import FormatError, OasisError, parse_product

    try:
        res = parse_product(product, [src])
    except (FormatError, OasisError) as e:
        return f"it does not read as {product}: {e}"
    except (OSError, EOFError, ValueError, KeyError, IndexError, TypeError, zipfile.BadZipFile) as e:
        return f"it does not read as {product} ({type(e).__name__}: {e})"
    if not res.records and res.issues:
        shown = "; ".join(str(i) for i in res.issues[:3])
        more = f" (and {len(res.issues) - 3} more)" if len(res.issues) > 3 else ""
        return f"no row of it reads as {product}: {shown}{more}"
    return None


def candidates(paths: list[str]) -> tuple[list[tuple[str, Path]], list[Outcome], int]:
    """(the files to consider as (given, path), refusals of paths that are not files or folders, hidden files skipped)."""
    out: list[tuple[str, Path]] = []
    refused: list[Outcome] = []
    hidden = 0
    for raw in paths:
        given = str(raw)
        if not given.strip() or "\x00" in given:
            refused.append(Outcome(given[:200], "", "refused", reason="an empty or malformed path"))
            continue
        try:
            p = Path(given).expanduser().resolve(strict=True)
        except (OSError, RuntimeError, ValueError):
            refused.append(Outcome(given[:500], Path(given).name[:200], "refused", reason="no such file or folder"))
            continue
        if p.is_file():
            out.append((given, p))
        elif p.is_dir():
            found, skipped, whole = _walk(p, MAX_FILES - len(out))
            if not whole:
                refused.append(Outcome(given[:500], p.name[:200], "refused",
                                       reason=f"more than {MAX_FILES:,} entries: import a smaller folder at a time"))
                continue
            out += [(str(f), f) for f in found]
            hidden += skipped
        else:
            refused.append(Outcome(given[:500], p.name[:200], "refused", reason="not a regular file or a folder"))
    return out, refused, hidden


def _walk(folder: Path, budget: int) -> tuple[list[Path], int, bool]:
    """(the files under `folder`, hidden files skipped, whether the walk finished within `budget` entries), in name order.
    Hidden folders are not entered and links to folders are not followed, so a walk never leaves the folder given."""
    files: list[Path] = []
    hidden = seen = 0
    for top, dirs, names in os.walk(folder, onerror=lambda e: None):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        seen += len(dirs) + len(names)
        if seen > budget:
            return [], 0, False
        for n in sorted(names):
            f = Path(top) / n
            if n.startswith("."):
                hidden += 1
            elif f.is_file():
                files.append(f)
    return files, hidden, True


def _within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (ValueError, OSError, RuntimeError):
        return False


def import_one(given: str, src: Path, root: Path) -> Outcome:
    """Copy one file into the folder under `root` (module docstring)."""
    name = src.name
    hit = F.identify(name)
    if hit is None:
        return Outcome(given, name, "refused", reason=F.why_unknown(name))
    product = F.BY_KEY[hit.product]
    base = Outcome(given, name, "refused", hit.product, hit.day.isoformat())
    why = check_content(src, product)
    if why is None:
        why = read_problem(src, hit.product)
        if why is not None:
            why += ": download the report again from OASIS and import it under the name OASIS gave it"
    if why is not None:
        base.reason = why
        return base
    folder = root / hit.product / hit.day.isoformat()
    dest = folder / name
    if any(p.exists() and not _within(p, root) for p in (folder.parent, folder)):
        base.reason = f"{folder} leads outside the files folder (a link): not written"
        return base
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        base.reason = f"the folder {folder} cannot be made ({type(e).__name__})"
        return base
    if not _within(folder, root):
        base.reason = f"{folder} leads outside the files folder (a link): not written"
        return base
    base.stored = str(dest.relative_to(root))
    broken = None  # why the copy already in the folder does not read, when this one replaces it
    try:
        if dest.exists():
            done = _same_or_refused(base, src, dest)
            if done.status == "unchanged":
                return done
            broken = read_problem(dest, hit.product)
            if broken is None:
                return done
            base.reason = None
        fd, tmp = tempfile.mkstemp(dir=folder, prefix=".import-", suffix=".part")
    except OSError as e:
        base.reason = f"cannot write in {folder} ({type(e).__name__})"
        return base
    tmp_path = Path(tmp)
    try:
        with os.fdopen(fd, "wb") as out, open(src, "rb") as f:
            shutil.copyfileobj(f, out, 1 << 20)
            out.flush()
            os.fsync(out.fileno())
        testhooks.at("caiso.import.file")  # a runner held or killed between the copy and its publication (tests only)
        if broken is not None:  # the copy there reads as nothing and this one reads: it takes the name, in one step
            os.replace(tmp_path, dest)
            base.status = "imported"
            base.reason = (f"replaced the copy of {dest.name} already in the folder, which the readers could not read "
                           f"({broken})")
            return base
        try:
            os.link(tmp_path, dest)
        except FileExistsError:
            return _same_or_refused(base, src, dest)
        except OSError:  # no hard links here: move into place, the name checked free just before
            if dest.exists():
                return _same_or_refused(base, src, dest)
            os.replace(tmp_path, dest)
        base.status, base.reason = "imported", None
        return base
    except OSError as e:
        base.reason = f"the copy failed ({type(e).__name__}: {e})"
        return base
    finally:
        try:
            tmp_path.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            pass


def _same_or_refused(base: Outcome, src: Path, dest: Path) -> Outcome:
    if src.resolve() == dest.resolve() or _sha(src) == _sha(dest):
        base.status, base.reason = "unchanged", None
        return base
    base.reason = (f"a different file named {dest.name} is already in the folder ({base.stored}): kept as it is; "
                   "remove it first if this copy should replace it")
    return base


def run(paths: list[str], root: Path | None = None) -> tuple[Path, list[Outcome], int]:
    """(the folder, each file's outcome in the order given, hidden files skipped)."""
    root = root if root is not None else F.files_root()
    todo, refused, hidden = candidates(paths)
    out = list(refused)
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        return root, out + [Outcome(g, p.name, "refused", reason=f"the files folder {root} cannot be made "
                                                                  f"({type(e).__name__})") for g, p in todo], hidden
    for given, src in todo:
        out.append(import_one(given, src, root))
    return root, out, hidden


__all__ = ["MAX_FILES", "Outcome", "candidates", "check_content", "import_one", "read_problem", "run"]
