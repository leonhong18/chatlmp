"""The case model as a `pypsa.Network` (docs/pypsa.md).

- `build.network_from_case` / `network_from_arrays`: the one native builder (never pandapower's bridge, never PyPSA's
  pypower or pandapower importers), with the unit and naming conventions in `build.py`'s docstring.
- `view.View`: the MATPOWER-layout arrays (a `model.case.Case`) every kernel takes, derived from the frames once per
  network version.
- `fingerprint.network_fingerprint`: the content address of a network (static frames plus `n.meta["gs"]`).
- `io.save` / `io.load`: netCDF plus a sidecar for the large non-tabular metadata.
- `solve`: `dc`, `ac` and `opf` through PyPSA's `lpf`, `pf` (inside the PV→PQ outer loop) and `optimize` (with
  soft branch limits), results into the network's frames.

PyPSA is imported lazily, inside the functions that need it: importing this package costs nothing, so discovery
paths (`chatlmp commands`, `schema`, `guide`, `doctor`, `jobs`) never pay PyPSA's import (tests/test_startup.py).
"""
from __future__ import annotations

PYPSA_REQUIREMENT = ">=1.2,<1.3"
_FORK_GUARD: list = []


def pypsa():
    """The `pypsa` module, imported on first use, with its and linopy's log chatter kept off stderr, PROJ made
    fork-safe (`_guard_proj_fork`) and its network requests off: reading a network file otherwise asks api.github.com
    for PyPSA's latest release (no timeout), and the app reaches nothing beyond this machine (docs/security.md)."""
    import logging

    from . import deferred

    if not _FORK_GUARD:  # matplotlib's cache directory, set only if something plots (a solve never loads it)
        deferred.BEFORE_MATPLOTLIB.append(_matplotlib_cache)
    logging.getLogger("matplotlib").setLevel(logging.ERROR)  # "building the font cache" on a first run
    _pypsa = deferred.import_pypsa()
    _pypsa.options.general.allow_network_requests = False  # every call: something may have turned it back on

    if not _FORK_GUARD:
        import warnings

        for name in ("pypsa", "linopy"):
            logging.getLogger(name).setLevel(logging.ERROR)
        # once per process, scoped to the library's own warnings (FutureWarning and DeprecationWarning raised in
        # PyPSA, linopy and xarray): the agent contract keeps stderr clean on JSON paths
        for cat in (FutureWarning, DeprecationWarning):
            warnings.filterwarnings("ignore", category=cat, module=r"(pypsa|linopy|xarray)(\..*)?$")
        _route_kirchhoff()
        _FORK_GUARD.append(_guard_proj_fork())
    return _pypsa


def _writable(d, private: bool = False) -> bool:
    """Whether `d` can be written; `private`: it is also this user's own, mode 0700 (a shared temp directory where
    another user could have made it first and planted a matplotlibrc)."""
    import os
    import stat
    import tempfile

    try:
        d.mkdir(parents=True, exist_ok=True, mode=0o700 if private else 0o777)
        if private and hasattr(os, "getuid"):
            st = d.lstat()
            if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
                return False
        with tempfile.NamedTemporaryFile(dir=d):
            return True
    except OSError:
        return False


def _matplotlib_cache() -> None:
    """Give matplotlib a cache directory it can keep, for when something does plot (a solve never loads matplotlib:
    `deferred.py`). With a read-only or sandboxed home, matplotlib makes a new temporary directory in every process
    and rebuilds its font cache there (seconds; on macOS it runs `system_profiler`), with a warning on stderr.
    `MPLCONFIGDIR` set by the user, or a writable default, is left alone; otherwise the first writable of the
    platform's user cache directory, the data directory's `cache/` and a per-user temporary directory (this user's
    own, mode 0700) is used."""
    import os
    import sys
    import tempfile
    from pathlib import Path

    if os.environ.get("MPLCONFIGDIR"):
        return
    home = Path.home()
    default = (home / ".matplotlib" if sys.platform == "darwin"
               else Path(os.environ.get("XDG_CACHE_HOME") or home / ".cache") / "matplotlib")
    if _writable(default):
        return
    from platformdirs import user_cache_dir

    from .. import brand, config

    for d, private in ((Path(user_cache_dir(brand.COMMAND, appauthor=False)) / "matplotlib", False),
                       (config.CACHE_DIR / "matplotlib", False),
                       (Path(tempfile.gettempdir()) / f"{brand.COMMAND}-matplotlib-"
                        f"{os.getuid() if hasattr(os, 'getuid') else 0}", True)):
        if _writable(d, private):
            os.environ["MPLCONFIGDIR"] = str(d)  # pool workers inherit it
            return


