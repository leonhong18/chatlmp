"""Approximation registry: which shortcuts the engine may take, and which are on by default.

Each shortcut has an exact counterpart one toggle away. A shortcut is on by default only if the
approximation lab (chatlmp.lab, results in docs/approximations.json) measured it within ~0.1% of
the exact method on the metric that matters with a ≥10x speedup, or if it is exact by construction
(e.g. factor reuse) and faster. The lab writes `adopted` per shortcut; this module reads it.

`engine_dc`, `engine_ac`, `engine_opf` and `engine_scopf` pick who solves each of `dc`, `ac`, `opf` and `scopf`:
`kernel` (Chat LMP's own NumPy/SciPy/HiGHS engine on the Network's array view) or `pypsa` (PyPSA's `lpf`, `pf` and
`optimize` on the case's Network; for `scopf` its LOPF grown by constraint generation, `pypsa_model/scopf.py`). The
kernel is the default for all four by the decision of 2026-10-20, "Our engine solves" (docs/pypsa.md "The
end state"); the lab no longer picks the engine by speed. Its rows `engine_dc`, `engine_ac`, `engine_opf` and
`engine_scopf` are the accuracy gate (`lab/engine.py`): `adopted` there means the kernel is exact against PyPSA within
the exactness suite's tolerances on every case the lab runs, and an operation whose kernel fails it falls back to PyPSA,
the referee, until it is fixed (tests/test_pypsa_speed.py fails on the committed results meanwhile). An explicit
`engine=` on a solve always wins. `CHATLMP_ENGINE=kernel|pypsa` forces all of them for a process; `lab` (or unset)
means these defaults.
"""
from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, model_validator

from .config import APPROX_RESULTS

ENGINES = ("pypsa", "kernel")
ENGINE_OPS = ("dc", "ac", "opf", "scopf")  # the operations that run on either engine


@dataclass
class ApproxSettings:
    ac_warm_start: bool = True  # warm-start NR from the previous solution (exact at tolerance)
    ac_method: str = "nr"  # "nr" (exact Newton) | "fdxb" (fast decoupled)
    ac_controls: bool = True  # PSS/E tap changers and switched shunts act in AC (docs/voltage-controls.md)
    dc_factor_reuse: bool = True  # cache LU factorizations per switching state (exact)
    ptdf_threshold: float = 0.0  # drop |PTDF| below this (ERCOT uses 1e-4)
    n1_ac_top_k: int = 100000  # AC-confirm the worst K DC-screened outages (≥ outages = full AC N-1; 0 = DC only)
    opf_backend: str = "highs"  # "highs" (direct matrices) | "linopy" (modeling layer); kernel engine only
    opf_lp_reuse: bool = True  # re-solve the kernel's OPF LP in place per topology (exact: the same LP), not rebuild it
    pypsa_opf_reuse: bool = True  # re-solve PyPSA's LOPF in place per topology (exact: the same LP), not rebuild it
    pypsa_warm_start: bool = False  # start a re-solved PyPSA LOPF from the last basis: the lab adopts it where it gives
    # the cold solve's LMPs and dispatch (identical offers are tie-broken, so the dispatch is unique; docs/pypsa.md)
    # who solves dc, ac, opf and scopf: "kernel" | "pypsa"; the kernel unless the lab's accuracy gate fails (module
    # docstring)
    engine_dc: str = "kernel"
    engine_ac: str = "kernel"
    engine_opf: str = "kernel"
    engine_scopf: str = "kernel"

    def as_dict(self) -> dict:
        return asdict(self)

    def engine(self, op: str) -> str:
        """The engine `op` ("dc", "ac", "opf" or "scopf") runs on by default."""
        return getattr(self, f"engine_{op}")

    def set_engine(self, engine: str) -> None:
        """Run every operation on `engine` ("pypsa" or "kernel")."""
        if engine not in ENGINES:
            raise ValueError(f"unknown engine {engine!r}: use one of {', '.join(ENGINES)}")
        for op in ENGINE_OPS:
            setattr(self, f"engine_{op}", engine)


Engine = Literal["pypsa", "kernel"]


