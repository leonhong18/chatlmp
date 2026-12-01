"""Constraint-violation penalties: one table per run role (features F5, F6).

Source: MM 4.3 Appendix A (Tables A-1 to A-3; mirrored in MM 4.2 App. C) and MR Ch.7 s.1.6.1.3 (Board-set
parameters, adjustable without a rule amendment: `penalties.adjustable`); rows `penalties.sched.*` (scheduling run)
and `penalties.pric.*` (pricing run). IESO prices from the pricing run, whose penalties are far lower; the
scheduling run's penalties only shape the schedule.

A penalty table id is the key prefix: `sched` or `pric`. `Run.penalties` names one, and a `PenaltyClass` id is
`<table>.<constraint>`. The operating reserve rows are not classes here: they are requirement curves
(`rules.reserves.curve`).

Each band is a dated key (`PenaltyClass.band_keys`); `chatlmp_markets.resolve` fills `bands` on the day. Only the
start of the pricing run's second transmission band (`penalties.pric.tx_security_breakpoint`) is a number in the
record, as the interface has it, so it is read on the day `market.build` runs.

The shared engine must provide: soft constraints priced by these bands (M1), with every dual flagged
`penalty_priced` when a band, not redispatch, set it (invariant 5).
"""
from __future__ import annotations

from datetime import date

from chatlmp_markets import PenaltyClass
from chatlmp_markets.clearing import PenaltyRule, PenaltyTable

TABLES = ("sched", "pric")
# constraint -> the key of its single $ value, per table (None: the table has no such row)
FLAT = {
    "nisl": ("penalties.sched.nisl", "penalties.pric.nisl"),
    "intertie_limit": ("penalties.sched.intertie_limit", "penalties.pric.intertie_limit"),
    "energy_under": ("penalties.sched.energy_under", "penalties.pric.energy_under"),
    "energy_over": ("penalties.sched.energy_over", "penalties.pric.energy_over"),
    "daily_energy_limit": ("penalties.sched.daily_energy_limit", "penalties.pric.daily_energy_limit"),
    "cascade_hydro": ("penalties.sched.cascade_hydro", None),
}
# reserve-requirement penalties of the scheduling run, by requirement curve id (rules.reserves)
RESERVE_SCHED = {"or_10s": "penalties.sched.or_10s", "or_10t": "penalties.sched.or_10t",
                 "or_30t": "penalties.sched.or_30t", "area_or_min": "penalties.sched.area_or_min",
                 "area_or_max": "penalties.sched.area_or_max"}
RESERVE_PRIC_FLAT = {"area_or_min": "penalties.pric.area_or_min", "area_or_max": "penalties.pric.area_or_max"}


def transmission_band_keys(table, run_table: str, day: date) -> tuple[tuple[float, str], ...]:
    """(from % over the limit, key of the C$/MW) bands of the transmission security penalty."""
    if run_table == "sched":
        return ((0.0, "penalties.sched.tx_security"),)
    return ((0.0, "penalties.pric.tx_security_minor"),
            (float(table.value("penalties.pric.tx_security_breakpoint", day)), "penalties.pric.tx_security_major"))


def penalty_classes(table, day: date) -> tuple[PenaltyClass, ...]:
    """Every non-reserve penalty class of both run tables, their bands named by dated keys."""
    out = []
    for i, t in enumerate(TABLES):
        out.append(PenaltyClass(f"{t}.tx_security", (), "pct", band_keys=transmission_band_keys(table, t, day)))
        for name, keys in FLAT.items():
            if keys[i] is not None:
                out.append(PenaltyClass(f"{t}.{name}", (), "pct", band_keys=((0.0, keys[i]),)))
    return tuple(out)


def tables() -> dict[str, PenaltyTable]:
    """The run penalty tables for a chain: every network row (class `base`) on the transmission security class, the
    NISL row on its class. Intertie limits are bounds on the link, not rows, and the energy balance prices come from
    `rules.passes` (the areas' shortage and surplus prices)."""
    return {t: PenaltyTable(t, (PenaltyRule("base", "*", f"{t}.tx_security"), PenaltyRule("nisl", "*", f"{t}.nisl")))
            for t in TABLES}


def max_curve_pairs(table, day: date) -> int:
    """The most segments a pricing-run penalty curve may have (`penalties.pric.max_curve_pairs`)."""
    return int(table.value("penalties.pric.max_curve_pairs", day))
