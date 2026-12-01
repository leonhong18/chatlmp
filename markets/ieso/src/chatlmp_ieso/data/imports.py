"""Copying IESO reports you downloaded yourself into the files folder (`chatlmp ieso import --files PATH`).

The files folder is `$CHATLMP_IESO_FILES` when set, else `$CHATLMP_DATA/ieso/files/` (`files_root`). Nothing here
contacts the network: a person downloads the public reports from reports-public.ieso.ca and this copies them in.

`validate(path)` runs, in order:
1. **Name.** Exactly one report of `reports.SPECS` has a file-name pattern that matches (`reports.identify`).
2. **Header.** For a CSV report with a known header, line 2 starts with its columns.
3. **Content.** For a report with an adapter, the file parses strictly (every hour, interval, column and row as the
   adapter requires); a partial real-time version is accepted and says so. For a report without one, its shape: an XML
   file must be well formed, an IESO document with the report's `docID` and a non-empty body; a CSV in IESO's usual
   layout must have its title line, a header and a row; the demand reports (their own preamble) must be non-empty text.
   A file that cannot be read at all is refused with why, never a stop.

`import_paths(paths, root)` takes files, or folders (their files, not their subfolders), and reports per file:
- `imported`: copied to `<root>/<Report>/<name>`, written to a temporary file in that folder and moved into place
  (`os.replace`), so a reader never sees half a file;
- `unchanged`: the same bytes are already in the folder under that name;
- `refused`: with the reason (not an IESO report name, a content check failed, not a regular file, too large, ...).

**Two files with one name.** IESO rewrites a few files in place (the unversioned copy of a report, the yearly demand and
life-to-date files), so a later download of one name can hold different bytes. The file imported last takes the name,
so every reader reads it; the file it replaces is never lost: it is kept beside it first, as `<stem>__<sha12>.<ext>`
(the first 12 hex digits of its own SHA-256), and the row says so. The name is never missing in between (the earlier
file is linked or copied aside before the new one is moved into place). Readers that scan the folder read such a copy as
its original name and prefer the newest modification time, which is the file under the name.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .. import reports as R
from . import PRODUCT_ADAPTERS
from .files import ParseError, local, read_csv, read_xml, read_text

DATE_TAGS = {"DeliveryDate", "DELIVERYDATE", "Date", "TradeMonth", "DateRangeStart", "DateRangeEnd"}
MAX_BYTES = 256 * 1024 * 1024  # far above any IESO public report; a larger file is refused, never read
# Under the package's own folder `<data>/ieso/`, never under `<data>/markets/ieso/`: `chatlmp markets fetch ieso` replaces
# that asset folder whole.
DEFAULT_SUBDIR = ("ieso", "files")


def files_root() -> Path:
    """The files folder: `$CHATLMP_IESO_FILES` when set, else `$CHATLMP_DATA/ieso/files/` (read at call time)."""
    told = os.environ.get(R.FILES_ENV)
    if told:
        return Path(told).expanduser()
    from chatlmp import config

    return Path(config.DATA).joinpath(*DEFAULT_SUBDIR)


@dataclass(frozen=True)
class Verdict:
    file: str
    ok: bool
    product: str | None
    reason: str = ""


def check_header(path: Path, spec: R.Spec) -> str:
    """Why line 2 of a CSV lacks the report's known header ('' when it has it, or none is known)."""
    if not spec.header:
        return ""
    lines = read_text(path).splitlines()
    got = [c.strip() for c in lines[1].split(",")] if len(lines) > 1 else []
    want = list(spec.header)
    if got[: len(want)] != want:
        return f"{path.name}: line 2 is not the {spec.report} header ({', '.join(want)})"
    return ""


def validate(path: Path | str) -> Verdict:
    """Whether a downloaded file is a well-formed IESO report of one known report (module docstring)."""
    p = Path(path)
    spec = R.identify(p.name)
    if spec is None:
        return Verdict(p.name, False, None, "not an IESO public report name this package knows "
                                            "(PUB_<Report>[_<stamp>][_v<N>].<csv|xml>)")
    try:
        why = check_header(p, spec)
        if why:
            return Verdict(p.name, False, spec.key, why)
        adapter = PRODUCT_ADAPTERS.get(spec.key)
        if adapter is None:
            return _shape_only(p, spec)
        parsed = adapter(p)
    except ParseError as e:
        return Verdict(p.name, False, spec.key, str(e))
    except Exception as e:  # noqa: BLE001 - one damaged download must never stop the pass: it is refused, with why
        return Verdict(p.name, False, spec.key, f"could not be read ({type(e).__name__}: {e})")
    return Verdict(p.name, True, spec.key, "partial version" if parsed.partial else "")


