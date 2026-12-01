"""Copy SPP files you downloaded yourself into your SPP files folder: the logic behind `spp.import`
(`commands/import_files.py`) and `SppData.import_files` (the hook a shared `markets import` command would call; the
shared layer has no such command yet).

The package ships no downloader and never contacts a host. You download SPP's files from its public Integrated
Marketplace portal under SPP's terms (`files.TERMS_QUOTE`), and this copies them where the readers look:
`files.folder()` (`$CHATLMP_SPP_FILES`, else `<data>/spp/files`), as `<folder>/<portal folder>/<name>`.

- **What it takes.** Files, or folders (every file under them, hidden names skipped). A file is taken only when its
  name is one the package reads (`data.names.identify`: a day file or a file SPP rewrites in place, under its portal
  name) and its content is that product's format: its first lines (`HEAD_BYTES`, inside a `.zip` or `.gz` as well)
  are text and hold the product's header (`files.HEADERS`; `BAA`, which older files lack, is not required), and the
  whole file then reads with the product's own adapter, as the ops read it (`data.parse`): rows below a valid header
  that are not the format are refused here, never filed for a later op to fail on. Interval, latest-interval, monthly
  and annual files, empty files, a file whose content is not the format its name claims, anything that is not a regular
  file and any other name are `refused` with the reason, so nothing unreadable reaches the folder the other ops read.
- **Never a silent overwrite.** A name already in the folder with the same bytes is `unchanged`. With other bytes (a
  repricing, a re-posted file) the new file is kept beside the old as `<stem>__<sha12>.<ext>` (the first 12 hex digits
  of its SHA-256): both read as the same product and day, and the newest file wins when read. A file already kept
  under that name with the same bytes is `unchanged`.
- **Atomic.** Each file is written to a hidden temporary file in its target folder, then linked into place under its
  name (an existing name is never replaced: a race with another import is settled by comparing bytes again), so a
  reader never sees a half-written file and a crash leaves at most a hidden `.part` file, which the readers skip.
- Each file is reported `imported`, `unchanged` or `refused`; the call refuses as a whole only when the folder itself
  cannot be made.
"""
from __future__ import annotations

import csv
import gzip
import hashlib
import io
import os
import tempfile
import zipfile
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from chatlmp.agent import testhooks
from chatlmp.agent.errors import AgentError

from . import files as F
from .data import names
from .data._read import HEADER_SCAN, norm

MARKET = "spp"
READ_KINDS = ("day", "snapshot")  # the kinds `backcast.data.Files` reads; the others it skips
MAX_FILES = 20000  # files taken from the folders named in one call; the rest are refused with the reason
CHUNK = 1 << 20
HEAD_BYTES = 1 << 16  # what the format check reads of a file: the header sits in its first lines
OPTIONAL = frozenset({"baa"})  # header columns a product's older files lack (`files.HEADERS`)
TERMS_NOTE = ("Nothing was fetched: these are files you downloaded yourself from SPP's public portal. SPP's terms: "
              "non-commercial use with citation; commercial use needs SPP's written permission.")


def _head(src: Path, name: str) -> bytes:
    """The first `HEAD_BYTES` of the file's text: of its one CSV member for a `.zip`, decompressed for a `.gz`."""
    low = name.lower()
    if low.endswith(".zip"):
        with zipfile.ZipFile(src) as z:
            members = [n for n in z.namelist() if n.lower().endswith(".csv")]
            if not members:
                raise ValueError("a zip with no CSV in it")
            with z.open(members[0]) as f:
                return f.read(HEAD_BYTES)
    if low.endswith(".gz"):
        with gzip.open(src, "rb") as g:
            return g.read(HEAD_BYTES)
    with src.open("rb") as f:
        return f.read(HEAD_BYTES)


