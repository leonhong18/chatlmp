"""The test suite's data sandbox and leak guard (docs/testing.md, "How the suite sandboxes data").

`config.DATA` and every path derived from it are bound when their module is imported, so a test cannot redirect them
with a `setenv`. `start()` therefore builds a per-session overlay of the real data directory and points
`CHATLMP_DATA` (and `CHATLMP_AGENT_DATA`) at it before anything imports the app; `changed()` is the leak guard's
check. Nothing here imports the app: the real data directory is read from a lone-file load of `config.py`.

A plug-in package extends the overlay with a `SandboxExtension`, declared in the `chatlmp.sandbox` entry-point group
(its value: `module:ATTRIBUTE`). Every installed extension applies, whatever `CHATLMP_PLUGINS` loads: the sandbox
protects what is on disk, not what runs.

    [project.entry-points."chatlmp.sandbox"]
    pjm = "chatlmp_pjm.testing:SANDBOX"
"""
from __future__ import annotations

import importlib
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

GROUP = "chatlmp.sandbox"
PACKAGE = Path(__file__).resolve().parents[1]  # the solver's src/chatlmp, or site-packages/chatlmp when installed (config.py is beside it)
PREFIX = "gs-test-"

# How the overlay holds each path of the real data directory. "read" and "write" are copy-on-write APFS clones
# (`cp -c`, which copies where it cannot clone), so a write lands in the session; off macOS, "read" is a symlink and
# "write" a copy. "fresh" is an empty directory (only its listed entries are brought in). "farm" is a directory of
# symlinks to its finished entries, those with a `done` marker; the others are left out, so they parse into the session.
# "skip" is left out of the overlay. Unlisted paths are "read"; a directory with listed paths below it is a real one.
MODES = ("read", "write", "fresh", "farm", "skip")
# The core's own entries: what the core writes under the data directory.
OVERLAY = {"uploads": "fresh", "runs": "fresh", "cache": "write", "snapshots": "write",
           "timeseries": "write"}  # timeseries/inputs: the Time series tool's uploaded inputs files
CLONES = sys.platform == "darwin"


class SandboxError(RuntimeError):
    pass


@dataclass(frozen=True)
class SandboxExtension:
    """What a plug-in adds to the sandbox.

    `overlay`: more entries of the overlay table (relative path → mode), for the directories the plug-in writes.
    `prepare(sandbox)`: called once the overlay is built and before the session's environment is set (so the real
    locations are still in `os.environ`); it may watch more real directories (`sandbox.watch`) and returns the
    variables to set for the session (a store of the plug-in's own, pointed into `sandbox.session`)."""

    name: str
    overlay: Mapping[str, str] = field(default_factory=dict)
    prepare: Callable[["Sandbox"], Mapping[str, str] | None] | None = None