def _shape_only(p: Path, spec: R.Spec) -> Verdict:
    """A report with no adapter: its shape is still checked, so an error page, an empty file or a cut download under the
    report's name is refused."""
    if p.stat().st_size == 0:
        return Verdict(p.name, False, spec.key, f"{p.name}: an empty file (an interrupted download?)")
    if p.suffix.lower() == ".xml":
        rep = read_xml(p, doc_id=spec.report)
        if not [c for c in rep.body if local(c.tag) not in DATE_TAGS]:  # a body of its date alone holds nothing
            return Verdict(p.name, False, spec.key, f"{p.name}: the document body is empty (nothing but its date)")
        what = "docID and a non-empty body"
    elif spec.shape == "text":
        text = read_text(p)
        if "," not in text or text.lstrip().startswith("<"):
            return Verdict(p.name, False, spec.key, f"{p.name}: not a CSV (an error page saved under the report's name?)")
        what = "non-empty CSV text"
    else:
        rep = read_csv(p)
        if not rep.rows:
            return Verdict(p.name, False, spec.key, f"{p.name}: a title and header with no row")
        what = "title, header and rows"
    return Verdict(p.name, True, spec.key, f"name and shape only ({what}; no adapter for this report)")


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_atomic(folder: Path, name: str, data: bytes) -> None:
    """Write `data` to a temporary file in `folder` (a dot name no reader lists) and move it onto `name` in one step.
    A process killed before the move leaves the name as it was and, at most, a stray `.import-*.part` file."""
    from chatlmp.base import testhooks

    fd, tmp = tempfile.mkstemp(prefix=".import-", suffix=".part", dir=folder)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        testhooks.at("ieso.import.temp-written")
        os.replace(tmp, folder / name)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _same(path: Path, sha: str) -> bool:
    try:
        return path.is_file() and _sha(path.read_bytes()) == sha
    except OSError:
        return False


def _one(src: Path, root: Path) -> dict:
    row = {"file": src.name, "source": str(src), "report": None, "status": "refused", "reason": "", "path": None}
    try:
        if not src.is_file():
            row["reason"] = "not a regular file"
            return row
        if src.stat().st_size > MAX_BYTES:
            row["reason"] = f"larger than {MAX_BYTES // (1024 * 1024)} MB: not an IESO public report"
            return row
    except (OSError, ValueError) as e:
        row["reason"] = f"could not be read: {getattr(e, 'strerror', None) or e}"
        return row
    v = validate(src)
    spec = R.identify(src.name)
    row["report"] = spec.report if spec else None
    if not v.ok:
        row["reason"] = v.reason
        return row
    try:
        data = src.read_bytes()
    except OSError as e:
        row["reason"] = f"could not be read: {e.strerror or e}"
        return row
    name = R.original_name(src.name)
    folder = root / spec.report
    target = folder / name
    if _same(target, _sha(data)):
        row.update(status="unchanged", path=str(target), reason="the same bytes are already in the files folder")
        return row
    kept = None
    from chatlmp.base import testhooks  # test-only kill points of this write path (off unless a test sets them)

    try:
        folder.mkdir(parents=True, exist_ok=True)
        if target.exists():
            kept = _keep_aside(folder, name)
            testhooks.at("ieso.import.kept-aside")
        _write_atomic(folder, name, data)
        testhooks.at("ieso.import.written")
    except OSError as e:
        row["reason"] = f"could not be written to the files folder: {e.strerror or e}"
        return row
    row.update(status="imported", path=str(target),
               reason=(v.reason or "content parsed strictly by the report's adapter") +
               ("" if kept is None else f"; it replaces a different file of this name, which is kept as {kept}"))
    return row


def _keep_aside(folder: Path, name: str) -> str:
    """Keep the file now under `name` as `<stem>__<sha12>.<ext>` before it is replaced (module docstring): a hard link
    (same bytes, same modification time) or, where links are refused, a copy that keeps its times. Returns its name."""
    old = folder / name
    stem, _, ext = name.rpartition(".")
    aside = f"{stem}__{_sha(old.read_bytes())[:12]}.{ext}"
    if (folder / aside).exists():
        return aside
    try:
        os.link(old, folder / aside)
    except OSError:
        fd, tmp = tempfile.mkstemp(prefix=".import-", suffix=".part", dir=folder)
        os.close(fd)
        try:
            shutil.copy2(old, tmp)
            os.replace(tmp, folder / aside)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    return aside


def import_paths(paths, root: Path | str | None = None) -> list[dict]:
    """Copy the files (or the files of each folder) into the files folder (module docstring). One row per file."""
    root = Path(root) if root is not None else files_root()
    out: list[dict] = []
    for raw in paths:
        try:
            if not str(raw).strip():
                raise ValueError("an empty path")
            p = Path(raw).expanduser()
            is_dir = p.is_dir()
        except (OSError, ValueError, RuntimeError) as e:  # an unknown ~user, a NUL byte: refused, never a traceback
            out.append({"file": str(raw)[:200], "source": str(raw)[:200], "report": None, "status": "refused",
                        "reason": f"not a usable path ({type(e).__name__})", "path": None})
            continue
        if is_dir:
            try:
                kids = sorted(c for c in p.iterdir() if not c.name.startswith("."))
            except OSError as e:
                out.append({"file": p.name, "source": str(p), "report": None, "status": "refused",
                            "reason": f"the folder could not be listed: {e.strerror or e}", "path": None})
                continue
            out += [_one(c, root) for c in kids if not c.is_dir()]
        else:
            out.append(_one(p, root))
    return out
