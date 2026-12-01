"""The files a person saved by hand from a market's public pages, filed where that market's readers find them: the
machinery the market packages share. A market's own `files.py` (PJM's, MISO's, NYISO's) says which file names are its
products and which day each file is (`classify`), words each outcome, and picks the few policies that differ between
markets (`Filing`); this module does the rest. Standard library only, plus the core's data directory and test-hook
points, each imported when it is used, so importing this module is cheap. Nothing here touches the network.

**Where.** A market's files are kept at `<root>/<product>/<YYYY-MM-DD>/<name>`. Its root is the folder
`$CHATLMP_<MARKET>_ARCHIVE` names (`archive_env`, `env_root`), else a folder under `<data>/<market>/` (`data_dir`):
never inside the network release's asset folder `<data>/markets/<market>`, which a fetch or a local build replaces
whole.

**What a market decides.** `classify(path)` answers a `Target` (the product, the day, the name to file it under and a
note its words may use) or a `Skip` (the reason, with the product and day when they are known): the name patterns, a
day in the name or the import day on the market's clock (`day_on`), and any check of the file's content.

**Versions.** One day folder keeps one file per name. Other bytes under a name already filed there are written beside
it as `<stem>__<sha12>.<ext>` (`versioned_name`: `<stem>` is the name up to its first dot, `<sha12>` the first twelve
hex digits of the file's SHA-256), so no version overwrites another. The same bytes again are `kept`: nothing is
written (a market may renew the kept copy's modification time, `Filing.renew_kept`). `original_name` takes the suffix
off again, and `in_force_files` picks, per folder and original name, the newest by modification time, the suffixed name
winning a tie.

**Safety.** The files given are only read: never modified, moved or deleted. A copy is written as `.<name>.part` in its
folder, flushed to disk, then moved into place and the folder flushed (`place`), so a reader never sees half a file; a
new name is linked into place, so a file another import put there meanwhile is never replaced. A process killed
mid-copy leaves at most the `.part` file, which readers skip (it is hidden) and the next import writes over. A name the
file system refuses (too long for the `.part` or the version name, say) is skipped with the reason and leaves nothing
behind. The hook is called at two stages, `part` (the copy written, not yet in place) and `filed` (in place); each
market names its own test-hook points for them (`named_points`). A folder given is walked in name order, its own files
before its sub-folders', hidden files and folders left out (`walk`).
"""
from __future__ import annotations

import datetime as dt
import hashlib
import os
import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import asdict, dataclass
from pathlib import Path

STATUSES = ("filed", "kept", "versioned", "skipped")
STAGES = ("part", "filed")  # where the hook is called: the copy written but not in place, then in place
ATTEMPTS = 3  # a name taken meanwhile (another import) is looked at again this many times in all

_SUFFIXED = re.compile(r"^(?P<stem>[^.]*?)__(?P<sha>[0-9a-f]{12})(?P<ext>\..*)?$")


# ---- where -------------------------------------------------------------------------------------------------------------
def archive_env(market: str) -> str:
    """The variable that names a market's files folder: `CHATLMP_<MARKET>_ARCHIVE`."""
    return f"CHATLMP_{market.upper()}_ARCHIVE"


def data_dir(*, follow_env: bool = False) -> Path:
    """The core's data directory, `chatlmp.config.DATA`. `follow_env`: `$CHATLMP_DATA` as it is now when it is set, so
    a process that points it elsewhere after the core was imported is followed. Never the working directory."""
    from chatlmp import config

    return (config.env_path("CHATLMP_DATA") if follow_env else None) or Path(config.DATA)


def env_root(var: str, default: Callable[[], Path]) -> Path:
    """The folder `$<var>` names (a leading `~` expanded), else `default()`."""
    v = os.environ.get(var, "").strip()
    return Path(v).expanduser() if v else default()


def day_on(tz: dt.tzinfo, now: dt.datetime | None = None) -> dt.date:
    """The date on clock `tz` at `now` (aware; default the current time): the day an undated file is filed under."""
    return (now or dt.datetime.now(dt.timezone.utc)).astimezone(tz).date()


# ---- versions ----------------------------------------------------------------------------------------------------------
def versioned_name(name: str, sha256: str) -> str:
    """The name another version of `name` (other bytes, same day folder) is filed under: `<stem>__<sha12>.<ext>`, the
    stem being everything before the first dot."""
    stem, dot, ext = name.partition(".")
    return f"{stem}__{sha256[:12]}{dot}{ext}"


