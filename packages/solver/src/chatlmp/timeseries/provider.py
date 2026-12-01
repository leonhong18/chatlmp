"""Where a time-series run's hours come from: the `HourlyInputs` protocol, and the registry of named providers.

The runner (`runner.py`) asks a provider for exactly these, and nothing else of where the numbers come from:

    prof = p.profile(case, load_basis)                  # how the provider's zones map onto the case
    h = p.hour_inputs(day, he, source, p.as_of_key(as_of))
    p.zone_mw(h, prof.kind)                             # {zone: MW}; empty when the hour has no load
    p.coverage()                                        # what the provider can drive, for messages
    inst = p.installed()                                # installed wind and solar MW by region
    pd_, notes = p.bus_load(case, prof, h, mean)        # MW per bus for the hour
    avail, cf = p.availability(case, prof, h, inst)     # available MW per unit (NaN: keep the case's Pmax)

plus what a run records about it (`notes`, `hash_key`, `missing`, `default_start`) and the hour's known
de-energized points (`deenergized`, none for most providers).

Two kinds:
- **a file** (`files.FileInputs`, in the core): a CSV or Parquet of hourly zone load and wind and solar
  availability, with installed MW declared in the file (docs/timeseries.md, "The inputs file");
- **named providers** that plug-ins register (`Plugin.hourly_inputs`, docs/extending.md "Plug-ins"), such as an
  archive of a market's published load, wind and solar. One may be the `default`: the provider a run without `inputs`
  uses. No package in this repository registers one, so here a run reads a file.

`resolve(spec)` picks one: a registered provider's id, else a file path (an `examples/...` path resolves to the bundled
copy with no checkout nearby), else the default provider.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol, runtime_checkable

import numpy as np

from .. import plugins
from ..model.case import Case

SAMPLE = "examples/timeseries/texas2k-day.csv"  # the bundled synthetic day (docs/timeseries.md)


class InputsError(ValueError):
    """The run's inputs cannot be used: `code` is the agent error code, `fix` what to do."""

    def __init__(self, message: str, fix: str | None = None, code: str = "invalid_input"):
        super().__init__(message)
        self.message, self.fix, self.code = message, fix, code


@dataclass
class Hour:
    """One hour ending's inputs. Providers subclass it with their own fields; `src` names each input's source
    (`"actual@<published>"`, `"forecast@<published>"`, `"file"`, `"missing"`, ...)."""

    date: dt.date
    he: int
    src: dict = field(default_factory=dict)

    @property
    def ts(self) -> str:
        return f"{self.date.isoformat()}T{self.he:02d}"

    @property
    def system_load(self) -> float:
        return float("nan")


@dataclass
class Profile:
    """How a provider's zones map onto one case."""

    kind: str  # the zones' kind: "area" (the case's areas), "system", or a provider's own ("weather-zone", ...)
    region: np.ndarray  # per bus: the zone it follows ("" for system)
    wind_region: np.ndarray  # per generator: its wind region ("SYSTEM" when it follows the system)
    basis: str  # "absolute" | "shape"
    solar_region: np.ndarray | None = None  # per generator: its solar region (None: system-wide)


@runtime_checkable
class HourlyInputs(Protocol):
    """A source of hourly load, wind and solar availability for the time-series runner."""

    id: str
    title: str

    def profile(self, case: Case, basis: str = "auto") -> Profile: ...

    def as_of_key(self, t: dt.datetime | None) -> str | None: ...

    def hour_inputs(self, day: dt.date, he: int, source: str = "auto", as_of: str | None = None) -> Hour: ...

    def zone_mw(self, h: Hour, kind: str) -> dict: ...

    def coverage(self) -> dict: ...

    def installed(self) -> dict: ...

    def bus_load(self, case: Case, prof: Profile, h: Hour, mean: dict | None = None) -> tuple[np.ndarray, dict]: ...

    def availability(self, case: Case, prof: Profile, h: Hour, installed: dict) -> tuple[np.ndarray, dict]: ...

    def default_start(self) -> dt.date | None:
        """The first day a run without `start` dispatches (None: `start` is required)."""

    def missing(self, source: str, missing: list[str], total: int) -> InputsError:
        """The error for hours with no load."""

    def notes(self, installed: dict) -> dict:
        """What a run's `notes` say about these inputs (`availability`, ...)."""

    def deenergized(self, case: Case, day: dt.date, he: int) -> tuple[int, list[int]]:
        """The hour's known de-energized points: (how many were published, the case's buses they darken)."""

    def hash_key(self, opts, inp) -> dict:
        """What the run hash includes beyond the run's options: every input's vintage, a file's content, ..."""


