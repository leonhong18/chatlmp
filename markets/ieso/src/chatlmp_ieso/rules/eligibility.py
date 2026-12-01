"""Lamination price-setting eligibility in the pricing runs (features F5, F21).

Source: MR Ch.7 App. 7.5 s.9.8 (and its PD and RT counterparts): in the pricing algorithm,
- a hydro resource's minimum-hourly-output laminations cannot set price;
- an energy-limited resource whose daily energy limit binds sets price only on laminations up to its scheduled
  quantity;
- commitment is fixed to the scheduling result (the binaries; see `rules.passes`).

The shared engine must provide: offer curves as laminations with a per-lamination "may set price" flag that the
pricing run honours (F21, M1/M3). The tables hold no number for this rule; it is structural.
"""
from __future__ import annotations

from . import NotYet


def may_set_price(*_, **__) -> bool:
    raise NotYet("lamination eligibility needs the shared offer-curve model with per-lamination price-setting flags "
                 "(F21) and the scheduling/pricing run pair (M3)")