def original_name(name: str) -> str:
    """The name a filed file had before its `__<sha12>` version suffix (unchanged when it has none). A reader that
    matches a product's file names matches this, not the filed name."""
    m = _SUFFIXED.match(name)
    return f"{m.group('stem')}{m.group('ext') or ''}" if m else name


def in_force_files(paths: Iterable[Path | str]) -> list[Path]:
    """Of filed files, the one in force per folder and `original_name`: the newest by modification time, the suffixed
    name winning a tie."""
    best: dict[tuple[Path, str], tuple[tuple[int, bool], Path]] = {}
    for p in map(Path, paths):
        k = (p.parent, original_name(p.name))
        rank = (p.stat().st_mtime_ns, p.name != k[1])
        cur = best.get(k)
        if cur is None or rank > cur[0]:
            best[k] = (rank, p)
    return sorted(p for _, p in best.values())


def versions(folder: Path, name: str) -> list[Path]:
    """Every copy filed in `folder` under original name `name` (its versions included), in name order."""
    if not folder.is_dir():
        return []
    return sorted(f for f in folder.iterdir()
                  if not f.name.startswith(".") and original_name(f.name) == name and f.is_file())


# ---- bytes and copies --------------------------------------------------------------------------------------------------
def sha256(path: Path | str) -> str:
    """The SHA-256 of a file's bytes, in hex."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def fsync_dir(folder: Path) -> None:
    """Flush a folder's entries to disk (a rename in it survives a power loss); a file system that cannot is let be."""
    try:
        fd = os.open(folder, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def place(src: Path, folder: Path, name: str, *, exclusive: bool = True, keep_mtime: bool = False,
          at: Callable[[], None] | None = None) -> bool:
    """Copy `src` to `<folder>/<name>` through `<folder>/.<name>.part`: written, flushed to disk (with `src`'s
    modification time when `keep_mtime`), `at()` called, then moved into place and the folder flushed. `exclusive`: only
    when no file has that name (False when one appeared meanwhile: nothing is replaced). The `.part` file never outlives
    the call unless the process is killed."""
    folder.mkdir(parents=True, exist_ok=True)
    part: Path | None = folder / f".{name}.part"
    final = folder / name
    try:
        st = src.stat()
        with open(src, "rb") as r, open(part, "wb") as w:
            for chunk in iter(lambda: r.read(1 << 20), b""):
                w.write(chunk)
            w.flush()
            os.fsync(w.fileno())
        if keep_mtime:
            os.utime(part, ns=(st.st_atime_ns, st.st_mtime_ns))
        if at is not None:
            at()
        linked = False
        if exclusive:
            try:
                os.link(part, final)  # atomic: fails when the name exists; the part file is then removed below
                linked = True
            except FileExistsError:
                return False
            except OSError:  # a file system without hard links: moved instead, when the name is still free
                if final.exists():
                    return False
        if not linked:
            os.replace(part, final)
            part = None
    finally:
        if part is not None:
            try:
                part.unlink(missing_ok=True)
            except OSError:
                pass
    fsync_dir(folder)
    return True


def renew(path: Path) -> None:
    """Set a kept copy's modification time to now: its bytes were filed again, so it is the newest filing of its name."""
    try:
        os.utime(path)
    except OSError:
        pass


def hook_point(point: str) -> None:
    """The core's named test-hook point (`chatlmp.agent.testhooks`, test-only `CHATLMP_TEST_HOOKS`): a test pauses or
    kills an import there. Without the variable it does nothing."""
    try:
        from chatlmp.agent import testhooks
    except ImportError:
        return
    testhooks.at(point)


def named_points(**points: str) -> Callable[[str, Path], None]:
    """A hook calling the core's test-hook point named for each stage given (`named_points(part="x.import.part")`);
    a stage not given passes."""
    unknown = set(points) - set(STAGES)
    if unknown:
        raise ValueError(f"no such stage: {sorted(unknown)} (the stages are {STAGES})")

    def hook(stage: str, dest: Path) -> None:
        if stage in points:
            hook_point(points[stage])

    return hook


# ---- walking -----------------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Found:
    """A path the walk found: `shown` is how its row names it, `problem` why the walk gave up there (None: classify it)."""

    path: Path
    shown: str
    problem: str | None = None


def _entries(folder: Path) -> Iterator[Path | None]:
    """Each entry under `folder` in walk order (names sorted, a folder's own files before its sub-folders'): a file
    that is not hidden as its path, any other entry (a sub-folder, a hidden file) as None. Hidden and linked folders are
    not entered."""
    for dirpath, dirnames, filenames in os.walk(folder):
        dirnames.sort()
        for n in sorted(filenames):
            yield None if n.startswith(".") else Path(dirpath) / n
        yield from (None for _ in dirnames)
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]


