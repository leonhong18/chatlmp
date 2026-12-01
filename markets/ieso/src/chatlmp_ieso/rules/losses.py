"""Marginal losses read back from published prices (features F2, F14).

Source: MR Ch.7 App. 7.5 s.23.3.1.2 (PLoss = MglLoss x PRef; row `losses.lmp_formula`), s.4.4.4 and s.8.7.1.5
(the energy balance multiplies injections by (1 + MglLoss) and adds a LossAdj term; rows `losses.method`,
`losses.loss_adjustment_term`), s.13.4.1.1 and s.21.4.1.1 (the pricing run fixes MLFs to the scheduling run's last
SAF iteration; row `losses.pricing_run_mlf`).

Because the loss component is MglLoss x PRef, the loss factor of every published location is exact by division,
whenever PRef is far enough from zero for the published rounding not to dominate.

The shared engine must provide: the marginal-loss energy balance with a loss-offset term and a loss-component output
(M1, generic with PJM, MISO, NYISO and CAISO), fed with a table of MLFs (derived here, or from an AC solve).
"""
from __future__ import annotations


def mlf(loss: float, pref: float, min_pref: float = 1.0) -> float | None:
    """The marginal loss factor PLoss / PRef, or None when |PRef| < `min_pref` C$/MWh (a near-zero reference price
    makes the ratio meaningless)."""
    if abs(pref) < min_pref:
        return None
    return loss / pref


def reference_price(lmp: float, loss: float, congestion: float) -> float:
    """PRef recovered from one location's published components (one value per hour across all locations)."""
    return lmp - loss - congestion