def format_problem(src: Path, name: str, product: str) -> str | None:
    """Why the file under `name` is not the `product` file its name claims (None when its first lines hold that
    product's header). A product with no pinned header (`files.HEADERS`) is judged by its name alone."""
    want = F.HEADERS.get(product)
    if not want:
        return None
    try:
        raw = _head(src, name)
    except (OSError, EOFError, ValueError, zipfile.BadZipFile) as e:
        return f"its content is not a readable {product} file ({type(e).__name__}: {e}): download it again"
    if len(raw) == HEAD_BYTES and b"\n" in raw:
        raw = raw[: raw.rfind(b"\n") + 1]  # a whole number of lines, so a character cut at the edge is not an error
    try:
        if b"\x00" in raw:
            raise UnicodeDecodeError("utf-8", raw, raw.index(b"\x00"), raw.index(b"\x00") + 1, "a NUL byte")
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return f"its content is not text, so not the {product} CSV its name claims: download it again"
    required = [norm(c) for c in want if norm(c) not in OPTIONAL]
    try:
        lines = [row for _, row in zip(range(HEADER_SCAN), csv.reader(io.StringIO(text, newline="")))]
    except csv.Error:
        lines = []
    for row in lines:
        cells = {norm(c) for c in row}
        if all(w in cells for w in required):
            return None
    return (f"its first lines hold no {product} header ({', '.join(c for c in want if norm(c) not in OPTIONAL)}), so "
            "it is not the SPP file its name claims: download it again under the portal's name")


def read_problem(src: Path, name: str, fn: names.FileName) -> str | None:
    """Why the readers would refuse the file (None when the product's own adapter reads it): the whole file is parsed
    as the ops parse it (`data.parse`), so text that is not the format under a valid header is refused here, not by a
    later op. Problems the readers name and keep reading past (a repeated or missing interval) are not refusals."""
    from . import data

    try:
        data.parse(src, fn.product, day=fn.day, name=name, version=fn.version)
    except data.FormatError as e:
        return (f"its content does not read as {fn.product}: {e}. Download it again from SPP's portal under its own "
                "name")
    except (OSError, EOFError, ValueError, KeyError, IndexError, TypeError, zipfile.BadZipFile) as e:
        return (f"its content does not read as {fn.product} ({type(e).__name__}: {e}). Download it again from SPP's "
                "portal under its own name")
    return None


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(CHUNK), b""):
            h.update(block)
    return h.hexdigest()


def candidates(given: Iterable[str]) -> tuple[list[tuple[str, Path | None, str | None]], list[str]]:
    """(label, path or None, refusal or None) per file to consider, in order, and notes. A folder gives every regular
    file under it, hidden names skipped, up to `MAX_FILES` in all."""
    out: list[tuple[str, Path | None, str | None]] = []
    notes: list[str] = []
    taken = 0
    for raw in given:
        label = str(raw)
        try:
            if "\x00" in label or not label.strip():
                out.append((label, None, "not a usable path"))
                continue
            p = Path(label).expanduser()
            if p.is_dir():
                found = sorted(x for x in p.rglob("*")
                               if not any(part.startswith(".") for part in x.relative_to(p).parts))
                files = [x for x in found if x.is_file() and not x.is_symlink()]
                if not files:
                    notes.append(f"{label}: a folder with no file in it")
                for x in files:
                    if taken >= MAX_FILES:
                        out.append((str(x), None, f"more than {MAX_FILES} files in one call: import the rest in "
                                                  "another call"))
                        continue
                    taken += 1
                    out.append((str(x), x, None))
            elif p.is_file():
                if taken >= MAX_FILES:
                    out.append((label, None, f"more than {MAX_FILES} files in one call: import it in another call"))
                    continue
                taken += 1
                out.append((label, p, None))
            elif p.exists():
                out.append((label, None, "not a regular file or folder"))
            else:
                out.append((label, None, "no such file or folder"))
        except (OSError, ValueError, RuntimeError) as e:
            out.append((label, None, f"cannot be read: {type(e).__name__}: {e}"))
    return out, notes


def place(src: Path, target: Path) -> str:
    """Copy `src` to `target` atomically without replacing anything there: `imported`, or `unchanged` when the target
    holds the same bytes. Raises FileExistsError when the target holds other bytes."""
    digest = sha256(src)
    if target.exists():
        if target.is_file() and sha256(target) == digest:
            return "unchanged"
        raise FileExistsError(str(target))
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=".import-", suffix=".part")
    try:
        with os.fdopen(fd, "wb") as out, src.open("rb") as inp:
            for block in iter(lambda: inp.read(CHUNK), b""):
                out.write(block)
            out.flush()
            os.fsync(out.fileno())
        testhooks.at("spp.import.file")  # a named point for the crash tests (chatlmp.agent.testhooks)
        try:
            os.link(tmp, target)  # never replaces a name that exists
        except FileExistsError:
            if sha256(target) == digest:  # another import placed the same bytes first
                return "unchanged"
            raise
        except OSError:  # a file system without hard links
            if target.exists():
                raise FileExistsError(str(target)) from None
            os.replace(tmp, target)
            tmp = ""
        return "imported"
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass


def one(label: str, src: Path, root: Path) -> dict[str, Any]:
    """One file's row: copied under its portal folder, or refused with the reason."""
    row: dict[str, Any] = {"file": label, "status": "refused", "product": None, "day": None, "to": None, "reason": None}
    name = F.original_name(src.name)
    try:
        fn = names.identify(name)
    except ValueError as e:
        row["reason"] = f"not a file name the package reads: {e}"
        return row
    row["product"], row["day"] = fn.product, (fn.day.isoformat() if fn.day else None)
    if fn.kind not in READ_KINDS or fn.product not in F.FAMILY:
        row["reason"] = (f"the {fn.kind} version of {fn.product}: the package reads day files and the files SPP "
                         "rewrites in place only (download the daily roll-up or the day file instead)")
        return row
    if src.stat().st_size == 0:
        row["reason"] = "an empty file (a cut download?): download it again"
        return row
    problem = format_problem(src, name, fn.product) or read_problem(src, name, fn)
    if problem:
        row["reason"] = problem
        return row
    folder = root / F.FAMILY[fn.product].fs
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / name
    if target.resolve().parent != folder.resolve():  # names are portal names, so this never fires; kept as a guard
        row["reason"] = "the name would land outside your SPP files folder"
        return row
    try:
        row["status"] = place(src, target)
    except FileExistsError:
        stem, dot, ext = name.partition(".")
        kept = folder / f"{stem}__{sha256(src)[:12]}{dot}{ext}"
        try:
            row["status"] = place(src, kept)
        except FileExistsError:
            row["reason"] = f"{kept.name} exists with other bytes; nothing written"
            return row
        target = kept
        row["reason"] = (f"{name} is already there with other bytes: kept beside it as {kept.name}; the newest file "
                         "wins when read")
    row["to"] = target.relative_to(root).as_posix()
    return row


def import_paths(paths: Iterable[str], root: Path | None = None,
                 cancelled: Callable[[], bool] | None = None) -> dict[str, Any]:
    """Import `paths` (files or folders) into `root` (default: `files.folder()`): `{market, folder, imported, unchanged,
    refused, files: [row per file], notes}`, plus `partial` when cancelled. Refuses (`AgentError`, `unavailable`) only
    when the folder cannot be made."""
    root = F.folder() if root is None else Path(root)
    try:
        root.mkdir(parents=True, exist_ok=True)
        if not root.is_dir():
            raise NotADirectoryError(str(root))
    except (OSError, ValueError) as e:
        raise AgentError("unavailable", f"market 'spp': your SPP files folder {root} cannot be made: {e}",
                         f"set ${F.FILES_ENV} to a folder you can write (or unset it for <data root>/spp/files)",
                         {"market": MARKET, "folder": str(root)}) from None
    found, notes = candidates(paths)
    rows: list[dict[str, Any]] = []
    partial = False
    for label, path, refusal in found:
        if cancelled is not None and cancelled():
            notes.append("cancelled: the files after this point were not considered")
            partial = True
            break
        if path is None:
            rows.append({"file": label, "status": "refused", "product": None, "day": None, "to": None,
                         "reason": refusal})
            continue
        try:
            rows.append(one(label, path, root))
        except (OSError, ValueError, RuntimeError) as e:
            rows.append({"file": label, "status": "refused", "product": None, "day": None, "to": None,
                         "reason": f"cannot be copied: {type(e).__name__}: {e}"})
    count = {s: sum(r["status"] == s for r in rows) for s in ("imported", "unchanged", "refused")}
    notes.append(TERMS_NOTE)
    out: dict[str, Any] = {"market": MARKET, "folder": str(root), **count, "files": rows, "notes": notes}
    if partial:
        out["partial"] = True
    return out


__all__ = ["MAX_FILES", "READ_KINDS", "import_paths"]
