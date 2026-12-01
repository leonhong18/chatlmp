"""The e2e sandbox: a data directory of its own for the dev servers the smoke test drives, and the guard that holds a
run to it (docs/testing.md, "The e2e sandbox").

The pytest leak guard (tests/conftest.py) cannot see what the dev servers write: they own their data directory. So
the smoke test checks the servers instead. `Guard(url)`, which `smoke.run()` opens before anything else, asks the API
where it keeps state (GET /api/agent `stores`: its data, its agents' runs and each plug-in's own stores, which the
plug-in names through `Plugin.agent_info`), and runs only on proof that they are a sandbox:
- the data directory is one `make` built (its `sandbox.json`, beside it, names it), or one the person running the
  smoke names as disposable in `CHATLMP_E2E_SANDBOX` (`os.pathsep`-separated; a CI runner's fresh directory);
- every other store is inside that sandbox;
- nothing in them links out of the sandbox (a write through a link lands where it points), and no file in them has a
  second hard link;
- and, as a second check, none of them is or lies inside a protected directory: the real stores (each store the app
  resolves without this shell's overrides, through the per-user settings file, and the platform's default data
  directory), a sandbox's source, and each path in `CHATLMP_SHARED_DATA`.

What a fresh sandbox starts empty, what it keeps and which variables point the plug-ins' stores into it come from the
app too (`plugins.layout()`, GET /api/agent `sandbox`), with every installed plug-in's part (its `Plugin.state`). So
run this module and the smoke in the environment the servers run in: with a plug-in installed, its stores are
protected and sandboxed too; without it, they are not known here.

When the run ends, `Guard.leaks()` lists every path under a protected directory written since the guard opened (mtime
or ctime, as the pytest guard), and the run fails on any; a run that raises prints them on its way out.
`CHATLMP_LEAK_GUARD=0` skips that after-run check for a run that another process's writes would fail; the checks
before the run always apply.

    uv run python tests/e2e/sandbox.py make .test-sandbox/e2e    # clone the data directory, print the env to export
    uv run python tests/e2e/sandbox.py check                      # the running servers' directories, and the verdict
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import chatlmp  # noqa: F401  only moves the variables' earlier names to the new ones (legacy.py); binds no path

ROOT = Path(__file__).resolve().parents[2]
MARKER = "sandbox.json"  # beside the sandbox's data/: {"data": that directory, "source": the one it was made from}
OPT_IN = "CHATLMP_E2E_SANDBOX"
CLONES = sys.platform == "darwin"


class SandboxError(RuntimeError):
    pass


# Where the app keeps state, and how a sandbox lays it out, as a fresh process finds them: with every installed plug-in
# (CHATLMP_PLUGINS dropped: a sandbox protects what is on disk, whatever one run loads). A subprocess: importing
# `chatlmp` here would bind this process's paths.
_REAL = """import json
from platformdirs import user_data_dir
from chatlmp import brand, legacy, plugins
print(json.dumps({"stores": plugins.stores(), "layout": plugins.layout(),
                  "defaults": [user_data_dir(brand.COMMAND, appauthor=False),
                               user_data_dir(legacy.LEGACY_COMMAND, appauthor=False)]}))
