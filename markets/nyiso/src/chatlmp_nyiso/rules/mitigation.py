"""NYISO's automated mitigation (what-ifs only, since replays read published prices).

Source: MST 17.1.3 (Pass 1 steps 1A, 1B, 1C: clear, test conduct with reference levels, mitigate where the impact
test fails), 17.1.2.1.4 (RT-AMP alongside RTC, applied one RTC run later), Att. H 23.3 (conduct and impact
thresholds, tighter in New York City constrained areas). Tables: `params/mitigation.csv`.

The passes name `nyiso.amp.dam` (day-ahead Pass 1) and `nyiso.amp.rt` (RTC). `thresholds` returns the conduct and
impact thresholds in force on a day. The released bids carry no mitigation flag (`offers.released_columns_missing`),
so a replay either re-runs AMP or accepts as-bid offers. `as_bid` is the hook a pass names for the second choice.

Not built: the conduct/impact test loop inside a pass, which needs the reference levels (not public) and the
constrained-area thresholds. `amp` raises until they exist; a day-ahead replay passes `as_bid` instead.
"""
from __future__ import annotations

from datetime import date

from . import Builder, EngineNeeded

THRESHOLDS = ("mitigation.economic_withholding.energy_pct", "mitigation.economic_withholding.energy_usd_mwh",
              "mitigation.economic_withholding.energy_exempt_below_usd_mwh", "mitigation.impact.lbmp_pct",
              "mitigation.impact.lbmp_usd_mwh", "mitigation.impact.bpcg_pct",
              "mitigation.constrained_area.shadow_price_trigger_usd_mwh")


def thresholds(table, day: date) -> dict[str, float]:
    return {k: float(table.value(k, day)) for k in THRESHOLDS}


def as_bid(_ctx) -> None:
    """The pass mitigation hook for a replay: offers clear as bid, nothing is mitigated."""
    return None


def amp(*_args, **_kwargs):
    raise EngineNeeded("mitigation.amp", "the automated mitigation loop")


BUILDERS = (
    Builder("nyiso.amp.dam", amp, ("mitigation.amp.dam_sub_passes", *THRESHOLDS), implemented=False,
            doc="day-ahead Pass 1 automated mitigation (steps 1A, 1B, 1C)"),
    Builder("nyiso.amp.rt", amp, ("mitigation.amp.rt", *THRESHOLDS), implemented=False,
            doc="real-time automated mitigation alongside RTC"),
)