def walk(paths: Iterable[Path | str], *, links: bool = True, max_entries: int | None = None) -> list[Found]:
    """Each path given (a leading `~` expanded), or the files found under a folder given, in order. `links`: a
    symbolic link counts as what it points to (a linked folder given is walked, a link found in a folder kept only when
    it leads to a file); False: a link is never followed and is handed to `classify` as it is, and so is any other entry
    a folder holds. `max_entries`: the folders are walked for at most that many entries in all (a home folder named by
    mistake stops early), and the folder where the walk stopped is reported."""
    out: list[Found] = []
    seen = 0
    for given in paths:
        p = Path(given).expanduser()
        try:
            folder = p.is_dir() and (links or not p.is_symlink())
        except (OSError, ValueError):  # a name the file system refuses: `classify` says why
            folder = False
        if not folder:
            out.append(Found(p, str(given)))
            continue
        for f in _entries(p):
            seen += 1
            if max_entries is not None and seen > max_entries:
                out.append(Found(p, str(given), f"stopped after {max_entries} entries: name a smaller folder"))
                break
            if f is not None and (not links or f.is_file()):
                out.append(Found(f, str(f)))
    return out


# ---- what a market decides ---------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Target:
    """Where a recognised file is filed: `<root>/<product>/<day>/<name>` (`name` is the name it is filed under,
    usually its own). `note` is for the market's words (how the day was found, say)."""

    product: str
    day: dt.date
    name: str
    note: str = ""


@dataclass(frozen=True)
class Skip:
    """Why a file is not filed, with its product and day when they are known."""

    reason: str
    product: str | None = None
    day: dt.date | None = None


@dataclass(frozen=True)
class Outcome:
    """What filing a `Target` did: `status` filed, kept or versioned; `path` the copy that holds its bytes now; and
    `in_force` the copy in force for its name (`in_force_files`; a kept older copy is not)."""

    status: str
    path: Path
    in_force: Path


@dataclass(frozen=True)
class ImportRow:
    """One file given to an import: what it is and what became of it."""

    file: str  # the path as given, or as found inside a folder given
    product: str | None  # the product folder it is filed under (None when not known)
    day: str | None  # the day folder, YYYY-MM-DD (None when not known)
    status: str  # one of STATUSES
    path: str | None  # where it is filed (None when skipped): absolute, or relative to the root (`Filing.relative_paths`)
    reason: str  # what happened, in words

    def to_dict(self) -> dict:
        return asdict(self)

    as_dict = to_dict


def plain_words(t: Target, o: Outcome) -> str:
    """Each outcome in plain words (a market gives its own in `Filing.words`)."""
    if o.status == "kept":
        newer = "" if o.path == o.in_force else f"; {o.in_force.name} (newer) is in force"
        return f"the same bytes are already filed as {o.path.name}{newer}"
    if o.status == "versioned":
        return f"other bytes are filed under {t.name} for {t.day}: kept beside them as {o.path.name}"
    return f"filed as {t.product} of {t.day}" + (f"; {t.note}" if t.note else "")


def plain_failure(e: Exception) -> str:
    """Why a file could not be filed, from the error (a name the file system refuses, a folder that cannot be written)."""
    why = e.strerror if isinstance(e, OSError) and e.strerror else str(e)
    return f"cannot be read or filed: {why}"


@dataclass(frozen=True)
class Filing:
    """The policies a market picks; everything else is shared.

    - `words(target, outcome)`: the reason a filed, kept or versioned row gives.
    - `failed(error)`: the reason a file gives when an `OSError` or `ValueError` stopped it (a name the file system
      refuses, a folder that cannot be written); None lets the error stop the import.
    - `links`, `max_entries`: `walk`'s (False hands a symbolic link to `classify` as it is; a cap on the entries of the
      folders given).
    - `keep_mtime`: a copy keeps the saved file's modification time (the newest download is in force), else it takes
      the time it was filed (the newest filing is).
    - `renew_kept`: the same bytes filed again renew the kept copy's modification time (`renew`).
    - `relative_paths`: a row's `path` is relative to the root, with `/` separators, else the path as filed.
    - `lock`: the name of a lock file at the root, so imports into one root run one at a time (POSIX). It is taken at
      the first file to be filed and held to the end, so an import that files nothing creates nothing.
    """

    words: Callable[[Target, Outcome], str] = plain_words
    failed: Callable[[Exception], str] | None = plain_failure
    links: bool = True
    max_entries: int | None = None
    keep_mtime: bool = False
    renew_kept: bool = False
    relative_paths: bool = False
    lock: str | None = None


