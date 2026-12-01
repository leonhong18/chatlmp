"""Startup budget: discovery never imports PyPSA.

`import pypsa` costs several times today's whole CLI import (8-16 s against 4 s under a machine load of 75), so the commands an agent runs to find its way (`commands`, `schema`, `edits`, `cases list|show`,
`jobs list`, every `--help`, and `guide`/`doctor` once registered) must not pay it: PyPSA is imported lazily, inside
the model loader (`pypsa_model.pypsa()`). Each command runs in a fresh interpreter; the budget is the modules it may
not import (deterministic) and a wall-clock ceiling that only a gross regression breaks.
"""
import json
import os
import subprocess
import sys

import pytest

from chatlmp.agent.ops import registry

FORBIDDEN = ("pypsa", "linopy", "xarray", "netCDF4")
WALL_S = 8.0
SNIPPET = """
import contextlib, io, json, sys, time
t0 = time.perf_counter()
from chatlmp.agent.cli import main
with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
    code = main({argv!r})
print(json.dumps({{"code": code, "s": time.perf_counter() - t0, "loaded": [m for m in {forbidden!r} if m in sys.modules]}}))
"""

PATHS = [["commands"], ["schema", "dc"], ["schema", "opf"], ["edits"], ["cases", "list"], ["cases", "show", "ieee118"],
         ["jobs", "list"], ["dc", "--help"], ["ac", "--help"], ["opf", "--help"], ["--help"]]
PATHS += [[name] for name in ("guide", "doctor") if name in registry()]


@pytest.mark.parametrize("argv", PATHS, ids=[" ".join(a) for a in PATHS])
def test_discovery_never_imports_pypsa(argv, tmp_path):
    code = SNIPPET.format(argv=argv, forbidden=FORBIDDEN)
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120,
                         env={**os.environ, "CHATLMP_AGENT_DATA": str(tmp_path)})
    assert out.returncode == 0, out.stderr[-2000:]
    doc = json.loads(out.stdout.strip().splitlines()[-1])
    assert doc["loaded"] == [], f"{' '.join(argv)} imported {doc['loaded']}"
    assert doc["s"] < WALL_S, f"{' '.join(argv)} took {doc['s']:.1f} s"


def test_the_model_loader_does_import_it():
    """The other side of the contract: a solve does load PyPSA (lazily, on first use)."""
    code = ("import sys; from chatlmp.pypsa_model import build, view, solve, io, fingerprint;"
            "a = 'pypsa' in sys.modules; from chatlmp.pypsa_model import pypsa; pypsa();"
            "print(a, 'pypsa' in sys.modules)")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)
    assert out.stdout.split() == ["False", "True"], out.stderr[-2000:]


def test_matplotlib_keeps_its_font_cache_under_a_read_only_home(tmp_path):
    """PyPSA imports pyplot, which loads matplotlib's font list. With a home it cannot write (an agent's sandbox),
    matplotlib makes a new temporary directory in every process and rebuilds the font cache there: seconds per call
    and a warning on stderr. The model loader points it at a directory that persists instead."""
    home = tmp_path / "home"
    home.mkdir()
    home.chmod(0o555)
    cache = tmp_path / "data-cache"
    code = ("import os; from chatlmp.pypsa_model import _matplotlib_cache; _matplotlib_cache();"
            "print(os.environ.get('MPLCONFIGDIR', ''))")
    env = {k: v for k, v in os.environ.items() if k not in ("MPLCONFIGDIR", "XDG_CACHE_HOME")}
    try:
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120,
                             env={**env, "HOME": str(home), "CHATLMP_SETTINGS": ""})
    finally:
        home.chmod(0o755)
    assert out.returncode == 0, out.stderr[-2000:]
    chosen = out.stdout.strip()
    assert chosen and not chosen.startswith(str(home)), chosen
    assert os.access(chosen, os.W_OK)
    # a user's own setting is never overridden
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120,
                         env={**env, "MPLCONFIGDIR": str(cache)})
    assert out.stdout.strip() == str(cache)


SOLVE = """
import json, sys
from chatlmp.agent.cli import main
code = main(["dc", "--case", "ieee118", "--no-cache"])
from chatlmp.pypsa_model.deferred import Deferred
real = [m for m, v in sys.modules.items() if m.split(".")[0] in ("matplotlib", "seaborn", "plotly")
        and not isinstance(v, Deferred)]
print(json.dumps({"code": code, "real": real}))
"""


