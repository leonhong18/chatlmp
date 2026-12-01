"""Network-at-the-point inference: shift factors and loss factors from published prices.

- `panel`: the canonical conventions (c = −Σ SF·μ, L = −ℓ·energy) and the interval × location / constraint matrices;
- `shift`: the single-constraint read-off, the regression on published components, the minimum-norm projection;
- `losses`: loss-factor series and their fit;
- `identify`: which shift factors a sample identifies;
- `library`: the constraint library with limit history.

Rung E1 (`chatlmp_markets.backcast.e1`) runs these on E0's canonical frame.
"""
from __future__ import annotations

from .identify import Identifiability, diagnose
from .library import ConstraintLibrary, Entry
from .losses import LossFit, fit as fit_losses, loss_factors
from .panel import Panel, Shadows, pivot, shadows
from .shift import Fit, Projection, holdout_mask, project, readoff, regress

__all__ = ["ConstraintLibrary", "Entry", "Fit", "Identifiability", "LossFit", "Panel", "Projection", "Shadows",
           "diagnose", "fit_losses", "holdout_mask", "loss_factors", "pivot", "project", "readoff", "regress",
           "shadows"]
