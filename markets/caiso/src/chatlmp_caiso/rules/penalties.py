"""Scheduling and pricing runs, the penalty tables and the soft/hard regime.

**Sources.** BPM-MO V107 6.6.5.4 (the two runs: the scheduling run relaxes at penalty prices, the pricing run keeps
those relaxations as slack "with a small range beyond the solution of the scheduling run", priced at the pricing
parameters) and its Market Parameter Values tables; Tariff 27.4.3.2 (soft-cap parameters), 27.4.3.3 (hard-cap
regime: triggers and scope; energy shortage under the hard cap), 27.4.3.2.2 (contingencies priced at the most
limiting case). Keys: `penalty.<ifm|ruc|rtm>.<constraint>.<scheduling|pricing>[.<cap1000|cap2000>]`, `regime.*`,
`energy_shortage.*`, `bid.energy.*_cap`.

**Naming.** A run's `penalties` field names a table, `<market>.<run>` ("ifm.pricing", "rtm.scheduling"); the
Market's penalty classes are the keys without the `penalty.` prefix. The CAISO BAA appears as `CAISO` in the
relaxation-threshold table and as `CISO` everywhere else.

**What the shared engine must provide:** a run pair per pass (scheduling with these penalties,
then pricing with integers fixed, slack bounded around the scheduling solution and these pricing parameters), and the
regime switch per trading day (IFM) or per run (RTM) applied before both. A one-pass model with the scheduling
penalties over-prices relaxed intervals.

**Implemented here:** the regime decision, penalty lookups by table and regime, the relaxation threshold and the
energy-shortage price.
"""
from __future__ import annotations

from datetime import date
from typing import Literal

from chatlmp_markets.params import MissingParam

from . import reader

Regime = Literal["soft", "hard"]
BASIS = {"soft": "cap1000", "hard": "cap2000"}  # the basis suffix of the penalty keys under each regime
PREFIX = "penalty."
THRESHOLD_NAMES = {"CISO": "CAISO"}


def regime(day: date, max_cost_verified_bid: float | None = None,
           max_import_bid_price: float | None = None) -> Regime:
    """The regime of a trading day (or RTM run): hard when an accepted cost-verified bid or the Maximum Import Bid
    Price exceeds its trigger (Tariff 27.4.3.3(a), (b)). Its scope is the `regime.hard_cap.scope_*` rule: an IFM
    trigger holds for every IFM and RTM hour of the trading day (`backcast.clearing.day_regime` decides it so)."""
    r = reader(day)
    hard = ((max_cost_verified_bid is not None
             and max_cost_verified_bid > r.number("regime.hard_cap.trigger.cost_verified_bid_above"))
            or (max_import_bid_price is not None
                and max_import_bid_price > r.number("regime.hard_cap.trigger.max_import_bid_price_above")))
    return "hard" if hard else "soft"


def cap(day: date, which: Regime) -> float:
    """The energy bid cap a regime prices at (`bid.energy.soft_cap` or `bid.energy.hard_cap`)."""
    return reader(day).number(f"bid.energy.{which}_cap")


def key(market: str, constraint: str, run: str, which: Regime) -> str:
    """The penalty key of a constraint in a run under a regime (RUC has one set, with no basis)."""
    r = reader()
    base = f"{PREFIX}{market}.{constraint}.{run}"
    with_basis = f"{base}.{BASIS[which]}"
    if with_basis in r.t:
        return with_basis
    if base in r.t:
        return base
    raise MissingParam(r.t.market, with_basis, None, False)


def penalty(market: str, constraint: str, run: str, which: Regime, day: date) -> float:
    """One penalty value ($/MWh, negative for self-schedule priorities)."""
    return reader(day).number(key(market, constraint, run, which))


def table(table_id: str, which: Regime, day: date) -> dict[str, float]:
    """A run's penalty table ("ifm.pricing") under a regime: {constraint: value} for every constraint it has on the
    day. A constraint whose rows all ended before the day is no longer in it; one whose first row is after the day
    raises `MissingParam` (its value then is not known: AGENTS.md, a lookup before a key's first row fails loudly)."""
    market, run = table_id.split(".")
    r = reader(day)
    out: dict[str, float] = {}
    for k in r.under(f"{PREFIX}{market}."):
        parts = k[len(PREFIX):].split(".")
        if parts[2] != run or (len(parts) == 4 and parts[3] != BASIS[which]):
            continue
        try:
            out[parts[1]] = r.number(k)
        except MissingParam:
            last = r.t.history(k)[-1]
            if last.effective_to is None or day < last.effective_to:
                raise  # before its first row, or in a gap between rows: the value is not known
            # retired: every row of the key ended before the day
    return out


def class_id(table_id: str, constraint: str, which: Regime) -> str:
    """The Market's PenaltyClass id for a constraint of a run's table."""
    market, run = table_id.split(".")
    return key(market, constraint, run, which)[len(PREFIX):]


def relaxation_threshold(baa: str, day: date) -> float:
    """A BAA's constraint relaxation threshold (MW), which decides the hard-regime energy shortage price. Published
    for 12 BAAs only; the others follow `regime.constraint_relaxation_threshold.formula` from their frequency bias,
    which is not in the tables (open item H13)."""
    return reader(day).number(f"regime.constraint_relaxation_threshold.{THRESHOLD_NAMES.get(baa, baa)}")


def energy_shortage_price(day: date, which: Regime, highest_cleared_bid: float | None = None,
                          infeasibility_mw: float | None = None, baa: str | None = None, *, market: str) -> float:
    """The price of relaxed energy balance in `market` ("ifm" or "rtm"). Soft: the soft cap (Tariff 27.4.3.2.3 IFM,
    27.4.3.2.4 RTM). Hard, IFM: the hard cap (27.4.3.3.3: cleared self-scheduled demand "is deemed to be willing to pay
    the Hard Energy Bid Cap price"). Hard, RTM (27.4.3.3.4): the highest cleared economic bid, but at least the soft
    cap, when the infeasibility is within the BAA's relaxation threshold; the hard cap otherwise or when either is not
    known."""
    if market not in ("ifm", "rtm"):
        raise ValueError(f"energy_shortage_price: market {market!r} is not 'ifm' or 'rtm' (RUC prices its own rows)")
    r = reader(day)
    r.key(f"energy_shortage.{which}.pricing_parameter")
    soft, hard = cap(day, "soft"), cap(day, "hard")
    if which == "soft":
        return soft
    if market == "ifm" or highest_cleared_bid is None or infeasibility_mw is None or baa is None:
        return hard
    if infeasibility_mw <= relaxation_threshold(baa, day):
        return max(highest_cleared_bid, soft)
    return hard
