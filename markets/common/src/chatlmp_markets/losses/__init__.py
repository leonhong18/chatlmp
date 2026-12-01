"""Exogenous marginal-loss factors: per-node factors read from published price components, moved
between references, and the loss-offset term of the lossy balance.

**Convention.** ℓ_i is the marginal-loss factor of node i against its area's reference: one more MW injected at i
adds ℓ_i MW of losses (the reference absorbing the change). The clearing balance of area a is
`Σ_{i∈a} (1 − ℓ_i)·inj_i + links = offset_a`, and the node price is `LMP_i = λ_a·(1 − ℓ_i) − congestion`, so the
loss component is `−λ_a·ℓ_i`. A reference node has ℓ = 0; a lossless area has ℓ ≡ 0.

**Reading ℓ from what a market publishes**:
- `from_components(mlc, mec)`: ℓ = −MLC/MEC (PJM, MISO, SPP, CAISO: the loss component over the energy component);
- `from_delivery_factors(df)`: ℓ = 1 − DF (a delivery factor is 1 − ℓ; NYISO-style penalty factors are its inverse);
- `from_loss_price(loss, pref)`: ℓ = −loss/PRef (IESO's InitPLoss over InitPRef).
An energy component of zero gives no factor (the node is left out and listed in `LossFactors.missing`).

**The loss offset.** Linearized at an operating point inj⁰ with total losses Loss⁰, Loss(inj) ≈ Loss⁰ + Σ ℓ_i
(inj_i − inj⁰_i). The balance Σ inj_i = Loss(inj) is then Σ (1 − ℓ_i)·inj_i = Loss⁰ − Σ ℓ_i·inj⁰_i: that right-hand
side is the offset (`loss_offset`), what IESO calls the loss adjustment and the other markets a loss offset. It makes
the linear balance charge the actual losses at the operating point, not the marginal ones.

**References** (`rereference`). Factors against one reference become factors against another (a bus, or load
weights w with Σ w = 1) by (1 − ℓ'_i) = (1 − ℓ_i) / (1 − ℓ̄), ℓ̄ = Σ_j w_j·ℓ_j: the node prices do not change, only
their split between energy and loss. The new factors average to zero over the reference: Σ w_j·ℓ'_j = 0 exactly.

Factors computed by the core's AC solver (`engine/acpf.py`) are not here.
"""
from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from ..model._frozen import FrozenMap, ModelError, finish


class LossError(ModelError):
    """Loss factors that cannot be used: a factor at or above 1, a reference with no weight, an unknown node."""


@dataclass(frozen=True)
class LossFactors:
    """Per-node marginal-loss factors against `reference` (free text, e.g. "bus:MARCY_345" or "weights:ref_e").
    `missing` lists nodes whose factor could not be read (an energy component of zero). A node not in `factors` is
    lossless (ℓ = 0) when `default` is 0.0, the default; set `default=None` to make an unknown node an error."""

    factors: Mapping[str, float]
    reference: str = ""
    missing: tuple[str, ...] = ()
    default: float | None = 0.0

    def __post_init__(self):
        finish(self)
        for n, v in self.factors.items():
            if not (isinstance(v, (int, float)) and math.isfinite(v)):
                raise LossError(f"loss factor of {n!r} = {v!r}: must be a finite number")
            if v >= 1.0:
                raise LossError(f"loss factor of {n!r} = {v}: must be below 1 (the delivery factor 1 − ℓ must be > 0)")

    def __getitem__(self, node: str) -> float:
        return self.at(node)

    def at(self, node: str) -> float:
        v = self.factors.get(node)
        if v is not None:
            return float(v)
        if node in self.missing:  # its factor could not be read (a zero energy price): not lossless, unknown
            raise LossError(f"no usable loss factor for node {node!r} (reference {self.reference or '?'}): "
                            "its published energy price is zero or the implied factor is not meaningful")
        if self.default is None:
            raise LossError(f"no loss factor for node {node!r} (reference {self.reference or '?'})")
        return float(self.default)

    def delivery(self, node: str) -> float:
        """The delivery factor 1 − ℓ."""
        return 1.0 - self.at(node)

    def penalty(self, node: str) -> float:
        """The loss penalty factor 1/(1 − ℓ) (MISO's SCUC, NYISO's penalty factors)."""
        return 1.0 / (1.0 - self.at(node))


