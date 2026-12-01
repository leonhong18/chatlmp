"""Marginal losses against the Marcy reference.

Source: MST 17.1.1 (γL_i = (DF_i − 1)·λ_R, DF_i = 1 − ∂L/∂P_i, all factors relative to the reference bus of MST 2.18,
`losses.reference_bus.name`); MST 17.1.1.1 (shift and delivery factors include expected unscheduled flow, e.g. Lake
Erie circulation: `losses.shift_factors.unscheduled_flow_dam`). Both day-ahead and real-time prices carry losses
(`losses.marginal_losses.priced_dam`, `..._rt`).

Implemented (exogenous losses): delivery and loss factors from published components. The shared convention is
LMP_i = λ_a·(1 − ℓ_i) − Σ SF·μ, so ℓ_i = 1 − DF_i = −loss_i / λ_R.

Engine needs: the balance row with per-node loss factors and the loss-offset term; computed factors from the core's AC
solver on the reconstructed network for counterfactuals.
"""
from __future__ import annotations

import math

from . import EngineNeeded


def delivery_factor(loss: float, energy: float) -> float:
    """DF_i = 1 + γL_i / λ_R (NaN when λ_R is 0: the factor is not identifiable from that interval)."""
    return math.nan if energy == 0 else 1.0 + loss / energy


def loss_factor(loss: float, energy: float) -> float:
    """ℓ_i in the shared convention: 1 − DF_i."""
    return math.nan if energy == 0 else -loss / energy


def computed_loss_factors(*_args, **_kwargs):
    """Loss factors from an AC solve of the reconstructed network."""
    raise EngineNeeded("losses.computed_loss_factors", "marginal-loss factors computed from an AC solve")
