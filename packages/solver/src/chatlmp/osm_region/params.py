"""Typical line and transformer parameters for a region build, from the public table `model/typical.py`.

`Parameters` is the interface the builder reads. `TypicalParameters` answers it from the public table by voltage class; a
market client may pass its own (a sourced conductor catalogue, say) and nothing else in the builder changes.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from ..model import typical as T

SBASE = 100.0
DEFAULT_CLASSES = tuple(sorted({row[0] for row in T.LINES}, reverse=True))


@dataclass(frozen=True)
class LineType:
    r: float  # Ω/km per circuit
    x: float  # Ω/km
    b: float  # µS/km
    mva: float  # normal rating per circuit
    label: str


class Parameters(Protocol):
    def kv_class(self, volts: float) -> float | None: ...

    def line_type(self, kv: float, wires: str | None, cable: bool = False): ...

    def line_pu(self, kv: float, km: float, t) -> tuple[float, float, float]: ...

    def xfmr_pu(self, hi: float, lo: float) -> tuple[float, float, float]: ...


class TypicalParameters:
    """The public typical table by class. A way's bundle tag (`wires`) does not select a row: the table has one conductor
    and bundle per class."""

    def __init__(self, classes: tuple[float, ...] = DEFAULT_CLASSES, tolerance: float = 0.12):
        known = {row[0] for row in T.LINES}
        unknown = sorted(set(classes) - known)
        if unknown:
            raise ValueError(f"no typical line row for {unknown} kV (the public table has {sorted(known)})")
        self.classes = tuple(classes)
        self.tolerance = tolerance
        table = T.public_table()
        self.lines = {r["kv"]: LineType(r["r"], r["x"], r["b"], r["rate"], r["label"]) for r in table["lines"]}
        self.cables = {r["kv"]: LineType(r["r"], r["x"], r["b"], r["rate"], r["label"]) for r in T.cable_table()}
        self.banks = {(r["hv"], r["lv"]): r for r in table["transformers"]}

    def kv_class(self, volts: float) -> float | None:
        """The nearest class for a voltage in volts (within the tolerance), else None."""
        kv = volts / 1000.0
        best = min(self.classes, key=lambda c: abs(kv - c) / c)
        return best if abs(kv - best) / best <= self.tolerance else None

    def line_type(self, kv: float, wires: str | None, cable: bool = False) -> LineType:
        return self.cables[kv] if cable else self.lines[kv]

    def line_pu(self, kv: float, km: float, t) -> tuple[float, float, float]:
        """(R, X, B) per unit on SBASE for one circuit of length km."""
        zb = kv * kv / SBASE
        return t.r * km / zb, t.x * km / zb, t.b * 1e-6 * km * zb

    def _bank(self, hi: float, lo: float) -> dict:
        """The table's row for the pair; a pair it lacks takes the row of the nearest low class on the same high side,
        else the nearest pair."""
        if (hi, lo) in self.banks:
            return self.banks[(hi, lo)]
        same = [k for k in self.banks if k[0] == hi]
        keys = same or list(self.banks)
        return self.banks[min(keys, key=lambda k: (abs(k[0] - hi), abs(k[1] - lo), k))]

    def xfmr_pu(self, hi: float, lo: float) -> tuple[float, float, float]:
        """(MVA per bank, R pu, X pu) on SBASE."""
        r = self._bank(hi, lo)
        xs = r["x"] * SBASE / r["mva"]
        return r["mva"], xs / r["xr"], xs


__all__ = ["Parameters", "TypicalParameters", "LineType", "DEFAULT_CLASSES", "SBASE"]