def _build(pairs: Iterable[tuple[str, float | None]], reference: str) -> LossFactors:
    f, missing = {}, []
    for n, v in pairs:
        if v is None or not math.isfinite(v) or abs(v) >= 1.0:  # |ℓ| ≥ 1: a price ratio with a near-zero denominator
            missing.append(n)
        else:
            f[n] = float(v)
    return LossFactors(FrozenMap(f), reference, tuple(missing))


def from_components(mlc: Mapping[str, float], mec: float | Mapping[str, float], reference: str = "") -> LossFactors:
    """ℓ = −MLC/MEC per node. `mec` is one energy price (one area) or a price per node."""
    def ratio(n):
        e = mec[n] if isinstance(mec, Mapping) else mec
        return None if e is None or abs(e) < 1e-12 else -float(mlc[n]) / float(e)
    return _build(((n, ratio(n)) for n in mlc), reference)


def from_delivery_factors(df: Mapping[str, float], reference: str = "") -> LossFactors:
    """ℓ = 1 − DF per node."""
    return _build(((n, 1.0 - float(v)) for n, v in df.items()), reference)


def from_loss_price(loss: Mapping[str, float], pref: float | Mapping[str, float], reference: str = "") -> LossFactors:
    """ℓ = −loss/PRef per node (IESO: InitPLoss and InitPRef)."""
    return from_components(loss, pref, reference)


def rereference(lf: LossFactors, weights: Mapping[str, float], reference: str = "") -> LossFactors:
    """The same node prices against another reference: a bus ({bus: 1}) or weights summing to 1 (they are
    normalized). (1 − ℓ'_i) = (1 − ℓ_i)/(1 − ℓ̄), ℓ̄ = Σ w_j ℓ_j."""
    tot = float(sum(weights.values()))
    if not tot > 0:
        raise LossError("a reference needs positive weights")
    lbar = sum(w / tot * lf.at(n) for n, w in weights.items())
    nodes = set(lf.factors) | set(weights)
    out = {n: 1.0 - (1.0 - lf.at(n)) / (1.0 - lbar) for n in sorted(nodes)}
    default = None if lf.default is None else 1.0 - (1.0 - float(lf.default)) / (1.0 - lbar)  # the default moves too
    return LossFactors(FrozenMap(out), reference or lf.reference, lf.missing, default)


def loss_offset(total_losses: float, lf: LossFactors, inj0: Mapping[str, float]) -> float:
    """The balance's offset term at an operating point: Loss⁰ − Σ ℓ_i·inj⁰_i (MW)."""
    return float(total_losses) - sum(lf.at(n) * float(v) for n, v in inj0.items())


def linear_losses(total_losses: float, lf: LossFactors, inj0: Mapping[str, float], inj: Mapping[str, float]) -> float:
    """Losses at `inj` on the linearization around (inj⁰, Loss⁰)."""
    nodes = set(inj0) | set(inj)
    return float(total_losses) + sum(lf.at(n) * (float(inj.get(n, 0.0)) - float(inj0.get(n, 0.0))) for n in nodes)


@dataclass(frozen=True)
class AreaLosses:
    """One area's exogenous loss inputs for one interval: its factors and its offset (MW)."""

    factors: LossFactors = field(default_factory=lambda: LossFactors(FrozenMap()))
    offset: float = 0.0


__all__ = ["AreaLosses", "LossError", "LossFactors", "from_components", "from_delivery_factors", "from_loss_price",
           "linear_losses", "loss_offset", "rereference"]