def _route_kirchhoff() -> None:
    """The LOPF's KVL step for Chat LMP's solve copies: `create_model` calls `define_kirchhoff_voltage_constraints`
    from `pypsa.optimization.optimize`'s namespace; a network marked `_gs_sparse_kvl` gets the same rows from
    `topology.kirchhoff` (sparse, phase shifts on the right-hand side), every other network PyPSA's own function."""
    import pypsa.optimization.optimize as opt

    own = opt.define_kirchhoff_voltage_constraints
    if getattr(own, "_gs_router", False):
        return

    def define_kirchhoff_voltage_constraints(n, sns):
        if getattr(n, "_gs_sparse_kvl", False):
            from .topology import kirchhoff

            return kirchhoff(n, sns)
        return own(n, sns)

    define_kirchhoff_voltage_constraints._gs_router = True
    opt.define_kirchhoff_voltage_constraints = define_kirchhoff_voltage_constraints


def _libproj() -> str | None:
    """The PROJ library pyproj bundles (macOS wheels: `pyproj/.dylibs`, Linux: `pyproj.libs`), found without importing
    pyproj; None for a conda or system PROJ."""
    import glob
    import importlib.util
    import os

    spec = importlib.util.find_spec("pyproj")
    if spec is None or not spec.submodule_search_locations:
        return None
    base = list(spec.submodule_search_locations)[0]
    libs = sorted(glob.glob(os.path.join(base, ".dylibs", "libproj*"))
                  + glob.glob(os.path.join(os.path.dirname(base), "pyproj.libs", "libproj*")))
    return libs[0] if libs else None


def fork_guard_status() -> dict:
    """For `chatlmp doctor`: whether the PROJ fork guard can be installed (the bundled PROJ was found) and, once
    this process has built a Network, whether it was. A discovery process such as `doctor` builds none, so it says
    when the guard goes in instead of reporting an `installed` it cannot know. Imports neither PyPSA nor pyproj."""
    lib = _libproj()
    out = {"available": lib is not None, "libproj": lib}
    if _FORK_GUARD:
        return {"installed": _FORK_GUARD[0], **out}
    return {**out, "installs": "in each process, on the first Network it builds (solves, jobs, pool workers)"}


def _guard_proj_fork() -> bool:
    """Empty PROJ's database cache before every fork of this process.

    Every `pypsa.Network` sets a CRS (`pyproj.CRS.from_epsg(4326)`), which opens PROJ's `proj.db` and makes PROJ
    register a fork handler that closes its cached SQLite handles in the child. On macOS that close can log through
    `os_log`, which crashes (SIGSEGV) in the child of a multithreaded process before it execs: an agent job's runner
    or a worker of the process pool died that way, silently and intermittently, once its parent had built a
    Network. `proj_cleanup` (a `void(void)` C function, PROJ's own) registered as a `pthread_atfork` *prepare*
    handler empties the cache in the parent just before the fork, so the child has nothing to close.

    `proj_cleanup` is PROJ's process-termination API: it clears every global cache (init files, grids, file chunks)
    and ends with `pj_clear_sqlite_cache` (PROJ 9.8.1, `factory.cpp`), and here it runs in the forking thread while
    other threads may hold PROJ objects. The exposure is small because this project uses PROJ only for the
    `CRS.from_epsg(4326)` every Network makes: no grids, no init files, no transformations; live `DatabaseContext`s
    keep their SQLite handles (shared pointers), and the next CRS reopens the cache. Returns whether the guard is in
    place; when it cannot be (no bundled PROJ), it says so once on the log, since the crash would then be back."""
    import ctypes
    import logging

    lib = _libproj()
    if lib is None:
        logging.getLogger(__name__).warning(
            "no bundled PROJ library found next to pyproj: the fork guard is off, so a child process started after a "
            "pypsa.Network was built may crash (docs/pypsa.md)")
        return False
    try:
        proj = ctypes.CDLL(lib)  # the copy pyproj already loaded
        libc = ctypes.CDLL(None)
        handler = ctypes.cast(proj.proj_cleanup, ctypes.c_void_p)
        try:
            register, args = libc.pthread_atfork, (handler, None, None)
        except AttributeError:  # glibc links pthread_atfork into each caller (libc_nonshared.a) and exports what it
            register, args = libc.__register_atfork, (handler, None, None, None)  # calls, plus a DSO handle (none)
        register.argtypes = [ctypes.c_void_p] * len(args)
        register.restype = ctypes.c_int
        ok = register(*args) == 0
    except (OSError, AttributeError) as e:
        ok, why = False, str(e)
    else:
        why = f"{register.__name__} refused the handler"
    if not ok:
        logging.getLogger(__name__).warning(f"the PROJ fork guard could not be installed ({why}): a child process "
                                            "started after a pypsa.Network was built may crash (docs/pypsa.md)")
    return ok


def pypsa_version() -> str:
    from importlib.metadata import version

    return version("pypsa")