"""
OVERRIDES = ("CHATLMP_DATA", "CHATLMP_AGENT_DATA")  # with every store variable of the layout (`overrides`)


def _app(drop: tuple[str, ...] = ()) -> dict:
    env = {k: v for k, v in os.environ.items() if k not in drop and k != "CHATLMP_PLUGINS"}
    out = subprocess.run([sys.executable, "-c", _REAL], env=env, cwd=ROOT, capture_output=True, text=True, check=True)
    return json.loads(out.stdout.strip().splitlines()[-1])


def layout() -> dict:
    """What a fresh sandbox starts empty (`fresh`), what it keeps below those (`keep`), and the variable that points
    each plug-in store into it (`env`: variable → path in the sandbox's data directory): `plugins.layout()`."""
    return _app()["layout"]


def overrides(lay: dict | None = None) -> tuple[str, ...]:
    """The variables that move a store: the data directory's, the agent store's and every plug-in store's."""
    return OVERRIDES + tuple((lay if lay is not None else layout())["env"])


def default_data() -> Path:
    """The data directory the app uses when this shell does not point it elsewhere: the settings file's
    `CHATLMP_DATA`, else the platform's per-user data directory."""
    return Path(_app(("CHATLMP_DATA",))["stores"]["data"])


def _real_stores(drop: tuple[str, ...]) -> list[Path]:
    a = _app(drop)
    return [Path(p) for p in (*a["stores"].values(), *a["defaults"])]


def real_stores() -> list[Path]:
    """Every store the real data may live in: each store the app resolves with this shell's overrides removed (the
    data directory, the agent store and every plug-in store), through the settings file this shell names and through
    the per-user default settings file (a shell that turned the settings file off still has its real data where that
    file says), plus the platform's default data directory under the current name and the earlier one (legacy.py)."""
    drop = overrides()
    out = _real_stores(drop)
    if "CHATLMP_SETTINGS" in os.environ:
        out += _real_stores(drop + ("CHATLMP_SETTINGS",))
    return out


def protected(data: Path | None = None) -> list[Path]:
    """The directories no e2e run may write: the real stores (`real_stores`), the source of the sandbox at `data` (if
    it is one), and `CHATLMP_SHARED_DATA`."""
    out = real_stores()
    marker = data.parent / MARKER if data is not None else None
    if marker is not None and marker.is_file():
        out.append(Path(json.loads(marker.read_text())["source"]))
    out += [Path(p) for p in os.environ.get("CHATLMP_SHARED_DATA", "").split(os.pathsep) if p]
    seen, uniq = set(), []
    for p in out:
        r = Path(os.path.realpath(p))
        if r not in seen:
            seen.add(r)
            uniq.append(r)
    return uniq


def _inside(p: Path, roots: list[Path]) -> Path | None:
    r = Path(os.path.realpath(p))
    return next((q for q in roots if r == q or q in r.parents), None)


def _real(p) -> Path:
    return Path(os.path.realpath(p))


def sandbox_root(data: Path) -> Path | None:
    """The sandbox the data directory `data` belongs to, by proof (None: no proof): the folder holding the
    `sandbox.json` that `make` wrote naming `data`, or `data` itself when `CHATLMP_E2E_SANDBOX` names it."""
    data = _real(data)
    marker = data.parent / MARKER
    try:
        named = json.loads(marker.read_text()).get("data") if marker.is_file() else None
    except (OSError, ValueError, AttributeError):
        named = None
    if named and _real(named) == data:
        return data.parent
    if any(_real(p) == data for p in os.environ.get(OPT_IN, "").split(os.pathsep) if p):
        return data
    return None


def escapes(dirs: list[Path], root: Path) -> list[str]:
    """Every symlink under `dirs` that resolves outside `root`, and every regular file there with a second hard link
    (whose other name may be anywhere)."""
    out, seen = [], set()
    for top in dirs:
        for d, sub, files in os.walk(top):
            if _real(d) in seen:
                sub[:] = []
                continue
            seen.add(_real(d))
            for name in sub + files:
                p = Path(d) / name
                if p.is_symlink():
                    if _inside(p, [root]) is None:
                        out.append(f"{p} links out of the sandbox, to {os.path.realpath(p)}")
                elif name in files:
                    try:
                        if os.lstat(p).st_nlink > 1:
                            out.append(f"{p} has another hard link (it may be shared data under another name)")
                    except OSError:
                        pass
    return sorted(set(out))


def preflight(server: dict, roots: list[Path]) -> list[str]:
    """Why the servers at hand may not be driven by an e2e run (empty: they may)."""
    out = []
    for key in server:
        if not server.get(key):
            out.append(f"the API does not report its {key} directory (GET /api/agent): restart it from this checkout")
            continue
        hit = _inside(Path(server[key]), roots)
        if hit is not None:
            out.append(f"the servers' {key} directory {server[key]} is protected shared data ({hit})")
    if out or not server.get("data"):
        return out
    data = Path(server["data"])
    root = sandbox_root(data)
    if root is None:
        return [f"the servers' data directory {data} is not a sandbox: no `{MARKER}` beside it names it, and "
                f"{OPT_IN} does not name it"]
    dirs = [data]
    for key in (k for k in server if k != "data"):
        if _inside(Path(server[key]), [root]) is None:
            out.append(f"the servers' {key} directory {server[key]} is outside their sandbox {root}")
        else:
            dirs.append(Path(server[key]))
    existing = [d for d in dirs if d.is_dir()]
    return out + escapes(existing, root)[:20]


def changed(roots: list[Path], since: float) -> list[str]:
    """Every file or directory under `roots` written since `since` (mtime or ctime: an overwrite can restore an old
    mtime, nothing can set ctime). Links are not followed: a link's target is walked where it lives."""
    out = []
    for root in roots:
        for d, _dirs, files in os.walk(root):
            for p in [d, *(os.path.join(d, f) for f in files)]:
                try:
                    st = os.lstat(p)
                except OSError:
                    continue
                if max(st.st_mtime, st.st_ctime) > since:
                    out.append(p + "/" if p == d else p)
    return sorted(set(out))


def server_dirs(url: str) -> dict:
    """Every store the servers keep state in, by name (GET /api/agent `stores`; `data` first). Servers that do not list
    their stores are refused: they predate the list, so they may keep state in a store no check here would see."""
    with urllib.request.urlopen(f"{url}/api/agent", timeout=30) as r:
        a = json.loads(r.read())
    if not isinstance(a.get("stores"), list):
        raise SandboxError("refusing to run the e2e smoke: the API does not list where it keeps state (GET /api/agent "
                           "`stores`); restart the dev servers from this checkout")
    keys = ["data", *(k for k in a["stores"] if k != "data")]
    return {k: a.get(k) for k in keys}


class Guard:
    """Holds one e2e run to its sandbox: raises `SandboxError` at once if the servers are not in one, and lists what
    the run wrote outside it when it ends (`leaks`)."""

    def __init__(self, url: str, server: dict | None = None, roots: list[Path] | None = None):
        self.started = time.time()
        self.check = os.environ.get("CHATLMP_LEAK_GUARD") != "0"
        self.server = server if server is not None else server_dirs(url)
        self.roots = roots if roots is not None else protected(Path(self.server["data"]) if self.server.get("data") else None)
        problems = preflight(self.server, self.roots)
        if problems:
            raise SandboxError("refusing to run the e2e smoke against shared data:\n  " + "\n  ".join(problems) +
                               "\nStart the dev servers on a sandbox (docs/testing.md, \"The e2e sandbox\"): "
                               "`uv run python tests/e2e/sandbox.py make <dir>` prints the environment to start them with.")

    def leaks(self) -> list[str]:
        return changed(self.roots, self.started) if self.check else []

    def __enter__(self) -> "Guard":
        return self

    def __exit__(self, kind, err, tb) -> bool:
        """A run that raises (a wait timing out, a crashed browser) still names what it wrote outside the sandbox."""
        if kind is not None:
            leaked = self.leaks()
            if leaked:
                sys.stderr.write(f"the run wrote outside its sandbox ({len(leaked)} paths):\n  " +
                                 "\n  ".join(leaked[:50]) + "\n")
        return False


# ---- making a sandbox -------------------------------------------------------------------------------------------------
def _clone(src: Path, dst: Path) -> None:
    if CLONES:  # APFS copy-on-write: instant, no extra space; a write lands in the clone only
        subprocess.run(["cp", "-cRp", str(src), str(dst)], check=True, capture_output=True)
    elif src.is_dir() and not src.is_symlink():
        shutil.copytree(src, dst, symlinks=True)
    else:
        shutil.copy2(src, dst, follow_symlinks=False)


def _repoint(data: Path, source: Path) -> None:
    """Point every link the clones carried into `source` (an absolute link) at the sandbox's own copy."""
    for d, dirs, files in os.walk(data):
        for name in dirs + files:
            p = Path(d) / name
            if p.is_symlink() and _inside(p, [source]) is not None:
                target = data / Path(os.path.realpath(p)).relative_to(source)
                p.unlink()
                p.symlink_to(target)


def make(dest: Path, source: Path, lay: dict | None = None) -> dict:
    """Clone `source` (a data directory) into `dest/data`: everything is a copy-on-write clone (never a link, so no write
    reaches the source; a link the clones carry into the source is re-pointed at the clone), the layout's `fresh`
    directories start empty (`uploads`, `runs` and each plug-in's state directories) apart from its `keep` entries (a
    plug-in's inputs below them, cloned all the same), and `dest/sandbox.json` names the source so the guard protects
    it. `lay` is `layout()` unless given. Returns the environment to start the dev servers with."""
    lay = lay if lay is not None else layout()
    fresh, keep = tuple(lay["fresh"]), tuple(lay["keep"])
    dest, source = Path(os.path.abspath(dest)), Path(os.path.realpath(source))
    data = dest / "data"
    if _inside(dest, [source]) is not None:
        raise SandboxError(f"{dest} is inside the data directory it would clone ({source})")
    if data.exists():
        raise SandboxError(f"{data} exists: remove it, or start the servers on it as it is")
    if not (source / "cases").is_dir():
        raise SandboxError(f"{source} is not a data directory (no cases/)")
    data.mkdir(parents=True)
    for child in sorted(source.iterdir()):
        if child.name in fresh:
            (data / child.name).mkdir()
        else:
            _clone(child, data / child.name)
    for rel in fresh:
        (data / rel).mkdir(parents=True, exist_ok=True)
    for rel in keep:
        if (source / rel).exists():
            _clone(source / rel, data / rel)
    _repoint(data, source)
    (dest / MARKER).write_text(json.dumps({"data": str(data), "source": str(source),
                                           "made": time.strftime("%Y-%m-%dT%H:%M:%S")}) + "\n")
    return {"CHATLMP_DATA": str(data), "CHATLMP_AGENT_DATA": str(data),
            **{var: str(data / rel) for var, rel in lay["env"].items()}}


def main(argv: list[str]) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="tests/e2e/sandbox.py", description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog="examples:\n  uv run python tests/e2e/sandbox.py make .test-sandbox/e2e\n"
                                        "  uv run python tests/e2e/sandbox.py check")
    sub = ap.add_subparsers(dest="cmd", required=True)
    mk = sub.add_parser("make", help="clone a data directory into DEST/data and print the environment for scripts/dev")
    mk.add_argument("dest")
    mk.add_argument("--from", dest="source", default=None, help="the data directory to clone (default: the app's own)")
    sub.add_parser("check", help="ask the running servers (CHATLMP_UI_URL) where they write, and whether an e2e "
                                 "run may drive them")
    a = ap.parse_args(argv)
    if a.cmd == "make":
        try:
            env = make(Path(a.dest), Path(a.source) if a.source else default_data())
        except SandboxError as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
        for k, v in env.items():
            print(f"export {k}={v}")
        return 0
    url = os.environ.get("CHATLMP_UI_URL", "http://127.0.0.1:5180")
    try:
        g = Guard(url)
    except OSError as e:
        print(f"no servers answer at {url} ({e}): start scripts/dev, or set CHATLMP_UI_URL", file=sys.stderr)
        return 1
    except SandboxError as e:
        print(e, file=sys.stderr)
        return 1
    print(json.dumps({"server": g.server, "protected": [str(p) for p in g.roots], "ok": True}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
