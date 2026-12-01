"""A stored back-cast row is re-cleared, or reported stale, whenever anything it depends on changes: the parameter
tables, any module the rung reaches by import, the hour classifier and the columns it scores (`backcast/stamps.py`,
"What a stamp covers"; `backcast/e2.py`, "The stamp").

Each section reproduces one way a stale row was once served, the way it shows:
- a corrected parameter, through `chatlmp markets backcast --rung E2`, and an edit to a market module the market's own
  `engine_sources()` does not list;
- the clearing code the rung reaches (clearing/constraints.py edited in a copy of this package, passes, runs,
  fast-start, the core's HiGHS runner);
- a newly flagged day and the scored reserve-price keys;
- the inferred commitment E2 keeps in a live process, after the day's inputs change.

The market package is written per test (`_package`): synthetic, with a parameter table and a rule module, shaped like
the market packages (whose hand-kept `engine_sources()` name 2 to 5 of their modules).
"""
from __future__ import annotations

import json
import math
import shutil
import subprocess
import sys
import textwrap
from dataclasses import replace
from pathlib import Path

import pytest

from conftest import FIXTURES, sandbox_env

import masked_world as W
from chatlmp_markets.backcast import Harness, HourClassifier, ResultStore
from chatlmp_markets.backcast.e2 import E2Model, E2Options

SRC = Path(__file__).resolve().parents[1] / "src"
CAPS = "key,value,unit,effective_from,effective_to,doc,version,section,url,confidence,note\n" \
       "bid.energy.soft_cap,{cap},$/MWh,2020-01-01,,Synthetic tariff,1,1.1,,high,\n"

FILES = {
    "__init__.py": '''
        """A synthetic market package for the stamp tests (tests/test_stamp_coverage.py)."""
        from chatlmp.plugins import Plugin

        PLUGIN = Plugin(name="fxstamp", requires=("markets",))


        def MARKET():
            from .market import market

            return market()


        def DATA():
            from .data import StampData

            return StampData()
        ''',
    "market.py": '''
        from chatlmp_markets.model import Area, Market, Reference, Rung


        def market():
            ref = Reference("bus", bus="R")
            return Market(id="fxstamp", title="Stamp synthetic market", display_tz="UTC",
                          areas=(Area("L", "east", ref, ref, "energy"),),
                          ladder=(Rung("E2", "copper-plate energy price", "report only",
                                       config={"bars": {"lambda:L": {"stat": "max", "le": 1e9, "min_n": 1}}}),))
        ''',
    "data.py": '''
        import os
        from pathlib import Path

        from chatlmp_markets.backcast import E2Model, E2Options
        from chatlmp_markets.data import MarketData


        class StampData(MarketData):
            def params_dir(self):
                from .where import TABLES

                return TABLES

            def results_root(self):
                return Path(os.environ["FX_STAMP_RESULTS"])

            def scored(self, rung):
                return self.hour_model().scored_metrics() if rung == "E2" else None

            def hour_model(self):
                return model()


        def model():
            from masked_world import located_case

            from .backcast.e2 import StampSource

            return E2Model(StampSource(located_case()), default_variant="fixed", variants={"fixed": E2Options()})
        ''',
    "backcast/__init__.py": "",
    "backcast/e2.py": '''
        from dataclasses import replace
        from pathlib import Path

        from chatlmp_markets.clearing.curves import Curve
        from chatlmp_markets.clearing.passes import PassGraph  # noqa: F401  (a market's E2 reaches the pass graph)
        from masked_world import LocatedSource

        from ..rules.caps import soft_cap


        class StampSource(LocatedSource):
            market = "fxstamp"

            def engine_sources(self):  # hand-kept, as the market packages keep theirs: one module of several
                return {"fxstamp/backcast/e2.py": Path(__file__)}

            def hour(self, day, hour):
                h = super().hour(day, hour)
                cap = soft_cap(day)
                capped = tuple(replace(o, curve=Curve(tuple((x, min(p, cap)) for x, p in o.curve.points), o.curve.kind))
                               for o in h.located)
                return replace(h, located=capped)
        ''',
    "rules/__init__.py": "",
    "rules/caps.py": '''
        from chatlmp_markets.params import load

        from ..where import TABLES


        def soft_cap(day):
            """The offer cap in force on `day`, from the package's parameter table."""
            return float(load(TABLES, market="fxstamp").value("bid.energy.soft_cap", day))
        ''',
}
# where the tables live: inside the package (an installed wheel), or at the checkout's root beside `src/`, outside the
# package (the CAISO and NYISO checkouts' layout, read through `MarketData.params_dir()`)
WHERE = {"inside": 'from pathlib import Path\n\nTABLES = Path(__file__).parent / "params"\n',
         "outside": 'from pathlib import Path\n\nTABLES = Path(__file__).parents[2] / "params"\n'}