class ApproxUpdate(BaseModel):
    """A change to a session's settings (`PUT /api/sessions/{sid}/approximations`): every field optional, each taking
    only its own type and values, nothing else. `engine` sets every operation's engine at once."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    ac_warm_start: StrictBool | None = None
    ac_method: Literal["nr", "fdxb"] | None = None
    ac_controls: StrictBool | None = None
    dc_factor_reuse: StrictBool | None = None
    ptdf_threshold: float | None = Field(None, ge=0, lt=1)
    n1_ac_top_k: StrictInt | None = Field(None, ge=0)
    opf_backend: Literal["highs", "linopy"] | None = None
    opf_lp_reuse: StrictBool | None = None
    pypsa_opf_reuse: StrictBool | None = None
    pypsa_warm_start: StrictBool | None = None
    engine: Engine | None = None
    engine_dc: Engine | None = None
    engine_ac: Engine | None = None
    engine_opf: Engine | None = None
    engine_scopf: Engine | None = None

    @model_validator(mode="after")
    def _no_nulls(self):
        nulls = sorted(k for k in self.model_fields_set if getattr(self, k) is None)
        if nulls:
            raise ValueError(f"{', '.join(nulls)}: null is not a setting (omit it to keep the current value)")
        return self

    def apply(self, settings: ApproxSettings) -> None:
        given = self.model_dump(exclude_unset=True)
        if "engine" in given:
            settings.set_engine(given.pop("engine"))
        for k, v in given.items():
            setattr(settings, k, v)


# Shortcut catalogue shown in the UI. `setting` is (ApproxSettings field, value when the shortcut is on,
# value for the exact method); None means the shortcut is built in or is a research result only, shown only where the
# lab's results measure it (`catalogue_view`).
CATALOGUE = [
    {"id": "dc_lodf_n1", "title": "LODF N-1 screening (DC)", "setting": None,
     "exact": "re-factorize and re-solve the DC model for every outage"},
    {"id": "n1_parallel", "title": "Parallel AC N-1 sweep", "setting": None, "exact": "serial sweep (same solutions)"},
    {"id": "ac_qstart", "title": "Outages start from the base reactive-limit state", "setting": None,
     "exact": "rediscover generator limits from scratch for every outage"},
    {"id": "n1_large", "title": "Pre-ordered Jacobian LU (full AC N-1 on a large case)", "setting": None,
     "exact": "re-order the Jacobian at every Newton step, serial sweep"},
    {"id": "ac_warm_start", "title": "Warm-started Newton-Raphson", "setting": ("ac_warm_start", True, False),
     "exact": "start every solve from the case voltages"},
    {"id": "dc_factor_reuse", "title": "LU factor reuse per topology", "setting": ("dc_factor_reuse", True, False),
     "exact": "factorize on every solve"},
    {"id": "opf_direct_highs", "title": "Direct HiGHS matrix assembly", "setting": ("opf_backend", "highs", "linopy"),
     "exact": "linopy modeling layer (same LP)"},
    {"id": "sherman_morrison", "title": "Rank-1 outage updates", "setting": None, "exact": "re-factorization"},
    {"id": "woodbury_n2", "title": "Woodbury updates for double outages", "setting": None, "exact": "re-factorization"},
    {"id": "otdf_woodbury", "title": "Multi-element OTDF by the Woodbury identity", "setting": None,
     "exact": "re-factorize each post-contingency network"},
    {"id": "n1_ac_shortlist", "title": "AC-confirm only the DC top-25", "setting": ("n1_ac_top_k", 25, 100000),
     "exact": "full AC N-1 over every outage"},
    {"id": "fdlf", "title": "Fast-decoupled load flow (XB)", "setting": ("ac_method", "fdxb", "nr"),
     "exact": "full Newton-Raphson"},
    # a model, not a speed shortcut: on (the controls act) when both engines settle them alike (lab/controls.py)
    {"id": "ac_controls", "title": "Voltage controls in AC: PSS/E tap changers and switched shunts hold their bands",
     "setting": ("ac_controls", True, False), "exact": "every tap and switched shunt held at the file's position"},
    {"id": "ptdf_threshold", "title": "Thresholded PTDF (|SF| < 1e-4 → 0)", "setting": ("ptdf_threshold", 1e-4, 0.0),
     "exact": "dense PTDF"},
    {"id": "ptdf_lowrank", "title": "Low-rank PTDF compression", "setting": None, "exact": "dense PTDF"},
    {"id": "incremental_dispatch", "title": "Incremental re-solve via PTDF column", "setting": None,
     "exact": "re-solve with the cached LU"},
    {"id": "dc_vs_ac", "title": "DC flows in place of AC", "setting": None, "exact": "AC Newton-Raphson"},
    {"id": "regression_sf", "title": "Shift factors regressed from market data", "setting": None,
     "exact": "physics PTDF from the network model"},
    {"id": "opf_lp_reuse", "title": "Kernel DC-OPF re-solved in place (kept LP, new numbers)",
     "setting": ("opf_lp_reuse", True, False), "exact": "build the kernel's LP for every solve"},
    {"id": "pypsa_opf_reuse", "title": "PyPSA OPF re-solved in place (cached LOPF, new numbers)",
     "setting": ("pypsa_opf_reuse", True, False), "exact": "build PyPSA's LOPF for every solve"},
    {"id": "pypsa_warm_start", "title": "PyPSA OPF warm-started from the last basis",
     "setting": ("pypsa_warm_start", True, False), "exact": "solve every PyPSA LOPF from scratch"},
    # the engine per operation: the kernels against PyPSA on the same Network; on while the kernel passes the lab's
    # accuracy gate (see the module docstring)
    {"id": "engine_dc", "title": "Kernel DC power flow (cached sparse LU) in place of PyPSA's lpf",
     "setting": ("engine_dc", "kernel", "pypsa"), "exact": "PyPSA lpf on the case's Network"},
    {"id": "engine_ac", "title": "Kernel AC power flow (ordered-LU Newton) in place of PyPSA's pf",
     "setting": ("engine_ac", "kernel", "pypsa"), "exact": "PyPSA pf inside the PV→PQ outer loop"},
    {"id": "engine_opf", "title": "Kernel DC-OPF (direct HiGHS LP) in place of PyPSA's optimize",
     "setting": ("engine_opf", "kernel", "pypsa"), "exact": "PyPSA optimize with soft branch limits"},
    {"id": "engine_scopf", "title": "Kernel SCOPF (its own LP) in place of PyPSA's LOPF grown by constraint generation",
     "setting": ("engine_scopf", "kernel", "pypsa"), "exact": "constraint generation on PyPSA's LOPF"},
]


_MISSING: list = []


def lab_results() -> dict:
    """The lab's results (`config.approx_results`); {} with one note on stderr when there are none, since every
    lab-set default (each operation's engine among them) then falls back to the dataclass's."""
    try:
        if APPROX_RESULTS is None:
            raise FileNotFoundError("docs/approximations.json (or the wheel's chatlmp/approximations.json)")
        return json.loads(APPROX_RESULTS.read_text())
    except (OSError, ValueError) as e:
        if not _MISSING:
            _MISSING.append(str(e))
            sys.stderr.write(f"note: no approximation-lab results ({e}), so the session defaults are the built-in "
                             "ones, not the lab's; reinstall the tool or run `python -m chatlmp.lab`\n")
            sys.stderr.flush()
        return {}


def default_settings() -> ApproxSettings:
    s = ApproxSettings()
    res = lab_results().get("shortcuts", {})
    for item in CATALOGUE:
        if not item["setting"] or item.get("lab_default") is False:
            continue
        field, on, off = item["setting"]
        r = res.get(item["id"])
        if r is None:
            continue
        setattr(s, field, on if r.get("adopted") else off)
    env = os.environ.get("CHATLMP_ENGINE", "").strip().lower()
    if env and env != "lab":
        if env not in ENGINES:
            raise ValueError(f"CHATLMP_ENGINE={env!r}: use one of {', '.join(ENGINES)} or lab")
        s.set_engine(env)
    return s


def engine_defaults() -> dict:
    """{op: engine} as a new session starts (the kernel where it passes the lab's accuracy gate, or
    `CHATLMP_ENGINE`)."""
    s = default_settings()
    return {op: s.engine(op) for op in ENGINE_OPS}


def catalogue_view(settings: ApproxSettings) -> list[dict]:
    """The Lab's list: every item with a setting, and an item without one only where the lab's results measure it
    (with no setting and no result it has nothing to show)."""
    res = lab_results().get("shortcuts", {})
    out = []
    for item in CATALOGUE:
        if not item["setting"] and item["id"] not in res:
            continue
        r = res.get(item["id"], {})
        if item["setting"]:
            field, on, _off = item["setting"]
            active = getattr(settings, field) == on
        else:
            active = bool(r.get("adopted"))
        out.append({
            "id": item["id"], "title": item["title"], "exact": item["exact"], "active": active,
            "adopted": r.get("adopted"), "error": r.get("error"), "error_metric": r.get("error_metric"),
            "speedup": r.get("speedup"), "summary": r.get("summary"), "toggle": item["setting"] is not None,
            "kind": r.get("kind"), "verdict": r.get("verdict"), "case": r.get("case"),
            "provisional": bool(r.get("provisional")),  # its speed was measured under load (docs/approximations.md)
        })
    return out
