"""Sweep designs: parameter specs and the scenario points of a grid, random, Latin-hypercube or Monte Carlo design
(docs/agents.md, "Sweeps").

A parameter is either a finite set (`values: [...]`, `choice: [...]`, `range: [lo, hi]` with `steps: n`) or a
continuous distribution (`uniform`, `normal`, `lognormal`, or `range` without steps, which is uniform on the
interval). A grid needs finite sets; the sampling designs map a uniform draw through each parameter's inverse CDF,
a finite set by index floor(u·n). Every sampling design needs an explicit seed, so a design is reproducible.
"""
from __future__ import annotations

import itertools
import math
from dataclasses import dataclass

import numpy as np

from .errors import AgentError

DESIGNS = ("grid", "random", "lhs", "montecarlo")
FORMS = ("values", "range", "uniform", "normal", "lognormal", "choice")
_EXAMPLE = "e.g. {values: [300, 400]}, {range: [0.9, 1.1], steps: 5}, {uniform: [0.9, 1.1]}, {normal: [1.0, 0.05]}"


@dataclass
class Param:
    name: str
    form: str
    args: list
    steps: int | None = None
    clip: tuple[float, float] | None = None

    @property
    def values(self) -> list | None:
        """The finite set of values, or None for a continuous distribution."""
        if self.form in ("values", "choice"):
            return list(self.args)
        if self.form == "range" and self.steps:
            return [float(x) for x in np.linspace(self.args[0], self.args[1], self.steps)]
        return None

    @property
    def dtype(self) -> str:
        """The Parquet column type: float, int, bool or string."""
        vals = self.values
        if vals is None:
            return "float"
        if all(isinstance(v, bool) for v in vals):
            return "bool"
        if all(isinstance(v, int) and not isinstance(v, bool) for v in vals):
            return "int"
        if all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in vals):
            return "float"
        return "string"

    @property
    def numeric(self) -> bool:
        return self.dtype in ("int", "float")

    def ppf(self, u: np.ndarray) -> list:
        """Values at uniform quantiles `u` (the inverse CDF; a finite set by index floor(u·n))."""
        from scipy.stats import norm

        vals = self.values
        if vals is not None:
            idx = np.minimum((np.asarray(u) * len(vals)).astype(int), len(vals) - 1)
            return [vals[i] for i in idx]
        a, b = (float(x) for x in self.args)
        if self.form in ("uniform", "range"):
            x = a + (b - a) * np.asarray(u)
        elif self.form == "normal":
            x = a + b * norm.ppf(u)
        else:  # lognormal: mu and sigma of the underlying normal
            x = np.exp(a + b * norm.ppf(u))
        return self._clip(x)

    def draw(self, rng: np.random.Generator, n: int) -> list:
        vals = self.values
        if vals is not None:
            return [vals[i] for i in rng.integers(0, len(vals), n)]
        a, b = (float(x) for x in self.args)
        if self.form in ("uniform", "range"):
            x = rng.uniform(a, b, n)
        elif self.form == "normal":
            x = rng.normal(a, b, n)
        else:
            x = rng.lognormal(a, b, n)
        return self._clip(x)

    def _clip(self, x: np.ndarray) -> list:
        if self.clip is not None:
            x = np.clip(x, *self.clip)
        return [float(v) for v in x]


def _bad(name: str, problem: str, fix: str = _EXAMPLE) -> AgentError:
    return AgentError("invalid_input", f"parameter {name!r}: {problem}", fix)


def _pair(name: str, form: str, v) -> list[float]:
    if not (isinstance(v, (list, tuple)) and len(v) == 2 and all(isinstance(x, (int, float)) and not isinstance(x, bool)
                                                                 for x in v)):
        raise _bad(name, f"`{form}` takes two numbers, got {v!r}", f"e.g. {{{form}: [0.9, 1.1]}}")
    return [float(v[0]), float(v[1])]