def _package(root: Path, cap: float = 1000.0, layout: str = "inside") -> Path:
    pkg = root / "pkgs" / "fxstamp"
    for name, text in FILES.items():
        f = pkg / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(textwrap.dedent(text).lstrip())
    (pkg / "where.py").write_text(WHERE[layout])
    tables = _tables(pkg, layout)
    tables.mkdir(exist_ok=True)
    (tables / "caps.csv").write_text(CAPS.format(cap=cap))
    return pkg


def _tables(pkg: Path, layout: str) -> Path:
    return pkg / "params" if layout == "inside" else pkg.parents[1] / "params"


@pytest.fixture(params=["inside", "outside"])
def fxstamp(request, tmp_path, monkeypatch, plugin_set):
    """The package on the import path of this process and loaded as a plug-in, so `MarketData.params_dir()` is read
    as the op reads it; removed from `sys.modules` afterwards. Yields (package folder, tables folder)."""
    pkg = _package(tmp_path, layout=request.param)
    monkeypatch.syspath_prepend(str(pkg.parent))
    plugin_set("chatlmp_markets.plugin", "fxstamp")
    yield pkg, _tables(pkg, request.param)
    for name in [n for n in sys.modules if n == "fxstamp" or n.startswith("fxstamp.")]:
        del sys.modules[name]


def _model():
    from fxstamp.data import model

    return model()


def _op(tmp_path: Path, results: Path, *args: str) -> dict:
    env = sandbox_env(CHATLMP_PLUGINS="chatlmp_markets.plugin,fxstamp", FX_STAMP_RESULTS=str(results),
                      PYTHONPATH=f"{tmp_path / 'pkgs'}:{FIXTURES}")
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *args], capture_output=True, text=True, env=env,
                       timeout=300, stdin=subprocess.DEVNULL)
    assert p.returncode == 0, f"{args}: exit {p.returncode}\n{p.stdout[:2000]}\n{p.stderr[-2000:]}"
    return json.loads(p.stdout.strip().splitlines()[-1])


def _mae(doc: dict, metric: str) -> float:
    row = next(s for s in doc["scores"] if s["metric"] == metric and s["hour_class"] == "all")
    return float(row["mae"])