@pytest.mark.cases("ieee118")
def test_a_solve_never_loads_the_plotting_stack(tmp_path):
    """PyPSA imports pyplot, seaborn and plotly, and a new home first builds matplotlib's font cache (about 8 s): a
    solve plots nothing, so none of it loads (`pypsa_model/deferred.py`), and stderr stays empty."""
    home = tmp_path / "home"
    home.mkdir()
    env = {k: v for k, v in os.environ.items() if k not in ("MPLCONFIGDIR", "XDG_CACHE_HOME")}
    out = subprocess.run([sys.executable, "-c", SOLVE], capture_output=True, text=True, timeout=300,
                         env={**env, "HOME": str(home), "CHATLMP_AGENT_DATA": str(tmp_path / "agent")})
    doc = json.loads(out.stdout.strip().splitlines()[-1])
    assert doc == {"code": 0, "real": []}, out.stderr[-2000:]
    assert "matplotlib" not in out.stderr.lower()


def test_plotting_still_works_after_a_deferred_import():
    """A plot (or any later import of matplotlib) gets the real modules."""
    code = ("import sys; from chatlmp.pypsa_model import pypsa; P = pypsa(); n = P.Network(); n.add('Bus', 'a');"
            "import matplotlib.cm, importlib.util; from matplotlib import colors;"
            "print(type(sys.modules['matplotlib']).__name__, colors.to_hex('red'), callable(n.plot.map),"
            "importlib.util.find_spec('matplotlib') is not None)")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=300,
                         env={**os.environ, "MPLBACKEND": "Agg"})
    assert out.stdout.split() == ["module", "#ff0000", "True", "True"], out.stderr[-2000:]


def test_a_network_with_deferred_plotting_copies_and_pickles():
    """The OPF's solve copy deep-copies the Network, accessor included: the stand-in must copy like the real one."""
    code = ("import copy, pickle; from chatlmp.pypsa_model import pypsa; P = pypsa(); n = P.Network();"
            "n.add('Bus', 'a'); m = copy.deepcopy(n); k = pickle.loads(pickle.dumps(n)); c = n.copy();"
            "print(len(m.buses), len(k.buses), len(c.buses))")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=300)
    assert out.stdout.split() == ["1", "1", "1"], out.stderr[-2000:]


MID_IMPORT = """
import json, sys, threading, time
from chatlmp.pypsa_model import deferred, pypsa

N = int(sys.argv[1])
paused, entered, got = threading.Event(), [], []


def loaded(name):
    m = sys.modules.get(name)
    return m is not None and not getattr(m.__spec__, "_initializing", True)


class Pause:  # holds the first import mid-way: `pypsa` in sys.modules without `Network`, its dependencies loaded
    done = False

    def find_spec(self, name, path=None, target=None):
        p = sys.modules.get("pypsa")
        if not Pause.done and p is not None and not hasattr(p, "Network") and loaded("pypsa.optimization.optimize"):
            Pause.done = True
            paused.set()
            end = time.time() + 60
            while len(entered) < N and time.time() < end:  # every later caller has asked for the module
                time.sleep(0.01)
            end = time.time() + 2
            while len(got) < N and time.time() < end:  # a caller handed the module early has it by now
                time.sleep(0.01)
        return None


sys.meta_path.insert(0, Pause())
first = threading.Thread(target=pypsa)
first.start()
assert paused.wait(120), "the import never reached the pause"
barrier = threading.Barrier(N)


def late():
    barrier.wait()
    entered.append(1)
    got.append(hasattr(deferred.import_pypsa(), "Network"))


ts = [threading.Thread(target=late) for _ in range(N)]
[t.start() for t in ts]
[t.join(120) for t in ts]
first.join(120)
print(json.dumps({"complete": sum(got), "half": len(got) - sum(got)}))
"""


def test_a_caller_arriving_mid_import_gets_the_finished_module():
    """`import_pypsa` used to hand out `sys.modules["pypsa"]` without its lock, so a call that arrived while another
    thread was importing it (a threaded MCP server's first calls) got a half-initialised module and failed with
    `module 'pypsa' has no attribute 'Network'`. The first import is held mid-way while 24 later callers, released at
    a barrier, ask for the module: every one must wait for the finished import."""
    out = subprocess.run([sys.executable, "-c", MID_IMPORT, "24"], capture_output=True, text=True, timeout=300)
    assert out.stdout.strip(), out.stderr[-2000:]
    assert json.loads(out.stdout.strip().splitlines()[-1]) == {"complete": 24, "half": 0}, out.stderr[-2000:]