def parse_param(name: str, spec) -> Param:
    if not isinstance(spec, dict):
        raise _bad(name, f"a parameter is a mapping, got {spec!r}")
    forms = [f for f in FORMS if f in spec]
    if len(forms) != 1:
        raise _bad(name, f"give exactly one of {', '.join(FORMS)} (got {sorted(spec) or 'none'})")
    form = forms[0]
    extra = set(spec) - {form, "steps", "clip"}
    if extra:
        raise _bad(name, f"unknown keys {sorted(extra)}", "a parameter takes one form, plus `steps` (range) or `clip`")
    v = spec[form]
    steps, clip = spec.get("steps"), spec.get("clip")
    if steps is not None and form != "range":
        raise _bad(name, "`steps` goes with `range`", "e.g. {range: [0.9, 1.1], steps: 5}")
    if form in ("values", "choice"):
        if not isinstance(v, list) or not v:
            raise _bad(name, f"`{form}` takes a non-empty list", f"e.g. {{{form}: [300, 400, 500]}}")
        args = list(v)
    else:
        args = _pair(name, form, v)
    if form == "range":
        if steps is not None and (not isinstance(steps, int) or isinstance(steps, bool) or steps < 1):
            raise _bad(name, f"`steps` must be a positive integer, got {steps!r}")
        if steps == 1 and args[0] != args[1]:
            raise _bad(name, "one step cannot span a range", "use `steps: 2` or more, or `values: [x]`")
    if form in ("normal", "lognormal") and args[1] <= 0:
        raise _bad(name, f"`{form}` needs a positive standard deviation, got {args[1]}")
    if form in ("uniform", "range") and args[1] < args[0]:
        raise _bad(name, f"`{form}` needs lo <= hi, got {args}")
    if clip is not None:
        if form in ("values", "choice") or (form == "range" and steps):
            raise _bad(name, "`clip` applies to a continuous distribution only")
        clip = tuple(_pair(name, "clip", clip))
    return Param(name, form, args, steps, clip)


def parse_params(specs: dict) -> list[Param]:
    if not isinstance(specs, dict):
        raise AgentError("invalid_input", "`parameters` is a mapping of name -> spec", _EXAMPLE)
    return [parse_param(str(k), v) for k, v in specs.items()]


def size(params: list[Param], design: str, samples: int | None) -> int:
    if design == "grid":
        return math.prod(len(p.values or []) for p in params) if params else 1
    return int(samples or 0)


def points(params: list[Param], design: str, samples: int | None = None, seed: int | None = None) -> list[dict]:
    """The scenario points in design order: [{name: value}]."""
    if design not in DESIGNS:
        raise AgentError("invalid_input", f"unknown design {design!r}", f"design: one of {', '.join(DESIGNS)}")
    if design == "grid":
        cont = [p.name for p in params if p.values is None]
        if cont:
            raise AgentError("invalid_input", f"a grid needs a finite set for every parameter; {', '.join(cont)} "
                             "is a distribution",
                             "give `values: [...]` or `range: [lo, hi]` with `steps: n`, or use `design: lhs` (or "
                             "random / montecarlo) with `samples` and `seed`")
        names = [p.name for p in params]
        return [dict(zip(names, combo)) for combo in itertools.product(*(p.values for p in params))]
    if seed is None:
        raise AgentError("invalid_input", f"design {design!r} needs an explicit seed", "add `seed: <int>`")
    if not samples or samples < 1:
        raise AgentError("invalid_input", f"design {design!r} needs `samples`", "add `samples: <n>`")
    if not params:
        return [{} for _ in range(samples)]
    if design == "lhs":
        from scipy.stats import qmc

        u = qmc.LatinHypercube(len(params), seed=seed).random(samples)
        cols = [p.ppf(u[:, j]) for j, p in enumerate(params)]
    else:  # random and montecarlo: independent draws from each parameter's distribution
        rng = np.random.default_rng(seed)
        cols = [p.draw(rng, samples) for p in params]
    return [{p.name: cols[j][i] for j, p in enumerate(params)} for i in range(samples)]
