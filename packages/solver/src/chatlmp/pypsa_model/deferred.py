"""Import PyPSA without its plotting stack.

`import pypsa` (1.2) imports matplotlib's pyplot (`pypsa.common`) and, through `pypsa.plot`, seaborn, plotly and
matplotlib's artists, though no solve or model build here ever plots. That is about a third of the import, and in a
new home directory matplotlib first builds its font cache (seconds; on macOS it runs `system_profiler`). So while
PyPSA is imported, `matplotlib`, `matplotlib.pyplot` and `matplotlib.colors` are stand-ins that load the real module
on the first attribute anyone reads (PyPSA itself reads them only inside its plotting functions), and the four names
core PyPSA takes from `pypsa.plot` (`PlotAccessor`, `explore`, `StatisticPlotter`, `StatisticInteractivePlotter`) are
light classes that import the real plotting package when used. Plotting a network still works; it just pays its own
import then. Anything that goes wrong falls back to a plain `import pypsa` (`tests/test_startup.py` holds both).
"""
from __future__ import annotations

import importlib
import importlib.machinery
import sys
import threading
import types

_LOCK = threading.RLock()
BEFORE_MATPLOTLIB: list = []  # callables run once, just before the real matplotlib loads (its cache directory)
MPL = ("matplotlib", "matplotlib.pyplot", "matplotlib.colors")
PLOT = ("pypsa.plot", "pypsa.plot.accessor", "pypsa.plot.maps", "pypsa.plot.statistics",
        "pypsa.plot.statistics.plotter")


class Deferred(types.ModuleType):
    """A module that is not imported yet: reading any attribute (`__path__` included, so a submodule import works too)
    imports the real one, which replaces it in `sys.modules`."""

    def __getattr__(self, attr):
        if attr.startswith("__") and attr not in ("__path__", "__file__", "__all__", "__version__"):
            raise AttributeError(attr)
        return getattr(real(self.__name__), attr)


def real(name: str):
    """The real module `name`, after dropping every stand-in (matplotlib's and `pypsa.plot`'s)."""
    with _LOCK:
        for k in [k for k, v in sys.modules.items() if isinstance(v, Deferred) or getattr(v, "_gs_stand_in", False)]:
            del sys.modules[k]
        _prepare()
        return importlib.import_module(name)


def _prepare() -> None:
    while BEFORE_MATPLOTLIB:
        BEFORE_MATPLOTLIB.pop(0)()


def _spec(name: str):
    """The module's import spec, found without running it, so `importlib.util.find_spec` checks still answer."""
    parent, _, _ = name.rpartition(".")
    if not parent:
        return importlib.machinery.PathFinder.find_spec(name)
    ps = _spec(parent)
    return importlib.machinery.PathFinder.find_spec(name, ps.submodule_search_locations) if ps else None


def _stand_in(name: str, **attrs) -> types.ModuleType:
    m = types.ModuleType(name)
    m._gs_stand_in = True
    m.__dict__.update(attrs)
    sys.modules[name] = m
    return m


class PlotAccessor:
    """`n.plot`: the real accessor, built on first use."""

    def __init__(self, n):
        self._n = n

    def _real(self):
        return real("pypsa.plot.accessor").PlotAccessor(self._n)

    def __getattr__(self, attr):
        if attr.startswith("_"):  # copy and pickle look up `__deepcopy__`, `_n` … before `__init__` ran
            raise AttributeError(attr)
        return getattr(self._real(), attr)

    def __call__(self, *args, **kwargs):
        return self._real()(*args, **kwargs)


def explore(*args, **kwargs):
    return real("pypsa.plot.maps").explore(*args, **kwargs)


class _Plotter:
    """A statistics method's `.plot` / `.iplot`: the real plotter, built on first use."""

    _cls = ""

    def __init__(self, **kwargs):
        self._kwargs = kwargs

    def _real(self):
        return getattr(real("pypsa.plot.statistics.plotter"), self._cls)(**self._kwargs)

    def __getattr__(self, attr):
        if attr.startswith("_"):
            raise AttributeError(attr)
        return getattr(self._real(), attr)

    def __call__(self, *args, **kwargs):
        return self._real()(*args, **kwargs)


class StatisticPlotter(_Plotter):
    _cls = "StatisticPlotter"


class StatisticInteractivePlotter(_Plotter):
    _cls = "StatisticInteractivePlotter"


def import_pypsa():
    """`import pypsa` with the plotting stack deferred (a plain import when PyPSA or matplotlib is already loaded).

    Only a finished import is handed out: `sys.modules` holds the module from the moment its import starts, so a
    caller arriving mid-import (a threaded server's second call) waits for it rather than take a half-initialised
    module (`module 'pypsa' has no attribute 'Network'`)."""
    mod = sys.modules.get("pypsa")
    if mod is not None and not getattr(mod.__spec__, "_initializing", True):
        return mod
    with _LOCK:
        if "pypsa" in sys.modules:  # imported, or being imported outside this lock: the import system waits for it
            return importlib.import_module("pypsa")
        if any(m in sys.modules for m in (*MPL, *PLOT)):  # someone imported them already: nothing to defer
            _prepare()
            return importlib.import_module("pypsa")
        try:
            for name in MPL:
                mod = Deferred(name)
                mod.__spec__ = _spec(name)
                sys.modules[name] = mod
            sys.modules["matplotlib"].pyplot = sys.modules["matplotlib.pyplot"]
            sys.modules["matplotlib"].colors = sys.modules["matplotlib.colors"]
            _stand_in("pypsa.plot")
            _stand_in("pypsa.plot.accessor", PlotAccessor=PlotAccessor)
            _stand_in("pypsa.plot.maps", explore=explore)
            _stand_in("pypsa.plot.statistics")
            _stand_in("pypsa.plot.statistics.plotter", StatisticPlotter=StatisticPlotter,
                      StatisticInteractivePlotter=StatisticInteractivePlotter)
            return importlib.import_module("pypsa")
        except Exception:  # another PyPSA than the one these stand-ins were written for: import it as it is
            for k in [k for k in sys.modules if k == "pypsa" or k.startswith("pypsa.") or k in MPL]:
                del sys.modules[k]
            _prepare()
            return importlib.import_module("pypsa")
