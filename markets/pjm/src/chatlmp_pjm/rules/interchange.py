"""Interchange: CTS common clearing and the net interchange cap.

Source: M11 §7.1-7.3; PJM-MISO JOA Att. 3 §9 (CTS from 2017-10-03). Rows: `params/interchange.csv`,
`params/timeline.csv`.

The rules:
- PJM-MISO CTS clears in IT SCED every 15 minutes, 25 minutes ahead, on each RTO's pricing-run interface LMP; only
  the MW both RTOs clear flow (the minimum);
- in hot or cold weather alerts PJM may cap net interchange at the anticipated level plus 700 MW.

What the shared engine must provide: CTS clearing on both sides of the interface (coordination with the neighbouring
market, not modelled here) and external areas for the interface points. PJM-NYISO CTS is not in M11
(`interchange.pjm_nyiso_cts_in_manual11`).
"""
from __future__ import annotations

from datetime import date

from . import get

READS = ("interchange.cts_pjm_miso_clearing", "interchange.net_interchange_cap_margin", "clock.cts_clearing_interval",
         "clock.cts_common_clearing_lead")


def cts_cleared_mw(t, day: date, pjm_mw: float, miso_mw: float) -> float:
    if get(t, "interchange.cts_pjm_miso_clearing", day) != "min(cleared_MW_PJM, cleared_MW_MISO)":
        raise ValueError("the CTS clearing rule changed; review rules/interchange.py")
    return min(pjm_mw, miso_mw)


def cts_cadence_min(t, day: date) -> tuple[int, int]:
    """(clearing interval, lead) in minutes."""
    return int(get(t, "clock.cts_clearing_interval", day)), int(get(t, "clock.cts_common_clearing_lead", day))


def net_interchange_cap(t, day: date, anticipated_mw: float) -> float:
    return anticipated_mw + get(t, "interchange.net_interchange_cap_margin", day)