# ---- a corrected parameter or market module -------------------------------------------------------------------------
def test_a_corrected_parameter_re_clears_the_stored_rows_the_op_serves(fxstamp, tmp_path):
    """Starts: a parameter table is corrected after a day was back-cast. Exposed by: a stored row
    whose stamp leaves out the package's params/*.csv. Seen: `markets backcast --rung E2` serves the old score, ok,
    with no issue (a CAISO soft cap corrected from 1000 to 60: MAE 0.0 served against 38.33 fresh). Here the soft cap
    moves from 1000 to the published median price, so the hours above it clear lower; what the op serves must be what
    a fresh store gives. Both layouts: tables inside the package, and outside it as a checkout keeps them."""
    _, tables = fxstamp
    results = tmp_path / "results"
    first = _op(tmp_path, results, "markets", "backcast", "--market", "fxstamp", "--rung", "E2")
    assert _mae(first, "lambda:L") < 0.01  # the located case reproduces its published price

    lam = sorted(W.located_case().lam.values())
    (tables / "caps.csv").write_text(CAPS.format(cap=lam[len(lam) // 2]))
    served = _op(tmp_path, results, "markets", "backcast", "--market", "fxstamp", "--rung", "E2")
    model = _model()
    day = model.days()[0]
    fresh = Harness(model, ResultStore(tmp_path / "fresh")).run({day: list(model.hours(day))})
    expected = float((fresh["lam:L"] - fresh["pub_lam:L"]).abs().mean())
    assert expected > 0.5  # the corrected cap moves half the day's prices
    assert _mae(served, "lambda:L") == pytest.approx(expected, abs=1e-3), "the stored rows were served stale"


def test_an_edit_to_an_unlisted_market_module_changes_the_stamp(fxstamp, tmp_path):
    """A market module its own `engine_sources()` does not list (here `rules/caps.py`, as PJM's
    `rules/penalties.py`) changes: the stored rows' stamp must change with it."""
    pkg, _ = fxstamp
    day = W.located_case().day
    before = Harness(_model(), ResultStore(tmp_path / "r")).stamp("fixed", day)
    with (pkg / "rules" / "caps.py").open("a") as f:
        f.write("\n# a corrected rule\n")
    after = Harness(_model(), ResultStore(tmp_path / "r")).stamp("fixed", day)
    assert before != after


def test_a_parameter_edit_changes_the_stamp(fxstamp, tmp_path):
    """The smallest edit (one newline in a table), in both layouts: the tables outside the package are found through
    the market's `MarketData.params_dir()`, the folder its own code reads."""
    _, tables = fxstamp
    day = W.located_case().day
    before = Harness(_model(), ResultStore(tmp_path / "r")).stamp("fixed", day)
    with (tables / "caps.csv").open("a") as f:
        f.write("\n")
    assert Harness(_model(), ResultStore(tmp_path / "r")).stamp("fixed", day) != before


# ---- the clearing code the rung reaches -----------------------------------------------------------------------------
def test_the_clearing_code_e2_reaches_is_in_the_engine_hash(fxstamp):
    """The engine hash once named masked, commitment, e2, problem, curves and reserves only: problem.py
    imports clearing/constraints.py, and a market's E2 reaches passes, runs and fast-start through the pass graph, and
    the core's HiGHS runner solves every hour. Each must be hashed."""
    files = {Path(p).resolve() for p in _model().engine_sources().values()}
    clearing = SRC / "chatlmp_markets" / "clearing"
    for name in ("constraints.py", "passes.py", "runs.py", "prices.py", "problem.py", "curves.py", "reserves.py"):
        assert (clearing / name).resolve() in files, name
    for name in ("scoreboard.py", "masked.py", "commitment.py", "e2.py"):
        assert (SRC / "chatlmp_markets" / "backcast" / name).resolve() in files, name
    import chatlmp.engine.opf as opf

    assert Path(opf.__file__).resolve() in files, "the core's HiGHS runner (chatlmp.engine.opf)"
    core = Path(opf.__file__).resolve().parents[1]
    plumbing = sorted(str(f.relative_to(core)) for f in files if core in f.parents
                      and f.relative_to(core).parts[0] not in ("engine", "model"))
    assert plumbing == [], "the core's agent and plug-in plumbing decides no price: a CLI change must not re-clear"


def test_editing_clearing_constraints_changes_the_stamp_in_a_fresh_process(tmp_path):
    """The same, with a real edit: a copy of this package with
    clearing/constraints.py edited. A fresh process computes the stamp before and after; it must change."""
    copy = tmp_path / "copy"
    shutil.copytree(SRC / "chatlmp_markets", copy / "chatlmp_markets", ignore=shutil.ignore_patterns("__pycache__"))
    _package(tmp_path)
    code = textwrap.dedent("""
        import json, chatlmp_markets
        from chatlmp_markets.backcast import Harness, ResultStore
        from fxstamp.data import model
        import masked_world as W
        m = model()
        print(json.dumps({"from": chatlmp_markets.__file__,
                          "stamp": Harness(m, ResultStore(%r)).stamp("fixed", W.located_case().day)}))
        """ % str(tmp_path / "r"))
    env = sandbox_env(PYTHONPATH=f"{copy}:{tmp_path / 'pkgs'}:{FIXTURES}")

    def stamp() -> dict:
        p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=120,
                           stdin=subprocess.DEVNULL)
        assert p.returncode == 0, p.stderr[-2000:]
        return json.loads(p.stdout.strip().splitlines()[-1])

    before = stamp()
    assert before["from"].startswith(str(copy)), before
    with (copy / "chatlmp_markets" / "clearing" / "constraints.py").open("a") as f:
        f.write("\n# a corrected penalty band\n")
    assert stamp()["stamp"] != before["stamp"]


# ---- the hour classifier and the scored keys ------------------------------------------------------------------------
def _located(**kw) -> E2Model:
    return E2Model(W.LocatedSource(W.located_case()), default_variant="fixed", variants={"fixed": E2Options()}, **kw)


def test_a_newly_flagged_day_re_clears_its_stored_hour_classes(tmp_path):
    """Starts: a known-bad day is declared (a flagged window in the classifier). Exposed by: the
    stamp leaving the classifier out. Seen: the stored hours keep their old classes and keep entering the scores."""
    day = W.located_case().day
    store = ResultStore(tmp_path / "r")
    first = Harness(_located(), store).run({day: list(range(1, 25))})
    assert "flagged" not in set(first.hour_class)
    flagged = Harness(_located(classifier=HourClassifier(flagged=((day, day),))), store)
    assert flagged.todo({day: list(range(1, 25))}, "fixed"), "the stored hours were taken as current"
    assert set(flagged.run({day: list(range(1, 25))}).hour_class) == {"flagged"}


def test_a_flagged_window_elsewhere_leaves_the_day_current(tmp_path):
    """The classifier enters each day's stamp as that day sees it: declaring another month's window re-clears nothing
    here (a history run would otherwise re-clear every day for one flagged day)."""
    import datetime as dt

    day = W.located_case().day
    far = (day + dt.timedelta(days=40), day + dt.timedelta(days=41))
    assert Harness(_located(), ResultStore(tmp_path / "r")).stamp("fixed", day) == \
        Harness(_located(classifier=HourClassifier(flagged=(far,))), ResultStore(tmp_path / "r")).stamp("fixed", day)


def test_the_scored_reserve_price_keys_reach_the_stamp(tmp_path):
    """`mcp_keys` decides the stored `mcp:` columns: rows stored without one are not current for a model scoring it."""
    day = W.located_case().day
    store = ResultStore(tmp_path / "r")
    hours = list(range(1, 25))
    Harness(_located(), store).run({day: hours})
    rows = Harness(_located(mcp_keys=("spin@L",)), store).run({day: hours})
    assert "mcp:spin@L" in rows, "the rows stored without the reserve price were served as current"
    assert rows["mcp:spin@L"].notna().any()


# ---- the commitment a live process keeps ----------------------------------------------------------------------------
class _Scaled(W.MaskedSource):
    """The masked case with its demand and published aggregates scaled: another day's worth of inputs, re-filed."""

    scale = 1.0

    def inputs_key(self, day):
        key = super().inputs_key(day)
        return None if key is None else {**key, "scale": self.scale}

    def aggregates(self, day):
        pub = super().aggregates(day).copy()
        for c in ("capacity_available", "generation", "net_interchange", "demand", "reserves:spin"):
            pub[c] = pub[c] * self.scale
        return pub

    def hour(self, day, hour):
        h = super().hour(day, hour)
        return replace(h, demand={a: v * self.scale for a, v in h.demand.items()})


def test_changed_inputs_in_a_live_process_are_not_cleared_on_the_old_commitment():
    """Starts: a day's inputs change while a process holds the model (a live server, a re-filed file).
    Exposed by: the commitment cache keyed on (variant, day). Seen: the new inputs clear on the old commitment
    (lam 990/990/990/990 against a fresh 145/900/52/52)."""
    case = W.masked_case()
    hours = [8, 12, 18]
    live = _Scaled(case)
    model = E2Model(live)
    model.run_hours("inferred", case.day, hours)
    live.scale = 1.25
    again = model.run_hours("inferred", case.day, hours)
    fresh_source = _Scaled(case)
    fresh_source.scale = 1.25
    fresh = E2Model(fresh_source).run_hours("inferred", case.day, hours)
    for a, b in zip(again, fresh):
        assert a["capacity_available:N"] == pytest.approx(b["capacity_available:N"]), a["hour"]
        assert a["lam:N"] == pytest.approx(b["lam:N"], abs=1e-6), a["hour"]


def test_the_stamp_is_the_same_in_a_fresh_process(tmp_path):
    """A guard, not a reproduction: the derived engine sources are deterministic, so a fresh process (another run, a
    pool worker) computes the stamp this process computes; otherwise every run would re-clear everything."""
    _package(tmp_path)
    sys.path.insert(0, str(tmp_path / "pkgs"))
    try:
        here = Harness(_model(), ResultStore(tmp_path / "r")).stamp("fixed", W.located_case().day)
    finally:
        sys.path.remove(str(tmp_path / "pkgs"))
        for name in [n for n in sys.modules if n == "fxstamp" or n.startswith("fxstamp.")]:
            del sys.modules[name]
    code = textwrap.dedent("""
        import json
        from chatlmp_markets.backcast import Harness, ResultStore
        from fxstamp.data import model
        import masked_world as W
        print(json.dumps(Harness(model(), ResultStore(%r)).stamp("fixed", W.located_case().day)))
        """ % str(tmp_path / "r"))
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL,
                       env=sandbox_env(PYTHONPATH=f"{tmp_path / 'pkgs'}:{FIXTURES}"))
    assert p.returncode == 0, p.stderr[-2000:]
    assert json.loads(p.stdout.strip().splitlines()[-1]) == here
