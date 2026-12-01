"""Settlement intervals, the real-time price interval, loss surplus and loss de-ration.

Source: OA Sch.1 §2.5, §3.1A, §3.7 (via IMM 2025 SOM §11); M11 §2.7; M28 §3, §3.4. Rows: `params/settlement.csv`,
`params/losses.csv`.

The rules:
- DA settles hourly, RT every five minutes (since 2018-04-01); deviations settle by zone, hub and interface;
- an LPC price applies to the five-minute interval ending at the LPC target time;
- the marginal loss surplus is returned pro rata to real-time load plus exports;
- the EDC loss de-ration factor is total losses / total load including losses, per fully metered EDC and hour; it
  only takes losses out of LSE load MWh (accounting, not price).

What the shared engine must provide: nothing beyond the timeline it has; the settlement engine itself
(charges and credits) is later work.
"""
from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime

from chatlmp_markets.timeline import Interval

from . import get

READS = ("settlement.da_interval", "settlement.rt_interval", "settlement.deviation_settled_by",
         "settlement.real_time_price_basis_for_lmp", "loss.surplus_allocation", "loss.deration_factor_basis")


def interval_seconds(t, day: date, market: str = "rt") -> int:
    return 60 * int(get(t, f"settlement.{market}_interval", day))


def lpc_price_interval(t, day: date, target_time_utc: datetime) -> Interval:
    """The settlement interval an LPC price applies to: the one ending at the LPC target time."""
    if not get(t, "settlement.real_time_price_basis_for_lmp", day).startswith("5-min interval ending at"):
        raise ValueError("the RT price interval rule changed; review rules/settlement.py")
    return Interval(target_time_utc, interval_seconds(t, day, "rt"))


def loss_surplus_shares(t, day: date, rt_load_plus_exports_mwh: Mapping[str, float], surplus: float
                        ) -> dict[str, float]:
    """The marginal loss surplus split pro rata to real-time load plus exports."""
    if get(t, "loss.surplus_allocation", day) != "real_time_load_plus_exports_ratio_share":
        raise ValueError("the loss surplus rule changed; review rules/settlement.py")
    total = sum(rt_load_plus_exports_mwh.values())
    return {k: surplus * v / total for k, v in rt_load_plus_exports_mwh.items()} if total else {}


def loss_deration_factor(total_losses_mwh: float, total_load_incl_losses_mwh: float) -> float:
    return total_losses_mwh / total_load_incl_losses_mwh