class _Lock:
    """An exclusive lock on `<root>/<name>`, taken once (`hold`) and kept until `release`. Without `fcntl` (not POSIX)
    imports are not serialised."""

    def __init__(self, root: Path, name: str):
        self.root, self.path = root, root / name
        self.fd: int | None = None
        self.held = False

    def hold(self) -> None:
        if self.held:
            return
        self.root.mkdir(parents=True, exist_ok=True)
        try:
            import fcntl
        except ImportError:
            self.held = True
            return
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
        except BaseException:
            os.close(fd)
            raise
        self.fd, self.held = fd, True

    def release(self) -> None:
        if self.fd is not None:
            os.close(self.fd)  # closing releases the lock
            self.fd = None
        self.held = False


# ---- importing ---------------------------------------------------------------------------------------------------------
def import_files(paths: Iterable[Path | str], root: Path | str, classify: Callable[[Path], Target | Skip],
                 filing: Filing = Filing(), *, hook: Callable[[str, Path], None] | None = None) -> list[ImportRow]:
    """File each of `paths` (files, or folders walked for files: `walk`) under `root`, one `ImportRow` per file in the
    order found (module docstring). `classify(path)` says what each file is; `filing` holds the market's words and
    policies. `hook(stage, destination)` is called at each of `STAGES` (tests pause or kill an import there)."""
    root = Path(root)
    lock = _Lock(root, filing.lock) if filing.lock else None
    rows: list[ImportRow] = []
    try:
        for found in walk(paths, links=filing.links, max_entries=filing.max_entries):
            rows.append(_one(found, root, classify, filing, hook, lock))
    finally:
        if lock is not None:
            lock.release()
    return rows


def _one(found: Found, root: Path, classify, filing: Filing, hook, lock: _Lock | None) -> ImportRow:
    if found.problem is not None:
        return ImportRow(found.shown, None, None, "skipped", None, found.problem)
    try:
        got = classify(found.path)
        if isinstance(got, Skip):
            return ImportRow(found.shown, got.product, got.day.isoformat() if got.day else None, "skipped", None,
                             got.reason)
        if lock is not None:
            lock.hold()
        return _file(found, got, root, filing, hook)
    except (OSError, ValueError) as e:  # a name the file system refuses, a folder that cannot be written: said
        if filing.failed is None:
            raise
        return ImportRow(found.shown, None, None, "skipped", None, filing.failed(e))


def _file(found: Found, t: Target, root: Path, filing: Filing, hook) -> ImportRow:
    src, day = found.path, t.day.isoformat()
    folder = root / t.product / day
    sha = sha256(src)

    def row(o: Outcome) -> ImportRow:
        where = o.path.relative_to(root).as_posix() if filing.relative_paths else str(o.path)
        return ImportRow(found.shown, t.product, day, o.status, where, filing.words(t, o))

    def at(dest: Path) -> Callable[[], None] | None:
        return None if hook is None else (lambda: hook("part", dest))

    for _ in range(ATTEMPTS):  # a file of the same name may appear meanwhile (another import): look again
        kept = versions(folder, t.name)
        size = src.stat().st_size
        same = [f for f in kept if f.stat().st_size == size and sha256(f) == sha]
        if same:
            if filing.renew_kept:
                renew(same[0])
            return row(Outcome("kept", same[0], in_force_files(kept)[0]))
        dest = folder / t.name
        if not dest.exists():
            if not place(src, folder, t.name, exclusive=True, keep_mtime=filing.keep_mtime, at=at(dest)):
                continue
            status = "filed"
        else:
            dest = folder / versioned_name(t.name, sha)
            place(src, folder, dest.name, exclusive=False, keep_mtime=filing.keep_mtime, at=at(dest))
            status = "versioned"
        if hook is not None:
            hook("filed", dest)
        return row(Outcome(status, dest, dest))
    return ImportRow(found.shown, t.product, day, "skipped", None,
                     "the folder kept changing while it was filed: run the import again")


__all__ = ["ATTEMPTS", "Filing", "Found", "ImportRow", "Outcome", "STAGES", "STATUSES", "Skip", "Target", "archive_env",
           "data_dir", "day_on", "env_root", "fsync_dir", "hook_point", "import_files", "in_force_files", "named_points",
           "original_name", "place", "plain_failure", "plain_words", "renew", "sha256", "versioned_name", "versions",
           "walk"]
