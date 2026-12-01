"""IESO price post-processing: clip the reference price and the LMP, then re-split loss and congestion (feature F1).

Source: MR Ch.7 App. 7.5 s.23.3.1.3-23.3.1.6 (DAM; App. 7.6 s.11 applies the same in real time); rows
`losses.clip.pref_bounds`, `losses.clip.lmp_bounds`, `losses.clip.loss_rescale`, `losses.clip.congestion_resplit`,
with the bounds `caps.settlement_floor` and `caps.mmcp`:

1. PRef = clip(InitPRef, floor, MMCP)                         (s.23.3.1.3)
2. LMP  = clip(InitLMP, floor, MMCP)                          (s.23.3.1.4)
3. if PRef changed: PLoss = MglLoss x PRef                    (s.23.3.1.5)
4. if sign(LMP - PRef - PLoss) != sign(InitPCong): PCong = 0 and PLoss = LMP - PRef;
   otherwise PCong = LMP - PRef - PLoss                       (s.23.3.1.6)

The rule rows are text; `check_rules` refuses to run when their wording changes, so a rule amendment is noticed
here. The shared engine must call this on every pricing-run output before a `PriceOutput` is built (M1), and the
back-cast (M4) must apply it to engine prices before scoring against published ones.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date

from .caps import bounds

RULES = {
    "losses.clip.pref_bounds": "clip PRef to [settlement_floor, mmcp]",
    "losses.clip.lmp_bounds": "clip LMP to [settlement_floor, mmcp]",
    "losses.clip.loss_rescale": "if PRef changed: PLoss=MglLoss*PRef",
    "losses.clip.congestion_resplit": "if sign(LMP-PRef-PLoss)!=sign(initial PCong): PCong=0 and PLoss=LMP-PRef",
}


class RuleChanged(RuntimeError):
    """A clipping rule row no longer says what this module implements."""


def check_rules(table, day: date) -> None:
    for key, text in RULES.items():
        got = table.value(key, day)
        if " ".join(str(got).split()) != text:
            raise RuleChanged(f"{key} on {day} reads {got!r}; rules/clipping.py implements {text!r}: update it")


@dataclass(frozen=True)
class Clipped:
    pref: float
    loss: float
    congestion: float
    lmp: float
    clipped: bool  # whether any step changed a value


def _sign(x: float) -> int:
    return (x > 0) - (x < 0)


def clip(pref: float, loss: float, congestion: float, mlf: float, floor: float, cap: float) -> Clipped:
    """The published components from the initial ones (`pref`, `loss`, `congestion`; LMP is their sum) and the
    bus's marginal loss factor `mlf` (PLoss = mlf x PRef)."""
    init_lmp = pref + loss + congestion
    p = min(max(pref, floor), cap)
    lmp = min(max(init_lmp, floor), cap)
    pl = mlf * p if p != pref else loss
    rest = lmp - p - pl
    if _sign(rest) != _sign(congestion):
        pc, pl = 0.0, lmp - p
    else:
        pc = rest
    changed = not (math.isclose(p, pref) and math.isclose(lmp, init_lmp) and math.isclose(pl, loss)
                   and math.isclose(pc, congestion))
    return Clipped(pref=p, loss=pl, congestion=pc, lmp=lmp, clipped=changed)


def clip_at(table, day: date, pref: float, loss: float, congestion: float, mlf: float) -> Clipped:
    """`clip` with the bounds in force on `day`, after checking the rule rows."""
    check_rules(table, day)
    b = bounds(table, day)
    return clip(pref, loss, congestion, mlf, b.floor, b.cap)