class Base:
    """Defaults for the optional members of `HourlyInputs`."""

    id = ""
    title = ""
    default = False  # the provider a run without `inputs` uses

    def as_of_key(self, t: dt.datetime | None) -> str | None:
        return None if t is None else t.isoformat(timespec="seconds")

    def default_start(self) -> dt.date | None:
        return None

    def notes(self, installed: dict) -> dict:
        return {}

    def deenergized(self, case: Case, day: dt.date, he: int) -> tuple[int, list[int]]:
        return 0, []

    def hash_key(self, opts, inp) -> dict:
        return {}

    def missing(self, source: str, missing: list[str], total: int) -> InputsError:
        return InputsError(f"no load for {len(missing)} of {total} hours ({missing[0]} first) in {self.title or self.id}",
                           code="not_found")


# ---- the registry ---------------------------------------------------------------------------------------------
_REG: dict[str, HourlyInputs] = {}
_IDS = plugins.Claims("hourly inputs provider")


def register(p: HourlyInputs) -> HourlyInputs:
    """Add a named provider (a plug-in lists its providers in `Plugin.hourly_inputs` instead)."""
    _IDS.claim(p.id, plugins.owner(plugins.caller()))
    _REG[p.id] = p
    return p


def _apply(plugin, items) -> None:
    for p in items:
        register(p)


_plug = plugins.Once("hourly_inputs", _apply)


def providers() -> list[HourlyInputs]:
    """The named providers, in registration order (the core registers none: files need no registration)."""
    _plug()
    return list(_REG.values())


def owner(pid: str) -> str:
    return _IDS.owner(pid)


def default() -> HourlyInputs | None:
    """The first registered provider marked `default`, if any."""
    return next((p for p in providers() if getattr(p, "default", False)), None)


def no_inputs() -> InputsError:
    return InputsError("no hourly inputs: give a file of hourly zone load and wind and solar availability",
                       f"pass --inputs FILE (a synthetic Texas2k day: `--inputs {SAMPLE}`; the format: "
                       "docs/timeseries.md, \"The inputs file\")")


def locate(spec: str) -> Path | None:
    """A file path as given (relative to the current directory), or the bundled copy of an `examples/...` path."""
    from ..bundled import resolve as bundled

    p = Path(spec).expanduser()
    return bundled(p) if not p.is_absolute() else (p if p.is_file() else None)


def sample_hint() -> str:
    """Where the bundled synthetic day is, for a refusal: its path as documented, and the file it resolves to here."""
    f = locate(SAMPLE)
    return f"{SAMPLE} ({f.resolve()})" if f is not None else SAMPLE


def normalise(spec: str | None) -> str | None:
    """`inputs` as a run stores it: a provider id unchanged, a file as its absolute path (so a detached runner or
    another process finds the same file)."""
    if spec is None or not str(spec).strip():
        return None
    spec = str(spec).strip()
    if spec in _ids():
        return spec
    f = locate(spec)
    if f is None:
        known = ", ".join(_ids())
        raise ValueError(f"no inputs file {spec!r}" + (f" and no provider of that name (known: {known})" if known else "")
                         + f"; a synthetic Texas2k day ships as {sample_hint()}")
    return str(f.resolve())


def _ids() -> list[str]:
    try:
        return [p.id for p in providers()]
    except plugins.PluginError:
        return []


def resolve(spec: str | None) -> HourlyInputs:
    """The provider for a run's `inputs`: a registered id, a file, or (None) the default provider."""
    if spec is None or not str(spec).strip():
        p = default()
        if p is None:
            raise no_inputs()
        return p
    spec = str(spec).strip()
    for p in providers():
        if p.id == spec:
            return p
    from .files import FileInputs

    f = locate(spec)
    if f is None:
        raise InputsError(f"no inputs file {spec!r}", no_inputs().fix, "not_found")
    return FileInputs(f)


__all__ = ["HourlyInputs", "Hour", "Profile", "Base", "InputsError", "register", "providers", "default", "resolve",
           "normalise", "locate", "sample_hint", "SAMPLE"]