def _config():
    """`config.py` run as a lone file: the real data directory, without importing the package (that would bind
    `config.DATA`). The settings file's variables land in `os.environ`, as the app would see them."""
    spec = importlib.util.spec_from_file_location("_chatlmp_sandbox_config", PACKAGE / "config.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def extensions() -> list[SandboxExtension]:
    """Every installed plug-in's extension, in name order. One that cannot be loaded stops the run, naming it."""
    from importlib.metadata import entry_points

    out: dict[str, SandboxExtension] = {}
    for ep in sorted(entry_points(group=GROUP), key=lambda e: (e.name, e.value)):
        mod, _, attr = ep.value.partition(":")
        try:
            obj = importlib.import_module(mod.strip())
            for part in (attr.strip() or "SANDBOX").split("."):
                obj = getattr(obj, part)
        except Exception as e:
            raise SandboxError(f"sandbox extension {ep.name!r} ({ep.value}) cannot be loaded: "
                               f"{type(e).__name__}: {e}") from e
        if not isinstance(obj, SandboxExtension):
            raise SandboxError(f"sandbox extension {ep.name!r} ({ep.value}) is not a chatlmp.testing.SandboxExtension")
        out.setdefault(obj.name, obj)  # one distribution seen twice on sys.path
    return [out[k] for k in sorted(out)]


def overlay_table(exts: list[SandboxExtension]) -> dict[str, str]:
    """The core's overlay table with every extension's entries; one path given two modes is refused."""
    table, owner = dict(OVERLAY), dict.fromkeys(OVERLAY, "the core")
    for x in exts:
        for rel, mode in x.overlay.items():
            if mode not in MODES:
                raise SandboxError(f"sandbox extension {x.name!r}: {rel!r} has mode {mode!r}, not one of {MODES}")
            if table.get(rel, mode) != mode:
                raise SandboxError(f"the sandbox entry {rel!r} is {table[rel]!r} for {owner[rel]} and {mode!r} for "
                                   f"sandbox extension {x.name!r}")
            table[rel], owner[rel] = mode, f"sandbox extension {x.name!r}"
    return table


def prune(root: Path) -> None:
    """Remove the sessions of runs that were killed before they could remove their own."""
    for d in root.glob(f"{PREFIX}*"):
        try:
            os.kill(int((d / "pid").read_text()), 0)
        except ProcessLookupError:
            shutil.rmtree(d, ignore_errors=True)
        except (OSError, ValueError):  # no pid yet (a session being built), or not ours to signal
            pass


def _remove(p: Path) -> None:
    if p.is_dir() and not p.is_symlink():
        shutil.rmtree(p)
    else:
        p.unlink(missing_ok=True)


def changed(roots: list[Path], since: float) -> list[str]:
    """Every file or directory under `roots` (links followed) written since `since`. ctime counts too: an overwrite
    can restore an old mtime (`cp -p`, `os.utime`, an archive's times), but nothing can set ctime."""
    out, seen = [], set()
    for root in roots:
        for d, dirs, files in os.walk(root, followlinks=True):
            real = os.path.realpath(d)
            if real in seen:
                dirs[:] = []
                continue
            seen.add(real)
            for p in [d, *(os.path.join(d, f) for f in files)]:
                try:
                    st = os.stat(p) if p == d else os.lstat(p)  # a directory reached through a link: its own times
                except OSError:
                    continue
                if max(st.st_mtime, st.st_ctime) > since:
                    out.append(p + "/" if p == d else p)
    return sorted(set(out))


class Sandbox:
    """One session's overlay: `session` (a fresh `gs-test-*` directory under `root`), its `data`, the `real_data` it
    overlays, and the real directories the leak guard watches (`watched`)."""

    def __init__(self, root: Path, real_data: Path, config=None, exts: list[SandboxExtension] | None = None):
        self.root, self.real_data, self.config = Path(root), Path(real_data), config
        self.extensions = list(exts or [])
        self.overlay = overlay_table(self.extensions)
        self.started = time.time()
        self.guard = os.environ.get("CHATLMP_LEAK_GUARD") != "0"  # read once, here, so no test can switch it off
        self.watched: list[Path] = [self.real_data]
        self.real: dict[str, Path] = {"data": self.real_data}  # the real stores by name (`watch`)
        self.made: set[Path] = set()  # the links the overlay made on purpose
        self.env: dict[str, str] = {}
        self.root.mkdir(parents=True, exist_ok=True)
        prune(self.root)
        self.session = Path(tempfile.mkdtemp(prefix=PREFIX, dir=self.root))
        (self.session / "pid").write_text(str(os.getpid()))
        self.data = self.session / "data"

    # ---- for extensions --------------------------------------------------------------------------------------------
    def watch(self, path: Path, name: str | None = None) -> None:
        """Have the leak guard watch one more real directory (a plug-in's store outside the data directory), and
        record it as `real[name]` for the tests that read the real store itself."""
        p = Path(path)
        if name:
            self.real[name] = p
        if p not in self.watched:
            self.watched.append(p)

    def link_farm(self, src: Path, dst: Path) -> bool:
        """`dst` as a directory of links to each entry of `src` (a large read-only input, such as a market
        data archive); with no `src`, or an empty one, nothing is made. Returns whether it was made."""
        children = sorted(Path(src).iterdir()) if Path(src).is_dir() else []
        if not children:
            return False
        Path(dst).mkdir(parents=True)
        for child in children:
            (Path(dst) / child.name).symlink_to(child.resolve())
            self.made.add(Path(dst) / child.name)
        return True

    # ---- building ----------------------------------------------------------------------------------------------------
    def clone(self, src: Path, dst: Path, mode: str, tries: int = 3) -> None:
        if not CLONES:
            if mode == "read":
                dst.symlink_to(src)
                self.made.add(dst)
            elif src.is_dir():
                shutil.copytree(src, dst, symlinks=True)
            else:
                shutil.copy2(src, dst)
            return
        for _ in range(tries):  # cp fails when another process deletes a file under it: retry, then fail loudly
            p = subprocess.run(["cp", "-cRp", str(src), str(dst)], capture_output=True, text=True)
            if p.returncode == 0:
                return
            _remove(dst)
            time.sleep(0.2)
        raise RuntimeError(f"could not clone {src} into the test sandbox ({tries} tries; is another process "
                           f"rewriting it?): {p.stderr.strip()[-1000:]}")

    def _overlay(self, src: Path, dst: Path, rel: str = "") -> None:
        table = self.overlay
        mode = table.get(rel, "read")
        if mode == "skip":
            return
        below = [k for k in table if not rel or k.startswith(rel + "/")]
        src = src.resolve()  # a data directory that is itself a sandbox of symlinks is cloned from what they point at
        if mode == "farm":
            dst.mkdir()
            for child in sorted(src.iterdir()) if src.is_dir() else []:
                if (child / "done").is_file():
                    (dst / child.name).symlink_to(child.resolve())
                    self.made.add(dst / child.name)
        elif mode == "fresh" or below:
            dst.mkdir(exist_ok=True)
            for child in sorted(src.iterdir()) if src.is_dir() else []:
                r = f"{rel}/{child.name}" if rel else child.name
                if mode != "fresh" or any(k == r or k.startswith(r + "/") for k in table):
                    self._overlay(child, dst / child.name, r)
        else:
            self.clone(src, dst, mode)

    def _repoint(self) -> None:
        """Point every link a clone carried into the real data directory (an absolute link) at the overlay's copy."""
        real = self.real_data
        entries = sorted(real.iterdir()) if real.is_dir() else []
        roots = sorted({(real.resolve(), self.data), *((c.resolve(), self.data / c.name) for c in entries)},
                       key=lambda r: -len(r[0].parts))
        for d, dirs, files in os.walk(self.data):
            for p in (Path(d) / n for n in dirs + files):
                if p in self.made or not p.is_symlink():
                    continue
                t = p.resolve()
                hit, mine = next(((r, m) for r, m in roots if t == r or r in t.parents), (None, None))
                if hit is not None:
                    p.unlink()
                    p.symlink_to(mine / t.relative_to(hit))

    def build(self) -> "Sandbox":
        """Build the overlay, run the extensions' `prepare`, then set the session's environment."""
        self._overlay(self.real_data, self.data)
        for rel, mode in self.overlay.items():  # the directories the app writes exist even when the real ones do not
            (self.data / rel).parent.mkdir(parents=True, exist_ok=True)
            if mode in ("fresh", "farm"):
                (self.data / rel).mkdir(exist_ok=True)
        self._repoint()
        env = {"CHATLMP_DATA": str(self.data), "CHATLMP_AGENT_DATA": str(self.session / "agent")}
        for x in self.extensions:
            if x.prepare is not None:
                env.update(x.prepare(self) or {})
        self.env = env
        os.environ.update(env)
        return self

    # ---- the leak guard --------------------------------------------------------------------------------------------
    def leaks(self) -> list[str]:
        """Every path under the watched real directories written since the session started (empty with the guard
        off)."""
        return changed(self.watched, self.started) if self.guard else []

    def remove(self) -> None:
        shutil.rmtree(self.session, ignore_errors=True)


_CURRENT: Sandbox | None = None


def current() -> Sandbox | None:
    """This process's sandbox, once `start` has built it."""
    return _CURRENT


def start(default_root: Path | None = None) -> Sandbox:
    """Build this process's sandbox (once; later calls return it). The sessions live under `CHATLMP_TEST_ROOT`, else
    `default_root`, else `.test-sandbox/` of the working directory: never `$TMPDIR`, where macOS's dirhelper deletes
    files nobody accessed for three days, every night, and a clone keeps its source's dates. Call it before anything
    imports the app."""
    global _CURRENT
    if _CURRENT is not None:
        return _CURRENT
    if "chatlmp.config" in sys.modules:
        raise SandboxError("chatlmp.config was imported before the sandbox started, so its paths name the real data: "
                           "start the sandbox first (chatlmp.testing.pytest_plugin does, on import)")
    cfg = _config()
    root = Path(os.environ.get("CHATLMP_TEST_ROOT") or default_root or Path.cwd() / ".test-sandbox")
    sb = Sandbox(root, Path(cfg.DATA), cfg, extensions())
    try:
        sb.build()
    except BaseException:
        sb.remove()
        raise
    _CURRENT = sb
    return sb
