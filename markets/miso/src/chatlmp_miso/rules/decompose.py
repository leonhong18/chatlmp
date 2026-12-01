"""MISO's price decomposition (BPM-002 r26 section 5.1.1, eq. 5-5 to 5-7, Att. B 9.1; rung E0).

LMP = MEC + MLC + MCC at every CPNode, every term entering with sign +1. MISO's files publish LMP, MLC and MCC (rows
`LMP`, `MLC`, `MCC` in the hourly files, as the MISO Pricing Reports Readers' Guide shows them; the five-minute file
read through your column mapping gives the same three) but **not MEC**: the `energy` component's column is
`DERIVED_MEC`, declared in `market.py` as a derived remainder
(`Component.derived`), and the adapters add it with `chatlmp_markets.derive_columns`. MISO's real E0 test is that the
derived MEC is one number per interval across every CPNode: the shared `backcast.check_e0`'s one-energy-price check.

Implemented: `rounding` (E0's tolerance), and `loss_factors`, MLSF_i = -MLC_i / MEC from published prices ("exact by
division": E1 scores it held out).

The shared engine must provide (not here): nothing further; the identity and the energy-uniformity check are
`chatlmp_markets.backcast.check_e0`.
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping

KEYS = ("lmp.identity", "lmp.mlc_formula", "lmp.mec_formula")

DERIVED_MEC = "MEC"  # the energy column the adapters derive: LMP - MLC - MCC (never published by MISO)
# E0's tolerance: one cent of USD/MWh, the step prices are compared at. A choice of this package's check, not a figure
# MISO publishes; a file printed to fewer decimals would need a wider one.
ROUNDING = 0.01


def rounding() -> float:
    return ROUNDING


def loss_factors(rows: Iterable[Mapping], node: str, lmp: str, loss: str, congestion: str) -> dict[str, list[float]]:
    """MLSF per node from published prices: -MLC / MEC with MEC = LMP - MLC - MCC, per row (rows with MEC = 0 are
    skipped: they identify nothing)."""
    out: dict[str, list[float]] = defaultdict(list)
    for r in rows:
        mec = float(r[lmp]) - float(r[loss]) - float(r[congestion])
        if mec != 0:
            out[r[node]].append(-float(r[loss]) / mec)
    return dict(out)
